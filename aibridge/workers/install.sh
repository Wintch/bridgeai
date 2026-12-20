#!/bin/bash
# Install or update the always-on workers on THIS machine (a Debian host with Docker that never sleeps). WORKERS.md explains them.
# Idempotent and not destructive: it prints every step before it runs it, removes nothing of yours (only language files of its own copy
# that the repository no longer has), never overwrites the config, rewrites a systemd unit only when its content changed. Run it as the user the workers run as (in the docker group; no root needed).
#
#   aibridge/workers/install.sh --dry-run          print the plan, change nothing
#   aibridge/workers/install.sh                    install / update
#   IMAGE_TAR=/path/aibridge-hermes-agent-<rev>.tar aibridge/workers/install.sh
#                                                  also load the stacks' image: the tar from the build machine (ops/build_local.sh, the
#                                                  same tar ops/redeploy_router.sh takes as IMAGE_TAR), copied here by the operator;
#                                                  its .sha256 next to it is checked when present
# First run: it copies workers.json.example to ~/.config/aibridge-workers/workers.json (mode 600) and stops: edit it, run again.
set -euo pipefail
DRY=; [ "${1:-}" = --dry-run ] && DRY=1
SRC=$(cd "$(dirname "$0")" && pwd)
DEST="$HOME/.local/lib/aibridge-workers"
CONF="${WORKERS_CONFIG:-$HOME/.config/aibridge-workers/workers.json}"
UNITS="$HOME/.config/systemd/user"
say() { echo; echo "== $*"; }
run() { echo "   \$ $*"; [ -n "$DRY" ] || "$@"; }
die() { echo "STOP: $*" >&2; exit 1; }

say "1. prerequisites"
for c in python3 rsync ssh docker systemctl; do
  command -v "$c" >/dev/null && echo "   ok $c" || die "$c is missing (apt install python3 rsync openssh-client docker.io)"
done
docker info >/dev/null 2>&1 && echo "   ok docker answers for $(id -un)" || die "docker does not answer for $(id -un): add the user to the docker group (sudo usermod -aG docker $(id -un)), log in again"

say "2. files -> $DEST"
put() {   # put <source> <dest>: only when different
  if cmp -s "$1" "$2" 2>/dev/null; then echo "   same $2"; else run install -D -m "$3" "$1" "$2"; fi
}
# safefs first: the files below import it, and a timer may start one of them in the middle of an install
put "$SRC/safefs.py" "$DEST/safefs.py" 0644       # no link in a person's folder is followed (worker.py, apply.py, agenda_file.py)
put "$SRC/collect.py" "$DEST/collect.py" 0644     # the Docker host's side of a pull (fed to its python3 over ssh)
put "$SRC/worker.py" "$DEST/worker.py" 0755
put "$SRC/apply.py" "$DEST/apply.py" 0644
put "$SRC/revista_job.py" "$DEST/revista_job.py" 0644   # the revista type's pieces (worker.py imports it)
put "$SRC/agenda_file.py" "$DEST/agenda_file.py" 0644   # the agenda runner's file side: due times, locked writes (AGENDA.md)
put "$SRC/../avisos.py" "$DEST/avisos.py" 0644          # notice hours, push per type, the held notices' queue (WORKERS.md 13)
put "$SRC/../background.py" "$DEST/background.py" 0644      # the person's queue of background tasks, for the bridge (BACKGROUND_TASKS.md)
put "$SRC/../background_bridge.py" "$DEST/background_bridge.py" 0644   # carries the tasks to the isolated task worker and back
put "$SRC/../trabajos.py" "$DEST/trabajos.py" 0644      # the ledger, for `apply: direct` (with docker the image's own is used)
put "$SRC/../ops/lib/bus.py" "$DEST/lib/bus.py" 0644
put "$SRC/../ops/lib/notify.py" "$DEST/lib/notify.py" 0644   # the agenda tells the operator (ops bot) about a reminder it gave up
put "$SRC/status_push.py" "$DEST/status_push.py" 0644     # the overview's status push (step 8; off without its own config)
put "$SRC/../aibridge_lang.py" "$DEST/aibridge_lang.py" 0644   # what a person reads is in their language (without it: English)
while read -r f; do
  put "$SRC/../$f" "$DEST/$f" 0644 </dev/null
