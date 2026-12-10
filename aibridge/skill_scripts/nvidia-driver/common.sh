# NVIDIA .run driver switch on Debian: shared settings. Sourced, not run. Procedure and limits: the nvidia-driver
# skill; tests and the record of what was run: aibridge/NVIDIA_DRIVER.md.
# NVTEST_ROOT and NVTEST_PROC_MODULES are for the tests only: the first prefixes every system path and skips the root
# check, the second replaces /proc/modules (a container sees the modules of its host).
R=${NVTEST_ROOT:-}
BK=${NVIDIA_BK:-$R/var/backups/nvidia-driver}   # everything needed to go back, offline
LOG=$R/var/log/nvidia-driver-switch.log
MODPROBE_D=$R/etc/modprobe.d
NOUVEAU_CONF=$MODPROBE_D/nvidia-run-nouveau.conf           # written by 20-install, removed by 90-rollback
# Present only while 90-rollback reinstalls: DKMS then builds for the running (and newest) kernel, not all of them.
DKMS_ONE_CONF=$R/etc/dkms/framework.conf.d/zz-nvidia-rollback.conf
FULL_STAMP=$BK/initramfs-all.stamp                         # 20-install rewrote every initramfs: the rollback must too
MODULE=${NVIDIA_MODULE:-proprietary}                       # proprietary (needed before Turing) | open (Turing or newer)
# Services that keep the card open or call nvidia-smi on a timer (which loads the module again).
PROC_MODULES=${NVTEST_PROC_MODULES:-$R/proc/modules}
QUIET_UNITS=${NVIDIA_QUIET_UNITS:-"cron.service zabbix-agent2.service nvidia-persistenced.service nvidia-cdi-refresh.path nvidia-cdi-refresh.service"}
STOPPED=""

die() { echo "STOP: $*" >&2; exit 1; }
need_root() { [ -n "$R" ] || [ "$(id -u)" = 0 ] || die "run this as root (a root login on a text console)"; }

# use_run FILE: sets RUN and VER from the installer's name.
use_run() {
  [ -n "${1:-}" ] && [ -f "$1" ] || die "give the installer file: NVIDIA-Linux-x86_64-<version>.run"
  RUN=$(realpath "$1")
  VER=$(basename "$RUN" | sed -n 's/^NVIDIA-Linux-x86_64-\([0-9][0-9.]*[0-9]\)\.run$/\1/p')
  [ -n "$VER" ] || die "not an NVIDIA installer name: $(basename "$RUN")"
}

# "package version" of what is INSTALLED: a removed package stays listed with its version while its configuration
# remains, so the status has to be looked at.
installed() { dpkg-query -W -f='${db:Status-Abbrev} ${binary:Package} ${Version}\n' "$@" 2>/dev/null | awk '$1 == "ii" {print $2, $3}'; }

# The upstream version of the distribution's driver, e.g. 550.163.01 (empty if the distribution driver is not installed).
distro_version() { installed nvidia-driver | sed -n 's/^[^ ]* \([0-9][0-9.]*\)-.*/\1/p'; }

# Debian packages of the driver stack at that version (name[:arch]), one per line.
old_stack() { installed | awk -v v="^$1-" '$2 ~ v {print $1}' | sort; }

# Names that apt would remove and that are not in the list given: they would not come back with the rollback.
removal_extras() {
  local sim names
  sim=$(apt-get -s remove "$@" | awk '/^Remv /{print $2}' | sed 's/:.*//' | sort -u)
  names=$(printf '%s\n' "$@" | sed 's/:.*//' | sort -u)
  comm -13 <(echo "$names") <(echo "$sim") | sed '/^$/d'
}

# Builds the new kernel module for the running kernel inside an empty folder, installing nothing.
build_test() {
  local d="$1" src=kernel
  [ "$MODULE" = open ] && src=kernel-open
  sh "$RUN" --extract-only --target "$d/x" >/dev/null || return 1
  IGNORE_CC_MISMATCH=1 make -C "$d/x/$src" -j"$(nproc)" KERNEL_UNAME="$(uname -r)" modules >"$d/build.log" 2>&1 \
    && [ -f "$d/x/$src/nvidia.ko" ] && [ -f "$d/x/$src/nvidia-drm.ko" ]
}

gpu_pids() { { fuser /dev/nvidia* 2>/dev/null || true; } | tr -s ' ' '\n' | sed '/^$/d' | sort -un; }

# Frees the GPU and unloads the old modules; fails if a module stays loaded. Call it AFTER
# `systemctl isolate`: isolate starts again every service that multi-user.target wants.
release_gpu() {
  local u m i pids
  for u in $QUIET_UNITS; do
    if systemctl is-active --quiet "$u"; then STOPPED="$STOPPED $u"; fi
    systemctl stop "$u" 2>/dev/null || true
  done
  # logind keeps a user's services alive for 10 s after the session ends, so wait longer than that
  for i in $(seq 1 20); do [ -z "$(gpu_pids)" ] && break; sleep 1; done
  pids=$(gpu_pids)
  if [ -n "$pids" ]; then
    echo "still using the GPU after 20 s, stopping them:"
    ps -o pid,user,cmd -p "$(echo $pids | tr ' ' ',')" || true
    kill -TERM $pids 2>/dev/null || true
    sleep 5
    pids=$(gpu_pids)
    [ -z "$pids" ] || kill -KILL $pids 2>/dev/null || true
    sleep 1
  fi
  for m in nvidia_drm nvidia_modeset nvidia_uvm nvidia; do rmmod "$m" 2>/dev/null || true; done
  ! grep -q '^nvidia' "$PROC_MODULES"
}

restart_stopped() { [ -z "$STOPPED" ] || systemctl start $STOPPED 2>/dev/null || true; }
