#!/usr/bin/env python3
"""Offline checks of role_gpu.sh (the GPU host of the unattended installer): a fake system root and fake commands in a temp
folder, the role's own functions sourced into bash. No root, no docker, no network beyond a fake gate on 127.0.0.1.
Run: python3 -I role_gpu_selftest.py"""
import getpass, json, os, shutil, stat, subprocess, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
FAIL = []
USER = getpass.getuser() if getpass.getuser() != "root" else "nobody"


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {str(detail)[-700:]}"))
    if not ok:
        FAIL.append(name)


tmp = tempfile.mkdtemp(prefix="role-gpu-")
FAKES = os.path.join(tmp, "bin")
os.makedirs(FAKES)


def put(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    os.chmod(path, mode)
    return path


def fake(name, body):
    put(os.path.join(FAKES, name), '#!/bin/sh\nprintf "%s %s\\n" ' + name + ' "$*" >> "$W/calls"\n' + body + "\n", 0o755)


# The whole PATH of a case is the fakes plus links to ordinary tools: a system command without a fake is "not found", it can
# never be the real one (these selftests also run on people's machines).
PLAIN = os.path.join(tmp, "plain")
os.makedirs(PLAIN)
for tool in ("awk basename bash cat chmod cmp cp cut date dirname env find flock grep head id install ln ls mkdir mktemp mv od "
             "python3 readlink rm sed seq sha256sum sleep sort stat tail tar tee touch tr uname wc xargs").split():
    if shutil.which(tool) and tool != "uname":
        os.symlink(shutil.which(tool), os.path.join(PLAIN, tool))
for tool in ("systemd-run journalctl ss iptables iptables-restore nft apt useradd usermod groupadd su reboot shutdown "
             "timedatectl mount sysctl").split():
    put(os.path.join(FAKES, tool), '#!/bin/sh\nprintf "%s %s\\n" ' + tool + ' "$*" >> "$W/calls"\n[ -e "$W/b.' + tool
        + '" ] && . "$W/b.' + tool + '"\nexit 0\n', 0o755)

# every fake reads its answer from a file of the world ($W), so one case changes one thing
fake("uname", 'cat "$W/uname" 2>/dev/null || echo 6.12.1+deb13-amd64')
fake("dpkg", 'case "$1" in --configure) exit 0;; *) echo amd64;; esac')
fake("dpkg-query", 'for p; do :; done; if [ -e "$W/status.$p" ]; then case "$*" in *db:Status*) cat "$W/status.$p";; '
     '*) printf "install ok %s" "$(cat "$W/status.$p")";; esac; exit 0; fi; grep -qx "$p" "$W/pkgs" 2>/dev/null && '
     '{ case "$*" in *db:Status*) printf installed;; *) printf "install ok installed";; esac; exit 0; }; exit 1')
fake("apt-get", "exit 0")
fake("apt-cache", 'echo "  Candidate: 1.0"')
fake("nvidia-smi", '[ -e "$W/smi" ] || exit 9; case "$*" in *driver_version*) cat "$W/smi";; *name*) echo "NVIDIA GeForce RTX 3060 Ti";; esac')
fake("modinfo", '[ -e "$W/module" ] || exit 1')
fake("modprobe", "exit 1")
# free disk is a knob too (KB, 100 GB unless a case says otherwise): the answer must not depend on the disk this test runs on
fake("df", 'printf "Filesystem 1024-blocks Used Available Capacity Mounted\\nfake 1 1 %s 1%% /\\n" "$(cat "$W/df" 2>/dev/null || echo 104857600)"')
fake("docker", 'case "$1 $2" in "info --format") echo /var/lib/docker;; "image inspect") exit 1;; "ps -q") :;; '
     '"images -q") cat "$W/images" 2>/dev/null;; "volume ls") :;; *) exit 1;; esac')
fake("systemctl", '[ -e "$W/systemd" ] || exit 1; case "$*" in "is-active --quiet aibridge-"*) [ ! -e "$W/disarmed" ];; '
     '"stop aibridge-"*) : > "$W/disarmed";; "is-"*) exit 1;; esac')
fake("loginctl", "exit 1")
fake("udevadm", "exit 0")
fake("sudo", "exit 0")
fake("visudo", "exit 0")
fake("update-grub", "exit 0")
fake("ethtool", 'case "$1" in -s) echo g > "$W/wol";; *) printf "  Supports Wake-on: %s\\n  Wake-on: %s\\n" "$(cat "$W/wolsup" 2>/dev/null || echo d)" "$(cat "$W/wol" 2>/dev/null || echo d)";; esac')
fake("ip", 'case "$*" in "-j -4 route"*) echo "[]";; *route*) cat "$W/route" 2>/dev/null || echo "default via 192.0.2.1 dev eth0";; '
     '*"-o addr"*) echo "2: eth0    inet 192.168.7.5/24 brd 192.168.7.255 scope global eth0";; link*) exit 1;; *) cat "$W/addr";; esac')
fake("getent", 'case "$1" in passwd) cat "$W/passwd" 2>/dev/null || echo "$2:x:$(id -u):$(id -g)::$W/home:/bin/bash";; '
     'group) echo "$2:x:999:";; esac')
fake("runuser", 'while [ "$1" != -- ]; do shift; done; shift; exec "$@"')
fake("curl", 'case "$*" in *gpgkey*) while [ "$1" != -o ]; do shift; done; echo key > "$2";; *) exit 7;; esac')
fake("gpg", 'if [ -e "$W/colons" ]; then cat "$W/colons"; else printf "pub::::::::::\\nfpr:::::::::%s:\\n" "$(cat "$W/fpr")"; fi')


class World:
    """A fake machine: $W/root is GPU_ROOT, $W/home the service account's home, $W/calls what was run."""
    n = 0

    def __init__(self):
        World.n += 1
        self.w = os.path.join(tmp, f"w{World.n}")
        self.root = os.path.join(self.w, "root")
        self.home = os.path.join(self.w, "home")
        for d in (self.root + "/run/systemd/system", self.home, self.w + "/state"):
            os.makedirs(d, exist_ok=True)
        put(self.root + "/etc/os-release", 'ID=debian\nVERSION_ID="13"\n')
        put(self.root + "/proc/sys/kernel/random/boot_id", "boot-1\n")
        put(self.w + "/addr", json.dumps([{"addr_info": [{"local": "192.168.7.5"}]}]))
        put(self.w + "/calls", "")

    def knob(self, name, value):
        put(os.path.join(self.w, name), value)

    def card(self, cls="0x030000", vendor="0x10de"):
        put(self.root + "/sys/bus/pci/devices/0000:01:00.0/vendor", vendor + "\n")
        put(self.root + "/sys/bus/pci/devices/0000:01:00.0/class", cls + "\n")

    def calls(self):
        return open(self.w + "/calls").read()

    def read(self, rel):
        try:
            return open(os.path.join(self.w, rel)).read()
        except OSError:
            return ""

    def sh(self, body, answers=None, dry=0, raw=False, fakes=None):
        a = {"ROLE": "gpu", "GPU_USER": USER}
        a.update(answers or {})
        text = "".join(f"{k}={v}\n" for k, v in a.items() if v is not None)
        put(self.w + "/answers", text, 0o600)
        script = f'''set -Eeuo pipefail
export PATH="{fakes or FAKES}:{PLAIN}" W="{self.w}" GPU_ROOT="{self.root}" STATE_DIR="{self.w}/state" LOG_FILE="{self.w}/log"
DRY_RUN={dry}; REPO_ROOT="{REPO}"; INSTALL_DIR="{HERE}"
: > "$LOG_FILE"
. "{HERE}/lib.sh"
. "{HERE}/role_gpu.sh"
trap on_error ERR
answers_load "{self.w}/answers"
''' + ("" if raw else "gpu_answers\nGPU_CARD=0; GPU_WOL_ARMED=0\n") + body
        r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=120,
                           env={"PATH": PLAIN, "HOME": self.home, "LANG": "C.UTF-8"})
        return r.returncode, r.stdout + r.stderr