done < <(cd "$SRC/.." && find locales -type f ! -name README.md | sort)
# a language or a file removed from the repository: every file of a language's folder is read, so an old one would stay in use
if [ -d "$SRC/../locales" ] && [ -d "$DEST/locales" ]; then
  while read -r f; do
    [ -f "$SRC/../$f" ] || run rm -f "$DEST/$f"
  done < <(cd "$DEST" && find locales -type f | sort)
  [ -n "$DRY" ] || find "$DEST/locales" -mindepth 1 -type d -empty -delete
fi

say "3. config $CONF"
if [ ! -f "$CONF" ]; then
  run install -D -m 0600 "$SRC/workers.json.example" "$CONF"
  echo "   a fresh config from the example: edit host, people (stacks, remote_workdir, timezone) and the schedules, then run this again"
  exit 0
fi
[ "$(stat -c %a "$CONF")" = 600 ] || run chmod 600 "$CONF"
export WORKERS_CONFIG="$CONF"
W="python3 $DEST/worker.py"; [ -n "$DRY" ] && W="python3 $SRC/worker.py"
$W check || die "the config is not valid (above)"

say "4. image"
IMAGE=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("image", "aibridge-hermes-agent:latest"))' "$CONF")
if [ -n "${IMAGE_TAR:-}" ]; then
  [ -f "$IMAGE_TAR" ] || die "IMAGE_TAR $IMAGE_TAR does not exist"
  if [ -f "$IMAGE_TAR.sha256" ]; then
    (cd "$(dirname "$IMAGE_TAR")" && sha256sum -c --quiet "$(basename "$IMAGE_TAR").sha256") || die "IMAGE_TAR does not match its .sha256: not loading"
    echo "   ok $IMAGE_TAR matches its .sha256"
  fi
  echo "   \$ docker load < $IMAGE_TAR"; [ -n "$DRY" ] || docker load < "$IMAGE_TAR"
fi
if docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "   ok $IMAGE is here ($(docker image inspect -f '{{.Id}}' "$IMAGE" | cut -c8-19))"
else
  echo "   MISSING $IMAGE: copy the tar from the build machine and rerun with IMAGE_TAR=... (the timers are installed anyway; runs fail until then)"
fi

say "5. ssh to the Docker host (BatchMode, never wakes it)"
$W check --ssh || echo "   (not fatal: an asleep host is normal; a refused key is not: give this user's public key to the Docker host's aibridge user)"

say "6. systemd user timers -> $UNITS"
TYPES=$(python3 -c 'import json,sys; print(" ".join(json.load(open(sys.argv[1]))["types"]))' "$CONF")
BG=$(python3 -c 'import json,sys; print("bg" if "background" in json.load(open(sys.argv[1])) else "")' "$CONF")   # the background bridge (BACKGROUND_TASKS.md)
unit() {   # unit <file> <content>: only when different
  if [ -f "$UNITS/$1" ] && [ "$(cat "$UNITS/$1")" = "$2" ]; then echo "   same $1"; return; fi
  echo "   write $1"; [ -n "$DRY" ] && printf '%s\n' "$2" | sed 's/^/     | /'
  [ -n "$DRY" ] || { mkdir -p "$UNITS"; printf '%s\n' "$2" > "$UNITS/$1"; }
  CHANGED=1
}
CHANGED=
for t in $TYPES sync agenda $BG; do
  name="aibridge-worker-$t"
  extra=; acc=; delay=30
  if [ "$t" = sync ]; then cmd="sync"; tmo=30min; pers=false
  elif [ "$t" = bg ]; then
    # the background tasks' bridge (BACKGROUND_TASKS.md): once a minute it carries queued tasks to the task worker VM and brings results back;
    # it never wakes a stack. A late tick only delays a notice; no catching up needed
    cmd="bg-tick"; tmo=10min; pers=false; delay=5
  elif [ "$t" = agenda ]; then
    # the person's agenda (AGENDA.md): a long entry (subs, jobnight, revista) runs in its own detached process so a reminder due
    # meanwhile is not held up; KillMode=process lets it go on after the tick ends (its own hard timeout still applies).
    # A reminder is due on the minute: the tick fires within a second of it (systemd's default AccuracySec is 1 min) plus a few
    # seconds of spread; a tick whose agenda did not change and has nothing due reads one small cache file per person
    cmd="agenda-tick"; tmo=10min; pers=false; acc="
