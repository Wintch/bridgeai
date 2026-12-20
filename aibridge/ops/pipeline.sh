#!/bin/bash
# One path from a commit to every stack, the same each time: build on the operator's machine, smoke-test in the local staging
# Docker, try it on the guest stack, then deploy. Each stage stops on the first problem; the later ones only run when asked.
#
#   ops/pipeline.sh build                 ops/build_local.sh: images built here, pushed to the registry (BUILD_DIR/out/<name>.digest)
#                                         or a tar in BUILD_DIR/out (IMAGE_DELIVERY, see ops/lib/pipeline_env.sh)
#   ops/pipeline.sh smoke [TAR]           selftests; the image pulled into staging (or the tar loaded, ops/staging_local.sh); ops/image_smoke.sh on the
#                                         new image and on BASELINE side by side: a check that passes on BASELINE and fails on the
#                                         new image stops here; router_smoke.py inside the new image
#   ops/pipeline.sh guest [TAR]           on the Docker host: pull the image by digest (or load the tar; `latest` is not moved: no stack changes), and
#                                         recreate guest `prueba` on the new build; then a person tries it (chat, a PDF, media, a QR)
#   ops/pipeline.sh canary TAR STACK      ONE stack on the new image, `latest` untouched: the image is pulled or loaded (tag build-<rev>), the stack's
#                                         persist dir is backed up to ~/backups/keep, the stack is recreated with a per-stack compose
#                                         override (pinned image + fixed hostname) and a marker ops/wake/<stack>.canary that keeps the
#                                         waker and every recreate on that image; prints how to undo
#   ops/pipeline.sh canary-undo STACK [--restore]
#                                         marker and override removed, the stack recreated on latest; --restore first puts the pre-canary
#                                         persist backup back in place (the canary's own data is kept as a tar beside it; the
#                                         dir is never moved: on a stack with an always-on space it is an NFS mount)
#   ops/pipeline.sh deploy [TAR] [stack...] [--include-canary]
#                                         origin has this commit, ops files (ops/deploy_ops.sh --apply), then
#                                         IMAGE_TAR=... ops/redeploy_router.sh: awake stacks get the update from the waker when idle.
#                                         Then the build is recorded: an entry in CHANGELOG.md and a line in BUILD_DIR/out/deploys.log.
#                                         A stack with a canary marker on the Docker host is skipped (one line each) and stays pinned to
#                                         its test build; the others get the deploy (the stacks named, or every stack in the host's
#                                         ops/wake/stacks.json). --include-canary ends those canaries (marker + override removed, backups
#                                         kept) after every check, so the deploy moves them to the new latest too
#   ops/pipeline.sh all                   build + smoke, then prints the guest and deploy commands (those need the operator's go)
#   ops/pipeline.sh prepare               build, smoke and guest of HEAD (committed, clean) WHILE the test battery of the same tree runs in the
#                                         background (PREPARE_SELFTEST_JOBS at a time, default the battery's own): smoke leaves the selftests to
#                                         it. A battery that fails discards the build (its files in BUILD_DIR/out removed, guest prueba back on
#                                         latest) and nothing is deployed. Then `git push` finds the pass already remembered and the deploy
#                                         stage, which always waits for the battery's pass of this exact tree first, goes straight on
#
# TAR is a build's tar or .digest file and defaults to the newest of them in BUILD_DIR/out: with a .digest (the build pushed to the
# registry) the hosts pull the image by digest, and the tar of the same revision, when there is one, is the fallback if the registry
# cannot be reached. BASELINE (an image tag in staging) defaults to the build the last successful
# deploy shipped (BUILD_DIR/out/DEPLOYED, written by the deploy stage), else the newest other committed tar (with a warning).
# Needs AIBRIDGE_HOST for guest, canary and deploy; it and REGISTRY may live in the untracked BUILD_DIR/pipeline.env (ops/lib/pipeline_env.sh).
# MIN_FREE_GB (25) is checked on the Docker host before the guest and canary stages bring an image.
# Every stage that touches the Docker host times its phases; the deploy writes them to BUILD_DIR/out/deploys.log (ops/deploy_log.py show).
# Hosts-only: when nothing that goes into the agent image changed since DEPLOYED (ops/change_kind.py), build and smoke skip the image and
# deploy only ships the ops files (no stack recreated, the bots untouched); IMAGE_FORCE=1 builds and deploys the image anyway.
set -uo pipefail
cd "$(dirname "$0")/.."
BUILD_DIR="${BUILD_DIR:-/var/lib/bridgeai-build}"
OUT="$BUILD_DIR/out"
SDOCKER="docker exec -i bridgeai-staging docker"
LOGS="$BUILD_DIR/logs"; mkdir -p "$LOGS"
. ops/lib/pipeline_env.sh && pipeline_env || exit 1
# A build is BUILD_DIR/out/aibridge-hermes-agent-<rev>.tar (docker-archive) and/or .digest (pushed to REGISTRY; holds sha256:<hex>).
rev_of() { basename "$1" | sed -e 's/\.tar$//' -e 's/\.digest$//' -e 's/^aibridge-hermes-agent-//'; }
builds() { ls -t "$OUT"/aibridge-hermes-agent-*.tar "$OUT"/aibridge-hermes-agent-*.digest 2>/dev/null; }
pick_tar() { local t="${1:-$(builds | head -1)}"; [ -f "$t" ] || { echo "no image build ${1:+$1 }(run: ops/pipeline.sh build, or pass the tar or .digest path)" >&2; return 1; }; echo "$t"; }
# A build is named by any of its files (or by the path without the extension): its tar, and the digest of its push when a registry is
# configured (no registry: the tar path, as before). Both look next to the file given, so a tar passed from elsewhere is used as is.
art_of() { local b="${1%.tar}"; echo "${b%.digest}"; }
tar_of() { local t; t="$(art_of "$1").tar"; [ -f "$t" ] && echo "$t"; return 0; }
digest_of() { local f d; f="$(art_of "$1").digest"; [ -n "$REGISTRY" ] && [ -f "$f" ] || return 0
  d=$(head -1 "$f"); [[ "$d" =~ ^sha256:[0-9a-f]{64}$ ]] && echo "$d"; return 0; }
check_tar() { (cd "$(dirname "$1")" && sha256sum -c --quiet "$(basename "$1").sha256") || { echo "$1 does not match its .sha256" >&2; return 1; }; }
# one phase line in this build's own phases file (build_local.sh starts it; the deploy copies it into deploys.log)
build_phase() { local f="$OUT/aibridge-hermes-agent-$1.phases"; shift
  [ -f "$f" ] && { grep -v " name=$1 " "$f" > "$f.tmp"; mv -f "$f.tmp" "$f"; }
  python3 ops/deploy_log.py phase "$f" "$@" 2>/dev/null || true; }

# Put aibridge-hermes-agent:build-<rev> on the Docker host WITHOUT moving latest (guest, canary): pulled by digest from the registry, or the
# tar loaded (and latest put back) when there is no pushed build or the pull fails and a tar exists.
host_get() {   # a build's file (pick_tar)
  local rev dig tar old t=$SECONDS
  rev=$(rev_of "$1"); dig=$(digest_of "$1")
  if [ -n "$dig" ]; then
    echo "pulling build-$rev on the Docker host by digest ${dig:0:19} (latest is not touched)..."
    if ssh "$AIBRIDGE_HOST" bash -s -- "$IMAGE_REPO@$dig" "$rev" <<'EOS'
set -eu
docker pull -q "$1" >/dev/null && docker tag "$1" "aibridge-hermes-agent:build-$2" && docker rmi "$1" >/dev/null
EOS
    then echo "pulled in $((SECONDS - t)) s"; return 0; fi
    tar=$(tar_of "$1")
    [ -n "$tar" ] || { echo "REGISTRY PULL FAILED ($IMAGE_REPO@$dig) and there is no tar of $rev to fall back to: check the registry, or rebuild with IMAGE_DELIVERY=tar" >&2; return 1; }
    echo "REGISTRY PULL FAILED ($IMAGE_REPO@$dig): falling back to $(basename "$tar")" >&2
  fi
  tar=$(tar_of "$1")
  [ -n "$tar" ] || { echo "no tar and no pushed build of $rev" >&2; return 1; }
  check_tar "$tar" || return 1
  echo "loading $(basename "$tar") on the Docker host (latest is put back afterwards)..."
  old=$(ssh "$AIBRIDGE_HOST" "docker image inspect -f '{{.Id}}' aibridge-hermes-agent:latest") || return 1
  ssh "$AIBRIDGE_HOST" "docker load" < "$tar" >/dev/null || { echo "docker load FAILED" >&2; ssh "$AIBRIDGE_HOST" "docker tag $old aibridge-hermes-agent:latest"; return 1; }
  ssh "$AIBRIDGE_HOST" "docker tag $old aibridge-hermes-agent:latest" || { echo "could not restore latest to $old: fix by hand before any recreate" >&2; return 1; }
}

