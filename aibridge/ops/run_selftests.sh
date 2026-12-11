#!/bin/bash
# Run every offline selftest of the repo; exit 1 if any fails. Called by ops/redeploy_router.sh and the pre-push hook.
#   ops/run_selftests.sh            all of them, SELFTEST_JOBS at a time (default min(CPUs, 8)); SELFTEST_JOBS=1 = one by one
#   ops/run_selftests.sh -v         also print each test's output (always runs them)
# A pass is remembered per version of the code: when the working tree is clean (git status shows nothing), the key is HEAD's tree plus the
# python and node versions, kept in <git common dir>/selftest-pass/. The same tree is not tested again by the next caller (the pre-push hook,
# deploy_ops.sh, redeploy_router.sh: one deploy used to run all of them three times, ~20 min). A dirty tree is always tested.
# The cached pass is read before the lane lock (no wait when the answer is known) and again under it, from the tree as it is then.
# Tests start longest first (the last run's times in <git common dir>/selftest-times, ops/selftest_order.py); results print in list order.
# SELFTEST_FORCE=1 (or -v) runs them anyway. Commit BEFORE running them: a run on a dirty tree is not remembered, so the next caller (the
# pipeline's smoke stage) runs them all again.
# A new test is picked up by its name: *_selftest.py in the repo root or ops/, plus the few listed below. Not here:
# ops/wake/selftest.py (it starts real containers: run it on the server, `python3 ~/aibridge/ops/wake/selftest.py`).
# The lane lock (one battery at a time on this machine) is taken only once the remembered pass has been looked up: a caller whose code
# already passed answers at once instead of waiting minutes behind another tree's battery (2026-12-01: smoke and deploy_ops.sh waited up to
# 4.4 and 3 min). A caller that does wait looks again once it has the lock: the battery it waited for may have been this same tree's.
set -uo pipefail
cd "$(dirname "$0")/.."
# Git exports GIT_DIR (and GIT_INDEX_FILE, ...) to hooks; in a linked worktree GIT_DIR is absolute. The tests that make
# throwaway repos (git init, git config, git add) inherited it and wrote into the real repository instead: core.bare=true,
# a test user.email, a scrambled worktree index (2026-11-15). Drop every repo-local git variable before any test runs,
# and fail if the repository config changed anyway. Only what a broken test could damage counts (ops/lib/repo_cfg.sh: core.bare,
# core.worktree, hooksPath, user.*, remote URLs, includes): other sessions add [branch "..."] entries meanwhile, and a whole-file
# checksum failed runs that had broken nothing.
. ops/lib/repo_cfg.sh                     # the cd above: we are in aibridge/
. ops/lib/lane_lock.sh
repo_cfg="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)/config"
unset $(git rev-parse --local-env-vars 2>/dev/null)
VERBOSE=; [ "${1:-}" = -v ] && VERBOSE=1

# --- the cached pass of this exact code (see the header) ---
pass_dir="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)/selftest-pass"
pass_key=""; tree=""
pass_key_now() {   # the key of the code as it is now: empty when the tree is dirty (a dirty tree is always tested)
  pass_key=""; tree=""
  if [ -z "$(git status --porcelain 2>/dev/null)" ] && tree=$(git rev-parse 'HEAD^{tree}' 2>/dev/null); then
    pass_key=$(printf '%s %s %s' "$tree" "$(python3 --version 2>&1)" "$(node --version 2>/dev/null)" | sha256sum | cut -c1-24)
  fi
}
cached_pass() {    # exit 0 when this exact code already passed, or only docs changed since the last full pass
  [ -n "$pass_key" ] && [ -z "$VERBOSE" ] && [ "${SELFTEST_FORCE:-0}" != 1 ] || return 0
  if [ -f "$pass_dir/$pass_key" ]; then
    echo "selftests: this exact code (tree ${tree:0:12}) already passed: $(cat "$pass_dir/$pass_key"). SELFTEST_FORCE=1 runs them again."
    exit 0
  fi
  # only docs since the last FULL pass: docs outside the image that no selftest names (ops/change_kind.py docs-only) need no battery.
  # The base stays the last full pass, so any code change since then runs everything; the privacy scan of the hook still runs.
  if [ -s "$pass_dir/last-full-tree" ]; then
    local base why; base=$(cat "$pass_dir/last-full-tree")
    if why=$(python3 ops/change_kind.py docs-only "$base" "$tree" 2>/dev/null); then
      mkdir -p "$pass_dir" && echo "only docs since the full pass of tree ${base:0:12} ($why), $(date '+%Y-%m-%d %H:%M')" > "$pass_dir/$pass_key"
      echo "selftests: only docs changed since the last full pass (tree ${base:0:12}: $why): not run. SELFTEST_FORCE=1 runs them."
      exit 0
    fi
  fi
}
# Before the lane lock: a caller whose code already passed answers at once. The pipeline's smoke and deploy_ops waited up to 4.4 and
# 3 min for a battery that was running for another session, only to read this same cached answer (2026-12-01).
pass_key_now; cached_pass
lane_lock selftests 1800 || exit 75      # one battery at a time on this machine: a second push waits for the first
# Again under the lock, from the tree as it is NOW: the run we waited for may have just passed this code, and the tree may have changed
# while we waited (the key, and the pass recorded at the end, must name the tree these tests run on).
pass_key_now; cached_pass
cfg_before=$(repo_cfg_sum "$repo_cfg")