# ------------------------------------------------------------------------------------------------------------ answers
w = World()
rc, out = w.sh("gpu_answers", {"GPU_PASSWORD": "x"}, raw=True)
check("an unknown key is refused and named", rc == 1 and "GPU_PASSWORD" in out, out)
rc, out = w.sh("gpu_answers", {"GPU_USER": None}, raw=True)
check("a missing required key is refused and named", rc == 1 and "missing required key" in out and "GPU_USER" in out, out)
for key, val in (("GPU_USER", "root"), ("GPU_USER", "a;b"), ("SLEEP_MODE", "yes"), ("ALLOW_NO_GPU", "1"), ("BIND_ADDR", "lan"),
                 ("DOCKER_DNS", "1.1.1.1,x"), ("WAKE_OFF", "$(id)")):
    rc, out = w.sh("gpu_answers", {key: val}, raw=True)
    check(f"bad value refused and the key named: {key}={val}", rc == 1 and key in out, out)
rc, out = w.sh("gpu_answers", {"GATE_TOKEN": "bad token with spaces 123"}, raw=True)
check("a bad token is refused without printing it", rc == 1 and "GATE_TOKEN" in out and "bad token with spaces" not in out, out)
rc, out = w.sh('say "the token is $(ans GATE_TOKEN)"', {"GATE_TOKEN": "test-token-0123456789"})
check("a token from the answers is redacted in output and log",
      rc == 0 and "test-token" not in out and "test-token" not in w.read("log") and "<redacted>" in out, out)

