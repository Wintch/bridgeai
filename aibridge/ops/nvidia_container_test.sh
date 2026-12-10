#!/bin/bash
# Runs the NVIDIA driver scripts (skill_scripts/nvidia-driver) for real in a throwaway Debian 13 container: the
# distribution's driver is installed, backed up, replaced by the .run (DKMS builds for the host's kernel) and
# brought back with the network disconnected, twice; then updated from backports with 20-apt-update.sh and brought back. Only what needs a real machine is replaced: systemctl,
# modprobe, rmmod, nvidia-smi. A container sees the modules loaded on its host, so the installer is also told to go on
# with a driver already running and not to load the new one. No card is used and nothing on this machine changes.
#   ops/nvidia_container_test.sh /path/NVIDIA-Linux-x86_64-<version>.run [debian-version-to-expect]
# Needs docker, the network for the first part (about 1 GB of packages) and 10-20 minutes. Not part of the selftests.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
run=$(realpath "${1:?give the NVIDIA installer file}")
name=nvidia-driver-test-$$
f=$(basename "$run")
fails=0
check() { if eval "$2" >/dev/null 2>&1; then echo "ok   $1"; else echo "FAIL $1"; fails=$((fails + 1)); fi; }
x() { docker exec -e NVTEST_PROC_MODULES=/dev/null -e NVIDIA_EXTRA_FLAGS="--allow-installation-with-running-driver --skip-module-load" -w /s "$name" bash -c "$1"; }
ver() { x 'dpkg-query -W -f="\${Version}" nvidia-driver'; }
installed() { grep -q "^Status: install ok installed" <<<"$(x 'dpkg -s nvidia-driver')"; }
step() { local t=$SECONDS; echo "== $1"; x "$2" >"$log/$3.log" 2>&1; rc=$?; echo "   exit $rc, $((SECONDS - t)) s ($log/$3.log)"; return $rc; }

log=$(mktemp -d)
trap 'docker rm -f "$name" >/dev/null 2>&1' EXIT
docker run -d --name "$name" -v "$here/../skill_scripts/nvidia-driver:/s:ro" -v "$run:/run-file/$f:ro" debian:13 sleep infinity >/dev/null || exit 1

step "prepare: Debian's driver, headers for $(uname -r)" '
  set -e; export DEBIAN_FRONTEND=noninteractive
  sed -i "s/^Components: main$/Components: main contrib non-free non-free-firmware/" /etc/apt/sources.list.d/debian.sources
  printf "#!/bin/sh\nexit 0\n" > /usr/local/sbin/systemctl; chmod +x /usr/local/sbin/systemctl
  apt-get update
  apt-get install -y build-essential dkms kmod psmisc "linux-headers-$(uname -r)" nvidia-driver
  for c in modprobe rmmod; do printf "#!/bin/sh\nexit 0\n" > /usr/local/sbin/$c; chmod +x /usr/local/sbin/$c; done
  printf "#!/bin/sh\necho stub\n" > /usr/local/sbin/nvidia-smi; chmod +x /usr/local/sbin/nvidia-smi
' prepare || { tail -20 "$log/prepare.log"; exit 1; }

old=$(ver)
echo "   distribution driver: $old"
x 'apt-mark showmanual | sort' > "$log/manual.before"

step "backup" './10-backup.sh' backup; check "backup succeeds" '[ $rc = 0 ]'
step "install $f" "./20-install.sh /run-file/$f --yes" install; check "install succeeds" '[ $rc = 0 ]'
[ $rc = 0 ] || tail -25 "$log/install.log"
new=$(sed -n 's/^NVIDIA-Linux-x86_64-\(.*\)\.run$/\1/p' <<<"$f")
check "the distribution package is gone" '! installed'
check "DKMS has $new for the running kernel" 'grep -q "nvidia/$new.*$(uname -r).*installed" <<<"$(x "dkms status")"'
check "Debian's installer hook is there (so the flag that skips it matters)" 'x "test -x /usr/lib/nvidia/pre-install"'
check "verify script agrees on DKMS" 'grep -q "ok   DKMS" <<<"$(x "./30-verify.sh")"'