# Put aibridge-hermes-agent:build-<rev> into staging: pulled by digest when the build was pushed, else the tar loaded.
staging_get() {   # a build's file
  local rev dig tar
  rev=$(rev_of "$1"); dig=$(digest_of "$1")
  if [ -n "$dig" ]; then
    ops/staging_local.sh pull "$IMAGE_REPO@$dig" "aibridge-hermes-agent:build-$rev" >/dev/null && return 0
    echo "could not pull $IMAGE_REPO@$dig into staging: trying the tar" >&2
  fi
  tar=$(tar_of "$1")
  [ -n "$tar" ] || { echo "no tar and no pushed build of $rev for staging" >&2; return 1; }
  ops/staging_local.sh load "$tar" >/dev/null
}
need_host() { : "${AIBRIDGE_HOST:?set AIBRIDGE_HOST=user@host of the Docker host}"; }
in_staging() { $SDOCKER image inspect "$1" >/dev/null 2>&1; }

# Hosts-only changes: when nothing that goes into the agent image changed since the build production runs (BUILD_DIR/out/DEPLOYED), there is
# no image to build, smoke or ship, and no stack to recreate: the bots are not touched. ops/change_kind.py decides from the files (the
# Dockerfile's COPY sources). IMAGE_FORCE=1 builds and deploys the image anyway. A missing DEPLOYED or a git error means "changed".
image_unchanged() {
  [ "${IMAGE_FORCE:-0}" = 1 ] && return 1
  local prev; prev=$(cat "$OUT/DEPLOYED" 2>/dev/null) || return 1
  [ -n "$prev" ] || return 1
  python3 ops/change_kind.py image-changed "$prev" HEAD >/dev/null 2>&1; [ $? -eq 1 ]
}

stage_build() {
  if image_unchanged; then
    echo "build: nothing that goes into the image changed since $(cat "$OUT/DEPLOYED") (deployed): no build; the deploy is hosts-only (IMAGE_FORCE=1 builds anyway)"
    return 0
  fi
  ops/build_local.sh --log || { echo "build FAILED" >&2; exit 1; }
}

stage_smoke() {
  local tar new base btar s brev t_smoke=$SECONDS
  if [ -z "${1:-}" ] && image_unchanged; then   # no image to try: the selftests still cover the hosts' code
    ops/run_selftests.sh >"$LOGS/selftests-$(git rev-parse --short HEAD).log" 2>&1 || { echo "selftests FAILED" >&2; exit 1; }
    echo "smoke: no image change since $(cat "$OUT/DEPLOYED"): selftests ok, no image to try"
    return 0
  fi
  tar=$(pick_tar "${1:-}") || exit 1; new="aibridge-hermes-agent:build-$(rev_of "$tar")"
  if [ "${SMOKE_SELFTESTS:-1}" = 0 ]; then   # ops/pipeline.sh prepare: the battery runs beside this stage, and the deploy waits for its pass
    echo "selftests: left to the battery running beside (ops/pipeline.sh prepare); the deploy stage waits for its pass"
  else
    ops/run_selftests.sh >"$LOGS/selftests-$(rev_of "$tar").log" 2>&1 || { echo "selftests FAILED (log: $LOGS/selftests-$(rev_of "$tar").log)" >&2; exit 1; }
    echo "selftests: ok"
    grep -E '^  [^ ]+: WARN ' "$LOGS/selftests-$(rev_of "$tar").log" | sed 's/^  /selftests early warning: /' || true   # run_selftests.sh lists them
  fi
  ops/staging_local.sh up >/dev/null || exit 1
  staging_get "$tar" || { echo "could not bring $(basename "$tar") into staging" >&2; exit 1; }   # always: a -dirty tag names no content
  base="${BASELINE:-}"
  if [ -n "$base" ]; then
    in_staging "$base" || { echo "BASELINE $base is not an image in staging" >&2; exit 1; }
  else
    brev=""
    if [ -f "$OUT/DEPLOYED" ]; then
      brev=$(cat "$OUT/DEPLOYED")
      [ -n "$(tar_of "$OUT/aibridge-hermes-agent-$brev")$(digest_of "$OUT/aibridge-hermes-agent-$brev")" ] || in_staging "aibridge-hermes-agent:build-$brev" || brev=""
    fi
    if [ -z "$brev" ]; then
      btar=$(builds | grep -v -e "-dirty\.\(tar\|digest\)$" -e "aibridge-hermes-agent-$(rev_of "$tar")\." | head -1)
      [ -n "$btar" ] && brev=$(rev_of "$btar") && echo "warning: no record of the deployed build ($OUT/DEPLOYED): comparing with $(basename "$btar")" >&2
    fi
    [ -n "$brev" ] || { echo "no baseline: set BASELINE=<image tag in staging>" >&2; exit 1; }
    base="aibridge-hermes-agent:build-$brev"
    in_staging "$base" || staging_get "$OUT/aibridge-hermes-agent-$brev" || exit 1
  fi
  [ "$base" != "$new" ] || { echo "the baseline is the image under test ($new): set BASELINE" >&2; exit 1; }
  echo "smoke: $new against $base"
  s="$LOGS/smoke-$(rev_of "$tar")"
  local bl=() pb pn rb rn
  [ -d "$BUILD_DIR/dl/blender-5.3.0-linux-x64" ] && bl=(BLENDER_DIR=/build/dl/blender-5.3.0-linux-x64)
  env "${bl[@]}" DOCKER="$SDOCKER" ops/image_smoke.sh "$base" >"$s.base.txt" 2>&1 & pb=$!
  env "${bl[@]}" DOCKER="$SDOCKER" ops/image_smoke.sh "$new" >"$s.new.txt" 2>&1 & pn=$!
  wait $pb; rb=$?; wait $pn; rn=$?
  [ $rn -ne 2 ] || { echo "the smoke run of $new broke before the end (see $s.new.txt)" >&2; exit 1; }
  [ $rb -ne 2 ] || { echo "the smoke run of the baseline broke before the end (see $s.base.txt)" >&2; exit 1; }
  grep -q '^ok' "$s.base.txt" || { echo "the baseline passed no check: not a usable comparison ($s.base.txt)" >&2; exit 1; }
  grep -E '^(os|image) ' "$s.new.txt"
  local reg
  # a check that passes on the baseline must pass on the new image (a missing line counts as a failure)
  # and a check that fails on the new image must also fail on the baseline (a new check that fails is a regression too)
  reg=$(awk 'NR==FNR { if ($1=="ok") want[$2]=1; if ($1=="FAIL") old[$2]=1; next }
             $1=="ok" { got[$2]=1 } $1=="FAIL" && !old[$2] { print "  " $2 " (fails only on the new image)" }
             END { for (k in want) if (!got[k]) print "  " k }' "$s.base.txt" "$s.new.txt" | sort -u)
  echo "checks: $(grep -c '^ok' "$s.new.txt") ok, $(grep -c '^FAIL' "$s.new.txt") FAIL (baseline: $(grep -c '^FAIL' "$s.base.txt") FAIL); full lists in $s.{base,new}.txt"
  awk 'NR==FNR { if ($1=="FAIL") old[$2]=1; next } $1=="FAIL" { if (old[$2]) print "  known (fails on the baseline too): " $2 }' "$s.base.txt" "$s.new.txt"
  [ -z "$reg" ] || { echo "REGRESSION (passes on $base, not on $new):"; echo "$reg"; exit 1; }
  $SDOCKER run --rm -i --network none --entrypoint python3 "$new" - < router_smoke.py | tail -1 | grep -q "all ok" \
    || { echo "router_smoke FAILED in $new" >&2; exit 1; }
  echo "router_smoke: ok"
  build_phase "$(rev_of "$tar")" smoke $((SECONDS - t_smoke))
  echo "smoke: PASS"
}

stage_guest() {
  need_host
  local tar rev
  tar=$(pick_tar "${1:-}") || exit 1; rev=$(rev_of "$tar")
  case "$tar" in *.tar) check_tar "$tar" || exit 1;; esac
  local free; free=$(ssh "$AIBRIDGE_HOST" "df -BG --output=avail / | tail -1 | tr -dc 0-9") || exit 1
  [ "${free:-0}" -ge "${MIN_FREE_GB:-25}" ] || { echo "only ${free} GB free on the Docker host (need ${MIN_FREE_GB:-25}): free some first" >&2; exit 1; }
  echo "bringing build-$rev to the Docker host (${free} GB free; latest is not moved: no stack changes)..."
  host_get "$tar" || exit 1
  ssh "$AIBRIDGE_HOST" "bash -s" <<EOS || { echo "guest stage FAILED" >&2; exit 1; }
set -o pipefail
cd ~/aibridge || exit 1
# held until this stage's checks end: otherwise the waker puts a guest started outside it back to sleep at once (it manages guest-prueba)
exec 9>ops/wake/guest-prueba.recreate.lock; flock -w 600 9 || { echo "guest-prueba: another recreate holds its lock"; exit 1; }
rm -f ops/wake/guest-prueba.guest_stage_ok   # written below only once this build answered /health (the deploy's guest_booted reads it)
printf 'services:\n  hermes:\n    image: aibridge-hermes-agent:build-$rev\n' > guests/prueba/image.override.yml
NR=; [ -e guests/prueba/nonroot ] && NR="-f guests/nonroot.override.yml"   # the guest runs as the unprivileged uid (ops/stack_nonroot.sh)
[ -e guests/prueba/credproxy/credproxy.env ] && NR="\$NR -f guests/credproxy.override.yml"   # the credential proxy (ops/credproxy.py)
docker compose -p guest-prueba -f guests/docker-compose.guest.yml -f guests/prueba/image.override.yml \$NR --env-file guests/prueba/.env up -d 2>&1 | tail -1 || exit 1
[ "\$(docker inspect -f '{{.Config.Image}}' guest-prueba)" = aibridge-hermes-agent:build-$rev ] || { echo "guest-prueba is not on build-$rev"; exit 1; }
ok=0; for i in \$(seq 1 60); do docker exec guest-prueba sh -c 'curl -fsS -m 3 http://127.0.0.1:8642/health' >/dev/null 2>&1 && { ok=1; break; }; sleep 5; done
[ \$ok = 1 ] || { echo "guest-prueba did not answer /health in 5 minutes:"; docker logs --tail 30 guest-prueba 2>&1; exit 1; }
echo "build-$rev \$(docker inspect -f '{{.Image}}' guest-prueba)" > ops/wake/guest-prueba.guest_stage_ok
docker inspect -f 'guest-prueba {{.State.Status}} {{.Config.Image}}' guest-prueba
EOS
  echo "guest prueba runs build-$rev and answers /health. Try it as a person: a normal chat, a document (PDF in and out), an image or video, a QR."
  echo "If the waker manages it (guest-prueba in stacks.json) it goes back to sleep now; a Telegram message wakes it on build-$rev."
  echo "The deploy stage puts the guest back on latest; by hand:"
  echo "  ssh \$AIBRIDGE_HOST 'cd ~/aibridge && rm guests/prueba/image.override.yml && NR=; [ ! -e guests/prueba/nonroot ] || NR=1; CP=; [ ! -e guests/prueba/credproxy/credproxy.env ] || CP=1; docker compose -p guest-prueba -f guests/docker-compose.guest.yml \${NR:+-f guests/nonroot.override.yml} \${CP:+-f guests/credproxy.override.yml} --env-file guests/prueba/.env up -d'"
}