p = put(os.path.join(tmp, "open-answers"), "ROLE=gpu\nGPU_USER=someone\n", 0o644)
r = subprocess.run(["bash", os.path.join(HERE, "install.sh"), "--answers", p, "--dry-run"], capture_output=True, text=True, timeout=60,
                   env={"PATH": PLAIN, "AIBRIDGE_TEST_PATH": PLAIN})
check("install.sh refuses an answers file that others can read", r.returncode == 1 and "0600" in r.stdout + r.stderr, r.stdout + r.stderr)

# ------------------------------------------------------------------------------------------------- preflight and the card
w = World()
rc, out = w.sh("gpu_preflight")
check("no card and no ALLOW_NO_GPU: stops with 'no NVIDIA card found' before installing anything",
      rc == 1 and "no NVIDIA card found" in out and "apt-get" not in w.calls(), out + w.calls())
rc, out = w.sh('gpu_preflight; echo "CARD=$GPU_CARD"', {"ALLOW_NO_GPU": "yes"})
check("ALLOW_NO_GPU=yes goes on and says the card steps are skipped", rc == 0 and "CARD=0" in out and "no NVIDIA card found" in out, out)
w = World(); w.card()
rc, out = w.sh('gpu_preflight; echo "CARD=$GPU_CARD"')
check("an NVIDIA display controller on the PCI bus is a card", rc == 0 and "CARD=1" in out, out)
w = World(); w.card()
w.knob("df", str(10 * 1048576))
rc, out = w.sh("gpu_preflight")
check("too little free disk for Docker data stops with the number", rc == 1 and "only 10 GB free" in out, out)
w = World(); w.card(cls="0x040300")
rc, out = w.sh("gpu_preflight")
check("the card's audio function alone is not a card", rc == 1 and "no NVIDIA card found" in out, out)
w = World(); w.card()
put(w.root + "/sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c", "\x06\x00\x00\x00\x01")
rc, out = w.sh("gpu_preflight")
check("Secure Boot with a card and no working driver stops with the reason", rc == 1 and "Secure Boot" in out, out)

w = World(); w.card()
w.knob("state/gpu/driver.boot", "boot-1")
rc, out = w.sh('GPU_CARD=1; gpu_card_step; echo "REBOOT=${#GPU_REBOOT[@]}"')
check("driver installed in this boot and the card silent: a reboot is asked, not a failure", rc == 0 and "REBOOT=1" in out, out)
w.knob("state/gpu/driver.boot", "boot-0")
rc, out = w.sh("GPU_CARD=1; gpu_card_step")
check("rebooted and the card still silent: failure", rc == 1 and "does not answer" in out, out)
w.knob("smi", "535.1\n")
rc, out = w.sh("GPU_CARD=1; gpu_card_step")
check("a driver older than the stt image needs is refused", rc == 1 and "older than 550" in out, out)

# ------------------------------------------------------------------------------------------------------------- kernel
w = World()
w.knob("uname", "6.12.9+deb13-cloud-amd64\n")
for k in ("6.12.9+deb13-cloud-amd64", "6.12.9+deb13-amd64", "6.12.10+deb13-amd64", "6.12.10+deb13-cloud-amd64"):
    put(f"{w.root}/boot/vmlinuz-{k}", "")
put(w.root + "/lib/modules/6.12.10+deb13-amd64/build/Makefile", "")
w.knob("pkgs", "linux-headers-amd64\n")
put(w.root + "/boot/grub/grub.cfg", " linux /boot/vmlinuz-6.12.10+deb13-cloud-amd64 root=x\n")
rc, out = w.sh('gpu_target_kernel; gpu_kernel_check || echo "NO: $WHY"')
check("on a cloud kernel the driver targets the newest generic one", "6.12.10+deb13-amd64" in out, out)
check("kernel step is not done while GRUB still boots the cloud kernel", "NO: GRUB" in out, out)
rc, out = w.sh('gpu_kernel_apply; sed "s|/boot/|$GPU_ROOT/boot/|" "$GPU_ROOT/etc/default/grub.d/zz-bridgeai-kernel.cfg" > "$W/k.sh"; . "$W/k.sh"; echo "TOP=$GRUB_TOP_LEVEL"')
check("the GRUB setting picks the newest generic kernel over a cloud one", "TOP=" + w.root + "/boot/vmlinuz-6.12.10+deb13-amd64" in out, out)
put(w.root + "/boot/grub/grub.cfg", " linux /boot/vmlinuz-6.12.10+deb13-amd64 root=x\n linux /boot/vmlinuz-6.12.10+deb13-cloud-amd64\n")
rc, out = w.sh('gpu_kernel_check && echo DONE')
check("kernel step is done once the generic kernel is the default entry", "DONE" in out, out)

