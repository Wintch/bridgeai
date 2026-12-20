# shellcheck shell=bash
# ROLE=server: from a clean Debian 13 to one assistant stack up. Sourced by install.sh (helpers: lib.sh, server_helper.py).
# Every step is "check, then act if the check fails, then check again". Documented in INSTALL.md; keys in answers.server.example.

SERVER_KEYS="ROLE STACK_NAME PROFILE SERVICE_USER STACK_LANG PUBLIC_HOST LAN_IP LAN_CIDR EDGE_IP TIMEZONE TELEGRAM_BOT_TOKEN \
TELEGRAM_USER_ID LLM_PROVIDER LLM_API_KEY LLM_MODEL VERIFY_LIVE UPDATE_CODE FIREWALL_CUTS_OTHERS GPU_ADDR GPU_GATE_TOKEN \
AGENT_NONROOT"
SHARED_GROUP=aibridge-shared   # what the assistant (uid 10001) and the service account share: the stack's folders
FW_CONF=/etc/default/aibridge-fw
FW_SBIN=/usr/local/sbin/docker-user-fw.sh
FW_UNITS=/etc/systemd/system
TG_LIVE=0; LLM_LIVE=0       # the provider was asked in this run and said yes
GPU_FAILED=""               # why speech to text on the GPU host did not pass its proof in this run
GPU_PROXY_WHY=""            # what kept the credential proxy from being turned on for the GPU gate token
FW_MARK="# written by aibridge/install: delete this line to keep your own edits"
DOCKER_KEY_FPR=9DC858229FC7DD38854AE2D88D81803C0EBFCD88   # https://docs.docker.com/engine/install/debian/
BASE_PACKAGES="ca-certificates curl dbus-user-session gpg iproute2 iptables libpam-systemd openssl python3 tar util-linux"
BASE_COMMANDS="curl gpg ip ss iptables openssl python3 tar runuser flock"
GUEST_NET=172.28.0.0/16

# ---------- the service account ----------
as_user() {
  runuser -u "$SVC_USER" -- env -i HOME="$SVC_HOME" USER="$SVC_USER" LOGNAME="$SVC_USER" LANG=C.UTF-8 \
    PATH="$PATH" XDG_RUNTIME_DIR="/run/user/$SVC_UID" "$@"
}
in_app() { as_user bash -c 'cd "$HOME/aibridge" && exec "$@"' in_app "$@"; }

# ---------- S01 the machine ----------
machine_check() {
  local os mem need free
  os=$(. /etc/os-release && echo "$ID $VERSION_ID")
  [ "$os" = "debian 13" ] || { WHY="this installer is for Debian 13, this is $os"; return 1; }
  [ "$(dpkg --print-architecture)" = amd64 ] || { WHY="only amd64 is supported"; return 1; }
  grep -qw sse4_2 /proc/cpuinfo || { WHY="the CPU lacks SSE4.2 (x86-64-v2); on a virtual machine choose the CPU type 'host'"; return 1; }
  mem=$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo)
  [ "$mem" -ge 3500 ] || { WHY="at least 4 GB of RAM is needed, this machine has $mem MB"; return 1; }
  need=25; docker image inspect aibridge-hermes-agent:latest >/dev/null 2>&1 && need=3
  free=$(df -BG --output=avail / | tail -1 | tr -dc '0-9')
  [ "$free" -ge "$need" ] || { WHY="at least $need GB must be free on /, there are $free GB"; return 1; }
  command -v systemctl >/dev/null && [ -d /run/systemd/system ] || { WHY="systemd is not running"; return 1; }
}

# ---------- S02 packages ----------
apt_get() { apt_repair; run apt-get -o DPkg::Lock::Timeout=600 -o Acquire::Retries=3 "$@"; }
packages_check() {
  local c missing=""
  for c in $BASE_COMMANDS; do command -v "$c" >/dev/null || missing="$missing $c"; done
  # the account's user services (the waker) need these two; a minimal install may lack them
  for c in dbus-user-session libpam-systemd; do
    [ "$(dpkg-query -W -f='${db:Status-Status}' "$c" 2>/dev/null)" = installed ] || missing="$missing $c"
  done
  [ -z "$missing" ] && [ -s /etc/ssl/certs/ca-certificates.crt ] || { WHY="missing:$missing"; return 1; }
}
packages_apply() {
  apt_get update
  # shellcheck disable=SC2086
  apt_get install -y --no-install-recommends $BASE_PACKAGES
}

# ---------- network plan (read only) ----------
network_plan() {
  local out k v peer
  out=$(helper net-plan "$(ans PROFILE auto)" "$(ans LAN_IP)" "$(ans LAN_CIDR)" "$(ans EDGE_IP)" 2>&1) || die "network: $out"
  while IFS='=' read -r k v; do
    case "$k" in
      profile) NET_PROFILE=$v ;; lan_ip) NET_LAN_IP=$v ;; lan_cidr) NET_LAN_CIDR=$v ;; edge_ip) NET_EDGE_IP=$v ;;
    esac
  done <<<"$out"
  HOST_PRIMARY=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -1)
  # an SSH session coming from the stacks' range would be dropped by the firewall
  for peer in $(ss -Htn state established 2>/dev/null | awk '{print $4}' | sed 's/:[0-9]*$//;s/^\[::ffff://;s/\]$//'); do
    case "$peer" in 172.28.*) die "there is a connection from $peer, inside $GUEST_NET: the firewall would cut it" ;; esac
  done
  SSH_PEERS=$(helper ssh-peers)
  say "network: profile $NET_PROFILE, published on $NET_LAN_IP, allowed in: $NET_LAN_CIDR; SSH seen from: ${SSH_PEERS:-nobody}"
}

# ---------- timezone ----------
timezone_check() { [ "$(timedatectl show -p Timezone --value)" = "$(ans TIMEZONE)" ] || { WHY="time zone is not $(ans TIMEZONE)"; return 1; }; }
timezone_apply() { run timedatectl set-timezone "$(ans TIMEZONE)"; }

# ---------- Docker ----------
docker_software_check() {   # the daemon answers and is new enough, with compose and buildx
  local v c
  command -v docker >/dev/null || { WHY="docker is not installed"; return 1; }
  v=$(docker version -f '{{.Server.Version}}' 2>/dev/null) || { WHY="the Docker daemon does not answer"; return 1; }
  dpkg --compare-versions "$v" ge 28.0.0 || { WHY="Docker Engine $v is older than 28 (the stacks need gw_priority)"; return 1; }
  c=$(docker compose version --short 2>/dev/null) || { WHY="the compose plugin is missing"; return 1; }
  dpkg --compare-versions "${c#v}" ge 2.33.1 || { WHY="Docker Compose $c is older than 2.33.1"; return 1; }
  docker buildx version >/dev/null 2>&1 || { WHY="the buildx plugin is missing"; return 1; }
}
DOCKER_CLASH_SAID=0
docker_clash_note() {   # a running Docker is never stopped or changed for this: said once, and in the summary
  local out
  [ "$DOCKER_CLASH_SAID" = 0 ] || return 0
  out=$(helper docker-clash "$SSH_PEERS" 2>&1) && return 0
  DOCKER_CLASH_SAID=1
  say "note: $out"
  note_todo "$out. Docker was left as it is: if that address is another computer (not a container of this one), move that network (bip / default-address-pools in /etc/docker/daemon.json) yourself"
}
docker_check() {
  docker_software_check || return 1
  systemctl is-enabled --quiet docker || { WHY="docker is not enabled at boot"; return 1; }
  docker_clash_note
  WHY=""
}
docker_daemon_json() {   # Docker's ranges are chosen so that none covers an address this machine already talks to
  local out bip pools="" p sep=""
  out=$(helper docker-plan "$SSH_PEERS" "$NET_LAN_CIDR" 2>&1) || fail "$out"
  bip=$(sed -n 's/^bip=//p' <<<"$out")
  for p in $(sed -n 's/^pools=//p' <<<"$out"); do pools="$pools$sep{\"base\": \"$p\", \"size\": 16}"; sep=", "; done
  cat <<EOF
{
  "features": {"containerd-snapshotter": true},
  "log-driver": "json-file",
  "log-opts": {"max-size": "10m", "max-file": "3"},
  "bip": "$bip",
  "default-address-pools": [$pools]
}
EOF
}
docker_apply() {
  local key=/etc/apt/keyrings/docker.asc json hold=0 tmp ok=0
  docker_note_state
  if [ "$DOCKER_WAS_ACTIVE" = 1 ]; then
    if docker_software_check; then run systemctl enable docker; return 0; fi
    [ -z "$(docker ps -q 2>/dev/null)" ] \
      || fail "Docker runs containers and has to be upgraded or completed ($WHY), which restarts it: stop them or do it yourself, then run again"
  fi
  if command -v dockerd >/dev/null && ! dpkg -s docker-ce >/dev/null 2>&1; then
    fail "a Docker that is not Docker's own package is installed and too old or incomplete; remove it (or upgrade it) and run again"
  fi
  install -m 755 -d /etc/apt/keyrings
  run curl -fsSL --retry 3 https://download.docker.com/linux/debian/gpg -o "$key"
  tmp=$(mktemp -d)
  if key_is_only "$key" "$DOCKER_KEY_FPR" "$tmp"; then ok=1; fi
  rm -rf "$tmp"
  [ "$ok" = 1 ] || { rm -f "$key"; fail "the downloaded Docker signing key has an unexpected fingerprint, or holds more than that one key"; }
  chmod 644 "$key"
  cat > /etc/apt/sources.list.d/docker.sources <<EOF
Types: deb
URIs: https://download.docker.com/linux/debian
Suites: trixie
Components: stable
Architectures: amd64
Signed-By: $key
EOF
  if [ ! -e /etc/docker/daemon.json ]; then
    install -m 755 -d /etc/docker
    json=$(docker_daemon_json)
    printf '%s\n' "$json" > /etc/docker/daemon.json
  fi
  apt_get update
  # the package would start the daemon itself: hold it until the way back is armed
  if apt_hold_services /usr/sbin/policy-rc.d; then hold=1; fi
  apt_get install -y --no-install-recommends docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  if [ "$hold" = 1 ]; then apt_release_services /usr/sbin/policy-rc.d; fi
  docker_start "$SSH_PEERS"
}