tests=()
for f in *_selftest.py ops/*_selftest.py ops/hostcare/selftest.py ops/wake/estimate_selftest.py ops/wake/telegram_retry_selftest.py ops/wake/tareas_hook_selftest.py ops/review/review_hook_selftest.py ops/wake/tareas_waker_selftest.py ops/wake/night_waker_selftest.py ops/wake/idle_tab_selftest.py ops/wake/guest_brain_only_selftest.py ops/wake/test_wake_selftest.py ops/wake/warm_selftest.py ops/wake/updates_selftest.py ops/wake/always_selftest.py ops/wake/sleep_hooks_selftest.py ops/wake/ocio_wake_selftest.py ops/analyst/analyst_selftest.py ops/power/power_budget_selftest.py ops/pages-publisher/pages_publisher_selftest.py ops/pages-publisher/pages_preview_selftest.py ops/lib/bus_selftest.py ops/broker/sombra_selftest.py ops/scan/scanner_selftest.py ops/resolve_host/mcp_filter_selftest.py ../gpu-host/imggen/server_selftest.py ../gpu-host/vidgen/server_selftest.py ../gpu-host/vidpost/server_selftest.py ../gpu-host/mosher/server_selftest.py ../gpu-host/gate/gate_selftest.py ../gpu-host/resolve_mcp/resolve_session_selftest.py ../gpu-host/resolve_mcp/gate_integration_selftest.py ../gpu-host/bench_gate_selftest.py ../gpu-host/gpu_selfcheck_selftest.py ../gpu-host/driver_watch_selftest.py ../gpu-host/upkeep/upkeep_selftest.py ../gpu-host/host_caps_selftest.py ../gpu-host/door/door_selftest.py ../gpu-host/gate/place_control_selftest.py ../gpu-host/places/place_selftest.py ../gpu-host/places/place_memguard_selftest.py ../gpu-host/places/hostcache_selftest.py ../gpu-host/places/desktop_links_selftest.py ../gpu-host/places/desktop_style_selftest.py ../gpu-host/places/lan_discovery_selftest.py ../gpu-host/places/migrate_btrfs_selftest.py ../gpu-host/places/places_net_selftest.py; do
  [ -f "$f" ] && tests+=("python3 -I $f")
done
# the GPU models table must say what the code says (a separate line: the gpu-host list above is edited on other branches)
[ -f ../gpu-host/models_tuning_selftest.py ] && tests+=("python3 -I ../gpu-host/models_tuning_selftest.py")
[ -f ../gpu-host/gtm_selftest.py ] && tests+=("python3 -I ../gpu-host/gtm_selftest.py")   # gputaskman profiles, GPU use outside the gate
[ -f ../gpu-host/unlocks_selftest.py ] && tests+=("python3 -I ../gpu-host/unlocks_selftest.py")   # the read-only unlock checks per machine
[ -f ../gpu-host/run_services_print_selftest.py ] && tests+=("python3 -I ../gpu-host/run_services_print_selftest.py")   # run_services.sh print: no value, no docker call
# the gate's shader pre-compile and web stream records for the places (separate lines: the gpu-host list above is edited on other branches)
[ -f ../gpu-host/gate/shader_stats_selftest.py ] && tests+=("python3 -I ../gpu-host/gate/shader_stats_selftest.py")
[ -f ../gpu-host/gate/stream_stats_selftest.py ] && tests+=("python3 -I ../gpu-host/gate/stream_stats_selftest.py")
[ -f ../gpu-host/gate/night_prep_selftest.py ] && tests+=("python3 -I ../gpu-host/gate/night_prep_selftest.py")   # the places' night prep (Steam updates and shaders)
[ -f ../gpu-host/resolve_mcp/resolve_mcp_setup_selftest.py ] && tests+=("python3 -I ../gpu-host/resolve_mcp/resolve_mcp_setup_selftest.py")   # the MCP service account's setup and deploy scripts
# the GPU host sleep observer (fake commands, no hardware)
[ -f ../gpu-host/sleep/gpu_host_sleep_selftest.py ] && tests+=("python3 -I ../gpu-host/sleep/gpu_host_sleep_selftest.py")
# the waker's overview route and the operator's LAN page that reads it (fake services on 127.0.0.1)
[ -f ops/wake/overview_selftest.py ] && tests+=("python3 -I ops/wake/overview_selftest.py")
[ -f ops/wake/nap_text_selftest.py ] && tests+=("python3 -I ops/wake/nap_text_selftest.py")
[ -f ops/wake/wake_service_selftest.py ] && tests+=("python3 -I ops/wake/wake_service_selftest.py")
[ -f ops/wake/jobs_expiry_selftest.py ] && tests+=("python3 -I ops/wake/jobs_expiry_selftest.py")
[ -f ../gpu-host/overview/overview_selftest.py ] && tests+=("python3 -I ../gpu-host/overview/overview_selftest.py")
[ -f ../gpu-host/lib/image_tag_selftest.py ] && tests+=("python3 -I ../gpu-host/lib/image_tag_selftest.py")   # dated image tags, prev, prune, rollback (fake docker)
[ -f ops/confirmer/confirmer_selftest.py ] && tests+=("python3 -I ops/confirmer/confirmer_selftest.py")   # the out-of-band confirmer (SEC-POL-13), fake Telegram on 127.0.0.1
[ -f ../gpu-host/sudo/place_token_selftest.py ] && tests+=("python3 -I ../gpu-host/sudo/place_token_selftest.py")
tests+=("python3 -I content_guard.py selftest")
command -v node >/dev/null && tests+=("node buscar_empleos_selftest.cjs" "node browse_page_selftest.cjs")

# In parallel (SELFTEST_JOBS at once, default min(CPUs, 8)): one after the other they took ~10 min on a 12-thread PC, the longest
# alone ~95 s. Each test writes to its own file; the results print in the usual order once all are done. A test whose timing matters
# under load, or that shares something with another one, goes in SERIAL: those run alone, one by one, after the parallel ones
# (gate_integration: a 7th scenario was already flaky under load; gateway_virus: a fake scanner that must answer within 1-2 s).
SERIAL='gate_integration_selftest|gateway_virus_selftest'
JOBS=${SELFTEST_JOBS:-$(n=$(nproc 2>/dev/null || echo 4); [ "$n" -gt 8 ] && echo 8 || echo "$n")}
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
# Real host binaries a test must never CHANGE anything with (B36, 2026-12-01: an orphaned test gate stopped the operator's llm and set
# the real power limit). Each test puts its own stubs before these. Reads pass through to the real binary (148 `docker ps`, a few
# `docker inspect` and `nvidia-smi --query-gpu` in the battery today: harmless); every sudo, and every docker or nvidia-smi call that
# changes state, is logged here, answers 99 and fails the battery.
mkdir -p "$work/realbin"; : > "$work/realbin.log"
trapped() {   # name, real path, read-only test (a shell case on "$@")
  cat > "$work/realbin/$1" <<EOF
#!/bin/sh
real='$2'
$3
echo "$1 \$* (ppid \$PPID, cwd \$(pwd))" >> '$work/realbin.log'
echo "selftest trap: a call that changes state reached the REAL $1" >&2
exit 99
EOF
  chmod +x "$work/realbin/$1"
}
trapped sudo "" ':'
trapped docker "$(command -v docker || true)" '[ -n "$real" ] || exit 127
case "$1 ${2:-}" in
  "ps "*|"inspect "*|"images "*|"version "*|"info "*|"logs "*|"stats "*|"port "*|"top "*|"image inspect"|"image ls"|"network ls"|"network inspect"|"volume ls"|"volume inspect") exec "$real" "$@" ;;
esac
if [ "$1" = compose ]; then   # options may come first (-p X -f Y --env-file Z): a read when a read verb is there and no verb that changes
  rd=; ch=
  for a in "$@"; do case "$a" in config|version|ps|ls|images) rd=1 ;; up|down|rm|stop|start|restart|kill|create|run|exec|pull|push|build|pause|unpause|cp|scale|watch) ch=1 ;; esac; done
  [ -n "$rd" ] && [ -z "$ch" ] && exec "$real" "$@"
fi'
trapped nvidia-smi "$(command -v nvidia-smi || true)" '[ -n "$real" ] || exit 127
for a in "$@"; do case "$a" in -pl|--power-limit*|-pm|--persistence-mode*|-r|--gpu-reset|-ac|--applications-clocks*|-rac|-lgc|-rgc|-lmc|-rmc|-c|--compute-mode*|-e|--ecc-config*) w=1 ;; esac; done
[ -n "${w:-}" ] || exec "$real" "$@"'
export PATH="$work/realbin:$PATH"
run_one() {   # index, command
  local s=$SECONDS rc=0 tp
  timeout 300 $2 > "$work/$1.out" 2>&1 & tp=$!      # timeout leads its own process group: pgid = $tp
  wait "$tp" || rc=$?
  for _ in 1 2 3 4 5 6 7 8 9 10; do pgrep -g "$tp" >/dev/null 2>&1 || break; sleep 0.2; done   # 2 s of grace: a child on its way out is no leak
  if pgrep -g "$tp" >/dev/null 2>&1; then             # a gate (or any child) left running after its test ended
    { echo "LEAK: the test left processes running (killed):"; ps -eo pid=,pgid=,etime=,args= | awk -v g="$tp" '$2 == g'; } >> "$work/$1.out"
    pkill -KILL -g "$tp"; [ "$rc" = 0 ] && rc=1
  fi
  echo "$rc $((SECONDS - s))" > "$work/$1.rc"
}
# Longest first: the parallel part ends when its slowest test does, so a 60-116 s test that starts last stretched the whole run (one at
# the end of the list ran 05:03-05:05 alone on 2026-12-01). The last run's time per test is kept in <git common dir>/selftest-times
# ("command<TAB>seconds"); a test with no time yet (new) starts first. Only the start order changes: the results below still print in
# the list's order. ops/selftest_order.py decides; if it fails the list's order is used.
times_file="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || echo "$work")/selftest-times"
mapfile -t order < <(printf '%s\n' "${tests[@]}" | python3 -I ops/selftest_order.py order "$times_file" 2>/dev/null)
[ "${#order[@]}" = "${#tests[@]}" ] || order=("${!tests[@]}")
t0=$SECONDS
serial=()
for i in "${order[@]}"; do
  if [[ "${tests[$i]}" =~ $SERIAL ]] || [ "$JOBS" -le 1 ]; then serial+=("$i"); continue; fi
  while [ "$(jobs -rp | wc -l)" -ge "$JOBS" ]; do wait -n 2>/dev/null || true; done
  run_one "$i" "${tests[$i]}" &
done
wait
t_par=$((SECONDS - t0))
for i in "${serial[@]}"; do run_one "$i" "${tests[$i]}"; done
t_ser=$((SECONDS - t0 - t_par))
# the times of this run for the next one's order (the parallel run's time, before any retry alone)
for i in "${!tests[@]}"; do read -r _ secs < "$work/$i.rc" 2>/dev/null && printf '%s\t%s\n' "${tests[$i]}" "$secs"; done \
  | python3 -I ops/selftest_order.py record "$times_file" 2>/dev/null || true

# A test that failed among the parallel ones is run once more, alone. Different tests failed now and then in a full parallel run
# (gate socket, vidpost, gateway links, gateway web) and never alone or 4-8 at once, so the cause was not found. Passing alone makes it
# FLAKY: it does not stop a push, but it is printed and its parallel output is kept (with the time) in the git dir's selftest-flaky/,
# so the next one can be read. Failing alone too is a real FAIL. A serial test is not retried: it already ran alone.
flaky_dir="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || echo /tmp)/selftest-flaky"
fail=(); flaky=(); reruns=0; t_rerun=0
for i in "${!tests[@]}"; do
  t=${tests[$i]}; read -r rc secs < "$work/$i.rc" 2>/dev/null || { rc=1; secs=0; }
  if [ "$rc" != 0 ] && ! [[ " ${serial[*]} " == *" $i "* ]]; then
    mkdir -p "$flaky_dir"; keep="$flaky_dir/$(date +%Y%m%d-%H%M%S)-$(basename "${t##* }" .py).log"
    cp "$work/$i.out" "$keep"; ls -t "$flaky_dir" | tail -n +51 | sed "s|^|$flaky_dir/|" | xargs -r rm -f   # keep the last 50
    mv "$work/$i.out" "$work/$i.out.par"; t_one=$SECONDS; run_one "$i" "$t"; read -r rc2 secs2 < "$work/$i.rc" 2>/dev/null || rc2=1
    reruns=$((reruns + 1)); t_rerun=$((t_rerun + SECONDS - t_one))
    if [ "$rc2" = 0 ]; then
      printf 'FLAKY %-47s %3ss (failed among the parallel ones, passed alone; parallel output: %s)\n' "${t#* -I }" "$secs" "$keep"
      grep -v '^ok ' "$work/$i.out.par" | tail -8 | sed 's/^/     /'; flaky+=("$t"); continue
    fi
    rm -f "$keep"; rc=$rc2; secs=$secs2
  fi
  if [ "$rc" = 0 ]; then
    printf 'PASS %-48s %3ss\n' "${t#* -I }" "$secs"; show=$VERBOSE
  else
    printf 'FAIL %-48s %3ss\n' "${t#* -I }" "$secs"; fail+=("$t"); show=1
  fi
  [ -n "$show" ] && grep -v '^ok ' "$work/$i.out" | tail -15 | sed 's/^/     /'
done
# Early warnings: a test may print lines that start with "WARN " (a limit getting close: soul_size_selftest.py's SOUL margin,
# ops/prompt_budget_selftest.py's fixed prompt per model). Not a failure: they are listed here, with the test's name, and counted in
# the summary line (and in the remembered pass), so a limit is seen before a test fails on it. ops/pipeline.sh repeats them.
nwarn=0
for i in "${!tests[@]}"; do
  w=$(grep '^WARN ' "$work/$i.out" 2>/dev/null) || continue
  [ "$nwarn" = 0 ] && echo "early warnings (WARN lines, not failures):"
  printf '%s\n' "$w" | sed "s|^|  $(basename "${tests[$i]##* }"): |"
  nwarn=$((nwarn + $(printf '%s\n' "$w" | wc -l)))
done
# The total says where the time went: the parallel part, the tests that run alone after it, and the solo re-runs of the ones that failed
# among the parallel ones (a flaky gate test re-run alone took ~90 s, which the total alone hid), e.g.
#   selftests: 260 in 263 s (8 at a time: parallel 139 s, 2 alone after 11 s, solo re-runs 113 s: 2 flaky (passed alone)), 0 WARN line(s)
rerun_txt=""
if [ "$reruns" -gt 0 ]; then
  rerun_txt=", solo re-runs ${t_rerun} s: ${#flaky[@]} flaky (passed alone)"
  [ "$reruns" -gt "${#flaky[@]}" ] && rerun_txt+=", $((reruns - ${#flaky[@]})) failed again"
fi
echo "selftests: ${#tests[@]} in $((SECONDS - t0)) s ($JOBS at a time: parallel ${t_par} s, ${#serial[@]} alone after ${t_ser} s${rerun_txt}), $nwarn WARN line(s)"
command -v node >/dev/null || echo "note: node not found, buscar_empleos_selftest.cjs skipped"
echo
if [ "$(repo_cfg_sum "$repo_cfg")" != "$cfg_before" ]; then
  echo "FAIL a selftest changed the repository config $repo_cfg: check it (core.bare, core.worktree, user.*, remotes) before anything else"; exit 1
fi
if [ -s "$work/realbin.log" ]; then
  echo "FAIL a selftest reached the REAL sudo, or a docker / nvidia-smi call that changes state (its stub was missing or gone):"; sed 's/^/  /' "$work/realbin.log"; exit 1
fi
if [ ${#fail[@]} -gt 0 ]; then echo "${#fail[@]} of ${#tests[@]} selftests FAILED: ${fail[*]}"; exit 1; fi
echo "all ${#tests[@]} selftests passed"
if [ -n "$pass_key" ] && [ -z "$(git status --porcelain 2>/dev/null)" ] && [ "$(git rev-parse "HEAD^{tree}" 2>/dev/null)" = "$tree" ]; then   # same code, still clean: nothing changed while they ran
  mkdir -p "$pass_dir" && echo "all ${#tests[@]} passed on $(date '+%Y-%m-%d %H:%M'), $nwarn WARN line(s)" > "$pass_dir/$pass_key"
  echo "$tree" > "$pass_dir/last-full-tree"   # the base of the docs-only shortcut above
  ls -t "$pass_dir" | tail -n +51 | sed "s|^|$pass_dir/|" | xargs -r rm -f   # keep the last 50
fi
