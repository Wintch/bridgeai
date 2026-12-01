#!/usr/bin/env python3
"""Selftest: stacks/hardening.override.yml merges onto the REAL person-stack template the way ops/hardening_trial_stack.sh
needs (the hermes service gets the profile, keeps its cpu and memory limits, no other service changes), matches the profile
ops/container_hardening.py checks, and the trial script refuses names that are not 'hardtest*'.
Needs `docker compose` (renders the files, starts nothing); skipped when it is not installed.
Run: python3 ops/hardening_override_selftest.py"""
import json
import os
import subprocess
import sys
import tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import container_hardening as ch  # noqa: E402

fails = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


ENV = """STACK_NAME=hardtest
STACK_DIR=/tmp/x
REPO_DIR=/tmp/r
LAN_IP=127.0.0.1
PUBLIC_HOST=hardtest.invalid
STACK_SUBNET=172.28.99.0/24
WEB_PORT=3999
DASH_PORT=9999
HERMES_API_KEY=hk-x
DASH_USER=u
DASH_PASSWORD=p
DASH_SECRET=s
ADMIN_EMAIL=a@b.c
OPENWEBUI_SECRET_KEY=k
OPENWEBUI_ADMIN_PASSWORD=p
NVIDIA_API_KEY=
TELEGRAM_BOT_TOKEN=
TELEGRAM_ALLOWED_USERS=
"""


def render(files, env_path):
    cmd = ["docker", "compose", "-p", "stack-hardtest"]
    for f in files:
        cmd += ["-f", os.path.join(ROOT, f)]
    r = subprocess.run(cmd + ["--env-file", env_path, "config", "--format", "json"], capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout) if r.returncode == 0 else None


have_compose = subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0 if os.system("command -v docker >/dev/null") == 0 else False
if not have_compose:
    print("SKIP  docker compose is not installed: the render checks need it")
else:
    with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
        f.write(ENV)
    base = render(["stacks/docker-compose.stack.yml"], f.name)
    both = render(["stacks/docker-compose.stack.yml", "stacks/hardening.override.yml"], f.name)
    os.unlink(f.name)
    check("both the template and template+override render", base is not None and both is not None)
    if base and both:
        h, h0 = both["services"]["hermes"], base["services"]["hermes"]
        check("the override sets no-new-privileges", h.get("security_opt") == ["no-new-privileges:true"])
        check("the override drops ALL capabilities", h.get("cap_drop") == ["ALL"])
        check("the capabilities added back are exactly the profile's", set(h.get("cap_add") or []) == ch.WANT_CAPS)
        check("the pids limit is the profile's maximum", h["deploy"]["resources"]["limits"].get("pids") == ch.MAX_PIDS)
        check("the cpu and memory limits survive the merge", all(h["deploy"]["resources"]["limits"].get(k) == h0["deploy"]["resources"]["limits"].get(k) and h0["deploy"]["resources"]["limits"].get(k) for k in ("cpus", "memory")))
        check("nothing else of the hermes service changed (volumes, ports, environment)",
              all(h.get(k) == h0.get(k) for k in ("volumes", "ports", "environment", "image", "container_name")))
        check("no other service is touched", all(both["services"][n] == base["services"][n] for n in base["services"] if n != "hermes"))
    with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
        f.write(ENV)
    nr = render(["stacks/docker-compose.stack.yml", "stacks/hardening.override.yml", "stacks/nonroot.override.yml"], f.name)
    os.unlink(f.name)
    if both and nr:
        h3 = nr["services"]["hermes"]
        h2 = both["services"]["hermes"]
        env3 = dict(h3.get("environment") or {}); home = env3.pop("HOME", None); umask = env3.pop("AGENT_UMASK", None)
        check("S7: the nonroot override sets the agent's uid, HOME=/root, AGENT_UMASK and group_add (B28), nothing else",
              h3.get("user") == "10001:10001" and home == "/root" and env3 == dict(h2.get("environment") or {})
              and {k: v for k, v in h3.items() if k not in ("user", "environment", "group_add")} == {k: v for k, v in h2.items() if k not in ("user", "environment", "group_add")})
        check("S7 B28: without STACK_SHARED_GID the extra group is the agent's own and AGENT_UMASK is empty (nothing changes)",
              [str(g) for g in (h3.get("group_add") or [])] == ["10001"] and not umask)
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f2:
            f2.write(ENV + "\nSTACK_SHARED_GID=10002\nAGENT_UMASK=007\n")
        sh = render(["stacks/docker-compose.stack.yml", "stacks/hardening.override.yml", "stacks/nonroot.override.yml"], f2.name)
        os.unlink(f2.name)
        hs = (sh or {}).get("services", {}).get("hermes", {})
        check("S7 B28: with STACK_SHARED_GID and AGENT_UMASK the agent gets that group and umask",
              [str(g) for g in (hs.get("group_add") or [])] == ["10002"] and dict(hs.get("environment") or {}).get("AGENT_UMASK") == "007")
        check("S7: the web container gets DAC_READ_SEARCH (it serves files the agent writes at 0600)", "DAC_READ_SEARCH" in (nr["services"]["web"].get("cap_add") or []))
        check("S7: no other service is touched by it", all(nr["services"][n] == both["services"][n] for n in both["services"] if n not in ("hermes", "web")))
    else:
        check("S7: template + hardening + nonroot render", False)

