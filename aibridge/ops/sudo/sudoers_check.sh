#!/bin/bash
# sudoers_check.sh: proves the two sudoers templates allow exactly what they should, in a throwaway Debian 13 container
# (the hosts' sudo 1.9.16), with `visudo -c` and `sudo -l -U USER COMMAND` for every allowed and every refused call.
# Needs docker and network for `apt-get install sudo` inside the container. Changes nothing on this machine or any host.
#   aibridge/ops/sudo/sudoers_check.sh [IMAGE]      (default debian:13)
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
IMG=${1:-debian:13}
docker run --rm -i --network bridge \
  -v "$HERE/sudoers.docker-host:/t/docker-host:ro" -v "$HERE/../../../gpu-host/sudo/sudoers.gpu-host:/t/gpu-host:ro" \
  "$IMG" bash -s <<'IN'
set -u
apt-get update -qq >/dev/null 2>&1 && apt-get install -y -qq sudo >/dev/null 2>&1 || { echo "FAIL could not install sudo"; exit 1; }
useradd -m aibridge; useradd -m gpuop; useradd -m other
for c in /usr/bin/systemctl /usr/bin/nvidia-smi /usr/local/sbin/aibridge-readstack /usr/local/sbin/aibridge-fw-pinhole /usr/local/sbin/gpu-host-sleep-mark \
         /usr/local/sbin/bridgeai-place-token /usr/local/sbin/bridgeai-place /usr/sbin/iptables /usr/sbin/nft; do
  [ -e "$c" ] || { printf '#!/bin/sh\nexit 0\n' > "$c"; chmod 755 "$c"; }
done
install -m 0440 /t/docker-host /etc/sudoers.d/90-aibridge
sed 's/^User_Alias GPU_ACCOUNT = CHANGE_ME$/User_Alias GPU_ACCOUNT = gpuop/' /t/gpu-host > /etc/sudoers.d/90-gpu-host; chmod 0440 /etc/sudoers.d/90-gpu-host
visudo -c >/dev/null && echo "ok   visudo -c: both files parse" || { visudo -c; echo "FAIL visudo"; exit 1; }
bad=0
can()  { if sudo -n -l -U "$1" "${@:2}" >/dev/null 2>&1; then echo "ok   $1 may: ${*:2}"; else echo "FAIL $1 should be allowed: ${*:2}"; bad=$((bad+1)); fi; }
cant() { if sudo -n -l -U "$1" "${@:2}" >/dev/null 2>&1; then echo "FAIL $1 must NOT: ${*:2}"; bad=$((bad+1)); else echo "ok   $1 may not: ${*:2}"; fi; }
A=aibridge
can  $A /usr/bin/systemctl restart docker-user-fw.service
cant $A /usr/bin/systemctl restart docker-user-fw.service extra
cant $A /usr/bin/systemctl stop docker-user-fw.service
cant $A /usr/bin/systemctl restart sshd
can  $A /usr/bin/nvidia-smi -pl 130
can  $A /usr/bin/nvidia-smi -pl 95
cant $A /usr/bin/nvidia-smi -pl 1300
cant $A /usr/bin/nvidia-smi -pl 130 -i 0
cant $A /usr/bin/nvidia-smi -pm 1
cant $A /usr/bin/nvidia-smi
can  $A /usr/local/sbin/aibridge-readstack st1 persist/state.db --tables
can  $A /usr/local/sbin/aibridge-readstack --list
can  $A /usr/local/sbin/aibridge-fw-pinhole list
can  $A /usr/local/sbin/aibridge-fw-pinhole check
cant $A /usr/local/sbin/aibridge-fw-pinhole add-guest 172.28.1.0/24 192.168.0.2 22 x
cant $A /usr/local/sbin/aibridge-fw-pinhole list extra
can  $A /usr/sbin/iptables -S
can  $A /usr/sbin/iptables -S DOCKER-USER
can  $A /usr/sbin/iptables -L DOCKER-USER -v -n -x
cant $A /usr/sbin/iptables --modprobe=/tmp/x -S
cant $A /usr/sbin/iptables -F
cant $A /usr/sbin/iptables -S DOCKER-USER --modprobe=/tmp/x
can  $A /usr/sbin/nft list ruleset
cant $A /usr/sbin/nft flush ruleset
cant $A /usr/sbin/nft -f /tmp/x
cant $A /usr/bin/true
cant $A /usr/bin/python3 -
cant $A /usr/bin/bash
cant $A /usr/bin/cat /etc/shadow
cant $A /usr/bin/journalctl
cant $A /usr/local/sbin/gpu-host-sleep-mark off
G=gpuop
can  $G /usr/bin/nvidia-smi -pl 130
can  $G /usr/bin/nvidia-smi -pl 200 -i 1
cant $G /usr/bin/nvidia-smi -pl 200 -i 10
cant $G /usr/bin/nvidia-smi -pl 200 -i 1 -pm 0
can  $G /usr/bin/systemctl suspend
can  $G /usr/bin/systemctl poweroff
cant $G /usr/bin/systemctl reboot
cant $G /usr/bin/systemctl suspend now
can  $G /usr/local/sbin/gpu-host-sleep-mark off
can  $G /usr/local/sbin/gpu-host-sleep-mark 3 build-places
can  $G /usr/local/sbin/gpu-host-sleep-mark 24
cant $G /usr/local/sbin/gpu-host-sleep-mark 25
cant $G /usr/local/sbin/gpu-host-sleep-mark 3 two words
cant $G '/usr/local/sbin/gpu-host-sleep-mark' '3' 'x;id'
can  $G /usr/local/sbin/bridgeai-place-token pl1
cant $G /usr/local/sbin/bridgeai-place-token ../etc
cant $G /usr/local/sbin/bridgeai-place-token a b
cant $G /usr/local/sbin/bridgeai-place start pl1
cant $G /usr/local/sbin/bridgeai-place recreate pl1
can  $G /usr/sbin/nft list ruleset
can  $G /usr/sbin/nft list table inet bridgeai_places
cant $G /usr/sbin/nft list table inet bridgeai_places extra
cant $G /usr/bin/true
cant $G /usr/bin/python3 -
cant $G /usr/local/sbin/aibridge-readstack st1 persist/state.db --tables
cant other /usr/bin/nvidia-smi -pl 130
echo; [ $bad = 0 ] && echo "all ok" || { echo "$bad failed"; exit 1; }
IN