# The image id guest prueba runs when the guest stage put it on build-<rev>, saw it answer /health on it (its note guest_stage_ok names
# that build and image) and the waker manages it (empty otherwise): the deploy then does not recreate it again (PIPELINE.md, "Deploy
# stage"). A guest stage that FAILED leaves its override but no note: that guest is recreated and checked as before, never vouched for.
guest_booted() {   # rev
  ssh "$AIBRIDGE_HOST" bash -s -- "$1" 2>/dev/null <<'EOS'
cd ~/aibridge 2>/dev/null || exit 0
grep -q '"guest-prueba"' ops/wake/stacks.json 2>/dev/null || exit 0
grep -qxF "    image: aibridge-hermes-agent:build-$1" guests/prueba/image.override.yml 2>/dev/null || exit 0
a=$(docker inspect -f '{{.Image}}' guest-prueba 2>/dev/null) && b=$(docker image inspect -f '{{.Id}}' "aibridge-hermes-agent:build-$1" 2>/dev/null) \
  && [ -n "$a" ] && [ "$a" = "$b" ] && grep -qxF "build-$1 $a" ops/wake/guest-prueba.guest_stage_ok 2>/dev/null && echo "$a"
exit 0
EOS
}
# Guest prueba back on latest, the override of the guest stage removed. MODE:
#   deploy   a guest the waker manages was handled by redeploy_router.sh like any stack: only the override goes; one it does not manage is
#            started again on latest (compose)
#   skipped  ID: the deploy left it out because the guest stage booted it on ID: when latest is now ID it is only recorded (booted_image, the
#            waker's first-boot estimate; any older update note dropped), else it is recreated
#   discard  the build is thrown away (prepare: the battery failed): recreated on latest
# A recreate refused because the guest is awake (exit 3) leaves the waker an update note, as redeploy_router.sh does.
guest_to_latest() {   # mode [id]
  ssh "$AIBRIDGE_HOST" bash -s -- "$1" "${2:-}" <<'EOS'
MODE=$1; ID=$2
cd ~/aibridge || exit 1
rm -f guests/prueba/image.override.yml ops/wake/guest-prueba.guest_stage_ok
if ! grep -q '"guest-prueba"' ops/wake/stacks.json 2>/dev/null; then
  NR=; [ ! -e guests/prueba/nonroot ] || NR='-f guests/nonroot.override.yml'
  [ ! -e guests/prueba/credproxy/credproxy.env ] || NR="$NR -f guests/credproxy.override.yml"
  docker compose -p guest-prueba -f guests/docker-compose.guest.yml $NR --env-file guests/prueba/.env up -d 2>&1 | tail -1
  exit "${PIPESTATUS[0]}"
fi
[ "$MODE" = deploy ] && exit 0
lat=$(docker image inspect -f '{{.Id}}' aibridge-hermes-agent:latest) || exit 1
if [ "$MODE" = skipped ] && [ -n "$ID" ] && [ "$lat" = "$ID" ] && [ "$(docker inspect -f '{{.Image}}' guest-prueba 2>/dev/null)" = "$ID" ]; then
  printf '%s\n' "$ID" > ops/wake/guest-prueba.booted_image.tmp && mv -f ops/wake/guest-prueba.booted_image.tmp ops/wake/guest-prueba.booted_image
  rm -f ops/wake/guest-prueba.update_pending
  echo "guest-prueba: runs latest already (${ID:7:12}, booted by the guest stage): not recreated"
  exit 0
fi
[ "$MODE" = skipped ] && echo "guest-prueba: latest is not the image the guest stage booted: recreating it"
ops/recreate_hermes.sh guest-prueba </dev/null 2>&1 | tail -3; rc=${PIPESTATUS[0]}
if [ "$rc" = 3 ]; then
  printf '{"image": "sha256:%s", "ts": %s}\n' "$(echo "$lat" | cut -c8-19)" "$(date +%s)" > ops/wake/guest-prueba.update_pending.tmp \
    && mv -f ops/wake/guest-prueba.update_pending.tmp ops/wake/guest-prueba.update_pending \
    && echo "guest-prueba is awake: the waker puts it on latest when it is idle (update note written)"
  exit 0
fi
exit "$rc"
EOS
}

