# shellcheck shell=bash
# ROLE=gpu of the unattended installer: a clean Debian 13 machine becomes a GPU host whose gate serves speech to text.
# Sourced by install.sh after lib.sh; defines role_main. Run it through install.sh, never by itself.
#
# Steps: G01 preflight, G02 base packages, G03 kernel, G04 NVIDIA driver, G05 card, G06 Docker, G07 NVIDIA Container
# Toolkit, G08 service account, G09 code, G10 sudo rule, G11 host.env, G12 stt image, G13 containers reach the card,
# G14 gate, G15 speech to text answers, G16 stt container, G17 one job through the gate, G18 wake-on-LAN, G19 sleep.
#
# Once a run has completed, code that differs from the copy it is run from is replaced only with UPDATE_CODE=yes.
# Exit: 0 everything that can be verified was; 1 a step failed; 3 a reboot is needed (reboot, then run the same command).
# BIND_ADDR=auto is loopback: speech to text asks for no token, so it is on the network only when the answers name an address.
# Without a card (ALLOW_NO_GPU=yes, for a rehearsal) the card-only steps say so and are skipped.
# The answers keys are described in answers.gpu.example. It reuses the repository's own scripts: gate/install_gate.sh,
# run_services.sh, lib/image_tag.py, sleep/install_sleep.sh, sudo/sudoers.gpu-host and the wake-on-LAN udev template.
#
# GPU_ROOT (normally empty) is put in front of the system paths this file reads and writes: only the selftest sets it.

GPU_ROOT="${GPU_ROOT:-}"
GPU_MIN_DRIVER=550                      # the stt image is built on CUDA 12.4
GPU_MIN_FREE_GB=25                      # stt image (CUDA base), its build cache and the Whisper model
GPU_TOOLKIT_KEY_URL=https://nvidia.github.io/libnvidia-container/gpgkey
GPU_TOOLKIT_FPR=C95B321B61E88C1809C4F759DDCAE044F796ECB0      # NVIDIA CORPORATION (Open Source Projects), checked before use
GPU_MODEL_WAIT_S="${GPU_MODEL_WAIT_S:-3600}"     # first start downloads about 1.6 GB
GPU_REBOOT=()                            # reasons a reboot is needed
GPU_APT_UPDATED=0

# ---------------------------------------------------------------------------------------------------------- small helpers
gpu_has_pkg() { [ "$(dpkg-query -W -f='${Status}' "$1" 2>/dev/null)" = "install ok installed" ]; }

gpu_apt_update() {
  apt_repair
  [ "$GPU_APT_UPDATED" = 1 ] && return 0
  run apt-get -o DPkg::Lock::Timeout=900 update
  GPU_APT_UPDATED=1
}

gpu_apt_install() {
  gpu_apt_update
  run apt-get -o DPkg::Lock::Timeout=900 -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold \
      install -y --no-install-recommends "$@"
}

gpu_state() { printf '%s/gpu/%s' "$STATE_DIR" "$1"; }
gpu_state_read() { cat "$(gpu_state "$1")" 2>/dev/null || true; }
gpu_state_write() { mkdir -p "$STATE_DIR/gpu" && printf '%s\n' "$2" > "$(gpu_state "$1")"; }

gpu_need_reboot() { GPU_REBOOT+=("$1"); say "      reboot needed: $1"; }

