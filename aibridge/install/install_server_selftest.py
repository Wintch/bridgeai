#!/usr/bin/env python3
"""Offline selftest of the unattended installer, common parts and ROLE=server (no root, no network, no Docker).
   python3 -I install/install_server_selftest.py
Every system command is a fake executable in a sandbox directory that is the whole PATH; prove_sandbox() checks that
before any case runs. The shell scripts under test write rollback files and run them with `bash file`, so shell
functions are not enough to keep them away from the real machine."""
import contextlib
import copy
import http.server
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import server_helper as h  # noqa: E402

FAILED = []


def check(name, got, want=True):
    if got != want:
        FAILED.append(name)
        print(f"FAIL {name}: got {got!r}, want {want!r}")


def put(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, mode)
    return path


def complete(r):
    """A tool missing from the sandbox would let a case pass without doing anything: say so instead."""
    for line in r.stderr.splitlines():
        if "command not found" in line:
            check("the sandbox has every tool the script needs", line.split(": ", 2)[-1])
    return r


def bash(script):
    return complete(subprocess.run(["bash", "-c", script], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                   env={**SANDBOX_ENV, "LC_ALL": "C"}, timeout=60))


def refuses(fn):
    try:
        with contextlib.redirect_stderr(io.StringIO()) as err:
            fn()
    except SystemExit:
        return err.getvalue()
    except ValueError as e:
        return str(e)
    return ""


tmp = tempfile.mkdtemp(prefix="install-selftest-")

# ---------- the sandbox: nothing here may reach the machine running the test ----------
# anything that changes or asks about the system: fakes that only write down what they were asked
FAKED = ("systemctl systemd-run iptables iptables-restore iptables-save ip6tables nft ip ss docker apt-get apt dpkg "
         "dpkg-query loginctl journalctl runuser su sudo pkexec useradd usermod groupadd timedatectl hostnamectl install curl ssh "
         "reboot shutdown busctl sysctl modprobe mount swapon getent gpg gateway").split()
# ordinary tools the scripts need; a command in neither list is simply not found
PLAIN = ("awk basename bash cat chmod cmp cp cut date dirname env find flock git grep head id ln ls mkdir mktemp mv "
         "nproc python3 readlink realpath rm rmdir sed seq sh sha256sum sleep sort stat tail tee touch tr uname uniq wc xargs").split()
BIN, BEHAVE, TRACE = tmp + "/bin", tmp + "/behave", tmp + "/trace"
os.makedirs(BIN), os.makedirs(BEHAVE)
for tool in PLAIN:
    if shutil.which(tool):
        os.symlink(shutil.which(tool), f"{BIN}/{tool}")
for tool in FAKED:
    put(f"{BIN}/{tool}", f'''#!/bin/sh
echo "{tool} $*" >> {TRACE}
if [ -f {BEHAVE}/{tool} ]; then . {BEHAVE}/{tool}; fi
exit 0
''', 0o755)
# free disk: a fixed answer (not traced: it only reads), so the result does not depend on the disk this test runs on
put(f"{BIN}/df", '#!/bin/sh\necho Avail\necho " 100G"\n', 0o755)
NOBUS = "unix:path=/nonexistent"            # a second barrier: no bus, so nothing can even ask for a password
SANDBOX_ENV = {"PATH": BIN, "AIBRIDGE_TEST_PATH": BIN, "DBUS_SYSTEM_BUS_ADDRESS": NOBUS, "DBUS_SESSION_BUS_ADDRESS": NOBUS}
os.environ.clear()
os.environ.update(SANDBOX_ENV)


def behave(tool, snippet):
    put(f"{BEHAVE}/{tool}", snippet + "\n")


def reset(*also):
    """Forget the last case: what the fakes did, how they answered, and the files named."""
    for path in [TRACE, *[f"{BEHAVE}/{n}" for n in os.listdir(BEHAVE)], *[f"{tmp}/{n}" for n in also]]:
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)


def traced():
    return open(TRACE).read().splitlines() if os.path.exists(TRACE) else []


def prove_sandbox():
    """Stop before any case unless every system command resolves to a fake, also in a script run with `bash file`."""
    wrong = []
    if os.geteuid() == 0:
        wrong.append("run this selftest as a normal user")
    put(tmp + "/probe.sh", "".join(f"command -v {t}\n{t} probe\n" for t in FAKED))
    r = bash(f"bash {tmp}/probe.sh")
    if r.stdout.split() != [f"{BIN}/{t}" for t in FAKED] or traced() != [f"{t} probe" for t in FAKED]:
        wrong.append("a system command does not resolve to its fake in a child script")
    if os.environ["PATH"] != BIN:
        wrong.append("PATH is more than the sandbox")
    wrong += [f"{t} is a link to a system command" for t in PLAIN if os.path.basename(os.path.realpath(f"{BIN}/{t}")) in FAKED]
    scripts = [f"{HERE}/{n}" for n in ("install.sh", "lib.sh", "role_server.sh", "server_helper.py")]
    scripts += [APP + "/docker-user-fw.sh", APP + "/ops/stack_voice.sh", APP + "/ops/openwebui_setup.sh"]
    absolute = re.compile(r"/s?bin/(%s)(?![\w.-])" % "|".join(map(re.escape, FAKED)))
    wrong += [f"{os.path.basename(f)} calls a system command by its full path" for f in scripts
              if absolute.search(open(f, encoding="utf-8").read())]
    block = re.search(r"^if \[[^\n]*AIBRIDGE_TEST_PATH.*?^fi$", open(HERE + "/install.sh").read(), re.M | re.S)
    if not block or bash(block.group(0) + '\necho "$PATH"').stdout.strip() != BIN:
        wrong.append("install.sh replaces the sandbox PATH")
    if wrong:
        sys.exit("sandbox not proven, nothing was tested: " + "; ".join(wrong))
    reset()


prove_sandbox()

# ---------- the answers file ----------
TOKEN = "100000001:" + "A" * 35            # synthetic, the right shape
good = f"# c\nROLE=server\nSTACK_NAME=demo\nTELEGRAM_BOT_TOKEN={TOKEN}\n"


def install(text, mode=0o600, extra=("--dry-run",)):
    p = put(os.path.join(tmp, "answers"), text, mode)
    return complete(subprocess.run(["bash", os.path.join(HERE, "install.sh"), "--answers", p, *extra], capture_output=True,
                                   text=True, stdin=subprocess.DEVNULL, timeout=60))


r = install(good, 0o644)
check("a readable answers file is refused", (r.returncode, "0600" in r.stderr), (1, True))
r = install(good + "STAK_LANG=es\n")
check("an unknown key is an error that names it", (r.returncode, "STAK_LANG" in r.stderr), (1, True))
r = install("ROLE=server\n")
check("a missing required key is named", (r.returncode, "STACK_NAME" in r.stderr), (1, True))
r = install("STACK_NAME=demo\n")
check("ROLE is required", (r.returncode, "ROLE" in r.stderr), (1, True))
r = install(good + "STACK_NAME=other\n")
check("a key set twice is refused", (r.returncode, "twice" in r.stderr), (1, True))
r = install(good + "this is " + TOKEN + "\n")
check("a broken line is refused without printing it", (r.returncode, TOKEN in r.stderr + r.stdout), (1, False))
r = install("ROLE=server\nSTACK_NAME=$(touch " + tmp + "/ran)\n")
check("a value is data, never run", (r.returncode, os.path.exists(tmp + "/ran")), (1, False))
r = install("ROLE=server\nSTACK_NAME=demo\nSERVICE_USER=root\n")
check("the service account is never root", (r.returncode, "SERVICE_USER" in r.stderr), (1, True))
r = subprocess.run(["bash", os.path.join(HERE, "install.sh")], capture_output=True, text=True, timeout=60)
check("no --answers: usage, exit 2", r.returncode, 2)
if os.geteuid() != 0:
    r = install(good, extra=())
    check("a real run needs root", (r.returncode, "root" in r.stderr), (1, True))

# ---------- shapes of the secrets ----------
NV = "nvapi-" + "a1" * 20


def shapes(token, uid, key, provider="", model="", verify="no"):
    cwd = os.getcwd()
    os.chdir(APP)
    try:
        return refuses(lambda: h.shapes(provider, model, verify, io.StringIO(f"{token}\n{uid}\n{key}\n")))
    finally:
        os.chdir(cwd)


check("right shapes pass", shapes(TOKEN, "100000002", NV, "nvidia"), "")
said = shapes("12:short", "100000002", "")
check("a wrong token is refused and not echoed", ("TELEGRAM_BOT_TOKEN" in said, "12:short" in said), (True, False))
check("a token without an id is refused", "together" in shapes(TOKEN, "", ""))
check("a key of another provider is refused", "gemini" in shapes("", "", NV, "gemini", "gemini-x"))
check("without live check a model is required where no default exists", "LLM_MODEL" in shapes("", "", "AIza" + "b" * 30, "gemini"))
check("with live check the model may be left out", shapes("", "", "AIza" + "b" * 30, "gemini", "", "yes"), "")

# ---------- network plan ----------
home = h.net_plan("auto", "", "", "", "192.168.5.10", [("eth0", "192.168.5.10", 24)])
check("behind a router: published on the LAN address, the LAN let in",
      (home["profile"], home["lan_ip"], home["lan_cidr"]), ("home", "192.168.5.10", "192.168.5.0/24"))
vps = h.net_plan("auto", "", "", "", "203.0.113.7", [("eth0", "203.0.113.7", 24)])
check("public address only: published on loopback", (vps["profile"], vps["lan_ip"]), ("vps", "127.0.0.1"))
for label, args in {
    "a public LAN_IP is never accepted (vps)": ("vps", "203.0.113.7", "", "", "203.0.113.7", [("eth0", "203.0.113.7", 24)]),
    "PROFILE=home on a public address is refused": ("home", "", "", "", "203.0.113.7", [("eth0", "203.0.113.7", 24)]),
    "a LAN_IP that is not on this machine is refused": ("home", "192.168.9.9", "", "", "192.168.5.10", [("eth0", "192.168.5.10", 24)]),
    "a LAN inside the stacks' range is refused": ("auto", "", "", "", "172.28.4.2", [("eth0", "172.28.4.2", 24)]),
    "LAN_CIDR=0.0.0.0/0 is refused": ("home", "", "0.0.0.0/0", "", "192.168.5.10", [("eth0", "192.168.5.10", 24)]),
}.items():
    check(label, bool(refuses(lambda: h.net_plan(*args))))

# ---------- Docker's ranges never cover an address the machine talks to ----------
check("nothing in the way: Docker takes 172.17 and the rest", h.docker_plan(["192.168.5.0/24"]),
      {"bip": "172.17.0.1/16", "pools": ["172.18.0.0/16", "172.19.0.0/16", "172.20.0.0/16", "172.21.0.0/16"]})
plan = h.docker_plan(["172.17.0.1", "172.19.4.0/24"])
check("an SSH client in 172.17 and a route in 172.19 are left alone",
      (plan["bip"], plan["pools"]), ("172.18.0.1/16", ["172.20.0.0/16", "172.21.0.0/16"]))
check("no safe range: refused", "172.17" in refuses(lambda: h.docker_plan(["172.16.0.0/12"])))
check("an existing Docker network over an SSH client is seen", h.clash(["172.17.0.0/16"], ["172.17.0.1"]),
      ("172.17.0.0/16", "172.17.0.1"))
check("the stacks' own range is not a clash", h.clash(["172.28.1.0/24"], ["172.28.1.1"]), None)
ROUTES = {"172.17.0.1": "local 172.17.0.1 dev lo src 172.17.0.1", "172.18.0.9": "172.18.0.9 dev br-abc src 172.18.0.1",
          "203.0.113.9": "203.0.113.9 via 192.0.2.1 dev eth0 src 192.0.2.10"}
check("a client whose replies would go into Docker is found", h.lost_peers(list(ROUTES), ROUTES.get),
      ["172.17.0.1", "172.18.0.9"])
check("SSH logins are read from sshd's journal",
      h.parse_accepted("Accepted publickey for a from 172.17.0.1 port 5 ssh2\nFailed password for b from 198.51.100.1 port 6"),
      {"172.17.0.1"})

# ---------- copying the code ----------
src, dest = os.path.join(tmp, "src"), os.path.join(tmp, "dest")
put(src + "/.gitignore", ".env\naibridge/stacks/*/\naibridge/ops/wake/stacks.json\n*.bak-*\n")
put(src + "/aibridge/run.sh", "#!/bin/sh\n", 0o755)
put(src + "/aibridge/stacks/docker-compose.stack.yml", "x\n")
put(src + "/aibridge/.env.example", "LAN_IP=\n")
put(src + "/stt/proxy.py", "x\n")
for private in ("aibridge/.env", "aibridge/stacks/someone/.env", "aibridge/ops/wake/stacks.json", "aibridge/a.bak-1", "aibridge/x.key"):
    put(f"{src}/{private}", "private\n")
os.makedirs(dest)
check("only the code is copied, never settings or per-person data", h.source_files(src),
      ["aibridge/.env.example", "aibridge/run.sh", "aibridge/stacks/docker-compose.stack.yml", "stt/proxy.py"])
put(dest + "/aibridge/.env", "LAN_IP=1\n")
h.code_copy(src, dest, os.getuid(), os.getgid())
check("after the copy nothing differs (a second run copies nothing)", h.code_diff(src, dest), [])
check("the host's own .env is left alone", open(dest + "/aibridge/.env").read(), "LAN_IP=1\n")
check("an executable stays executable", bool(os.stat(dest + "/aibridge/run.sh").st_mode & 0o111))
put(src + "/stt/proxy.py", "changed\n")
check("a changed file is seen", h.code_diff(src, dest), ["stt/proxy.py"])
# language files a copy put there and a later copy no longer has
ldest, listed = os.path.join(tmp, "ldest"), os.path.join(tmp, "packs.json")
LOC = "aibridge/locales"
for rel in ("es/pack.json", "es/a.json", "xx/pack.json", "xx/a.json", "yy/pack.json", "yy/a.json"):
    put(f"{src}/{LOC}/{rel}", rel)