# After a deploy went through: the changelog entry (aibridge/CHANGELOG.md, which stays in the development repository; what the build brought, from the commits since the revision it replaced) and
# one line in the private deploy log next to the tars (which image, which host, which stacks were left to the waker). The changelog is
# left changed in the tree on purpose: commit it with the next change. A failure here never fails the deploy.
record_build() {   # prev rev rc [deploy id] [phases file] [delivery] [recreate limits "k=v k=v"]
  local prev="$1" rev="$2" rc="$3" dep_id="${4:-}" phases="${5:-}" delivery="${6:-}" lim="${7:-}" image pend note=""
  image=$(ssh "$AIBRIDGE_HOST" "docker image inspect -f '{{.Id}}' aibridge-hermes-agent:latest" 2>/dev/null | sed 's/^sha256://' | cut -c1-12)
  pend=$(ssh "$AIBRIDGE_HOST" 'cd ~/aibridge && for f in ops/wake/*.update_pending; do [ -e "$f" ] && basename "$f" .update_pending; done' 2>/dev/null | tr '\n' ' ')
  [ "$rc" -eq 3 ] && note="Some stacks were awake and update when idle"
  python3 ops/changelog.py add --rev "$rev" ${prev:+--prev "$prev"} ${image:+--image "$image"} ${note:+--note "$note"} \
    || echo "changelog: could not record $rev (the deploy itself went through)" >&2
  # the classic line (unchanged up to rc=), with the deploy's counts and total between rc= and pending=, after the deploy's phase lines
  if [ -n "$dep_id" ] && python3 ops/deploy_log.py finish "$OUT/deploys.log" --id "$dep_id" --build "$rev" --phases "$phases" \
       --rev-line "rev=$rev prev=${prev:-none} image=${image:-?} host=$AIBRIDGE_HOST rc=$rc" --pending "$pend" delivery="$delivery" $lim; then
    return 0
  fi
  printf '%s rev=%s prev=%s image=%s host=%s rc=%s pending=%s\n' "$(date -Is)" "$rev" "${prev:-none}" "${image:-?}" "$AIBRIDGE_HOST" "$rc" "${pend:-none}" >> "$OUT/deploys.log"
  return 0
}

# The hosts-only deploy: the ops files (ops/deploy_ops.sh --apply), the deploy log and a changelog entry; no image, no recreate, DEPLOYED
# unchanged (it still names the image production runs, the next smoke's baseline). Same checks as a full deploy: committed and pushed.
# The close of the round (ops/closing.py): repos, the deploy's rc, after_batch, and a wait until the machines sleep, read from the wake
# service (never an ssh into them). CLOSE=0 skips it, CLOSE_WAIT_MIN (25) bounds the wait; it never changes the deploy's own rc.
closing() {
  [ "${CLOSE:-1}" = 0 ] && return 0
  # CLOSE_WAIT=1 waits here as before; by default the sleep is watched by a detached process (closing.py --sleep-later)
  BUILD_DIR="$BUILD_DIR" python3 ops/closing.py --deploy-rc "$1" --wait-min "${CLOSE_WAIT_MIN:-25}" $([ "${CLOSE_WAIT:-0}" = 1 ] || echo --sleep-later) \
    || echo "(the close found NEW failures: above)"
}

# The deploy never starts before the test battery passed for this exact tree: a pass remembered by ops/run_selftests.sh (the pre-push hook's,
# or the battery `prepare` ran beside build, smoke and guest) answers at once; a battery of this tree still running is waited for (its lane
# lock), then its pass is read; no pass at all runs the battery here. Checked before anything is logged or touched on the host.
battery_gate() {
  local log; log="$LOGS/selftests-$(git rev-parse --short HEAD).log"
  echo "deploy: the test battery of this tree (a pass already remembered answers at once; one still running is waited for)..."
  ops/run_selftests.sh >"$log.gate" 2>&1 197>&- || { echo "the test battery did not pass for this tree (log: $log.gate): not deploying" >&2; exit 1; }
  tail -1 "$log.gate" | sed 's/^/deploy: /'
}
# The recreate limits of this deploy (DEPLOY_MAX_INFLIGHT, DEPLOY_LOAD_PER_CPU as ops/deploy_sched.py reads them): on the console and on the
# deploy's start and end lines in deploys.log, so a trial of other values shows in the log.
# The remote whose main a deploy is checked against. A public copy of this repo is an export with its own history (ops/export_public.py):
# the checkout that deploys then names the remote where the development history lives: git config bridgeai.deployRemote <name>.
deploy_remote() { git config bridgeai.deployRemote || echo origin; }
sched_limits() { python3 -B ops/deploy_sched.py --limits 2>/dev/null; return 0; }   # -B: no __pycache__ in the tree

# A deploy never takes production back to older code by accident: HEAD must contain the commit of the build production runs
# (BUILD_DIR/out/DEPLOYED). Being in origin/main is not enough: a stale checkout is in origin/main too. A rollback on purpose says so with
# ALLOW_OLDER_THAN_DEPLOYED=1. No DEPLOYED (a first deploy) passes; a DEPLOYED commit this repo does not know (after a fetch) refuses, as it
# cannot be compared. Called after the fetch of origin.
not_older_than_deployed() {   # rev
  local dep; dep=$(cat "$OUT/DEPLOYED" 2>/dev/null) || return 0
  [ -n "$dep" ] || return 0
  if [ -n "${ALLOW_OLDER_THAN_DEPLOYED:-}" ]; then
    echo "deploy: ALLOW_OLDER_THAN_DEPLOYED is set: $1 is not checked against the build production runs ($dep)" >&2; return 0
  fi
  if git merge-base --is-ancestor "$dep" HEAD 2>/dev/null; then return 0; fi
  echo "deploy refused: $1 does not contain $dep, the build production runs (this tree is older, or $dep is not in this repository: fetch and update the checkout)." >&2
  echo "  a rollback on purpose: ALLOW_OLDER_THAN_DEPLOYED=1 ops/pipeline.sh deploy ..." >&2
  return 1
}

stage_deploy_hosts() {
  local rev dep_id phases t_dep=$SECONDS t
  rev=$(git rev-parse --short HEAD)
  [ -z "$(git status --porcelain -- .)" ] || { echo "the working tree differs from HEAD: commit or stash first" >&2; exit 1; }
  git fetch -q "$(deploy_remote)" && git merge-base --is-ancestor HEAD "$(deploy_remote)/main" || { echo "$(deploy_remote)/main does not have $rev yet: push first" >&2; exit 1; }
  not_older_than_deployed "$rev" || exit 1
  battery_gate
  echo "deploy: nothing that goes into the image changed since $(cat "$OUT/DEPLOYED"): hosts only (no image, no stack recreated)"
  dep_id="$(date +%Y%m%d-%H%M%S)-$rev"; phases="$(mktemp)"
  python3 ops/deploy_log.py start "$OUT/deploys.log" --id "$dep_id" --build "$rev" delivery=hosts-only || true
  t=$SECONDS
  if ! AIBRIDGE_HOST="$AIBRIDGE_HOST" ops/deploy_ops.sh --apply; then
    python3 ops/deploy_log.py finish "$OUT/deploys.log" --id "$dep_id" --build "$rev" --phases "$phases" rc=1 delivery=hosts-only || true
    rm -f "$phases"; exit 1
  fi
  python3 ops/deploy_log.py phase "$phases" deploy_ops $((SECONDS - t)) || true
  python3 ops/deploy_log.py phase "$phases" total $((SECONDS - t_dep)) || true
  python3 ops/changelog.py add --rev "$rev" --note "Hosts only: nothing that goes into the image changed, no stack was recreated" \
    || echo "changelog: could not record $rev" >&2
  python3 ops/deploy_log.py finish "$OUT/deploys.log" --id "$dep_id" --build "$rev" --phases "$phases" \
    --rev-line "rev=$rev prev=$(cat "$OUT/DEPLOYED") image=unchanged host=$AIBRIDGE_HOST rc=0" --pending "" delivery=hosts-only || true
  rm -f "$phases"
  echo "hosts-only deploy of $rev done (a changed waker.py or unit needs its restart: see ops/deploy_ops.sh's output above)"
  closing 0
}

