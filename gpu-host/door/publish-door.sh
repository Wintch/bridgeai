#!/bin/bash
# Publishes the door from this checkout to the door machine. Usage: sh publish-door.sh USER@DOOR_HOST (a sudo user there)
# Backs up every file, changes ONLY the welcome line of nginx, tests nginx before reloading and puts everything back if a step fails.
# The language files (aibridge_lang.py and the packs that have the door's texts) go with it; the welcome line and the maintenance page are
# written there in the installation's languages (door.json "langs") by `door.py localize`.
# The public name to verify comes from DOOR_URL (default: none, then the check is skipped).
set -euo pipefail
H="${1:?usage: publish-door.sh USER@DOOR_HOST}"
R=$(cd "$(dirname "$0")" && pwd)
A=$(cd "$R/../../aibridge" && pwd)
T=$(date +%Y%m%d-%H%M%S)
[ "$(grep -c '<meta name="door-page" content="welcome">' "$R/nginx-door.conf")" = 1 ] || { echo "no welcome line in the repo nginx-door.conf"; exit 1; }
# what travels, gathered in one folder
W=$(mktemp -d)
trap 'rm -rf "$W"' EXIT
cp "$R/door.py" "$R/qrcodegen.py" "$R/nginx-door.conf" "$R/maintenance/index.html" "$A/aibridge_lang.py" "$W/"
mkdir "$W/locales"
for d in "$A"/locales/*/; do
  d=${d%/}
  [ -f "$d/gpu-host.door.door.json" ] || continue
  mkdir "$W/locales/${d##*/}"
  cp "$d/gpu-host.door.door.json" "$d/pack.json" "$W/locales/${d##*/}/"
done
# A site installed before the welcome line had its door-page mark is found by the title it had then (data of the language packs).
env -u AIBRIDGE_LOCALES_DIR python3 -I -B - "$A" > "$W/old-titles" <<'PY'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("aibridge_lang", sys.argv[1] + "/aibridge_lang.py")
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
sys.stdout.buffer.write("".join(t + "\n" for t in L.words("gpu-host.door.publish-door", "old_welcome_title")).encode("utf-8"))
PY
D=$(ssh "$H" "mktemp -d /tmp/door-publish.XXXXXXXXXX")
case "$D" in /tmp/door-publish.*) ;; *) echo "no staging folder on $H"; exit 1 ;; esac
tar -C "$W" -cf - . | ssh "$H" "tar -C '$D' --no-same-owner -xf -"
ssh -t "$H" "T=$T D='$D' bash -s" <<'REMOTE'
set -euo pipefail
trap 'rm -rf "$D"' EXIT
S=""; [ "$(id -u)" = 0 ] || S=sudo
NG=/etc/nginx/sites-available/bridgeai-door
SHARE=/usr/local/share/bridgeai-door
PAGE=/var/www/bridgeai-maintenance/index.html
$S cp -a /usr/local/sbin/bridgeai-door /usr/local/sbin/bridgeai-door.bak-$T
$S cp -a $NG $NG.bak-$T
[ -f $PAGE ] && $S cp -a $PAGE $PAGE.bak-$T
[ -f $SHARE/qrcodegen.py ] && $S cp -a $SHARE/qrcodegen.py $SHARE/qrcodegen.py.bak-$T
[ -f $SHARE/aibridge_lang.py ] && $S cp -a $SHARE/aibridge_lang.py $SHARE/aibridge_lang.py.bak-$T
[ -d $SHARE/locales ] && $S cp -a $SHARE/locales $SHARE/locales.bak-$T
undo() { echo "FAILED: putting everything back"; $S cp -a /usr/local/sbin/bridgeai-door.bak-$T /usr/local/sbin/bridgeai-door; $S cp -a $NG.bak-$T $NG
         if [ -f $PAGE.bak-$T ]; then $S cp -a $PAGE.bak-$T $PAGE; else $S rm -f $PAGE; fi
         for f in $SHARE/qrcodegen.py $SHARE/aibridge_lang.py; do if [ -f $f.bak-$T ]; then $S cp -a $f.bak-$T $f; else $S rm -f $f; fi; done
         $S rm -rf $SHARE/locales; if [ -d $SHARE/locales.bak-$T ]; then $S cp -a $SHARE/locales.bak-$T $SHARE/locales; fi
         $S nginx -t && $S systemctl reload nginx; $S systemctl restart bridgeai-door; exit 1; }
trap undo ERR
$S install -m 0755 "$D/door.py" /usr/local/sbin/bridgeai-door
$S rm -rf $SHARE/locales   # a language removed from the repository must not stay offered (the old folder is in locales.bak-$T)
$S install -d -m 0755 $SHARE $SHARE/locales
$S install -m 0644 "$D/qrcodegen.py" $SHARE/qrcodegen.py
$S install -m 0644 "$D/aibridge_lang.py" $SHARE/aibridge_lang.py
for d in "$D"/locales/*/; do
  d=${d%/}
  $S install -d -m 0755 "$SHARE/locales/${d##*/}"
  $S install -m 0644 "$d/gpu-host.door.door.json" "$d/pack.json" "$SHARE/locales/${d##*/}/"
done
# as root where needed: only root and the door can read door.json, which names the installation's languages
$S python3 -I /usr/local/sbin/bridgeai-door localize "$D/nginx-door.conf" > "$D/nginx-door.localized"
$S python3 -I /usr/local/sbin/bridgeai-door localize "$D/index.html" > "$D/index.localized"
[ -s "$D/nginx-door.localized" ]
[ -s "$D/index.localized" ]
$S install -d -m 0755 /var/www/bridgeai-maintenance
$S install -m 0644 "$D/index.localized" $PAGE
$S python3 -I - "$NG" "$D/nginx-door.localized" "$D/old-titles" <<'PY'
import sys
ng, src, old = sys.argv[1:4]
MARK = '<meta name="door-page" content="welcome">'
read = lambda path: open(path, encoding="utf-8").read().split("\n")
new = [l for l in read(src) if MARK in l]
titles = [f"<title>{t}</title>" for t in read(old) if t]
lines = read(ng)
hits = [i for i, l in enumerate(lines) if MARK in l or any(t in l for t in titles)]
if len(new) != 1 or len(hits) != 1:
    sys.exit(f"the welcome line appears {len(hits)} times in {ng} and {len(new)} times in this checkout: not touching it")
lines[hits[0]] = new[0]
open(ng, "w", encoding="utf-8").write("\n".join(lines))
PY
$S nginx -t
$S systemctl reload nginx
$S systemctl restart bridgeai-door
sleep 1
$S systemctl is-active bridgeai-door
$S /usr/local/sbin/bridgeai-door check || true
trap - ERR
echo "done; backups: *.bak-$T"
REMOTE
if [ -n "${DOOR_URL:-}" ]; then
  echo "check:"; curl -s -m 10 "$DOOR_URL/_door/login" | grep -o -E 'name="design-guide"[^>]*|min-height:2.75rem' | sort -u
fi