os.makedirs(ldest)
h.code_copy(src, ldest, os.getuid(), os.getgid(), listed)
put(f"{ldest}/{LOC}/zz/pack.json", "a person's own language")
put(f"{ldest}/{LOC}/es/own.json", "a person's own file")
put(f"{ldest}/{LOC}/yy/a.json", "changed here by a person")
shutil.rmtree(f"{src}/{LOC}/xx"), shutil.rmtree(f"{src}/{LOC}/yy")
os.remove(f"{src}/{LOC}/es/a.json")
gone = [f"{LOC}/{n}" for n in ("es/a.json", "xx/a.json", "xx/pack.json", "yy/pack.json")]
check("language files gone from the copy are a difference; a person's are not", h.code_diff(src, ldest, listed), gone)
check("without the list of an earlier copy nothing is taken for gone", h.code_diff(src, ldest), [])
h.code_copy(src, ldest, os.getuid(), os.getgid(), listed)
left = sorted(os.path.relpath(os.path.join(d, n), f"{ldest}/{LOC}") for d, _, names in os.walk(f"{ldest}/{LOC}") for n in names)
check("they are removed with the folder they leave empty; what a person added or changed stays",
      (left, os.path.exists(f"{ldest}/{LOC}/xx"), h.code_diff(src, ldest, listed)),
      (["es/own.json", "es/pack.json", "yy/a.json", "zz/pack.json"], False, []))
shutil.rmtree(f"{src}/{LOC}")
put(src + "/aibridge/Dockerfile.x", "FROM y\nCOPY a.py \\\n     b.py /app/\nCOPY --chmod=755 d/ /app/d/\n")
put(src + "/aibridge/a.py", "1"), put(src + "/aibridge/b.py", "2"), put(src + "/aibridge/d/c", "3")
before = h.inputs_hash(src, "aibridge/Dockerfile.x")
put(src + "/aibridge/unrelated.txt", "9")
check("a file the image does not copy does not rebuild it", h.inputs_hash(src, "aibridge/Dockerfile.x"), before)
put(src + "/aibridge/d/c", "4")
check("a copied file does", h.inputs_hash(src, "aibridge/Dockerfile.x") != before)
real = h.copied_paths(open(APP + "/Dockerfile.hermes-agent", encoding="utf-8").read())
check("every file the agent image copies exists", [p for p in real if not os.path.exists(os.path.join(APP, p))], [])

# ---------- the stack's settings ----------
p = put(tmp + "/env", "A=1\nLAN_IP=old\n# c\n", 0o600)
h.env_set(p, "LAN_IP", "127.0.0.1")
check("env-set keeps the other lines", open(p).read(), "A=1\n# c\nLAN_IP=127.0.0.1\n")
work = tmp + "/app"
put(work + "/stacks/demo/persist/auth.json", '{"k": "%s"}' % NV)
put(work + "/stacks/demo/persist/config.yaml", "model:\n  # c\n  default: \"m1\"\n\n# c\n  provider: \"nvidia\"\nweb:\n  provider: other\n")
cwd = os.getcwd()
os.chdir(work)
check("a stored key with its model is recognised", h.llm_state("demo", "nvidia", "", NV), "")
check("another key is not", bool(h.llm_state("demo", "nvidia", "", NV + "z")))
check("another model is not", bool(h.llm_state("demo", "nvidia", "m2", NV)))
os.chdir(cwd)

# ---------- shared helpers: redaction and steps ----------
LIB = f'set -Eeuo pipefail; LOG_FILE={tmp}/log; STATE_DIR={tmp}/state; DRY_RUN=0; . {HERE}/lib.sh; trap on_error ERR; log_init; '
r = bash(LIB + 'secret "s3cr3t-value"; say "a s3cr3t-value b"; run printf "password: hunter2x  %s\\n" s3cr3t-value')
log = open(tmp + "/log").read()
check("a registered secret and a generated password reach neither screen nor log",
      ("s3cr3t-value" in r.stdout + log, "hunter2x" in log, "<redacted>" in log), (False, False, True))
check("the log is private", os.stat(tmp + "/log").st_mode & 0o077, 0)
STEP = (f'c() {{ [ -e {tmp}/flag ] || {{ WHY="no flag"; return 1; }}; }}; a() {{ echo applied >> {tmp}/applied; touch {tmp}/flag; }}; '
        'step S1 "flag" c a; step S1 "flag" c a; summary')
r = bash(LIB + STEP)
check("a finished step is skipped the second time", (r.returncode, open(tmp + "/applied").read(), "already done" in r.stdout),
      (0, "applied\n", True))
r = bash(LIB + 'c() { WHY="still not there"; return 1; }; a() { true; }; step S9 "liar" c a; echo went-on')
check("a step whose check still fails stops the run, naming step, reason and log",
      (r.returncode, "went-on" in r.stdout, all(x in r.stderr for x in ("S9", "liar", "still not there", tmp + "/log"))), (1, False, True))
r = bash(LIB + 'c() { return 1; }; a() { false; echo after; }; step S8 "broken" c a')
check("a failing command inside a step stops it", (r.returncode, "after" in r.stdout, "S8" in r.stderr), (1, False, True))
r = bash(f'set -Eeuo pipefail; DRY_RUN=1; LOG_FILE={tmp}/nolog; . {HERE}/lib.sh; c() {{ return 1; }}; a() {{ touch {tmp}/touched; }}; '
         'step S1 "x" c a; summary')
check("a dry run applies nothing and writes no log", (os.path.exists(tmp + "/touched"), os.path.exists(tmp + "/nolog")), (False, False))

# ---------- the firewall change: rollback armed first, cancelled only after the check ----------
FW = f'''
LOG_FILE={tmp}/fwlog; STATE_DIR={tmp}/state; DRY_RUN=0; INSTALL_DIR={HERE}; . {HERE}/lib.sh; . {HERE}/role_server.sh; log_init
FW_CONF={tmp}/fw.conf; FW_SBIN={tmp}/sbin/fw.sh; FW_UNITS={tmp}/units; APP={APP}; NET_LAN_CIDR=192.0.2.0/24; NET_EDGE_IP=127.0.0.1
ssh_reachable() {{ return 0; }}
fw_rules_check() {{ echo "check rules" >> {TRACE}; [ -e {tmp}/rules-ok ]; }}
'''
# a timer is "armed" from systemd-run until it is stopped
SYSTEMCTL = (f'case "$*" in *"is-active --quiet aibridge-"*"-rollback.timer"*) [ ! -e {tmp}/disarmed ]; exit;; '
             f'*"stop aibridge-"*"-rollback.timer"*) : > {tmp}/disarmed;; *"is-enabled"*) exit 1;; esac')


def fake_timers():
    behave("systemctl", SYSTEMCTL)
    behave("systemd-run", f"rm -f {tmp}/disarmed")


DOCKER = FW + f'''
helper() {{ [ -e {tmp}/peers-fine ]; }}
sleep() {{ :; }}
'''


def docker_run(fine):
    reset("disarmed", "peers-fine")
    fake_timers()
    if fine:
        put(tmp + "/peers-fine", "")
    r = bash(DOCKER + "docker_start 172.17.0.1")
    return r, traced(), open(tmp + "/state/docker-rollback.sh").read()


def fw_run(ok):
    reset("disarmed", "rules-ok", "fw.conf")
    fake_timers()
    if ok:
        put(tmp + "/rules-ok", "")
    r = bash(FW + "fw_apply")
    return r, traced()


def pos(lines, part):
    return next((i for i, ln in enumerate(lines) if part in ln), -1)


r, t = fw_run(True)
check("firewall: rollback armed, then applied, then checked, then cancelled",
      0 <= pos(t, "systemd-run") < pos(t, "restart docker-user-fw") < pos(t, "check rules")
      < max(i for i, ln in enumerate(t) if "stop aibridge-fw-rollback.timer" in ln) and r.returncode == 0)
check("firewall: the stacks may ask the host's name servers", "GUEST_DNS=(host)" in open(tmp + "/fw.conf").read())
r, t = fw_run(False)
roll = open(tmp + "/state/fw-rollback.sh").read()
check("firewall: a failed check stops the run with the previous rules put back at once",
      r.returncode != 0 and "previous rules are back" in r.stderr and "docker-user-fw" in roll
      and pos(t, "iptables-restore --noflush " + tmp + "/state/fw-before.rules") >= 0)
put(tmp + "/fw.conf", "LAN_CIDR=10.9.0.0/16\n")
bash(FW + "fw_apply")
check("firewall: a settings file the installer did not write is kept", open(tmp + "/fw.conf").read(), "LAN_CIDR=10.9.0.0/16\n")

r, t, roll = docker_run(True)
check("Docker is started only with a rollback armed", r.returncode == 0 and 0 <= pos(t, "systemd-run") < pos(t, "enable --now docker"))
r, t, roll = docker_run(False)
check("Docker that cuts an SSH client off is stopped again and the run fails",
      r.returncode != 0 and "stopped again" in r.stderr and "systemctl disable --now docker.socket docker.service" in t
      and "ip link delete docker0" in t)

# ---------- a stack follows the machine's address ----------
put(tmp + "/st/stacks/demo/.env", "LAN_IP=192.0.2.10\n")
put(tmp + "/st/stacks/demo/credentials.txt", "")
put(tmp + "/st/ops/wake/stacks.json", '{"stacks": [{"web": [], "front": "stack-demo-web"}]}')
reset()
behave("docker", 'case "$*" in "image inspect"*|*"{{.Image}}"*) echo sha256:a;; *.Config.Image*) echo img:latest;; esac')
STACKCHK = FW + (f"APP={tmp}/st; STACK=demo; helper() {{ python3 -I {HERE}/server_helper.py \"$@\"; }}; "
                 f"stack_inputs_hash > {tmp}/state/stack-demo.sha; ")
r = bash(STACKCHK + 'NET_LAN_IP=192.0.2.10; stack_check && echo same; NET_LAN_IP=127.0.0.1; stack_check || echo "$WHY"')
check("a stack published on another address is not reported as done", ("same" in r.stdout, "another address" in r.stdout), (True, True))

# ---------- waiting for the assistant to finish starting ----------
WARM = FW + f'STACK=demo; sleep() {{ echo waited >> {TRACE}; }}; warm_wait'
reset()
r = bash(WARM)
check("a booted assistant is not waited for", (r.returncode, traced().count("waited")), (0, 0))
reset()
behave("docker", 'case "$*" in *8642/health*) exit 7;; esac')
r = bash(WARM)
check("one whose API does not answer is waited for, and only so long", (r.returncode, traced().count("waited")), (0, 100))

# ---------- docker-user-fw.sh: name servers for the stacks ----------
put(tmp + "/resolv", "nameserver 127.0.0.53\n")
put(tmp + "/resolv.real", "nameserver 10.0.2.3\nnameserver 2001:db8::1\n")


def firewall(extra):
    reset("restored", "ipt")
    behave("iptables-restore", f"cat > {tmp}/restored; exit 0")
    behave("iptables", f'case "$1" in -D) exit 1;; -S) exit 0;; esac; echo "$*" >> {tmp}/ipt')
    put(tmp + "/conf", "LAN_CIDR=192.0.2.0/24\nEDGE_IP=192.0.2.5\n" + extra)
    r = complete(subprocess.run(["bash", APP + "/docker-user-fw.sh"], capture_output=True, text=True, timeout=60,
                                env={**SANDBOX_ENV, "AIBRIDGE_FW_CONF": tmp + "/conf",
                                     "AIBRIDGE_FW_RESOLV": f"{tmp}/resolv {tmp}/resolv.real"}))
    rules = open(tmp + "/restored").read().splitlines() if os.path.exists(tmp + "/restored") else []
    return r, rules


r, rules = firewall("GUEST_DNS=(host)\n")
allow = "-A DOCKER-USER -s 172.28.0.0/16 -d 10.0.2.3 -p udp --dport 53 -j RETURN"
drop = "-A DOCKER-USER -s 172.28.0.0/16 -d 10.0.0.0/8 -j DROP"
check("GUEST_DNS=(host): the private name server is reachable, before the drop",
      r.returncode == 0 and allow in rules and allow.replace("udp", "tcp") in rules and rules.index(allow) < rules.index(drop))
check("only port 53, and no loopback or IPv6 server",
      [ln for ln in rules if "--dport 53" in ln and ("127." in ln or ":" in ln.split("-d ")[1])], [])
check("a name server on this very host is let in too",
      "-s 172.28.0.0/16 -d 10.0.2.3 -p udp --dport 53" in open(tmp + "/ipt").read())
r, rules = firewall("")
check("without GUEST_DNS nothing changes", [ln for ln in rules if "--dport 53" in ln], [])
r, rules = firewall('GUEST_DNS=("example.org")\n')
check("a wrong GUEST_DNS entry leaves the firewall untouched", (r.returncode, rules), (1, []))

# ---------- a new host has no waker config yet ----------
repo = tmp + "/repo"
os.makedirs(repo + "/ops/wake")
shutil.copy(APP + "/ops/stack_voice.sh", repo + "/ops/stack_voice.sh")
put(repo + "/stacks/demo/.env", "A=1\n")
reset()
behave("docker", 'case "$1" in inspect) echo false;; run) cat >/dev/null;; compose) echo Created;; esac')
r = complete(subprocess.run(["bash", repo + "/ops/stack_voice.sh", "demo", "--lang", "es"], capture_output=True, text=True,
                            timeout=60))
check("stack_voice.sh works before ops/wake/stacks.json exists", (r.returncode, r.stderr.count("Traceback")), (0, 0))


def bot_speech():
    """What the bot's voice notes are set to, and the file's mode; None without the file."""
    p = repo + "/stacks/demo/gateways/stt-lang"
    return (open(p).read(), os.stat(p).st_mode & 0o777) if os.path.exists(p) else None


check("stack_voice.sh tells the bot the speech language, readable next to its gateways.json", bot_speech(), ("es\n", 0o644))
r = complete(subprocess.run(["bash", repo + "/ops/stack_voice.sh", "demo", "--lang", "auto"], capture_output=True, text=True,
                            timeout=60))
check("stack_voice.sh --lang auto takes it back", (r.returncode, bot_speech()), (0, ("\n", 0o644)))
shutil.rmtree(repo + "/stacks/demo/gateways", ignore_errors=True)
put(repo + "/stacks/demo/gateways", "not a folder\n")
r = complete(subprocess.run(["bash", repo + "/ops/stack_voice.sh", "demo", "--lang", "ru"], capture_output=True, text=True,
                            timeout=60))