# ---------- who the assistant runs as (AGENT_NONROOT) ----------
# A new stack runs as the unprivileged uid 10001 (S7), sharing its folders with the service account through SHARED_GROUP. The marker
# stacks/<name>/nonroot (ops/stack_nonroot.sh) says a stack runs so. $STATE_DIR keeps two notes of the installer's own:
#   stack-<name>.nonroot-pending   written before the first boot: a run cut in the middle of S15 still ends non-root
#   stack-<name>.nonroot           this installer made the stack non-root: only such a stack gets the credential proxy unasked
need_nonroot() {   # this run has to make the stack non-root: a new one, an interrupted one, or AGENT_NONROOT=yes
  [ ! -e "$APP/stacks/$STACK/nonroot" ] || return 1
  case "$(ans AGENT_NONROOT)" in no) return 1 ;; yes) return 0 ;; esac
  [ -e "$STATE_DIR/stack-$STACK.nonroot-pending" ] || [ ! -f "$APP/stacks/$STACK/.env" ]
}
nonroot_state() {   # the notes brought up to date with what is there (never in a dry run)
  local note="$STATE_DIR/stack-$STACK.nonroot"
  [ "$DRY_RUN" = 0 ] && [ -e "$note-pending" ] || return 0
  if [ -e "$APP/stacks/$STACK/nonroot" ]; then mv -f "$note-pending" "$note"
  elif [ "$(ans AGENT_NONROOT)" = no ]; then rm -f "$note-pending"; fi
}
proxy_mode() {   # the credential proxy at S19: "new" = with the GPU host's first registration, "always" = asked for, nothing = none
  [ -e "$APP/stacks/$STACK/nonroot" ] || return 0
  case "$(ans AGENT_NONROOT)" in
    no) ;;
    yes) echo always ;;
    *) [ ! -e "$STATE_DIR/stack-$STACK.nonroot" ] && [ ! -e "$STATE_DIR/stack-$STACK.nonroot-pending" ] || echo new ;;
  esac
}
proxy_planned() {   # there will be a proxy to download: a GPU token to carry, and a stack that is or becomes non-root
  [ -n "$(ans GPU_ADDR)" ] && { need_nonroot || [ -n "$(proxy_mode)" ]; }
}

nonroot_fits() {   # before anything changes: an existing stack that the unprivileged user would break is not converted
  account_vars
  need_nonroot && grep -qs '^TELEGRAM_API_ID=.' "$APP/stacks/$STACK/.env" || return 0
  die "the stack's bot runs on its own Local Bot API server (ops/stack_tgapi.py), whose files the unprivileged assistant cannot read: photos, documents and voice notes sent on Telegram would fail. Nothing was changed. Set AGENT_NONROOT=no to keep the stack running as root"
}

# ---------- account ----------
manager_has_group() {   # NAME: the user's systemd manager (the waker's parent) must carry that group
  local pid gid
  pid=$(systemctl show "user@$SVC_UID" -p MainPID --value 2>/dev/null)
  gid=$(getent group "$1" | cut -d: -f3)
  [ -n "$gid" ] && [ "${pid:-0}" != 0 ] && grep -qE "^Groups:.*[[:space:]]$gid([[:space:]]|$)" "/proc/$pid/status"
}
account_vars() {
  SVC_UID=$(id -u "$SVC_USER" 2>/dev/null || echo 0)
  SVC_HOME=$(getent passwd "$SVC_USER" | cut -d: -f6 || true)
  SVC_HOME=${SVC_HOME:-/home/$SVC_USER}   # no account yet (first run, dry run): where useradd will put it
  APP="$SVC_HOME/aibridge"
}
shared_group_check() {   # the group is there, with the service account as its only member
  local line
  line=$(getent group "$SHARED_GROUP") || { WHY="no group $SHARED_GROUP"; return 1; }
  [ "${line##*:}" = "$SVC_USER" ] || { WHY="$SVC_USER is not the only member of the group $SHARED_GROUP"; return 1; }
}
shared_group_apply() {   # made only for this: a group of that name with anybody else in it is not taken over
  local line others
  line=$(getent group "$SHARED_GROUP" || true)
  others=$(tr ',' '\n' <<<"${line##*:}" | grep -vxF -e "$SVC_USER" -e '' | tr '\n' ' ' || true)
  [ -z "$others" ] || fail "the group $SHARED_GROUP already has other members (${others% }), who would share the assistant's files: remove them, or set AGENT_NONROOT=no"
  [ -n "$line" ] || run groupadd --system "$SHARED_GROUP"
  run usermod -aG "$SHARED_GROUP" "$SVC_USER"
}
account_check() {
  account_vars
  id "$SVC_USER" >/dev/null 2>&1 || { WHY="no account $SVC_USER"; return 1; }
  [ "$SVC_UID" != 0 ] || { WHY="SERVICE_USER must not be root"; return 1; }
  id -nG "$SVC_USER" | tr ' ' '\n' | grep -qx docker || { WHY="$SVC_USER is not in the docker group"; return 1; }
  ! need_nonroot || shared_group_check || return 1
  [ "$(loginctl show-user "$SVC_USER" -p Linger --value 2>/dev/null)" = yes ] || { WHY="linger is off"; return 1; }
  manager_has_group docker || { WHY="the user service manager is not running with the docker group"; return 1; }
  ! need_nonroot || manager_has_group "$SHARED_GROUP" \
    || { WHY="the user service manager is not running with the group $SHARED_GROUP"; return 1; }
  as_user docker info >/dev/null 2>&1 || { WHY="$SVC_USER cannot use Docker"; return 1; }
  as_user systemctl --user show-environment >/dev/null 2>&1 || { WHY="$SVC_USER's user services do not answer"; return 1; }
}
account_apply() {
  local i groups=docker g stale=0
  id "$SVC_USER" >/dev/null 2>&1 || run useradd --create-home --shell /bin/bash "$SVC_USER"
  account_vars
  run usermod -aG docker "$SVC_USER"
  if need_nonroot; then shared_group_apply; groups="docker $SHARED_GROUP"; fi
  run loginctl enable-linger "$SVC_USER"
  # a manager started before a group was added does not have it
  for g in $groups; do manager_has_group "$g" || stale=1; done
  if systemctl is-active --quiet "user@$SVC_UID" && [ "$stale" = 1 ]; then run systemctl restart "user@$SVC_UID"
  else run systemctl start "user@$SVC_UID"; fi
  for i in $(seq 1 30); do as_user systemctl --user show-environment >/dev/null 2>&1 && break; sleep 1; done
}

# ---------- code ----------
code_in_use() {
  [ -e "$STATE_DIR/server.complete" ] && return 0
  [ -d "$APP/ops" ] || return 1
  [ -e "$STATE_DIR/server.code" ] || return 0
  compgen -G "$APP/stacks/*/.env" >/dev/null
}
code_check() {
  local out
  [ -d "$APP" ] || { WHY="no code in $APP yet"; return 1; }
  out=$(helper code-diff "$REPO_ROOT" "$SVC_HOME" "$STATE_DIR/server.locales") || { WHY="$out"; return 1; }
}
code_apply() {
  # in use = an install finished here, or code this installer did not put there, or a stack exists (someone may be using it)
  if [ "$(ans UPDATE_CODE no)" != yes ] && code_in_use; then
    fail "this machine has code in $APP that differs from this copy (it may be older). Update through aibridge/ops/pipeline.sh, or set UPDATE_CODE=yes"
  fi
  : > "$STATE_DIR/server.code"      # noted before the first file: a copy cut in the middle is still the installer's own
  run helper code-copy "$REPO_ROOT" "$SVC_HOME" "$SVC_UID" "$(id -g "$SVC_USER")" "$STATE_DIR/server.locales"
}

# ---------- host .env ----------
env_check() {
  local f="$APP/.env"
  [ -f "$f" ] && [ "$(helper env-get "$f" LAN_IP)" = "$NET_LAN_IP" ] && [ "$(stat -c '%a %U' "$f")" = "600 $SVC_USER" ] \
    || { WHY="$f does not set LAN_IP=$NET_LAN_IP (mode 600)"; return 1; }
}
env_apply() {
  run helper env-set "$APP/.env" LAN_IP "$NET_LAN_IP"
  chown "$SVC_USER:" "$APP/.env"; chmod 600 "$APP/.env"
}