stage_deploy() {
  need_host
  if [ $# -eq 0 ] && image_unchanged; then stage_deploy_hosts; return; fi
  local inc=0 a args=()
  for a in "$@"; do if [ "$a" = --include-canary ]; then inc=1; else args+=("$a"); fi; done
  set -- "${args[@]}"
  local tar; tar=$(pick_tar "${1:-}") || exit 1; shift || true
  local rev; rev=$(rev_of "$tar")
  # A canary stack is pinned to a test build on purpose: a deploy never silently overrides it. Without --include-canary the deploy
  # goes to every other stack and leaves the canaries pinned; with it the canaries are ended below, once every other check has passed.
  local canaries c s
  canaries=$(canary_list) || { echo "could not read the canary markers on the Docker host: not deploying" >&2; exit 1; }
  if [ -n "$canaries" ] && [ $inc -eq 0 ]; then
    local want=("$@") keep=() cimg
    if [ ${#want[@]} -eq 0 ]; then   # the list redeploy_router.sh would use without stacks: every stack the waker knows
      mapfile -t want < <(ssh "$AIBRIDGE_HOST" 'python3 -c "import json; [print(s[\"name\"]) for s in json.load(open(\"aibridge/ops/wake/stacks.json\"))[\"stacks\"]]"')
      [ ${#want[@]} -gt 0 ] || { echo "could not read the stack list from the VM's ops/wake/stacks.json" >&2; exit 1; }
    fi
    for s in "${want[@]}"; do
      cimg=$(awk -v s="$s" '$1 == s { print $2; exit }' <<<"$canaries")
      if awk -v s="$s" '$1 == s { f = 1 } END { exit !f }' <<<"$canaries"; then
        echo "$s: canary on ${cimg:-an unknown image}, left pinned; end it with ops/pipeline.sh canary-undo $s [--restore]"
      else
        keep+=("$s")
      fi
    done
    [ ${#keep[@]} -gt 0 ] || { echo "nothing to deploy: every requested stack is under canary (end one with ops/pipeline.sh canary-undo <stack> [--restore])" >&2; exit 1; }
    set -- "${keep[@]}"
  fi
  case "$rev" in *-dirty) echo "$tar was built from uncommitted changes: commit, rebuild, then deploy" >&2; exit 1;; esac
  [ "$(git rev-parse --short HEAD)" = "$rev" ] || { echo "HEAD is $(git rev-parse --short HEAD) but the tar is $rev: deploy the tar of this commit" >&2; exit 1; }
  [ -z "$(git status --porcelain -- .)" ] || { echo "the working tree differs from HEAD (redeploy_router.sh ships working-tree files): commit or stash first" >&2; exit 1; }
  git fetch -q "$(deploy_remote)" && git merge-base --is-ancestor HEAD "$(deploy_remote)/main" \
    || { echo "$(deploy_remote)/main does not have $rev yet: push first (git push $(deploy_remote) main)" >&2; exit 1; }
  not_older_than_deployed "$rev" || exit 1
  while read -r c _; do [ -z "$c" ] || valid_stack "$c" || { echo "odd canary marker name '$c': not deploying" >&2; exit 1; }; done <<<"$canaries"
  battery_gate
  # From here it is a deploy: its start, every phase and its end go to deploys.log (ops/deploy_log.py; `ops/deploy_log.py show` reads it).
  local dep_id phases delivery=tar dig t_dep=$SECONDS t lim
  dep_id="$(date +%Y%m%d-%H%M%S)-$rev"; phases="$(mktemp)"
  dig=$(digest_of "$tar"); [ -n "$dig" ] && delivery=registry
  lim=$(sched_limits); [ -n "$lim" ] && echo "deploy: recreate limits $lim"
  python3 ops/deploy_log.py start "$OUT/deploys.log" --id "$dep_id" --build "$rev" delivery="$delivery" $lim || true
  grep -h "name=" "$OUT/aibridge-hermes-agent-$rev.phases" >> "$phases" 2>/dev/null   # the build's own phases (build, push, smoke)
  deploy_failed() {   # rc: the deploy-end line, the phases so far
    python3 ops/deploy_log.py phase "$phases" total $((SECONDS - t_dep)) || true
    python3 ops/deploy_log.py finish "$OUT/deploys.log" --id "$dep_id" --build "$rev" --phases "$phases" rc="$1" delivery="$delivery" $lim || true
    rm -f "$phases"
  }
  t=$SECONDS
  AIBRIDGE_HOST="$AIBRIDGE_HOST" ops/deploy_ops.sh --apply || { deploy_failed 1; exit 1; }
  python3 ops/deploy_log.py phase "$phases" deploy_ops $((SECONDS - t)) || true
  # Only with --include-canary, at the last moment before redeploy_router.sh (which refuses a stack with a marker): a failed
  # deploy_ops.sh or selftest ends no canary.
  if [ -n "$canaries" ] && [ $inc -eq 1 ]; then
    while read -r c _; do   # ssh -n: without it ssh reads the rest of the list from stdin and only the first canary ends
      ssh -n "$AIBRIDGE_HOST" "cd ~/aibridge && rm -f ops/wake/$c.canary stacks/$c/canary.override.yml" || { deploy_failed 1; exit 1; }
      echo "--include-canary: canary of $c ended (marker and override removed; its pre-canary backup stays in ~/backups/keep); the deploy moves it to the new latest"
    done <<<"$canaries"
  fi
  # The image: pulled by digest when the build was pushed (its tar, if any, is the fallback should the registry not answer), else the tar.
  local itar; itar=$(tar_of "$tar")
  [ -n "$dig" ] || [ -n "$itar" ] || { echo "no tar and no pushed build of $rev" >&2; deploy_failed 1; exit 1; }
  # The guest stage already booted this very build on guest prueba (its container runs the image of build-<rev>): the deploy does not
  # recreate it a second time. It is left out of redeploy_router.sh's list and checked against the new latest below.
  local gskip; gskip=$(guest_booted "$rev")
  if [ -n "$gskip" ]; then
    local all=("$@") rest=()
    [ ${#all[@]} -gt 0 ] || mapfile -t all < <(ssh "$AIBRIDGE_HOST" 'python3 -c "import json; [print(s[\"name\"]) for s in json.load(open(\"aibridge/ops/wake/stacks.json\"))[\"stacks\"]]"')
    for s in "${all[@]}"; do [ "$s" = guest-prueba ] || rest+=("$s"); done
    if [ ${#rest[@]} -gt 0 ] && [ ${#rest[@]} -lt ${#all[@]} ]; then
      set -- "${rest[@]}"
      echo "guest-prueba: the guest stage already booted build-$rev on it (image ${gskip:7:12}): not recreated a second time"
    else
      gskip=""   # asked for alone, or not in the list: as before
    fi
  fi
  DEPLOY_PHASES="$phases" IMAGE_DIGEST="$dig" IMAGE_REPO="${IMAGE_REPO:-}" IMAGE_REV="$rev" IMAGE_TAR="$itar" AIBRIDGE_HOST="$AIBRIDGE_HOST" \
    ops/redeploy_router.sh "$@"; local rc=$?
  # The guest always follows latest, also when an earlier failed deploy already removed the override.
  t=$SECONDS
  if [ -n "$gskip" ]; then
    guest_to_latest skipped "$gskip" || true
  else
    # A guest the waker manages (guest-prueba in stacks.json) was already handled by redeploy_router.sh like any stack (recreated if asleep,
    # an update note if awake): only the override goes. Starting it here would only make the waker stop it again.
    guest_to_latest deploy || true
  fi
  python3 ops/deploy_log.py phase "$phases" guest $((SECONDS - t)) || true
  [ $rc -eq 3 ] && echo "awake stacks were skipped: the waker applies their update when they are idle (ops/wake/*.update_pending)"
  grep -q ' name=load ' "$phases" && delivery=tar   # the registry did not answer and the tar was loaded instead
  if [ $rc -eq 0 ] || [ $rc -eq 3 ]; then
    local prev; prev=$(cat "$OUT/DEPLOYED" 2>/dev/null || true)
    echo "$rev" > "$OUT/DEPLOYED"   # the next smoke compares against what production runs
    python3 ops/deploy_log.py phase "$phases" total $((SECONDS - t_dep)) || true
    record_build "$prev" "$rev" "$rc" "$dep_id" "$phases" "$delivery" "$lim"
    rm -f "$phases"
  else
    deploy_failed "$rc"
  fi
  echo "deploy log: python3 ops/deploy_log.py show   (phases of this deploy, BUILD_DIR/out/deploys.log)"
  if [ $rc -eq 0 ] || [ $rc -eq 3 ]; then closing "$rc"; fi
  return $rc
}

# ---- canary: one stack on a test build (see PIPELINE.md, "Canary")
valid_stack() { [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9_-]*$ && "$1" != user50 ]]; }
# "<stack> <pinned image>" for every canary marker on the Docker host (nothing when there is none); fails when the host cannot be read
canary_list() {
  ssh "$AIBRIDGE_HOST" 'cd ~/aibridge/ops/wake 2>/dev/null && for f in *.canary; do [ -e "$f" ] || continue; printf "%s %s\n" "${f%.canary}" "$(tr -d "\n" < "$f" | sed -n "s/.*\"image\": *\"\([^\"]*\)\".*/\1/p")"; done; true'
}

stage_canary() {
  need_host
  [ $# -eq 2 ] || { echo "usage: ops/pipeline.sh canary <tar> <stack>" >&2; exit 1; }
  local tar stack rev pre free persist_mb
  tar=$(pick_tar "$1") || exit 1; stack="$2"; rev=$(rev_of "$tar")
  valid_stack "$stack" || { echo "bad stack name '$stack' (user50, the main instance, has no per-stack compose and cannot be a canary)" >&2; exit 1; }
  [[ "$rev" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "cannot take a revision out of the tar name $tar" >&2; exit 1; }
  case "$tar" in *.tar) check_tar "$tar" || exit 1;; esac
  case "$rev" in *-dirty) echo "warning: $tar was built from uncommitted changes (a canary may be, a deploy may not)" >&2;; esac
  # Everything that can be refused is refused before the stack is touched: the stack, an earlier canary, a host whose recreate script and
  # waker do not know canaries yet (ops/deploy_ops.sh --apply, then restart the waker), the persist size for the disk guard.
  pre=$(ssh "$AIBRIDGE_HOST" bash -s -- "$stack" "${CANARY_SKIP_WAKER_CHECK:-0}" 2>&1 <<'EOS'
S=$1; SKIP=$2
cd ~/aibridge || { echo "no ~/aibridge on the Docker host"; exit 1; }
[ -f "stacks/$S/.env" ] && [ -d "stacks/$S/persist" ] || { echo "no stack $S here (stacks/$S/.env or its persist dir is missing)"; exit 1; }
docker inspect -f '{{.Id}}' "stack-$S-hermes" >/dev/null 2>&1 || { echo "no container stack-$S-hermes: create the stack first"; exit 1; }
[ ! -e "ops/wake/$S.canary" ] || { echo "$S is already under canary: ops/pipeline.sh canary-undo $S first"; exit 1; }
grep -q canary ops/recreate_hermes.sh && grep -q canary_pinned ops/wake/waker.py \
  || { echo "the Docker host's recreate_hermes.sh / waker.py do not know canaries: commit, ops/deploy_ops.sh --apply, restart the waker, then retry"; exit 1; }
if [ "$SKIP" != 1 ]; then
  export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
  since=$(systemctl --user show aibridge-waker -p ActiveEnterTimestamp --value 2>/dev/null)
  if [ -n "$since" ]; then
    [ "$(date -d "$since" +%s 2>/dev/null || echo 0)" -ge "$(stat -c %Y ops/wake/waker.py)" ] \
      || { echo "the waker started before its waker.py was updated: restart it (systemctl --user restart aibridge-waker, when no stack is waking) so it honours the canary, then retry (CANARY_SKIP_WAKER_CHECK=1 skips this check)"; exit 1; }
  else
    echo "note: could not read the waker's start time: make sure it runs the current waker.py"
  fi
fi
mb=$(docker run --rm -v "$PWD/stacks/$S/persist:/p:ro" --entrypoint du aibridge-hermes-agent:latest -sm /p 2>/dev/null | cut -f1)
[ -n "$mb" ] || { echo "could not measure stacks/$S/persist"; exit 1; }
echo "persist_mb=$mb"
EOS
  ) || { echo "$pre" >&2; exit 1; }
  grep -v '^persist_mb=' <<<"$pre"
  persist_mb=$(sed -n 's/^persist_mb=//p' <<<"$pre" | tail -1)
  free=$(ssh "$AIBRIDGE_HOST" "df -BG --output=avail / | tail -1 | tr -dc 0-9") || exit 1
  [ "${free:-0}" -ge $(( ${MIN_FREE_GB:-25} + (persist_mb + 1023) / 1024 )) ] \
    || { echo "only ${free} GB free on the Docker host (need ${MIN_FREE_GB:-25} plus the ${persist_mb} MB backup): free some first" >&2; exit 1; }
  echo "bringing build-$rev to the Docker host (${free} GB free; latest is not moved)..."
  host_get "$tar" || exit 1
  ssh "$AIBRIDGE_HOST" bash -s -- "$stack" "$rev" <<'EOS' || { echo "canary stage FAILED" >&2; exit 1; }
set -uo pipefail
S=$1; REV=$2
cd ~/aibridge || exit 1
PIN="aibridge-hermes-agent:build-$REV"; C="stack-$S-hermes"; PERSIST="$PWD/stacks/$S/persist"
docker image inspect "$PIN" >/dev/null 2>&1 || { echo "$PIN is not on the host after the pull or load"; exit 1; }
RID=$(docker image inspect -f '{{.Id}}' aibridge-hermes-agent:latest) || exit 1   # throwaway readers use the image every stack already has
KEEP="$HOME/backups/keep"; BK="$KEEP/$S-pre-canary-$REV-$(date +%Y%m%d-%H%M).tar.gz"
MARK="ops/wake/$S.canary"; OVR="stacks/$S/canary.override.yml"
LIST=$(mktemp); trap 'rm -f "$LIST"' EXIT
drop() { rm -f "$MARK" "$MARK.tmp" "$OVR" "$OVR.tmp" "$BK.part"; echo "canary NOT started: marker and override removed; $S is stopped on latest, the waker starts it as usual" >&2; }
mkdir -p "$KEEP" || exit 1
# the marker first: from here the waker plans no update for the stack, and every recreate puts the override on
printf 'services:\n  hermes:\n    image: %s\n    hostname: %s\n' "$PIN" "$S" > "$OVR.tmp" && mv -f "$OVR.tmp" "$OVR" \
  && printf '{"image": "%s", "rev": "%s", "ts": %s, "backup": "%s"}\n' "$PIN" "$REV" "$(date +%s)" "$BK" > "$MARK.tmp" && mv -f "$MARK.tmp" "$MARK" \
  || { drop; exit 1; }
if [ "$(docker inspect -f '{{.State.Running}}' "$C")" = true ]; then
  echo "stopping $C gracefully (it flushes its state first; up to 60 s)..."
  docker stop "$C" >/dev/null || { drop; exit 1; }
fi
[ "$(docker inspect -f '{{.State.Running}}' "$C")" = false ] || { echo "$C is still running"; drop; exit 1; }
# the files are root-owned (Hermes umask 077): a throwaway container reads them, writes the tar as .part and hands it to this user
docker run --rm -e U="$(id -u)" -e G="$(id -g)" -v "$PERSIST:/p:ro" -v "$KEEP:/b" --entrypoint sh "$RID" \
  -c 'set -e; umask 077; tar czf "/b/$0" -C /p .; chown "$U:$G" "/b/$0"' "$(basename "$BK").part" || { echo "the backup failed"; drop; exit 1; }
# a message may have made the waker start the stack meanwhile: a tar of live files is not a backup (recreate_hermes.sh would refuse it too)
[ "$(docker inspect -f '{{.State.Running}}' "$C")" = false ] || { echo "$C was started during the backup (a person wrote?): the backup may be inconsistent, nothing was changed; retry"; drop; exit 1; }
tar tzf "$BK.part" > "$LIST" 2>/dev/null || { echo "the backup does not list as a tar"; drop; exit 1; }
grep -qE '(^|/)state\.db$' "$LIST" || { echo "the backup does not list state.db"; drop; exit 1; }
mv -f "$BK.part" "$BK" && chmod 600 "$BK" || { drop; exit 1; }
echo "backup : $BK ($(du -h "$BK" | cut -f1), $(wc -l < "$LIST") entries, state.db listed)"
ops/recreate_hermes.sh "$S" </dev/null; rc=$?
if [ $rc -ne 0 ]; then
  echo "recreate_hermes.sh $S failed (exit $rc); the canary marker stays (the stack is pinned on purpose). Look at the lines above, then either retry:" >&2
  echo "  ssh \$AIBRIDGE_HOST 'cd ~/aibridge && ops/recreate_hermes.sh $S'" >&2
  echo "or abandon it: ops/pipeline.sh canary-undo $S --restore" >&2
  exit 1
fi
got=$(docker inspect -f '{{.Config.Image}} {{.Config.Hostname}}' "$C")
[ "$got" = "$PIN $S" ] || { echo "$C is '$got', expected '$PIN $S'"; exit 1; }
docker exec "$C" sh -c 'curl -fsS -m 3 http://127.0.0.1:8642/health' >/dev/null 2>&1 || { echo "$C does not answer /health"; exit 1; }
echo "canary : $C runs $PIN with hostname $S and answers /health"
EOS
  echo "stack $stack is a canary on build-$rev; latest was not moved and the waker will not update it. Try it as its person would."
  echo "Undo, back on latest and keeping what the canary wrote:   ops/pipeline.sh canary-undo $stack"
  echo "Undo and put the pre-canary persist backup back:          ops/pipeline.sh canary-undo $stack --restore"
}

stage_canary_undo() {
  need_host
  local stack="${1:-}" restore=0
  [ -n "$stack" ] && { [ $# -eq 1 ] || { [ $# -eq 2 ] && [ "$2" = --restore ] && restore=1; }; } \
    || { echo "usage: ops/pipeline.sh canary-undo <stack> [--restore]" >&2; exit 1; }
  valid_stack "$stack" || { echo "bad stack name '$stack'" >&2; exit 1; }
  ssh "$AIBRIDGE_HOST" bash -s -- "$stack" "$restore" <<'EOS' || { echo "canary-undo FAILED" >&2; exit 1; }
set -uo pipefail
S=$1; RESTORE=$2
cd ~/aibridge || exit 1
C="stack-$S-hermes"; MARK="ops/wake/$S.canary"; OVR="stacks/$S/canary.override.yml"
[ -e "$MARK" ] || { echo "no canary on $S ($MARK does not exist)"; exit 1; }
BK=$(sed -n 's/.*"backup": *"\([^"]*\)".*/\1/p' "$MARK" | head -1)
RID=$(docker image inspect -f '{{.Id}}' aibridge-hermes-agent:latest) || exit 1
LIST=$(mktemp); trap 'rm -f "$LIST"' EXIT
if [ "$RESTORE" = 1 ]; then   # checked before anything is stopped or moved
  [ -n "$BK" ] && [ -f "$BK" ] || { echo "the backup named in $MARK ('$BK') is not there: nothing was changed"; exit 1; }
  tar tzf "$BK" > "$LIST" 2>/dev/null && grep -qE '(^|/)state\.db$' "$LIST" || { echo "$BK does not list as a tar with state.db: nothing was changed"; exit 1; }
fi
# An always stack (stacks.json "always": true): once the marker is gone the waker would start the stopped canary container again
# before recreate_hermes.sh takes its lock. Its hold file keeps the auto-start off until this script ends (one left by the operator stays).
HOLD="ops/wake/$S.hold"; if [ -e "$HOLD" ]; then HOLD=""; else touch "$HOLD" || exit 1; fi
trap 'rm -f "$LIST" ${HOLD:+"$HOLD"}' EXIT
if [ "$(docker inspect -f '{{.State.Running}}' "$C" 2>/dev/null)" = true ]; then
  echo "stopping $C gracefully (it flushes its state first; up to 60 s)..."
  docker stop "$C" >/dev/null || exit 1
fi
if [ "$RESTORE" = 1 ]; then
  TS=$(date +%Y%m%d-%H%M); OWN="$(dirname "$BK")/$S-canary-own-$TS.tar.gz"
  # The persist dir itself is never moved or recreated: on a stack whose data lives in its always-on space it is an NFS mount point,
  # and `mv`/`mkdir` there would fail or leave Hermes booting on an empty folder. Instead: the canary's own data goes to
  # a tar beside the backup (checked to hold state.db), the dir is emptied in place, and the pre-canary backup is extracted into it.
  docker run --rm -e U="$(id -u)" -e G="$(id -g)" -v "$PWD/stacks/$S/persist:/p" -v "$(dirname "$BK"):/b" --entrypoint sh "$RID" \
    -c 'set -e; umask 077; tar czf "/b/$0.part" -C /p .; tar tzf "/b/$0.part" | grep -qE "(^|/)state\.db$"; mv -f "/b/$0.part" "/b/$0"; chown "$U:$G" "/b/$0"
        find /p -mindepth 1 -delete; tar xzf "/b/$1" -C /p; test -e /p/state.db' \
    "$(basename "$OWN")" "$(basename "$BK")" \
    || { echo "the restore failed: if $OWN exists it holds the canary's data, the backup is $BK; the marker stays. Fix by hand, then rerun." >&2; exit 1; }
  echo "restored: $BK is back in stacks/$S/persist (a local folder or its space's mount, never moved); the canary's own data is in $OWN"
fi
rm -f "$MARK" "$OVR"
echo "canary marker and override removed: $S follows latest again"
ops/recreate_hermes.sh "$S" </dev/null; rc=$?
if [ $rc -eq 3 ]; then echo "$S woke up meanwhile (the waker answered a message): once it sleeps run  ops/recreate_hermes.sh $S  on the host" >&2; exit 1; fi
[ $rc -eq 0 ] || { echo "recreate_hermes.sh $S failed (exit $rc): the canary is already ended; fix the cause, then run  ops/recreate_hermes.sh $S  on the host" >&2; exit 1; }
echo "$S is back on latest"
EOS
}

# ---- prepare: build, smoke and guest of HEAD while the battery of the same tree runs (PIPELINE.md, "Prepare: the battery beside the build")
# Each stage is this script run again (its own lane lock, host check and ssh connection), the battery is ops/run_selftests.sh in the
# background (it takes the selftests lane and remembers its pass). PIPELINE_SELF names the script the stages run (a selftest's stub).
stage_prepare() {
  local rev tree blog brcf bpid brc="" art f stage t0=$SECONDS guest_done=0
  [ -z "$(git status --porcelain 2>/dev/null)" ] || { echo "prepare: the working tree differs from HEAD: commit first (the battery remembers only a clean tree's pass, and the build would be -dirty)" >&2; exit 1; }
  rev=$(git rev-parse --short HEAD); tree=$(git rev-parse 'HEAD^{tree}')
  blog="$LOGS/selftests-$rev.log"; brcf="$LOGS/selftests-$rev.rc"; rm -f "$brcf"
  if image_unchanged; then
    echo "prepare: nothing that goes into the image changed since $(cat "$OUT/DEPLOYED"): hosts only, the battery alone"
    ops/run_selftests.sh >"$blog" 2>&1 197>&- || { echo "prepare: the battery FAILED (log: $blog)" >&2; exit 1; }
    echo "prepare: PASS; next: git push $(deploy_remote) main && AIBRIDGE_HOST=... ops/pipeline.sh deploy"; return 0
  fi
  echo "prepare: the battery of tree ${tree:0:12} runs in the background (log $blog) beside build, smoke and guest"
  { SELFTEST_JOBS="${PREPARE_SELFTEST_JOBS:-${SELFTEST_JOBS:-}}" ops/run_selftests.sh >"$blog" 2>&1; echo $? > "$brcf"; } 197>&- &
  bpid=$!
  battery_ended() { [ -s "$brcf" ] && brc=$(cat "$brcf"); [ -n "$brc" ]; }
  discard() {   # why: the build of a tree whose battery failed never ships
    echo "prepare: $1: build-$rev is DISCARDED, nothing was deployed" >&2
    [ $guest_done = 1 ] && { echo "prepare: guest prueba goes back on latest" >&2; guest_to_latest discard || echo "prepare: could not put guest prueba back on latest: ops/pipeline.sh deploy of a good build does, or by hand (PIPELINE.md)" >&2; }
    for f in tar tar.sha256 digest phases; do rm -f "$OUT/aibridge-hermes-agent-$rev.$f"; done
    exit 1
  }
  for stage in build smoke guest; do
    if battery_ended && [ "$brc" != 0 ]; then discard "the battery FAILED (log: $blog)"; fi
    if [ $stage = guest ] && [ -z "${AIBRIDGE_HOST:-}" ]; then echo "prepare: no AIBRIDGE_HOST: the guest stage is left out"; continue; fi
    art=""
    if [ $stage != build ]; then
      for f in digest tar; do [ -f "$OUT/aibridge-hermes-agent-$rev.$f" ] && { art="$OUT/aibridge-hermes-agent-$rev.$f"; break; }; done
      [ -n "$art" ] || { echo "prepare: no build of $rev in $OUT after the build stage" >&2; exit 1; }
    fi
    echo "=== prepare: $stage ($((SECONDS - t0)) s; battery $(battery_ended && echo "ended rc=$brc" || echo running))"
    SMOKE_SELFTESTS=0 "${PIPELINE_SELF:-ops/pipeline.sh}" "$stage" ${art:+"$art"} 197>&- \
      || { echo "prepare: the $stage stage FAILED; the battery goes on alone in the background (log: $blog)" >&2; exit 1; }
    [ $stage = guest ] && guest_done=1
  done
  if ! battery_ended; then echo "prepare: build, smoke and guest done in $((SECONDS - t0)) s; waiting for the battery..."; fi
  wait "$bpid" 2>/dev/null; battery_ended || brc=1
  [ "$brc" = 0 ] || discard "the battery FAILED (log: $blog)"
  grep -E '^  [^ ]+: WARN ' "$blog" | sed 's/^  /selftests early warning: /' || true
  echo "prepare: PASS in $((SECONDS - t0)) s: build-$rev built, smoked${AIBRIDGE_HOST:+, on guest prueba}, and the battery of tree ${tree:0:12} passed"
  echo "next: git push $(deploy_remote) main && AIBRIDGE_HOST=... ops/pipeline.sh deploy   (the push and the deploy find the pass remembered)"
}

# One run per lane: a second build, smoke or deploy waits for the running one instead of colliding (ops/lib/lane_lock.sh).
. ops/lib/lane_lock.sh
. ops/lib/ssh_mux.sh
case "${1:-}" in
  build) lane_lock build || exit 75 ;;
  smoke) lane_lock smoke || exit 75 ;;
  guest) lane_lock guest || exit 75 ;;
  deploy|deploy-hosts|canary|canary-undo) lane_lock deploy || exit 75 ;;
esac
# The Docker host may be set to sleep when idle: a stage that reaches it first asks the wake service (WAKE_URL, from the environment or
# BUILD_DIR/after_batch.env, like the closing) and waits for its ssh, instead of failing with "No route to host". WAKE_URL is the
# service's base address (…/despertar is added, as in after_batch); DOCKER_HOST_MACHINE is the host's name there (environment or
# after_batch.env, as for after_batch; default hv4). A host that answers is never asked about. The wake call is
# made once; when the service says the host waits for the power budget (its code "power_wait", or the words of a service from before the
# code, in locales/es/ops.pipeline.data.json) it is said so and the wait goes on up to the same bound. The bound (HOST_WAKE_WAIT, default 180 s), the pause between tries (HOST_WAKE_POLL, 5 s) and the probe's timeout
# (HOST_PROBE_TIMEOUT, 5 s) are variables so a test can shorten them. Every failure names its cause and has changed nothing.
host_up() {
  [ -n "${AIBRIDGE_HOST:-}" ] || return 0
  local probe=${HOST_PROBE_TIMEOUT:-5} wait=${HOST_WAKE_WAIT:-180} poll=${HOST_WAKE_POLL:-5} waited=0 queued=0 resp
  ssh -o BatchMode=yes -o ConnectTimeout="$probe" "$AIBRIDGE_HOST" true 2>/dev/null && return 0
  local url="${WAKE_URL:-$(grep -m1 '^WAKE_URL=' "$BUILD_DIR/after_batch.env" 2>/dev/null | cut -d= -f2-)}"
  [ -n "$url" ] || { echo "the Docker host does not answer and no WAKE_URL is set to wake it (nothing was changed)" >&2; return 1; }
  local name="${DOCKER_HOST_MACHINE:-$(grep -m1 '^DOCKER_HOST_MACHINE=' "$BUILD_DIR/after_batch.env" 2>/dev/null | cut -d= -f2- | tr -d "\"'")}"
  echo "the Docker host does not answer: asking the wake service, waiting up to ${wait} s for its ssh"
  resp=$(curl -s -m 10 "${url%/}/despertar?maquina=${name:-hv4}&motivo=${HOST_WAKE_MOTIVE:-pipeline-deploy}") \
    || { echo "the Docker host is asleep and the wake service at ${url%/} did not answer: not woken, nothing was changed" >&2; return 1; }
  local before_code
  before_code=$(python3 -I -c 'import json; print("\n".join(json.load(open("locales/es/ops.pipeline.data.json"))["power_wait_before_codes"]))' 2>/dev/null)
  if grep -q '"code"[[:space:]]*:[[:space:]]*"power_wait"' <<<"$resp" || { [ -n "$before_code" ] && grep -qF "$before_code" <<<"$resp"; }; then
    queued=1; echo "the wake service has it waiting for the power budget: still waiting for its turn"
  fi
  while [ "$waited" -lt "$wait" ]; do
    sleep "$poll"; waited=$((waited + poll))   # "No route to host" comes back at once: wait between tries
    ssh -o BatchMode=yes -o ConnectTimeout="$probe" "$AIBRIDGE_HOST" true 2>/dev/null && { echo "the Docker host is up"; return 0; }
  done
  if [ "$queued" = 1 ]; then echo "the Docker host is still queued for the power budget after ${wait} s: not woken, nothing was changed" >&2
  else echo "the Docker host is asleep: the wake service was asked but ssh did not answer in ${wait} s: nothing was changed" >&2; fi
  return 1
}
# Then one ssh connection for the rest of the stage, shared by its scripts (ops/lib/ssh_mux.sh), ended on exit.
case "${1:-}" in guest|canary|canary-undo|deploy) host_up || exit 1; trap ssh_mux_stop EXIT; ssh_mux_start "$AIBRIDGE_HOST" ;; esac

case "${1:-}" in
  build)  stage_build ;;
  smoke)  stage_smoke "${2:-}" ;;
  guest)  stage_guest "${2:-}" ;;
  canary) shift; stage_canary "$@" ;;
  canary-undo) shift; stage_canary_undo "$@" ;;
  deploy) shift; stage_deploy "$@" ;;
  prepare) stage_prepare ;;
  all)    stage_build && stage_smoke && { t=$(pick_tar) || exit 1; echo; echo "next (operator):"; echo "  AIBRIDGE_HOST=... ops/pipeline.sh guest $t"; echo "  git push $(deploy_remote) main && AIBRIDGE_HOST=... ops/pipeline.sh deploy $t"; } ;;
  *)      awk 'NR > 1 && !/^#/ { exit } NR > 1' "$0" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