check("a bot folder that cannot be written is a warning; the web voice is still set",
      (r.returncode, "stt-lang" in r.stderr, "STT_LANG=ru\n" in open(repo + "/stacks/demo/.env").read()), (0, True, True))

# ==================== cases for the second review ====================
def srv(body, pre="", answers=None):
    """role_server.sh with its functions, on the sandbox. FW_* and STATE_DIR point into tmp."""
    ans = "".join(f"ANS[{k}]='{v}'; " for k, v in (answers or {}).items())
    return bash(f'''set -Eeuo pipefail
LOG_FILE={tmp}/srvlog; STATE_DIR={tmp}/state; DRY_RUN=0; INSTALL_DIR={HERE}; REPO_ROOT={tmp}/src
. {HERE}/lib.sh; . {HERE}/role_server.sh; trap on_error ERR; log_init
FW_CONF={tmp}/fw.conf; FW_SBIN={tmp}/sbin/fw.sh; FW_UNITS={tmp}/units; APP={tmp}/app2; SVC_HOME={tmp}/home2; SVC_USER=svc; SVC_UID=1234
STACK=demo; NET_LAN_IP=192.0.2.10; NET_PROFILE=vps; VERIFY=no; SSH_PEERS=""; HOST_PRIMARY=127.0.0.1
{ans}
{pre}
{body}''')


# a command is in the log while it still runs, so a long build can be watched
r = srv(f'''run bash -c 'echo EAR""LY; for i in $(seq 50); do grep -q EARLY {tmp}/srvlog && break; sleep 0.1; done; grep -q EARLY {tmp}/srvlog && touch {tmp}/seen-live' ''')
check("the output of a running command is already in the log", os.path.exists(tmp + "/seen-live"), True)

# a stopped install takes its commands with it (they held the installer's lock for minutes)
r = srv(f'''trap on_signal TERM
(sleep 1; kill -TERM $$) &
run bash -c 'sleep 8; touch {tmp}/outlived'
''')
time.sleep(9)
check("a killed install stops what it had started", (r.returncode, os.path.exists(tmp + "/outlived")), (143, False))
r = srv(f'''exec 8>{tmp}/lock; sleep 5 & child=$!; exec 8>&-
lock_holders {tmp}/lock; kill $child''')
check("the processes that keep the lock are named", ("sleep 5" in r.stdout, r.stdout.count("PID ")), (True, 1))

# apt is repaired before it is used: a run killed inside apt left every rerun failing
reset()
srv("apt_get update; apt_get install x")
t = traced()
check("dpkg --configure -a runs before the first apt command, once",
      (0 <= pos(t, "dpkg --configure -a") < pos(t, "apt-get"), sum("--configure" in ln for ln in t)), (True, 1))

# accounts
reset()
behave("getent", 'echo "www-data:x:33:33:www-data:/var/www:/usr/sbin/nologin"')
r = install(good + "SERVICE_USER=www-data\n")
check("an existing system account is refused as SERVICE_USER", (r.returncode, "system account" in r.stderr), (1, True))
behave("getent", 'echo "bot:x:1001:1001::/home/bot:/bin/bash"')
r = srv('account_refuse SERVICE_USER bot; echo passed')
check("an ordinary existing account is accepted", "passed" in r.stdout)

# wrong network values are refused before anything is installed
reset()
for bad in ("LAN_IP=999.1.1.1", "PROFILE=office", "LAN_CIDR=0.0.0.0/0", "EDGE_IP=x"):
    r = install(good + bad + "\n")
    check(f"{bad} is refused before the first step", (r.returncode, bad.split("=")[0] in r.stderr, "[S01]" in r.stdout), (1, True, False))
reset()
r = srv('SVC_USER=nobodyyet; account_vars; echo "$APP"')
check("before the account exists the code folder is still named in full", r.stdout.strip(), "/home/nobodyyet/aibridge")
r = srv('PLAN_ONLY=1; c() { echo CHECKED; }; step S9 "later" c c')
check("a dry run lists the steps it cannot check", (r.stdout.strip(), r.returncode), ("[S9] later: would run", 0))

# one key file, one key
reset()
behave("gpg", f"cat {tmp}/colons")
put(tmp + "/colons", "pub::::::::::\nfpr:::::::::AAA:\nsub::::::::::\nfpr:::::::::CCC:\n")
r = srv("key_is_only k AAA /x && echo good")
check("the expected key alone passes (its subkeys too)", "good" in r.stdout)
put(tmp + "/colons", "pub::::::::::\nfpr:::::::::AAA:\npub::::::::::\nfpr:::::::::EVIL:\n")
r = srv("key_is_only k AAA /x || echo refused")
check("a file that holds a second key is refused", "refused" in r.stdout)

# a Docker that was running before the installer is never stopped or disabled by it
reset("disarmed")
fake_timers()
r = srv('docker_note_state; docker_start "172.17.0.5"', pre="helper() { return 1; }; sleep() { :; }")
t = traced()
check("running Docker: enabled, not restarted, not disabled",
      (r.returncode, pos(t, "systemctl enable docker") >= 0, [ln for ln in t if "disable" in ln or "systemd-run" in ln]), (0, True, []))
reset()
behave("dpkg", 'case "$1" in --compare-versions) exit 1;; esac')
behave("docker", 'case "$1 $2" in "ps -q") echo abc123;; "version -f") echo 27.0.0;; esac')
r = srv("docker_apply", pre="helper() { return 0; }")
check("an old Docker with running containers is not upgraded under them",
      (r.returncode, "run again" in r.stderr, [ln for ln in traced() if ln.startswith(("apt", "curl"))]), (1, True, []))
reset()
behave("systemctl", 'case "$*" in "is-enabled --quiet docker") exit 0;; esac')
r = srv('docker_check && echo DONE; echo "${SUM_TODO[*]}"', pre='helper() { echo "network 172.17.0.0/16 covers 172.17.0.5"; return 1; }')
check("a running Docker over an SSH client is reported, not 'fixed' by stopping it", ("DONE" in r.stdout, "172.17.0.5" in r.stdout), (True, True))

# code that the installer did not put there is not overwritten
shutil.rmtree(tmp + "/app2", ignore_errors=True)
shutil.rmtree(tmp + "/state", ignore_errors=True)
put(tmp + "/app2/ops/provision_stack.sh", "old\n")
r = srv("code_apply", pre="helper() { :; }")
check("an app folder the installer did not write needs UPDATE_CODE=yes", (r.returncode, "UPDATE_CODE" in r.stderr), (1, True))
r = srv("code_apply && echo COPIED", pre="helper() { :; }; id() { echo 1234; }", answers={"UPDATE_CODE": "yes"})
check("UPDATE_CODE=yes copies and notes the copy as the installer's", ("COPIED" in r.stdout, os.path.exists(tmp + "/state/server.code")), (True, True))
r = srv("code_in_use || echo free")
check("its own unfinished copy may be copied again", "free" in r.stdout)
put(tmp + "/app2/stacks/demo/.env", "A=1\n")
r = srv("code_in_use && echo used")
check("but not once a stack exists", "used" in r.stdout)

# containers and virtual machines the firewall would cut off
reset()
behave("docker", f'case "$1" in ps) echo c1;; inspect) cat {tmp}/other;; esac')
put(tmp + "/other", "/site|web|0.0.0.0:8080 \n")
behave("systemctl", 'case "$*" in *docker-user-fw*) exit 3;; esac')
r = srv("fw_others_check; echo went-on")
check("another container's published port stops the install, by name",
      (r.returncode, "site (port 8080)" in r.stderr, "FIREWALL_CUTS_OTHERS" in r.stderr, "went-on" in r.stdout), (1, True, True, False))
r = srv("fw_others_check; echo went-on", answers={"FIREWALL_CUTS_OTHERS": "yes"})
check("unless the answers accept it", "went-on" in r.stdout)
for harmless in ("/db|web|127.0.0.1:5432 \n", "/stack-demo-web|stack-demo|192.0.2.10:3001 \n", "/w|web|\n"):
    put(tmp + "/other", harmless)
    r = srv("fw_others_check; echo went-on")
    check(f"not cut off, not refused: {harmless.strip()}", "went-on" in r.stdout)
reset()
behave("systemctl", 'case "$*" in *docker-user-fw*) exit 3;; esac')
behave("ip", 'echo "3: virbr0: <BROADCAST> mtu 1500"')
r = srv("fw_others_check")
check("virtual machines behind a bridge stop it too", (r.returncode, "virbr0" in r.stderr), (1, True))

# a settings file written by hand, without GUEST_DNS, passes its check
RULES_OK = ('case "$2" in DOCKER-USER) printf -- "-A DOCKER-USER -s 172.28.0.0/16 -d 10.0.0.0/8 -j DROP\\n-A DOCKER-USER -j DROP\\n";; '
            'INPUT) echo "-A INPUT -s 172.28.0.0/16 -j DROP";; esac')
reset()
behave("iptables", RULES_OK)
put(tmp + "/fw.conf", "LAN_CIDR=192.0.2.0/24\nEDGE_IP=192.0.2.5\n")
r = srv('fw_rules_check && echo DONE || echo "$WHY"', pre="fw_resolvers() { echo 192.0.2.53; }")
check("own settings without GUEST_DNS: no name server rule is demanded", r.stdout.strip(), "DONE")
put(tmp + "/fw.conf", "LAN_CIDR=192.0.2.0/24\nEDGE_IP=192.0.2.5\nGUEST_DNS=(host)\n")
r = srv('fw_rules_check && echo DONE || echo "$WHY"', pre="fw_resolvers() { echo 192.0.2.53; }")
check("with GUEST_DNS=(host) the rule is demanded", "name server" in r.stdout)

# the rollback puts back both chains, quoted comments included, and the previous files
reset("disarmed")
fake_timers()
put(tmp + "/fw.conf", "LAN_CIDR=10.9.0.0/16\n")
put(tmp + "/sbin/fw.sh", "old script\n")
behave("iptables", 'case "$*" in "-S INPUT") printf -- "-P INPUT DROP\\n-A INPUT -p tcp --dport 22 -m comment --comment \\"two words\\" -j ACCEPT\\n";; '
                   '"-S DOCKER-USER") printf -- "-N DOCKER-USER\\n-A DOCKER-USER -j RETURN\\n";; esac')
r = srv("fw_apply", pre="ssh_reachable() { return 0; }; fw_rules_check() { return 1; }")
saved = open(tmp + "/state/fw-before.rules").read() if os.path.exists(tmp + "/state/fw-before.rules") else ""
t = traced()
check("rollback: the old INPUT and DOCKER-USER rules are restored in one commit",
      (saved, pos(t, "iptables-restore --noflush " + tmp + "/state/fw-before.rules") >= 0),
      ('*filter\n:DOCKER-USER - [0:0]\n-F INPUT\n-A DOCKER-USER -j RETURN\n-A INPUT -p tcp --dport 22 -m comment --comment "two words" -j ACCEPT\nCOMMIT\n', True))
check("rollback: the previous firewall script and settings are put back",
      (pos(t, f"install -m 755 {tmp}/state/fw-before.fw.sh {tmp}/sbin/fw.sh") >= 0,
       pos(t, f"install -m 644 {tmp}/state/fw-before.fw.conf {tmp}/fw.conf") >= 0), (True, True))

# "closed to the assistant" is claimed only for a port that answers this host
reset()
r = srv('net_proof c example.org; printf "%s\\n" "${SUM_OK[@]}" "${SUM_SKIP[@]}"')
check("no SSH server: nothing is claimed about it", ("is closed" in r.stdout, "was not tested" in r.stdout), (False, True))
banner = socket.socket()
banner.bind(("127.0.0.1", 0))
banner.listen(8)
port = banner.getsockname()[1]


def banners():
    while True:
        try:
            c = banner.accept()[0]
        except OSError:
            return
        c.sendall(b"SSH-2.0-x\r\n")
        c.close()


threading.Thread(target=banners, daemon=True).start()
reset()
behave("ss", f'echo "LISTEN 0 128 0.0.0.0:{port} 0.0.0.0:* users:((\\"sshd\\",pid=1,fd=3))"')
r = srv('net_proof c example.org; printf "%s\\n" "${SUM_OK[@]}"')
check("the port sshd really listens on is the one probed from inside",
      (f"127.0.0.1:{port}" in "\n".join(traced()), "is closed to the assistant" in r.stdout), (True, True))
banner.close()

# the waker is restarted when its code changes
for u in ("ops/wake/aibridge-waker.service", "ops/ops-alert@.service"):
    put(f"{tmp}/app2/{u}", "u\n")
    put(f"{tmp}/home2/.config/systemd/user/{os.path.basename(u)}", "u\n")
put(tmp + "/app2/ops/wake/stacks.json", '{"stacks": []}')
put(tmp + "/app2/ops/wake/waker.py", "1\n")
reset()
r = srv('waker_apply; waker_check && echo DONE; echo 2 > "$APP/ops/wake/waker.py"; waker_check || echo "$WHY"', pre="sleep() { :; }")
check("waker: done with the code it was started with, not after that code changes",
      ("DONE" in r.stdout, "not started with this code" in r.stdout), (True, True))
for rel in ("aibridge_lang.py", "locales/es/waker.json"):
    put(f"{tmp}/app2/{rel}", "1\n")
    r = srv(f'waker_apply; waker_check && echo DONE; echo 2 > "$APP/{rel}"; waker_check || echo "$WHY"', pre="sleep() { :; }")
    check(f"waker: nor after {rel}, which it keeps in memory, changes",
          ("DONE" in r.stdout, "not started with this code" in r.stdout), (True, True))
shutil.rmtree(tmp + "/app2/locales"), os.remove(tmp + "/app2/aibridge_lang.py")

# the stack: images, compose files, language and public name
put(tmp + "/app2/stacks/demo/.env", "LAN_IP=192.0.2.10\nPUBLIC_HOST=a.example.org\nSTT_LANG=es\n")
put(tmp + "/app2/stacks/demo/gateways/stt-lang", "es\n")
put(tmp + "/app2/stacks/demo/credentials.txt", "")
put(tmp + "/app2/stacks/docker-compose.stack.yml", "x\n")
put(tmp + "/app2/ops/wake/stacks.json", '{"stacks": [{"front": "stack-demo-web"}]}')
FAKE_IMAGES = (f'case "$*" in "image inspect"*) echo sha256:new;; *.Config.Image*) echo img:latest;; '
               f'*"{{{{.Image}}}}"*) cat {tmp}/running;; esac')