# ---------- the network shared with the voice containers ----------
shared_net_check() {
  local s
  s=$(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' aibridge_default 2>/dev/null) \
    || { WHY="no network aibridge_default"; return 1; }
  [[ $s =~ ^172\.(17|18|19|20|21)\. ]] || { WHY="aibridge_default uses $s; the firewall only lets 172.17-172.21 out"; return 1; }
}
shared_net_apply() {
  local out p
  out=$(helper docker-plan "$SSH_PEERS" "$NET_LAN_CIDR" 2>&1) || fail "$out"
  for p in $(sed -n 's/^pools=//p' <<<"$out"); do
    if docker network create --label com.docker.compose.project=aibridge --label com.docker.compose.network=default \
         --subnet "$p" aibridge_default >>"$LOG_FILE" 2>&1; then return 0; fi
  done
  fail "no free range for aibridge_default among 172.17-172.21"
}

# ---------- firewall ----------
fw_conf_wanted() {
  cat <<EOF
$FW_MARK
LAN_CIDR=$NET_LAN_CIDR
EDGE_IP=$NET_EDGE_IP
# the name servers this machine uses may be private addresses; the stacks may ask them (port 53 only)
GUEST_DNS=(host)
EOF
  local pins
  pins=$(gpu_pinholes)
  [ -n "$pins" ] || return 0
  printf '%s\n' "# the stacks -> the GPU host (GPU_ADDR in the answers): its gate and speech to text" "GUEST_PINHOLES=("
  sed 's/.*/  "&"/' <<<"$pins"
  echo ")"
}
gpu_pinholes() {   # "subnet address port" lines the installer keeps open: those of earlier runs, and this run's stack -> GPU host
  local saved="$STATE_DIR/gpu-pinholes" addr subnet=""
  addr=$(ans GPU_ADDR)
  if [ -n "$addr" ]; then
    subnet=$(helper env-get "$APP/stacks/$STACK/.env" STACK_SUBNET)
    [[ $subnet =~ ^172\.28\.[0-9]{1,3}\.0/24$ ]] || subnet=""     # root sources the file this goes into
  fi
  { [ ! -f "$saved" ] || awk -v s="$subnet" '$1 != s' "$saved"
    [ -z "$subnet" ] || printf '%s %s %s\n' "$subnet" "$addr" 8700 "$subnet" "$addr" 8620; } | sort -u
}
fw_conf_entries() {   # the GUEST_PINHOLES of the settings file, one "subnet address port" per line
  ( trap - ERR; set +eu; GUEST_PINHOLES=(); . "$FW_CONF" >/dev/null 2>&1; printf '%s\n' "${GUEST_PINHOLES[@]}" ) \
    | awk '{sub(/#.*/, "")} NF {$1 = $1; print}'
}
gpu_fw_note() {   # a settings file the installer did not write is left as it is: say which openings it lacks
  local have pin missing=""
  [ -f "$FW_CONF" ] && ! head -1 "$FW_CONF" | grep -qxF "$FW_MARK" || return 0
  have=$(fw_conf_entries)
  while read -r pin; do [ -z "$pin" ] || grep -qxF -- "$pin" <<<"$have" || missing="$missing \"$pin\""; done <<<"$(gpu_pinholes)"
  [ -n "$missing" ] || return 0
  say "note: $FW_CONF was not written by this installer and is not changed; it lacks these GUEST_PINHOLES lines:$missing"
  note_todo "add to GUEST_PINHOLES in $FW_CONF, then  sudo systemctl restart docker-user-fw :$missing"
}
# the final DROP of DOCKER-USER blocks every forwarded connection from outside, not only bridgeai's
others_exposed() {   # containers that are not bridgeai's and publish a port beyond this machine, and virtual-machine bridges
  local id line name project ports p
  for id in $(docker ps -aq 2>/dev/null || true); do
    line=$(docker inspect -f '{{.Name}}|{{index .Config.Labels "com.docker.compose.project"}}|{{range $p, $b := .HostConfig.PortBindings}}{{range $b}}{{.HostIp}}:{{.HostPort}} {{end}}{{end}}' "$id" 2>/dev/null) || continue
    IFS='|' read -r name project ports <<<"$line"
    [[ $project == aibridge || $project == stack-* ]] && continue
    for p in $ports; do
      [[ $p == 127.* || $p == ::1:* ]] || { printf 'container %s (port %s) ' "${name#/}" "${p##*:}"; break; }
    done
  done
  ip -o link show type bridge 2>/dev/null | sed -n 's/^[0-9]*: \([^:@]*\).*/\1/p' | { grep -E '^(virbr|lxcbr|lxdbr|incusbr)' || true; } \
    | while read -r name; do printf 'virtual machines on %s ' "$name"; done
}
fw_others_check() {   # before anything is installed: refuse to cut off what the machine already serves
  local o
  systemctl is-active --quiet docker-user-fw.service 2>/dev/null && return 0
  o=$(others_exposed)
  [ -z "$o" ] || [ "$(ans FIREWALL_CUTS_OTHERS no)" = yes ] \
    || die "the container firewall of this install would cut off from outside: ${o% }. Use a machine of its own for bridgeai, or set FIREWALL_CUTS_OTHERS=yes to accept that (see INSTALL.md, Firewall)"
}
fw_conf_asks_host_dns() { ( trap - ERR; set +eu; GUEST_DNS=(); . "$FW_CONF" >/dev/null 2>&1; printf '%s\n' "${GUEST_DNS[@]}" ) | grep -qx host; }
fw_resolvers() {   # the machine's IPv4 name servers that are not loopback: the same ones docker-user-fw.sh takes
  local f
  for f in /etc/resolv.conf /run/systemd/resolve/resolv.conf; do
    awk '$1 == "nameserver" && $2 ~ /^[0-9.]+$/ && $2 !~ /^127\./ {print $2}' "$f" 2>/dev/null
  done | sort -u
}
stack_nets() { docker network ls --format '{{.Name}}' | grep -E '^stack-.*_default$' || true; }
fw_rules_check() {
  local chain input ns net subnet gw src dst port
  chain=$(iptables -S DOCKER-USER 2>/dev/null) || { WHY="no DOCKER-USER chain"; return 1; }
  input=$(iptables -S INPUT)
  [ "$(tail -1 <<<"$chain")" = "-A DOCKER-USER -j DROP" ] || { WHY="DOCKER-USER does not end in DROP"; return 1; }
  grep -qxF -- "-A DOCKER-USER -s $GUEST_NET -d 10.0.0.0/8 -j DROP" <<<"$chain" || { WHY="the stacks are not shut off from private ranges"; return 1; }
  grep -qxF -- "-A INPUT -s $GUEST_NET -j DROP" <<<"$input" || { WHY="the stacks are not shut off from this host"; return 1; }
  # a settings file without GUEST_DNS=(host) (one written by hand) gets no rule for the name servers: none is expected
  if fw_conf_asks_host_dns; then
    for ns in $(fw_resolvers); do
      grep -qF -- "-A DOCKER-USER -s $GUEST_NET -d $ns/32 -p udp" <<<"$chain" || { WHY="the stacks cannot ask the name server"; return 1; }
    done
  fi
  # the openings the installer's own settings file asks for are loaded
  if head -1 "$FW_CONF" 2>/dev/null | grep -qxF "$FW_MARK"; then
    while read -r src dst port; do
      [ -z "$src" ] || grep -qxF -- "-A DOCKER-USER -s $src -d $dst/32 -p tcp -m tcp --dport $port -j RETURN" <<<"$chain" \
        || { WHY="no firewall opening yet from $src to $dst port $port"; return 1; }
    done <<<"$(fw_conf_entries)"
  fi
  for net in $(stack_nets); do
    read -r subnet gw < <(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}} {{.Gateway}}{{end}}' "$net")
    grep -qF -- "-A INPUT -s $subnet -d $gw/32 -p tcp -m tcp --dport 3099 -j ACCEPT" <<<"$input" \
      || { WHY="no firewall opening yet from $net to its waker"; return 1; }
  done
}
fw_check() {
  local f
  local u
  cmp -s "$APP/docker-user-fw.sh" "$FW_SBIN" || { WHY="the firewall script is not installed"; return 1; }
  for u in docker-user-fw.service docker-user-fw-early.service; do
    cmp -s "$APP/$u" "$FW_UNITS/$u" || { WHY="the unit $u is not installed"; return 1; }
  done
  systemctl is-enabled --quiet docker-user-fw-early.service || { WHY="the firewall is not set to be there before Docker"; return 1; }
  [ -f "$FW_CONF" ] || { WHY="no $FW_CONF"; return 1; }
  if head -1 "$FW_CONF" | grep -qxF "$FW_MARK"; then
    f=$(fw_conf_wanted); [ "$(cat "$FW_CONF")" = "$f" ] || { WHY="$FW_CONF does not match the answers"; return 1; }
  fi
  systemctl is-enabled --quiet docker-user-fw.service || { WHY="the firewall is not enabled at boot"; return 1; }
  systemctl is-active --quiet docker-user-fw.service || { WHY="the firewall is not active"; return 1; }
  fw_rules_check
}
ssh_open_ports() {   # the ports of this machine's SSH server that answer with its banner, asked from the machine itself
  local port
  for port in $(ss -Hltnp 2>/dev/null | awk '/"sshd"|"systemd"/ {n = split($4, a, ":"); print a[n]}' | sort -u); do
    if python3 -I -c 'import socket, sys
s = socket.create_connection((sys.argv[1], int(sys.argv[2])), 5); s.settimeout(5)
sys.exit(0 if s.recv(4) == b"SSH-" else 3)' "${HOST_PRIMARY:-127.0.0.1}" "$port" 2>/dev/null; then echo "$port"; fi
  done
}
ssh_reachable() { [ -n "$(ssh_open_ports)" ]; }
fw_arm_rollback() {   # puts the previous files and rules back; called before anything of the firewall is written
  local script="$STATE_DIR/fw-rollback.sh" rules="$STATE_DIR/fw-before.rules" f mode was_enabled=0 was_early=0 was_active=0
  systemctl is-enabled --quiet docker-user-fw.service 2>/dev/null && was_enabled=1
  systemctl is-enabled --quiet docker-user-fw-early.service 2>/dev/null && was_early=1
  systemctl is-active --quiet docker-user-fw.service 2>/dev/null && was_active=1
  # iptables-restore format: both chains are replaced in one commit, so there is no moment without rules
  { echo '*filter'
    echo ':DOCKER-USER - [0:0]'
    echo '-F INPUT'
    iptables -S DOCKER-USER 2>/dev/null | grep '^-A ' || true
    iptables -S INPUT | grep '^-A ' || true
    echo 'COMMIT'
  } > "$rules"
  { echo '#!/bin/bash'
    echo '# written by aibridge/install: undoes the last firewall change if the installer did not confirm it'
    [ "$was_enabled" = 1 ] || echo 'systemctl disable docker-user-fw.service'
    [ "$was_early" = 1 ] || echo 'systemctl disable docker-user-fw-early.service'
    [ "$was_active" = 1 ] || echo 'systemctl stop docker-user-fw.service'
    for f in "$FW_SBIN" "$FW_CONF" "$FW_UNITS/docker-user-fw.service" "$FW_UNITS/docker-user-fw-early.service"; do
      [ -f "$f" ] || continue
      mode=644; [ "$f" != "$FW_SBIN" ] || mode=755
      cp "$f" "$STATE_DIR/fw-before.${f##*/}"
      echo "install -m $mode $STATE_DIR/fw-before.${f##*/} $f"
    done
    echo 'systemctl daemon-reload'
    echo "iptables-restore --noflush $rules"
  } > "$script"
  arm_rollback aibridge-fw-rollback "$script"
}
fw_apply() {
  local had_ssh=0 pins=""
  ssh_reachable && had_ssh=1
  fw_arm_rollback
  if [ -f "$FW_CONF" ] && ! head -1 "$FW_CONF" | grep -qxF "$FW_MARK"; then
    say "keeping the existing $FW_CONF (not written by this installer)"
  else
    fw_conf_wanted > "$FW_CONF"; chmod 644 "$FW_CONF"
    pins=$(gpu_pinholes)
  fi
  run install -m 755 "$APP/docker-user-fw.sh" "$FW_SBIN"
  run install -m 644 "$APP/docker-user-fw.service" "$FW_UNITS/docker-user-fw.service"
  run install -m 644 "$APP/docker-user-fw-early.service" "$FW_UNITS/docker-user-fw-early.service"
  run systemctl daemon-reload
  run systemctl enable docker-user-fw-early.service docker-user-fw.service
  run systemctl restart docker-user-fw.service
  if ! fw_rules_check || { [ "$had_ssh" = 1 ] && ! ssh_reachable; }; then
    bash "$STATE_DIR/fw-rollback.sh" >>"$LOG_FILE" 2>&1 || true
    systemctl stop aibridge-fw-rollback.timer 2>/dev/null || true
    fail "the new firewall did not pass its check (${WHY:-SSH no longer answered}); the previous rules are back"
  fi
  disarm_rollback aibridge-fw-rollback
  # kept for later runs: leaving GPU_ADDR out of the answers does not close what was opened
  [ -z "$pins" ] || printf '%s\n' "$pins" > "$STATE_DIR/gpu-pinholes"
  say "firewall: rules in place, rollback cancelled (they do not match connections to this host from outside $GUEST_NET)"
}