# S7: the image's AGENT_UID and the override's uid are the same number
import re  # noqa: E402
df = open(os.path.join(ROOT, "Dockerfile.hermes-agent")).read()
m = re.search(r"^ARG AGENT_UID=(\d+)$", df, re.M)
ov = re.search(r'user: "(\d+):(\d+)"', open(os.path.join(ROOT, "stacks/nonroot.override.yml")).read())
check("S7: Dockerfile AGENT_UID matches stacks/nonroot.override.yml", bool(m and ov) and m.group(1) == ov.group(1) == ov.group(2))
ovh = re.search(r'user: "(\d+):(\d+)"', open(os.path.join(ROOT, "stacks/nonroot.hernik.override.yml")).read())
check("S7: Dockerfile AGENT_UID matches stacks/nonroot.hernik.override.yml (hernik, the main stack)", bool(m and ovh) and m.group(1) == ovh.group(1) == ovh.group(2))
nr_script = os.path.join(HERE, "stack_nonroot.sh")
for name in ("stacks/hernik", "../herand", "Herand", "x; rm -rf /"):   # hernik itself is handled now: ops/stack_nonroot_selftest.py
    r = subprocess.run(["bash", nr_script, "on", name, "--dry-run"], capture_output=True, text=True, timeout=30, cwd=ROOT)
    check(f"S7: stack_nonroot.sh refuses {name!r}", r.returncode == 2)
r = subprocess.run(["bash", nr_script, "sideways"], capture_output=True, text=True, timeout=30, cwd=ROOT)
check("S7: stack_nonroot.sh prints its usage on an unknown action", r.returncode == 2 and "status" in r.stderr)

# the script must never touch a real person's stack
script = os.path.join(HERE, "hardening_trial_stack.sh")
for name, want in (("hernik", 2), ("hertin", 2), ("hardtest", None), ("../hertin", 2), ("hardtest; rm", 2), ("", None)):
    if want is None:
        continue
    r = subprocess.run(["bash", script, "check", name], capture_output=True, text=True, timeout=30, cwd=ROOT)
    check(f"the trial script refuses the name {name!r}", r.returncode == want and "must start with 'hardtest'" in r.stderr)
r = subprocess.run(["bash", script, "nonsense"], capture_output=True, text=True, timeout=30, cwd=ROOT)
check("an unknown action prints the usage and exits 2", r.returncode == 2)

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("all hardening_override checks passed")