AccuracySec=1s"; delay=5; extra="
KillMode=process"
  else cmd="run $t"; tmo=6h; pers=true; fi
  cal=$($W schedule "$t")
  systemd-analyze calendar "$cal" >/dev/null 2>&1 || die "types.$t.schedule \"$cal\" is not a systemd OnCalendar expression (systemd-analyze calendar)"
  unit "$name.service" "[Unit]
Description=aibridge always-on worker: $cmd (WORKERS.md)
After=network-online.target

[Service]
Type=oneshot
Environment=WORKERS_CONFIG=$CONF
ExecStart=/usr/bin/python3 $DEST/worker.py $cmd
Nice=10
TimeoutStartSec=$tmo$extra"
  unit "$name.timer" "[Unit]
Description=aibridge always-on worker timer: $cmd

[Timer]
OnCalendar=$cal
Persistent=$pers
RandomizedDelaySec=$delay$acc

[Install]
WantedBy=timers.target"
done
[ -n "$CHANGED" ] && run systemctl --user daemon-reload
for t in $TYPES sync agenda $BG; do
  systemctl --user is-enabled --quiet "aibridge-worker-$t.timer" 2>/dev/null && systemctl --user is-active --quiet "aibridge-worker-$t.timer" \
    && echo "   on aibridge-worker-$t.timer" || run systemctl --user enable --now "aibridge-worker-$t.timer"
done
for u in $(ls "$UNITS" 2>/dev/null | grep -E '^aibridge-worker-.*\.timer$' || true); do
  t=${u#aibridge-worker-}; t=${t%.timer}
  [[ " $TYPES sync agenda $BG " == *" $t "* ]] || echo "   NOTE $u is no longer in the config: stop it by hand if you mean it (systemctl --user disable --now $u)"
done

say "7. timers run without a login session"
if [ "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null)" = yes ]; then echo "   ok linger is on"
else echo "   linger is OFF: the timers stop when you log out. Run once: sudo loginctl enable-linger $(id -un)"; fi

say "8. status push to the overview (WORKERS.md section 14)"
SCONF="${STATUS_CONFIG:-$HOME/.config/aibridge-status/status.json}"
if [ -f "$SCONF" ]; then
  CHANGED=
  [ "$(stat -c %a "$SCONF")" = 600 ] || run chmod 600 "$SCONF"
  STOK=$(python3 -c 'import json,os,sys; print(os.path.expanduser(json.load(open(sys.argv[1])).get("token_file") or ""))' "$SCONF")
  [ -n "$STOK" ] && [ -f "$STOK" ] || die "the drop token file named in $SCONF (token_file) is missing: pipe the overview's drop token into it, mode 600"
  [ "$(stat -c %a "$STOK")" = 600 ] || run chmod 600 "$STOK"
  WORKERS_CONFIG="$CONF" STATUS_CONFIG="$SCONF" python3 "$SRC/status_push.py" snapshot >/dev/null || die "status_push.py snapshot failed with $SCONF (above)"
  # the push reads worker.py's config like the worker units do (WORKERS_CONFIG=$CONF), and its own from the default path or $SCONF
  unit aibridge-status.service "$(cat "$SRC/status_units/aibridge-status.service")
Environment=WORKERS_CONFIG=$CONF
Environment=STATUS_CONFIG=$SCONF"
  unit aibridge-status.timer "$(cat "$SRC/status_units/aibridge-status.timer")"
  [ -n "$CHANGED" ] && run systemctl --user daemon-reload
  systemctl --user is-active --quiet aibridge-status.timer && echo "   on aibridge-status.timer" || run systemctl --user enable --now aibridge-status.timer
else
  echo "   off: no $SCONF (copy status.json.example there, mode 600, with the drop token file, then run this again)"
fi

say "done"
echo "   status:  python3 $DEST/worker.py status      events: ~/.local/share/aibridge-workers/events.jsonl (or state_dir)"
echo "   first run by hand: systemctl --user start aibridge-worker-<type>.service; journalctl --user -u aibridge-worker-<type>"