STK = f'helper() {{ python3 -I {HERE}/server_helper.py "$@"; }}; mkdir -p "$STATE_DIR"; stack_inputs_hash > "$STATE_DIR/stack-demo.sha"'


def stack_why(answers=None, running="sha256:new", pre=""):
    reset()
    behave("docker", FAKE_IMAGES)
    put(tmp + "/running", running + "\n")
    return srv('stack_check && echo DONE || echo "$WHY"', pre=STK + pre, answers=answers).stdout.strip()


check("stack: up to date is done", stack_why(), "DONE")
check("stack: a container on an older image is not", "image built now" in stack_why(running="sha256:old"))
check("stack: changed compose files are not", "compose" in stack_why(pre='; echo y >> "$APP/stacks/docker-compose.stack.yml"'))
check("stack: another PUBLIC_HOST in the answers is applied", "PUBLIC_HOST" in stack_why({"PUBLIC_HOST": "b.example.org"}))
check("stack: another STACK_LANG too", "STACK_LANG" in stack_why({"STACK_LANG": "ru"}))
check("stack: the same values are done", stack_why({"STACK_LANG": "es", "PUBLIC_HOST": "a.example.org"},
                                                   pre='; echo es > "$STATE_DIR/stack-demo.lang"'), "DONE")
os.remove(tmp + "/state/stack-demo.lang")
check("stack: not while the assistant and the waker were not started in that language",
      "not started in es" in stack_why({"STACK_LANG": "es"}))
os.remove(tmp + "/app2/stacks/demo/gateways/stt-lang")
check("stack: not while the bot's voice notes lack that language",
      "voice notes" in stack_why({"STACK_LANG": "es"}, pre='; echo es > "$STATE_DIR/stack-demo.lang"'))
put(tmp + "/app2/stacks/demo/.env", "LAN_IP=192.0.2.10\nPUBLIC_HOST=a.example.org\nSTT_LANG=\n")
check("stack: auto needs no file for the voice notes", stack_why({"STACK_LANG": "auto"}), "DONE")


def apply_trace(answers=None):
    reset()
    srv("stack_apply", answers=answers)
    return " ".join(ln for ln in traced() if ln.startswith("runuser"))


check("a re-run does not overwrite the person's language", "--lang" in apply_trace(), False)
t = apply_trace({"STACK_LANG": "ru", "PUBLIC_HOST": "b.example.org"})
check("values named in the answers are applied to an existing stack",
      ("--lang ru" in t, "env-set stacks/demo/.env PUBLIC_HOST b.example.org" in t), (True, True))

# the summary says what was really asked and what the stack really has
NOTES = f'helper() {{ python3 -I {HERE}/server_helper.py "$@"; }}'


def notes(answers=None, env="WEB_PORT=1\nDASH_PORT=2\n", auth=None, pre=""):
    reset()
    put(tmp + "/app2/stacks/demo/.env", env)
    shutil.rmtree(tmp + "/app2/stacks/demo/persist", ignore_errors=True)
    if auth:
        put(tmp + "/app2/stacks/demo/persist/auth.json", auth)
    return srv('final_notes; printf "OK %s\\n" "${SUM_OK[@]}"; printf "OTHER %s\\n" "${SUM_SKIP[@]}" "${SUM_TODO[@]}"',
               answers=answers, pre=NOTES + pre).stdout


KEYS = {"TELEGRAM_BOT_TOKEN": TOKEN, "LLM_API_KEY": NV}
out = notes(KEYS, pre="; VERIFY=yes")
check("a key and a token that nobody was asked about are not reported as accepted", "accepted the" in out, False)
out = notes(KEYS, pre="; VERIFY=yes; TG_LIVE=1; LLM_LIVE=1")
check("asked in this run: reported", out.count("accepted the"), 2)
reset()
r = srv('VERIFY=yes; verify_live', answers={"LLM_API_KEY": NV, "LLM_PROVIDER": "nvidia"},
        pre="llm_apply() { echo ASKED; LLM_LIVE=1; }")
check("VERIFY_LIVE=yes asks the provider also when the key was already stored", "ASKED" in r.stdout)
out = notes(env="WEB_PORT=1\nDASH_PORT=2\nTELEGRAM_BOT_TOKEN=x\n", auth='{"credential_pool": {"nvidia": [{"k": 1}]}}')
check("lines left out of the answers: the bot and the key the stack has are reported as kept",
      ("no Telegram bot" in out, "no model key" in out, "bot the stack already has" in out, "(nvidia)" in out), (False, False, True, True))
out = notes()
check("a stack with neither still says so", ("no Telegram bot" in out, "no model key" in out), (True, True))
r = srv('TELEGRAM_REJECTED=1; server_exit; echo $INSTALL_RC; TELEGRAM_REJECTED=0; INSTALL_RC=0; server_exit; echo $INSTALL_RC')
check("a rejected bot token is exit code 4, not success", r.stdout.split(), ["4", "0"])

# a wrong TELEGRAM_USER_ID: the bot stays silent, so the run says what Telegram knows and which ids were ignored
UID = "100000002"                          # the configured id in these cases
said = shapes(TOKEN, TOKEN.split(":")[0], "")
check("the bot's own id as TELEGRAM_USER_ID is refused", ("TELEGRAM_USER_ID" in said, "A" * 35 in said), (True, False))

app5 = tmp + "/app5"
put(app5 + "/install/server_helper.py", open(HERE + "/server_helper.py", encoding="utf-8").read())


def in_app5(fn, stdin=TOKEN + "\n"):
    """fn() in a throwaway app folder with the token on stdin: (its result, what it printed)."""
    cwd, stdin_was = os.getcwd(), sys.stdin
    os.chdir(app5)
    sys.stdin = io.StringIO(stdin)
    try:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            r = fn()
    finally:
        os.chdir(cwd)
        sys.stdin = stdin_was
    return r, out.getvalue()


