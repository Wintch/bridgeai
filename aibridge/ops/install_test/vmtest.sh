#!/usr/bin/env bash
# Purpose: disposable, clean Debian 13 virtual machines to try the installer from zero.
# For: whoever changes the installer. State: used to build the unattended install; not part of an installation.
#
# Runs on the operator's machine and drives a Linux test host over SSH. The test host needs /dev/kvm and Docker for
# the account used; nothing is installed on it: QEMU runs inside a container. A test VM reaches the internet and
# cannot reach private network ranges (only the name servers), so it behaves like a rented server with nothing around it.
#
#   TEST_HOST=user@host TEST_KEY=~/key ./vmtest.sh setup
#   ./vmtest.sh create NAME [RAM_MB] [CPUS] [DISK_GB]     prints the ssh command for the new VM
#   ./vmtest.sh ssh NAME [command...]
#   ./vmtest.sh list | destroy NAME | purge
#
# Two machines that must talk to each other (the assistant host and a GPU host): create both with LINK_IP=<address>/24,
# a different address each. They get a second network card on a private segment of the test host's container bridge
# (UDP multicast, TTL 1), e.g. LINK_IP=10.77.0.1/24 and LINK_IP=10.77.0.2/24.
set -euo pipefail

: "${TEST_HOST:?set TEST_HOST=user@host}"
: "${TEST_KEY:?set TEST_KEY=path to a key pair made for these tests (TEST_KEY and TEST_KEY.pub)}"
REMOTE_DIR=${REMOTE_DIR:-installtest}
IMAGE_URL=${IMAGE_URL:-https://cloud.debian.org/images/cloud/trixie/latest}
IMAGE_NAME=${IMAGE_NAME:-debian-13-genericcloud-amd64.qcow2}
QEMU_IMAGE=installtest-qemu

host() { ssh -o BatchMode=yes -o StrictHostKeyChecking=yes "$TEST_HOST" "$@"; }
valid_name() { [[ "${1:-}" =~ ^[a-z0-9][a-z0-9-]{0,30}$ ]] || { echo "bad VM name: ${1:-<none>}" >&2; exit 2; }; }
port_of() { host "docker port installvm-$1 2222/tcp" </dev/null | head -1 | sed 's/.*://'; }  # stdin stays for the caller's command

vm_ssh() {
  local name=$1; shift
  local port; port=$(port_of "$name")
  ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="${TEST_KEY}.known_$name" \
      -o ProxyJump="$TEST_HOST" -o IdentitiesOnly=yes -i "$TEST_KEY" -p "$port" tester@127.0.0.1 "$@"
}

setup() {
  host "mkdir -p $REMOTE_DIR/base $REMOTE_DIR/vms $REMOTE_DIR/build && cat > $REMOTE_DIR/build/Dockerfile" <<'EOF'
FROM debian:13-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    qemu-system-x86 qemu-utils genisoimage iptables ca-certificates curl && rm -rf /var/lib/apt/lists/*
EOF
  host "docker build -q -t $QEMU_IMAGE $REMOTE_DIR/build"
  host "docker run --rm -v \$HOME/$REMOTE_DIR/base:/base -w /base $QEMU_IMAGE bash -c '
    set -e
    curl -fsSL -o SHA512SUMS $IMAGE_URL/SHA512SUMS
    test -f $IMAGE_NAME || curl -fsSL -o $IMAGE_NAME $IMAGE_URL/$IMAGE_NAME
    grep \" $IMAGE_NAME\$\" SHA512SUMS | sha512sum -c -'"
}

create() {
  local name=${1:-} ram=${2:-6144} cpus=${3:-4} disk=${4:-40}
  valid_name "$name"
  [[ "$ram$cpus$disk" =~ ^[0-9]+$ ]] || { echo "RAM, CPUS and DISK must be numbers" >&2; exit 2; }
  local link="" mac=""
  if [ -n "${LINK_IP:-}" ]; then
    [[ "$LINK_IP" =~ ^10\.77\.0\.([0-9]{1,3})/24$ ]] && [ "${BASH_REMATCH[1]}" -ge 1 ] && [ "${BASH_REMATCH[1]}" -le 254 ] \
      || { echo "LINK_IP must be 10.77.0.N/24" >&2; exit 2; }
    printf -v mac '52:54:00:77:00:%02x' "${BASH_REMATCH[1]}"
    link="-netdev socket,id=n1,mcast=230.77.0.1:7700 -device virtio-net-pci,netdev=n1,mac=$mac"
  fi
  local dir="$REMOTE_DIR/vms/$name" pub; pub=$(cat "${TEST_KEY}.pub")
  host "test ! -e $dir" || { echo "VM $name already exists" >&2; exit 1; }
  host "mkdir -p $dir && cat > $dir/user-data" <<EOF
#cloud-config
hostname: $name
users:
  - name: tester
    shell: /bin/bash
    sudo: 'ALL=(ALL) NOPASSWD:ALL'
    ssh_authorized_keys:
      - $pub
ssh_pwauth: false
EOF
  host "printf 'instance-id: %s\nlocal-hostname: %s\n' $name $name > $dir/meta-data"
  host "cat > $dir/run.sh" <<EOF
#!/bin/sh
set -e
# The VM's traffic leaves through this container: close private ranges to it, keep name resolution.
iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
for ns in \$(awk '/^nameserver/{print \$2}' /etc/resolv.conf); do
  case \$ns in *:*) continue ;; esac
  iptables -A OUTPUT -d \$ns -p udp --dport 53 -j ACCEPT
  iptables -A OUTPUT -d \$ns -p tcp --dport 53 -j ACCEPT
done
for net in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 169.254.0.0/16 100.64.0.0/10; do iptables -A OUTPUT -d \$net -j REJECT; done
# The VM sees the real source address of a forwarded connection. That is the host's Docker bridge (172.17.0.1), which a
# VM that installs Docker takes for itself, and SSH would stop answering: show it an address nothing in the VM owns.
iptables -t nat -A INPUT -p tcp --dport 2222 -j SNAT --to-source 198.18.0.1
cd /vm
test -f disk.qcow2 || qemu-img create -q -f qcow2 -b /base/$IMAGE_NAME -F qcow2 disk.qcow2 ${disk}G
genisoimage -quiet -output seed.iso -volid cidata -joliet -rock user-data meta-data
exec qemu-system-x86_64 -enable-kvm -cpu host -smp $cpus -m $ram -display none \\
  -drive file=disk.qcow2,if=virtio,discard=unmap -drive file=seed.iso,if=virtio,format=raw,readonly=on \\
  -netdev user,id=n0,hostfwd=tcp:0.0.0.0:2222-:22 -device virtio-net-pci,netdev=n0 $link \\
  -serial file:console.log
EOF
  host "docker run -d --name installvm-$name --device /dev/kvm --cap-add NET_ADMIN --cpus $cpus \
    -p 127.0.0.1::2222 -v \$HOME/$dir:/vm -v \$HOME/$REMOTE_DIR/base:/base:ro $QEMU_IMAGE sh /vm/run.sh" >/dev/null
  rm -f "${TEST_KEY}.known_$name"
  local i
  for i in $(seq 1 60); do
    if vm_ssh "$name" 'cloud-init status --wait >/dev/null' 2>/dev/null; then
      if [ -n "$mac" ]; then
        printf '[Match]\nMACAddress=%s\n\n[Network]\nAddress=%s\nLinkLocalAddressing=no\n' "$mac" "$LINK_IP" |
          vm_ssh "$name" 'sudo tee /etc/systemd/network/05-link.network >/dev/null && sudo systemctl restart systemd-networkd'
      fi
      echo "ready: TEST_HOST=$TEST_HOST TEST_KEY=$TEST_KEY $0 ssh $name"
      return 0
    fi
    sleep 5
  done
  echo "VM $name did not become ready; see $dir/console.log and 'docker logs installvm-$name' on the test host" >&2
  return 1
}

destroy() {
  local name=${1:-}; valid_name "$name"
  host "docker rm -f installvm-$name >/dev/null 2>&1 || true
        docker run --rm -v \$HOME/$REMOTE_DIR/vms:/vms $QEMU_IMAGE rm -rf /vms/$name"
  rm -f "${TEST_KEY}.known_$name"
  echo "destroyed: $name"
}

case "${1:-}" in
  setup) setup ;;
  create) shift; create "$@" ;;
  ssh) shift; valid_name "${1:-}"; vm_ssh "$@" ;;
  list) host "docker ps -a --filter name=installvm- --format '{{.Names}} {{.Status}}'" ;;
  destroy) shift; destroy "$@" ;;
  purge)
    for n in $(host "docker ps -a --filter name=installvm- --format '{{.Names}}'"); do destroy "${n#installvm-}"; done
    host "docker run --rm -v \$HOME/$REMOTE_DIR:/w $QEMU_IMAGE sh -c 'rm -rf /w/base /w/vms /w/build' && rmdir $REMOTE_DIR && docker rmi $QEMU_IMAGE >/dev/null"
    echo "test host cleaned" ;;
  *) sed -n 2,13p "$0"; exit 2 ;;
esac
