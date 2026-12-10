#!/usr/bin/env bash
# Saves what is needed to go back to the distribution driver without a network. Writes only under the backup folder.
# As root: ./10-backup.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); . "$here/common.sh"; need_root
old=$(distro_version)
[ -n "$old" ] || die "the distribution's nvidia-driver is not installed: nothing to back up with this procedure"
mapfile -t STACK < <(old_stack "$old")
[ "${#STACK[@]}" -gt 0 ] || die "no packages found at $old"

# After an update that did not build its module, a new backup would replace the only way back with the broken state.
# The same shows after the person's own package upgrade and a new kernel, so the refusal names the ways on.
if [ "${NVIDIA_REPLACE_BACKUP:-}" != 1 ] && unbuilt_module "$old" && [ -s "$BK/packages.txt" ] && ! cmp -s "$BK/packages.txt" <(installed | awk -v v="^$old-" '$2 ~ v' | sort); then
  die "DKMS has no $old module for this kernel, and $BK holds another version: that backup is the way back (./90-rollback.sh).
If only the headers are missing, 'apt-get install linux-headers-$(uname -r)' builds the module: then restart and check the
driver before a new backup. If $old came from your own package upgrade and you give up the saved version:
NVIDIA_REPLACE_BACKUP=1 ./10-backup.sh. That backup has no module for this kernel, so it is no way back until one builds;
the replaced one is kept in $BK/previous."
fi

new=$BK/staging                      # built aside: a backup that fails leaves the previous one as it was
rm -rf "$new"; mkdir -p "$new/debs" "$BK/moved"
echo "$old" > "$new/old-version.txt"
installed | awk -v v="^$old-" '$2 ~ v' | sort > "$new/packages.txt"
apt-mark showmanual | sort > "$new/manual.txt"
uname -r > "$new/kernel.txt"

# apt downloads as the user _apt: lend it the folder, or it complains for every package
chown -R _apt "$new/debs" 2>/dev/null || true
( cd "$new/debs" && while read -r pkg ver; do apt-get download "$pkg=$ver" >/dev/null || exit 1; done < "$new/packages.txt" ) \
  || die "a package could not be downloaded; the previous backup, if there is one, is untouched"
chown -R root:root "$new/debs" 2>/dev/null || true
n=$(find "$new/debs" -name '*.deb' | wc -l)
[ "$n" -ge "$(wc -l < "$new/packages.txt")" ] || die "downloaded $n .deb files for $(wc -l < "$new/packages.txt") packages"
cp -a "$MODPROBE_D" "$new/modprobe.d"
( cd "$new" && sha256sum debs/*.deb > debs.sha256 )

# a backup replaced on purpose is kept aside: it is the only one that was known to work
if [ "${NVIDIA_REPLACE_BACKUP:-}" = 1 ] && [ -d "$BK/debs" ]; then
  rm -rf "$BK/previous"; mkdir -p "$BK/previous"
  mv "$BK/debs" "$BK/etc" "$BK"/*.txt "$BK/debs.sha256" "$BK/previous/"
fi
rm -rf "$BK/debs" "$BK/etc"; mkdir -p "$BK/etc"
mv "$new/modprobe.d" "$BK/etc/"
mv "$new"/debs "$new"/*.txt "$new/debs.sha256" "$BK/"
rmdir "$new"
echo "BACKUP OK: $n packages of $old in $BK ($(du -sh "$BK" | cut -f1))."
echo "Next, either the distribution's newer package:  ./20-apt-update.sh [SUITE] --yes"
echo "or NVIDIA's installer, from a root login on a text console (Ctrl+Alt+F3):  ./20-install.sh NVIDIA-Linux-x86_64-<version>.run --yes"
