#!/usr/bin/env python3
"""Offline test of ops/stack_nonroot.sh and ops/recreate_hermes.sh for hernik, the main stack (S7): ~/aibridge itself is its folder.

A copy of the two scripts and ops/nonroot_owners.py runs in a temp ~/aibridge with hernik's layout; a fake `docker` first in PATH logs its
arguments, runs nonroot_owners.py `record` for real on the mounted folders (changing owners needs root: give/restore are only logged), and
says the container is stopped; ops/recreate_hermes.sh is a stub that logs how it was called (its own --web route is tested on the real
script). Covers: the folders and key files taken for hernik; persist (hermes-config) and the key files stay private, the rest is shared with
STACK_SHARED_GID; the marker and the record land in ~/aibridge; the agent and then its nginx are recreated; `off` restores and removes the
marker; the hold file is gone afterwards; recreate_hermes.sh hernik adds stacks/nonroot.hernik.override.yml (and names docker-compose.override.yml,
which -f would otherwise drop) only with the marker; with `docker compose` installed, the override renders on the real docker-compose.yml:
the agent's uid, group and umask, nginx's DAC_READ_SEARCH, nothing else.
A person stack with SFTP: `on`/`off` make its SFTP account follow (ops/stack_sftp.py follow), same folders and port.
Run: python3 -I ops/stack_nonroot_selftest.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
TMP = tempfile.mkdtemp(prefix="nonroot-hernik-")
FAILS = []


def ok(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        FAILS.append(what)


FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
log = os.environ["FAKE_LOG"]
a = sys.argv[1:]
with open(log, "a") as f:
    f.write(json.dumps(a) + "\n")
if a[:1] == ["inspect"]:
    print("false"); sys.exit(0)
if a[:1] == ["exec"]:
    sys.exit(1)
if a[:1] == ["compose"]:
    sys.exit(0)
if a[:1] != ["run"]:
    sys.exit(0)
mounts, i = {}, 1
while i < len(a) and a[i].startswith("-"):
    if a[i] == "-v":
        src, dst = a[i + 1].split(":")[:2]; mounts[dst] = src; i += 2
    elif a[i] in ("--network", "--user", "--entrypoint"):
        i += 2
    else:
        i += 1
rest = a[i + 1:]
host = lambda p: next((mounts[d] + p[len(d):] for d in sorted(mounts, key=len, reverse=True) if p == d or p.startswith(d + "/")), p)
if rest[:2] == ["-I", "/tool.py"] and rest[2] == "record":
    sys.exit(subprocess.run([sys.executable, "-I", host("/tool.py"), "record", *[host(x) for x in rest[3:]]]).returncode)
sys.exit(0)
'''

root = os.path.join(TMP, "aibridge")
ops = os.path.join(root, "ops")
os.makedirs(os.path.join(ops, "wake"))
for f in ("stack_nonroot.sh", "nonroot_owners.py", "recreate_hermes.sh", "stack_sftp.py"):
    shutil.copy(os.path.join(HERE, f), os.path.join(ops, f))
os.makedirs(os.path.join(ops, "lib"))
os.makedirs(os.path.join(root, "stacks"))
shutil.copy(os.path.join(REPO, "stacks/nonroot.hernik.override.yml"), os.path.join(root, "stacks"))
calls = os.path.join(TMP, "recreate.log")
real_recreate = os.path.join(ops, "recreate_hermes.real.sh")
os.replace(os.path.join(ops, "recreate_hermes.sh"), real_recreate)
open(os.path.join(ops, "recreate_hermes.sh"), "w").write(f'#!/bin/bash\necho "$*" >> {calls}\necho "PASS: stub"\n')
os.chmod(os.path.join(ops, "recreate_hermes.sh"), 0o755)
hub = os.path.join(TMP, "hubdata")
for d in ("hermes-config", "user1-workdir/web", "hermes-videos", "web-outputs", "telegram-outbox", "hermes-ssh-keys",
          "hubdata/people/hernik/inbox"):
    os.makedirs(os.path.join(root if not d.startswith("hubdata") else TMP, d), exist_ok=True)
for f, mode in (("hermes-ssh-keys/id_ed25519", 0o600), ("hermes-ssh-keys/id_ed25519_mcp", 0o600), ("hermes-ssh-keys/known_hosts", 0o644),
                ("hermes-config/.env", 0o600), ("user1-workdir/web/index.html", 0o644)):
    open(os.path.join(root, f), "w").write("x\n")
    os.chmod(os.path.join(root, f), mode)
open(os.path.join(root, ".env"), "w").write(f"LAN_IP=127.0.0.1\nHUB_DIR={hub}\nSTACK_SHARED_GID=10002\nAGENT_UMASK=007\n")
shims = os.path.join(TMP, "shims")
os.makedirs(shims)
open(os.path.join(shims, "docker"), "w").write(FAKE_DOCKER)
os.chmod(os.path.join(shims, "docker"), 0o755)
dlog = os.path.join(TMP, "docker.log")
ENV = dict(os.environ, PATH=shims + os.pathsep + os.environ["PATH"], FAKE_LOG=dlog)


def nr(*args):
    return subprocess.run(["bash", os.path.join(ops, "stack_nonroot.sh"), *args], capture_output=True, text=True, timeout=120, env=ENV, cwd=TMP)


def docker_runs():
    try:
        return [json.loads(x) for x in open(dlog) if json.loads(x)[:1] == ["run"]]
    except OSError:
        return []


def tool_args(run):
    return run[run.index("/tool.py") + 1:] if "/tool.py" in run else []


# 1. dry run: what is taken
r = nr("on", "hernik", "--dry-run")
want = ["hermes-config", "user1-workdir", "hermes-videos", "web-outputs", "telegram-outbox"]
ok(r.returncode == 0 and all(os.path.join(root, w) in r.stdout for w in want) and os.path.join(hub, "people/hernik/inbox") in r.stdout
   and "id_ed25519 " in r.stdout + " " and "id_ed25519_mcp" in r.stdout and "known_hosts" not in r.stdout,
   f"hernik dry run: its five folders, the hub inbox and the two key files (not known_hosts) ({r.stderr.strip()[-200:]})")
ok(not os.path.exists(os.path.join(root, "nonroot")) and not os.path.exists(os.path.join(root, ".owners-before-nonroot")),
   "the dry run writes no marker and no record")
ok(nr("on", "stacks/hernik").returncode == 2 and nr("on", "../hernik").returncode == 2, "only the bare name hernik is the main stack")

# 2. on
open(dlog, "w").close()
r = nr("on", "hernik")
ok(r.returncode == 0, f"on hernik: exit 0 ({r.stderr.strip()[-300:]})")
ok(os.path.exists(os.path.join(root, "nonroot")) and os.path.getsize(os.path.join(root, ".owners-before-nonroot")) > 0
   and (os.stat(os.path.join(root, ".owners-before-nonroot")).st_mode & 0o777) == 0o600,
   "on hernik: the marker ~/aibridge/nonroot and a 0600 record ~/aibridge/.owners-before-nonroot")
runs = docker_runs()
give = [tool_args(x) for x in runs if tool_args(x)[:1] == ["give-shared"]]
mounts = [x for x in runs if tool_args(x)[:1] == ["give-shared"]]
if give:
    vols = {v.split(":")[1]: v.split(":")[0] for v, prev in zip(mounts[0][1:], mounts[0]) if prev == "-v"}
    shared = give[0][3].split(",")
    names = {k: os.path.relpath(v, root) for k, v in vols.items() if k.startswith("/m/")}
    private = sorted(names[f"/m/{i}"] for i in range(len(names)) if str(i) not in shared)
    ok(give[0][1:3] == ["10001:10001", "10002"] and private == ["hermes-config", "hermes-ssh-keys/id_ed25519", "hermes-ssh-keys/id_ed25519_mcp"],
       f"on hernik: shared with group 10002, except persist (hermes-config) and the key files ({private})")
    ok(all(x not in names.values() for x in ("hermes-ssh-keys", "hermes-ssh-keys/known_hosts")), "the key folder and known_hosts are left alone")
else:
    ok(False, "on hernik: give-shared was run")
stops = [json.loads(x) for x in open(dlog) if json.loads(x)[:1] == ["inspect"]]
ok(any("aibridge-hermes-agent" in x for x in stops), "on hernik: the container checked is aibridge-hermes-agent")
ok(open(calls).read().splitlines() == ["hernik", "hernik --web"], "on hernik: the agent is recreated, then its nginx (--web)")
ok(not os.path.exists(os.path.join(ops, "wake", "hernik.hold")), "the hold is gone afterwards (the waker may start hernik again)")
r = nr("on", "hernik")
ok(r.returncode == 0 and "already has the marker" in r.stderr, "a second on is a no-op")
r = nr("status")
ok(r.returncode == 0 and r.stdout.startswith("hernik") and "marker=yes" in r.stdout.splitlines()[0], "status lists hernik first, with its marker")

# 3. recreate_hermes.sh hernik --web (the real script): the compose files
open(dlog, "w").close()
open(os.path.join(root, "docker-compose.override.yml"), "w").write("services: {}\n")
r = subprocess.run(["bash", real_recreate, "hernik", "--web"], capture_output=True, text=True, timeout=60, env=ENV, cwd=TMP)
comp = [json.loads(x) for x in open(dlog) if json.loads(x)[:1] == ["compose"]]
ok(r.returncode == 0 and comp and comp[0][:7] == ["compose", "-f", "docker-compose.yml", "-f", "docker-compose.override.yml", "-f", "stacks/nonroot.hernik.override.yml"]
   and comp[0][7:] == ["up", "-d", "--no-deps", "--force-recreate", "web"],
   f"recreate_hermes.sh hernik with the marker: docker-compose.yml + this host's override + stacks/nonroot.hernik.override.yml ({comp[:1]})")

# 4. off (HUB_DIR taken out of .env meanwhile: the folders found now differ from the ones at `on`, and the record's positions refer to those)
open(dlog, "w").close()
open(calls, "w").close()
env_text = open(os.path.join(root, ".env")).read()
open(os.path.join(root, ".env"), "w").write("".join(x for x in env_text.splitlines(True) if not x.startswith("HUB_DIR=")))
r = nr("off", "hernik")
open(os.path.join(root, ".env"), "w").write(env_text)
ok(r.returncode == 0 and not os.path.exists(os.path.join(root, "nonroot")), f"off hernik: the marker is removed ({r.stderr.strip()[-200:]})")
ok(any(tool_args(x)[:2] == ["restore", "/rec"] for x in docker_runs()), "off hernik: the recorded owners are restored")
rest = [x for x in docker_runs() if tool_args(x)[:1] == ["restore"]]
rvols = [v for v, prev in zip(rest[0][1:], rest[0]) if prev == "-v" and ":/m/" in v] if rest else []
gvols = [v for v, prev in zip(mounts[0][1:], mounts[0]) if prev == "-v" and ":/m/" in v] if mounts else []
ok(rvols and rvols == gvols, "off hernik: the restore uses the folders recorded at `on`, same positions (not a list made again, which lost the hub inbox)")
ok(not os.path.exists(os.path.join(root, ".owners-before-nonroot.paths")), "off hernik: the folder list is archived with the record")
ok(any(f.startswith(".owners-before-nonroot.used-") for f in os.listdir(root)), "off hernik: the record is kept as .used-<time>")
ok(open(calls).read().splitlines() == ["hernik", "hernik --web"], "off hernik: the agent and its nginx are recreated as before")
open(dlog, "w").close()
r = subprocess.run(["bash", real_recreate, "hernik", "--web"], capture_output=True, text=True, timeout=60, env=ENV, cwd=TMP)
comp = [json.loads(x) for x in open(dlog) if json.loads(x)[:1] == ["compose"]]
ok(comp and comp[0][1:2] == ["up"], "recreate_hermes.sh hernik without the marker: bare `docker compose` as before (compose picks its own files)")

# 5. a person stack with SFTP (hereug): the account follows the stack, same folders and port
sd = os.path.join(root, "stacks", "hereug")
for d in ("persist", "workdir/web", "videos", "web-outputs", "telegram-outbox", "sftp"):
    os.makedirs(os.path.join(sd, d))
open(os.path.join(sd, ".env"), "w").write("LAN_IP=127.0.0.1\nSTACK_SHARED_GID=10002\n")
sys.path.insert(0, HERE)
import stack_sftp  # noqa: E402
before = "\n".join(l for l in stack_sftp.compose("hereug", os.path.join(sd, "workdir"), ["web"], "127.0.0.1", 51711).split("\n")
                   if "SFTP_" not in l and l != "    environment:")
open(os.path.join(sd, "sftp", "docker-compose.yml"), "w").write(before)
open(calls, "w").close()
ENV["AIBRIDGE_ROOT"] = root
r = nr("on", "hereug")
after = open(os.path.join(sd, "sftp", "docker-compose.yml")).read()
ok(r.returncode == 0 and open(calls).read().splitlines() == ["hereug", "hereug --web"], f"on hereug: the agent, then its nginx ({r.stderr.strip()[-200:]})")
ok('SFTP_UID: "10001"' in after and 'SFTP_GID: "10002"' in after and 'SFTP_UMASK: "007"' in after and ":51711:2222" in after
   and "/srv/view/web" in after and after.count("/srv/view/") == 1, "on hereug: its SFTP account becomes 10001:10002 umask 007, same folder and port")
r = nr("off", "hereug")
after = open(os.path.join(sd, "sftp", "docker-compose.yml")).read()
ok(r.returncode == 0 and 'SFTP_UID: "0"' in after and 'SFTP_UMASK: "022"' in after, "off hereug: the SFTP account is root again")

# 6. the override renders on the real compose file
have = shutil.which("docker") and subprocess.run(["docker", "compose", "version"], capture_output=True).returncode == 0
if have:
    envf = os.path.join(TMP, "render.env")

    def render(files, extra=""):
        open(envf, "w").write("LAN_IP=127.0.0.1\n" + extra)
        cmd = ["docker", "compose", "-p", "hernik-render"] + sum((["-f", f] for f in files), []) + ["--env-file", envf, "config", "--format", "json"]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=REPO)
        return json.loads(p.stdout) if p.returncode == 0 else None
    base = render([os.path.join(REPO, "docker-compose.yml")])
    nrr = render([os.path.join(REPO, "docker-compose.yml"), os.path.join(REPO, "stacks/nonroot.hernik.override.yml")], "STACK_SHARED_GID=10002\nAGENT_UMASK=007\n")
    if base and nrr:
        h, h0 = nrr["services"]["hermes-agent"], base["services"]["hermes-agent"]
        env = dict(h.get("environment") or {})
        ok(h.get("user") == "10001:10001" and [str(g) for g in h.get("group_add") or []] == ["10002"] and env.pop("AGENT_UMASK") == "007"
           and env.pop("HOME") == "/root" and env == dict(h0.get("environment") or {}),
           "hernik override: the agent's uid, the shared group, AGENT_UMASK and HOME; the environment otherwise unchanged")
        ok({k: v for k, v in h.items() if k not in ("user", "group_add", "environment")} == {k: v for k, v in h0.items() if k not in ("environment",)},
           "hernik override: nothing else of hermes-agent changes (volumes, caps, limits)")
        ok("DAC_READ_SEARCH" in (nrr["services"]["web"].get("cap_add") or []) and
           all(nrr["services"][n] == base["services"][n] for n in base["services"] if n not in ("hermes-agent", "web")),
           "hernik override: nginx gets DAC_READ_SEARCH, no other service is touched")
    else:
        ok(False, "docker-compose.yml with and without stacks/nonroot.hernik.override.yml render")
else:
    print("skip  docker compose is not installed: the render checks need it")

subprocess.run(["chmod", "-R", "u+rwX", TMP])
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'all stack_nonroot hernik checks passed'}")
sys.exit(1 if FAILS else 0)
