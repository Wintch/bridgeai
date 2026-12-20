#!/usr/bin/env python3
"""Offline test: the always-on workers write into an unprivileged space (the person's agent runs as uid 10001 with a shared group, ops/stack_nonroot.sh)
the way the agent itself would, so nothing they leave is a root file the agent cannot edit (workers/worker.py space_user, workers/apply.py
settle, workers/agenda_file.py).

Covers: the uid is the image's AGENT_UID everywhere; a space is "unprivileged" only when its folder is that uid's, setgid, with a non-root group; in
such a space every container that writes there (subs/jobnight, `hub revista`, the agenda one-shots, the ledger) runs as 10001:<group> with
umask 007 and no capabilities, and a root stack keeps exactly the old flags; the Docker host's project sync (npm ci, delivered files)
does the same; jobnight's early-alert folder is shared with the container,
and a worker user outside the space's group fails with `space_group` before any container; apply.py gives what it creates in such a folder
0660/2770 and (as root) to the agent, and keeps 0644/0755 elsewhere; the agenda keeps the bot's mode and a lock both sides can open.
The uid cannot be 10001 here without root, so the checks that need "a folder of the agent" set the module's AGENT_UID to this user's uid.
WORKER_S7_DOCKER=1 also runs a real container (debian) as 10001:<gid> with the same umask wrapper on a setgid folder.
Run: python3 -I worker_s7_selftest.py"""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
WDIR = os.path.join(HERE, "workers")
sys.path.insert(0, WDIR)
import agenda_file  # noqa: E402
import apply as applymod  # noqa: E402
import worker  # noqa: E402

FAILS = []
TMP = tempfile.mkdtemp(prefix="worker-s7-")
REAL_UID = worker.AGENT_UID


def ok(cond, what):
    print(("ok   " if cond else "FAIL ") + what)
    if not cond:
        FAILS.append(what)


def mode(p):
    return stat.S_IMODE(os.lstat(p).st_mode)


def space(name, shared=True):
    d = os.path.join(TMP, name, "workdir")
    os.makedirs(d)
    os.chmod(d, 0o2775 if shared else 0o755)
    return d


def config(lwd, jobs):
    p = os.path.join(TMP, "workers.json")
    json.dump({"image": "aibridge-hermes-agent:test", "apply": "docker", "state_dir": os.path.join(TMP, "state"),
               "types": {"jobnight": {"schedule": "*-*-* 04:30:00"}, "subs": {"schedule": "*-*-* 00/3:00:00"}},
               "people": {"s": {"local_workdir": lwd, "jobs": jobs}}}, open(p, "w"))
    return worker.load_config(p)


def flags(cmd):
    """(--user value or None, cap-add list, the argv after the image)"""
    user = cmd[cmd.index("--user") + 1] if "--user" in cmd else None
    caps = [cmd[i + 1] for i, x in enumerate(cmd) if x == "--cap-add"]
    img = next(i for i, x in enumerate(cmd) if x.startswith("aibridge-hermes-agent:"))
    return user, caps, cmd[img + 1:]


# 1. one uid everywhere
df = open(os.path.join(HERE, "Dockerfile.hermes-agent")).read()
m = re.search(r"^ARG AGENT_UID=(\d+)$", df, re.M)
ok(bool(m) and int(m.group(1)) == worker.AGENT_UID == applymod.AGENT_UID == 10001,
   "the worker, apply.py and the image agree on the agent's uid (10001)")
ok(worker.SPACE_UMASK == "007", "the umask of a write into an S7 space is the agent's (007: never others)")

# 2. what counts as an unprivileged space
gid = os.getgid()
s7, plain = space("s7"), space("plain", shared=False)
ok(worker.space_user(s7) is None, "a folder that is not the agent's uid is a root stack (the containers stay root)")
worker.AGENT_UID = applymod.AGENT_UID = os.getuid()
ok(worker.space_user(s7) == f"{os.getuid()}:{gid}", "the agent's folder, setgid, non-root group: an S7 space, run as uid:group")
ok(worker.space_user(plain) is None, "the agent's folder without setgid (owner-only S7, no shared group) is not taken as shared")
ok(worker.space_user(os.path.join(TMP, "none")) is None, "a missing folder is not an S7 space")

# 3. subs/jobnight container flags
cfg = config(s7, {"jobnight": {"timezone": "UTC"}, "subs": {}})
j = worker.JobnightJob(cfg, "s")
j.user = worker.space_user(s7)
os.makedirs(os.path.join(s7, "jobfinder"), exist_ok=True)
ok(j.prepare_space() is None, "jobnight: the S7 space is ready when this user is in its group")
out = os.path.join(j.copy, "out")
ok(mode(out) == 0o2770 and os.stat(out).st_gid == gid, "jobnight: the early-alert folder is shared with the container (group, setgid, 2770)")
cmd = j.docker_cmd("t")
user, caps, tail = flags(cmd)
ok(user == f"{os.getuid()}:{gid}" and caps == [], "S7 jobnight: runs as the agent with the space's group and no capabilities")
ok(tail[:2] == ["-c", 'umask 007; exec python3 "$1"'] and tail[-1] == worker.SCRIPTS["jobnight"] and "chown" not in " ".join(tail),
   "S7 jobnight: umask 007 before the script, and no chown of the person's files")
