#!/usr/bin/env bash
# Checks after the restart. Changes nothing. Run as your normal user: ./30-verify.sh [VERSION]
# NVIDIA_TEST_IMAGE=<local image> also checks that a container gets the host's driver.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd); . "$here/common.sh"
want=${1:-$(cat "$BK/new-version.txt" 2>/dev/null)}
[ -n "$want" ] || die "which version? ./30-verify.sh <version>"
bad=0; ok() { echo "  ok   $*"; }; no() { echo "  FAIL $*"; bad=1; }

v=$(nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | sort -u)   # one line per card
[ "$v" = "$want" ] && ok "driver $v loaded" || no "driver is '$v', expected $want"
# (read whole first: with pipefail, `... | grep -q` fails when grep stops reading before the writer ends)
grep -q "^nvidia[^/]*/$want, $(uname -r), .*installed" <<<"$(dkms status 2>/dev/null)" \
  && ok "DKMS has the module for this kernel" || no "DKMS does not list the $want module for $(uname -r)"
# /sys/module/nvidia_drm/parameters/modeset is readable by root only: look at the screen connectors, which exist
# only with modesetting on. A machine with no monitor has nothing to check here.
kms=0; seen=""
for c in "$R"/sys/class/drm/card*-*; do
  [ -e "$c" ] && [ "$(basename "$(readlink -f "$c/device/device/driver")")" = nvidia ] && kms=1
done
[ $kms = 1 ] && ok "nvidia-drm drives the screen connectors (modesetting on)" \
  || { seen=" (but read the note on screen connectors)"; echo "  note no screen connector on nvidia-drm: fine on a machine with no monitor, not fine on a desktop"; }
# A .run installed over another .run can take the generic GL/EGL libraries with it: CUDA still works, Vulkan sees no card.
miss=""; for l in libGL.so.1 libEGL.so.1 libGLX.so.0; do [ -e "$R/usr/lib/x86_64-linux-gnu/$l" ] || miss="$miss $l"; done
[ -z "$miss" ] && ok "GL and EGL libraries present" || no "missing$miss: as root, apt-get install --reinstall libgl1 libegl1 libglx0"
if [ -n "${NVIDIA_TEST_IMAGE:-}" ]; then
  seen_by=$(docker run --rm --gpus all --entrypoint nvidia-smi "$NVIDIA_TEST_IMAGE" --query-gpu=driver_version --format=csv,noheader 2>&1)
  grep -qx "$want" <<<"$seen_by" && ok "a container sees driver $want" || no "a container does not see driver $want"
fi
echo "== still by hand: the programs that matter here, video playback, suspend and wake"
echo
[ $bad = 0 ] && echo "VERIFY OK$seen" || { echo "VERIFY FAILED. To go back, as root: ./90-rollback.sh"; exit 1; }