gpu_as_user() {   # run a command as the service account, with its user systemd reachable
  ( cd "$GPU_HOME" 2>/dev/null || cd /
    exec runuser -u "$GPU_USER" -- env -u XDG_CONFIG_HOME -u XDG_STATE_HOME HOME="$GPU_HOME" USER="$GPU_USER" LOGNAME="$GPU_USER" \
      XDG_RUNTIME_DIR="/run/user/$GPU_UID" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$GPU_UID/bus" "$@" )
}

gpu_user_facts() {
  GPU_UID=$(id -u "$GPU_USER" 2>/dev/null || true)
  GPU_HOME=$(getent passwd "$GPU_USER" 2>/dev/null | cut -d: -f6 || true)
  [ -n "$GPU_HOME" ] || GPU_HOME="/home/$GPU_USER"
  GPU_REPO="$GPU_HOME/bridgeai"
  GPU_HOST_ENV="$GPU_REPO/gpu-host/host.env"
}

# ---------------------------------------------------------------------------------------------------------------- answers
gpu_answers() {
  answers_allow "ROLE GPU_USER ALLOW_NO_GPU UPDATE_CODE GATE_TOKEN GATE_BENCH_TOKEN BIND_ADDR DOCKER_DATA_ROOT DOCKER_DNS SLEEP_MODE WAKE_ON_LAN WOL_IFACE WAKE_OFF" "ROLE GPU_USER"
  # secrets first: nothing printed from here on may show them
  secret "$(ans GATE_TOKEN)"; secret "$(ans GATE_BENCH_TOKEN)"
  GPU_USER=$(ans GPU_USER)
  GPU_ALLOW_NO_GPU=$(ans ALLOW_NO_GPU no)
  GPU_SLEEP_ASKED=$(ans SLEEP_MODE)
  GPU_WOL=$(ans WAKE_ON_LAN yes)
  GPU_BIND_ASKED=$(ans BIND_ADDR auto)
  GPU_DATA_ROOT=$(ans DOCKER_DATA_ROOT)
  GPU_DNS=$(ans DOCKER_DNS)
  GPU_WAKE_OFF=$(ans WAKE_OFF)
  local ip4='^((25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\.){3}(25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])$' k v d
  [[ $GPU_USER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "GPU_USER is not a valid account name"
  [ "$GPU_USER" != root ] || die "GPU_USER must not be root: the gate runs as an ordinary account"
  account_refuse GPU_USER "$GPU_USER"
  [[ $GPU_ALLOW_NO_GPU =~ ^(yes|no)$ ]] || die "ALLOW_NO_GPU must be yes or no"
  [[ $GPU_WOL =~ ^(yes|no)$ ]] || die "WAKE_ON_LAN must be yes or no"
  [[ $(ans UPDATE_CODE no) =~ ^(yes|no)$ ]] || die "UPDATE_CODE must be yes or no"
  [[ $GPU_SLEEP_ASKED =~ ^(|trial|active|off)$ ]] || die "SLEEP_MODE must be trial, active or off"
  [ "$GPU_BIND_ASKED" = auto ] || [[ $GPU_BIND_ASKED =~ $ip4 ]] || die "BIND_ADDR must be auto or an IPv4 address of this machine"
  case "$GPU_BIND_ASKED" in
    auto|0.0.0.0|127.0.0.1) ;;
    *) ! command -v ip >/dev/null 2>&1 || ip -4 -o addr show 2>/dev/null | awk '{sub(/\/.*/, "", $4); print $4}' | grep -qxF "$GPU_BIND_ASKED" \
         || die "BIND_ADDR=$GPU_BIND_ASKED is not an address of this machine: the gate could not listen on it" ;;
  esac
  [ -z "$GPU_DATA_ROOT" ] || [[ $GPU_DATA_ROOT =~ ^/[A-Za-z0-9_./-]+$ ]] || die "DOCKER_DATA_ROOT must be an absolute path"
  local dns=()
  read -r -a dns <<<"${GPU_DNS//,/ }"
  for d in "${dns[@]}"; do [[ $d =~ $ip4 ]] || die "DOCKER_DNS must be IPv4 addresses separated by commas"; done
  GPU_DNS=$(IFS=,; echo "${dns[*]}")      # one form for the check and for daemon.json (no spaces, no empty entries)
  [ "$GPU_DATA_ROOT" = / ] || GPU_DATA_ROOT=${GPU_DATA_ROOT%/}
  [[ $(ans WOL_IFACE) =~ ^[A-Za-z0-9_.-]{0,15}$ ]] || die "WOL_IFACE is not a network interface name"
  [[ $GPU_WAKE_OFF =~ ^[A-Za-z0-9_\ ]*$ ]] || die "WAKE_OFF must be names from /proc/acpi/wakeup separated by spaces"
  for k in GATE_TOKEN GATE_BENCH_TOKEN; do
    v=$(ans "$k")
    [ -z "$v" ] || [[ $v =~ ^[A-Za-z0-9_.+/=-]{16,128}$ ]] || die "$k must be 16 to 128 characters of A-Z a-z 0-9 _ . + / = -"
  done
  [ -z "$(ans GATE_TOKEN)" ] || [ "$(ans GATE_TOKEN)" != "$(ans GATE_BENCH_TOKEN)" ] || die "GATE_BENCH_TOKEN must differ from GATE_TOKEN"
  gpu_user_facts
}

# ------------------------------------------------------------------------------------------------------------- G01 facts
gpu_has_card() {   # an NVIDIA display or 3D controller on the PCI bus
  local d
  for d in "$GPU_ROOT"/sys/bus/pci/devices/*; do
    [ "$(cat "$d/vendor" 2>/dev/null)" = 0x10de ] || continue
    case "$(cat "$d/class" 2>/dev/null)" in 0x03*) return 0 ;; esac
  done
  return 1
}

gpu_secure_boot() {   # exit 0 when UEFI Secure Boot is on
  local f="$GPU_ROOT/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
  [ -r "$f" ] && [ "$(od -An -t u1 -j4 -N1 "$f" 2>/dev/null | tr -d ' ')" = 1 ]
}

gpu_free_gb() {   # free GB where Docker keeps its data (the nearest folder that exists)
  local d="${GPU_DATA_ROOT:-}"
  [ -n "$d" ] || d=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)
  [ -n "$d" ] || d=/var/lib/docker
  while [ ! -d "$d" ] && [ "$d" != / ]; do d=$(dirname "$d"); done
  df -Pk "$d" 2>/dev/null | awk 'NR==2 {printf "%d", $4/1048576}'
}

gpu_data_root_check() {   # another data directory hides every image and volume Docker has: never by itself
  [ -n "$GPU_DATA_ROOT" ] && command -v docker >/dev/null 2>&1 || return 0
  local cur; cur=$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)
  [ -n "$cur" ] && [ "$cur" != "$GPU_DATA_ROOT" ] || return 0
  [ -z "$(docker images -q 2>/dev/null || true)$(docker volume ls -q 2>/dev/null || true)" ] \
    || die "DOCKER_DATA_ROOT=$GPU_DATA_ROOT: Docker keeps images or volumes in $cur and they would not move. Move that folder yourself (with Docker stopped) and set data-root, or leave DOCKER_DATA_ROOT out"
}

gpu_sleep_precheck() {   # what SLEEP_MODE=active needs, said before the long steps (and again once ethtool is installed)
  local cur i
  if [ -z "$GPU_SLEEP_ASKED" ]; then
    cur=$(gpu_conf_mode)
    [[ $cur =~ ^(|trial|active|off)$ ]] || die "MODE in $(gpu_sleep_conf) is '$cur': it must be trial, active or off (or set SLEEP_MODE in the answers)"
  fi
  [ "$(gpu_sleep_mode)" = active ] || return 0
  [ "$GPU_WOL" = yes ] || die "SLEEP_MODE=active needs wake-on-LAN, and WAKE_ON_LAN=no: a machine that suspends without it stays off until someone presses the button"
  command -v ethtool >/dev/null 2>&1 || return 0
  i=$(gpu_wol_iface)
  [ -n "$i" ] && gpu_wol_supported "$i" \
    || die "SLEEP_MODE=active needs wake-on-LAN, and ${i:-no interface} does not offer wake by magic packet (usual for a virtual network card)"
}

gpu_preflight() {
  STEP_ID=G01; STEP_NAME="preflight"
  local os="$GPU_ROOT/etc/os-release" free
  [ "$( . "$os" 2>/dev/null; echo "${ID:-}:${VERSION_ID:-}")" = debian:13 ] || die "this installer is for Debian 13 (see $os)"
  [ "$(dpkg --print-architecture 2>/dev/null)" = amd64 ] || die "only amd64 is supported"
  [ -d "$GPU_ROOT/run/systemd/system" ] || die "systemd is not running"
  [ -d "$REPO_ROOT/gpu-host" ] && [ -d "$REPO_ROOT/stt" ] || die "the copy of the repository has no gpu-host/ and stt/ folders next to aibridge/"
  local was wi
  was=$(gpu_state_read code)
  [ ! -e "$(gpu_state complete)" ] || [ -z "$was" ] || [ "$was" = "$GPU_USER" ] || [ "$(ans UPDATE_CODE no)" = yes ] \
    || die "this machine was installed with GPU_USER=$was and the answers say $GPU_USER: use GPU_USER=$was (or UPDATE_CODE=yes to install again for $GPU_USER)"
  wi=$(ans WOL_IFACE)
  [ "$GPU_WOL" != yes ] || [ -z "$wi" ] || [ -e "$GPU_ROOT/sys/class/net/$wi" ] || die "WOL_IFACE=$wi: there is no such network interface"
  gpu_data_root_check
  gpu_sleep_precheck
  GPU_CARD=0; gpu_has_card && GPU_CARD=1
  if [ "$GPU_CARD" = 0 ]; then
    [ "$GPU_ALLOW_NO_GPU" = yes ] || die "no NVIDIA card found on the PCI bus. For a rehearsal without a card set ALLOW_NO_GPU=yes"
    say "[G01] no NVIDIA card found: rehearsal (ALLOW_NO_GPU=yes), card-only steps are skipped"
  elif gpu_secure_boot && ! nvidia-smi >/dev/null 2>&1; then
    die "Secure Boot is on: the driver's kernel module would not load. Turn Secure Boot off in the firmware (or enroll a signing key by hand), then run again"
  fi
  if ! docker image inspect stt:gpu >/dev/null 2>&1; then
    free=$(gpu_free_gb)
    [ "${free:-0}" -ge "$GPU_MIN_FREE_GB" ] || die "only ${free:-0} GB free for Docker data; $GPU_MIN_FREE_GB GB are needed (set DOCKER_DATA_ROOT to a larger disk)"
  fi
  say "[G01] preflight: ok (Debian 13 amd64, NVIDIA card: $([ "$GPU_CARD" = 1 ] && echo yes || echo no))"
  STEP_ID=""; STEP_NAME=""
}

# ------------------------------------------------------------------------------------------------------ G02 base packages
GPU_BASE_PKGS=(ca-certificates curl python3 sudo iproute2 procps kmod pciutils ethtool gpg dbus-user-session espeak-ng)

gpu_base_check() {
  local p missing=()
  for p in "${GPU_BASE_PKGS[@]}"; do gpu_has_pkg "$p" || missing+=("$p"); done
  [ ${#missing[@]} -eq 0 ] || { WHY="missing: ${missing[*]}"; return 1; }
}
gpu_base_apply() { gpu_apt_install "${GPU_BASE_PKGS[@]}"; }

# ------------------------------------------------------------------------------------------------------------- G03 kernel
# The "cloud" kernel of Debian's VM images is built without the graphics subsystem (no CONFIG_DRM) and the NVIDIA module
# does not build for it: such a machine gets the generic kernel as its boot default.
gpu_newest_generic() {
  local f
  for f in "$GPU_ROOT"/boot/vmlinuz-*-amd64; do
    [ -e "$f" ] || continue
    case "$f" in *cloud*) continue ;; esac
    echo "${f##*/vmlinuz-}"
  done | sort -V | tail -n 1
}

gpu_target_kernel() {   # the kernel the driver has to work on: the running one, or the generic one that will boot next
  local r n; r=$(uname -r)
  case "$r" in
    *cloud*) gpu_newest_generic ;;
    *) n=$(gpu_newest_generic)
       # no headers for the running kernel but for a newer installed one (the sources no longer carry the old ones): that one
       if [ ! -e "$GPU_ROOT/lib/modules/$r/build/Makefile" ] && [ -n "$n" ] && [ -e "$GPU_ROOT/lib/modules/$n/build/Makefile" ]; then echo "$n"
       else echo "$r"; fi ;;
  esac
}

gpu_grub_default() { { awk '$1 == "linux" {print $2; exit}' "$GPU_ROOT/boot/grub/grub.cfg" 2>/dev/null || true; } | sed 's|.*/vmlinuz-||'; }

gpu_kernel_check() {
  local t r; r=$(uname -r); t=$(gpu_target_kernel)
  [ -n "$t" ] || { WHY="running the cloud kernel $r and no generic kernel installed"; return 1; }
  [ -e "$GPU_ROOT/lib/modules/$t/build/Makefile" ] || { WHY="no kernel headers for $t"; return 1; }
  gpu_has_pkg linux-headers-amd64 || { WHY="linux-headers-amd64 not installed (the module would not follow kernel updates)"; return 1; }
  case "$r" in *cloud*) [ "$(gpu_grub_default)" = "$t" ] || { WHY="GRUB still boots another kernel first"; return 1; } ;; esac
}