ok("no-new-privileges" in cmd and cmd[cmd.index("--cap-drop") + 1] == "ALL", "S7 jobnight: still no new privileges, every capability dropped")
ok(all(mode(p) & 0o004 for p in (os.path.join(j.copy, "hermes-config.yaml"),)), "jobnight: the zone file is readable by the container's uid")
j.user = None
user, caps, tail = flags(j.docker_cmd("t"))
ok(user is None and caps == list(worker.CAPS) and "chown" in tail[1], "a root stack: the old flags (root, the stacks' capabilities)")
j.user = "10001:4242424"   # a group this user is not in
ok(j.prepare_space() == "space_group", "jobnight: a worker user outside the space's group gets space_group, before any container")
sj = worker.SubsJob(cfg, "s")
sj.user = worker.space_user(s7)
user, caps, tail = flags(sj.docker_cmd("t"))
ok(user and caps == [] and tail[-1] == worker.SCRIPTS["subs"] and "umask 007" in tail[1], "S7 subs: as the agent, umask 007, no capabilities")

# 4. a run in a space whose group this user is not in: one failed event, no container
calls = []
orig_space_user = worker.space_user
worker.space_user = lambda p: "10001:4242424"
j2 = worker.JobnightJob(cfg, "s")
j2.run_container = lambda: calls.append(1) or ("ok", 0, "")
rc = j2.run()
worker.space_user = orig_space_user
evs = [json.loads(x) for x in open(os.path.join(TMP, "state", "events.jsonl"))]
ok(rc == 1 and not calls and evs[-1]["subject"] == "ev.worker.jobnight.failed" and evs[-1]["data"].get("reason") == "space_group",
   "a run that cannot share the folder fails with space_group and starts no container")

# 5. the one-shots and `hub revista`
c = worker.oneshot(cfg, [(s7, "/workdir", False)], worker.APPLY_CAPS, ["-", "read", "/workdir"], stdin=True, user=f"{os.getuid()}:{gid}")
user, caps, tail = flags(c)
ok(user and caps == [] and tail[:2] == ["-c", 'umask 007; exec "$@"'] and tail[2:] == ["sh", "python3", "-", "read", "/workdir"],
   "S7 agenda one-shot: as the agent, umask 007, python3 reads its script from stdin as before")
user, caps, tail = flags(worker.oneshot(cfg, [(s7, "/workdir", False)], worker.APPLY_CAPS, ["-", "read", "/workdir"], stdin=True))
ok(user is None and caps == list(worker.APPLY_CAPS) and tail == ["-", "read", "/workdir"], "a root stack's agenda one-shot is unchanged")
seen = []
real_run = subprocess.run
subprocess.run = lambda cmd, **k: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0, b'{"agenda": {}}\n', b"")
try:
    worker.agenda_call(dict(cfg, apply="docker"), plain, "start", "x", 1)   # a root stack's folder: a one-shot as root
    worker.record_ledger(cfg, "s", {"id": "a1", "type": "subs"}, "subs", "listo", "", 1, 2)
finally:
    subprocess.run = real_run
ok(len(seen) == 2 and "--user" not in seen[0], "agenda_call on a root stack's folder: root as before")
ok(flags(seen[1])[0] == f"{os.getuid()}:{gid}" and "/usr/local/bin/trabajos" in seen[1], "the work ledger of an S7 space is written as the agent")
rv = worker.RevistaJob.__new__(worker.RevistaJob)
rv.tc, rv.cfg, rv.kind = {"memory": "256m", "cpus": 0.5, "pids": 64}, cfg, "revista"
user, caps, tail = flags(rv.small_docker("n", [(s7, "/workdir", False)], worker.APPLY_CAPS, "python3", ["/usr/local/bin/hub", "revista"],
                                         user=f"{os.getuid()}:{gid}"))
ok(user and caps == [] and tail[-3:] == ["python3", "/usr/local/bin/hub", "revista"] and "umask 007" in tail[1],
   "S7 `hub revista` (it writes .revista.json, .hub-read.json): as the agent, umask 007")
user, caps, tail = flags(rv.small_docker("n", [], ("DAC_OVERRIDE",), "python3", ["-", "/p"], stdin=True))
ok(user is None and caps == ["DAC_OVERRIDE"] and tail == ["-", "/p"], "the read-only space reader keeps root with DAC_OVERRIDE (it writes nothing)")

