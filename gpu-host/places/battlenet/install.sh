#!/bin/bash
# Run by the operator on the GPU host: puts the Battle.net scripts into ONE games place (BATTLENET.md). Opt-in; nothing else changes.
#   install.sh NAME [--game "Diablo IV"] [--library /config/SteamLibraryExtra] [--lang enUS]
#              [--label-off TEXT] [--label-kill TEXT] [--label-quake TEXT] [--container NAMEdoc] [--home /config]
# The place must be running: the files are written from inside it, as its own user, so nothing is written on the host into a folder
# the person can put links in. It downloads and starts nothing. Run again (an update), it keeps the place's values not given again.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
die() { echo "install: $*" >&2; exit 1; }
usage() { sed -n '3,4s/^# *//p' "$0" >&2; exit 2; }

[ $# -ge 1 ] || usage
name=$1; shift
[[ $name =~ ^[a-z][a-z0-9]{1,11}$ ]] || die "'$name' is not a place name"
unset game library lang off kill quake
container="${name}doc" home=/config
while [ $# -gt 0 ]; do
  [ $# -ge 2 ] || usage
  case $1 in
    --game) game=$2 ;;
    --library) library=$2 ;;
    --lang) lang=$2 ;;
    --label-off) off=$2 ;;
    --label-kill) kill=$2 ;;
    --label-quake) quake=$2 ;;
    --container) container=$2 ;;
    --home) home=$2 ;;
    *) usage ;;
  esac
  shift 2
done
[[ $home =~ ^/[A-Za-z0-9._/-]+$ ]] || die "--home must be a plain absolute path"

[ "$(docker inspect -f '{{.State.Running}}' "$container" 2>/dev/null || true)" = true ] || die "$container is not running: start the place first"
uid=$(docker exec -w / "$container" id -u abc)
[[ $uid =~ ^[1-9][0-9]*$ ]] || die "unexpected desktop user id in $container: '$uid'"

# what an earlier run set, read from inside the place as its user (as text); a flag, even an empty one, wins
old=$(docker exec -w / -u "$uid" "$container" cat "$home/.local/share/bridgeai/battlenet/battlenet.conf" 2>/dev/null || true)
kept() { printf '%s\n' "$old" | sed -n "s/^$1=//p" | head -1; }
game=${game-$(kept GAME)} game=${game:-Diablo IV}
library=${library-$(kept LIBRARY)} library=${library:-$home/SteamLibraryExtra}
lang=${lang-$(kept BATTLENET_LANG)} lang=${lang:-enUS}
off=${off-$(kept LABEL_OFF)}
kill=${kill-$(kept LABEL_KILL)}
quake=${quake-$(kept LABEL_QUAKE)}
[[ $lang =~ ^[a-z]{2}[A-Z]{2}$ ]] || die "--lang must look like enUS"
[[ $game != */* && $game != .* ]] || die "--game is a folder name"
for v in "$game" "$library" "$off" "$kill" "$quake"; do [[ $v != *$'\n'* ]] || die "a value holds a line break"; done

stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
bin=.local/bin data=.local/share/bridgeai/battlenet auto=.config/autostart
mkdir -p "$stage/$bin" "$stage/$data" "$stage/$auto"
install -m 755 "$HERE/battlenet" "$stage/$bin/battlenet"
install -m 755 "$HERE/in-session" "$stage/$bin/bridgeai-in-session"
install -m 755 "$HERE/prepare-desktop" "$stage/$bin/bridgeai-battlenet-prepare"
{
  echo "GAME=$game"
  echo "LIBRARY=$library"
  echo "BATTLENET_LANG=$lang"
  [ -z "$off" ] || echo "LABEL_OFF=$off"
  [ -z "$kill" ] || echo "LABEL_KILL=$kill"
  [ -z "$quake" ] || echo "LABEL_QUAKE=$quake"
} > "$stage/$data/battlenet.conf"
cat > "$stage/$auto/bridgeai-battlenet-prepare.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=bridgeai desktop for Battle.net
Exec=/bin/sh -c "sleep 8; PLACE_HOME=$home $home/$bin/bridgeai-battlenet-prepare > $home/$data/prepare.log 2>&1"
Terminal=false
DESKTOP

# files only, no folder entries: unpacking must not change the mode of the home or of a folder that is already there
tar -C "$stage" -cf - "$bin/battlenet" "$bin/bridgeai-in-session" "$bin/bridgeai-battlenet-prepare" "$data/battlenet.conf" \
    "$auto/bridgeai-battlenet-prepare.desktop" |
  docker exec -i -w / -u "$uid" "$container" tar -C "$home" --no-same-owner -xf -
echo "installed in $container (user $uid). Next, as BATTLENET.md says:"
echo "  docker exec -w / -u $uid $container $home/$bin/bridgeai-in-session $home/$bin/battlenet setup"