w = World(); w.card()
w.knob("uname", "6.12.9+deb13-cloud-amd64\n")
put(w.root + "/boot/vmlinuz-6.12.9+deb13-amd64", "")
rc, out = w.sh('GPU_CARD=1; gpu_card_step; echo "REBOOT=${#GPU_REBOOT[@]}"')
check("a card silent while another kernel has to boot: a reboot is asked, not a failure", rc == 0 and "REBOOT=1" in out, out)
w = World()
for k in ("6.12.9+deb13-amd64", "6.12.10+deb13-amd64"):
    put(f"{w.root}/boot/vmlinuz-{k}", "")
w.knob("uname", "6.12.9+deb13-amd64\n")
put(w.root + "/lib/modules/6.12.10+deb13-amd64/build/Makefile", "")
rc, out = w.sh("gpu_target_kernel")
check("headers only for a newer installed kernel: that one is the target", out.strip() == "6.12.10+deb13-amd64", out)
put(w.root + "/lib/modules/6.12.9+deb13-amd64/build/Makefile", "")
rc, out = w.sh("gpu_target_kernel")
check("headers for the running kernel: it stays the target", out.strip() == "6.12.9+deb13-amd64", out)

# -------------------------------------------------------------------------------------------------------------- sleep
def sleep_conf(world, answers=None):
    return world.sh('GPU_HOST_ENV="$W/home/bridgeai/gpu-host/host.env"; GPU_ADDR=127.0.0.1; gpu_sleep_write_conf; gpu_sleep_mode', answers)


w = World()
rc, out = sleep_conf(w)
conf = w.read("root/etc/default/gpu-host-sleep")
check("sleep: without SLEEP_MODE a new machine only observes (MODE=trial)", rc == 0 and "\nMODE=trial\n" in conf and "MODE=active\n" not in conf.replace("# ", ""), out + conf)
check("sleep: the board-specific wake sources of the repository default are not applied", '\nWAKE_OFF=""\n' in conf, conf)
check("sleep: HOST_ENV and GATE_URL point at this install",
      f"\nHOST_ENV={w.w}/home/bridgeai/gpu-host/host.env\n" in conf and "\nGATE_URL=http://127.0.0.1:8700/state\n" in conf, conf)
rc, out = sleep_conf(w, {"SLEEP_MODE": "active"})
check("sleep: active only with the explicit value", "\nMODE=active\n" in w.read("root/etc/default/gpu-host-sleep"), out)
rc, out = sleep_conf(w)
check("sleep: a later run without the key keeps the mode the machine has", "\nMODE=active\n" in w.read("root/etc/default/gpu-host-sleep"), out)
w = World()
rc, out = w.sh("gpu_sleep_step", {"SLEEP_MODE": "active"})
check("sleep: active is refused without an armed wake-on-LAN", rc == 1 and "wake-on-LAN" in out and not w.read("root/etc/default/gpu-host-sleep"), out)

# ------------------------------------------------------------------------------------------------------- wake-on-LAN
w = World()
rc, out = w.sh('gpu_wol_step; echo "ARMED=$GPU_WOL_ARMED"')
check("WoL: a card without magic-packet support is skipped, not failed", rc == 0 and "ARMED=0" in out and "skipped" in out, out)
w.knob("wolsup", "pumbg")
put(w.root + "/sys/class/net/eth0/address", "02:00:00:aa:bb:01\n")
os.makedirs(w.root + "/etc/udev/rules.d")
rc, out = w.sh('gpu_wol_step; echo "ARMED=$GPU_WOL_ARMED"')
rule = w.read("root/etc/udev/rules.d/90-bridgeai-wol.rules")
check("WoL: armed by MAC with the repository's udev rule", rc == 0 and "ARMED=1" in out and 'ATTR{address}=="02:00:00:aa:bb:01"' in rule, out + rule)
rc, out = w.sh("gpu_wol_step")
check("WoL: the second run finds it done", "already done" in out, out)

# ----------------------------------------------------------------------------------------------------- bind and host.env
for addrs in (["192.168.7.5"], ["100.64.3.4"], ["192.168.7.5", "8.8.8.8"]):
    w = World()
    w.knob("addr", json.dumps([{"addr_info": [{"local": a}]} for a in addrs]))
    put(w.home + "/bridgeai/gpu-host/host.env", "GPU_BIND_ADDR=0.0.0.0\n", 0o600)
    rc, out = w.sh('GPU_HOST_ENV="$W/home/bridgeai/gpu-host/host.env"; gpu_bind_wanted')
    check(f"listen address without BIND_ADDR with {addrs}: loopback, also over an older value", out.strip() == "127.0.0.1", out)