def has_bot(allowed):
    """The stack, the waker and the container as S17 leaves them, the container allowing `allowed`."""
    reset()
    put(app5 + "/stacks/demo/.env", f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_ALLOWED_USERS={UID}\n")
    put(app5 + "/ops/wake/stacks.json", '{"stacks": [{"name": "demo", "telegram_env": "x"}]}')
    put(tmp + "/inspect", json.dumps([f"TELEGRAM_BOT_TOKEN={TOKEN}", f"TELEGRAM_ALLOWED_USERS={allowed}"]))
    behave("docker", f"cat {tmp}/inspect")
    return refuses(lambda: in_app5(lambda: h.telegram_state("demo", UID)))


check("bot state: a container that still allows the old id is not done", "not recreated" in has_bot("100000009"))
check("bot state: with the id of the answers in the container it is done", has_bot(UID), "")


def blocked(sec, user, chat):
    return (f"2026-01-01 00:00:{sec:02d},000 WARNING plugins.platforms.telegram.adapter: "
            f"[Telegram] Blocked unauthorized user {user} in chat {chat}\n")


def owner(live, known=None, env="", state='{"tg_ignored": [100000004]}', logs=None):
    """h.telegram_owner with a fake `docker logs` and a fake getChat. -> (printed, getChat calls, return value)"""
    reset()
    put(app5 + "/stacks/demo/.env", env)
    if state is None:
        with contextlib.suppress(FileNotFoundError):
            os.remove(app5 + "/ops/wake/demo.state.json")
    else:
        put(app5 + "/ops/wake/demo.state.json", state)
    put(tmp + "/dlogs", logs if logs is not None else
        blocked(0, 100000003, 100000003) + blocked(1, 100000005, -1000000000001) + blocked(2, UID, UID)
        + f"2026-01-01 00:00:03,000 INFO gateway.run: inbound message: msg='{blocked(3, 100000006, 100000006).strip()}'\n")
    behave("docker", f'case "$1" in logs) cat {tmp}/dlogs >&2;; esac')
    calls = []

    def getchat(token, chat_id):
        calls.append((token, chat_id))
        return known

    rc, out = in_app5(lambda: h.telegram_owner("demo", UID, live, check=getchat))
    return out, calls, rc


out, calls, rc = owner("yes", False)
check("owner: an id Telegram has no chat for, and the private ids that were ignored (not a group, not the configured one, "
      "not a quoted line)", (out.splitlines(), calls, rc),
      (["owner=not-seen", "ignored=100000003 100000004"], [(TOKEN, UID)], 0))
check("owner: the log is read from docker, the token reaches no output or command line",
      ("docker logs --tail 20000 stack-demo-hermes" in traced(), TOKEN in out + "\n".join(traced())), (True, False))
check("owner: a chat Telegram knows needs no list", owner("yes", True)[0].splitlines(), ["owner=seen", "ignored="])
out, calls, rc = owner("no", False)
check("owner: without VERIFY_LIVE Telegram is not asked, the ids are still listed",
      (out.splitlines(), calls), (["owner=unknown", "ignored=100000003 100000004"], []))
out, calls, rc = owner("yes", False, env="TELEGRAM_API_ID=1\n")
check("owner: a bot on a Local Bot API server is never asked about at the cloud",
      (out.splitlines()[0], calls), ("owner=unknown", []))
check("owner: no answer from Telegram is unknown", owner("yes", None)[0].splitlines()[0], "owner=unknown")
for label, state in (("no state file", None), ("a broken one", "{"), ("another shape", '{"tg_ignored": "100000004"}'),
                     ("a list", "[1]"), ("not ids", '{"tg_ignored": [true, "100000004", -100000004, 7]}')):
    out, calls, rc = owner("no", state=state, logs="")
    check(f"owner, {label}: nothing listed, no failure", (out.splitlines(), rc), (["owner=unknown", "ignored="], 0))
out = owner("no", state=None, logs="".join(blocked(i, 100000010 + i, 100000010 + i) for i in range(8)) * 2)[0]
check("owner: each id once, the last five", out.splitlines()[1], "ignored=" + " ".join(str(100000013 + i) for i in range(5)))
many = json.dumps({"tg_ignored": [100000020 + i for i in range(8)]})
out = owner("no", state=many, logs=blocked(0, 100000003, 100000003))[0]
check("owner: a full record of the waker does not push out the id only the log has",
      out.splitlines()[1], "ignored=100000003 " + " ".join(str(100000023 + i) for i in range(5)))
again = [100000010, *range(100000011, 100000017), 100000010]
out = owner("no", state=None, logs="".join(blocked(i, u, u) for i, u in enumerate(again)))[0]
check("owner: who wrote again last is kept", out.splitlines()[1],
      "ignored=" + " ".join(map(str, [*range(100000013, 100000017), 100000010])))
reset()
put(app5 + "/ops/wake/demo.state.json", '{"tg_ignored": [100000004]}')
behave("docker", "echo 'Error: No such container' >&2; exit 1")
rc, out = in_app5(lambda: h.main(["telegram-owner", "demo", UID, "no"]))
check("owner: the command the installer calls, also when there is no container", (rc, out.splitlines()),
      (0, ["owner=unknown", "ignored=100000004"]))

OWNER_KEYS = {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_USER_ID": UID}


def said_owner(report, rc=0, keys=OWNER_KEYS):
    """The summary when the helper reports `report`. -> (OK lines, other lines, output, trace)"""
    fake = (f'; in_app() {{ [ "$(cat)" != "$(ans TELEGRAM_BOT_TOKEN)" ] || echo token-on-stdin >> {TRACE}; '
            f'echo "in_app $*" >> {TRACE}; printf "%b" \'{report}\'; return {rc}; }}')
    out = notes(keys, pre=fake)
    lines = out.splitlines()
    return ([x for x in lines if x.startswith("OK ")], "\n".join(x for x in lines if x.startswith("OTHER ")), out, traced())


ok_lines, todo, out, t = said_owner("owner=not-seen\\nignored=100000003\\n")
check("summary: an id that never opened the bot names the ignored one and what to change",
      all(x in todo for x in ("100000003", "TELEGRAM_USER_ID", "@userinfobot", "never opened")))
check("summary: the helper gets the stack, the id and VERIFY_LIVE, the token on stdin only",
      ([x for x in t if x.startswith("in_app ")], "token-on-stdin" in t, TOKEN in out + "\n".join(t)),
      ([f"in_app python3 -B install/server_helper.py telegram-owner demo {UID} no"], True, False))
ok_lines, todo, out, t = said_owner("owner=unknown\\nignored=100000003 100000004\\n")
check("summary: ignored ids when Telegram was not asked", ("100000003 100000004" in todo, "TELEGRAM_USER_ID" in todo,
      "never opened" in todo, "press Start" in todo), (True, True, False, False))
ok_lines, todo, out, t = said_owner("owner=seen\\nignored=\\n")
check("summary: a chat Telegram knows is an OK line and asks for nothing",
      (any("Telegram knows a chat" in x for x in ok_lines), "press Start" in todo, "ignored" in todo), (True, False, False))
for label, report, rc in (("nothing ignored", "owner=not-seen\\nignored=\\n", 0), ("the report failed", "", 1)):
    ok_lines, todo, out, t = said_owner(report, rc)
    check(f"summary, {label}: press Start, and run again if it does not answer",
          (bool(ok_lines), "press Start" in todo, "run this same command again" in todo), (True, True, True))
reset()
put(app5 + "/stacks/demo/.env", "")
put(app5 + "/ops/wake/demo.state.json", '{"tg_ignored": [100000004]}')
behave("docker", f'case "$1" in logs) cat {tmp}/dlogs >&2;; esac')
put(tmp + "/dlogs", blocked(0, 100000003, 100000003))
r = srv('telegram_owner_note; printf "%s\\n" "${SUM_TODO[@]}"', answers=OWNER_KEYS,
        pre=f'in_app() {{ ( cd {app5} && "$@" ); }}')
check("summary: with the real helper, from the container's log and the waker's record",
      (r.returncode, "100000003 100000004" in r.stdout, TOKEN in r.stdout + r.stderr + "\n".join(traced())), (0, True, False))

# credentials.txt tells the truth after the bot and the key were added
cred = put(tmp + "/c/credentials.txt", "Stack for: demo\nWeb UI (give THIS to the edge VM):  http://1:2      public name: https://demo.home.arpa\n"
           "  login:   a@b   password: keepme\nLLM key: NONE: the person adds their own on the keys page (/keys/)\n"
           "Telegram: not enabled (optional)\n", 0o600)
put(tmp + "/c/.env", "LAN_IP=127.0.0.1\nWEB_PORT=3001\nTELEGRAM_BOT_TOKEN=x\n")
put(tmp + "/c/persist/auth.json", '{"credential_pool": {"nvidia": [{"k": 1}]}}')
h.credentials_fix(tmp + "/c", "")
text = open(cred).read()
check("credentials.txt: key, bot and address as they are, logins kept, no words of another setup",
      ("keepme" in text, "stored in the stack (nvidia)" in text, "Telegram: enabled" in text, "edge VM" in text, "home.arpa" in text,
       os.stat(cred).st_mode & 0o777), (True, True, True, False, False, 0o600))

# an SSH login from the machine's own address is not a client that could be lost
reset()
behave("ip", '''case "$*" in *"addr show"*) echo '[{"ifname": "eth0", "addr_info": [{"local": "192.0.2.10", "prefixlen": 24}]}]';; *) echo "[]";; esac''')
behave("journalctl", 'printf "Accepted publickey for a from 192.0.2.10 port 5 ssh2\\nAccepted publickey for a from 198.51.100.7 port 6 ssh2\\n"')
peers = h.ssh_peers()
check("own address left out of the SSH peers, others kept", ("192.0.2.10" in peers, "198.51.100.7" in peers), (False, True))

# a filled answers file is never committed, copied or accepted inside the code
put(src + "/aibridge/install/answers", "LLM_API_KEY=x\n")
put(src + "/aibridge/answers.server", "LLM_API_KEY=x\n")
put(src + "/aibridge/install/answers.server.example", "ROLE=server\n")
got = h.source_files(src)
check("answers files are never copied, the examples are",
      ([f for f in got if "answers" in f]), ["aibridge/install/answers.server.example"])
ignore = open(os.path.dirname(APP) + "/.gitignore").read().splitlines() if os.path.exists(os.path.dirname(APP) + "/.gitignore") else None
if ignore is not None:
    check("git ignores answers files and keeps the examples", {"answers", "answers.*", "!answers.*.example"} <= set(ignore))
for name in ("install.sh", "lib.sh", "role_server.sh"):
    put(f"{tmp}/copy/aibridge/install/{name}", open(f"{HERE}/{name}").read())
inside = put(tmp + "/copy/aibridge/install/answers", good, 0o600)
r = complete(subprocess.run(["bash", tmp + "/copy/aibridge/install/install.sh", "--answers", inside, "--dry-run"],
                            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60))
check("an answers file inside the code folders is refused", (r.returncode, "outside the code folders" in r.stderr), (1, True))

# docker-user-fw.sh: the wakers, and the rules that are there before Docker
r, rules = firewall("")
ipt = open(tmp + "/ipt").read()
check("the wakers' port is shut to everything outside the stacks' range",
      "-I INPUT 1 ! -s 172.28.0.0/16 -d 172.28.0.0/16 -p tcp --dport 3099 -j DROP" in ipt)


def early(has_drop):
    reset("restored", "ipt")
    behave("iptables-restore", f"cat > {tmp}/restored; exit 0")
    behave("iptables", f'case "$1" in -D) exit 1;; -S) exit 0;; -C) exit {0 if has_drop else 1};; esac; echo "$*" >> {tmp}/ipt')
    put(tmp + "/conf", "LAN_CIDR=192.0.2.0/24\nEDGE_IP=192.0.2.5\n")
    r = complete(subprocess.run(["bash", APP + "/docker-user-fw.sh", "--early"], capture_output=True, text=True, timeout=60,
                                env={**SANDBOX_ENV, "AIBRIDGE_FW_CONF": tmp + "/conf", "AIBRIDGE_FW_RESOLV": tmp + "/resolv"}))
    return r, open(tmp + "/restored").read(), open(tmp + "/ipt").read()


r, restored, ipt = early(False)
check("--early: both chains get their rules and Docker is not asked anything",
      (r.returncode, "-A DOCKER-USER -j DROP" in restored, "-I INPUT 1 -s 172.28.0.0/16 -j DROP" in ipt,
       [ln for ln in traced() if ln.startswith("docker")]), (0, True, True, []))
r, restored, ipt = early(True)
check("--early again does not move the DROP above the wakers' openings", "-I INPUT 1 -s 172.28.0.0/16 -j DROP" in ipt, False)
unit = open(APP + "/docker-user-fw-early.service").read()
check("the early unit is ordered before Docker and Docker requires it",
      all(x in unit for x in ("Before=docker.service", "RequiredBy=docker.service", "docker-user-fw.sh --early")))

# ==================== the GPU host (GPU_ADDR, GPU_GATE_TOKEN) ====================
GTOK = "gate-token-" + "c3" * 12            # synthetic
GPU = {"GPU_ADDR": "192.0.2.20", "GPU_GATE_TOKEN": GTOK}
GPU_ANS = "".join(f"{k}={v}\n" for k, v in GPU.items())

reset()
for label, extra, named in (("an address without the token", "GPU_ADDR=192.0.2.20\n", "GPU_GATE_TOKEN"),
                            ("a token without the address", f"GPU_GATE_TOKEN={GTOK}\n", "GPU_ADDR"),
                            ("a name instead of an address", f"GPU_ADDR=gpu.lan\nGPU_GATE_TOKEN={GTOK}\n", "GPU_ADDR"),
                            ("the loopback address", f"GPU_ADDR=127.0.0.1\nGPU_GATE_TOKEN={GTOK}\n", "GPU_ADDR"),
                            ("an address of the stacks' range", f"GPU_ADDR=172.28.1.5\nGPU_GATE_TOKEN={GTOK}\n", "GPU_ADDR"),
                            ("a short token", "GPU_ADDR=192.0.2.20\nGPU_GATE_TOKEN=tiny-secret\n", "GPU_GATE_TOKEN does not"),
                            ("a token with a space", "GPU_ADDR=192.0.2.20\nGPU_GATE_TOKEN=not a gate token at all\n", "GPU_GATE_TOKEN does not")):
    r = install(good + extra)
    check(f"GPU keys, {label}: refused before the first step, the token not shown",
          (r.returncode, named in r.stderr, "[S01]" in r.stdout,
           any(s in r.stdout + r.stderr for s in (GTOK, "tiny-secret", "not a gate token"))), (1, True, False, False))

# ---------- the master list: merged, never replaced ----------
BY = "_written_by"
ENTRY = {"addr": "192.0.2.20", "stt": 8620, "gate_port": 8700, "gate_token": GTOK}
first = h.gpu_merge({}, "demo", "192.0.2.20", GTOK)
check("an empty master gets the host and the stack in BOTH lists",
      (first["hosts"]["gpu"], first["stacks"]["demo"]), ({**ENTRY, BY: "aibridge/install"}, {"gpu": ["gpu"], "voice": ["gpu"]}))
check("merging again changes nothing", h.gpu_merge(first, "demo", "192.0.2.20", GTOK), first)
hand = {"_comment": "c", "hosts": {"other": {"addr": "192.0.2.30", "tts": 8640}},
        "stacks": {"demo": {"gpu": ["other"], "voice": ["other"], "lang": "es"}, "b": {"voice": ["other"]}}}
kept = copy.deepcopy(hand)
out = h.gpu_merge(hand, "demo", "192.0.2.20", GTOK)
check("what an operator wrote stays, the GPU host is added after it",
      (out["hosts"]["other"], out["stacks"]["b"], out["stacks"]["demo"], out["_comment"], hand),
      (kept["hosts"]["other"], {"voice": ["other"]}, {"gpu": ["other", "gpu"], "voice": ["other", "gpu"], "lang": "es"}, "c", kept))
out = h.gpu_merge({"hosts": {"gpu": {"addr": "192.0.2.20", "tts": 8640}}}, "demo", "192.0.2.20", GTOK)
check("a host written by hand only gets what it lacks", out["hosts"]["gpu"], {**ENTRY, "tts": 8640})
said = refuses(lambda: h.gpu_merge({"hosts": {"gpu": {"addr": "192.0.2.99", "gate_token": "their-own-token-123456"}}},
                                   "demo", "192.0.2.20", GTOK))
check("one that disagrees is not overwritten: the keys are named, no value is",
      ("addr" in said, "gate_token" in said, "their-own" in said, GTOK in said), (True, True, False, False))
out = h.gpu_merge({"hosts": {"gpu": {**ENTRY, "addr": "192.0.2.21", "tts": 8640, BY: "aibridge/install"}}}, "demo",
                  "192.0.2.20", GTOK)
check("the installer's own entry follows the answers and keeps the rest",
      (out["hosts"]["gpu"]["addr"], out["hosts"]["gpu"]["tts"]), ("192.0.2.20", 8640))
check("a master of another shape is refused", "shape" in refuses(lambda: h.gpu_merge({"hosts": []}, "demo", "192.0.2.20", GTOK)))

# ---------- step S19 for real: helper and ops/gateways_sync.py in a throwaway app folder ----------
app3 = tmp + "/app3"
for rel in ("install/server_helper.py", "ops/gateways_sync.py"):
    put(f"{app3}/{rel}", open(f"{APP}/{rel}", encoding="utf-8").read())
put(app3 + "/stacks/demo/.env", "STACK_SUBNET=172.28.3.0/24\n")
put(app3 + "/ops/gateways.json", json.dumps({"hosts": {"other": {"addr": "192.0.2.30", "tts": 8640}},
                                            "stacks": {"demo": {"voice": ["other"]}}}), 0o600)
before = open(app3 + "/ops/gateways.json").read()
IN_APP = f'APP={app3}; in_app() {{ echo "in_app $*" >> {TRACE}; ( cd "$APP" && "$@" ); }}'
S19 = 'step S19 "GPU host" gpu_check gpu_apply'
reset("srvlog")
r = srv(S19, pre=IN_APP, answers=GPU)
master = json.load(open(app3 + "/ops/gateways.json"))
bot = json.load(open(app3 + "/stacks/demo/gateways/gateways.json"))
voice = json.load(open(app3 + "/stacks/demo/voice/gateways.json"))
check("S19 registers the host: voice notes get its speech to text and its gate",
      (r.returncode, master["stacks"]["demo"], bot["stt"], bot["gates"]["gpu"]),
      (0, {"voice": ["other", "gpu"], "gpu": ["gpu"]}, [{"name": "gpu", "url": "http://192.0.2.20:8620"}],
       {"url": "http://192.0.2.20:8700", "token": GTOK}))
check("and the web page's voice gets it too", [(e["name"], e["url"]) for e in voice["stt"]], [("gpu", "http://192.0.2.20:8620")])
baks = [n for n in os.listdir(app3 + "/ops") if n.startswith("gateways.json.bak-")]
check("the master stays private, the previous one is kept",
      (os.stat(app3 + "/ops/gateways.json").st_mode & 0o777, len(baks), open(f"{app3}/ops/{baks[0]}").read() if baks else "",
       os.stat(f"{app3}/ops/{baks[0]}").st_mode & 0o777 if baks else 0), (0o600, 1, before, 0o600))
seen = r.stdout + r.stderr + open(tmp + "/srvlog").read() + "\n".join(traced())
check("the gate token reaches no screen, log or command line", (GTOK in seen, "gpu-register demo 192.0.2.20" in seen), (False, True))
r = srv(S19, pre=IN_APP, answers=GPU)
check("a second run changes nothing", ("already done" in r.stdout,
      len([n for n in os.listdir(app3 + "/ops") if n.startswith("gateways.json.bak-")])), (True, 1))
os.remove(app3 + "/stacks/demo/voice/gateways.json")
r = srv(S19, pre=IN_APP, answers=GPU)
check("a stack file that is missing is written again", (r.returncode, os.path.exists(app3 + "/stacks/demo/voice/gateways.json")),
      (0, True))
reset()
srv("gpu_call gpu-state || true", answers=GPU)
check("as the service account too, the token is not an argument",
      (GTOK in "\n".join(traced()), any(ln.startswith("runuser") and "gpu-state demo" in ln for ln in traced())), (False, True))

# ---------- the firewall: the stack -> the GPU host ----------
put(tmp + "/app2/stacks/demo/.env", "STACK_SUBNET=172.28.3.0/24\n")
LAN = "NET_LAN_CIDR=192.0.2.0/24; NET_EDGE_IP=127.0.0.1"
PINS = ['  "172.28.3.0/24 192.0.2.20 8620"', '  "172.28.3.0/24 192.0.2.20 8700"']


def pins_of(text):
    return [ln for ln in text.splitlines() if ln.startswith('  "')]


def apply_fw(answers=None, pre=LAN, checks="fw_rules_check() { return 0; }"):
    reset("disarmed")
    fake_timers()
    return srv("fw_apply", pre=f"{pre}; ssh_reachable() {{ return 0; }}; {checks}", answers=answers)


def saved_pins():
    path = tmp + "/state/gpu-pinholes"
    return open(path).read().splitlines() if os.path.exists(path) else []


reset("fw.conf", "state/gpu-pinholes")
r = srv("fw_conf_wanted", pre=LAN)
plain = r.stdout
check("without GPU_ADDR the settings file is what it was", plain.splitlines()[1:],
      ["LAN_CIDR=192.0.2.0/24", "EDGE_IP=127.0.0.1",
       "# the name servers this machine uses may be private addresses; the stacks may ask them (port 53 only)",
       "GUEST_DNS=(host)"])
r = apply_fw(GPU)
conf = open(tmp + "/fw.conf").read()
check("with it, the stack's subnet may reach the gate and speech to text", (r.returncode, pins_of(conf)), (0, PINS))
reset("restored", "ipt")
behave("iptables-restore", f"cat > {tmp}/restored; exit 0")
behave("iptables", 'case "$1" in -D) exit 1;; -S) exit 0;; esac')
r = complete(subprocess.run(["bash", APP + "/docker-user-fw.sh"], capture_output=True, text=True, timeout=60,
                            env={**SANDBOX_ENV, "AIBRIDGE_FW_CONF": tmp + "/fw.conf", "AIBRIDGE_FW_RESOLV": tmp + "/resolv"}))
rules = open(tmp + "/restored").read().splitlines()
allow = [f"-A DOCKER-USER -s 172.28.3.0/24 -d 192.0.2.20 -p tcp --dport {p} -j RETURN" for p in (8700, 8620)]
check("docker-user-fw.sh opens those two ports before the stacks' drops",
      r.returncode == 0 and all(a in rules and rules.index(a) < rules.index("-A DOCKER-USER -s 172.28.0.0/16 -d 10.0.0.0/8 -j DROP")
                                for a in allow))
r = srv("fw_conf_wanted", pre=LAN)
check("leaving the keys out later does not close them", pins_of(r.stdout), PINS)
r = apply_fw({**GPU, "GPU_ADDR": "192.0.2.21"})
check("a new address of the GPU host replaces the old one", pins_of(open(tmp + "/fw.conf").read()),
      [p.replace(".20 ", ".21 ") for p in PINS])
put(tmp + "/app2/stacks/demo/.env", "STACK_SUBNET=172.28.4.0/24\n")
apply_fw(GPU)
check("another stack's openings stay", len(pins_of(open(tmp + "/fw.conf").read())), 4)
saved = saved_pins()
put(tmp + "/app2/stacks/demo/.env", "STACK_SUBNET=172.28.5.0/24\n")
r = apply_fw(GPU, checks="fw_rules_check() { return 1; }")
check("a change that was rolled back is not remembered", (r.returncode != 0, saved_pins()), (True, saved))
put(tmp + "/app2/stacks/demo/.env", "STACK_SUBNET=$(touch " + tmp + "/ran)\n")
reset("state/gpu-pinholes")
r = srv("fw_conf_wanted", pre=LAN, answers=GPU)
check("a subnet that is not one never reaches the file root reads", (r.stdout == plain, os.path.exists(tmp + "/ran")), (True, False))
put(tmp + "/app2/stacks/demo/.env", "STACK_SUBNET=172.28.3.0/24\n")

# the loaded rules are checked too
CHAIN = ["-A DOCKER-USER -s 172.28.0.0/16 -d 10.0.0.0/8 -j DROP"]
CHAIN += [f"-A DOCKER-USER -s 172.28.3.0/24 -d 192.0.2.20/32 -p tcp -m tcp --dport {p} -j RETURN" for p in (8700, 8620)]
apply_fw(GPU)


def rules_why(chain):
    reset()
    put(tmp + "/chain", "".join(c + "\n" for c in chain + ["-A DOCKER-USER -j DROP"]))
    behave("iptables", f'case "$2" in DOCKER-USER) cat {tmp}/chain;; INPUT) echo "-A INPUT -s 172.28.0.0/16 -j DROP";; esac')
    return srv('fw_rules_check && echo DONE || echo "$WHY"', pre="fw_resolvers() { :; }").stdout.strip()


check("rules with the openings pass", rules_why(CHAIN), "DONE")
check("an opening that is not loaded is named", "192.0.2.20 port 8620" in rules_why(CHAIN[:2]))

# a settings file written by hand is not rewritten: what it lacks is said
reset("state/gpu-pinholes")
own = "LAN_CIDR=10.9.0.0/16\nEDGE_IP=192.0.2.5\n"
put(tmp + "/fw.conf", own)
apply_fw(GPU)
r = srv('gpu_fw_note; printf "%s\\n" "${SUM_TODO[@]}"', answers=GPU)
check("own firewall file: kept, and both missing lines are named",
      (open(tmp + "/fw.conf").read(), all(p.strip() in r.stdout for p in PINS)), (own, True))
put(tmp + "/fw.conf", own + 'GUEST_PINHOLES=(\n  "172.28.3.0/24  192.0.2.20 8700"   # gate\n  "172.28.3.0/24 192.0.2.20 8620"\n)\n')
r = srv('gpu_fw_note', answers=GPU)
check("once it has them nothing is said", (r.returncode, r.stdout), (0, ""))

# ---------- the proof from inside the assistant ----------
PROVE = ('gpu_prove; printf "OK %s\\n" "${SUM_OK[@]}"; printf "OTHER %s\\n" "${SUM_SKIP[@]}" "${SUM_TODO[@]}"; '
         'server_exit; echo "rc=$INSTALL_RC"')


def prove(fail="", web="gpu", notes="gpu cuda"):
    """fail: which steps of the fake assistant fail (gate, say, web, notes). web, notes: who answers each transcription."""
    reset()
    behave("docker", f'''for last; do :; done
what=""
case "$last" in */etc/aibridge/gateways.json) what=gate;; http://voice:8650/*) what=web;; esac
case "$*" in *" ffmpeg "*"-i flite=text="*) what=say;; *'["gateway", "transcribe"'*) what=notes;; esac
[ -z "$what" ] || echo "probe $what" >> {tmp}/probes
case " {fail} " in *" $what "*) echo "it broke at $what" >&2; exit 1;; esac
[ "$what" != web ] || echo {web}
[ "$what" != notes ] || echo "[{notes}: 1.0s for 1.0s of audio]" ''')
    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp + "/probes")
    r = srv(PROVE, answers=GPU)
    return r, open(tmp + "/probes").read().split()[1::2]


r, probes = prove()
check("proof: the gate, then a spoken sentence (voice detection cuts a tone, so no model would run), then the web page's "
      "voice (service still stopped), then voice notes", probes, ["gate", "say", "web", "notes"])
check("and success is reported", ("speech to text on the GPU host" in r.stdout, "rc=0" in r.stdout, "FAILED" in r.stderr),
      (True, True, False))
for label, who, named in (("voice notes", {"notes": "other cpu"}, "for voice notes:"),
                          ("the web page's voice", {"web": "other"}, "for the web page's voice:"),
                          ("both", {"web": "other", "notes": "other cpu"}, "for the web page's voice and voice notes:")):
    r, probes = prove(**who)
    check(f"another host answers {label}: the GPU host is not reported as proven, it stays pending",
          ([ln for ln in r.stdout.splitlines() if ln.startswith("OK speech")], f"was not exercised {named}" in r.stdout,
           "rc=0" in r.stdout, "FAILED" in r.stderr), ([], True, True, False))
r, probes = prove("web")
check("a web voice that fails is a failed step S23 that says what to check, and the run goes on to its end",
      ("FAILED in step S23" in r.stderr, "it broke at web" in r.stderr, "BIND_ADDR" in r.stderr, "rc=1" in r.stdout, probes),
      (True, True, True, True, ["gate", "say", "web", "notes"]))
r, probes = prove("notes")
check("so do voice notes that fail", ("voice notes" in r.stderr, "rc=1" in r.stdout), (True, True))
r, probes = prove("say")
check("no test speech: a failed step that says so, and nothing is sent to be transcribed",
      ("no test speech" in r.stderr, "rc=1" in r.stdout, probes), (True, True, ["gate", "say"]))
r, probes = prove("gate")
check("a gate that does not answer: nothing else is tried", (probes, "rc=1" in r.stdout, "the gate" in r.stderr), (["gate"], True, True))


# the probes themselves, against the real voice proxy and a stand-in for the GPU host
def probe_text(name):
    return srv(f'printf %s "${name}"').stdout


class GpuBox(http.server.BaseHTTPRequestHandler):
    seen = []
    text = "1, 2, 3, 4, 5"

    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        ok = self.path != "/state" or self.headers.get("Authorization") == "Bearer " + GTOK
        self.reply(200 if ok else 401, {})

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        GpuBox.seen.append((self.path.split("?")[0], data))
        self.reply(200, {"lease": "l1", "running": True, "text": GpuBox.text})


def serve(handler):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def probe(name, *args):
    return subprocess.run([sys.executable, "-I", "-B", "-c", probe_text(name), *args], capture_output=True, text=True, timeout=60)


box, box_url = serve(GpuBox)
gpu_conf = put(tmp + "/probe.json", json.dumps({"gates": {"gpu": {"url": box_url, "token": GTOK}}}))
r = probe("GPU_GATE_PROBE", gpu_conf)
check("gate probe: passes with the right token", (r.returncode, r.stderr), (0, ""))
put(gpu_conf, json.dumps({"gates": {"gpu": {"url": box_url, "token": "another-token-0123456789"}}}))
r = probe("GPU_GATE_PROBE", gpu_conf)
check("gate probe: a wrong token is said, not shown", (r.returncode, "401" in r.stderr, "another-token" in r.stderr), (1, True, False))
spec = importlib.util.spec_from_file_location("voice_proxy", os.path.join(os.path.dirname(APP), "stt", "proxy.py"))
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)
proxy.CONF = put(tmp + "/voice.json", json.dumps({"stt": [{"name": "gpu", "url": box_url}]}))
front, front_url = serve(proxy.Handler)
wav = put(tmp + "/proof.wav", "RIFF the spoken sentence")
with contextlib.redirect_stdout(io.StringIO()):
    r = probe("GPU_WEB_PROBE", wav, front_url + "/v1/audio/transcriptions")