gpu_kernel_apply() {
  local r; r=$(uname -r)
  case "$r" in
    *cloud*)
      say "      the running kernel $r cannot carry the NVIDIA driver: installing the generic kernel and making it the default"
      gpu_apt_install linux-image-amd64 linux-headers-amd64
      command -v update-grub >/dev/null || fail "no update-grub: make the generic kernel the boot default by hand"
      mkdir -p "$GPU_ROOT/etc/default/grub.d"
      # computed at every update-grub, so it follows kernel updates
      printf '%s\n' '# bridgeai installer: boot the newest generic (not "cloud") kernel, the NVIDIA module needs it' \
        'GRUB_TOP_LEVEL="$(ls /boot/vmlinuz-*-amd64 2>/dev/null | grep -v cloud | sort -V | tail -n 1)"' \
        > "$GPU_ROOT/etc/default/grub.d/zz-bridgeai-kernel.cfg"
      run update-grub ;;
    *)
      gpu_apt_update
      if apt-cache show "linux-headers-$r" >/dev/null 2>&1; then gpu_apt_install "linux-headers-$r" linux-headers-amd64
      else   # the sources no longer carry this kernel's headers: take the newest kernel, a reboot follows
        gpu_apt_install linux-image-amd64 linux-headers-amd64
      fi ;;
  esac
}

# ------------------------------------------------------------------------------------------------------------- G04 driver
GPU_DRIVER_PKGS=(nvidia-kernel-dkms nvidia-smi nvidia-persistenced nvidia-suspend-common libcuda1 libnvidia-ml1 libnvidia-encode1 libnvcuvid1 firmware-nvidia-gsp)

gpu_module_built() {   # KERNEL: is there an NVIDIA module for it (Debian names it nvidia-current)
  modinfo -k "$1" nvidia-current >/dev/null 2>&1 || modinfo -k "$1" nvidia >/dev/null 2>&1
}

gpu_pkg_broken() {   # prints a driver package that dpkg left half way (a kill or a power loss during apt)
  local p
  for p in "${GPU_DRIVER_PKGS[@]}" nvidia-driver nvidia-open-kernel-dkms nvidia-open; do
    case "$(dpkg-query -W -f='${db:Status-Status}' "$p" 2>/dev/null || true)" in
      half-installed|half-configured|unpacked|triggers-awaited|triggers-pending) echo "$p"; return 0 ;;
    esac
  done
  return 1
}

gpu_driver_check() {
  local t p; t=$(gpu_target_kernel)
  if p=$(gpu_pkg_broken); then WHY="the package $p is only half installed"; return 1; fi
  if [ -n "$(gpu_state_read driver.boot)" ]; then      # the installer's own driver: all of it must be there
    for p in "${GPU_DRIVER_PKGS[@]}"; do gpu_has_pkg "$p" || { WHY="$p is not installed"; return 1; }; done
  fi
  command -v nvidia-smi >/dev/null 2>&1 || { WHY="nvidia-smi is not installed"; return 1; }
  [ -n "$t" ] && gpu_module_built "$t" || { WHY="no NVIDIA kernel module for ${t:-the target kernel}"; return 1; }
}

gpu_apt_candidate() { apt-cache policy "$1" 2>/dev/null | awk '$1 == "Candidate:" {print $2}'; }

gpu_nonfree_sources() {
  gpu_apt_update
  local c f="$GPU_ROOT/etc/apt/sources.list.d/bridgeai-nvidia-debian.sources" comps=""
  c=$(gpu_apt_candidate nvidia-kernel-dkms); [ -n "$c" ] && [ "$c" != "(none)" ] || comps="contrib non-free"
  c=$(gpu_apt_candidate firmware-nvidia-gsp); [ -n "$c" ] && [ "$c" != "(none)" ] || comps="$comps non-free-firmware"
  [ -n "$comps" ] || return 0
  say "      adding the Debian components: $comps"
  printf '%s\n' "# bridgeai installer: the NVIDIA driver packaged by Debian" \
    "Types: deb" "URIs: http://deb.debian.org/debian" "Suites: trixie trixie-updates" "Components: $comps" \
    "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg" "" \
    "Types: deb" "URIs: http://security.debian.org/debian-security" "Suites: trixie-security" "Components: $comps" \
    "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg" > "$f"
  GPU_APT_UPDATED=0; gpu_apt_update
}

gpu_driver_apply() {
  local t p other=""; t=$(gpu_target_kernel)
  apt_repair
  for p in nvidia-driver nvidia-kernel-dkms nvidia-open-kernel-dkms nvidia-open; do gpu_has_pkg "$p" && other="$p"; done
  # a driver that is not this installer's (maybe from another source): never replace it, only build what is missing
  if [ -n "$other" ] && [ -z "$(gpu_state_read driver.boot)" ]; then
    say "      a driver package ($other) is already installed: building its module for $t"
    command -v nvidia-smi >/dev/null 2>&1 || gpu_apt_install nvidia-smi
    gpu_module_built "$t" || run dkms autoinstall -k "$t"
  else
    gpu_nonfree_sources
    say "      installing Debian's NVIDIA driver and building the module (several minutes)"
    # noted first: an install cut in the middle must still be followed by "reboot", not by "the card does not answer"
    gpu_state_write driver.boot "$(cat "$GPU_ROOT/proc/sys/kernel/random/boot_id" 2>/dev/null)"
    gpu_apt_install "${GPU_DRIVER_PKGS[@]}"
  fi
}

# --------------------------------------------------------------------------------------------------------------- G05 card
gpu_driver_version() { nvidia-smi --query-gpu=driver_version --format=csv,noheader 2>/dev/null | head -n 1 | tr -d ' '; }

gpu_card_step() {
  STEP_ID=G05; STEP_NAME="the card answers to the driver"
  local v name boot
  if [ "$GPU_CARD" = 0 ]; then
    say "[G05] card check: no card found, skipped"; note_skip "card checks (nvidia-smi): no card found"
    STEP_ID=""; STEP_NAME=""; return 0
  fi
  if ! nvidia-smi >/dev/null 2>&1 && [ "$DRY_RUN" = 0 ] && [ ! -d "$GPU_ROOT/sys/module/nouveau" ]; then
    modprobe nvidia-current >/dev/null 2>&1 || modprobe nvidia >/dev/null 2>&1 || true
  fi
  if nvidia-smi >/dev/null 2>&1; then
    v=$(gpu_driver_version)
    [ "${v%%.*}" -ge "$GPU_MIN_DRIVER" ] 2>/dev/null || die "NVIDIA driver $v is older than $GPU_MIN_DRIVER: update it first"
    name=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -n 1)
    say "[G05] card: $name, driver $v"; note_ok "driver $v answers for $name"
  elif [ "$DRY_RUN" = 1 ]; then
    say "[G05] card: the driver does not answer yet (a reboot would follow its installation)"
  else
    boot=$(cat "$GPU_ROOT/proc/sys/kernel/random/boot_id" 2>/dev/null)
    if [ "$(gpu_target_kernel)" != "$(uname -r)" ] || [ -d "$GPU_ROOT/sys/module/nouveau" ] || [ "$(gpu_state_read driver.boot)" = "$boot" ]; then
      gpu_need_reboot "the NVIDIA module can only load after a restart"
    else
      die "the driver is installed and the machine was restarted, but the card does not answer: see 'dmesg | grep -i -e nvidia -e NVRM'"
    fi
  fi
  STEP_ID=""; STEP_NAME=""
}

# ------------------------------------------------------------------------------------------------------------- G06 Docker
gpu_daemon_json() {   # check | write [BIP POOLS]: data-root and dns of /etc/docker/daemon.json (ranges only when given and
  # not set yet); other settings untouched
  python3 -I - "$1" "$GPU_ROOT/etc/docker/daemon.json" "$GPU_DATA_ROOT" "$GPU_DNS" "${2:-}" "${3:-}" <<'PY'
import json, os, sys
mode, path, root, dns, bip, pools = sys.argv[1:7]
try:
    with open(path) as f:
        cur = json.load(f)
except FileNotFoundError:
    cur = {}
new = dict(cur)
if root:
    new["data-root"] = root
if dns:
    new["dns"] = dns.split(",")
if bip:
    new.setdefault("bip", bip)
if pools:
    new.setdefault("default-address-pools", [{"base": p, "size": 16} for p in pools.split()])
if new == cur:
    sys.exit(0)
if mode == "check":
    sys.exit(1)
os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path + ".tmp", "w") as f:
    json.dump(new, f, indent=2)
    f.write("\n")
os.replace(path + ".tmp", path)
PY
}

gpu_docker_restart() {
  local n; n=$(docker ps -q 2>/dev/null | wc -l)
  [ "$n" = 0 ] || fail "$n containers are running and Docker has to be restarted: stop them, then run again"
  run systemctl restart docker
}

gpu_docker_check() {
  command -v docker >/dev/null 2>&1 || { WHY="docker is not installed"; return 1; }
  docker info >/dev/null 2>&1 || { WHY="the Docker daemon does not answer"; return 1; }
  docker buildx version >/dev/null 2>&1 || { WHY="docker buildx is missing"; return 1; }
  gpu_daemon_json check || { WHY="daemon.json does not have DOCKER_DATA_ROOT / DOCKER_DNS yet"; return 1; }
  systemctl is-enabled --quiet docker 2>/dev/null || { WHY="docker does not start at boot"; return 1; }
}

