#!/bin/sh
# install-confirmer.sh: the confirmer on the always-on wake service VM (Debian, systemd, python3). DRY RUN by default: prints what it
# would do and changes nothing. Run as root with --apply to do it. Idempotent; never overwrites confirmer.json or bot.token, never
# prints or asks for the bot token (that goes in through the operator's own terminal: step 2 below).
#   sh install-confirmer.sh            dry run
#   sudo sh install-confirmer.sh --apply
#
# Setup, in order. <confirmer-vm> is an always-on Debian machine where no agent runs, <docker-host> the machine that runs the stacks,
# <user> your sudo user on the VM.
#   1. In Telegram, @BotFather: /newbot (a bot used for nothing else), optionally /setjoingroups Disable. Do not paste the token anywhere.
#   2. Put the token on the VM from your own terminal (hidden prompt, never a chat):
#        ssh -t <user>@<confirmer-vm> 'read -rsp "token: " T; echo; sudo install -d -m 0700 /etc/bridgeai-confirmer; printf %s "$T" | sudo sh -c "umask 077; cat > /etc/bridgeai-confirmer/bot.token"; unset T'
#   3. Copy this folder and the language packs, from the repository root (before an update, remove confirmer/locales on the VM, else a
#      language the repository no longer has is installed again):
#        scp -r aibridge/ops/confirmer <user>@<confirmer-vm>:
#        scp -r aibridge/aibridge_lang.py aibridge/locales <user>@<confirmer-vm>:confirmer/
#      and on the VM: sh confirmer/install-confirmer.sh (dry run), then sudo sh confirmer/install-confirmer.sh --apply
#   4. On the VM: sudo bridgeai-confirmer getme prints @username, the bot id and the token's sha256 prefix: compare it with your token's.
#   5. In /etc/bridgeai-confirmer/confirmer.json set "allow": ["<docker-host-lan-ip>/32"] (stack containers leave through its NAT).
#   6. One token per stack, on the Docker host in ~/aibridge: python3 ops/confirmer/confirmer.py stack-token <stack> owner
#      (writes the master ops/gateways.json and prints the add-stack command to run on the VM).
#   7. Add "confirmer": {"url": "http://<confirmer-vm-lan-ip>:8790"} at the top level of ops/gateways.json, then
#      python3 ops/gateways_sync.py --check and python3 ops/gateways_sync.py.
#   8. On the VM: sudo systemctl restart bridgeai-confirmer; sudo bridgeai-confirmer check
#   9. Each person opens the confirmer bot and presses Start once (a bot cannot write first).
#  10. Test on a guest stack only, never on a real person's: docker exec <guest container> gateway web confirmar
# Firewall: tcp/8790 in from the Docker host only, tcp/443 out to api.telegram.org. A guest stack also needs, on the Docker host,
# GUEST_PINHOLES+=("<guest subnet> <confirmer-vm-lan-ip> 8790") in /etc/default/aibridge-fw and a restart of docker-user-fw.service.
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
APPLY=0; [ "${1:-}" = --apply ] && APPLY=1
ETC=/etc/bridgeai-confirmer
SHARE=/usr/local/share/bridgeai-confirmer
# the language packs: copied into this folder (step 3 above), or in the repository two folders up
LANG_SRC=
for d in "$HERE" "$HERE/../.."; do
  if [ -f "$d/aibridge_lang.py" ] && [ -d "$d/locales" ]; then LANG_SRC=$d; break; fi
done
run() { if [ "$APPLY" = 1 ]; then "$@"; else echo "would run: $*"; fi; }
if [ "$APPLY" = 1 ]; then
  [ "$(id -u)" = 0 ] || { echo "run as root (sudo sh $0 --apply)" >&2; exit 1; }
  command -v python3 >/dev/null || { echo "python3 is missing (apt-get install python3)" >&2; exit 1; }
  [ -n "$LANG_SRC" ] || { echo "the language packs are missing: copy aibridge/aibridge_lang.py and aibridge/locales into $HERE (step 3 at the top of this script); nothing installed" >&2; exit 1; }
  python3 -I "$HERE/confirmer_selftest.py" >/dev/null || { echo "the selftest fails on this machine: nothing installed" >&2; exit 1; }
else
  echo "DRY RUN (nothing changes; add --apply as root to install)"
fi
run install -d -m 0700 -o root -g root "$ETC"
run install -m 0755 "$HERE/confirmer.py" /usr/local/sbin/bridgeai-confirmer
if [ -n "$LANG_SRC" ]; then
  run install -d -m 0755 "$SHARE"
  # copied aside and swapped in whole: a copy that fails (a full disk) leaves the installed packs as they were
  run rm -rf "$SHARE/locales.new"
  run cp -r "$LANG_SRC/locales" "$SHARE/locales.new"
  run chmod -R u=rwX,go=rX "$SHARE/locales.new"
  run rm -rf "$SHARE/locales"
  run mv "$SHARE/locales.new" "$SHARE/locales"
  run install -m 0644 "$LANG_SRC/aibridge_lang.py" "$SHARE/aibridge_lang.py"
else
  echo "no language packs next to this script: copy aibridge/aibridge_lang.py and aibridge/locales here (step 3 at the top of this script)"
fi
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
  echo "not started: $ETC/bot.token is missing (step 2 at the top of this script); the unit starts once it exists: systemctl start bridgeai-confirmer"
fi
echo "then: bridgeai-confirmer check --conf $ETC/confirmer.json --token $ETC/bot.token; systemd-analyze security bridgeai-confirmer"