check("web probe: the real voice proxy takes the sentence, as it was made, to speech to text, and it says which host did it",
      (r.returncode, r.stderr, r.stdout, GpuBox.seen[-1:]), (0, "", "gpu\n", [("/transcribe", b"RIFF the spoken sentence")]))
GpuBox.text = ""
with contextlib.redirect_stdout(io.StringIO()):
    r = probe("GPU_WEB_PROBE", wav, front_url + "/v1/audio/transcriptions")
check("web probe: a GPU host that hears nothing in speech is a failure", (r.returncode, "empty" in r.stderr), (1, True))


def notes_probe(out, host="gpu cuda", rc=0):
    """The voice-notes probe with a fake `gateway` that says it heard `out`."""
    behave("gateway", f"printf '%s\\n' '{out}'\nprintf '\\n[{host}: 1.0s for 3s of audio, en]\\n' >&2\nexit {rc}")
    return probe("GPU_NOTES_PROBE", wav)


reset()
r = notes_probe("One, two, three, four, five.")
check("notes probe: asks in English and passes on who answered",
      (r.returncode, r.stdout.startswith("[gpu cuda:"), traced()), (0, True, [f"gateway transcribe {wav} en"]))
for heard in ("1, 2, 3, 4, 5.", "12345", "Won, two, tree, for, five."):
    check(f"notes probe: {heard!r} counts as heard", notes_probe(heard).returncode, 0)
for heard in ("", "Thank you.", "Someone, anyone.", "One. One. One.", "!!!!!!!!"):
    r = notes_probe(heard)
    check(f"notes probe: {heard!r} from the GPU host is a failure", (r.returncode, "did not hear" in r.stderr), (1, True))
r = notes_probe("Thank you.", host="other cpu")
check("notes probe: another host's words are not judged (the step says it was not the GPU host)",
      (r.returncode, r.stdout.startswith("[other cpu:")), (0, True))
r = notes_probe("", rc=3)
check("notes probe: a failed transcription is a failure", (r.returncode, "[gpu cuda:" in r.stderr), (1, True))
reset()
box.shutdown(), box.server_close()
with contextlib.redirect_stdout(io.StringIO()):
    r = probe("GPU_WEB_PROBE", tmp + "/proof.wav", front_url + "/v1/audio/transcriptions")
check("web probe: a GPU host that is gone is a clear failure", (r.returncode, "502" in r.stderr), (1, True))
front.shutdown(), front.server_close()

# ---------- STACK_LANG: every text of the stack, not only its speech ----------
check("language: an empty master gets the stack's", h.lang_merge({}, "demo", "es"), {"stacks": {"demo": {"lang": "es"}}})
hand = {"langs": ["en", "es"], "hosts": {"gpu": {"addr": "192.0.2.20"}}, "stacks": {"demo": {"gpu": ["gpu"]}, "b": {"lang": "es"}}}
kept = copy.deepcopy(hand)
out = h.lang_merge(hand, "demo", "ru")
check("language: a set that lacks it gets it in front, for this stack only; nothing is dropped",
      (out["stacks"]["demo"], out["langs"], out["hosts"], out["stacks"]["b"], hand),
      ({"gpu": ["gpu"], "lang": "ru", "langs": ["ru", "en", "es"]}, kept["langs"], kept["hosts"], {"lang": "es"}, kept))
check("language: a set that has it stays", "langs" in h.lang_merge(hand, "demo", "es")["stacks"]["demo"], False)
check("language: merging again changes nothing", h.lang_merge(out, "demo", "ru"), out)
check("language: a master of another shape is refused", "shape" in refuses(lambda: h.lang_merge({"stacks": []}, "demo", "es")))

t = apply_trace({"STACK_LANG": "ru"})
check("language: written and synced before the assistant starts",
      0 <= t.find("lang-register demo ru") < t.find("ops/gateways_sync.py") < t.find("ops/provision_stack.sh"))
check("language: auto sets no text language", "lang-register" in apply_trace({"STACK_LANG": "auto"}), False)

# step S15 for real: helper, ops/gateways_sync.py and ops/wake/stacks_add.py; a stand-in for ops/provision_stack.sh
app4 = tmp + "/app4"
for rel in ("install/server_helper.py", "ops/gateways_sync.py", "ops/credproxy.py", "ops/wake/stacks_add.py", "ops/openwebui_setup.sh",
            "aibridge_lang.py"):
    put(f"{app4}/{rel}", open(f"{APP}/{rel}", encoding="utf-8").read())
shutil.copytree(APP + "/locales", app4 + "/locales")
put(app4 + "/ops/provision_stack.sh", f"""#!/bin/bash
# what the assistant finds when it starts, and what a new stack gets
cat stacks/demo/gateways/gateways.json > {tmp}/at-boot 2>/dev/null || echo none > {tmp}/at-boot
printf '%s\\n' "$*" > {tmp}/provisioned
[ ! -e {tmp}/state/stack-demo.nonroot-pending ] || : > {tmp}/pending-at-provision
lang=; nonroot=; while [ $# -gt 0 ]; do [ "$1" != --lang ] || lang=$2; [ "$1" != --nonroot ] || nonroot=$2; shift; done
if [ ! -f stacks/demo/.env ]; then
  mkdir -p stacks/demo
  printf 'LAN_IP=192.0.2.10\\nSTACK_SUBNET=172.28.3.0/24\\nOPENWEBUI_ADMIN_PASSWORD=x\\n' > stacks/demo/.env
  : > stacks/demo/credentials.txt
fi
[ -z "$lang" ] || python3 -I -B {HERE}/server_helper.py env-set stacks/demo/.env STT_LANG "${{lang/auto/}}"
[ -z "$lang" ] || {{ mkdir -p stacks/demo/gateways; printf '%s\\n' "${{lang/auto/}}" > stacks/demo/gateways/stt-lang; }}
[ -z "$nonroot" ] || : > stacks/demo/nonroot
python3 -B ops/wake/stacks_add.py demo
""", 0o755)
IN_APP4 = f'APP={app4}; in_app() {{ echo "in_app $*" >> {TRACE}; ( cd "$APP" && "$@" ); }}'
S15 = 'step S15 "stack" stack_check stack_apply'
SHARED_GID = "997"                        # synthetic