gpu_docker_apply() {
  local had=0 changed=0 hold=0 bip="" pools="" peers="" plan rc="$GPU_ROOT/usr/sbin/policy-rc.d"
  command -v docker >/dev/null 2>&1 && had=1
  docker_note_state
  if [ "$had" = 0 ]; then   # a new Docker takes only ranges that cover nothing this machine talks to (a route would swallow it)
    peers=$(helper ssh-peers) || fail "could not list where SSH logins come from"
    plan=$(helper docker-plan "$peers" "" 2>&1) || fail "$plan"
    bip=$(sed -n 's/^bip=//p' <<<"$plan"); pools=$(sed -n 's/^pools=//p' <<<"$plan")
  fi
  if [ -n "$bip" ] || ! gpu_daemon_json check; then
    [ "$had" = 0 ] || [ "$(docker ps -q 2>/dev/null | wc -l)" = 0 ] || fail "containers are running and daemon.json has to change: stop them, then run again"
    gpu_daemon_json write "$bip" "$pools" || fail "could not write /etc/docker/daemon.json (is it valid JSON?)"
    changed=1
  fi
  if [ "$had" = 0 ]; then
    # the package would start the daemon itself: hold it until the way back is armed
    mkdir -p "${rc%/*}"
    if apt_hold_services "$rc"; then hold=1; fi
    gpu_apt_install docker.io docker-cli docker-buildx
    if [ "$hold" = 1 ]; then apt_release_services "$rc"; fi
    docker_start "$peers"
  else
    docker buildx version >/dev/null 2>&1 || gpu_apt_install docker-buildx
    [ "$changed" = 0 ] || gpu_docker_restart
    run systemctl enable --now docker
  fi
}

# ------------------------------------------------------------------------------------------------------------ G07 toolkit
gpu_toolkit_check() {
  local hook since
  gpu_has_pkg nvidia-container-toolkit || { WHY="nvidia-container-toolkit is not installed"; return 1; }
  hook=$(command -v nvidia-container-runtime-hook || true)
  [ -n "$hook" ] || { WHY="the container runtime hook is not on the PATH"; return 1; }
  # Docker learns about --gpus when it starts: it must have started after the hook was installed
  since=$(systemctl show docker -p ActiveEnterTimestamp --value 2>/dev/null)
  [ -n "$since" ] && [ "$(date -d "$since" +%s 2>/dev/null || echo 0)" -ge "$(stat -c %Z "$hook" 2>/dev/null || echo 9999999999)" ] \
    || { WHY="Docker has not been restarted since the toolkit was installed"; return 1; }
}

gpu_toolkit_apply() {
  local key="$GPU_ROOT/etc/apt/keyrings/nvidia-container-toolkit.asc" list="$GPU_ROOT/etc/apt/sources.list.d/nvidia-container-toolkit.sources" tmp
  if ! gpu_has_pkg nvidia-container-toolkit; then
    if ! grep -rqs "libnvidia-container" "$GPU_ROOT/etc/apt/sources.list.d" "$GPU_ROOT/etc/apt/sources.list"; then
      tmp=$(mktemp -d)
      run curl -fsSL --retry 3 -o "$tmp/key.asc" "$GPU_TOOLKIT_KEY_URL"
      key_is_only "$tmp/key.asc" "$GPU_TOOLKIT_FPR" "$tmp" \
        || { rm -rf "$tmp"; fail "the key file of NVIDIA's repository has another fingerprint, or more than that one key: not added"; }
      mkdir -p "$(dirname "$key")" && install -m 0644 "$tmp/key.asc" "$key"
      rm -rf "$tmp"
      printf '%s\n' "# bridgeai installer: NVIDIA Container Toolkit" "Types: deb" \
        "URIs: https://nvidia.github.io/libnvidia-container/stable/deb/amd64" "Suites: /" \
        "Signed-By: /etc/apt/keyrings/nvidia-container-toolkit.asc" > "$list"
      GPU_APT_UPDATED=0
    fi
    gpu_apt_install nvidia-container-toolkit
  fi
  gpu_docker_restart
}

# ---------------------------------------------------------------------------------------------------- G08 service account
gpu_user_manager_has_docker() {
  local pid gid
  pid=$(systemctl show "user@$GPU_UID.service" -p MainPID --value 2>/dev/null)
  gid=$(getent group docker | cut -d: -f3)
  [ -n "$gid" ] && [ "${pid:-0}" != 0 ] && awk '$1 == "Groups:"' "$GPU_ROOT/proc/$pid/status" 2>/dev/null | tr ' \t' '\n\n' | grep -qx "$gid"
}

gpu_account_check() {
  gpu_user_facts
  [ -n "$GPU_UID" ] || { WHY="no account $GPU_USER"; return 1; }
  [ "$GPU_UID" != 0 ] || { WHY="$GPU_USER is uid 0"; return 1; }
  local g; g=" $(id -nG "$GPU_USER" 2>/dev/null) "
  [[ $g == *" docker "* && $g == *" systemd-journal "* ]] || { WHY="$GPU_USER is not in the groups docker and systemd-journal"; return 1; }
  [ "$(loginctl show-user "$GPU_USER" -p Linger --value 2>/dev/null)" = yes ] || { WHY="linger is off"; return 1; }
  gpu_user_manager_has_docker || { WHY="the account's systemd manager is not running with the docker group"; return 1; }
}

gpu_account_apply() {
  local i
  [ -n "$GPU_UID" ] || run useradd --create-home --shell /bin/bash --user-group "$GPU_USER"
  gpu_user_facts
  [ "$GPU_UID" != 0 ] || fail "GPU_USER must not be a uid 0 account"
  run usermod -aG docker,systemd-journal "$GPU_USER"
  run loginctl enable-linger "$GPU_USER"
  # a manager that was running before usermod keeps the old groups: the gate (a user unit) could not use Docker
  if gpu_user_manager_has_docker; then :; else run systemctl restart "user@$GPU_UID.service"; fi
  for i in $(seq 1 30); do [ -S "/run/user/$GPU_UID/bus" ] && break; sleep 1; done
}

# --------------------------------------------------------------------------------------------------------------- G09 code
gpu_code_files() {   # the parts of the repository a GPU host runs; tts/, LICENSE and the gate's language packs go along when the copy has them
  ( cd "$REPO_ROOT" || exit 1
    local p have=(gpu-host stt)
    for p in tts LICENSE aibridge/aibridge_lang.py aibridge/locales; do [ ! -e "$p" ] || have+=("$p"); done
    find "${have[@]}" \( -name __pycache__ -o -name '*.pyc' -o -name host.env \) -prune -o -type f -print | LC_ALL=C sort )
}

gpu_code_check() {
  local f
  [ -d "$GPU_REPO" ] || { WHY="$GPU_REPO does not exist"; return 1; }
  while IFS= read -r f; do
    cmp -s "$REPO_ROOT/$f" "$GPU_REPO/$f" || { WHY="$f differs"; return 1; }
    [ ! -x "$REPO_ROOT/$f" ] || [ -x "$GPU_REPO/$f" ] || { WHY="$f is not executable"; return 1; }
  done < <(gpu_code_files)
}

gpu_code_apply() {
  # an installed host is updated on purpose only: this copy may be older than what it runs
  # code that this installer did not put there (a host set up by hand or by the pipeline) counts as installed too
  if [ "$(ans UPDATE_CODE no)" != yes ] && [ -f "$GPU_REPO/gpu-host/gate/gate.py" ] \
     && { [ -e "$(gpu_state complete)" ] || [ ! -e "$(gpu_state code)" ]; }; then
    fail "$GPU_REPO holds code that differs from this copy (it may be older). Update it on purpose with UPDATE_CODE=yes"
  fi
  gpu_state_write code "$GPU_USER"      # noted before the first file: a copy cut in the middle is still the installer's own
  gpu_as_user mkdir -p "$GPU_REPO" || fail "cannot create $GPU_REPO"
  # root reads the source, the account writes its own files; nothing in the target is deleted (host.env lives there)
  gpu_code_files | tar -C "$REPO_ROOT" -cf - -T - | gpu_as_user tar -C "$GPU_REPO" -xf - --no-same-owner \
    || fail "could not copy the code to $GPU_REPO"
}

# --------------------------------------------------------------------------------------------------------------- G10 sudo
gpu_sudoers_text() { sed "s/^User_Alias GPU_ACCOUNT = CHANGE_ME\$/User_Alias GPU_ACCOUNT = $GPU_USER/" "$REPO_ROOT/gpu-host/sudo/sudoers.gpu-host"; }