w = World()
rc, out = w.sh('gpu_bind_wanted', {"BIND_ADDR": "192.168.7.5"})
check("BIND_ADDR names an address of this machine: that one", rc == 0 and out.strip() == "192.168.7.5", out)
rc, out = w.sh("gpu_answers", {"BIND_ADDR": "203.0.113.9"}, raw=True)
check("BIND_ADDR that is not an address of this machine is refused before anything", rc == 1 and "not an address of this machine" in out, out)
w = World()
put(w.home + "/bridgeai/gpu-host/host.env", "GPU_BIND_ADDR=192.168.7.5\n", 0o600)
rc, out = w.sh('GPU_HOST_ENV="$W/home/bridgeai/gpu-host/host.env"; gpu_env_apply; printf "%s\\n" "${SUM_TODO[@]}"')
check("moving off a network address is said, with how to keep it", "move from 192.168.7.5 to 127.0.0.1" in out and "BIND_ADDR=192.168.7.5" in out, out)

ENV = 'GPU_REPO="$W/home/bridgeai"; GPU_HOST_ENV="$GPU_REPO/gpu-host/host.env"; '
w = World()
he = put(w.home + "/bridgeai/gpu-host/host.env", "MODELS_DIR=/srv/models\nLLM=1\n", 0o644)
rc, out = w.sh(ENV + "gpu_env_apply; gpu_env_check && echo DONE")
text = open(he).read()
vals = dict(l.split("=", 1) for l in text.splitlines() if "=" in l)
check("host.env: 0600, tokens made on the machine, other settings kept",
      rc == 0 and "DONE" in out and stat.S_IMODE(os.stat(he).st_mode) == 0o600 and len(vals.get("GATE_TOKEN", "")) >= 32
      and vals.get("GATE_TOKEN") != vals.get("GATE_BENCH_TOKEN") and vals.get("MODELS_DIR") == "/srv/models" and vals.get("LLM") == "1"
      and vals.get("GPU_BIND_ADDR") == "127.0.0.1", out + text)
check("host.env: a generated token is in neither the output nor the log",
      bool(vals.get("GATE_TOKEN")) and vals["GATE_TOKEN"] not in out + w.read("log") + w.calls())
rc, out = w.sh(ENV + "gpu_env_apply")
check("host.env: applying again changes nothing", open(he).read() == text, out)
rc, out = w.sh(ENV + "gpu_env_check || echo NO; gpu_env_apply", {"GATE_TOKEN": "test-token-0123456789"})
check("host.env: the token of the answers file is applied", "NO" in out and "GATE_TOKEN=test-token-0123456789\n" in open(he).read(), out)
check("host.env: that token never appears on a command line", "test-token" not in w.calls() + out, w.calls())

# ---------------------------------------------------------------------------------------------------- code, sudo, docker
w = World()
rc, out = w.sh('GPU_UID=$(id -u); GPU_REPO="$W/home/bridgeai"; GPU_HOME="$W/home"; gpu_code_check || echo NO; gpu_code_apply; gpu_code_check && echo DONE; '
               'gpu_code_files; echo X >> "$GPU_REPO/stt/server.py"; gpu_code_check || echo CHANGED')
check("code: copied, checked, and a changed file is seen", "NO" in out and "DONE" in out and "CHANGED" in out, out)
check("code: host.env and caches are never copied over", "host.env\n" not in out.replace("gpu-host/host.env.example", "") and "__pycache__" not in out, out)
for d in ("gpu-host/gate", "stt"):
    put(f"{w.w}/copy/{d}/a.py", "x\n")
rc, out = w.sh('REPO_ROOT="$W/copy"; gpu_code_files')
check("code: a copy without tts/ and LICENSE (the documented copy command) still lists its files", rc == 0 and out.split() == ["gpu-host/gate/a.py", "stt/a.py"], out)
for rel in ("aibridge/aibridge_lang.py", "aibridge/locales/es/pack.json", "aibridge/other.py"):
    put(f"{w.w}/copy/{rel}", "x\n")
rc, out = w.sh('REPO_ROOT="$W/copy"; gpu_code_files')
check("code: the gate's language packs go along, nothing else of aibridge/",
      rc == 0 and out.split() == ["aibridge/aibridge_lang.py", "aibridge/locales/es/pack.json", "gpu-host/gate/a.py", "stt/a.py"], out)
HASH = ('GPU_REPO="$W/copy"; GPU_HOST_ENV="$W/copy/none"; a=$(gpu_gate_hash); echo y > "$GPU_REPO/aibridge/locales/es/pack.json"; '
        'b=$(gpu_gate_hash); echo y > "$GPU_REPO/aibridge/aibridge_lang.py"; c=$(gpu_gate_hash); echo "$a $b $c"')
rc, out = w.sh(HASH)
check("gate: a changed language pack or language module restarts it", rc == 0 and len(set(out.split())) == 3, out)
w.knob("state/gpu/complete", "installed\n")
CHANGED = 'GPU_UID=$(id -u); GPU_REPO="$W/home/bridgeai"; GPU_HOME="$W/home"; gpu_code_apply && echo COPIED'
rc, out = w.sh(CHANGED)
check("code: a completed install is not overwritten by another copy without UPDATE_CODE=yes",
      rc == 1 and "UPDATE_CODE" in out and w.read("home/bridgeai/stt/server.py").endswith("X\n"), out)