def stack_docker(running=False, user="10001:10001", turn=False, proxy="true"):
    """What `docker` says about the stack: who its Hermes runs as, whether it runs, whether a turn is on."""
    behave("docker", f'case "$*" in *Config.User*) echo {user};; *State.Running*credproxy*) echo {proxy};; '
                     f'*State.Running*) echo {str(running).lower()};; *gateway_state*) exit {0 if turn else 1};; esac')
    behave("getent", f'echo "aibridge-shared:x:{SHARED_GID}:svc"')


def read_json(rel):
    try:
        with open(f"{app4}/{rel}", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def langs_now():
    """What the bot, the waker and the master say."""
    return (read_json("stacks/demo/gateways/gateways.json").get("lang"),
            next((s.get("lang") for s in read_json("ops/wake/stacks.json").get("stacks", [])), None),
            read_json("ops/gateways.json").get("stacks", {}).get("demo", {}).get("lang"))


def s15(answers, running=False, force=False, turn=False):
    reset("at-boot", "provisioned", "pending-at-provision", *(["state/stack-demo.sha"] if force else []))
    stack_docker(running, turn=turn)
    r = srv(S15, pre=IN_APP4, answers=answers)
    return r, traced()


reset("state/stack-demo.lang")
r, t = s15({"STACK_LANG": "es"})
check("language: a new stack is done, in Spanish for the bot, the waker and the master",
      (r.returncode, langs_now(), "[S15] stack: done" in r.stdout), (0, ("es", "es", "es"), True))
check("language: the assistant finds it at its first start", '"lang": "es"' in open(tmp + "/at-boot").read())
check("language: the waker is restarted after its entry got it; a new assistant is not restarted",
      (pos(t, "ops/provision_stack.sh") < max(i for i, ln in enumerate(t) if "restart aibridge-waker" in ln),
       pos(t, "docker restart stack-demo-hermes")), (True, -1))
check("language: the master stays private", os.stat(app4 + "/ops/gateways.json").st_mode & 0o777, 0o600)
r, t = s15({"STACK_LANG": "es"})
check("language: a second run changes nothing", ("already done" in r.stdout, os.path.exists(tmp + "/provisioned")), (True, False))

# together with the GPU host, which is registered in the same file
stack_docker()
r = srv(S19, pre=IN_APP4, answers={**GPU, "STACK_LANG": "es"})
master4 = read_json("ops/gateways.json")
bot4 = read_json("stacks/demo/gateways/gateways.json")
check("language and GPU host: both are in the master and in the bot's file",
      (r.returncode, master4["stacks"]["demo"], bot4.get("lang"), sorted(bot4.get("gates", {}))),
      (0, {"lang": "es", "gpu": ["gpu"], "voice": ["gpu"], "credproxy": True}, "es", ["gpu"]))
r, t = s15({**GPU, "STACK_LANG": "es"})
check("language: still done after the GPU registration", "already done" in r.stdout)

# a running stack changes language: its assistant is restarted so that its own texts follow
r, t = s15({"STACK_LANG": "ru"}, running=True)
check("language: changed on an existing stack, the GPU host is kept",
      (r.returncode, langs_now(), read_json("ops/gateways.json")["stacks"]["demo"].get("gpu")), (0, ("ru", "ru", "ru"), ["gpu"]))
check("language: the running assistant is restarted after the change",
      0 <= pos(t, "ops/gateways_sync.py") < pos(t, "ops/provision_stack.sh") < pos(t, "docker restart stack-demo-hermes"))
# a run cut between the files and the restart is finished by the next one
reset("state/stack-demo.lang")
r, t = s15({"STACK_LANG": "ru"}, running=True)
check("language: an assistant not known to run in it is restarted", (r.returncode, pos(t, "docker restart stack-demo-hermes") >= 0), (0, True))

r, t = s15({"STACK_LANG": "ru"}, running=True, force=True)
check("language: the same one again restarts neither the waker nor the assistant",
      (r.returncode, any("restart aibridge-waker" in ln for ln in t), pos(t, "docker restart stack-demo-hermes")), (0, False, -1))
reset("state/stack-demo.lang")
r, t = s15({"STACK_LANG": "ru"}, force=True)
check("language: the waker's start limit is cleared before its restart",
      0 <= pos(t, "reset-failed aibridge-waker") < pos(t, "restart aibridge-waker"))

# left out: the stack keeps what it has, the welcome banner too
r, t = s15({}, running=True, force=True)
check("language left out: nothing is set, restarted or passed on",
      (r.returncode, langs_now(), open(tmp + "/provisioned").read().count("--lang"), pos(t, "docker restart stack-demo-hermes")),
      (0, ("ru", "ru", "ru"), 0, -1))
reset("banners.json")
behave("curl", f"""case "$*" in
  *auths/signin*) cat >/dev/null; echo '{{"token": "t"}}';;
  *configs/banners*" -d "*) for last; do :; done; printf '%s' "$last" > {tmp}/banners.json; printf 200;;
  *configs/banners*) echo '[]';;
  *audio/config/update*) cat >/dev/null; printf 200;;
  *audio/config*) echo '{{"tts": {{}}, "stt": {{}}}}';;
  *http_code*) printf 200;;
esac""")
r = bash(f"cd {app4} && WELCOME=1 WELCOME_LANG= LAN_IP=192.0.2.10 OWUI_URL=http://192.0.2.10:1 ENV_FILE=stacks/demo/.env bash ops/openwebui_setup.sh")
spec = importlib.util.spec_from_file_location("aibridge_lang", app4 + "/aibridge_lang.py")
packs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packs)
title = packs.data("ops.web_banner", "ru").get("welcome_title")
banner_titles = [b["title"] for b in json.load(open(tmp + "/banners.json"))["banners"]] if os.path.exists(tmp + "/banners.json") else []
check("language left out: the welcome banner stays in the stack's language", (r.returncode, bool(title), banner_titles), (0, True, [title]))

# ---------- where the role runs all this, and what it says ----------
MAIN = ('step() { echo "STEP $1"; }; fw_others_check() { :; }; network_plan() { :; }; shapes_check() { :; }; account_refuse() { :; }; '
        'account_vars() { :; }; helper() { :; }; verify_stack() { echo VERIFY; }; final_notes() { echo NOTES; }; '
        'gpu_fw_note() { echo FWNOTE; }; gpu_prove() { echo PROVE; }; DRY_RUN=0; '
        f'REPO_ROOT={os.path.dirname(APP)}; role_main')


def main_steps(extra):
    reset()
    return srv(MAIN, answers={"ROLE": "server", "STACK_NAME": "demo", **extra}).stdout.split("\n")[:-1]


without, with_gpu = main_steps({}), main_steps(GPU)
check("without GPU_ADDR the role runs the same steps as before", [x for x in without if x.split()[-1] in ("S19", "S23")
      or x in ("FWNOTE", "PROVE")], [])
check("with it: the firewall note after S16, the registration as S19, the proof after everything else",
      [x for x in with_gpu if x not in without], ["FWNOTE", "STEP S19", "PROVE"])
check("in that order", [with_gpu.index(x) for x in ("STEP S16", "FWNOTE", "STEP S19", "VERIFY", "PROVE", "NOTES")],
      sorted(with_gpu.index(x) for x in ("STEP S16", "FWNOTE", "STEP S19", "VERIFY", "PROVE", "NOTES")))
put(tmp + "/app2/stacks/demo/.env", "WEB_PORT=1\nDASH_PORT=2\n")
out = notes()
check("the summary without a GPU host is unchanged", "voice and GPU tools need a GPU machine (ROLE=gpu)" in out)
out = notes(GPU)
check("with one it says what that host does not do", ("need a GPU machine" in out, "no text to speech" in out), (False, True))
text = open(HERE + "/role_gpu.sh", encoding="utf-8").read()
check("the GPU role names the two answers keys of the server", ("GPU_ADDR (" in text, "GPU_GATE_TOKEN" in text), (True, True))

# ==================== least privilege: who the assistant runs as ====================
def state(name):
    return os.path.exists(f"{tmp}/state/stack-demo.{name}")


def provisioned():
    try:
        return open(tmp + "/provisioned").read().split()
    except OSError:
        return None


def forget_stack():
    """A machine where the stack 'demo' was never made."""
    shutil.rmtree(app4 + "/stacks", ignore_errors=True)
    for n in ["ops/gateways.json", "ops/wake/stacks.json"]:
        with contextlib.suppress(FileNotFoundError):
            os.remove(f"{app4}/{n}")
    for n in ("sha", "lang", "nonroot", "nonroot-pending"):
        with contextlib.suppress(FileNotFoundError):
            os.remove(f"{tmp}/state/stack-demo.{n}")


marker = app4 + "/stacks/demo/nonroot"
forget_stack()
r, t = s15({})
check("non-root: a new stack is provisioned with the shared group's gid, and the wish is noted before the first boot",
      (r.returncode, provisioned()[-2:], os.path.exists(tmp + "/pending-at-provision")), (0, ["--nonroot", SHARED_GID], True))
check("non-root: once the marker is there the note says this installer made it so",
      (os.path.exists(marker), state("nonroot"), state("nonroot-pending")), (True, True, False))
r, t = s15({})
check("non-root: a second run changes nothing", ("already done" in r.stdout, provisioned()), (True, None))
with contextlib.suppress(FileNotFoundError):
    os.remove(marker)
r, t = s15({})
check("non-root: a stack turned back to root by hand (stack_nonroot.sh off) is not converted again",
      ("already done" in r.stdout, provisioned()), (True, None))

forget_stack()
r, t = s15({"AGENT_NONROOT": "no"})
check("AGENT_NONROOT=no: a new stack runs as root",
      (r.returncode, "--nonroot" in provisioned(), os.path.exists(marker), state("nonroot"), state("nonroot-pending")),
      (0, False, False, False, False))
r, t = s15({})
check("an existing root stack is left as it is: done, nothing provisioned, no group made",
      ("already done" in r.stdout, provisioned(), [ln for ln in t if ln.startswith(("groupadd", "usermod"))]), (True, None, []))
r, t = s15({"AGENT_NONROOT": "yes"}, running=True, turn=True)
check("AGENT_NONROOT=yes is refused while a turn runs",
      (r.returncode != 0, "answering someone" in r.stderr, provisioned(), state("nonroot-pending")), (True, True, None, False))
r, t = s15({"AGENT_NONROOT": "yes"}, running=True)
check("AGENT_NONROOT=yes converts an existing root stack",
      (r.returncode, "[S15] stack: done" in r.stdout, "--nonroot" in (provisioned() or []), os.path.exists(marker), state("nonroot")),
      (0, True, True, True, True))

forget_stack()
s15({"AGENT_NONROOT": "no"})
put(tmp + "/state/stack-demo.nonroot-pending", "")
r, t = s15({})
check("a run cut in the middle of S15 ends non-root", ("--nonroot" in (provisioned() or []), state("nonroot-pending")), (True, False))
put(tmp + "/state/stack-demo.nonroot-pending", "")
with contextlib.suppress(FileNotFoundError):
    os.remove(tmp + "/state/stack-demo.nonroot")
put(marker, "")
reset()
r = srv("nonroot_state", pre=f"APP={app4}")
check("a run cut after the marker: the note is settled, so a later `off` is not undone",
      (r.returncode, state("nonroot"), state("nonroot-pending")), (0, True, False))
reset()
stack_docker(user="root")
r = srv('stack_check && echo DONE || echo "$WHY"', pre=IN_APP4)
check("the marker with a Hermes container that still runs as root is not done", "10001" in r.stdout)

r = install(good + "AGENT_NONROOT=maybe\n")
check("AGENT_NONROOT is yes or no", (r.returncode, "AGENT_NONROOT must be yes or no" in r.stderr), (1, True))
r = install(good + "AGENT_NONROOT=no\n")
check("and it is a key of the answers file", "unknown key" in r.stderr, False)

# S05: the group the assistant and the service account share
svc = tmp + "/home2/aibridge"
ACC = ('id() { case "$1" in -u) echo 1234;; -nG) echo "svc docker";; esac; return 0; }; sleep() { :; }; '
       'manager_has_group() { [ "$1" = docker ] || [ ! -e ' + tmp + '/old-manager ]; }')


def account(call, root_stack=False, members=None, answers=None, old_manager=False):
    reset("group", "old-manager")
    shutil.rmtree(svc, ignore_errors=True)
    if root_stack:
        put(svc + "/stacks/demo/.env", "A=1\n")
    if members is not None:
        put(tmp + "/group", f"aibridge-shared:x:{SHARED_GID}:{members}\n")
    if old_manager:
        put(tmp + "/old-manager", "")
    behave("getent", f'case "$*" in "passwd svc") echo "svc:x:1234:1234::{tmp}/home2:/bin/bash";; '
                     f'"group aibridge-shared") [ -f {tmp}/group ] || exit 2; cat {tmp}/group;; esac')
    behave("groupadd", f'echo "aibridge-shared:x:{SHARED_GID}:" > {tmp}/group')
    behave("usermod", f'case "$*" in "-aG aibridge-shared svc") echo "aibridge-shared:x:{SHARED_GID}:svc" > {tmp}/group;; esac')
    behave("loginctl", "echo yes")
    r = srv(call, pre=ACC, answers=answers)
    return r, [ln for ln in traced() if ln.startswith(("groupadd", "usermod -aG aibridge-shared", "systemctl restart"))]


r, t = account('account_check || echo "$WHY"; account_apply; account_check && echo DONE')
check("S05, a new stack: the shared group is made and the service account put in it",
      (r.returncode, "aibridge-shared" in r.stdout, "DONE" in r.stdout, t),
      (0, True, True, ["groupadd --system aibridge-shared", "usermod -aG aibridge-shared svc"]))
