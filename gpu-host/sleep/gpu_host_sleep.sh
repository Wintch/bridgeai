#!/bin/bash
# Can this GPU host suspend to RAM now? Run every minute by gpu-host-sleep.timer (see README.md). One JSON line per run goes to
# $STATE_DIR/observation.jsonl; the host suspends only after IDLE_MIN minutes in a row without a reason to stay up.
#   MODE=trial  (default) writes "would sleep" and does nothing
#   MODE=active suspends with `systemctl suspend`
# Reasons to stay up (any one is enough):
#   session      somebody is logged in over SSH (a pts session; the desktop's own session does not count)
#   gpu          the GPU works (utilisation above GPU_BUSY_PCT, a compute process, or a video encoder session such as a stream). Sunshine (IGNORE_GPU_PROCS) holds a
#                GPU context for as long as it runs, even with nobody connected, so it alone is not work: a stream in progress still shows as an encoder session
#   load         load average above LOAD_MAX
#   net          more than NET_KBS_MAX KB/s on the main interface during the last minute (a copy, a download, a stream)
#   apt          apt, dpkg or unattended-upgrade is running (not the helper Debian keeps running to catch a shutdown)
#   docker       a container is running that is not in IGNORE_CONTAINERS (services the gate starts show up here too)
#   process      a program that matches BUSY_PROCS runs (a game, an editor, a render)
#   gate         the GPU gate says sleep_ok is false (a service up or starting, a lease, a bench); needs GATE_TOKEN in HOST_ENV
#   maintenance  the operator's mark (gpu-host-sleep-mark): "<until-epoch> <reason>", it expires by itself
# Before sleep: when the host decides to suspend (MODE=active), it first runs every executable in BEFORE_SLEEP_DIR (default
# /etc/gpu-host-sleep/before.d), in name order, each at most BEFORE_SLEEP_MAX_S seconds (default 1800): the window for housekeeping that only
# makes sense with nobody around (e.g. the places' game dedupe). A task decides itself whether there is anything to do and returns at once
# when not. If the tasks took longer than BEFORE_SLEEP_GRACE_S (default 60), the host does NOT suspend now: the idle count goes back one
# step, so the next minute checks every reason again (someone may have arrived meanwhile) and then sleeps. Nothing here ever wakes the host.
# Check now: `gpu_host_sleep.sh --now` answers at once instead of waiting for the timer: it measures the network for NOW_NET_S seconds (10),
# does not count the caller's own SSH session, prints "would sleep" or "stays up: <reasons>" and exits 0 or 1. It writes nothing (no
# observation line, no idle count, no network sample, an expired mark stays), never runs the before-sleep tasks and never suspends.
# Why: `gpu_host_sleep.sh --why [H]` sums up the last H hours (6) of observation.jsonl: per reason the minutes, from/to, the longest run
# and the detail seen most; the longest run with no reason, and how many times the idle count peaked in active mode (each one a sleep).
# Settings: /etc/default/gpu-host-sleep (or the file named by GPU_SLEEP_CONF). Every command can be replaced by an environment variable
# of the same name in capitals (WHO, NVSMI, DOCKER, PGREP, CURL, SUSPEND) so the selftest runs with fakes.
set -u
if [ "${1:-}" = --why ]; then
  exec python3 -I - "${STATE_DIR:-/var/lib/gpu-host-sleep}/observation.jsonl" "${2:-6}" <<'PY'
import collections, datetime, json, re, sys
try:
    L = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
except OSError as e:
    sys.exit(f"no observation: {e}")
if not L:
    sys.exit("no observation yet")
hours = float(sys.argv[2])
L = [x for x in L if x["t"] >= L[-1]["t"] - hours * 3600]
hm = lambda t: datetime.datetime.fromtimestamp(t).strftime("%d/%m %H:%M")


def run(ts):
    """Longest run of consecutive minutes (one line per minute; a gap over 90 s ends a run)."""
    best = cur = 1 if ts else 0
    for a, b in zip(ts, ts[1:]):
        cur = cur + 1 if b - a <= 90 else 1
        best = max(best, cur)
    return best