# ---------- images ----------
public_images() {
  local files=("$APP/stacks/docker-compose.stack.yml")
  if proxy_planned; then files+=("$APP/stacks/credproxy.override.yml"); fi
  sed -n 's/^    image: \([^ ]*@sha256:[0-9a-f]*\)$/\1/p' "${files[@]}" | grep -v telegram-bot-api
}
pull_check() {
  local i
  [ -n "$(public_images)" ] || { WHY="no pinned image found in the stack compose file"; return 1; }
  for i in $(public_images); do docker image inspect "$i" >/dev/null 2>&1 || { WHY="not downloaded: ${i%@*}"; return 1; }; done
}
pull_apply() { local i; for i in $(public_images); do say "  downloading ${i%@*}"; run as_user docker pull -q "$i"; done; }

image_current() {   # image_current NAME TAG HASH
  docker image inspect "$2" >/dev/null 2>&1 || { WHY="image $2 does not exist"; return 1; }
  [ "$(cat "$STATE_DIR/image-$1" 2>/dev/null)" = "$3" ] || { WHY="image $2 was not built from this code"; return 1; }
}
image_id() { docker image inspect -f '{{.Id}}' "$1" 2>/dev/null; }
agent_hash() { echo "$(helper inputs "$SVC_HOME" aibridge/Dockerfile.hermes-agent) $(image_id aibridge-hermes-base:latest)"; }
voice_hash() { helper inputs "$SVC_HOME" stt/Dockerfile.proxy; }
base_check()  { [ -f "$APP/Dockerfile.hermes-agent-base" ] || { WHY="no code yet"; return 1; }; image_current base aibridge-hermes-base:latest "$(helper inputs "$SVC_HOME" aibridge/Dockerfile.hermes-agent-base)"; }
agent_check() { [ -f "$APP/Dockerfile.hermes-agent" ] || { WHY="no code yet"; return 1; }; image_current agent aibridge-hermes-agent:latest "$(agent_hash)"; }
voice_check() { [ -f "$SVC_HOME/stt/Dockerfile.proxy" ] || { WHY="no code yet"; return 1; }; image_current voice aibridge-voice-proxy:latest "$(voice_hash)"; }
base_apply() {
  say "  this takes a while (system packages and a browser); progress: tail -f $LOG_FILE"
  run in_app docker build --progress=plain -f Dockerfile.hermes-agent-base -t aibridge-hermes-base:latest .
  helper inputs "$SVC_HOME" aibridge/Dockerfile.hermes-agent-base > "$STATE_DIR/image-base"
}
agent_apply() {
  say "  this takes a while (the Hermes agent and its patches); progress: tail -f $LOG_FILE"
  run in_app docker compose --progress=plain build hermes-agent
  agent_hash > "$STATE_DIR/image-agent"
}
voice_apply() { run in_app docker compose --progress=plain build voice-proxy; voice_hash > "$STATE_DIR/image-voice"; }

# ---------- waker ----------
waker_units="aibridge-waker.service ops-alert@.service"
waker_hash() {   # the code and the language packs the running waker has loaded (it keeps the messages in memory)
  { find "$APP/ops/wake" "$APP/ops/lib" -maxdepth 1 -type f -name '*.py' -print0 2>/dev/null || true
    find "$APP/aibridge_lang.py" "$APP/locales" -type f ! -name '*.pyc' -print0 2>/dev/null || true; } \
    | LC_ALL=C sort -z | xargs -0 -r sha256sum | sha256sum | cut -c1-24
}
waker_check() {
  local u src
  [ -f "$APP/ops/wake/stacks.json" ] || { WHY="no ops/wake/stacks.json"; return 1; }
  python3 -I -m json.tool "$APP/ops/wake/stacks.json" >/dev/null 2>&1 || { WHY="ops/wake/stacks.json is not valid JSON"; return 1; }
  for u in $waker_units; do
    src="$APP/ops/wake/$u"; [ -f "$src" ] || src="$APP/ops/$u"
    cmp -s "$src" "$SVC_HOME/.config/systemd/user/$u" || { WHY="unit $u is not installed"; return 1; }
  done
  as_user systemctl --user is-enabled --quiet aibridge-waker || { WHY="the waker is not enabled at boot"; return 1; }
  as_user systemctl --user is-active --quiet aibridge-waker || { WHY="the waker is not running"; return 1; }
  [ "$(cat "$STATE_DIR/waker.sha" 2>/dev/null)" = "$(waker_hash)" ] || { WHY="the waker was not started with this code"; return 1; }
}
waker_apply() {
  [ -e "$APP/ops/wake/stacks.json" ] || as_user bash -c 'printf "%s\n" "{\"stacks\": []}" > "$HOME/aibridge/ops/wake/stacks.json"'
  run as_user mkdir -p "$SVC_HOME/.config/systemd/user"
  run in_app cp ops/wake/aibridge-waker.service ops/ops-alert@.service "$SVC_HOME/.config/systemd/user/"
  run as_user systemctl --user daemon-reload
  run as_user systemctl --user enable aibridge-waker
  run as_user systemctl --user restart aibridge-waker
  waker_hash > "$STATE_DIR/waker.sha"
  sleep 3
}

