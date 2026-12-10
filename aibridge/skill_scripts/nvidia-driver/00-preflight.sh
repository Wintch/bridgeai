#!/usr/bin/env bash
# Checks only: changes nothing in the system (the build test works in a temporary folder). Run as your normal user:
#   ./00-preflight.sh NVIDIA-Linux-x86_64-<version>.run
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd); . "$here/common.sh"
use_run "${1:-}"
bad=0; ok() { echo "  ok   $*"; }; no() { echo "  FAIL $*"; bad=1; }

echo "== installer $VER"
echo "  sha256 $(sha256sum "$RUN" | cut -d' ' -f1)   (note it: it is the file you checked)"
sh "$RUN" --check >/dev/null 2>&1 && ok "its own integrity check passes" || no "its own integrity check fails: download it again"

echo "== the running kernel ($(uname -r))"
[ -d "$R/lib/modules/$(uname -r)/build" ] && ok "headers present" || no "no headers (apt install linux-headers-$(uname -r))"
for t in gcc make dkms; do command -v $t >/dev/null && ok "$t" || no "$t missing"; done
k=$(pending_kernel); [ -z "$k" ] && ok "no newer kernel waiting for a restart" || no "kernel $k is installed but not running: restart first"
[ -d "$R/sys/firmware/efi" ] && echo "  note EFI boot: with Secure Boot on, an unsigned module will not load" || ok "BIOS boot: no Secure Boot"

echo "== the $MODULE module builds for this kernel (a minute or so)"
tmp=$(mktemp -d)
built=0
if build_test "$tmp"; then ok "module built"; built=1; else no "build failed, see $tmp/build.log"; fi

echo "== this installer and the card"
p=$(card_problems "$tmp/x")
if [ -z "$p" ]; then ok "the installer lists the card for the $MODULE module"; else while read -r l; do no "$l"; done <<<"$p"; fi
[ $built = 0 ] || rm -rf "$tmp"

echo "== the installed distribution driver"
old=$(distro_version)
if [ -z "$old" ]; then no "the distribution's nvidia-driver is not installed: this procedure replaces that one"
else
  mapfile -t STACK < <(old_stack "$old")
  echo "  $old, ${#STACK[@]} packages"
  extra=$(removal_extras "${STACK[@]}")
  if [ -n "$extra" ]; then no "removing them drags in packages the backup would not restore:"; echo "$extra" | sed 's/^/        /'
  else ok "removing them removes nothing else"; fi
fi

echo
[ $bad = 0 ] && echo "PREFLIGHT OK" || { echo "PREFLIGHT FAILED: do not continue"; exit 1; }