rc, out = w.sh(CHANGED, {"UPDATE_CODE": "yes"})
check("code: UPDATE_CODE=yes replaces it", rc == 0 and "COPIED" in out and not w.read("home/bridgeai/stt/server.py").endswith("X\n"), out)
rc, out = w.sh("gpu_sudoers_text")
check("sudo rule: the repository's file with the account filled in",
      f"User_Alias GPU_ACCOUNT = {USER}\n" in out and "CHANGE_ME\n" not in out and "nvidia-smi" in out, out)
put(w.root + "/etc/docker/daemon.json", '{"log-driver": "journald"}\n')
rc, out = w.sh("gpu_daemon_json check || echo NO; gpu_daemon_json write; gpu_daemon_json check && echo DONE",
               {"DOCKER_DATA_ROOT": "/mnt/d/docker", "DOCKER_DNS": "192.0.2.53"})
d = json.loads(w.read("root/etc/docker/daemon.json") or "{}")
check("daemon.json: data root and DNS merged, other settings kept",
      "NO" in out and "DONE" in out and d == {"log-driver": "journald", "data-root": "/mnt/d/docker", "dns": ["192.0.2.53"]}, out + str(d))
w.knob("fpr", "0000000000000000000000000000000000000000")
rc, out = w.sh("gpu_toolkit_apply")
check("toolkit: a repository key with another fingerprint is refused and nothing is added",
      rc == 1 and "fingerprint" in out and not os.path.exists(w.root + "/etc/apt/sources.list.d/nvidia-container-toolkit.sources")
      and "install -y" not in w.calls(), out)

# ------------------------------------------------------------------------------------------------- the order of the run
FLOW = '''step() { printf 'STEP %s\\n' "$1"; }
gpu_preflight() { GPU_CARD=@CARD@; }
gpu_wol_step() { :; }; gpu_sleep_step() { echo STEP G19; }
gpu_card_step() { @STEP@ }
gpu_load_env() { GPU_BIND=0.0.0.0; GPU_ADDR=127.0.0.1; }
role_main
echo FINISHED'''


def flow(card, card_step):
    return FLOW.replace("@CARD@", str(card)).replace("@STEP@", card_step)


w = World(); w.knob("uname", "6.12.1+deb13-amd64\n")
rc, out = w.sh(flow(0, ":;"))
steps = [l.split()[1] for l in out.splitlines() if l.startswith("STEP ")]
check("rehearsal without a card: every card-free step runs, the job on the card is skipped, exit 0",
      rc == 0 and "FINISHED" in out and {"G12", "G13", "G14", "G15", "G16", "G19"} <= set(steps) and "G17" not in steps
      and "no card found" in out, out)
w = World()
rc, out = w.sh(flow(1, 'gpu_need_reboot "driver";'))
steps = [l.split()[1] for l in out.splitlines() if l.startswith("STEP ")]
check("card waiting for a reboot: exit 3, card steps left for the next run, the rest done",
      rc == 3 and "REBOOT" in out and "FINISHED" not in out and {"G12", "G14", "G16"} <= set(steps) and not {"G13", "G15", "G17"} & set(steps), out)
check("a run that needs a reboot claims no transcription", "transcribed" not in out.split("==== summary ====")[-1], out)


# ------------------------------------------------------------------------------------------- the job through a fake gate
class Gate(BaseHTTPRequestHandler):
    seen, heard = [], "one two three"

    def log_message(self, *a):
        pass

    def reply(self, code, body):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(200, b"ok cuda large-v3-turbo" if self.path == "/healthz" else b"{}")

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        Gate.seen.append((self.path.split("?")[0], self.headers.get("Authorization")))
        if self.path == "/wake":
            self.reply(202, b'{"lease": "L1"}')
        elif self.path.startswith("/transcribe"):
            self.reply(200, json.dumps({"text": Gate.heard, "device": "cuda"}).encode())
        else:
            self.reply(200, b"{}")


srv = ThreadingHTTPServer(("127.0.0.1", 0), Gate)
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]
w = World()
put(w.home + "/bridgeai/gpu-host/host.env", f"GATE_TOKEN=test-token-0123456789\nGATE_PORT={port}\nGATE_PORT_STT={port}\n", 0o600)
put(w.w + "/t.wav", "RIFF")
JOB = ENV + 'GPU_ADDR=127.0.0.1; gpu_gate_py job "$W/t.wav"'
rc, out = w.sh(JOB)
paths = [p for p, _ in Gate.seen]
check("job: wake, transcribe, release, with the token on the gate calls only",
      rc == 0 and paths == ["/wake", "/transcribe", "/release"] and Gate.seen[0][1] == "Bearer test-token-0123456789"
      and Gate.seen[1][1] is None, out + str(Gate.seen))
