#!/usr/bin/env bash
# Replaces the distribution's driver with NVIDIA's .run. Ends the desktop session. As root, from a text console:
#   ./20-install.sh NVIDIA-Linux-x86_64-<version>.run --yes
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); . "$here/common.sh"; need_root
use_run "${1:-}"
[ "${2:-}" = "--yes" ] || die "this ends your desktop session and replaces the graphics driver. Add --yes to go on"
[ -s "$BK/packages.txt" ] && [ -s "$BK/debs.sha256" ] || die "no backup in $BK: run 10-backup.sh first"
[ "$(distro_version)" = "$(cat "$BK/old-version.txt")" ] || die "the backup is of another driver version: run 10-backup.sh again"
( cd "$BK" && sha256sum -c --quiet debs.sha256 ) || die "the backup is damaged: run 10-backup.sh again"
k=$(pending_kernel); [ -z "$k" ] || die "kernel $k is installed but not running: restart first"
need_console
mkdir -p "$(dirname "$LOG")"
exec > >(tee -a "$LOG") 2>&1
echo "== $(date -Is) 20-install.sh $VER ($MODULE)"
CHANGED=0
on_exit() {
  local rc=$?
  restart_stopped
  [ $rc = 0 ] && return
  echo
  if [ $CHANGED = 0 ]; then echo "FAILED before removing anything. Desktop back with: systemctl isolate graphical.target"
  else echo "FAILED. The way back is: ./90-rollback.sh"; fi
}
trap on_exit EXIT

echo "== 1/8 build prerequisites"
apt-get install -y dkms libglvnd-dev pkg-config "linux-headers-$(uname -r)" >/dev/null

echo "== 2/8 build the new module first, while the old driver is still in place"
tmp=$(mktemp -d -p "$BK")
build_test "$tmp" || die "the $VER module does not build for $(uname -r): see $tmp/build.log"
p=$(card_problems "$tmp/x")
[ -z "$p" ] || die "$p"
rm -rf "$tmp"

echo "== 3/8 end the graphical session"
systemctl isolate multi-user.target

echo "== 4/8 free the GPU and unload the old modules"
release_gpu || die "an nvidia module is still loaded (see: fuser -v /dev/nvidia*)"

echo "== 5/8 remove the distribution's driver packages (not purged: configuration stays)"
mapfile -t STACK < <(awk '{print $1}' "$BK/packages.txt")
extra=$(removal_extras "${STACK[@]}")
[ -z "$extra" ] || die "the removal would also drop packages the backup does not hold: $extra"
CHANGED=1
# removing the Debian packages drops their nouveau blacklist: write ours first, so the initramfs they
# regenerate on removal already carries it
printf 'blacklist nouveau\noptions nouveau modeset=0\n' > "$NOUVEAU_CONF"
before=$(orphans)
apt-get remove -y "${STACK[@]}"
# the stack's dependencies are orphans now: keep them, or an autoremove would leave the way back without them
comm -13 <(echo "$before") <(orphans) | sed '/^$/d' > "$BK/kept.txt"
[ ! -s "$BK/kept.txt" ] || xargs apt-mark manual < "$BK/kept.txt" >/dev/null
# the Debian redirect rules (nvidia -> nvidia-current) would stop the new modules from loading
if [ -f "$MODPROBE_D/nvidia.conf" ]; then mv "$MODPROBE_D/nvidia.conf" "$BK/moved/nvidia.conf"; fi

echo "== 6/8 installer integrity check"
sh "$RUN" --check

echo "== 7/8 install $VER ($MODULE module, registered with DKMS)"
# The last two flags switch off what Debian's nvidia-installer-cleanup (stays installed) plants to stop the .run:
# a marker that answers "abort" in a silent run, and /usr/lib/nvidia/pre-install, which kills the installer.
sh "$RUN" --silent --no-questions --ui=none \
  --kernel-module-type="$MODULE" --dkms --install-compat32-libs --no-cc-version-check \
  --no-check-for-alternate-installs --no-distro-scripts ${NVIDIA_EXTRA_FLAGS:-}
echo "$VER" > "$BK/new-version.txt"

echo "== 8/8 initramfs and a first load of the module"
touch "$FULL_STAMP"
update-initramfs -u -k all >/dev/null
depmod -a
modprobe nvidia
nvidia-smi --query-gpu=name,driver_version --format=csv,noheader

echo
echo "INSTALL DONE. Reboot now:  reboot"
echo "After the login, run ./30-verify.sh as your user. If anything is wrong, as root: ./90-rollback.sh"