# ---------- the stack ----------
containers() {
  echo "stack-$STACK-hermes stack-$STACK-open-webui stack-$STACK-web stack-$STACK-voice"
  [ ! -f "$APP/stacks/$STACK/credproxy/credproxy.env" ] || echo "stack-$STACK-credproxy-1"   # S11, when the stack has the proxy
}
stack_running() { [ "$(docker inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = true ]; }
stack_inputs_hash() {   # compose files, and the web server files the containers read when they start
  { cat "$APP"/stacks/*.yml "$APP"/web/nginx*.conf 2>/dev/null || true; } | sha256sum | cut -c1-24
}
stale_container() {   # the first container that does not run the image its name stands for now
  local c img
  for c in $(containers); do
    img=$(docker inspect -f '{{.Config.Image}}' "$c" 2>/dev/null || true)
    [ "$(docker inspect -f '{{.Image}}' "$c" 2>/dev/null)" = "$(image_id "$img")" ] || { echo "$c"; return 0; }
  done
}
# STACK_LANG es, ru or en is also the language of every text; "auto" (speech is detected) and a key left out set none
text_lang() { local v; v=$(ans STACK_LANG); [ "$v" = auto ] || printf '%s' "$v"; }
lang_call() { in_app python3 -B install/server_helper.py "$1" "$STACK" "$2"; }
lang_register() {   # LANG: into ops/gateways.json and, once it lists the stack, ops/wake/stacks.json
  local out
  out=$(lang_call lang-register "$1" 2>&1) || fail "$out"
  say "  $out"
  [[ $out != *"written to "* ]] || LANG_CHANGED=1
  [[ $out != *"set in the waker's entry"* ]] || WAKER_LANG_CHANGED=1
}
lang_start() {   # LANG NEW, after the stack is up: the waker lists a new stack only now, and what runs already
  lang_register "$1"                        # took its language when it started
  if [ "${WAKER_LANG_CHANGED:-0}" = 1 ] || [ "$(cat "$STATE_DIR/stack-$STACK.lang" 2>/dev/null)" != "$1" ]; then
    # an install restarts the waker several times in a few minutes: clear systemd's start limit, or one more is refused
    run as_user systemctl --user reset-failed aibridge-waker || true
    run as_user systemctl --user restart aibridge-waker
  fi
  if [ "$2" = 0 ] && stack_running "stack-$STACK-hermes" \
     && { [ "$LANG_CHANGED" = 1 ] || [ "$(cat "$STATE_DIR/stack-$STACK.lang" 2>/dev/null)" != "$1" ]; }; then
    warm_wait
    if turn_running; then fail "the assistant is answering someone right now: run again when it is idle"; fi
    run docker restart "stack-$STACK-hermes"
  fi
  printf '%s\n' "$1" > "$STATE_DIR/stack-$STACK.lang"
}
stack_check() {
  local c v want out d="$APP/stacks/$STACK"
  [ -f "$d/.env" ] || { WHY="no stack $STACK yet"; return 1; }
  ! need_nonroot || { WHY="the assistant still runs as root"; return 1; }
  [ -f "$d/credentials.txt" ] || { WHY="the stack was not set up to the end"; return 1; }
  for c in $(containers); do docker inspect "$c" >/dev/null 2>&1 || { WHY="no container $c"; return 1; }; done
  [ ! -e "$d/nonroot" ] || [ "$(docker inspect -f '{{.Config.User}}' "stack-$STACK-hermes" 2>/dev/null)" = 10001:10001 ] \
    || { WHY="the stack has the nonroot marker but its Hermes container does not run as 10001:10001"; return 1; }
  grep -q "\"stack-$STACK-web\"" "$APP/ops/wake/stacks.json" || { WHY="the waker does not list $STACK"; return 1; }
  [ "$(helper env-get "$d/.env" LAN_IP)" = "$NET_LAN_IP" ] || { WHY="the stack is published on another address than $NET_LAN_IP"; return 1; }
  c=$(stale_container)
  [ -z "$c" ] || { WHY="$c does not run the image built now"; return 1; }
  [ "$(cat "$STATE_DIR/stack-$STACK.sha" 2>/dev/null)" = "$(stack_inputs_hash)" ] \
    || { WHY="the stack was not started with these compose and web server files"; return 1; }
  # named in the answers = wanted; left out = the stack keeps what it has
  v=$(ans PUBLIC_HOST)
  [ -z "$v" ] || [ "$(helper env-get "$d/.env" PUBLIC_HOST)" = "$v" ] || { WHY="PUBLIC_HOST differs"; return 1; }
  v=$(ans STACK_LANG)
  if [ -n "$v" ]; then
    want=$v; [ "$v" != auto ] || want=""
    [ "$(helper env-get "$d/.env" STT_LANG)" = "$want" ] || { WHY="STACK_LANG differs"; return 1; }
    [ "$(cat "$d/gateways/stt-lang" 2>/dev/null)" = "$want" ] || { WHY="voice notes are not set to STACK_LANG yet"; return 1; }
  fi
  v=$(text_lang)
  if [ -n "$v" ]; then
    out=$(lang_call lang-state "$v" 2>&1) || { WHY="$out"; return 1; }
    [ "$(cat "$STATE_DIR/stack-$STACK.lang" 2>/dev/null)" = "$v" ] || { WHY="the assistant and the waker were not started in $v"; return 1; }
  fi
}
stack_apply() {
  local new=1 args=() lang gid
  LANG_CHANGED=0; lang=$(text_lang)
  [ ! -f "$APP/stacks/$STACK/.env" ] || new=0
  if [ "$new" = 0 ]; then
    if stack_running "stack-$STACK-hermes"; then
      warm_wait
      if turn_running; then fail "the assistant is answering someone right now: run again when it is idle"; fi
    fi
    # an existing stack keeps its saved settings, except the address and what the answers name
    run in_app python3 -B install/server_helper.py env-set "stacks/$STACK/.env" LAN_IP "$NET_LAN_IP"
    [ -z "$(ans PUBLIC_HOST)" ] || run in_app python3 -B install/server_helper.py env-set "stacks/$STACK/.env" PUBLIC_HOST "$(ans PUBLIC_HOST)"
    [ -z "$(ans STACK_LANG)" ] || args=(--lang "$(ans STACK_LANG)")
  else
    args=(--public-host "$(ans PUBLIC_HOST "$STACK.home.arpa")" --lang "$(ans STACK_LANG auto)")
  fi
  if need_nonroot; then
    gid=$(getent group "$SHARED_GROUP" | cut -d: -f3 || true)
    [ -n "$gid" ] || fail "no group $SHARED_GROUP (step S05 makes it)"
    : > "$STATE_DIR/stack-$STACK.nonroot-pending"
    args+=(--nonroot "$gid")
  fi
  if [ -n "$lang" ]; then   # before the boot: Hermes takes its own language and the Telegram menu from it when it starts
    lang_register "$lang"
    run in_app python3 -B ops/gateways_sync.py
  fi
  run in_app ops/provision_stack.sh "$STACK" "${args[@]}"
  nonroot_state
  [ "$new" = 1 ] || run docker restart "stack-$STACK-web"      # it reads the mounted web server files when it starts
  [ -z "$lang" ] || lang_start "$lang" "$new"
  stack_inputs_hash > "$STATE_DIR/stack-$STACK.sha"
}

wake_stack() {   # wake through the front door, as a browser would, and wait until the assistant answers
  local i ip port
  ip=$NET_LAN_IP; port=$(helper env-get "$APP/stacks/$STACK/.env" WEB_PORT)
  docker start "stack-$STACK-web" >/dev/null 2>&1 || true
  for i in $(seq 1 100); do
    if docker exec "stack-$STACK-hermes" curl -sf -m 3 http://localhost:8642/health >/dev/null 2>&1 \
       && [ "$(curl -s -m 3 -o /dev/null -w '%{http_code}' "http://$ip:$port/health")" = 200 ]; then return 0; fi
    if [ $((i % 5)) = 1 ]; then
      curl -s -m 5 -o /dev/null -H 'Accept: text/html' -H 'Sec-Fetch-Mode: navigate' -H 'Sec-Fetch-Dest: document' \
        -H 'Upgrade-Insecure-Requests: 1' "http://$ip:$port/" || true
    fi
    sleep 3
  done
  return 1
}
warm_wait() {   # the boot must end before the container may be stopped: start_hermes.sh opens the API only after its boot config
  local i c="stack-$STACK-hermes"
  for i in $(seq 1 100); do
    docker exec "$c" curl -sf -m 3 http://localhost:8642/health >/dev/null 2>&1 && break
    sleep 3
  done
  for i in $(seq 1 40); do
    docker exec "$c" grep -q "Turn machinery warmed" /root/.hermes/logs/agent.log 2>/dev/null && return 0
    sleep 3
  done
  return 0
}

turn_running() {
  docker exec -w / "stack-$STACK-hermes" python3 -I -B -c 'import json, sys
sys.exit(0 if json.load(open("/root/.hermes/gateway_state.json")).get("active_agents") else 1)' >/dev/null 2>&1
}
telegram_check() {
  local out
  [ -f "$APP/stacks/$STACK/.env" ] || { WHY="no stack yet"; return 1; }
  out=$(printf '%s\n' "$(ans TELEGRAM_BOT_TOKEN)" | in_app python3 -B install/server_helper.py telegram-state "$STACK" "$(ans TELEGRAM_USER_ID)" 2>&1) \
    || { WHY="$out"; return 1; }
}
telegram_apply() {
  local out
  out=$(printf '%s\n' "$(ans TELEGRAM_BOT_TOKEN)" | in_app python3 -B install/server_helper.py telegram "$STACK" "$(ans TELEGRAM_USER_ID)" "$VERIFY" 2>&1) \
    || fail "$out"
  say "$(grep '^bot @' <<<"$out")"
  # the container gets the token when it is recreated, and it must not be in the middle of its first boot
  if stack_running "stack-$STACK-hermes"; then
    say "  waiting for the assistant to finish starting, then recreating it with the bot"
    warm_wait
    if turn_running; then fail "the assistant is answering someone right now: run again when it is idle"; fi
    run docker stop "stack-$STACK-hermes"
  fi
  run in_app ops/recreate_hermes.sh "$STACK"
}

llm_check() {
  local out
  out=$(printf '%s\n' "$(ans LLM_API_KEY)" | helper_in_app_root llm-state "$STACK" "$(ans LLM_PROVIDER)" "$(ans LLM_MODEL)" 2>&1) \
    || { WHY="$out"; return 1; }
}
helper_in_app_root() {   # the stack's saved files are root-only: read them as root, from the app folder
  ( cd "$APP" 2>/dev/null || exit 1; helper "$@" )
}
llm_apply() {
  local out i
  if stack_running "stack-$STACK-hermes"; then warm_wait; fi
  out=$(printf '%s\n' "$(ans LLM_API_KEY)" | in_app python3 -B install/server_helper.py llm-key "$STACK" "$(ans LLM_PROVIDER)" "$(ans LLM_MODEL)" "$VERIFY" 2>&1) \
    || fail "$out"
  say "$(grep -E '^(OK|FAIL|note):' <<<"$out")"
  [ "$VERIFY" != yes ] || LLM_LIVE=1
  for i in $(seq 1 45); do llm_check && return 0; sleep 2; done   # the stack saves its settings every 30 s
}

# ---------- the GPU host (GPU_ADDR, GPU_GATE_TOKEN) ----------
gpu_proxy_why() {   # OUTPUT of gpu-state or gpu-register: keep its "no-proxy:" line (the check after a first registration has none)
  local why
  why=$(sed -n 's/^no-proxy: //p' <<<"$1")
  [ -z "$why" ] || GPU_PROXY_WHY=$why
}
gpu_call() {   # SUBCOMMAND of server_helper.py, run in ~/aibridge: the token goes on stdin, never on a command line
  local mode
  mode=$(proxy_mode)
  printf '%s\n' "$(ans GPU_GATE_TOKEN)" | in_app python3 -B install/server_helper.py "$1" "$STACK" "$(ans GPU_ADDR)" ${mode:+"$mode"}
}
gpu_check() {
  local out
  [ -f "$APP/stacks/$STACK/.env" ] || { WHY="no stack yet"; return 1; }
  out=$(gpu_call gpu-state 2>&1) || { WHY="$out"; return 1; }
  gpu_proxy_why "$out"
  [ ! -f "$APP/stacks/$STACK/credproxy/credproxy.env" ] || stack_running "stack-$STACK-credproxy-1" \
    || { WHY="the credential proxy is not running"; return 1; }
}
gpu_apply() {
  local out
  out=$(gpu_call gpu-register 2>&1) || fail "$out"
  gpu_proxy_why "$out"
  say "  $out"
  run in_app python3 -B ops/gateways_sync.py
  # the proxy alone: the assistant reads its gateways.json at every call. The same compose command as ops/gateways_sync.py's
  if [ -f "$APP/stacks/$STACK/credproxy/credproxy.env" ]; then
    run in_app docker compose -p "stack-$STACK" -f stacks/docker-compose.stack.yml -f stacks/hardening.override.yml \
      --env-file "stacks/$STACK/.env" -f stacks/nonroot.override.yml -f stacks/credproxy.override.yml up -d --no-deps credproxy
  fi
}

# The probes of S23 run inside the assistant's container. None prints a token.
GPU_GATE_PROBE='import json, sys, urllib.error, urllib.request
g = (json.load(open(sys.argv[1])).get("gates") or {}).get("gpu")
if not g:
    sys.exit("its gateways.json has no gate for the GPU host")
try:
    urllib.request.urlopen(urllib.request.Request(g["url"] + "/state", headers={"Authorization": "Bearer " + g["token"]}), timeout=20).read()
except urllib.error.HTTPError as e:
    if e.code in (502, 504) and g.get("proxied"):
        sys.exit("the GPU host does not answer (through the credential proxy: HTTP %d)" % e.code)
    sys.exit("it answers HTTP %d%s" % (e.code, ": GPU_GATE_TOKEN is not the token of that host" if e.code == 401 else ""))
except Exception as e:
    sys.exit("%s does not answer (%s)" % (g["url"], type(e).__name__))'

# The sentence the proof sends is spoken here, by libflite inside the assistant's own ffmpeg (Debian's): real speech, so
# voice activity detection keeps it and the speech model runs; no recording, no file in the repository, no TTS host.
GPU_SAMPLE='flite=text=one. two. three. four. five.:voice=slt'

# sent to the voice proxy the way the web page sends a recording. The voice may have a fixed language other than English
# (STT_LANG), so the words are not judged here: only that the GPU host heard something
GPU_WEB_PROBE='import json, sys, urllib.error, urllib.request
head = b"--aibridge-proof\r\nContent-Disposition: form-data; name=\"file\"; filename=\"proof.wav\"\r\nContent-Type: audio/wav\r\n\r\n"
body = head + open(sys.argv[1], "rb").read() + b"\r\n--aibridge-proof--\r\n"
req = urllib.request.Request(sys.argv[2], body, {"Content-Type": "multipart/form-data; boundary=aibridge-proof"})
try:
    r = urllib.request.urlopen(req, timeout=300)
    text = json.load(r)["text"]
    host = r.headers.get("X-Host", "")   # which host transcribed
    if host == "gpu" and not text.strip():
        sys.exit("the transcript is empty: the speech model did not hear the test sentence")
    print(host)
except urllib.error.HTTPError as e:
    sys.exit("HTTP %d %s" % (e.code, e.read(300).decode("utf-8", "replace").replace("\n", " ")))
except Exception as e:
    sys.exit("no transcription (%s)" % type(e).__name__)'

# voice notes, with the language pinned to English (the sentence is English): at least two of its five numbers must be heard
GPU_NOTES_PROBE='import re, subprocess, sys
r = subprocess.run(["gateway", "transcribe", sys.argv[1], "en"], capture_output=True, text=True)
said = [x for x in r.stderr.splitlines() if x.strip()]
if r.returncode:
    sys.exit(said[-1] if said else "exit %d" % r.returncode)
by = next((x for x in reversed(said) if x.startswith("[")), "")
names = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5"}
heard = {names.get(w, w) for w in re.findall(r"[1-5]|\b(?:one|two|three|four|five)\b", r.stdout.lower())}
if by.startswith("[gpu ") and len(heard) < 2:
    sys.exit("it did not hear the test sentence: %r" % r.stdout.strip()[:100])
print(by)'

gpu_prove() {   # after everything else is proven: a GPU host that does not work fails this step and nothing else
  local c="stack-$STACK-hermes" wav=/tmp/aibridge-gpu-proof.wav out why="" other=""
  STEP_ID=S23; STEP_NAME="speech to text on the GPU host, from inside the assistant"
  say "[S23] $STEP_NAME ..."
  if ! out=$(docker exec -w / "$c" python3 -I -B -c "$GPU_GATE_PROBE" /etc/aibridge/gateways.json 2>&1); then
    why="the gate: $(tail -1 <<<"$out")"
  else
    if ! out=$(docker exec -w / "$c" ffmpeg -nostdin -v error -y -f lavfi -i "$GPU_SAMPLE" -ar 16000 -ac 1 "$wav" 2>&1); then
      why="no test speech could be made in the assistant (ffmpeg flite): $(tail -1 <<<"$out")"
    else
      # the web page's voice first: the service is still stopped, so this also shows that it gets started
      if ! out=$(docker exec -w / "$c" python3 -I -B -c "$GPU_WEB_PROBE" "$wav" http://voice:8650/v1/audio/transcriptions 2>&1); then
        why="the web page's voice: $(tail -1 <<<"$out"). "
      elif [ "$(tail -1 <<<"$out")" != gpu ]; then other="the web page's voice"
      fi
      if ! out=$(docker exec -w / "$c" python3 -I -B -c "$GPU_NOTES_PROBE" "$wav" 2>&1); then why="${why}voice notes (gateway transcribe): $(tail -1 <<<"$out")"
      elif ! grep -q '^\[gpu ' <<<"$out"; then other="${other:+$other and }voice notes"
      fi
    fi
    docker exec "$c" rm -f "$wav" >/dev/null 2>&1 || true
  fi
  if [ -z "$why" ] && [ -z "$other" ]; then
    note_ok "speech to text on the GPU host: its gate answers, and a synthetic spoken sentence was transcribed for the web page's voice and heard right for voice notes"
  elif [ -z "$why" ]; then
    note_todo "speech to text on the GPU host was not exercised for $other: only its gate was checked, another host of this stack answered"
  else
    GPU_FAILED="${why%. }"
    { printf 'FAILED in step %s (%s): %s\n' "$STEP_ID" "$STEP_NAME" "$GPU_FAILED"
      echo "  Check: the GPU machine is on and its install ended; BIND_ADDR there is its LAN address (ports 8700 and 8620);"
      echo "  GPU_ADDR and GPU_GATE_TOKEN here; GUEST_PINHOLES in $FW_CONF; docker logs stack-$STACK-voice here, docker logs stt there."
      echo "  The rest of the install works. Fix the cause and run the same command again."; } | redact >&2
    log "FAILED in step $STEP_ID: $GPU_FAILED"
  fi
  STEP_ID=""; STEP_NAME=""
}

# ---------- proof that the stack works ----------
NET_PROBE='import socket, ssl, sys, urllib.request
bad = []
for host in ("api.telegram.org", sys.argv[1]):
    try:
        socket.getaddrinfo(host, 443)
    except OSError:
        bad.append("cannot resolve " + host)
        continue
    try:
        urllib.request.urlopen("https://" + host + "/", timeout=20)
    except urllib.error.HTTPError:
        pass
    except Exception as e:
        bad.append("cannot reach https://%s (%s)" % (host, type(e).__name__))
for target in sys.argv[2:]:
    ip, port = target.split(":")
    try:
        socket.create_connection((ip, int(port)), 4).close()
        bad.append("can reach %s, which must be closed to a stack" % target)
    except OSError:
        pass
print("; ".join(bad))
sys.exit(1 if bad else 0)'

API_PROBE='import json, os, urllib.request
req = urllib.request.Request("http://localhost:8642/v1/models", headers={"Authorization": "Bearer " + os.environ["HERMES_API_KEY"]})
print(",".join(m["id"] for m in json.load(urllib.request.urlopen(req, timeout=20))["data"]))'

WEBUI_PROBE='import json, sys, urllib.request
env = dict(l.rstrip("\n").split("=", 1) for l in open(sys.argv[1]) if "=" in l)
base = "http://%s:%s" % (env["LAN_IP"], env["WEB_PORT"])
body = json.dumps({"email": env["ADMIN_EMAIL"], "password": env["OPENWEBUI_ADMIN_PASSWORD"]}).encode()
tok = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/v1/auths/signin", body, {"Content-Type": "application/json"}), timeout=30))["token"]
models = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/models", headers={"Authorization": "Bearer " + tok}), timeout=60))["data"]
ids = [m["id"] for m in models]
print(",".join(ids))
sys.exit(0 if "hermes" in ids or "hermes-agent" in ids else 1)'

net_proof() {   # CONTAINER PROVIDER_HOST: names and HTTPS from inside, and the host's SSH closed to it
  local out ports="" p targets=()
  # "closed to the assistant" means something only for a port that answers this host itself
  if [ -n "${HOST_PRIMARY:-}" ]; then ports=$(ssh_open_ports); fi
  for p in $ports; do targets+=("$HOST_PRIMARY:$p"); done
  out=$(docker exec -w / "$1" python3 -I -B -c "$NET_PROBE" "$2" "${targets[@]}" 2>&1) \
    || fail "network from inside the assistant: $(tail -1 <<<"$out")"
  note_ok "from inside the assistant: names resolve, HTTPS reaches api.telegram.org and $2"
  if [ "${#targets[@]}" -gt 0 ]; then note_ok "this host's SSH (${targets[*]}, which answers the host) is closed to the assistant"
  else note_skip "no SSH server found on this machine: that the assistant cannot reach the host was not tested"; fi
}

user_proof() {   # S22: who the assistant runs as
  local c="stack-$STACK-hermes" dir="$APP/stacks/$STACK" uid
  if [ ! -e "$dir/nonroot" ]; then
    note_todo "the assistant runs as root inside its container. AGENT_NONROOT=yes in the answers file converts this stack (INSTALL.md, Running it again)"
    return 0
  fi
  uid=$(docker exec "$c" id -u 2>/dev/null || true)
  [[ $uid =~ ^[1-9][0-9]*$ ]] || fail "$c has the marker $dir/nonroot but does not run as an unprivileged user: docker logs $c"
  if as_user test -w "$dir/workdir"; then
    note_ok "the assistant runs as an unprivileged user (uid $uid), not as root, and $SVC_USER can write in its work folder"
  elif [ -e "$STATE_DIR/stack-$STACK.nonroot" ]; then
    fail "$SVC_USER cannot write $dir/workdir: the waker and the key tools need it (group $SHARED_GROUP)"
  else   # set up by hand: said, not judged
    note_todo "the assistant runs as uid $uid, but $SVC_USER cannot write $dir/workdir: the waker and the key tools need it (STACK_SHARED_GID, ops/stack_nonroot.sh)"
  fi
  [ "$(ans AGENT_NONROOT)" != no ] \
    || note_todo "AGENT_NONROOT=no does not turn an existing stack back to root; the way back: ops/stack_nonroot.sh off $STACK (INSTALL.md)"
}
verify_stack() {
  local out c="stack-$STACK-hermes" prov_host url rc=0
  STEP_ID=S22; STEP_NAME="prove that the stack answers"
  say "[S22] $STEP_NAME ..."
  case "$(ans LLM_PROVIDER nvidia)" in
    gemini) prov_host=generativelanguage.googleapis.com ;; openrouter) prov_host=openrouter.ai ;;
    huggingface) prov_host=router.huggingface.co ;; *) prov_host=integrate.api.nvidia.com ;;
  esac
  wake_stack || fail "the stack did not answer within 5 minutes: docker logs $c ; journalctl _SYSTEMD_USER_UNIT=aibridge-waker.service"
  note_ok "the assistant and its web page answer (woken through the web page, http://$NET_LAN_IP:$(helper env-get "$APP/stacks/$STACK/.env" WEB_PORT))"
  for c in $(containers); do
    stack_running "$c" || fail "$c is not running"
    [ "$(docker inspect -f '{{.RestartCount}}' "$c")" -le 2 ] || fail "$c keeps restarting: docker logs $c"
  done
  if [ -f "$APP/stacks/$STACK/credproxy/credproxy.env" ]; then
    note_ok "5 containers running: assistant, web page, proxy, voice, credential proxy"
  else note_ok "4 containers running: assistant, web page, proxy, voice"; fi
  user_proof
  out=$(docker exec -w / "stack-$STACK-hermes" python3 -I -B -c "$API_PROBE" 2>&1) || fail "the assistant's API did not list its model: $(tail -1 <<<"$out")"
  note_ok "the assistant's API answers with its key ($out)"
  out=$(python3 -I -c "$WEBUI_PROBE" "$APP/stacks/$STACK/.env" 2>&1) || fail "the web login or its model list failed: $(tail -1 <<<"$out")"
  note_ok "web login works and offers the assistant"
  # "closed to the assistant" means something only for a port that answers this host itself
  net_proof "stack-$STACK-hermes" "$prov_host"
  url=$(sed -E 's/.*(http[^;]+);.*/\1/' "$APP/stacks/$STACK/wake/upstream.conf")
  docker exec "stack-$STACK-web" curl -s -m 6 -o /dev/null "$url/" || rc=$?
  [ "$rc" = 0 ] || fail "the stack's proxy cannot reach the waker (curl $rc): wake-on-demand would not work"
  note_ok "wake-on-demand: the stack's proxy reaches the waker"
  if [ -n "$(ans TELEGRAM_BOT_TOKEN)" ] && docker logs "stack-$STACK-hermes" 2>&1 | grep 'Telegram bot token rejected' >/dev/null; then
    TELEGRAM_REJECTED=1
  fi
  verify_live
  STEP_ID=""; STEP_NAME=""
}
verify_live() {   # VERIFY_LIVE=yes: ask Telegram and the provider now, also when the values were stored by an earlier run
  [ "$VERIFY" = yes ] || return 0
  local out rc=0
  if [ -n "$(ans TELEGRAM_BOT_TOKEN)" ]; then
    out=$(printf '%s\n' "$(ans TELEGRAM_BOT_TOKEN)" | in_app python3 -B install/server_helper.py telegram-verify 2>&1) || rc=$?
    case "$rc" in
      0) TG_LIVE=1 ;;
      3) TELEGRAM_REJECTED=1 ;;
      *) say "  Telegram did not answer the check of the bot token: $(tail -1 <<<"$out")" ;;
    esac
  fi
  if [ -n "$(ans LLM_API_KEY)" ] && [ "$LLM_LIVE" = 0 ]; then
    say "  asking the provider about the model key"
    llm_apply
  fi
}