Gate.seen, Gate.heard = [], ""
rc, out = w.sh(JOB + " || echo FAILED")
check("job: an empty transcription is a failure, and the lease is still released",
      "FAILED" in out and [p for p, _ in Gate.seen][-1] == "/release", out)
srv.shutdown()


# ----------------------------------------------------------------------------------------- cases for the second review
w = World()
w.knob("passwd", "www-data:x:33:33:www-data:/var/www:/usr/sbin/nologin\n")
rc, out = w.sh("gpu_answers", {"GPU_USER": "www-data"}, raw=True, dry=1)
check("a system account is refused as GPU_USER", rc == 1 and "system account" in out and "usermod" not in w.calls(), out)

w = World()
rc, out = w.sh("gpu_daemon_json write; cat \"$GPU_ROOT/etc/docker/daemon.json\"", {"DOCKER_DNS": "192.0.2.1, 192.0.2.54,"})
check("DOCKER_DNS with spaces is written without them", rc == 0 and json.loads(out)["dns"] == ["192.0.2.1", "192.0.2.54"], out)

w = World()
put(w.w + "/evil/json.py", "import os\nopen(os.environ['W'] + '/pwned', 'w').write('x')\n")
rc, out = w.sh('cd "$W/evil"; gpu_daemon_json check || true')
check("python run as root loads nothing from the current folder", not os.path.exists(w.w + "/pwned"), out)

# sleep: the mode is what the sleep script would read
w = World()
put(w.root + "/etc/default/gpu-host-sleep", "MODE='active'   # by hand\n")
rc, out = w.sh("gpu_sleep_mode")
check("MODE quoted by hand is read as the sleep script reads it", out.strip() == "active", out)
rc, out = w.sh("gpu_sleep_step")
check("so an active machine that cannot wake is refused, not called 'observing'", rc == 1 and "wake-on-LAN" in out, out)
put(w.root + "/etc/default/gpu-host-sleep", "MODE=Active\n")
rc, out = w.sh("gpu_sleep_precheck")
check("an unknown MODE in the file stops the run", rc == 1 and "'Active'" in out, out)
w = World(); w.card()
rc, out = w.sh("gpu_preflight", {"SLEEP_MODE": "active"})
check("SLEEP_MODE=active on a card without wake-on-LAN is refused at the start, nothing installed",
      rc == 1 and "wake by magic packet" in out and "apt-get" not in w.calls(), out)
rc, out = w.sh("gpu_preflight", {"SLEEP_MODE": "active"}, dry=1)
check("and a dry run says so too", rc == 1 and "wake by magic packet" in out, out)
w = World()
rc, out = w.sh("gpu_sleep_step", {"SLEEP_MODE": "off"})
conf = w.read("root/etc/default/gpu-host-sleep")
rc2, out2 = w.sh("gpu_sleep_mode")
check("SLEEP_MODE=off is remembered when the key is taken out", rc == 0 and "\nMODE=off\n" in conf and out2.strip() == "off", out + conf + out2)
check("and it does not apply one motherboard's wake sources", '\nWAKE_OFF=""\n' in conf, conf)

w = World()
rc, out = w.sh("gpu_preflight", {"ALLOW_NO_GPU": "yes", "WOL_IFACE": "enp9s9"})
check("a mistyped WOL_IFACE stops the run", rc == 1 and "no such network interface" in out, out)

# Docker's data directory
w = World()
w.knob("images", "abc123\n")
rc, out = w.sh("gpu_preflight", {"ALLOW_NO_GPU": "yes", "DOCKER_DATA_ROOT": "/mnt/d2/docker"})
check("a new DOCKER_DATA_ROOT that would hide images is refused, naming the old one", rc == 1 and "/var/lib/docker" in out, out)
w.knob("images", "")
rc, out = w.sh("gpu_data_root_check; echo passed", {"DOCKER_DATA_ROOT": "/mnt/d2/docker"})
check("with nothing in the old one it may move", "passed" in out, out)

# an interrupted apt
ALL = "nvidia-kernel-dkms nvidia-smi nvidia-persistenced nvidia-suspend-common libcuda1 libnvidia-ml1 libnvidia-encode1 libnvcuvid1 firmware-nvidia-gsp".split()
w = World(); w.card()
w.knob("smi", "580.1\n"); w.knob("module", "")
w.knob("pkgs", "\n".join(ALL) + "\n")
rc, out = w.sh("gpu_driver_check && echo DONE")
check("driver: all there is done", "DONE" in out, out)
w.knob("status.nvidia-kernel-dkms", "half-configured")
rc, out = w.sh('gpu_driver_check || echo "$WHY"')
check("driver: a half configured package is not 'already done'", "half installed" in out, out)
w.knob("state/gpu/driver.boot", "boot-0")
rc, out = w.sh("gpu_driver_apply")
calls = w.calls()
check("driver: the installer's own interrupted install is repaired and finished",
      rc == 0 and "dpkg --configure -a" in calls and calls.index("dpkg --configure -a") < calls.index("apt-get")
      and "libcuda1" in calls.split("install -y")[-1], out + calls)