# 6. apply.py: what it creates takes the folder's way
inbox = os.path.join(TMP, "inbox")
for wd, shared in ((s7, True), (plain, False)):
    a = applymod.Applier(wd)
    src = os.path.join(inbox, "x.md")
    os.makedirs(inbox, exist_ok=True)
    open(src, "w").write("m\n")
    a.save_magazine(src, os.path.join(wd, "revista"), "2026-12-01")
    f, d = os.path.join(wd, "revista", "2026-12-01.md"), os.path.join(wd, "revista")
    data = os.path.join(wd, "jobfinder", "data")
    os.makedirs(data, exist_ok=True)
    os.chmod(data, 0o2770 if shared else 0o755)
    open(src, "w").write(json.dumps({"runs": 1, "rows": []}))
    a.merge_pending_file(src, data)
    open(src, "w").write(json.dumps({"ts": 1, "cat": "scan_zero", "n": 1}) + "\n")
    a.append_signals(src, os.path.join(wd, ".early-signals.jsonl"))
    got = (mode(f), mode(d), mode(os.path.join(data, ".jobpush-pending.json")), mode(os.path.join(data, ".jobpush-pending.lock")),
           mode(os.path.join(wd, ".early-signals.jsonl")))
    want = (0o660, 0o2770, 0o660, 0o660, 0o660) if shared else (0o644, 0o755, 0o644, 0o644, 0o644)
    ok(got == want, ("S7 folder: apply.py makes files 0660 and folders 2770 (the agent's umask 007, group shared)" if shared else
                     "a root stack's folder: apply.py keeps 0644 files and 0755 folders") + f" {[oct(x) for x in got]}")
    ok(all(os.stat(p).st_gid == os.stat(wd).st_gid for p in (f, d)), "what apply.py creates keeps the folder's group" + (" (setgid)" if shared else ""))
chowns = []
real_geteuid, real_lchown = os.geteuid, os.lchown
os.geteuid, os.lchown = (lambda: 0), (lambda p, u, g: chowns.append((os.path.basename(p), u, g)))
try:
    a = applymod.Applier(s7)
    open(src, "w").write("m\n")
    a.save_magazine(src, os.path.join(s7, "revista"), "2026-12-02")
    a2 = applymod.Applier(plain)
    open(src, "w").write("m\n")
    a2.save_magazine(src, os.path.join(plain, "revista"), "2026-12-02")
finally:
    os.geteuid, os.lchown = real_geteuid, real_lchown
ok(chowns and all(u == os.getuid() and g == gid for _, u, g in chowns) and len(chowns) == 1,
   "as root, apply.py gives what it creates in an S7 folder to the agent and the space's group, and nothing in a root stack's folder")
# a chmod by root without CAP_FSETID (the apply one-shot's caps) clears setgid on a folder of another group: a folder apply.py makes in an
# S7 space must come out 2770 from mkdir itself (umask 007, setgid inherited) and never be chmodded, or what goes below it is root's 0644
dir_chmods = []
real_chmod = os.chmod
os.chmod = lambda p, m, *a, **k: (dir_chmods.append(p) if os.path.isdir(p) else None, real_chmod(p, m, *a, **k))[1]
try:
    a = applymod.Applier(s7)
    open(src, "w").write("x\n")
    a.copy_new(src, os.path.join(s7, "descargas", "chan", "sub", "a.srt"))
finally:
    os.chmod = real_chmod
nested = [os.path.join(s7, "descargas"), os.path.join(s7, "descargas", "chan"), os.path.join(s7, "descargas", "chan", "sub")]
ok(not dir_chmods and all(mode(p) == 0o2770 for p in nested) and mode(os.path.join(nested[-1], "a.srt")) == 0o660,
   f"S7 folder: nested folders apply.py makes are 2770 with no chmod (setgid survives a root without CAP_FSETID) {dir_chmods}")
link = os.path.join(s7, "revista", "lnk")
os.symlink("/etc/passwd", link)
try:
    applymod.Applier(s7).settle(link, os.path.join(s7, "revista"))
    ok(False, "settle refuses a link")
except OSError:
    ok(True, "settle never changes a link (or what it points at)")

# 7. the agenda keeps the bot's mode, and its lock opens for both sides
old = os.umask(0o007)
try:
    path, lock = agenda_file.paths(s7)
    json.dump({"entries": [{"id": "a1", "type": "recordatorio", "text": "x", "at": "2026-12-01T10:00", "tz": "UTC"}]}, open(path, "w"))
    os.chmod(path, 0o660)
    agenda_file.mutate(s7, lambda by: (None, True))
    ok(mode(path) == 0o660 and mode(lock) == 0o660, f"agenda: the replaced file keeps the bot's 0660 and the new lock is 0660 ({oct(mode(path))}, {oct(mode(lock))})")
    os.chmod(path, 0o644)
    agenda_file.mutate(s7, lambda by: (None, True))
    ok(mode(path) == 0o640, "agenda: never wider than the owner's and the group's read/write (0644 -> 0640)")