r, t = account("account_check && echo DONE; account_apply", root_stack=True, old_manager=True)
check("S05, an existing root stack: done without the group, none is made, no restart", ("DONE" in r.stdout, t), (True, []))
r, t = account("account_check && echo DONE; account_apply", root_stack=True, answers={"AGENT_NONROOT": "yes"})
check("S05 with AGENT_NONROOT=yes: the group is added to an existing install",
      ("DONE" in r.stdout, [ln for ln in t if not ln.startswith("systemctl")]),
      (False, ["groupadd --system aibridge-shared", "usermod -aG aibridge-shared svc"]))
r, t = account("account_apply", members="svc", old_manager=True)
check("S05: a user manager started before the group is restarted", "systemctl restart user@1234" in t)
r, t = account("account_apply; echo went-on", members="someone,svc")
check("S05: a group of that name with other members is refused, and nobody is added to it",
      (r.returncode, "someone" in r.stderr, "went-on" in r.stdout, t), (1, True, False, []))

# an existing stack on its own Local Bot API server is not converted: the unprivileged user cannot read that server's files
def whole_role(stack_env, extra):
    reset()
    put(tmp + "/app2/stacks/demo/.env", stack_env)
    r = srv(MAIN, answers={"ROLE": "server", "STACK_NAME": "demo", **extra})
    return r.returncode, "STEP S02" in r.stdout, "Local Bot API" in r.stderr


YES = {"AGENT_NONROOT": "yes"}
check("non-root: a stack on a Local Bot API server is refused before the first change",
      whole_role("TELEGRAM_API_ID=1\n", YES), (1, False, True))
check("non-root: without AGENT_NONROOT=yes such a stack goes on as root",
      (whole_role("TELEGRAM_API_ID=1\n", {}), whole_role("TELEGRAM_API_ID=1\n", {"AGENT_NONROOT": "no"})),
      ((0, True, False), (0, True, False)))
check("non-root: an empty TELEGRAM_API_ID is no such server", whole_role("TELEGRAM_API_ID=\n", YES), (0, True, False))

# S19: the credential proxy, only where there is a GPU token to carry and the installer made the stack non-root
app6 = tmp + "/app6"
for rel in ("install/server_helper.py", "ops/gateways_sync.py", "ops/credproxy.py"):
    put(f"{app6}/{rel}", open(f"{APP}/{rel}", encoding="utf-8").read())
IN_APP6 = f'APP={app6}; in_app() {{ echo "in_app $*" >> {TRACE}; ( cd "$APP" && "$@" ); }}'


def app6_new(marker=True, installer=True):
    shutil.rmtree(app6 + "/stacks", ignore_errors=True)
    for n in os.listdir(app6 + "/ops"):
        if n.startswith("gateways.json"):
            os.remove(f"{app6}/ops/{n}")
    put(app6 + "/stacks/demo/.env", "STACK_SUBNET=172.28.3.0/24\n")
    if marker:
        put(app6 + "/stacks/demo/nonroot", "")
    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp + "/state/stack-demo.nonroot")
    if installer:
        put(tmp + "/state/stack-demo.nonroot", "")


def s19(answers=GPU, proxy="true"):
    reset("srvlog")
    stack_docker(running=True, proxy=proxy)
    r = srv(S19, pre=IN_APP6, answers=answers)
    return r, traced()


def app6_json(rel):
    try:
        with open(f"{app6}/{rel}", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def proxied():
    return app6_json("ops/gateways.json").get("stacks", {}).get("demo", {}).get("credproxy")


app6_new()
r, t = s19()
cpenv = app6 + "/stacks/demo/credproxy/credproxy.env"
bot6 = app6_json("stacks/demo/gateways/gateways.json")
held = open(cpenv).read() if os.path.exists(cpenv) else ""
check("proxy: registering the GPU host on a non-root stack turns it on", (r.returncode, proxied()), (0, True))
check("proxy: the assistant's copy holds no gate token; the proxy's private file does",
      (GTOK in json.dumps(bot6), bot6.get("gates", {}).get("gpu", {}).get("proxied"), GTOK in held,
       os.stat(cpenv).st_mode & 0o777 if held else 0), (False, True, True, 0o600))
up = [ln for ln in t if ln.startswith("docker compose") and ln.endswith("up -d --no-deps credproxy")]
check("proxy: it is started with the compose files of the stack, the agent is not recreated",
      up, ["docker compose -p stack-demo -f stacks/docker-compose.stack.yml -f stacks/hardening.override.yml --env-file stacks/demo/.env "
           "-f stacks/nonroot.override.yml -f stacks/credproxy.override.yml up -d --no-deps credproxy"])
seen = r.stdout + r.stderr + open(tmp + "/srvlog").read() + "\n".join(t)
check("proxy: the gate token reaches no screen, log or command line", GTOK in seen, False)
r, t = s19()
check("proxy: a second run changes nothing", ("already done" in r.stdout, [ln for ln in t if " up -d" in ln]), (True, []))
r, t = s19(proxy="false")
check("proxy: a stopped one is not done", "[S19] GPU host: done" in r.stdout or "already done" in r.stdout, False)
r, t = s19({**GPU, "GPU_ADDR": "192.0.2.21"})
check("proxy: a new GPU address reaches the proxy's file",
      (r.returncode, "already done" in r.stdout, "192.0.2.21:8700" in (open(cpenv).read() if os.path.exists(cpenv) else "")),
      (0, False, True))

app6_new(installer=False)
r, t = s19()
check("proxy: a stack made non-root by hand does not get it unasked",
      (r.returncode, proxied(), GTOK in json.dumps(app6_json("stacks/demo/gateways/gateways.json"))), (0, None, True))
r, t = s19({**GPU, "AGENT_NONROOT": "yes"})
check("proxy: AGENT_NONROOT=yes adds it to a GPU host registered earlier", (r.returncode, proxied()), (0, True))
app6_new()
r, t = s19({**GPU, "AGENT_NONROOT": "no"})
check("proxy: not with AGENT_NONROOT=no", (r.returncode, proxied()), (0, None))
app6_new(marker=False)
r, t = s19({**GPU, "AGENT_NONROOT": "yes"})
check("proxy: never on a stack that runs as root", (r.returncode, proxied()), (0, None))


# a stack the proxy cannot carry: the flag would make ops/gateways_sync.py refuse it from then on, so it is not set
MKEY = "synthetic-machine-key-0123"
MACHINES = {"url": "http://192.0.2.40:9000", "key": MKEY, "machines": {"box": {}}}
app6_new()
put(app6 + "/ops/gateways.json", json.dumps({"stacks": {"demo": {"maquinas": MACHINES}}}), 0o600)
stack_docker(running=True)
r = srv(S19 + '; echo "WHY=$GPU_PROXY_WHY"', pre=IN_APP6, answers=GPU)
check("proxy: a stack with a key entry gets the GPU host without the proxy, and the run goes on",
      (r.returncode, proxied(), app6_json("stacks/demo/gateways/gateways.json").get("gates", {}).get("gpu", {}).get("token")),
      (0, None, GTOK))
check("proxy: what stands in the way is named, never its value",
      ("WHY=maquinas.key" in r.stdout, MKEY in r.stdout + r.stderr + open(tmp + "/srvlog").read()), (True, False))
r = srv(S19 + '; echo "WHY=$GPU_PROXY_WHY"', pre=IN_APP6, answers={**GPU, "AGENT_NONROOT": "yes"})
check("proxy: the same with AGENT_NONROOT=yes, and a later run is done and still says why",
      (r.returncode, "already done" in r.stdout, proxied(), "WHY=maquinas.key" in r.stdout), (0, True, None, True))
master6 = app6_json("ops/gateways.json")
master6.get("stacks", {}).get("demo", {}).pop("maquinas", None)
put(app6 + "/ops/gateways.json", json.dumps(master6), 0o600)
r, t = s19({**GPU, "AGENT_NONROOT": "yes"})
check("proxy: with the entry gone AGENT_NONROOT=yes turns it on", (r.returncode, proxied()), (0, True))
app6_new()
put(app6 + "/stacks/demo/gateways/gateways.json.removed", json.dumps({"token": GTOK}))
stack_docker(running=True)
r = srv(S19 + '; echo "WHY=$GPU_PROXY_WHY"', pre=IN_APP6, answers=GPU)
check("proxy: a copy with a token left in the assistant's folder keeps it off, and is named",
      (r.returncode, proxied(), "WHY=stacks/demo/gateways/gateways.json.removed" in r.stdout), (0, None, True))


def merged(mode, master):
    try:
        return h.gpu_merge(master, "demo", "192.0.2.20", GTOK, mode)["stacks"]["demo"].get("credproxy")
    except TypeError as e:
        return str(e)


check("proxy, mode new: on with the first registration only",
      (merged("new", {}), merged("new", h.gpu_merge({}, "demo", "192.0.2.20", GTOK))), (True, None))
check("proxy: an operator's false stays", merged("always", {"stacks": {"demo": {"credproxy": False}}}), False)
check("proxy: no mode, no key", merged("", {}), None)

# the proxy's image, its container, and what a silent GPU host is called behind it
app7 = tmp + "/app7"
put(app7 + "/stacks/docker-compose.stack.yml", "    image: nginx@sha256:aa11\n")
put(app7 + "/stacks/credproxy.override.yml", "    image: nginxinc/nginx-unprivileged@sha256:bb22\n")
reset()


def images(answers, env=False):
    shutil.rmtree(app7 + "/stacks/demo", ignore_errors=True)
    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp + "/state/stack-demo.nonroot")
    if env:
        put(app7 + "/stacks/demo/.env", "A=1\n")
    return len(srv("public_images", pre=f"APP={app7}", answers=answers).stdout.split())


check("the proxy's image is downloaded only when a proxy will be used",
      (images({}), images(GPU), images(GPU, env=True), images({**GPU, "AGENT_NONROOT": "no"})), (1, 2, 1, 1))
reset()
r = srv('containers', pre=f"APP={app7}")
n4 = len(r.stdout.split())
put(app7 + "/stacks/demo/credproxy/credproxy.env", "A=1\n")
r = srv('containers', pre=f"APP={app7}")
check("the proxy's container is one of the stack's once it has one",
      (n4, r.stdout.split()[4:]), (4, ["stack-demo-credproxy-1"]))


class Gone(GpuBox):
    def do_GET(self):
        self.reply(502, {})


gone, gone_url = serve(Gone)
put(gpu_conf, json.dumps({"gates": {"gpu": {"url": gone_url, "token": "t" * 20, "proxied": True}}}))
r = probe("GPU_GATE_PROBE", gpu_conf)
check("gate probe: behind the proxy, 502 means the GPU host does not answer",
      (r.returncode, "does not answer (through the credential proxy" in r.stderr), (1, True))
gone.shutdown(), gone.server_close()


# S22 and the summary: who the assistant runs as, and what it can still read
def proof(marker=True, installer=True, writable=True, uid="10001", answers=None):
    shutil.rmtree(app7 + "/stacks/demo", ignore_errors=True)
    put(app7 + "/stacks/demo/.env", "STACK_SHARED_GID=997\n")
    if marker:
        put(app7 + "/stacks/demo/nonroot", "")
    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp + "/state/stack-demo.nonroot")
    if installer:
        put(tmp + "/state/stack-demo.nonroot", "")
    reset()
    behave("docker", f'case "$*" in *"id -u") echo {uid};; esac')
    behave("runuser", f'case "$*" in *"test -w"*) exit {0 if writable else 1};; esac')
    r = srv('user_proof; printf "OK %s\\n" "${SUM_OK[@]}"; printf "TODO %s\\n" "${SUM_TODO[@]}"', pre=f"APP={app7}", answers=answers)
    return r, [ln for ln in r.stdout.splitlines() if ln.startswith("OK ")], [ln for ln in r.stdout.splitlines() if ln.startswith("TODO ")]


r, ok, todo = proof()
check("S22: an unprivileged assistant is reported", (r.returncode, "unprivileged" in " ".join(ok)), (0, True))
r, ok, todo = proof(uid="0")
check("S22: a marker with a root assistant fails", r.returncode, 1)
r, ok, todo = proof(writable=False)
check("S22: a service account that cannot write the workdir fails", (r.returncode, "workdir" in r.stderr), (1, True))
r, ok, todo = proof(writable=False, installer=False)
check("S22: on a stack set up by hand that is only said", (r.returncode, "workdir" in " ".join(todo)), (0, True))
r, ok, todo = proof(marker=False)
check("S22: a root stack is said, with how to convert it",
      (r.returncode, "as root" in " ".join(todo), "AGENT_NONROOT=yes" in " ".join(todo)), (0, True, True))
r, ok, todo = proof(answers={"AGENT_NONROOT": "no"})
check("S22: AGENT_NONROOT=no does not turn a stack back, and the way back is named", "stack_nonroot.sh off demo" in " ".join(todo))

put(tmp + "/app2/stacks/demo/.env", "WEB_PORT=1\nDASH_PORT=2\n")
with contextlib.suppress(FileNotFoundError):
    os.remove(tmp + "/app2/stacks/demo/credproxy/credproxy.env")


def summary_text(answers=None):
    reset()
    return srv("final_notes; summary", answers=answers, pre=NOTES).stdout


READABLE = "bot token, model keys and dashboard password remain readable by the assistant"
out = summary_text()
check("the summary says plainly what the assistant can still read", READABLE in out)
out = summary_text(GPU)
check("no word about the proxy when nothing kept it off", "credential proxy was not turned on" in out, False)
reset()
out = srv("GPU_PROXY_WHY=maquinas.key; final_notes; summary", answers=GPU, pre=NOTES).stdout
check("the summary says what kept the proxy off",
      ("credential proxy was not turned on" in out, "cannot carry maquinas.key" in out), (True, True))
out = summary_text(GPU)
check("with a GPU host and no proxy, its gate token is among them", (READABLE in out, "GPU gate token too" in out), (True, True))
put(tmp + "/app2/stacks/demo/credproxy/credproxy.env", "A=1\n")
out = summary_text(GPU)
check("behind the proxy only the gate token is kept out", (READABLE in out, "GPU gate token is kept out" in out), (True, True))
shutil.rmtree(tmp + "/app2/stacks/demo/credproxy", ignore_errors=True)

shutil.rmtree(tmp, ignore_errors=True)
if FAILED:
    print(f"{len(FAILED)} check(s) failed")
    sys.exit(1)
print("install server selftest: all checks passed")
