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
useradd -m aibridge; useradd -m gpuop; useradd -m other; useradd -m -G sudo oper
for c in /usr/bin/systemctl /usr/bin/nvidia-smi /usr/bin/journalctl /usr/local/sbin/aibridge-pinhole /usr/local/sbin/gpu-host-sleep-mark \
         /usr/local/sbin/gpu_host_sleep.sh /usr/local/sbin/bridgeai-place-token /usr/local/sbin/bridgeai-place /usr/sbin/iptables /usr/sbin/nft \
         /usr/sbin/rtcwake; do
  [ -e "$c" ] || { printf '#!/bin/sh\nexit 0\n' > "$c"; chmod 755 "$c"; }
done
install -m 0440 /t/docker-host /etc/sudoers.d/91-aibridge-min
sed 's/^User_Alias GPU_ACCOUNT = CHANGE_ME$/User_Alias GPU_ACCOUNT = gpuop/' /t/gpu-host > /etc/sudoers.d/91-gpu-host-min; chmod 0440 /etc/sudoers.d/91-gpu-host-min
visudo -c >/dev/null && echo "ok   visudo -c: both files parse" || { visudo -c; echo "FAIL visudo"; exit 1; }
bad=0
can()  { if sudo -n -l -U "$1" "${@:2}" >/dev/null 2>&1; then echo "ok   $1 may: ${*:2}"; else echo "FAIL $1 should be allowed: ${*:2}"; bad=$((bad+1)); fi; }
cant() { if sudo -n -l -U "$1" "${@:2}" >/dev/null 2>&1; then echo "FAIL $1 must NOT: ${*:2}"; bad=$((bad+1)); else echo "ok   $1 may not: ${*:2}"; fi; }
A=aibridge
# allowed: exactly what ops/after_batch.py, ops/ingress_check.py and ops/provision_stack.sh run
can  $A /usr/sbin/nft list ruleset
can  $A /usr/local/sbin/aibridge-pinhole list
can  $A /usr/bin/systemctl restart docker-user-fw.service
can  $A /usr/bin/systemctl reset-failed docker-user-fw.service
cant $A /usr/sbin/nft list ruleset extra
cant $A /usr/sbin/nft flush ruleset
cant $A /usr/sbin/nft -f /tmp/x
cant $A /usr/sbin/nft list table inet bridgeai_places
cant $A /usr/local/sbin/aibridge-pinhole
cant $A /usr/local/sbin/aibridge-pinhole list extra
cant $A /usr/local/sbin/aibridge-pinhole add 172.28.1.0/24 192.168.0.2 22 x
cant $A /usr/local/sbin/aibridge-pinhole del 172.28.1.0/24 192.168.0.2 22
cant $A /usr/bin/systemctl restart docker-user-fw.service extra
cant $A /usr/bin/systemctl stop docker-user-fw.service
cant $A /usr/bin/systemctl restart ssh
cant $A /usr/bin/systemctl suspend
cant $A /usr/bin/journalctl -u docker-user-fw.service --no-pager -n 100
cant $A /usr/bin/journalctl
cant $A /usr/sbin/iptables -S
cant $A /usr/sbin/iptables --modprobe=/tmp/x -S
cant $A /usr/bin/nvidia-smi -pl 130
cant $A /usr/bin/true
cant $A /usr/bin/python3 -
cant $A /usr/bin/bash
cant $A /usr/bin/cat /etc/shadow
cant $A /usr/bin/tee /etc/default/aibridge-fw
cant $A /usr/local/sbin/gpu-host-sleep-mark off
G=gpuop
# allowed: exactly what gate.py, host_control.py (and the reservation agent), build-places.sh and after_batch.py --place run
can  $G /usr/bin/nvidia-smi -pl 130
can  $G /usr/bin/nvidia-smi -pl 95
can  $G /usr/bin/nvidia-smi -pl 200 -i 1
cant $G /usr/bin/nvidia-smi -pl 1300
cant $G /usr/bin/nvidia-smi -pl 200 -i 10
cant $G /usr/bin/nvidia-smi -pl 200 -i 1 -pm 0
cant $G /usr/bin/nvidia-smi -pl 130 -f /etc/x
cant $G /usr/bin/nvidia-smi -pm 1
cant $G /usr/bin/nvidia-smi
can  $G /usr/bin/systemctl suspend
can  $G /usr/bin/systemctl poweroff
can  $G systemctl suspend
cant $G /usr/bin/systemctl reboot
cant $G /usr/bin/systemctl suspend now
cant $G /usr/bin/systemctl restart bridgeai-places-net
can  $G /usr/local/sbin/gpu-host-sleep-mark 3 build-places
can  $G /usr/local/sbin/gpu-host-sleep-mark off
cant $G /usr/local/sbin/gpu-host-sleep-mark 24
cant $G /usr/local/sbin/gpu-host-sleep-mark 3 other
cant $G /usr/local/sbin/gpu-host-sleep-mark 3 build-places extra
cant $G '/usr/local/sbin/gpu-host-sleep-mark' '3' 'x;id'
can  $G /usr/local/sbin/bridgeai-place-token pl1
can  $G /usr/local/sbin/bridgeai-place-token abcdefghijkl
cant $G /usr/local/sbin/bridgeai-place-token abcdefghijklm
cant $G /usr/local/sbin/bridgeai-place-token ../etc
cant $G /usr/local/sbin/bridgeai-place-token @containerd
cant $G /usr/local/sbin/bridgeai-place-token a b
cant $G /usr/local/sbin/bridgeai-place start pl1
cant $G /usr/local/sbin/bridgeai-place recreate pl1
cant $G /usr/local/sbin/bridgeai-place gate-token pl1
cant $G /usr/sbin/nft list ruleset
cant $G /usr/bin/cat /srv/bridgeai/places/pl1/.gate.token
cant $G /usr/bin/journalctl -t systemd-sleep
cant $G /usr/local/sbin/gpu_host_sleep.sh --now
cant $G /usr/bin/true
cant $G /usr/bin/python3 -
cant $G /usr/sbin/rtcwake -m no -s 150
cant $A /usr/local/sbin/bridgeai-place-token pl1
cant other /usr/bin/nvidia-smi -pl 130
# the operator's account after the change: the sudo group only, every rule behind the password
if sudo -n -l -U oper 2>/dev/null | grep -q NOPASSWD; then echo "FAIL oper has a NOPASSWD rule"; bad=$((bad+1)); else echo "ok   oper: sudo group only, no NOPASSWD rule"; fi
sudo -n -l -U oper /usr/bin/true >/dev/null 2>&1 && echo "ok   oper may (with the password): /usr/bin/true" || { echo "FAIL oper lost sudo"; bad=$((bad+1)); }
echo; [ $bad = 0 ] && echo "all ok" || { echo "$bad failed"; exit 1; }
IN