free = [x["t"] for x in L if not x["reasons"]]
print(f"last {hours:g} h: {len(L)} minutes observed ({hm(L[0]['t'])} -> {hm(L[-1]['t'])}); no reason {len(free)} min")
by = collections.defaultdict(list)
for x in L:
    for r in x["reasons"]:
        k, _, d = r.partition(":")
        by[k].append((x["t"], re.sub(r"\d+", "N", d) if k in ("net", "load", "gpu") else d))
for k, v in sorted(by.items(), key=lambda kv: -len(kv[1])):
    ts = [t for t, _ in v]
    d, n = collections.Counter(d for _, d in v).most_common(1)[0]
    print(f"  {k:<12} {len(v):>4} min  {hm(ts[0])} -> {hm(ts[-1])}  longest run {run(ts)} min  most seen: {d[:60] or '-'} ({n})")
print(f"  longest run with no reason: {run(free)} min (sleeping takes IDLE_MIN of them in a row)")
peaks = [x for x, nxt in zip(L, L[1:] + [None]) if x.get("mode") == "active" and x["idle"] > 0 and (nxt is None or nxt["idle"] < x["idle"])]
print(f"  active mode, idle count peaks: {len(peaks)}" + (f", highest {max(p['idle'] for p in peaks)} min, last {hm(peaks[-1]['t'])}" if peaks else ""))
PY
fi
NOW_CHECK=0; [ "${1:-}" = --now ] && NOW_CHECK=1
CONF=${GPU_SLEEP_CONF:-/etc/default/gpu-host-sleep}
[ -f "$CONF" ] && . "$CONF"
MODE=${MODE:-trial}; IDLE_MIN=${IDLE_MIN:-10}; LOAD_MAX=${LOAD_MAX:-2.0}; NET_KBS_MAX=${NET_KBS_MAX:-200}; GPU_BUSY_PCT=${GPU_BUSY_PCT:-5}
BUSY_PROCS=${BUSY_PROCS:-'(^|/)steam$|steamwebhelper|SteamLaunch|/opt/resolve/bin/resolve|(^|/)blender( |$)|(^|/)ffmpeg( |$)'}
IGNORE_CONTAINERS=${IGNORE_CONTAINERS:-}
GATE_URL=${GATE_URL:-http://127.0.0.1:8700/state}; HOST_ENV=${HOST_ENV:-}
STATE_DIR=${STATE_DIR:-/var/lib/gpu-host-sleep}; MAINT=${MAINT_FILE:-$STATE_DIR/maintenance}
WHO=${WHO:-who}; NVSMI=${NVSMI:-nvidia-smi}; DOCKER=${DOCKER:-docker}; PGREP=${PGREP:-pgrep}; CURL=${CURL:-curl}; SUSPEND=${SUSPEND:-systemctl suspend}
NET_IFACE=${NET_IFACE:-$(ip route show default 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="dev"){print $(i+1); exit}}')}
NET_STATS=${NET_STATS:-/sys/class/net/$NET_IFACE/statistics}; LOADAVG=${LOADAVG:-/proc/loadavg}; NOW=${NOW_EPOCH:-$(date +%s)}
[ "$NOW_CHECK" = 1 ] || mkdir -p "$STATE_DIR"
reasons=()

me=""                    # --now: the caller's own SSH session is no reason. Its terminals are those of the process's ancestors (sudo with
if [ "$NOW_CHECK" = 1 ]; then   # use_pty gives the command a new pts, so `tty` alone does not name the person's own)
  me=${MY_TTYS:-$(p=$$; while [ "${p:-0}" -gt 1 ]; do ps -o tty= -p "$p" 2>/dev/null; p=$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' '); done | tr -d ' ' | sort -u | tr '\n' ' ')}
fi
# the terminal is the 2nd field ("user pts/0 ...") or the 3rd with the systemd login records of coreutils 9.5+ ("user sshd pts/1 ...")
s=$($WHO 2>/dev/null | awk -v me=" $me " '{for (i = 2; i <= 3 && i <= NF; i++) if ($i ~ /^pts\//) { if (index(me, " " $i " ") == 0) n++; break }} END {print n + 0}')
[ "$s" -gt 0 ] && reasons+=("session:$s")

