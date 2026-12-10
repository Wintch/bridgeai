#!/usr/bin/env bash
# Goes back to the distribution's driver, offline, from the backup. Safe to run more than once.
# As root, from a text console if the desktop does not come up:  ./90-rollback.sh
# It builds the old module only for the running (and newest) kernel, to be quick. Once the desktop is back:
#   ./90-rollback.sh --other-kernels    (builds it for the older kernels too; nothing is stopped)
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd); . "$here/common.sh"; need_root
if [ "${1:-}" = "--other-kernels" ]; then
  rc=0
  for d in "$R"/lib/modules/*/build; do
    [ -e "$d/include" ] || continue
    k=${d%/build}; k=${k##*/}
    echo "== $k"
    dkms autoinstall -k "$k" && update-initramfs -u -k "$k" || rc=1
  done
  dkms status | grep -i nvidia
  exit $rc
fi
need_console
[ -s "$BK/packages.txt" ] && [ -d "$BK/debs" ] || die "no backup in $BK: as root, 'apt install nvidia-driver' from the distribution instead"
( cd "$BK" && sha256sum -c --quiet debs.sha256 ) || die "a backed-up .deb is damaged"
old=$(cat "$BK/old-version.txt"); new=$(cat "$BK/new-version.txt" 2>/dev/null || true)
started=$(mktemp)
mkdir -p "$(dirname "$LOG")" "$(dirname "$DKMS_ONE_CONF")"
exec > >(tee -a "$LOG") 2>&1
echo "== $(date -Is) 90-rollback.sh to $old"
trap 'rm -f "$DKMS_ONE_CONF" "$started"; restart_stopped' EXIT

echo "== 1/6 end the graphical session"
systemctl isolate multi-user.target || true
release_gpu || echo "an nvidia module is still loaded; going on, the reboot replaces it"

echo "== 2/6 remove NVIDIA's installation"
rc=0
if command -v nvidia-uninstall >/dev/null; then nvidia-uninstall --silent || nvidia-installer --uninstall --silent || rc=1; fi
[ -z "$new" ] || dkms remove "nvidia/$new" --all 2>/dev/null || true

echo "== 3/6 put back the Debian configuration that was moved aside"
rm -f "$NOUVEAU_CONF"
[ -f "$BK/moved/nvidia.conf" ] && cp -a "$BK/moved/nvidia.conf" "$MODPROBE_D/nvidia.conf"

echo "== 4/6 reinstall the saved packages"
printf 'autoinstall_all_kernels=""\n' > "$DKMS_ONE_CONF"
# no package sources: otherwise apt downloads the same versions from the network instead of using the files
apt-get install -y --allow-downgrades -o Dir::Etc::sourcelist=/dev/null -o Dir::Etc::sourceparts=/dev/null "$BK"/debs/*.deb || rc=1
dpkg --configure -a || rc=1
# installing by file marks every package as manual: give back the marks of before
# (dpkg writes name:amd64 where apt-mark writes name)
native=$(dpkg --print-architecture)
comm -23 <(awk '{print $1}' "$BK/packages.txt" | sed "s/:$native\$//" | sort) <(sort "$BK/manual.txt") | xargs -r apt-mark auto >/dev/null
[ ! -s "$BK/kept.txt" ] || xargs apt-mark auto < "$BK/kept.txt" >/dev/null

echo "== 5/6 rebuild modules and initramfs"
rm -f "$DKMS_ONE_CONF"
dkms autoinstall || true
depmod -a
k=$(uname -r)
if [ -f "$FULL_STAMP" ]; then update-initramfs -u -k all && rm -f "$FULL_STAMP" || rc=1
elif [ "$R/boot/initrd.img-$k" -nt "$started" ]; then echo "initramfs already rebuilt by the package install"
else update-initramfs -u -k "$k" || rc=1; fi

echo "== 6/6 check"
[ "$(distro_version)" = "$old" ] || rc=1
# the exact version: after a package update the upstream version can be the same and only the revision differ
while read -r p v; do
  [ "$(installed "$p" | awk '{print $2}')" = "$v" ] || { echo "not installed at $v: $p"; rc=1; }
done < "$BK/packages.txt"
installed nvidia-driver
dkms status | grep -i nvidia || true
grep -q "^nvidia[^/]*/$old, $k, .*: installed" <<<"$(dkms status)" || { echo "DKMS has no $old module installed for $k"; rc=1; }
echo
[ $rc = 0 ] || die "the old driver is NOT back: read the lines above ($LOG) before restarting"
echo "ROLLBACK DONE in $((SECONDS / 60)) min $((SECONDS % 60)) s. Reboot now:  reboot   (after it, nvidia-smi must say $old)"
echo "Later, with the desktop back, as root: ./90-rollback.sh --other-kernels   (module for the older kernels)"