role_main() {
  answers_allow "$SERVER_KEYS" "ROLE STACK_NAME"
  local k
  for k in TELEGRAM_BOT_TOKEN LLM_API_KEY GPU_GATE_TOKEN; do secret "$(ans "$k")"; done
  STACK=$(ans STACK_NAME); SVC_USER=$(ans SERVICE_USER aibridge); VERIFY=$(ans VERIFY_LIVE no)
  [[ $STACK =~ ^[a-z][a-z0-9]{1,19}$ ]] || die "STACK_NAME must be 2-20 characters, a-z and 0-9, starting with a letter"
  [[ $SVC_USER =~ ^[a-z_][a-z0-9_-]{0,30}$ ]] && [ "$SVC_USER" != root ] || die "SERVICE_USER must be a normal account name, not root"
  case "$(ans STACK_LANG auto)" in es|ru|en|auto) ;; *) die "STACK_LANG must be es, ru, en or auto" ;; esac
  case "$VERIFY" in yes|no) ;; *) die "VERIFY_LIVE must be yes or no" ;; esac
  case "$(ans UPDATE_CODE no)" in yes|no) ;; *) die "UPDATE_CODE must be yes or no" ;; esac
  case "$(ans AGENT_NONROOT)" in ""|yes|no) ;; *) die "AGENT_NONROOT must be yes or no (or left out)" ;; esac
  [[ $(ans PUBLIC_HOST "$STACK.home.arpa") =~ ^[A-Za-z0-9.-]{3,200}$ ]] || die "PUBLIC_HOST is not a host name"
  [ -z "$(ans TIMEZONE)" ] || [ -f "/usr/share/zoneinfo/$(ans TIMEZONE)" ] || die "TIMEZONE is not a zone name (like Europe/Madrid)"
  case "$(ans FIREWALL_CUTS_OTHERS no)" in yes|no) ;; *) die "FIREWALL_CUTS_OTHERS must be yes or no" ;; esac
  account_refuse SERVICE_USER "$SVC_USER"
  network_shapes
  [ -f "$REPO_ROOT/aibridge/ops/provision_stack.sh" ] && [ -f "$REPO_ROOT/stt/Dockerfile.proxy" ] \
    || die "run install.sh from a copy of the repository (aibridge/ and stt/ next to each other)"
  shapes_check

  step S01 "this machine can run it" machine_check machine_unfit
  fw_others_check
  nonroot_fits
  step S02 "base packages" packages_check packages_apply
  if ! command -v python3 >/dev/null || ! command -v ip >/dev/null; then
    say "dry run: the following steps cannot be checked before the base packages are there"
    PLAN_ONLY=1
  else
    shapes_check
    network_plan
  fi
  [ -z "$(ans TIMEZONE)" ] || step S03 "time zone" timezone_check timezone_apply
  step S04 "Docker Engine, Compose and Buildx" docker_check docker_apply
  step S05 "service account $SVC_USER (docker group, linger)" account_check account_apply
  account_vars
  nonroot_state
  if ! getent passwd "$SVC_USER" >/dev/null && [ "$PLAN_ONLY" = 0 ]; then
    say "dry run: the following steps cannot be checked before the account $SVC_USER exists"
    PLAN_ONLY=1
  fi
  step S06 "the code, in $APP" code_check code_apply
  step S07 "host settings (.env)" env_check env_apply
  step S08 "network shared by the voice containers" shared_net_check shared_net_apply
  step S09 "firewall, with automatic rollback" fw_check fw_apply
  step S10 "public images (web page, proxy)" pull_check pull_apply
  step S11 "image 1 of 3: system tools" base_check base_apply
  step S12 "image 2 of 3: assistant" agent_check agent_apply
  step S13 "image 3 of 3: voice proxy" voice_check voice_apply
  step S14 "waker (sleeps and wakes stacks)" waker_check waker_apply
  step S15 "stack '$STACK'" stack_check stack_apply
  step S16 "firewall opening for the stack's waker" fw_check fw_apply
  [ -z "$(ans GPU_ADDR)" ] || [ "$PLAN_ONLY" = 1 ] || gpu_fw_note
  if [ -n "$(ans TELEGRAM_BOT_TOKEN)" ]; then step S17 "Telegram bot" telegram_check telegram_apply; fi
  if [ -n "$(ans LLM_API_KEY)" ]; then step S18 "model key" llm_check llm_apply; fi
  if [ -n "$(ans GPU_ADDR)" ]; then step S19 "GPU host (gate and speech to text) for '$STACK'" gpu_check gpu_apply; fi
  [ "$DRY_RUN" = 1 ] && return 0

  verify_stack
  : > "$STATE_DIR/server.complete"
  helper credentials-fix "$APP/stacks/$STACK" "$(public_name)"
  [ -z "$(ans GPU_ADDR)" ] || gpu_prove
  final_notes
  server_exit
}
server_exit() {   # a caller that only reads the exit code must not take a rejected bot for a working one
  if [ -n "$GPU_FAILED" ]; then INSTALL_RC=1; return 0; fi
  if [ "${TELEGRAM_REJECTED:-0}" = 1 ]; then INSTALL_RC=4; fi
}
public_name() {   # the public name somebody chose, or nothing (the installer's placeholder is not one)
  local v; v=$(helper env-get "$APP/stacks/$STACK/.env" PUBLIC_HOST)
  [ "$v" = "$STACK.home.arpa" ] || printf '%s' "$v"
}
network_shapes() {   # refused before anything is installed; the helper checks the rest once python is there
  local ip4='^((25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])\.){3}(25[0-5]|2[0-4][0-9]|1?[0-9]?[0-9])$' k v
  [[ $(ans PROFILE auto) =~ ^(auto|home|vps)$ ]] || die "PROFILE must be auto, home or vps"
  v=$(ans GPU_ADDR); k=$(ans GPU_GATE_TOKEN)
  if [ -n "$v$k" ]; then
    [ -n "$v" ] && [ -n "$k" ] || die "GPU_ADDR and GPU_GATE_TOKEN go together: one of the two is missing"
    [[ $v =~ $ip4 ]] || die "GPU_ADDR is not an IPv4 address"
    case "$v" in 0.*|127.*|172.28.*|22[4-9].*|2[345][0-9].*)
      die "GPU_ADDR must be the address of the GPU machine on the network (not loopback, not inside $GUEST_NET)" ;;
    esac
    [[ $k =~ ^[A-Za-z0-9_.+/=-]{16,128}$ ]] || die "GPU_GATE_TOKEN does not look like a gate token (16-128 of A-Z a-z 0-9 _ . + / = -)"
  fi
  for k in LAN_IP EDGE_IP; do v=$(ans "$k"); [ -z "$v" ] || [[ $v =~ $ip4 ]] || die "$k is not an IPv4 address"; done
  v=$(ans LAN_CIDR)
  [ -z "$v" ] || { [[ $v == */* && ${v%/*} =~ $ip4 && ${v#*/} =~ ^([89]|[12][0-9]|3[0-2])$ ]] \
    || die "LAN_CIDR is not a network of /8 or narrower (like 192.0.2.0/24)"; }
}