finally:
    os.umask(old)

# 8. the Docker host's project sync (ops/project_sync.py) writes into a person's workdir too
sys.path.insert(0, os.path.join(HERE, "ops"))
import project_sync  # noqa: E402
ok(project_sync.AGENT_UID == 10001, "project_sync agrees on the agent's uid")
project_sync.AGENT_UID = os.getuid()
pc = project_sync.npm_cmd(s7, "true")
ok(pc[pc.index("--user") + 1] == f"{os.getuid()}:{gid}" and pc[-1] == "umask 007; true", "project sync in an S7 space: npm ci as the agent, umask 007")
pc = project_sync.npm_cmd(plain, "true")
ok("--user" not in pc and pc[-1] == "true", "project sync in a root stack: npm ci as root, as before")
os.makedirs(os.path.join(s7, "jobfinder"), exist_ok=True)
project_sync.write_atomic(os.path.join(s7, "jobfinder"), "scan.mjs", b"x", 0o644)
project_sync.write_atomic(os.path.join(s7, "jobfinder"), "run.sh", b"x", 0o755)
os.makedirs(os.path.join(plain, "jobfinder"), exist_ok=True)
project_sync.write_atomic(os.path.join(plain, "jobfinder"), "scan.mjs", b"x", 0o644)
ok((mode(os.path.join(s7, "jobfinder", "scan.mjs")), mode(os.path.join(s7, "jobfinder", "run.sh")), mode(os.path.join(plain, "jobfinder", "scan.mjs")))
   == (0o664, 0o775, 0o644), "project sync: a delivered file is group-writable in an S7 folder (0664/0775), unchanged elsewhere (0644)")
# a new subfolder is the host account's (not the agent's): it must still be the group's to write in, and so must what lands in it
old = os.umask(0o022)
try:
    project_sync.write_atomic(os.path.join(s7, "jobfinder"), "modes/new/es.md", b"x", 0o644)
    project_sync.write_atomic(os.path.join(plain, "jobfinder"), "modes/new/es.md", b"x", 0o644)
finally:
    os.umask(old)
ok((mode(os.path.join(s7, "jobfinder", "modes")), mode(os.path.join(s7, "jobfinder", "modes", "new")),
    mode(os.path.join(s7, "jobfinder", "modes", "new", "es.md"))) == (0o2770, 0o2770, 0o664)
   and (mode(os.path.join(plain, "jobfinder", "modes")), mode(os.path.join(plain, "jobfinder", "modes", "new", "es.md"))) == (0o755, 0o644),
   "project sync: new subfolders in an S7 project are 2770 and files in them 0664; a root stack's stay 0755/0644")
project_sync.AGENT_UID = 10001

worker.AGENT_UID = applymod.AGENT_UID = REAL_UID

# 9. optional: a real container as 10001:<gid> with the same wrapper
if os.environ.get("WORKER_S7_DOCKER") == "1":
    d = os.path.join(TMP, "real")
    os.makedirs(d)
    os.chmod(d, 0o2777)
    img = os.environ.get("WORKER_S7_IMAGE", "debian:13")
    r = subprocess.run(["docker", "run", "--rm", "--network", "none", "--security-opt", "no-new-privileges", "--cap-drop", "ALL",
                        "--user", f"10001:{gid}", "-v", f"{d}:/workdir", "--entrypoint", "/bin/sh", img, "-c",
                        f'umask {worker.SPACE_UMASK}; exec "$@"', "sh", "sh", "-c", "echo x > /workdir/f; mkdir /workdir/sub; echo y > /workdir/sub/g"],
                       capture_output=True, text=True, timeout=120)
    sts = [os.stat(os.path.join(d, p)) for p in ("f", "sub", "sub/g")] if r.returncode == 0 else []
    ok(r.returncode == 0 and [(s.st_uid, s.st_gid, stat.S_IMODE(s.st_mode)) for s in sts] == [(10001, gid, 0o660), (10001, gid, 0o2770), (10001, gid, 0o660)],
       f"real container: files 10001:<group> 0660, folders 2770 (setgid inherited) ({r.stderr.strip()[-200:]})")
    subprocess.run(["docker", "run", "--rm", "-v", f"{d}:/d", "--entrypoint", "rm", img, "-rf", "/d/f", "/d/sub"], capture_output=True, timeout=60)
else:
    print("skip real container check (WORKER_S7_DOCKER=1 runs it)")

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'all worker S7 checks passed'}")
sys.exit(1 if FAILS else 0)