step "a routine autoremove before going back" 'DEBIAN_FRONTEND=noninteractive apt-get -y autoremove' autoremove; check "autoremove runs" '[ $rc = 0 ]'
check "verify finds the GL and EGL libraries, also after the autoremove" 'grep -q "ok   GL and EGL" <<<"$(x "./30-verify.sh")"'
docker network disconnect bridge "$name" || exit 1
for n in 1 2; do
  step "rollback $n, no network" './90-rollback.sh' rollback$n; check "rollback $n succeeds" '[ $rc = 0 ]'
  [ $rc = 0 ] || tail -25 "$log/rollback$n.log"
  check "rollback $n: nvidia-driver back at $old" 'installed && [ "$(ver)" = "$old" ]'
  check "rollback $n: DKMS has the old module for the running kernel" 'grep -q "nvidia-current/${old%-*}.*$(uname -r).*installed" <<<"$(x "dkms status")"'
  check "rollback $n: no $new left in DKMS" '! grep -q "$new" <<<"$(x "dkms status")"'
  check "rollback $n: the one-kernel DKMS override is gone" '! x "test -e /etc/dkms/framework.conf.d/zz-nvidia-rollback.conf"'
  x 'apt-mark showmanual | sort' > "$log/manual.after$n"
  check "rollback $n: no package of the stack left marked manual" '! comm -13 "$log/manual.before" "$log/manual.after$n" | grep -qiE "nvidia|cuda|nvcuvid"'
  check "rollback $n: dpkg is consistent" '[ -z "$(x "dpkg --audit")" ]'
done

# the distribution's way: a newer package revision from backports, and the same way back
docker network connect bridge "$name" || exit 1
step "backports as a source, and a fresh backup" '
  printf "Types: deb\nURIs: http://deb.debian.org/debian\nSuites: trixie-backports\nComponents: main contrib non-free non-free-firmware\nSigned-By: /usr/share/keyrings/debian-archive-keyring.gpg\n" > /etc/apt/sources.list.d/backports.sources
  ./10-backup.sh' backports; check "backup before the update succeeds" '[ $rc = 0 ]'
versions() { x 'dpkg-query -W -f="\${db:Status-Abbrev} \${binary:Package} \${Version}\n" | grep "^ii" | sort'; }
versions > "$log/packages.before-update"
step "what the update would change" './20-apt-update.sh trixie-backports' preview; check "preview succeeds and installs nothing" '[ $rc = 0 ] && [ "$(ver)" = "$old" ]'
sed 's/^/   /' "$log/preview.log" | tail -4
step "package update" './20-apt-update.sh trixie-backports --yes' update; check "update succeeds" '[ $rc = 0 ]'
[ $rc = 0 ] || tail -25 "$log/update.log"
check "nvidia-driver moved to the backports revision" '[[ $(ver) == *bpo* ]]'
check "verify agrees on DKMS after the update" 'grep -q "ok   DKMS" <<<"$(x "./30-verify.sh")"'
docker network disconnect bridge "$name" || exit 1
step "rollback of the update, no network" './90-rollback.sh' rollback3; check "rollback of the update succeeds" '[ $rc = 0 ]'
[ $rc = 0 ] || tail -25 "$log/rollback3.log"
check "nvidia-driver back at $old" '[ "$(ver)" = "$old" ]'
versions > "$log/packages.after-rollback"
check "every package that was there is back at its version" '[ -z "$(comm -23 "$log/packages.before-update" "$log/packages.after-rollback")" ]'
x 'apt-mark showmanual | sort' > "$log/manual.after3"
check "no package of the stack left marked manual" '! comm -13 "$log/manual.before" "$log/manual.after3" | grep -qiE "nvidia|cuda|nvcuvid"'
check "dpkg is consistent" '[ -z "$(x "dpkg --audit")" ]'

echo; [ $fails = 0 ] && echo "ALL OK (logs in $log)" || { echo "$fails FAILED (logs in $log)"; exit 1; }