os.remove(w.w + "/status.nvidia-kernel-dkms")
w.knob("pkgs", "nvidia-kernel-dkms\nnvidia-smi\n")
rc, out = w.sh('gpu_driver_check || echo "$WHY"')
check("driver: a package of the installer's own set still missing is seen", "is not installed" in out, out)

# a new Docker: its ranges and a way back
FAKES_NODOCKER = os.path.join(tmp, "bin-nodocker")
shutil.copytree(FAKES, FAKES_NODOCKER)
os.remove(FAKES_NODOCKER + "/docker")


def new_docker(route=None):
    w = World()
    w.knob("systemd", "")
    w.knob("addr", json.dumps([{"ifname": "eth0", "addr_info": [{"local": "192.168.7.5", "prefixlen": 24}]}]))
    w.knob("b.journalctl", 'echo "Accepted publickey for a from 172.17.0.5 port 5 ssh2"\n')
    w.knob("b.systemd-run", 'rm -f "$W/disarmed"\n')
    if route:
        w.knob("route", route)
    os.makedirs(w.w + "/state", exist_ok=True)
    rc, out = w.sh("sleep() { :; }; gpu_docker_apply", fakes=FAKES_NODOCKER)
    return w, rc, out


w, rc, out = new_docker("172.17.0.5 via 192.0.2.1 dev eth0 src 192.168.7.5")
d = json.loads(w.read("root/etc/docker/daemon.json") or "{}")
calls = w.calls().splitlines()


def at(part):
    return next((i for i, ln in enumerate(calls) if part in ln), -1)


check("new Docker: its ranges leave an SSH client in 172.17 alone",
      rc == 0 and d.get("bip") == "172.18.0.1/16" and all("172.17." not in p["base"] for p in d.get("default-address-pools", [{"base": "172.17."}])), out + str(d))
check("new Docker: held until the rollback is armed, then started",
      0 <= at("apt-get") < at("systemd-run") < at("enable --now docker")
      and not os.path.exists(w.root + "/usr/sbin/policy-rc.d"), "\n".join(calls))
w, rc, out = new_docker("172.17.0.5 dev docker0 src 172.17.0.1")
check("new Docker that swallows the SSH client is stopped again",
      rc == 1 and "stopped again" in out and "systemctl disable --now docker.socket docker.service" in w.calls(), out + w.calls())

# code and account
w = World()
put(w.home + "/bridgeai/gpu-host/gate/gate.py", "older\n")
COPY = 'GPU_UID=$(id -u); GPU_REPO="$W/home/bridgeai"; GPU_HOME="$W/home"; gpu_code_apply && echo COPIED'
rc, out = w.sh(COPY)
check("code this installer did not put there is not overwritten without UPDATE_CODE=yes",
      rc == 1 and "UPDATE_CODE" in out and w.read("home/bridgeai/gpu-host/gate/gate.py") == "older\n", out)
w = World()
w.knob("state/gpu/complete", "installed\n"); w.knob("state/gpu/code", "someoneelse\n")
rc, out = w.sh("gpu_preflight", {"ALLOW_NO_GPU": "yes"})
check("another GPU_USER than the installed one is named at the start", rc == 1 and "GPU_USER=someoneelse" in out, out)

w = World()
w.knob("colons", "pub::::::::::\nfpr:::::::::C95B321B61E88C1809C4F759DDCAE044F796ECB0:\npub::::::::::\nfpr:::::::::0000:\n")
rc, out = w.sh("gpu_toolkit_apply")
check("toolkit: the right key with a second one in the file is refused",
      rc == 1 and not os.path.exists(w.root + "/etc/apt/keyrings/nvidia-container-toolkit.asc"), out)

w = World()
rc, out = w.sh('GPU_BIND=192.168.7.5; GPU_ADDR=127.0.0.1; step() { :; }; gpu_preflight() { GPU_CARD=0; }; gpu_load_env() { GPU_BIND=192.168.7.5; }; '
               'gpu_wol_step() { :; }; gpu_sleep_step() { :; }; role_main; printf "%s\\n" "${SUM_TODO[@]}"')
check("on a network address the summary says who can use speech to text and where to filter it",
      "everything that can reach 192.168.7.5" in out and "DOCKER-USER" in out, out)

shutil.rmtree(tmp, ignore_errors=True)
print()
if FAIL:
    print(f"{len(FAIL)} FAILED: " + "; ".join(FAIL))
    sys.exit(1)
print("all checks passed")