machine_unfit() { fail "$WHY"; }

shapes_check() {   # wrong token or key: say so before anything is installed (needs python3)
  command -v python3 >/dev/null || return 0
  local out
  out=$(cd "$REPO_ROOT/aibridge" && printf '%s\n%s\n%s\n' "$(ans TELEGRAM_BOT_TOKEN)" "$(ans TELEGRAM_USER_ID)" "$(ans LLM_API_KEY)" \
        | helper shapes "$(ans LLM_PROVIDER)" "$(ans LLM_MODEL)" "$(ans VERIFY_LIVE no)" 2>&1) || die "$out"
}

# A wrong TELEGRAM_USER_ID leaves the bot silent: whoever writes is dropped. Every run says what Telegram knows about the id
# and which ids were ignored; it changes nothing, and neither a failed report nor a stranger's message changes the exit code
telegram_owner_note() {
  local out owner ids
  local same="set TELEGRAM_USER_ID to it in the answers file and run again. If none is yours, leave it: they have no access"
  out=$(printf '%s\n' "$(ans TELEGRAM_BOT_TOKEN)" \
        | in_app python3 -B install/server_helper.py telegram-owner "$STACK" "$(ans TELEGRAM_USER_ID)" "$VERIFY" 2>/dev/null) || out=""
  owner=$(sed -n 's/^owner=//p' <<<"$out")
  ids=$(sed -n 's/^ignored=//p' <<<"$out")
  if [ "$owner" = seen ]; then
    note_ok "Telegram knows a chat between the bot and TELEGRAM_USER_ID (that account has opened it)"
  elif [ -z "$ids" ]; then
    note_todo "open the bot in Telegram, press Start and write to it. If it does not answer within a minute, run this same command again: it shows which Telegram id wrote and was ignored"
  elif [ "$owner" = not-seen ]; then
    note_todo "the bot ignored messages from Telegram id(s) $ids, and TELEGRAM_USER_ID has never opened it. If one of these is your account (compare with the number @userinfobot gives you), $same"
  else
    note_todo "messages from other Telegram id(s) $ids were ignored. If one of them is you (compare with the number @userinfobot gives you), $same"
  fi
}

