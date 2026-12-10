#!/usr/bin/env bash
# Takes the newer driver that the configured package sources offer (the distribution's way, no .run). As root:
#   ./20-apt-update.sh [SUITE]          shows what apt would change; installs nothing. SUITE e.g. trixie-backports
#   ./20-apt-update.sh [SUITE] --yes    does it, after ./10-backup.sh; then restart and ./30-verify.sh
# The way back is the same as for the .run: ./90-rollback.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd); . "$here/common.sh"; need_root
suite="" yes=0
for a in "$@"; do
  case $a in --yes) yes=1;; -*) die "unknown option $a";; *) suite=$a;; esac
done
old=$(distro_version)
[ -n "$old" ] || die "the distribution's nvidia-driver is not installed: with NVIDIA's .run the way is 20-install.sh"
mapfile -t STACK < <(old_stack "$old" | awk '{print $1}')
from=$(installed nvidia-driver | awk '{print $2; exit}')
target=(${suite:+-t "$suite"})

apt-get update >/dev/null || die "apt-get update failed: fix the package sources first"
sim=$(apt-get -s install "${target[@]}" "${STACK[@]}") \
  || die "apt cannot work out the update: run 'apt-get -s install ${suite:+-t $suite }nvidia-driver' and read why"
to=$(sed -n 's/^Inst nvidia-driver \[[^]]*\] (\([^ ]*\) .*/\1/p' <<<"$sim")
if [ -z "$to" ]; then
  ! unbuilt_module "${from%%-*}" \
    || die "DKMS has no ${from%%-*} module for $(uname -r): do not restart. To go back, as root: ./90-rollback.sh"
  echo "Nothing newer: nvidia-driver $from is the newest your package sources offer${suite:+ in $suite}."
  echo "NVIDIA may have newer versions that your distribution does not package."
  exit 0
fi
new=${to%%-*}
# what would not come back with the rollback, and what would change more than the driver
extra=$(awk '/^Remv /{print $2}' <<<"$sim" | sed 's/:.*//' | sort -u | comm -13 <(printf '%s\n' "${STACK[@]%%:*}" | sort -u) -)
[ -z "$extra" ] || die "apt would also remove: $(echo $extra). Nothing was changed"
# an upgrade of a package that is not saved would stay after the way back ("Inst name [old] (new ...")
outside=$(awk '$1 == "Inst" && $3 ~ /^\[/ {print $2}' <<<"$sim" | sed 's/:.*//' | sort -u | comm -13 <(printf '%s\n' "${STACK[@]%%:*}" | sort -u) -)
[ -z "$outside" ] || die "apt would also upgrade packages the way back does not save: $(echo $outside). Nothing was changed"
# a new branch can drop the card, and a package has no list of cards to check, unlike the .run
[ "${new%%.*}" = "${old%%.*}" ] || [ -n "${NVIDIA_NEW_BRANCH:-}" ] \
  || die "$old -> $new is another driver branch: check that it still supports the card, then run again with NVIDIA_NEW_BRANCH=1"
! grep -q '^Inst linux-image' <<<"$sim" \
  || die "apt would also install another kernel: one change at a time. Update the kernel, restart, then run this again"
echo "nvidia-driver $from -> $to; packages apt would install or upgrade: $(grep -c '^Inst ' <<<"$sim")"
if [ $yes = 0 ]; then
  echo "Nothing installed. To do it: ./10-backup.sh, then ./20-apt-update.sh ${suite:+$suite }--yes"
  exit 0
fi

[ -s "$BK/packages.txt" ] && cmp -s "$BK/packages.txt" <(installed | awk -v v="^$old-" '$2 ~ v' | sort) \
  || die "run ./10-backup.sh first: the saved packages are not the ones installed now"
( cd "$BK" && sha256sum -c --quiet debs.sha256 ) || die "a backed-up .deb is missing or damaged: run ./10-backup.sh again"
[ -d "$R/lib/modules/$(uname -r)/build/include" ] \
  || die "no headers for $(uname -r), so the new module could not be built: apt-get install linux-headers-$(uname -r)"
nk=$(pending_kernel)
[ -z "$nk" ] || die "a newer kernel ($nk) is installed but not running: restart first"
mkdir -p "$(dirname "$LOG")"
exec > >(tee -a "$LOG") 2>&1
echo "== $(date -Is) 20-apt-update.sh $from -> $to"
manual=$(apt-mark showmanual | sort)
DEBIAN_FRONTEND=noninteractive apt-get install -y "${target[@]}" "${STACK[@]}" \
  || die "apt failed: do not restart. To go back, as root: ./90-rollback.sh"
# naming a package marks it manual: give back the marks of before (dpkg writes name:amd64 where apt-mark writes name)
native=$(dpkg --print-architecture)
comm -23 <(printf '%s\n' "${STACK[@]}" | sed "s/:$native\$//" | sort) <(echo "$manual") | xargs -r apt-mark auto >/dev/null
echo "$new" > "$BK/new-version.txt"
k=$(uname -r)
grep -q "^nvidia[^/]*/$new, $k, .*: installed" <<<"$(dkms status)" \
  || die "DKMS has no $new module for $k: do not restart. To go back, as root: ./90-rollback.sh"
echo "UPDATE DONE. Reboot now:  reboot   then, as your user:  ./30-verify.sh"
