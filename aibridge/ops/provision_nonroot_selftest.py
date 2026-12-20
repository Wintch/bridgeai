#!/usr/bin/env python3
"""Offline selftest of `ops/provision_stack.sh --nonroot GID` (S7: a stack whose agent runs unprivileged from its first start).
   python3 -I ops/provision_nonroot_selftest.py
A copy of the script runs in a temp ~/aibridge. The child's whole PATH is a sandbox directory: every system command it may call is
a fake there (checked before any case runs), and the other scripts it calls are stubs that only write down that they were called."""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FAILS = []


def ok(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        FAILS.append(what)


TMP = tempfile.mkdtemp(prefix="provision-nonroot-")
BIN, TRACE, root = TMP + "/bin", TMP + "/trace", TMP + "/aibridge"


def put(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, mode)


FAKES = {   # name -> what it does besides writing down its arguments
    "docker": "", "systemctl": "", "sudo": "", "ss": "", "sleep": "",
    "curl": "echo 200",
    "openssl": "echo synthetic0synthetic1synthetic2synthetic3",
    "install": 'cp "$3" "$4"',
}
PLAIN = "bash cat chmod cp cut date dirname env grep head id mkdir mv printf python3 rm sed seq sort tail tr".split()
os.makedirs(BIN)
for tool in PLAIN:
    if shutil.which(tool):
        os.symlink(shutil.which(tool), f"{BIN}/{tool}")
for tool, body in FAKES.items():
    put(f"{BIN}/{tool}", f'#!/bin/sh\necho "{tool} $*" >> {TRACE}\n{body}\nexit 0\n', 0o755)
ENV = {"PATH": BIN, "HOME": TMP, "DBUS_SYSTEM_BUS_ADDRESS": "unix:path=/nonexistent", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent",
       "XDG_RUNTIME_DIR": TMP + "/run"}


def bash(script):
    return subprocess.run([f"{BIN}/bash", "-c", script], capture_output=True, text=True, stdin=subprocess.DEVNULL, env=ENV,
                          timeout=60, cwd=TMP)


def traced():
    return open(TRACE).read().splitlines() if os.path.exists(TRACE) else []


probe = bash("".join(f"command -v {t}\n" for t in FAKES))
if os.geteuid() == 0 or probe.stdout.split() != [f"{BIN}/{t}" for t in FAKES]:
    sys.exit("sandbox not proven (or run as root), nothing was tested")

for rel in ("ops/provision_stack.sh", "ops/lib/alloc.sh", "ops/lib/envfile.sh"):
    put(f"{root}/{rel}", open(os.path.join(os.path.dirname(HERE), rel), encoding="utf-8").read(), 0o755)
put(root + "/.env", "LAN_IP=192.0.2.10\n")
put(root + "/ops/deliver", "#!/bin/sh\n", 0o755)
put(root + "/ops/wake/stacks.json", '{"stacks": []}\n')
put(root + "/ops/wake/stacks_add.py", "")
for stub in ("openwebui_setup.sh", "stack_voice.sh"):
    put(f"{root}/ops/{stub}", "#!/bin/bash\n", 0o755)
# the stand-in for ops/stack_nonroot.sh: what it finds when it is called, then the marker (or a failure)
put(root + "/ops/stack_nonroot.sh", f"""#!/bin/bash
echo "stack_nonroot $*" >> {TRACE}
grep -E '^(STACK_SHARED_GID|AGENT_UMASK)=' "stacks/$2/.env" > {TMP}/env-at-call
for d in persist workdir videos web-outputs telegram-outbox; do [ -d "stacks/$2/$d" ] && echo "$d"; done > {TMP}/dirs-at-call
[ ! -e {TMP}/nonroot-fails ] || exit 1
: > "stacks/$2/nonroot"
""", 0o755)


def run(*args):
    for f in ("trace", "env-at-call", "dirs-at-call"):
        if os.path.exists(f"{TMP}/{f}"):
            os.remove(f"{TMP}/{f}")
    return bash(f"bash {root}/ops/provision_stack.sh " + " ".join(args))


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().splitlines()
    except OSError:
        return []


def fresh():
    shutil.rmtree(root + "/stacks", ignore_errors=True)


def ups():
    return [ln for ln in traced() if ln.startswith("docker compose") and ln.endswith(" up -d")]


def calls():
    return [ln for ln in traced() if ln.startswith("stack_nonroot")]


def shared():
    return [ln for ln in read(f"{root}/stacks/demo/.env") if ln.startswith(("STACK_SHARED_GID", "AGENT_UMASK"))]


GROUP = ["STACK_SHARED_GID=997", "AGENT_UMASK=007"]   # a synthetic gid
FOLDERS = ["persist", "workdir", "videos", "web-outputs", "telegram-outbox"]
NEW = ("demo", "--public-host", "demo.example.org", "--nonroot", "997")

fresh()
r = run(*NEW)
ok(r.returncode == 0, f"a new stack with --nonroot is provisioned ({r.stderr.strip()[-300:]})")
ok(shared() == GROUP and read(TMP + "/env-at-call") == GROUP, "the shared group and the agent's umask are in the .env before the owners change")
ok(read(TMP + "/dirs-at-call") == FOLDERS, "every folder the agent writes exists by then (Docker would make a missing one root's)")
ok(calls() == ["stack_nonroot on demo --no-recreate"], f"the owners are changed without a recreate ({calls()})")
t = traced()
first_up = next((i for i, ln in enumerate(t) if ln.endswith(" up -d")), -1)
ok(calls() and t.index(calls()[0]) < first_up, "before the first `up`: the container never starts as root")
ok(len(ups()) == 1 and "-f stacks/hardening.override.yml" in ups()[0] and ups()[0].count("-f stacks/nonroot.override.yml") == 1,
   f"and that `up` carries the nonroot override ({ups()})")
r = run(*NEW)
ok(r.returncode == 0 and not calls() and shared() == GROUP and len(ups()) == 1 and ups()[0].count("-f stacks/nonroot.override.yml") == 1,
   "a second run changes no owner and adds nothing to the .env; the override still counts once")

fresh()
run("demo", "--public-host", "demo.example.org")
ok(not calls() and not shared() and "nonroot.override" not in " ".join(ups())
   and not os.path.exists(root + "/stacks/demo/telegram-outbox"), "without --nonroot: no group, no owner change, no override")
with open(root + "/stacks/demo/.env", "a", encoding="utf-8") as f:
    f.write("STACK_SHARED_GID=555\n")
r = run("demo", "--nonroot", "997")
ok(r.returncode == 0 and shared() == ["STACK_SHARED_GID=555"] and calls() == ["stack_nonroot on demo --no-recreate"],
   "an existing stack is converted; a shared group it already has is not replaced")

fresh()
run("demo", "--public-host", "demo.example.org")
put(root + "/stacks/demo/nonroot", "")          # converted by hand, without a shared group
before = read(root + "/stacks/demo/.env")
r = run("demo", "--nonroot", "997")
ok(r.returncode == 0 and not calls() and read(root + "/stacks/demo/.env") == before,
   "with the marker already there --nonroot changes nothing: no group into the .env of folders that are not shared")

fresh()
run("demo", "--public-host", "demo.example.org")
envf = root + "/stacks/demo/.env"
with open(envf, encoding="utf-8") as f:
    text = f.read().rstrip("\n")
with open(envf, "w", encoding="utf-8") as f:
    f.write(text)                       # as an editor that adds no final newline leaves it
last = text.splitlines()[-1]
r = run("demo", "--nonroot", "997")
ok(r.returncode == 0 and last in read(envf) and shared() == GROUP, "a .env without a final newline keeps its last line whole")

fresh()
put(TMP + "/nonroot-fails", "")
r = run(*NEW)
ok(r.returncode != 0 and calls() and not ups(), "a failed owner change stops the run: no container is started")
os.remove(TMP + "/nonroot-fails")

fresh()
r = run("demo", "--nonroot", "staff")
ok(r.returncode == 2 and not os.path.exists(root + "/stacks/demo"), "--nonroot takes a numeric group id; nothing is made otherwise")

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'all provision_stack nonroot checks passed'}")
sys.exit(1 if FAILS else 0)