final_notes() {
  local web dash
  web=$(helper env-get "$APP/stacks/$STACK/.env" WEB_PORT); dash=$(helper env-get "$APP/stacks/$STACK/.env" DASH_PORT)
  local stored other
  note_ok "passwords of the web page and the dashboard (not shown here):  sudo cat $APP/stacks/$STACK/credentials.txt"
  if [ "${TELEGRAM_REJECTED:-0}" = 1 ]; then
    note_todo "Telegram REJECTED the bot token: the bot does not work. Put the right TELEGRAM_BOT_TOKEN in the answers file and run again"
  elif [ -n "$(ans TELEGRAM_BOT_TOKEN)" ]; then
    if [ "$TG_LIVE" = 1 ]; then note_ok "Telegram accepted the bot token"
    elif [ "$VERIFY" = yes ]; then note_skip "the Telegram token could not be checked: Telegram did not answer"
    else note_skip "the Telegram token was not checked with Telegram (VERIFY_LIVE is not yes)"; fi
    telegram_owner_note
  elif [ -n "$(helper env-get "$APP/stacks/$STACK/.env" TELEGRAM_BOT_TOKEN)" ]; then
    note_skip "TELEGRAM_BOT_TOKEN is not in the answers file: the bot the stack already has stays as it is (not checked in this run)"
  else
    note_skip "no Telegram bot (TELEGRAM_BOT_TOKEN not set)"
    note_todo "give the stack a bot: add TELEGRAM_BOT_TOKEN and TELEGRAM_USER_ID to the answers file and run again"
  fi
  if [ -n "$(ans LLM_API_KEY)" ]; then
    if [ "$LLM_LIVE" = 1 ]; then note_ok "the model provider accepted the key"
    else note_skip "the model key was stored without asking the provider (VERIFY_LIVE is not yes): no reply from a model was verified"; fi
  elif stored=$(helper llm-stored "$APP/stacks/$STACK") && [ -n "$stored" ]; then
    note_skip "LLM_API_KEY is not in the answers file: the model key the stack already has ($stored) stays as it is (not checked in this run)"
  else
    note_skip "no model key (LLM_API_KEY not set): the assistant cannot answer until it has one"
    note_todo "add LLM_PROVIDER and LLM_API_KEY to the answers file and run again, or use the keys page /keys/ of the web page"
  fi
  if [ "$NET_PROFILE" = vps ]; then
    note_todo "the web page is only on $NET_LAN_IP: from your computer use  ssh -L $web:$NET_LAN_IP:$web -L $dash:$NET_LAN_IP:$dash <account>@<server>  and open http://127.0.0.1:$web"
    note_todo "this installer does not add a firewall in front of the server's own services (SSH and others): use the provider's or your own"
  else
    note_todo "open http://$NET_LAN_IP:$web from the home network; give this machine a fixed address in the router (the stack is bound to $NET_LAN_IP)"
  fi
  other=$(others_exposed)
  [ -z "$other" ] || note_todo "the container firewall blocks connections from outside to: ${other% }"
  if [ -f "$FW_CONF" ] && ! grep -qE '^[[:space:]]*GUEST_DNS=' "$FW_CONF" && [ -n "$(fw_resolvers)" ]; then
    note_todo "$FW_CONF is your own and has no GUEST_DNS: if a stack cannot resolve names, add GUEST_DNS=(host) to it and restart docker-user-fw"
  fi
  note_todo "a public name with HTTPS needs a reverse proxy and DNS (not part of this install). Run the proxy as a service of the host, not as a container: the firewall blocks outside connections to containers"
  if [ -z "$(ans GPU_ADDR)" ]; then note_todo "voice and GPU tools need a GPU machine (ROLE=gpu)"
  else
    [ -z "$GPU_FAILED" ] || note_todo "speech to text on the GPU host does not work yet ($GPU_FAILED): fix it and run again"
    note_todo "ROLE=gpu installs speech to text only: no text to speech and no other GPU tools on that host"
    [ -z "$GPU_PROXY_WHY" ] \
      || note_todo "the credential proxy was not turned on: it cannot carry $GPU_PROXY_WHY, so the assistant can read the GPU gate token. Remove or move that, then run again with AGENT_NONROOT=yes"
  fi
  note_todo "operator alerts (ops/ops.env), backups and the periodic timers are not set up"
  readable_note
}
readable_note() {   # said plainly, with or without the unprivileged user: neither it nor the proxy hides these
  local gate=""
  if [ -f "$APP/stacks/$STACK/credproxy/credproxy.env" ]; then
    gate=". The GPU gate token is kept out of it (credential proxy), though it can still use the GPU host"
  elif [ -n "$(ans GPU_ADDR)" ]; then gate="; the GPU gate token too"; fi
  note_know "the bot token, model keys and dashboard password remain readable by the assistant (and so by whoever manages to instruct it, a prompt injection included)$gate"
}
