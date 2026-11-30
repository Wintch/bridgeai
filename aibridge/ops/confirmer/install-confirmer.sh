#!/bin/sh
# install-confirmer.sh: the confirmer on the always-on wake service VM (Debian, systemd, python3). DRY RUN by default: prints what it
# would do and changes nothing. Run as root with --apply to do it. Idempotent; never overwrites confirmer.json or bot.token, never
# prints or asks for the bot token (that goes in through the operator's own terminal: see README.md, step 2).
#   sh install-confirmer.sh            dry run
#   sudo sh install-confirmer.sh --apply
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
APPLY=0; [ "${1:-}" = --apply ] && APPLY=1
ETC=/etc/bridgeai-confirmer
run() { if [ "$APPLY" = 1 ]; then "$@"; else echo "would run: $*"; fi; }
if [ "$APPLY" = 1 ]; then
  [ "$(id -u)" = 0 ] || { echo "run as root (sudo sh $0 --apply)" >&2; exit 1; }
  command -v python3 >/dev/null || { echo "python3 is missing (apt-get install python3)" >&2; exit 1; }
  python3 -I "$HERE/confirmer_selftest.py" >/dev/null || { echo "the selftest fails on this machine: nothing installed" >&2; exit 1; }
else
  echo "DRY RUN (nothing changes; add --apply as root to install)"
fi
run install -d -m 0700 -o root -g root "$ETC"
run install -m 0755 "$HERE/confirmer.py" /usr/local/sbin/bridgeai-confirmer
if [ -f "$ETC/confirmer.json" ]; then echo "kept $ETC/confirmer.json"
elif [ "$APPLY" = 1 ]; then
  (umask 077; printf '{\n "listen": "0.0.0.0:8790",\n "allow": [],\n "stacks": {}\n}\n' > "$ETC/confirmer.json")
  echo "wrote an empty $ETC/confirmer.json (0600): fill \"allow\", then add stacks with: bridgeai-confirmer add-stack ..."
else echo "would write an empty $ETC/confirmer.json (0600)"; fi
run install -m 0644 "$HERE/bridgeai-confirmer.service" /etc/systemd/system/bridgeai-confirmer.service
run systemctl daemon-reload
run systemctl enable bridgeai-confirmer
if [ -f "$ETC/bot.token" ]; then
  run systemctl restart bridgeai-confirmer
else
  echo "not started: $ETC/bot.token is missing (README.md step 2); the unit starts once it exists: systemctl start bridgeai-confirmer"
fi
echo "then: bridgeai-confirmer check --conf $ETC/confirmer.json --token $ETC/bot.token; systemd-analyze security bridgeai-confirmer"