gpu_sudo_check() {
  local f="$GPU_ROOT/etc/sudoers.d/91-gpu-host-min"
  [ -f "$f" ] && cmp -s <(gpu_sudoers_text) "$f" || { WHY="the sudo rule is not installed"; return 1; }
  [ "$(stat -c %a "$f")" = 440 ] || { WHY="the sudo rule has the wrong mode"; return 1; }
  gpu_as_user sudo -n -l /usr/bin/nvidia-smi -pl 130 >/dev/null 2>&1 || { WHY="$GPU_USER may not set the power limit with sudo"; return 1; }
}

gpu_sudo_apply() {
  local f="$GPU_ROOT/etc/sudoers.d/91-gpu-host-min" tmp; tmp=$(mktemp)
  gpu_sudoers_text > "$tmp"
  grep -qx "User_Alias GPU_ACCOUNT = $GPU_USER" "$tmp" || { rm -f "$tmp"; fail "sudoers.gpu-host has no CHANGE_ME line to fill"; }
  run visudo -cf "$tmp"
  run install -m 0440 -o root -g root "$tmp" "$f"
  rm -f "$tmp"
  visudo -c >/dev/null 2>&1 || { rm -f "$f"; fail "the sudo configuration did not check out: the new rule was removed again"; }
}

# ----------------------------------------------------------------------------------------------------------- G11 host.env
gpu_env_get() { { sed -n "s/^$1=//p" "$GPU_HOST_ENV" 2>/dev/null || true; } | tail -n 1; }

gpu_bind_wanted() {   # auto (or no key) is this machine only, on every run: the network is opened by naming an address
  if [ "$GPU_BIND_ASKED" != auto ]; then echo "$GPU_BIND_ASKED"; else echo 127.0.0.1; fi
}

gpu_env_check() {
  [ -f "$GPU_HOST_ENV" ] || { WHY="no host.env"; return 1; }
  [ "$(stat -c '%a %U' "$GPU_HOST_ENV")" = "600 $GPU_USER" ] || { WHY="host.env must be 0600 and owned by $GPU_USER"; return 1; }
  local k want
  for k in GATE_TOKEN GATE_BENCH_TOKEN; do
    want=$(ans "$k")
    [ -n "$(gpu_env_get "$k")" ] || { WHY="$k is not set"; return 1; }
    [ -z "$want" ] || [ "$(gpu_env_get "$k")" = "$want" ] || { WHY="$k differs from the answers file"; return 1; }
  done
  [ -n "$(gpu_env_get LLM)" ] || { WHY="LLM is not set"; return 1; }
  [ "$(gpu_env_get GPU_BIND_ADDR)" = "$(gpu_bind_wanted)" ] || { WHY="GPU_BIND_ADDR differs"; return 1; }
}

gpu_env_apply() {
  local bind cur; bind=$(gpu_bind_wanted); cur=$(gpu_env_get GPU_BIND_ADDR)
  if [ -n "$cur" ] && [ "$cur" != "$bind" ]; then
    say "      the gate and speech to text move from $cur to $bind"
    [ "$bind" != 127.0.0.1 ] || note_todo "the gate and speech to text listened on $cur before: to keep that, set BIND_ADDR=$cur in the answers file and run again"
  fi
  # the values travel on stdin (never on a command line); tokens that are missing are made here and not shown
  printf '%s\n%s\n%s\n' "$(ans GATE_TOKEN)" "$(ans GATE_BENCH_TOKEN)" "$bind" | gpu_as_user python3 -I -c '
import os, re, secrets, sys
path = sys.argv[1]
token, bench, bind = (sys.stdin.readline().rstrip("\n") for _ in range(3))
try:
    with open(path) as f:
        lines = f.read().splitlines()
except FileNotFoundError:
    lines = []
have = {}
for l in lines:
    m = re.match(r"([A-Za-z_][A-Za-z0-9_]*)=(.*)$", l)
    if m:
        have[m.group(1)] = m.group(2)
want = {
    "GATE_TOKEN": token or have.get("GATE_TOKEN") or secrets.token_urlsafe(32),
    "GATE_BENCH_TOKEN": bench or have.get("GATE_BENCH_TOKEN") or secrets.token_urlsafe(32),
    "LLM": have.get("LLM") or "0",
    "GPU_BIND_ADDR": bind,
}
out, done = [], set()
for l in lines:
    k = l.split("=", 1)[0]
    if k in want:
        if k not in done:
            out.append(k + "=" + want[k])
            done.add(k)
    else:
        out.append(l)
out += [k + "=" + v for k, v in want.items() if k not in done]
tmp = path + ".new"
if os.path.lexists(tmp):
    os.unlink(tmp)
with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
    f.write("\n".join(out) + "\n")
os.chmod(tmp, 0o600)
os.replace(tmp, path)
' "$GPU_HOST_ENV" || fail "could not write host.env"
}

gpu_load_env() {   # after G11: the address to reach the gate and the services at, and the tokens registered as secrets
  local b; b=$(gpu_env_get GPU_BIND_ADDR)
  GPU_ADDR=127.0.0.1; [ -z "$b" ] || [ "$b" = 0.0.0.0 ] || GPU_ADDR=$b
  GPU_BIND=${b:-0.0.0.0}
  secret "$(gpu_env_get GATE_TOKEN)"; secret "$(gpu_env_get GATE_BENCH_TOKEN)"
}

# -------------------------------------------------------------------------------------------------------------- G12 image
gpu_stt_src_hash() { ( cd "$REPO_ROOT/stt" && find . -type f ! -name '*.pyc' ! -path '*/__pycache__/*' -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -c1-24 ); }
gpu_image_id() { docker image inspect --format '{{.Id}}' stt:gpu 2>/dev/null; }

gpu_image_check() {
  local have; have=$(docker image inspect --format '{{index .Config.Labels "org.bridgeai.installer.src"}}' stt:gpu 2>/dev/null) || { WHY="no image stt:gpu"; return 1; }
  [ "$have" = "$(gpu_stt_src_hash)" ] || { WHY="stt:gpu was not built from this stt/ folder"; return 1; }
}

gpu_image_apply() {
  say "      building stt:gpu (downloads the CUDA base image and Python packages: several minutes)"
  run gpu_as_user python3 -I "$GPU_REPO/gpu-host/lib/image_tag.py" build stt:gpu -- \
      --label "org.bridgeai.installer.src=$(gpu_stt_src_hash)" "$GPU_REPO/stt"
}

# ---------------------------------------------------------------------------------------- G13 containers reach the card
gpu_runtime_want() { echo "$(gpu_image_id) $([ "$GPU_CARD" = 1 ] && echo "card $(gpu_driver_version)" || echo nocard)"; }

gpu_runtime_check() { [ "$(gpu_state_read runtime.ok)" = "$(gpu_runtime_want)" ] || { WHY="not proven for this image yet"; return 1; }; }

gpu_runtime_apply() {
  local out rc=0 v
  out=$(docker run --rm --gpus all --entrypoint nvidia-smi stt:gpu --query-gpu=driver_version --format=csv,noheader 2>&1) || rc=$?
  log "docker run --gpus all: rc=$rc ${out//$'\n'/ | }"
  if [ "$GPU_CARD" = 1 ]; then
    v=$(gpu_driver_version)
    [ "$rc" = 0 ] && [ "$(printf '%s\n' "$out" | head -n 1 | tr -d ' ')" = "$v" ] || fail "a container does not see the card: ${out:0:300}"
  else
    # without a card the start must fail INSIDE NVIDIA's hook: that shows Docker hands --gpus to the toolkit
    [ "$rc" != 0 ] && printf '%s' "$out" | grep -q "nvidia-container-cli" || fail "Docker did not hand --gpus to the NVIDIA toolkit: ${out:0:300}"
  fi
  gpu_state_write runtime.ok "$(gpu_runtime_want)"
}

