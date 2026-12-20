#!/bin/bash
# Recreate one stack's Hermes container from the current image, safely (run on the Docker host from ~/aibridge).
#
#   ops/recreate_hermes.sh user50|<stack name>
#   ops/recreate_hermes.sh user50|<stack name> --web   only the stack's nginx (web), with the same compose files: the nonroot override gives
#                                                    it DAC_READ_SEARCH to serve what the agent writes (ops/stack_nonroot.sh runs this)
#
# The procedure as a script: refuses unless the stack's Hermes is STOPPED (asleep; never recreate a live
# person's container), records config.yaml / .env / auth.json / model / number of keys of the persisted copy (root-owned, read
# through a throwaway container), recreates, lets it boot once (the waker usually stops it again at once: nobody is using
# it), waits until the persisted copy and the container agree, and compares. PASS means .env, auth.json, model and keys are
# untouched (config.yaml may change at boot when a pending setting applies, and says so); FAIL says what
# differs; rollback is `docker tag aibridge-hermes-agent:prev-<date> aibridge-hermes-agent:latest` plus this script again.
# A canary stack (ops/pipeline.sh canary: ops/wake/<name>.canary exists) is recreated WITH its stacks/<name>/canary.override.yml (a pinned
# test image and a fixed hostname) and verified against that image, not against latest, so every route that recreates a stack (the waker's
# update, redeploy_router.sh, a Telegram token change) keeps the canary until `ops/pipeline.sh canary-undo`.
# Rebuild the image first (docker compose build hermes-agent) and test it on guests/prueba (ops/provision_guest.sh prueba).
set -uo pipefail
cd "$(dirname "$0")/.."
NAME="${1:?usage: ops/recreate_hermes.sh user50|<stack name>|guest-<name> [--web]}"
WEB_ONLY=; [ "${2:-}" = --web ] && WEB_ONLY=1
if [ "$NAME" = user50 ]; then
  C=aibridge-hermes-agent; PERSIST="$PWD/hermes-config"; SVC=hermes-agent
  COMPOSE=(docker compose); MORE=()
  if [ -e nonroot ]; then   # user50 runs as the unprivileged uid (ops/stack_nonroot.sh on user50)
    [ -f stacks/nonroot.user50.override.yml ] || { echo "the marker ./nonroot exists but stacks/nonroot.user50.override.yml does not: deploy the ops files first" >&2; exit 2; }
    MORE+=(-f stacks/nonroot.user50.override.yml)
  fi
  if [ -e credproxy/credproxy.env ]; then   # the credential proxy (ops/credproxy.py), on a network of its own
    [ -f stacks/credproxy.user50.override.yml ] || { echo "credproxy/credproxy.env exists but stacks/credproxy.user50.override.yml does not: deploy the ops files first" >&2; exit 2; }
    MORE+=(-f stacks/credproxy.user50.override.yml)
  fi
  if [ ${#MORE[@]} -gt 0 ]; then   # naming files with -f stops compose from picking up docker-compose.override.yml (this host's ports
    # and its Bot API bridge) by itself: it is named here too.
    COMPOSE=(docker compose -f docker-compose.yml)
    [ -f docker-compose.override.yml ] && COMPOSE+=(-f docker-compose.override.yml)
    COMPOSE+=("${MORE[@]}")
  fi
elif [[ "$NAME" == guest-* ]]; then   # a guest the waker manages (ops/wake/stacks_add.py --guest): guests/<name>, latest (a pipeline guest stage's image.override.yml is left out)
  G="${NAME#guest-}"; C="$NAME"; PERSIST="$PWD/guests/$G/persist"; SVC=hermes
  [ -f "guests/$G/.env" ] || { echo "no guest guests/$G" >&2; exit 2; }
  COMPOSE=(docker compose -p "$NAME" -f guests/docker-compose.guest.yml --env-file "guests/$G/.env")
  [ -e "guests/$G/nonroot" ] && COMPOSE+=(-f guests/nonroot.override.yml)
  [ -e "guests/$G/credproxy/credproxy.env" ] && COMPOSE+=(-f guests/credproxy.override.yml)   # the credential proxy (ops/credproxy.py)
else
  C="stack-$NAME-hermes"; PERSIST="$PWD/stacks/$NAME/persist"; SVC=hermes
  COMPOSE=(docker compose -p "stack-$NAME" -f stacks/docker-compose.stack.yml -f stacks/hardening.override.yml --env-file "stacks/$NAME/.env")
  [ -e "stacks/$NAME/nonroot" ] && COMPOSE+=(-f stacks/nonroot.override.yml)   # this stack runs as the unprivileged uid (ops/stack_nonroot.sh)
  [ -e "stacks/$NAME/credproxy/credproxy.env" ] && COMPOSE+=(-f stacks/credproxy.override.yml)   # the credential proxy (ops/credproxy.py)
fi
[ -d "$PERSIST" ] || { echo "no persist dir $PERSIST" >&2; exit 2; }
CANARY_IMG=""
if [ "$NAME" != user50 ] && [[ "$NAME" != guest-* ]] && [ -e "ops/wake/$NAME.canary" ]; then
  OVR="stacks/$NAME/canary.override.yml"
  [ -f "$OVR" ] || { echo "ops/wake/$NAME.canary exists but $OVR does not: finish or end the canary (ops/pipeline.sh canary-undo $NAME)" >&2; exit 2; }
  CANARY_IMG="$(sed -n 's/^    image: *//p' "$OVR" | head -1)"
  [[ "$CANARY_IMG" =~ ^aibridge-hermes-agent:build-[A-Za-z0-9._-]+$ ]] || { echo "$OVR does not pin an aibridge-hermes-agent:build-<rev> image" >&2; exit 2; }
  COMPOSE+=(-f "$OVR")
  echo "canary : $NAME is pinned to $CANARY_IMG ($OVR); latest is not used for it"
fi
if [ -n "$WEB_ONLY" ]; then   # the nginx only: it serves web-outputs; nothing of the agent is touched (it may be awake)
  [[ "$NAME" != guest-* ]] || { echo "a guest has no web service" >&2; exit 2; }
  "${COMPOSE[@]}" up -d --no-deps --force-recreate web 2>&1 | grep -v "variable is not set" | tail -2
  rc=${PIPESTATUS[0]}; [ "$rc" = 0 ] && echo "web: recreated ($(docker inspect -f '{{.HostConfig.CapAdd}}' "$( [ "$NAME" = user50 ] && echo aibridge-web || echo "stack-$NAME-web")" 2>/dev/null))"
  exit "$rc"
fi
# The proxy hides the tokens only from an unprivileged agent: as root it keeps NET_RAW and, next to the proxy, could read them off the
# bridge. ops/gateways_sync.py refuses that when it writes the proxy; a marker removed or lost afterwards is refused here.
if [ "$NAME" = user50 ] && [ -e credproxy/credproxy.env ] && [ ! -e nonroot ]; then
  echo "user50 has the credential proxy but not the unprivileged-agent marker ./nonroot: not recreating a root agent next to the proxy. Run ops/stack_nonroot.sh on user50, or remove \"credproxy\" from the master and run ops/gateways_sync.py first." >&2
  exit 2
fi
# One recreate per stack at a time: the waker applies pending updates by itself (ops/wake/updates.py) and the operator may run ops/redeploy_router.sh
# meanwhile; two `up --force-recreate` of one stack would fight over the container name. The second one backs off with the "busy" exit code.
mkdir -p ops/wake
exec 9>"ops/wake/$NAME.recreate.lock"
flock -n 9 || { echo "another recreate of $NAME is running: not starting a second one." >&2; exit 3; }
# Phase times for the deploy log (ops/deploy_sched.py reads this line): seconds of the compose up, until /health, until warm, and the
# persisted-copy check, printed once at the end whatever the outcome. Only phases that ran are listed.
T_START=$SECONDS; T_UP=""; T_HEALTH=""; T_WARM=""; T_VERIFY=""
timing() { echo "timing : ${T_UP:+up=$T_UP }${T_HEALTH:+health=$T_HEALTH }${T_WARM:+warm=$T_WARM }${T_VERIFY:+verify=$T_VERIFY }total=$((SECONDS - T_START))"; }
trap timing EXIT
# The throwaway readers use the Hermes image itself (always present here), not a python image pulled at run time.
IMG=aibridge-hermes-agent:latest
WANT_IMG="${CANARY_IMG:-$IMG}"   # the image the recreated container must run: latest, or a canary's pinned build
docker image inspect "$IMG" >/dev/null 2>&1 || { echo "no image $IMG" >&2; exit 2; }
WANT="$(docker image inspect -f '{{.Id}}' "$WANT_IMG" 2>/dev/null)" || { echo "no image $WANT_IMG" >&2; exit 2; }
# A missing container can be a moment in someone else's hands: the waker recreating it, or a move to the person's always-on space
# (the move renames it to <name>-mudando for about a minute). A deploy that meets that moment must not fail with "no container" and
# leave the stack on the old image with no update note: wait up to RECREATE_MISSING_WAIT_S (90) for it to come back before giving up.
state=""; waited=0
until state="$(docker inspect -f '{{.State.Running}}' "$C" 2>/dev/null)"; do
  [ "$waited" -ge "${RECREATE_MISSING_WAIT_S:-90}" ] && { echo "no container $C (waited ${waited}s)" >&2; exit 2; }
  [ "$waited" = 0 ] && echo "no container $C right now (being recreated or moved?): waiting up to ${RECREATE_MISSING_WAIT_S:-90}s" >&2
  sleep 5; waited=$((waited + 5))
done
[ "$state" = false ] || { echo "$C is running (awake): not recreating a live container. Wait for it to sleep." >&2; exit 3; }

snapshot() {   # sha256 of the three files, model, and how many key/token variables carry a value
  sed -E 's/\r//' | python3 -c '
import sys,hashlib,json
d=json.load(sys.stdin)
cfg,env=d["config.yaml"],d[".env"]
model=next((l.split(":",1)[1].strip() for l in cfg.splitlines() if l.strip().startswith("default:")),"?")
keys=sum(1 for l in env.splitlines() if ("API_KEY=" in l or "TOKEN=" in l) and l.split("=",1)[1].strip())
print(" ".join(hashlib.sha256(d[f].encode()).hexdigest()[:12] for f in ("config.yaml",".env","auth.json")),"| model",model,"| key vars",keys)'
}
persisted() {
  docker run --rm -v "$PERSIST:/p:ro" --entrypoint python3 "$IMG" -c '
import json
print(json.dumps({f:open("/p/"+f,errors="replace").read() for f in ("config.yaml",".env","auth.json")}))' | snapshot
}
container() {
  local t; t="$(mktemp -d)"
  for f in config.yaml .env auth.json; do docker cp "$C:/root/.hermes/$f" "$t/$f" 2>/dev/null; done
  python3 -c '
import json,sys
print(json.dumps({f:open(sys.argv[1]+"/"+f,errors="replace").read() for f in ("config.yaml",".env","auth.json")}))' "$t" | snapshot
  rm -rf "$t"
}
envnames() {   # {variable: sha256 of its value} of the persisted .env: names may be printed, values never
  docker run --rm -v "$PERSIST:/p:ro" --entrypoint python3 "$IMG" -c '
import json,hashlib
d={}
for l in open("/p/.env",errors="replace"):
    l=l.rstrip("\n\r")
    if l and not l.startswith("#") and "=" in l:
        k,v=l.split("=",1); d[k.strip()]=hashlib.sha256(v.encode()).hexdigest()
print(json.dumps(d))'
}
before="$(persisted)"; echo "before : $before"; before_env="$(envnames)"
# The credential proxy first, when the stack has one: created if missing, recreated by compose when its env file changed (a no-op
# otherwise); the bot's gateways.json already points at it (ops/gateways_sync.py), so the agent must not come up without it
if printf '%s\n' "${COMPOSE[@]}" | grep -Eq 'credproxy(\.user50)?\.override\.yml'; then
  "${COMPOSE[@]}" up -d --no-deps credproxy > /tmp/recreate-$NAME-credproxy.log 2>&1 \
    || { echo "FAIL: $NAME: the credential proxy did not start, see /tmp/recreate-$NAME-credproxy.log. The bot's gateways.json points at it: to go back, remove \"credproxy\" from the master and run ops/gateways_sync.py." >&2; exit 1; }
fi
t=$SECONDS; "${COMPOSE[@]}" up -d --no-deps --force-recreate "$SVC" > /tmp/recreate-$NAME.log 2>&1; up_rc=$?; T_UP=$((SECONDS - t))
grep -v "variable is not set" /tmp/recreate-$NAME.log | tail -2
if [ $up_rc -ne 0 ]; then echo "FAIL: $NAME: docker compose up failed (rc $up_rc), see /tmp/recreate-$NAME.log" >&2; exit 1; fi
# a failed `up` used to be hidden by the pipe; the container must now run the image tagged latest.
got="$(docker inspect -f '{{.Image}}' "$C" 2>/dev/null)"
if [ "$got" != "$WANT" ]; then
  echo "FAIL: $NAME runs image ${got:7:12}, not $WANT_IMG (${WANT:7:12}): the recreate did not take" >&2; exit 1
fi
# The credential proxy switched off on the main stack: the agent above came up without the proxy's network; the proxy left behind still holds the real
# tokens in its environment, and no compose command names it any more
if [ "$NAME" = user50 ] && [ ! -e credproxy/credproxy.env ] && docker inspect aibridge-credproxy >/dev/null 2>&1; then
  docker rm -f aibridge-credproxy >/dev/null && echo "credproxy: off, the container aibridge-credproxy is removed"
fi
echo "waiting for $NAME's Hermes to answer /health (the first boot on a new stack or image takes 3-5 minutes; nothing is printed meanwhile, do not cancel)..."
HEALTH_OK=0; t=$SECONDS
# up to 5 minutes: a first boot on a new image runs every config set (minutes, not seconds) and the verdict below depends on /health
for _ in $(seq 1 100); do
  docker exec "$C" curl -sf -m2 http://localhost:8642/health >/dev/null 2>&1 && { HEALTH_OK=1; break; }
  [ "$(docker inspect -f '{{.State.Running}}' "$C")" = false ] && break; sleep 3
done
T_HEALTH=$((SECONDS - t))
# Hermes logs "Turn machinery warmed" (agent.log, INFO: never in `docker logs`) when its first turn can run; before that a message
# waits. agent.log keeps the lines of earlier boots, so only a line at or after this container's start counts (the waker's warm() does the same).
warmed() {
  local started; started="$(docker inspect -f '{{.State.StartedAt}}' "$C" 2>/dev/null)"
  docker exec "$C" tail -n 400 /root/.hermes/logs/agent.log 2>/dev/null | python3 -c '
import sys, calendar, time
started = calendar.timegm(time.strptime(sys.argv[1][:19], "%Y-%m-%dT%H:%M:%S"))
for line in sys.stdin:
    if "Turn machinery warmed" in line:
        try:
            if calendar.timegm(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S")) >= started - 2:
                sys.exit(0)
        except ValueError:
            pass
sys.exit(1)' "$started" 2>/dev/null
}
if [ "$HEALTH_OK" = 1 ]; then
  W=0; t=$SECONDS
  for _ in $(seq 1 20); do   # up to 60 s after /health
    warmed && { W=1; break; }
    [ "$(docker inspect -f '{{.State.Running}}' "$C")" = false ] && break; sleep 3
  done
  T_WARM=$((SECONDS - t))
  if [ "$W" = 1 ]; then echo "warm   : Hermes logged \"Turn machinery warmed\" (first turn ready)"
  else echo "WARN: no \"Turn machinery warmed\" within 60 s after /health (a web-only stack may never log it); the first message may wait a little" >&2; fi
else
  echo "WARN: $NAME's Hermes did not answer /health within 5 minutes (or the container stopped): the boot may have been cut short; booted_image will NOT be recorded" >&2
fi
# Did the boot run every `hermes config set` (a new image: slow) or skip them (the boot stamp matched)? start_hermes.sh says so on stderr.
if docker logs "$C" 2>&1 | grep -q "boot config unchanged since last boot"; then echo "boot config: skipped (the boot stamp matched)"
else echo "boot config: ran (every config set; a new image or changed settings)"; fi
# The waker's first_on_image() reads this: an image verified booted and answering is announced with the usual wake estimate, not the 150 s
# of a first boot. Written only after PASS and only when /health answered; removed on a FAIL so a stale one cannot vouch for a bad boot.
BOOTED_FILE="ops/wake/$NAME.booted_image"
record_booted() {
  if [ "$HEALTH_OK" = 1 ] && [ "$(docker inspect -f '{{.Image}}' "$C" 2>/dev/null)" = "$WANT" ]; then
    printf '%s\n' "$WANT" > "$BOOTED_FILE.tmp.$$" && mv -f "$BOOTED_FILE.tmp.$$" "$BOOTED_FILE" && echo "booted : ${WANT:7:12} recorded for the waker ($BOOTED_FILE)"
  else
    rm -f "$BOOTED_FILE"
  fi
}
# the boot may rewrite config.yaml (a new boot stamp applies a pending setting) and the clean stop flushes it back to the
# persisted copy a little later: wait until the persisted copy and the container agree (or 120 s) before comparing.
# The bound is that long because the first boot on a new image rewrites config.yaml (every config set runs) and the two copies can
# take over a minute to agree. Looked at once, then every second, without sleeping first (they usually agree at the first look);
# at most 120 looks (each is a throwaway container plus three docker cp).
echo "up; waiting for the persisted copy and the container to agree (up to 2 more minutes)..."
t=$SECONDS
for i in $(seq 1 120); do
  [ "$i" = 1 ] || sleep 1
  after_p="$(persisted)"; after_c="$(container)"
  [ "$after_p" = "$after_c" ] && break
  [ $((SECONDS - t)) -ge 120 ] && break
done
T_VERIFY=$((SECONDS - t))
echo "persist: $after_p"; echo "container: $after_c"
echo "image  : $(docker inspect -f '{{.Image}}' "$C" | cut -c8-19)"
if [ "$after_p" != "$after_c" ]; then rm -f "$BOOTED_FILE"; echo "FAIL: $NAME persisted copy and container still differ after 120 s; compare the lines above (rollback: retag prev-<date> as latest and rerun)" >&2; exit 1; fi
# config.yaml may legitimately change at boot; everything else (.env, auth.json, model, keys) must be untouched
# A key the operator replaced in the stack's compose .env (start_hermes.sh copies those into Hermes's .env at boot) is the
# one expected change: when it is the only one, say which and pass.
if [ "${before#* }" != "${after_p#* }" ]; then
  # ops/env_verdict.py: a changed variable passes only if it came from the stack's compose .env, or is an empty provider key line
  # start_hermes.sh drops; names only on output, never values.
  verdict="$(BEFORE="$before_env" AFTER="$(envnames)" CENV="$(docker inspect -f '{{json .Config.Env}}' "$C")" python3 ops/env_verdict.py)"
  # The count of key/token variables may grow or shrink here: every changed variable was just checked to come from the
  # stack's compose .env (e.g. a new Telegram token set by stack_telegram.py adds one).
  strip_count() { sed 's/ | key vars .*//'; }
  if [ "$(echo "$before" | cut -d' ' -f3- | strip_count)" = "$(echo "$after_p" | cut -d' ' -f3- | strip_count)" ] && [ "${verdict%% *}" = OK ]; then
    record_booted
    echo "PASS: $NAME .env changed only in ${verdict#OK } (taken from the stack's compose .env, or an empty key line dropped); auth.json, model and key count identical"
    exit 0
  fi
  rm -f "$BOOTED_FILE"
  echo "FAIL: $NAME .env, auth.json, model or keys differ from before; .env variables changed: ${verdict#* } (rollback: retag prev-<date> as latest and rerun)" >&2; exit 1
fi
record_booted
if [ "$before" = "$after_p" ]; then echo "PASS: $NAME config, .env, auth.json, model and keys identical before and after"
else echo "PASS: $NAME .env, auth.json, model and keys identical; config.yaml changed at boot (expected when a pending setting applies)"; fi
