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
# a root shell from a plain `su` has no /usr/sbin: dkms, dpkg's helpers and update-initramfs live there
PATH=$PATH:/usr/sbin:/sbin

die() { echo "STOP: $*" >&2; exit 1; }
case $MODULE in proprietary|open) ;; *) die "NVIDIA_MODULE must be proprietary or open, not '$MODULE'";; esac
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

# What apt would do besides removing the packages given: anything here would not come back with the rollback.
removal_extras() {
  local sim
  sim=$(apt-get -s remove "$@") || { echo "(apt could not simulate the removal)"; return; }
  { awk '/^Remv /{print $2}' <<<"$sim" | sed 's/:.*//' | sort -u | comm -13 <(printf '%s\n' "$@" | sed 's/:.*//' | sort -u) -
    awk '/^Inst /{print $2 " (apt would install it instead)"}' <<<"$sim"; } | sed '/^$/d'
}

# unbuilt_module VERSION: true when the driver is built by DKMS here and there is no module of VERSION for this kernel.
unbuilt_module() {
  [ -n "$(installed nvidia-kernel-dkms nvidia-open-kernel-dkms)" ] || return 1
  ! grep -q "^nvidia[^/]*/$1, $(uname -r), .*: installed" <<<"$(dkms status)"
}

# Packages a routine `apt autoremove` would take now.
orphans() { apt-get -s autoremove 2>/dev/null | awk '/^Remv /{print $2}' | sort -u; }

# PCI ids of the NVIDIA display devices.
cards() {
  local d
  for d in "$R"/sys/bus/pci/devices/*; do
    [ "$(cat "$d/vendor" 2>/dev/null)" = 0x10de ] || continue
    case "$(cat "$d/class" 2>/dev/null)" in 0x03*) cat "$d/device";; esac
  done
}

# card_problems DIR (the extracted installer): why this installer and module type cannot drive a card here.
card_problems() {
  local list="$1/supported-gpus/supported-gpus.json" id hex e found=0
  [ -f "$list" ] || { echo "the installer carries no list of supported cards"; return; }
  for id in $(cards); do
    found=1; hex=$(printf '0x%04X' "$id")
    e=$(tr -d '\n' <"$list" | grep -o '{[^{}]*}' | grep -iE "\"devid\": *\"$hex\"" | grep -v '"legacybranch"')
    if [ -z "$e" ]; then echo "driver $VER does not support the card $hex (an older card needs an older branch)"
    elif [ "$MODULE" = open ] && ! grep -q '"kernelopen"' <<<"$e"; then echo "the card $hex has no open module: use NVIDIA_MODULE=proprietary"
    elif [ "$MODULE" = proprietary ] && grep -q '"kernelopen"' <<<"$e" && ! grep -q '"gsp_proprietary_supported"' <<<"$e"; then
      echo "the card $hex works only with the open module: use NVIDIA_MODULE=open"
    fi
  done
  [ $found = 1 ] || echo "no NVIDIA card found on the PCI bus"
}

# A newer kernel that is installed but not running would boot next, without a module built and checked for it.
pending_kernel() {
  local f n
  n=$(for f in "$R"/boot/vmlinuz-*; do [ -e "$f" ] && echo "${f##*/vmlinuz-}"; done | sort -V | tail -1)
  [ -z "$n" ] || [ "$n" = "$(uname -r)" ] || [ -n "${NVIDIA_ANY_KERNEL:-}" ] || echo "$n"
}

# True in a terminal window of a desktop session: stopping the desktop would kill the window and the script with it.
in_desktop_terminal() {
  local p=$$
  while [ "${p:-0}" -gt 1 ]; do
    grep -qzE '^(WAYLAND_DISPLAY=.|DISPLAY=:)' "/proc/$p/environ" 2>/dev/null && return 0
    p=$(awk '/^PPid:/{print $2}' "/proc/$p/status" 2>/dev/null)
  done
  return 1
}
need_console() {
  [ -n "$R" ] || ! in_desktop_terminal || die "this stops the desktop: run it from a text console (Ctrl+Alt+F3, log in as root) or over SSH"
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