# --------------------------------------------------------------------------------------------------------------- G14 gate
gpu_gate_hash() {
  { cat "$GPU_HOST_ENV" "$GPU_REPO"/gpu-host/gate/*.py "$GPU_REPO/gpu-host/gate/install_gate.sh" "$GPU_REPO/gpu-host/power_profiles.conf" || true
    # the language packs too: the gate keeps the messages of a language in memory
    [ ! -d "$GPU_REPO/aibridge/locales" ] \
      || find "$GPU_REPO/aibridge/aibridge_lang.py" "$GPU_REPO/aibridge/locales" -type f ! -name '*.pyc' -print0 | LC_ALL=C sort -z | xargs -0 -r cat
  } 2>/dev/null | sha256sum | cut -c1-24
}

gpu_gate_py() {   # gpu_gate_py ACTION [ARGS]: talk to the gate with the token read from host.env (never on a command line)
  python3 -I - "$GPU_HOST_ENV" "$GPU_ADDR" "$@" <<'PY'
import json, sys, time, urllib.error, urllib.request
env, addr, action, args = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
cfg = dict(l.split("=", 1) for l in open(env).read().splitlines() if "=" in l and not l.startswith("#"))
gate = "http://%s:%s" % (addr, cfg.get("GATE_PORT") or 8700)
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(url, data=None, token=True, ctype="application/json", timeout=60):
    req = urllib.request.Request(url, data=data)
    if token:
        req.add_header("Authorization", "Bearer " + cfg["GATE_TOKEN"])
    if data is not None:
        req.add_header("Content-Type", ctype)
    try:
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except OSError as e:
        return 0, str(e).encode()


def heard(body):
    text = json.loads(body).get("text", "").lower()
    return any(w in text for w in ("one", "two", "three", "four", "five", "1", "2", "3")), text


if action == "state":
    code, body = call(gate + "/state", timeout=20)
    if code != 200:
        sys.exit("GET /state answered %s" % code)
    d = json.loads(body)
    print("card=%s stt_port=%s sleep_ok=%s" % (d["gpu"]["name"], d["services"]["stt"]["port"], d["sleep_ok"]))
elif action == "transcribe":          # url wav
    code, body = call(args[0] + "/transcribe?lang=en", open(args[1], "rb").read(), token=False, ctype="audio/wav", timeout=900)
    if code != 200:
        sys.exit("transcribe answered %s %s" % (code, body[:200].decode("utf-8", "replace")))
    ok, text = heard(body)
    if not ok:
        sys.exit("transcribe did not hear the test sentence: %r" % text[:100])
    print("heard %r on %s" % (text[:80], json.loads(body).get("device")))
elif action == "job":                 # wav : wake through the gate, transcribe, release
    wav = args[0]
    code, body = call(gate + "/wake", json.dumps({"port": 8620, "stack": "installer", "mode": "interactive"}).encode(), timeout=180)
    if code not in (200, 202):
        sys.exit("wake answered %s %s" % (code, body[:200].decode("utf-8", "replace")))
    lease = json.loads(body)["lease"]
    stt = "http://%s:%s" % (addr, cfg.get("GATE_PORT_STT") or 8620)
    try:
        end = time.time() + 600
        while True:
            c, h = call(stt + "/healthz", token=False, timeout=5)
            if c == 200:
                break
            if time.time() > end:
                sys.exit("stt did not answer within 10 minutes of the wake")
            call(gate + "/beat", json.dumps({"lease": lease}).encode())
            time.sleep(3)
        if not h.startswith(b"ok cuda"):
            sys.exit("stt does not run on the card: %r" % h[:80])
        code, body = call(stt + "/transcribe?lang=en", open(wav, "rb").read(), token=False, ctype="audio/wav", timeout=300)
        if code != 200 or json.loads(body).get("device") != "cuda":
            sys.exit("transcribe through the gate answered %s %s" % (code, body[:200].decode("utf-8", "replace")))
        ok, text = heard(body)
        if not ok:
            sys.exit("transcribe did not hear the test sentence: %r" % text[:100])
        print("heard %r on cuda" % text[:80])
    finally:
        call(gate + "/release", json.dumps({"lease": lease, "close": True}).encode())
PY
}

gpu_gate_check() {
  [ -f "$GPU_HOME/.config/systemd/user/bridgeai-gate.service" ] || { WHY="the gate's unit is not installed"; return 1; }
  grep -qF "$GPU_REPO/gpu-host/gate/gate.py" "$GPU_HOME/.config/systemd/user/bridgeai-gate.service" || { WHY="the unit points at another checkout"; return 1; }
  gpu_as_user systemctl --user is-enabled --quiet bridgeai-gate.service 2>/dev/null || { WHY="the gate does not start at boot"; return 1; }
  [ "$(gpu_state_read gate.sha)" = "$(gpu_gate_hash)" ] || { WHY="the gate has not been started with this code and host.env"; return 1; }
  gpu_wait_gate 20 || { WHY="the gate does not answer on $GPU_ADDR"; return 1; }
  WHY=$(gpu_gate_py state 2>&1) || return 1
}

gpu_wait_gate() {   # SECONDS
  local i
  for i in $(seq 1 "$1"); do
    [ "$(curl -s -m 3 --noproxy '*' "http://$GPU_ADDR:$(gpu_env_get GATE_PORT | grep . || echo 8700)/healthz" 2>/dev/null)" = "ok gate" ] && return 0
    sleep 1
  done
  return 1
}

gpu_gate_apply() {
  run gpu_as_user "$GPU_REPO/gpu-host/gate/install_gate.sh"
  gpu_state_write gate.sha "$(gpu_gate_hash)"
  gpu_wait_gate 30 || { gpu_as_user journalctl --user -u bridgeai-gate -n 20 --no-pager 2>&1 | redact >&2; fail "the gate did not come up"; }
}

# ----------------------------------------------------------------------------------------------- G15 speech to text test
gpu_make_wav() {   # a synthetic sentence, so no person's audio is ever needed
  espeak-ng -v en-us -s 130 -w "$1" "one, two, three, four, five." >/dev/null 2>&1 && [ -s "$1" ]
}

gpu_stt_want() { echo "$(gpu_image_id) $([ "$GPU_CARD" = 1 ] && echo cuda || echo cpu)"; }

gpu_stt_check() {
  [ "$(gpu_state_read stt.ok)" = "$(gpu_stt_want)" ] || { WHY="speech to text not proven with this image yet"; return 1; }
  docker volume inspect stt-models >/dev/null 2>&1 || { WHY="the model volume is gone"; return 1; }
}

gpu_stt_apply() {
  local c=bridgeai-install-stt tmp port url h i gpus=() res
  docker rm -f "$c" >/dev/null 2>&1 || true
  run docker run --rm --entrypoint python3 stt:gpu -c 'import socket; socket.getaddrinfo("huggingface.co", 443)'
  [ "$GPU_CARD" = 0 ] || gpus=(--gpus all)
  say "      first start of speech to text on the $([ "$GPU_CARD" = 1 ] && echo card || echo "CPU (no card)"): downloads the model, about 1.6 GB"
  run docker run -d --name "$c" "${gpus[@]}" --cap-drop ALL --security-opt no-new-privileges -p 127.0.0.1::8620 -v stt-models:/models stt:gpu
  port=$(docker port "$c" 8620/tcp | head -n 1 | sed 's/.*://')
  url="http://127.0.0.1:$port"
  for i in $(seq 1 $((GPU_MODEL_WAIT_S / 5))); do
    h=$(curl -s -m 3 --noproxy '*' "$url/healthz" 2>/dev/null || true)
    [ -z "$h" ] || break
    [ "$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null)" = true ] || break
    [ $((i % 24)) != 0 ] || say "      still loading after $((i * 5)) s"
    sleep 5
  done
  if [ "${h%% *}" != ok ]; then
    docker logs --tail 20 "$c" 2>&1 | redact >&2; docker rm -f "$c" >/dev/null 2>&1 || true
    fail "speech to text did not come up (see the lines above)"
  fi
  tmp=$(mktemp -d)
  res="no test audio could be made"
  if gpu_make_wav "$tmp/t.wav" && res=$(gpu_gate_py transcribe "$url" "$tmp/t.wav" 2>&1); then :; else
    rm -rf "$tmp"; docker rm -f "$c" >/dev/null 2>&1 || true
    fail "$res"
  fi
  rm -rf "$tmp"; docker rm -f "$c" >/dev/null 2>&1 || true
  say "      $res"
  [[ $res == *" on $([ "$GPU_CARD" = 1 ] && echo cuda || echo cpu)" ]] || fail "speech to text ran on the wrong device: $res"
  gpu_state_write stt.ok "$(gpu_stt_want)"
}

# -------------------------------------------------------------------------------------------------- G16 service container
gpu_container_facts() {
  docker inspect --format '{{.Image}} {{.HostConfig.RestartPolicy.Name}} {{range $p, $b := .HostConfig.PortBindings}}{{range $b}}{{.HostIp}}:{{.HostPort}}{{end}}{{end}} {{len .HostConfig.DeviceRequests}}' stt 2>/dev/null
}

gpu_container_check() {
  local f; f=$(gpu_container_facts) || { WHY="no container stt"; return 1; }
  [ "$f" = "$(gpu_image_id) no $GPU_BIND:8620 1" ] || { WHY="the container stt differs from what run_services.sh creates now"; return 1; }
}

gpu_container_apply() {
  [ "$(docker inspect -f '{{.State.Running}}' stt 2>/dev/null)" != true ] || fail "stt is running: wait for the gate to stop it (10 idle minutes), then run again"
  run gpu_as_user "$GPU_REPO/gpu-host/run_services.sh" create stt
}

# ------------------------------------------------------------------------------------------------- G17 one job by the gate
gpu_job_want() { echo "$(gpu_image_id) $(gpu_driver_version)"; }
gpu_job_check() { [ "$(gpu_state_read job.ok)" = "$(gpu_job_want)" ] || { WHY="no job has gone through the gate with this image and driver"; return 1; }; }
gpu_job_apply() {
  local tmp res="no test audio could be made"; tmp=$(mktemp -d)
  if gpu_make_wav "$tmp/t.wav" && res=$(gpu_gate_py job "$tmp/t.wav" 2>&1); then :; else rm -rf "$tmp"; fail "$res"; fi
  rm -rf "$tmp"
  say "      $res"
  gpu_state_write job.ok "$(gpu_job_want)"
}

# -------------------------------------------------------------------------------------------------------- G18 wake-on-LAN
gpu_wol_iface() {
  local i; i=$(ans WOL_IFACE)
  [ -n "$i" ] || i=$(ip route show default 2>/dev/null | awk '{for (i = 1; i <= NF; i++) if ($i == "dev") {print $(i+1); exit}}')
  echo "$i"
}
gpu_wol_supported() { ethtool "$1" 2>/dev/null | grep -E '^[[:space:]]*Supports Wake-on:' | grep -q 'g'; }
gpu_wol_armed() { ethtool "$1" 2>/dev/null | grep -E '^[[:space:]]*Wake-on:' | grep -q 'g'; }
gpu_wol_rule_text() {   # IFACE: the repository's template with this card's MAC
  local mac; mac=$(cat "$GPU_ROOT/sys/class/net/$1/address" 2>/dev/null)
  [[ $mac =~ ^([0-9a-f]{2}:){5}[0-9a-f]{2}$ ]] || return 1
  sed "s/aa:bb:cc:dd:ee:ff/$mac/" "$REPO_ROOT/gpu-host/remote-desktop/templates/90-bridgeai-wol.rules.example"
}
gpu_wol_rule_file() { echo "$GPU_ROOT/etc/udev/rules.d/90-bridgeai-wol.rules"; }

gpu_wol_check() {
  cmp -s <(gpu_wol_rule_text "$GPU_IFACE") "$(gpu_wol_rule_file)" || { WHY="no udev rule for $GPU_IFACE"; return 1; }
  gpu_wol_armed "$GPU_IFACE" || { WHY="$GPU_IFACE has wake-on-LAN off"; return 1; }
}
gpu_wol_apply() {
  local tmp; tmp=$(mktemp)
  gpu_wol_rule_text "$GPU_IFACE" > "$tmp" || { rm -f "$tmp"; fail "cannot read the MAC address of $GPU_IFACE"; }
  run install -m 0644 "$tmp" "$(gpu_wol_rule_file)"; rm -f "$tmp"
  run udevadm control --reload
  run ethtool -s "$GPU_IFACE" wol g
}

gpu_wol_step() {
  GPU_WOL_ARMED=0
  if [ "$GPU_WOL" = no ]; then say "[G18] wake-on-LAN: not asked (WAKE_ON_LAN=no)"; note_skip "wake-on-LAN (WAKE_ON_LAN=no)"; return 0; fi
  GPU_IFACE=$(gpu_wol_iface)
  if [ -z "$GPU_IFACE" ] || ! gpu_wol_supported "$GPU_IFACE"; then
    say "[G18] wake-on-LAN: ${GPU_IFACE:-no interface} does not offer wake by magic packet (usual for a virtual network card): skipped"
    note_skip "wake-on-LAN: ${GPU_IFACE:-no interface} does not support it"
    return 0
  fi
  step G18 "wake-on-LAN on $GPU_IFACE" gpu_wol_check gpu_wol_apply
  if gpu_wol_armed "$GPU_IFACE"; then
    GPU_WOL_ARMED=1
    note_ok "wake-on-LAN armed on $GPU_IFACE (MAC $(cat "$GPU_ROOT/sys/class/net/$GPU_IFACE/address" 2>/dev/null))"
    note_todo "enable 'wake on LAN / PCIe' in the firmware and test a magic packet from another machine (not testable from here)"
  fi
}

# -------------------------------------------------------------------------------------------------------------- G19 sleep
gpu_sleep_conf() { echo "$GPU_ROOT/etc/default/gpu-host-sleep"; }
gpu_conf_get() { { sed -n "s/^$1=//p" "$(gpu_sleep_conf)" 2>/dev/null || true; } | tail -n 1 | sed 's/^"//; s/"$//'; }

gpu_conf_mode() {   # MODE as gpu_host_sleep.sh reads it: it sources the file, so quotes and comments are its own
  local f; f=$(gpu_sleep_conf)
  [ -f "$f" ] || return 0
  ( trap - ERR; set +eu; unset MODE; . "$f" >/dev/null 2>&1; printf '%s' "${MODE:-}" )
}
gpu_sleep_mode() {   # an explicit SLEEP_MODE, else what the machine already has, else trial (never active by default)
  local cur; cur=$(gpu_conf_mode)
  if [ -n "$GPU_SLEEP_ASKED" ]; then echo "$GPU_SLEEP_ASKED"; elif [ -n "$cur" ]; then echo "$cur"; else echo trial; fi
}

gpu_sleep_settings() {   # KEY=VALUE lines this machine needs in /etc/default/gpu-host-sleep
  local port; port=$(gpu_env_get GATE_PORT)
  echo "MODE=$(gpu_sleep_mode)"
  echo "HOST_ENV=$GPU_HOST_ENV"
  echo "GATE_URL=http://$GPU_ADDR:${port:-8700}/state"
  # the default in the repository names the ports of one motherboard; on another board they may be the network card's
  if [ -n "$GPU_WAKE_OFF" ] || [ ! -f "$(gpu_sleep_conf)" ]; then echo "WAKE_OFF=\"$GPU_WAKE_OFF\""; fi
}

gpu_sleep_write_conf() {
  local f tmp kv k; f=$(gpu_sleep_conf); tmp=$(mktemp)
  local settings; settings=$(gpu_sleep_settings)
  if [ -f "$f" ]; then cp "$f" "$tmp"; else cp "$REPO_ROOT/gpu-host/sleep/gpu-host-sleep.default" "$tmp"; fi
  while IFS= read -r kv; do
    k=${kv%%=*}
    if grep -q "^$k=" "$tmp"; then sed -i "s|^$k=.*|$kv|" "$tmp"; else printf '%s\n' "$kv" >> "$tmp"; fi
  done <<<"$settings"
  mkdir -p "$(dirname "$f")" && install -m 0644 "$tmp" "$f"; rm -f "$tmp"
}

GPU_SLEEP_FILES=(   # source in gpu-host/sleep, where install_sleep.sh puts it
  gpu_host_sleep.sh:/usr/local/sbin/gpu_host_sleep.sh gpu-host-sleep-mark:/usr/local/sbin/gpu-host-sleep-mark
  gpu-host-sleep-resume:/usr/lib/systemd/system-sleep/gpu-host-sleep-resume gpu-host-wake-sources:/usr/local/sbin/gpu-host-wake-sources
  gpu-host-sleep.service:/usr/lib/systemd/system/gpu-host-sleep.service gpu-host-sleep.timer:/usr/lib/systemd/system/gpu-host-sleep.timer
  gpu-host-wake-sources.service:/usr/lib/systemd/system/gpu-host-wake-sources.service)

gpu_sleep_check() {
  local e kv k out rc=0
  for e in "${GPU_SLEEP_FILES[@]}"; do
    cmp -s "$REPO_ROOT/gpu-host/sleep/${e%%:*}" "$GPU_ROOT${e#*:}" || { WHY="${e#*:} is not installed or differs"; return 1; }
  done
  [ -f "$(gpu_sleep_conf)" ] || { WHY="no settings file"; return 1; }
  while IFS= read -r kv; do
    k=${kv%%=*}
    grep -qxF "$kv" "$(gpu_sleep_conf)" || { WHY="$k differs in the settings file"; return 1; }
  done < <(gpu_sleep_settings)
  systemctl is-enabled --quiet gpu-host-sleep.timer 2>/dev/null && systemctl is-active --quiet gpu-host-sleep.timer 2>/dev/null \
    || { WHY="the timer is not running"; return 1; }
  systemctl is-enabled --quiet gpu-host-wake-sources.service 2>/dev/null || { WHY="the wake-source service is not enabled"; return 1; }
  # the check itself must run; 0 = would sleep, 1 = stays up
  out=$(NOW_NET_S=1 "$GPU_ROOT/usr/local/sbin/gpu_host_sleep.sh" --now 2>&1) || rc=$?
  [[ $rc -le 1 && ( $out == "would sleep"* || $out == "stays up"* ) ]] || { WHY="gpu_host_sleep.sh --now failed: ${out:0:200}"; return 1; }
}

gpu_sleep_apply() {
  gpu_sleep_write_conf
  run bash "$REPO_ROOT/gpu-host/sleep/install_sleep.sh" --user "$GPU_USER"     # keeps the settings file written above
  run systemctl restart gpu-host-wake-sources.service
}

gpu_sleep_write_off() {   # remembered in the settings file: a later run without SLEEP_MODE leaves sleep off
  local f tmp; f=$(gpu_sleep_conf); tmp=$(mktemp)
  if [ -f "$f" ]; then cp "$f" "$tmp"
  else
    cp "$REPO_ROOT/gpu-host/sleep/gpu-host-sleep.default" "$tmp"
    sed -i "s|^WAKE_OFF=.*|WAKE_OFF=\"$GPU_WAKE_OFF\"|" "$tmp"      # the default names the ports of one motherboard
  fi
  if grep -q '^MODE=' "$tmp"; then sed -i 's|^MODE=.*|MODE=off|' "$tmp"; else echo MODE=off >> "$tmp"; fi
  mkdir -p "$(dirname "$f")" && install -m 0644 "$tmp" "$f"; rm -f "$tmp"
}

gpu_sleep_step() {
  local mode; mode=$(gpu_sleep_mode)
  if [ "$mode" = off ]; then
    STEP_ID=G19; STEP_NAME="sleep"
    if systemctl is-enabled --quiet gpu-host-sleep.timer 2>/dev/null; then
      if [ "$DRY_RUN" = 1 ]; then say "[G19] sleep: would turn the timer off"; else run systemctl disable --now gpu-host-sleep.timer; say "[G19] sleep: timer turned off"; fi
    else say "[G19] sleep: off (SLEEP_MODE=off)"; fi
    [ "$DRY_RUN" = 1 ] || gpu_sleep_write_off
    note_skip "sleep (SLEEP_MODE=off): the machine never suspends on its own"; STEP_ID=""; STEP_NAME=""; return 0
  fi
  if [ "$mode" = active ] && [ "$GPU_WOL_ARMED" != 1 ] && [ "$DRY_RUN" = 0 ]; then
    STEP_ID=G19; STEP_NAME="sleep"
    die "SLEEP_MODE=active needs wake-on-LAN armed: a machine that suspends without it stays off until someone presses the button"
  fi
  step G19 "sleep check (MODE=$mode)" gpu_sleep_check gpu_sleep_apply
  if [ "$DRY_RUN" = 0 ]; then
    if [ "$(gpu_conf_mode)" = active ]; then note_ok "sleep: ACTIVE, suspends after $(gpu_conf_get IDLE_MIN) quiet minutes"
    else
      note_ok "sleep: observing only (MODE=trial), it never suspends"
      note_todo "after a day read /var/lib/gpu-host-sleep/observation.jsonl (gpu_host_sleep.sh --why 24); to let it suspend, set SLEEP_MODE=active and run again"
    fi
  fi
}

# ------------------------------------------------------------------------------------------------------------------- main
gpu_unmark() { "$GPU_ROOT/usr/local/sbin/gpu-host-sleep-mark" off >/dev/null 2>&1 || true; }

role_main() {
  gpu_answers
  # an earlier install may already let the machine sleep: hold it awake while this runs
  if [ "$DRY_RUN" = 0 ] && [ -x "$GPU_ROOT/usr/local/sbin/gpu-host-sleep-mark" ] && [ ! -e "$GPU_ROOT/var/lib/gpu-host-sleep/maintenance" ]; then
    "$GPU_ROOT/usr/local/sbin/gpu-host-sleep-mark" 3 install >/dev/null 2>&1 && on_exit_add gpu_unmark
  fi
  gpu_preflight
  step G02 "base packages" gpu_base_check gpu_base_apply
  gpu_sleep_precheck
  step G03 "kernel and headers for the driver" gpu_kernel_check gpu_kernel_apply
  step G04 "NVIDIA driver and its kernel module" gpu_driver_check gpu_driver_apply
  local t; t=$(gpu_target_kernel)
  if [ "$DRY_RUN" = 0 ]; then
    if [ "$t" != "$(uname -r)" ]; then gpu_need_reboot "the machine has to start the kernel $t"
    else note_ok "NVIDIA kernel module built for the running kernel $t"; fi
  fi
  gpu_card_step
  step G06 "Docker" gpu_docker_check gpu_docker_apply
  step G07 "NVIDIA Container Toolkit" gpu_toolkit_check gpu_toolkit_apply
  step G08 "service account $GPU_USER" gpu_account_check gpu_account_apply
  gpu_user_facts
  step G09 "code in $GPU_REPO" gpu_code_check gpu_code_apply
  step G10 "sudo rule for the power limit" gpu_sudo_check gpu_sudo_apply
  step G11 "host.env (gate settings and tokens)" gpu_env_check gpu_env_apply
  gpu_load_env
  step G12 "speech-to-text image stt:gpu" gpu_image_check gpu_image_apply
  local rebooting=${#GPU_REBOOT[@]}
  # a card whose driver is not loaded yet: what needs the card waits for the next run
  local wait_card=0; [ "$GPU_CARD" = 1 ] && [ "$rebooting" -gt 0 ] && wait_card=1
  if [ "$wait_card" = 1 ]; then say "[G13] containers reach the card: after the reboot"
  else step G13 "Docker hands --gpus to the NVIDIA toolkit" gpu_runtime_check gpu_runtime_apply; fi
  step G14 "GPU gate (user unit, port 8700)" gpu_gate_check gpu_gate_apply
  if [ "$wait_card" = 1 ]; then say "[G15] speech to text: after the reboot"
  else step G15 "speech to text transcribes" gpu_stt_check gpu_stt_apply; fi
  step G16 "stt container, stopped, for the gate" gpu_container_check gpu_container_apply
  if [ "$GPU_CARD" = 0 ]; then
    say "[G17] one job through the gate: no card found, skipped"; note_skip "speech to text through the gate on the card: no card found"
  elif [ "$wait_card" = 1 ]; then say "[G17] one job through the gate: after the reboot"
  else step G17 "one job through the gate" gpu_job_check gpu_job_apply; fi
  gpu_wol_step
  gpu_sleep_step

  if [ "$DRY_RUN" = 0 ]; then
    if [ "$wait_card" = 0 ]; then
      note_ok "Docker hands --gpus to the NVIDIA toolkit$([ "$GPU_CARD" = 1 ] || echo " (no card: proven up to NVIDIA's hook)")"
      note_ok "image stt:gpu built; it transcribed a synthetic sentence on the $([ "$GPU_CARD" = 1 ] && echo card || echo "CPU (no card)")"
    fi
    note_ok "GPU gate listens on $GPU_BIND:$(gpu_env_get GATE_PORT | grep . || echo 8700), answered on $GPU_ADDR, and starts with the machine"
    note_ok "container stt created, stopped: the gate starts it on demand"
    [ "$GPU_CARD" = 0 ] || [ "$wait_card" = 1 ] || note_ok "one transcription went through the gate on the card (wake, transcribe, release)"
    note_todo "register this host on the Docker host: in the answers file of ROLE=server set GPU_ADDR (this machine's LAN address) and GPU_GATE_TOKEN, and run it again. Read the token here with:  sudo grep '^GATE_TOKEN=' $GPU_HOST_ENV  (by hand instead: INSTALL.md, Register it on the Docker host)"
    if [ "$GPU_BIND" = 127.0.0.1 ]; then note_todo "the gate (8700) and speech to text (8620) listen on this machine only. For the Docker host to use them set BIND_ADDR=<this machine's LAN address> in the answers file and run again: speech to text asks for no token, so everything that reaches that address can use it"
    else note_todo "everything that can reach $GPU_BIND can use speech to text on port 8620, which asks for no token, and no firewall was set. To filter: 8620 is a container port (rules go in the DOCKER-USER chain; ufw and INPUT rules do not see it), 8700 is a process of the host (INPUT)"; fi
  fi
  if [ ${#GPU_REBOOT[@]} -gt 0 ]; then
    note_todo "REBOOT, then run the same command again: ${GPU_REBOOT[*]}"
    summary
    say "reboot needed: the install is not complete"
    exit 3
  fi
  [ "$DRY_RUN" = 1 ] || [ -e "$(gpu_state complete)" ] || gpu_state_write complete "installed"
}
