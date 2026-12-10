#!/usr/bin/env bash
# Saves what is needed to go back to the distribution driver without a network. Writes only under the backup folder.
# As root: ./10-backup.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); . "$here/common.sh"; need_root
old=$(distro_version)
[ -n "$old" ] || die "the distribution's nvidia-driver is not installed: nothing to back up with this procedure"
mapfile -t STACK < <(old_stack "$old")
[ "${#STACK[@]}" -gt 0 ] || die "no packages found at $old"

mkdir -p "$BK/debs" "$BK/etc" "$BK/moved"
rm -f "$BK/debs"/*.deb               # a second run must not keep files of another version
echo "$old" > "$BK/old-version.txt"
installed | awk -v v="^$old-" '$2 ~ v' | sort > "$BK/packages.txt"
apt-mark showmanual | sort > "$BK/manual.txt"
uname -r > "$BK/kernel.txt"

# apt downloads as the user _apt: lend it the folder, or it complains for every package
chown -R _apt "$BK/debs" 2>/dev/null || true
trap 'chown -R root:root "$BK/debs" 2>/dev/null || true' EXIT
( cd "$BK/debs" && while read -r pkg ver; do apt-get download "$pkg=$ver" >/dev/null; done < "$BK/packages.txt" )
n=$(find "$BK/debs" -name '*.deb' | wc -l)
[ "$n" -ge "$(wc -l < "$BK/packages.txt")" ] || die "downloaded $n .deb files for $(wc -l < "$BK/packages.txt") packages"

rm -rf "$BK/etc/modprobe.d"
cp -a "$MODPROBE_D" "$BK/etc/modprobe.d"
( cd "$BK" && sha256sum debs/*.deb > debs.sha256 )
echo "BACKUP OK: $n packages of $old in $BK ($(du -sh "$BK" | cut -f1))."
echo "Next, from a root login on a text console (Ctrl+Alt+F3): ./20-install.sh NVIDIA-Linux-x86_64-<version>.run --yes"