g=$($NVSMI --query-gpu=utilization.gpu,encoder.stats.sessionCount --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ')
util=${g%%,*}; enc=${g##*,}; apps=$($NVSMI --query-compute-apps=name --format=csv,noheader 2>/dev/null | grep -vE "${IGNORE_GPU_PROCS:-(^|/)sunshine\$}" | grep -c .)
[[ "${util:-0}" =~ ^[0-9]+$ ]] || util=0; [[ "${enc:-0}" =~ ^[0-9]+$ ]] || enc=0
{ [ "$util" -gt "$GPU_BUSY_PCT" ] || [ "$apps" -gt 0 ] || [ "$enc" -gt 0 ]; } && reasons+=("gpu:${util}%/${apps}proc/${enc}enc")

l=$(cut -d' ' -f1 "$LOADAVG" 2>/dev/null); awk -v l="${l:-0}" -v m="$LOAD_MAX" 'BEGIN{exit !(l>m)}' && reasons+=("load:$l")

if [ "$NOW_CHECK" = 1 ] && [ -r "$NET_STATS/rx_bytes" ]; then     # --now: its own sample; the timer's net.prev is left alone
  b0=$(( $(cat "$NET_STATS/rx_bytes") + $(cat "$NET_STATS/tx_bytes") )); sleep "${NOW_NET_S:-10}"
  kbs=$(( ( $(cat "$NET_STATS/rx_bytes") + $(cat "$NET_STATS/tx_bytes") - b0 ) / 1024 / ${NOW_NET_S:-10} ))
  [ "$kbs" -gt "$NET_KBS_MAX" ] && reasons+=("net:${kbs}KB/s")
elif [ -r "$NET_STATS/rx_bytes" ]; then
  rx=$(cat "$NET_STATS/rx_bytes"); tx=$(cat "$NET_STATS/tx_bytes")
  if [ -f "$STATE_DIR/net.prev" ]; then
    read -r prx ptx pt < "$STATE_DIR/net.prev"; dt=$((NOW - pt))
    if [ "$dt" -gt 0 ] && [ "$dt" -le 300 ]; then kbs=$(( (rx - prx + tx - ptx) / 1024 / dt )); [ "$kbs" -gt "$NET_KBS_MAX" ] && reasons+=("net:${kbs}KB/s"); fi
  fi
  echo "$rx $tx $NOW" > "$STATE_DIR/net.prev"
fi

# unattended-upgrade-shutdown waits for a shutdown all the time (and shares the process name "unattended-upgr"): by command line
{ $PGREP -x 'apt|apt-get|dpkg' || $PGREP -f '(^|/)unattended-upgrade( |$)'; } >/dev/null 2>&1 && reasons+=("apt")

run=$($DOCKER ps --format '{{.Names}}' 2>/dev/null | grep -vxF -f <(printf '%s\n' $IGNORE_CONTAINERS) | tr '\n' ' ')
[ -n "${run// /}" ] && reasons+=("docker:${run% }")

[ -n "$BUSY_PROCS" ] && $PGREP -f "$BUSY_PROCS" >/dev/null 2>&1 && reasons+=("process")

if [ -n "$HOST_ENV" ] && [ -r "$HOST_ENV" ]; then
  tok=$(sed -n 's/^GATE_TOKEN=//p' "$HOST_ENV" | tail -1 | sed "s/^['\"]//; s/['\"]\$//")
  if [ -n "$tok" ]; then
    # the header goes on stdin: an argument would show the token in the process list to every local user
    esc=${tok//\\/\\\\}; esc=${esc//\"/\\\"}      # inside a quoted curl config value a backslash and a quote need one
    gj=$(printf 'header = "Authorization: Bearer %s"\n' "$esc" | $CURL -s -m 4 -K - "$GATE_URL" 2>/dev/null)
    gw=$(printf '%s' "$gj" | python3 -I -c 'import json,sys
try:
    d = json.load(sys.stdin)
    print("" if d.get("sleep_ok") is not False else ",".join(str(x) for x in (d.get("sleep_why") or ["busy"])))
except Exception:
    print("")' 2>/dev/null)
    [ -n "$gw" ] && reasons+=("gate:$gw")
  fi
fi

if [ -f "$MAINT" ]; then
  read -r mt_until mt_why < "$MAINT" || true
  if [[ "${mt_until:-}" =~ ^[0-9]+$ ]] && [ "$mt_until" -gt "$NOW" ]; then reasons+=("maintenance:${mt_why:-by-hand}")
  elif [ "$NOW_CHECK" = 1 ]; then :          # --now writes nothing: the timer removes it on its next run
  else rm -f "$MAINT"; logger -t gpu-host-sleep "maintenance mark expired or broken: removed" 2>/dev/null || true; fi
fi

if [ "$NOW_CHECK" = 1 ]; then
  if [ ${#reasons[@]} -eq 0 ]; then
    echo "would sleep: no reason to stay up (network ${kbs:-?} KB/s; MODE=$MODE, the timer suspends after IDLE_MIN=$IDLE_MIN quiet minutes in a row)"; exit 0
  fi
  echo "stays up: ${reasons[*]} (network ${kbs:-?} KB/s over ${NOW_NET_S:-10} s)"; exit 1
fi
lf="$STATE_DIR/idle_minutes"; idle=0
if [ ${#reasons[@]} -eq 0 ]; then
  # a counter that was not touched for more than 150 s means the host was asleep or the timer did not run: start again
  if [ -f "$lf" ] && [ $(( NOW - $(stat -c %Y "$lf") )) -le 150 ]; then idle=$(( $(cat "$lf" 2>/dev/null || echo 0) + 1 )); else idle=1; fi
fi
echo "$idle" > "$lf"
action=""
if [ "$idle" -ge "$IDLE_MIN" ]; then
  if [ "$MODE" = active ]; then action="sleep"; else action="trial: would sleep"; fi
fi
python3 -I -c 'import json,sys; m=sys.argv[4:]; d={"t":int(sys.argv[1]),"idle":int(sys.argv[2]),"reasons":m,"mode":sys.argv[3]}
print(json.dumps(d))' "$NOW" "$idle" "$MODE" "${reasons[@]}" >> "$STATE_DIR/observation.jsonl"
[ -f "$STATE_DIR/observation.jsonl" ] && [ "$(stat -c %s "$STATE_DIR/observation.jsonl")" -gt 1048576 ] && tail -n 2000 "$STATE_DIR/observation.jsonl" > "$STATE_DIR/observation.jsonl.new" && mv -f "$STATE_DIR/observation.jsonl.new" "$STATE_DIR/observation.jsonl"
if [ "$action" = sleep ] && [ -d "${BEFORE_SLEEP_DIR:-/etc/gpu-host-sleep/before.d}" ]; then
  bd=${BEFORE_SLEEP_DIR:-/etc/gpu-host-sleep/before.d}; t0=$(date +%s)
  for task in "$bd"/*; do
    [ -f "$task" ] && [ -x "$task" ] && [ ! -L "$task" ] || continue
    out=$(timeout --kill-after=60 "${BEFORE_SLEEP_MAX_S:-1800}" "$task" 2>&1 | tail -3 | tr '\n' ' ')
    logger -t gpu-host-sleep "before sleep: $(basename "$task"): ${out:-done}" 2>/dev/null || true
  done
  if [ $(( $(date +%s) - t0 )) -gt "${BEFORE_SLEEP_GRACE_S:-60}" ]; then
    echo $(( IDLE_MIN - 1 )) > "$lf"           # check every reason again next minute before sleeping
    logger -t gpu-host-sleep "before sleep: tasks took $(( $(date +%s) - t0 )) s: checking again before suspending" 2>/dev/null || true
    action="tasks"
  fi
fi
if [ "$action" = sleep ]; then
  echo 0 > "$lf"
  logger -t gpu-host-sleep "suspending: idle ${idle} min, no reason to stay up" 2>/dev/null || true
  [ -n "${ON_SLEEP_CMD:-}" ] && $ON_SLEEP_CMD >/dev/null 2>&1 || true
  sync; $SUSPEND
elif [ -n "$action" ] && [ "$action" != tasks ]; then
  logger -t gpu-host-sleep "$action (idle ${idle} min)" 2>/dev/null || true
fi
exit 0
