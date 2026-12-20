#!/usr/bin/env python3
"""Offline test: the always-on runner and apply.py follow no link in a folder somebody else can write (WORKERS.md "Links in a
person's folder"): a person's workdir and persist, the runner's local copy that a job container writes, and their twins on the
Docker host. Everything is in a throwaway folder; `ssh` and `docker` are the fakes of workers_selftest.py, first in PATH; rsync is
the real one. "outside" stands for what the person must not reach (another person's files, the runner's own).
Run: python3 -I worker_links_selftest.py"""
import errno
import json
import os
import shutil
import signal
import stat
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "workers"))
import workers_selftest as base   # noqa: E402  (the fakes, ok(), write(), read())
import agenda_file                # noqa: E402
import apply as applymod          # noqa: E402
import avisos                     # noqa: E402
import background                 # noqa: E402
import revista_job                # noqa: E402
import status_push                # noqa: E402
import worker                     # noqa: E402

ok, write, read = base.ok, base.write, base.read
MARK = "SYNTHETIC-OUTSIDE-MARK"


def link(path, target):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.unlink(path)
    os.symlink(target, path)


def holds_mark(root):
    """Regular files under root (no link followed) that hold the mark."""
    found = []
    for d, _, files in os.walk(root):
        for n in files:
            p = os.path.join(d, n)
            if stat.S_ISREG(os.lstat(p).st_mode) and MARK in open(p, "rb").read().decode("utf-8", "replace"):
                found.append(os.path.relpath(p, root))
    return found


def listing(root):
    return sorted(os.path.relpath(os.path.join(d, n), root) for d, dirs, files in os.walk(root) for n in dirs + files)


def vols(cmd):
    return {cmd[i + 1].split(":")[1]: cmd[i + 1].split(":")[0] for i, x in enumerate(cmd) if x == "-v"}


def containers(e):
    return [x for x in e.log("docker.log") if x[0] == "run" and "--network" in x and x[x.index("--network") + 1] == "bridge"]


def events(e, stack, event):
    return [x["data"] for x in e.events() if x["subject"].endswith("." + event) and x["data"].get("stack") == stack]


def jobfinder(root):
    for f in ("scan.mjs", "portals.yml", "config/profile.yml", "node_modules/dep/bin.js"):
        write(os.path.join(root, f), "x\n")
    write(os.path.join(root, "data", "pipeline.md"), "# Pipeline\n- [ ] https://example.org/job/1 | A | one\n")
    os.makedirs(os.path.join(root, "node_modules", ".bin"), exist_ok=True)
    link(os.path.join(root, "node_modules", ".bin", "dep"), "../dep/bin.js")


# ---------------------------------------------------------------- local data: the bind mounts
def test_local_mounts(e):
    outside = os.path.join(e.tmp, "outside")
    write(os.path.join(outside, "key"), MARK)
    jobfinder(os.path.join(outside, "jobfinder"))
    write(os.path.join(outside, "subs", "channels.json"), "{}")
    spaces, people = {}, {}
    for s in ("bad-prefs", "bad-jf", "bad-subs", "good", "inside"):
        lw = spaces[s] = os.path.join(e.tmp, "spaces", s, "workdir")
        jobfinder(os.path.join(lw, "jobfinder"))
        write(os.path.join(lw, "descargas", "channels.json"), json.dumps({"c": {}}))
        os.makedirs(os.path.join(lw, "descargas", "c"), exist_ok=True)
        people[s] = {"local_workdir": lw, "jobs": {"jobnight": {"timezone": "UTC"}, "subs": {}}}
    link(os.path.join(spaces["bad-prefs"], ".prefs.json"), os.path.join(outside, "key"))
    link(os.path.join(spaces["bad-jf"], "jobfinder"), os.path.join(outside, "jobfinder"))
    link(os.path.join(spaces["bad-subs"], "descargas"), "../../../outside/subs")
    os.rename(os.path.join(spaces["inside"], "descargas"), os.path.join(spaces["inside"], "real-subs"))
    link(os.path.join(spaces["inside"], "descargas"), "real-subs")
    via = os.path.join(e.tmp, "operator-link")          # the operator's own link above the person's folder keeps working
    link(via, spaces["good"])
    people["good"]["local_workdir"] = via
    cfg = e.config(people=people)
    cfg.pop("host")
    json.dump(cfg, open(e.cfgfile, "w"))

    for jtype, behavior, bad in (("jobnight", "noop", ("bad-prefs", "bad-jf")), ("subs", "noop", ("bad-subs",))):
        e.set("behavior", behavior)
        e.clear_logs()
        r = e.worker("run", jtype)
        runs = containers(e)
        names = sorted(a[a.index("--name") + 1].rsplit(jtype + "-", 1)[1] for a in runs)
        ok(r.returncode == 1 and names == sorted(set(people) - set(bad)),
           f"local {jtype}: a link leaving the workdir refuses that person's job only ({names}) {r.stderr.strip()[-200:]}")
        ok(all(any(d.get("reason") == "linked_outside" for d in events(e, s, "failed")) for s in bad),
           f"local {jtype}: the refusal is in the event log (linked_outside)")
        for a in runs:
            v = vols(a)
            s = a[a.index("--name") + 1].rsplit(jtype + "-", 1)[1]
            state_ok = all(src == people[s]["local_workdir"] or (src.startswith(e.state + os.sep) and os.path.realpath(src) == src)
                           for src in v.values())
            ok(state_ok and v.get("/workdir") == people[s]["local_workdir"] and not any(d.startswith("/workdir/") for d in v)
               and a[a.index("-w") + 1] == "/",
               f"local {jtype} {s}: mounts only the workdir root and the runner's own files, nothing inside /workdir, starts in /")
        if jtype == "subs":
            a = runs[0]
            ok("WORKER_JOBS_FILE=/worker/no-worker-jobs" in a and "SUBS_PARENT=/workdir/descargas" in a,
               "local subs: the whole workdir is mounted, so .worker-jobs is pointed away and the subtitles folder named by its path")


def test_agent_folder_never_root(e):
    """A folder of the agent's uid whose setgid bit the agent cleared still runs its jobs unprivileged."""
    lw = os.path.join(e.tmp, "agent", "workdir")
    jobfinder(os.path.join(lw, "jobfinder"))
    os.makedirs(os.path.join(lw, "descargas"))
    os.chmod(lw, 0o755)
    cfg = e.config(people={"s": {"local_workdir": lw, "jobs": {"subs": {}}}})
    cfg = worker.load_config(e.cfgfile)
    real = worker.AGENT_UID
    worker.AGENT_UID = os.getuid()
    try:
        seen = []
        j = worker.SubsJob(cfg, "s")
        j.run_container = lambda: seen.append(j.docker_cmd("t")) or ("ok", 0, "")
        j.after_run = lambda out: {}
        j.waiting = lambda: 0
        j.run()
        cmd = seen[0] if seen else []
        ok("--user" in cmd and cmd[cmd.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}" and "--cap-add" not in cmd,
           "an agent-owned folder without setgid: the job container runs as the agent, never as root with capabilities")
    finally:
        worker.AGENT_UID = real


# ---------------------------------------------------------------- pull mode: the Docker host's side
def test_pull(e):
    outside = os.path.join(e.tmp, "outside-host")
    write(os.path.join(outside, "key"), MARK)
    write(os.path.join(outside, "conf.json"), json.dumps({"closing_told": [MARK]}))
    write(os.path.join(outside, "authorized"), "keep\n")
    jobfinder(os.path.join(outside, "jobfinder"))
    write(os.path.join(outside, "jobfinder", "cv.md"), MARK)
    write(os.path.join(outside, "subs", "channels.json"), json.dumps({"c": {}}))
    write(os.path.join(outside, "subs", "c", "A [AAAAAAAAAAA].srt"), MARK)
    wd = os.path.join(e.host, "stack-b", "workdir")
    jf = os.path.join(wd, "jobfinder")
    jobfinder(jf)
    wa = os.path.join(e.host, "stack-a", "workdir")
    write(os.path.join(wa, "descargas", "channels.json"), json.dumps({"c": {}}))
    write(os.path.join(wa, "descargas", "c", "Own [OWNOWNOWN01].srt"), "own\n")
    e.config()
    base_b = os.path.join(e.state, "stack-b", "jobnight")
    copy = os.path.join(base_b, "copy")
    local = os.path.join(copy, "jobfinder")
    staging = os.path.join(e.host, "inbox", ".collect")
    os.mkfifo(os.path.join(jf, "pipe"))

    # ordinary folders first: what a pull brought before it still brings
    e.set("behavior", "jobnight")
    write(os.path.join(jf, "data", ".jobpush-state.json"), json.dumps({"night_done": "2026-11-20"}))
    r = e.worker("run", "jobnight")
    ok(r.returncode == 0 and os.path.islink(os.path.join(local, "node_modules", ".bin", "dep"))
       and os.readlink(os.path.join(local, "node_modules", ".bin", "dep")) == "../dep/bin.js"
       and read(os.path.join(local, "scan.mjs")) == "x\n",
       f"pull: the jobfinder arrives with its node_modules links as links ({r.stderr.strip()[-200:]})")
    ok(not os.path.lexists(os.path.join(local, "pipe")), "pull: a FIFO in the jobfinder is not copied to this machine")
    ok(not listing(staging) or all(not os.path.isfile(os.path.join(staging, p)) for p in listing(staging)),
       "pull: nothing staged stays on the host")

    # links the person makes on the host
    link(os.path.join(wd, ".prefs.json"), os.path.join(outside, "key"))
    write(os.path.join(jf, "data", ".jobpush-state.json"), json.dumps({"night_done": "2026-11-21", "last_message": 7}))
    link(os.path.join(jf, "data", ".jobpush-state.json.tmp"), os.path.join(outside, "authorized"))
    link(os.path.join(jf, "data", "pipeline.md"), os.path.join(outside, "authorized"))   # offers of run 1 are re-added to it
    link(os.path.join(jf, "cv.md"), os.path.join(outside, "key"))
    os.unlink(os.path.join(local, "data", ".jobpush-state.json"))                        # first state merge
    e.set("behavior", "noop")
    e.clear_logs()
    r = e.worker("run", "jobnight")
    ok(read(os.path.join(outside, "authorized")) == "keep\n",
       "pull: a linked state temp file or pipeline.md never writes into the runner's own files")
    ok(not holds_mark(base_b), f"pull: a linked .prefs.json or file in the jobfinder brings nothing from outside ({holds_mark(base_b)})")
    ok(all(os.path.realpath(src).startswith(e.state + os.sep) for a in containers(e) for src in vols(a).values()),
       "pull: no mount source resolves outside the runner's state")
    ok({"unsafe_prefs", "unsafe_pipeline"} <= {d.get("reason") for d in events(e, "stack-b", "refused")},
       "pull: the refused files are in the event log")

    os.unlink(os.path.join(wd, ".prefs.json"))
    os.symlink(os.path.join(outside, "made-by-the-runner"), os.path.join(wd, ".prefs.json"))
    os.unlink(os.path.join(copy, "prefs.json"))
    e.worker("run", "jobnight")
    ok(not os.path.exists(os.path.join(outside, "made-by-the-runner")), "pull: a dangling .prefs.json link creates nothing")
    os.unlink(os.path.join(wd, ".prefs.json"))

    for root in (jf, local):                                                             # only the state file is a link now
        for n in (".jobpush-state.json.tmp", ".jobpush-state.json", "pipeline.md"):
            if os.path.lexists(os.path.join(root, "data", n)):
                os.unlink(os.path.join(root, "data", n))
    link(os.path.join(jf, "data", ".jobpush-state.json"), os.path.join(outside, "conf.json"))
    e.worker("run", "jobnight")
    ok(not holds_mark(base_b), "pull: a linked state file on the host is not read into the job's state")

    # a destination the job turned into a link to a folder: rsync must not write into it
    write(os.path.join(wd, ".prefs.json"), json.dumps({"avisos": "noche"}))
    os.makedirs(os.path.join(outside, "dir"), exist_ok=True)
    link(os.path.join(copy, "prefs.json"), os.path.join(outside, "dir"))
    e.worker("run", "jobnight")
    ok(not os.listdir(os.path.join(outside, "dir")) and "noche" in (read(os.path.join(copy, "prefs.json")) or ""),
       "pull: a link left as the destination of a single file is replaced, not written through")

    # the whole folder, or data/, as a link: refused, nothing of the other person's pulled or moved
    shutil.rmtree(os.path.join(jf, "data"))
    victim = os.path.join(outside, "jobfinder", "data")
    write(os.path.join(victim, ".jobpush-pending.json"), json.dumps({"runs": 1, "rows": []}))
    link(os.path.join(jf, "data"), victim)
    e.clear_logs()
    r = e.worker("run", "jobnight")
    ok(not containers(e) and os.path.isfile(os.path.join(victim, ".jobpush-pending.json")) and not holds_mark(base_b),
       "pull: a linked data/ refuses the run")
    link(jf, "../../../outside-host/jobfinder")
    e.clear_logs()
    r = e.worker("run", "jobnight")
    ok(r.returncode == 1 and not containers(e) and not holds_mark(base_b)
       and os.path.isfile(os.path.join(victim, ".jobpush-pending.json"))
       and events(e, "stack-b", "failed")[-1].get("reason") == "linked_folder",
       f"pull: a jobfinder that is a link is refused (linked_folder), nothing of it copied ({holds_mark(base_b)})")

    # subs
    e.set("behavior", "subs")
    r = e.worker("run", "subs")
    ok(r.returncode == 0 and os.path.isfile(os.path.join(e.state, "stack-a", "subs", "copy", "c", "Own [OWNOWNOWN01].srt")),
       f"pull subs: an ordinary folder as before ({r.stderr.strip()[-200:]})")
    link(os.path.join(wa, "descargas"), os.path.join(outside, "subs"))
    e.clear_logs()
    r = e.worker("run", "subs")
    ok(r.returncode == 1 and not containers(e) and not holds_mark(os.path.join(e.state, "stack-a"))
       and events(e, "stack-a", "failed")[-1].get("reason") == "linked_folder",
       "pull subs: a subtitles folder that is a link is refused, nothing of it copied")


# ---------------------------------------------------------------- links the job container leaves in the local copy
def test_copy_after_container(e):
    outside = os.path.join(e.tmp, "outside-copy")
    write(os.path.join(outside, "file"), MARK + "\n")
    write(os.path.join(outside, "data", ".jobpush-pending.json"), json.dumps({"mark": MARK}))
    write(os.path.join(outside, "data", "pipeline.md"), "- https://example.org/x | " + MARK + "\n")
    write(os.path.join(outside, "chan", "A [AAAAAAAAAAA].srt"), MARK)
    e.config()
    cfg = worker.load_config(e.cfgfile)
    cfg["state_dir"] = os.path.join(e.tmp, "state-unit")

    j = worker.JobnightJob(cfg, "stack-b")
    j._before = set()
    link(os.path.join(j.local, "data"), os.path.join(outside, "data"))
    link(os.path.join(j.copy, "out", "early-signals.jsonl"), os.path.join(outside, "file"))
    got = j.after_run("")
    ok(got == {"pipeline_new": 0, "pending": 0, "signals": 0} and not listing(j.outgoing)
       and os.path.isfile(os.path.join(outside, "data", ".jobpush-pending.json")) and j.pipeline_lines() == [],
       "after a run: a linked data/ or early-signals file is neither read nor moved")
    os.unlink(os.path.join(j.local, "data"))
    link(os.path.join(j.local, "data", ".jobpush-pending.json"), os.path.join(outside, "file"))
    j.after_run("")
    ok(not listing(j.outgoing), "after a run: a linked night summary is not moved into outgoing/")
    write(j.added, json.dumps({"ts": 4102444800, "line": "- https://example.org/added"}) + "\n")
    link(os.path.join(j.local, "data", "pipeline.md"), os.path.join(outside, "file"))
    j.readd_pipeline()
    ok(read(os.path.join(outside, "file")) == MARK + "\n", "a pipeline.md the job turned into a link is not appended to")

    os.unlink(os.path.join(j.local, "data", "pipeline.md"))
    os.link(os.path.join(outside, "file"), os.path.join(j.local, "data", "pipeline.md"))
    j.readd_pipeline()
    ok(read(os.path.join(outside, "file")) == MARK + "\n", "a pipeline.md that is a hard link to another file is not appended to")

    s = worker.SubsJob(cfg, "stack-a")
    write(os.path.join(s.copy, "channels.json"), json.dumps({"c": {}}))
    os.makedirs(os.path.join(s.copy, "c"), exist_ok=True)
    s._before = s.snapshot()
    link(os.path.join(s.copy, "c"), os.path.join(outside, "chan"))
    link(os.path.join(s.copy, ".subs-cooldown"), os.path.join(outside, "file"))
    s.after_run("")
    ok(not holds_mark(s.outgoing) and not listing(s.outgoing),
       f"after a run: a channel folder or pause file turned into a link sends nothing ({listing(s.outgoing)})")
    link(os.path.join(s.copy, "channels.json"), os.path.join(outside, "data", ".jobpush-pending.json"))
    ok(s.channels() == [], "a linked channel registry in the copy is not read")


# ---------------------------------------------------------------- apply.py
def test_apply(tmp):
    wd, inbox, outside = (os.path.join(tmp, n) for n in ("wd", "inbox", "outside"))
    write(os.path.join(outside, "victim"), "keep\n")
    data = os.path.join(wd, "jobfinder", "data")
    os.makedirs(data)
    victim = os.path.join(outside, "victim")
    link(os.path.join(wd, "revista", ".2026-12-01.md.worker-tmp"), victim)      # the old, predictable names
    link(os.path.join(data, ".jobpush-pending.json.part"), victim)

    def run(kind):
        return applymod.main(["--type", kind, "--inbox", inbox, "--workdir", wd])

    write(os.path.join(inbox, "revista", "2026-12-01.md"), "magazine\n")
    run("revista")
    ok(read(victim) == "keep\n" and read(os.path.join(wd, "revista", "2026-12-01.md")) == "magazine\n",
       "apply: a link planted at the temp name of a new file is not written through")
    write(os.path.join(inbox, "pending-20261201T000000.000Z.json"), json.dumps({"runs": 1, "rows": []}))
    run("jobnight")
    ok(read(victim) == "keep\n" and json.load(open(os.path.join(data, ".jobpush-pending.json")))["runs"] == 1,
       "apply: a link planted at the merge's temp name is not written through")
    os.unlink(os.path.join(data, ".jobpush-pending.lock"))
    link(os.path.join(data, ".jobpush-pending.lock"), os.path.join(outside, "new-lock"))
    write(os.path.join(inbox, "pending-20261201T000001.000Z.json"), json.dumps({"runs": 1, "rows": []}))
    ok(run("jobnight") == 1 and not os.path.exists(os.path.join(outside, "new-lock")), "apply: a linked lock is an error, nothing created")
    shutil.rmtree(inbox)

    os.unlink(os.path.join(data, ".jobpush-pending.lock"))
    write(os.path.join(outside, "pending.json"), json.dumps({"runs": 5, "rows": [], "mark": MARK}))
    write(os.path.join(outside, "sig.jsonl"), json.dumps({"cat": "scan_zero", "v": 5}) + "\n")
    link(os.path.join(inbox, "pending-20261201T000002.000Z.json"), os.path.join(outside, "pending.json"))
    link(os.path.join(inbox, "signals-20261201T000002.000Z.jsonl"), os.path.join(outside, "sig.jsonl"))
    run("jobnight")
    ok(not holds_mark(wd) and not os.path.exists(os.path.join(wd, ".early-signals.jsonl")), "apply: a link in the inbox is never read")
    shutil.rmtree(inbox)

    # the race: the folder is swapped for a link after it was looked at, before the file is written
    real = applymod.Applier._write_tmp
    for name, kind, rel, sub in (("new file", "subs", "srt/chan/b.srt", "descargas/chan"),
                                 ("state file", "subs", "state/chan/.ids.cache", "descargas/chan"),
                                 ("magazine", "revista", "revista/2026-12-02.md", "revista")):
        folder, away = os.path.join(wd, sub), os.path.join(outside, "race-" + os.path.basename(rel))
        os.makedirs(away)
        os.makedirs(folder, exist_ok=True)

        def swapping(self, src, dest, folder=folder, away=away):
            os.rename(folder, folder + ".moved")
            os.symlink(away, folder)
            return real(self, src, dest)

        write(os.path.join(inbox, rel), "raced\n")
        applymod.Applier._write_tmp = swapping
        try:
            run(kind)
        finally:
            applymod.Applier._write_tmp = real
        ok(os.listdir(away) == [] and os.path.isdir(folder + ".moved"),
           f"apply ({name}): a folder swapped for a link mid-write gets nothing outside the workdir ({os.listdir(away)})")
        os.unlink(folder)
        os.rename(folder + ".moved", folder)
        shutil.rmtree(inbox, ignore_errors=True)


# ---------------------------------------------------------------- the runner's own reads and writes of a person's files
def test_agenda(tmp):
    wd, outside = os.path.join(tmp, "a-wd"), os.path.join(tmp, "a-outside")
    os.makedirs(wd)
    victim = os.path.join(outside, "victim")
    write(victim, "keep\n")
    os.chmod(victim, 0o600)
    for name in (".agenda-runner.tmp", ".agenda-send.tmp", ".avisos-base.json.tmp"):
        link(os.path.join(wd, name), victim)
    agenda_file.run_op("read", wd, [json.dumps({"send": "ok", "avisos_base": {"tz": "UTC"}})])
    ok(read(victim) == "keep\n" and stat.S_IMODE(os.stat(victim).st_mode) == 0o600
       and read(os.path.join(wd, ".agenda-runner")).strip().isdigit() and "UTC" in read(os.path.join(wd, ".avisos-base.json")),
       "agenda: links planted at the heartbeat's temp names are not written through")

    other = os.path.join(outside, "agenda.json")
    write(other, json.dumps({"entries": [{"id": "a1", "type": "recordatorio", "schedule": "every 1m", "params": {"text": MARK}}]}))
    link(os.path.join(wd, ".agenda.json"), other)
    os.unlink(os.path.join(wd, ".agenda-runner"))
    got = agenda_file.run_op("read", wd, [json.dumps({"send": "ok"})])
    ok(got.get("linked") is True and got["agenda"]["entries"] == [] and not os.path.exists(os.path.join(wd, ".agenda-runner")),
       "agenda: a linked agenda is not read, is reported, and gets no heartbeat")
    ok(agenda_file.run_op("start", wd, ["a1", "4102444800"])["started"] is None and MARK in read(other)
       and os.path.islink(os.path.join(wd, ".agenda.json")), "agenda: a linked agenda is never started or rewritten")
    os.unlink(os.path.join(wd, ".agenda.json"))
    link(os.path.join(wd, ".agenda.lock"), os.path.join(outside, "made"))
    try:
        agenda_file.run_op("mark", wd, ["a1", "omitido"])
    except OSError:
        pass
    ok(not os.path.exists(os.path.join(outside, "made")), "agenda: a linked lock creates nothing")


def test_agenda_tick(e):
    lw = os.path.join(e.tmp, "tick", "workdir")
    other = os.path.join(e.tmp, "tick", "other.json")
    write(other, json.dumps({"entries": [{"id": "a1", "type": "recordatorio", "schedule": "every 1m", "params": {"text": MARK}}]}))
    link(os.path.join(lw, ".agenda.json"), other)
    cfg = e.config(apply="direct", types={}, people={"s": {"local_workdir": lw}})
    cfg.pop("host")
    json.dump(cfg, open(e.cfgfile, "w"))
    r = e.worker("agenda-tick")
    ok(r.returncode == 0 and any(x["subject"] == "ev.worker.agenda.skipped" and x["data"].get("reason") == "agenda_linked"
                                 for x in e.events()) and not any(x["subject"] == "ev.worker.agenda.due" for x in e.events()),
       f"agenda tick: a linked agenda is one skipped event (agenda_linked), nothing runs ({r.stderr.strip()[-200:]})")


def test_reader(tmp):
    persist, wd, outside = (os.path.join(tmp, n) for n in ("r-persist", "r-wd", "r-outside"))
    write(os.path.join(outside, ".env"), "TELEGRAM_BOT_TOKEN=123:" + MARK + "\nTELEGRAM_ALLOWED_USERS=1\n")
    write(os.path.join(outside, "auth.json"), json.dumps({"credential_pool": {"gemini": [{"api_key": MARK}]}}))
    write(os.path.join(outside, "cron", "jobs.json"), json.dumps({"jobs": [{"name": "revista", "prompt": MARK}]}))
    write(os.path.join(outside, "jobs"), "revista\n")
    os.makedirs(wd)
    cmd = [sys.executable, "-I", "-B", "-", persist, wd, "revista", "-", "-"]
    for name, path, target in ((".env", os.path.join(persist, ".env"), ".env"), ("auth.json", os.path.join(persist, "auth.json"), "auth.json"),
                               ("cron/", os.path.join(persist, "cron"), "cron"), (".worker-jobs", os.path.join(wd, ".worker-jobs"), "jobs")):
        shutil.rmtree(persist, ignore_errors=True)
        os.makedirs(persist)
        link(path, os.path.join(outside, target))
        got, code = revista_job.run_reader(cmd, timeout=60)
        ok(got is None and code == "linked", f"space reader: a linked {name} is refused, nothing read through it ({code})")
        os.unlink(path)
    write(os.path.join(persist, ".env"), "TELEGRAM_BOT_TOKEN=1:abc\n")
    got, code = revista_job.run_reader(cmd, timeout=60)
    ok(code == "ok" and got["tg"]["TELEGRAM_BOT_TOKEN"] == "1:abc", "space reader: ordinary files as before")


def test_ledger(tmp):
    wd, outside = os.path.join(tmp, "l-wd"), os.path.join(tmp, "l-outside")
    os.makedirs(wd)
    os.makedirs(outside)
    os.chmod(outside, 0o755)
    link(os.path.join(wd, ".trabajos"), outside)
    cfg = {"apply": "direct", "people": {"s": {"local_workdir": wd}}}
    entry = {"id": "a1", "type": "subs"}
    real = worker.HERE
    worker.HERE = HERE                 # trabajos.py as install.sh puts it beside worker.py
    try:
        worker.record_ledger(cfg, "s", entry, "subs", "listo", "", 1795000000, 1795000060)
        ok(os.listdir(outside) == [] and stat.S_IMODE(os.stat(outside).st_mode) == 0o755,
           f"ledger (direct): a linked .trabajos writes nothing and changes no mode ({os.listdir(outside)})")
        os.unlink(os.path.join(wd, ".trabajos"))
        write(os.path.join(outside, "ledger.json"), json.dumps({"v": 1, "next": 2, "entries": [{"id": "t1", "label": MARK}]}))
        link(os.path.join(wd, ".trabajos", "ledger.json"), os.path.join(outside, "ledger.json"))
        rc = worker.record_ledger(cfg, "s", entry, "subs", "listo", "", 1795000000, 1795000060)
        ok(rc == 0 and not holds_mark(wd), f"ledger (direct): another ledger behind a link is not copied in (rc {rc})")
        link(os.path.join(wd, ".trabajos", "ledger.lock"), os.path.join(outside, "made"))
        worker.record_ledger(cfg, "s", entry, "subs", "listo", "", 1795000000, 1795000060)
        ok(not os.path.exists(os.path.join(outside, "made")), "ledger: a linked lock creates nothing")
    finally:
        worker.HERE = real


def test_queues(tmp):
    wd, victim = os.path.join(tmp, "q-wd"), os.path.join(tmp, "q-victim")
    os.makedirs(wd)
    os.makedirs(victim)
    background.add(victim, MARK)
    link(os.path.join(wd, "background"), os.path.join(victim, "background"))
    try:
        seen = background.view(wd)
    except OSError:
        seen = None
    ok(seen is None and background.listing(wd)["tasks"] == [] and background.notices(wd) == [],
       "background: another person's queue behind a linked folder is not read")
    os.unlink(os.path.join(wd, "background"))
    # the race: the folder is swapped while the queue is being changed
    background.add(wd, "own task")
    away = os.path.join(tmp, "q-away")
    os.makedirs(os.path.join(away, "res"))

    def swap(q):
        os.rename(os.path.join(wd, "background"), os.path.join(wd, "moved"))
        os.symlink(away, os.path.join(wd, "background"))
        q["next"] += 1
        return True, True
    background.mutate(wd, swap)
    ok(listing(away) == ["res"] and "own task" in read(os.path.join(wd, "moved", "queue.json")),
       f"background: a folder swapped mid-write gets nothing ({listing(away)})")

    os.mkfifo(os.path.join(wd, ".avisos.json"))
    fired = []                      # not by exception type alone: TimeoutError is an OSError, which the reader swallows

    def alarm(*_):
        fired.append(True)
        raise TimeoutError()
    signal.signal(signal.SIGALRM, alarm)
    signal.alarm(10)
    try:
        got = avisos.read_json(os.path.join(wd, ".avisos.json"))
    except TimeoutError:
        got = None
    finally:
        signal.alarm(0)
    hung = bool(fired) or got is not None
    ok(not hung, "notices: a FIFO in place of a settings file does not hang the runner")

    write(os.path.join(victim, ".trabajos", "ledger.json"), json.dumps({"entries": [{"state": "corriendo"}]}))
    write(os.path.join(victim, ".worker-notices", "n.txt"), "x")
    link(os.path.join(wd, ".trabajos"), os.path.join(victim, ".trabajos"))
    link(os.path.join(wd, ".worker-notices"), os.path.join(victim, ".worker-notices"))
    ok(status_push.ledger_counts(wd, 0) == {"unreadable": True} and status_push.notices_waiting(wd) is None,
       "status push: linked ledger and notices folders are unreadable, never another person's counts")


# ---------------------------------------------------------------- one person's data never stops the others
def two_people(e, jtype):
    """stack-a and stack-b of workers_selftest both with this type, and what their pulls need on the host."""
    jc = {"timezone": "UTC"} if jtype == "jobnight" else {}
    for s in ("stack-a", "stack-b"):
        wd = os.path.join(e.host, s, "workdir")
        jobfinder(os.path.join(wd, "jobfinder"))
        write(os.path.join(wd, "jobfinder", "data", ".jobpush-state.json"), json.dumps({"night_done": "2026-11-20"}))
        write(os.path.join(wd, "descargas", "channels.json"), json.dumps({"c": {}}))
        write(os.path.join(wd, "descargas", "c", "Old [OLDOLDOLD01].srt"), "old\n")
    e.config(people={s: {"remote_workdir": os.path.join(e.host, s, "workdir"), "jobs": {jtype: jc}} for s in ("stack-a", "stack-b")})


def ran(e, jtype):
    return sorted(a[a.index("--name") + 1].rsplit(jtype + "-", 1)[1] for a in containers(e))


def reasons(e, stack, event):
    return [d.get("reason") for d in events(e, stack, event)]


def test_modes(e):
    """Modes taken away (by the person on the host, or by the job in the copy): the person still runs, and so does the next."""
    both = ["stack-a", "stack-b"]
    two_people(e, "jobnight")
    e.set("behavior", "noop")
    e.worker("run", "jobnight")
    data = os.path.join(e.host, "stack-a", "workdir", "jobfinder", "data")
    os.chmod(data, 0)                                              # the person, on the host
    copy = os.path.join(e.state, "stack-a", "jobnight", "copy")
    e.clear_logs()
    r = e.worker("run", "jobnight")
    os.chmod(data, 0o755)
    ok(ran(e, "jobnight") == both and "crash" not in reasons(e, "stack-a", "failed"),
       f"an unreadable data/ on the host: both people still run ({ran(e, 'jobnight')}) {r.stderr.strip()[-300:]}")

    local = os.path.join(copy, "jobfinder")                        # what a job can leave in the copy
    write(os.path.join(local, "locked", "f"), "x\n")
    link(os.path.join(local, "locked", "l"), os.path.join(e.tmp, "nowhere"))
    write(os.path.join(local, "no-x", "f"), "x\n")
    for p, mode in ((os.path.join(local, "locked"), 0o500), (os.path.join(local, "no-x"), 0o600), (local, 0o300)):
        os.chmod(p, mode)
    os.chmod(os.path.join(copy, "out"), 0)
    e.clear_logs()
    before = len(reasons(e, "stack-a", "failed"))                  # the event log is never cleared
    r = e.worker("run", "jobnight")
    failed = reasons(e, "stack-a", "failed")[before:]
    ok(r.returncode == 0 and ran(e, "jobnight") == both and not os.path.lexists(os.path.join(local, "locked", "l")) and failed == [],
       f"folders a job left without permissions: cleaned, pulled and run ({failed}) {r.stderr.strip()[-300:]}")


def test_outputs(e):
    """What a job leaves as its output: unreadable, huge or a link."""
    two_people(e, "subs")
    cfg = worker.load_config(e.cfgfile)
    j = worker.SubsJob(cfg, "stack-a")
    write(os.path.join(j.copy, "channels.json"), json.dumps({"c": {}}))
    os.makedirs(os.path.join(j.copy, "c"), exist_ok=True)
    j._before = j.snapshot()
    write(os.path.join(j.copy, "c", "mode0 [MODEZERO001].srt"), "sub\n")
    os.chmod(os.path.join(j.copy, "c", "mode0 [MODEZERO001].srt"), 0)
    with open(os.path.join(j.copy, "c", ".ids.cache"), "wb") as f:
        f.truncate(worker.KEEP_MAX + 1)                              # sparse
    write(os.path.join(j.copy, "c", ".nocaps.tsv"), "n\n")
    os.chmod(os.path.join(j.copy, "c", ".nocaps.tsv"), 0)
    got = j.after_run("")                                            # without reclaim(): the file by file refusal
    ok(got["new_files"] == 0 and got["state_files"] == 0 and not any(f for _, _, f in os.walk(j.outgoing))
       and [x for x in j.events if x == ("refused", "unsafe_output")],
       f"subs outputs without permissions or over the size cap are refused one by one, nothing crashes ({got})")
    j.reclaim()
    got = j.after_run("")
    ok(got["new_files"] == 1 and got["state_files"] == 1 and not os.path.exists(os.path.join(j.outgoing, "state", "c", ".ids.cache")),
       f"subs: after reclaim the unreadable outputs travel, the oversized one does not ({got})")

    outside = os.path.join(e.tmp, "out-file")
    write(outside, MARK)
    shutil.rmtree(j.outgoing)
    j._before = j.snapshot()
    link(os.path.join(j.copy, "c", "linked [LINKEDLINK1].srt"), outside)
    link(os.path.join(j.copy, "c", ".unavailable.tsv"), outside)
    j.after_run("")
    ok(not holds_mark(j.outgoing) and not listing(j.outgoing), "subs: a linked new subtitle or state file is not kept")
    try:
        j.keep("c/linked [LINKEDLINK1].srt", "srt", link=True)
        kept = True
    except OSError:
        kept = False
    ok(not kept and not holds_mark(j.outgoing), "subs: keep() itself never reads or links through a link")


def test_run_modes(e):
    """run() itself: an output the job left without permissions still travels."""
    two_people(e, "subs")
    cfg = worker.load_config(e.cfgfile)
    j = worker.SubsJob(cfg, "stack-a")
    write(os.path.join(j.copy, "channels.json"), json.dumps({"c": {}}))
    os.makedirs(os.path.join(j.copy, "c"), exist_ok=True)
    j.save_meta(last_pull=1)
    srt = os.path.join(j.copy, "c", "New [MODEZERO002].srt")

    def job():
        write(srt, "sub\n")
        os.chmod(srt, 0)
        os.chmod(os.path.dirname(srt), 0)
        return "ok", 0, ""
    j.run_container = job
    real = worker.host_awake
    worker.host_awake = lambda cfg: False
    try:
        rc = j.run()
    finally:
        worker.host_awake = real
    ok(rc == 0 and listing(j.outgoing) == ["srt", "srt/c", "srt/c/New [MODEZERO002].srt"],
       f"run: what the job left without permissions is read and travels ({listing(j.outgoing)}, {j.events})")


def test_push_and_leftover(e):
    """A push carries no link or special file; a leftover container is gone before a pull touches the copy; a linked file's change
    signature is the link's own."""
    two_people(e, "subs")
    cfg = worker.load_config(e.cfgfile)
    j = worker.SubsJob(cfg, "stack-a")
    write(os.path.join(j.outgoing, "state", "c", ".nocaps.tsv"), "n\n")
    link(os.path.join(j.outgoing, "state", "c", "planted"), os.path.join(e.tmp, "nowhere"))
    os.mkfifo(os.path.join(j.outgoing, "state", "c", "fifo"))
    sent, got = [], []
    real = worker.rsync

    def spy(*args, **kw):
        sent.append(args)
        out = real(*args, **kw)
        got.extend(listing(os.path.join(e.host, "inbox", "stack-a", "subs")))      # before apply.py empties it
        return out
    env = dict(os.environ)
    os.environ.update(PATH=e.shims + os.pathsep + env["PATH"], FAKE_CTL=e.ctl)
    worker.rsync = spy
    try:
        j.push()
    finally:
        worker.rsync = real
        os.environ.clear()
        os.environ.update(env)
    ok(sent and {"--no-links", "--no-D"} <= set(sent[0]) and "state/c/.nocaps.tsv" in got
       and not any(n.endswith(("planted", "fifo")) for n in got),
       f"push: links and special files stay behind ({got})")

    order = []
    k = worker.SubsJob(cfg, "stack-b")
    k.drop_leftover = lambda: order.append("drop")
    k.pull = lambda: order.append("pull")                           # None: the run stops after it
    real = worker.host_awake
    worker.host_awake = lambda cfg: True
    try:
        k.run()
    finally:
        worker.host_awake = real
    ok(order == ["drop", "pull"], f"pull: the leftover container goes first ({order})")

    wd = os.path.join(e.tmp, "sig")
    write(os.path.join(wd, "target"), "x")
    for name, fn in ((".agenda.json", worker.agenda_sig), (".avisos-cola.json", worker.queue_sig)):
        link(os.path.join(wd, name), os.path.join(wd, "target"))
        sig = fn(wd)
        ok(sig is not None and sig[0] == os.lstat(os.path.join(wd, name)).st_ino, f"change signature of a linked {name}: the link's own")


def test_copy_links_before_pull(e):
    """Links a job left in the copy are gone before the next pull writes there (subs and jobnight)."""
    outside = os.path.join(e.tmp, "outside-pre")
    write(os.path.join(outside, "victim"), "keep\n")
    os.makedirs(os.path.join(outside, "dir"))
    for jtype, sub, planted in (("jobnight", "jobfinder", ("extra-link", "data/.jobpush-state.json.tmp")),
                                ("subs", "", ("extra-link", "c/extra.srt"))):
        two_people(e, jtype)
        e.set("behavior", "noop")
        e.worker("run", jtype)
        root = os.path.join(e.state, "stack-a", jtype, "copy", sub)
        for n in planted:
            link(os.path.join(root, n), os.path.join(outside, "victim" if "." in n else "dir"))
        e.clear_logs()
        r = e.worker("run", jtype)
        ok(r.returncode == 0 and not any(os.path.lexists(os.path.join(root, n)) for n in planted)
           and read(os.path.join(outside, "victim")) == "keep\n" and not os.listdir(os.path.join(outside, "dir")),
           f"pull {jtype}: links a job left in the copy are removed before rsync ({r.stderr.strip()[-200:]})")


def test_copy_marker_data_fifo(e):
    outside = os.path.join(e.tmp, "outside-marker")
    write(os.path.join(outside, "marker"), "data\n")
    two_people(e, "jobnight")
    cfg = worker.load_config(e.cfgfile)
    j = worker.JobnightJob(cfg, "stack-a")
    os.makedirs(j.data)
    link(os.path.join(j.local, ".career-ops-data"), os.path.join(outside, "marker"))
    ok(not j.data_root_ok(), "a linked .career-ops-data is refused, not read")
    link(j.data, os.path.join(outside, "dir"))                     # a data/ link the host side somehow let through
    j.collect = lambda items, skip=(): ({"refused": []}, 0)
    j.readd_pipeline = lambda: None
    real = worker.rsync, worker.drop_links
    worker.rsync, worker.drop_links = (lambda *a, **k: (0, 0, "")), (lambda root: None)
    try:
        got = j._pull()
    finally:
        worker.rsync, worker.drop_links = real
    ok(got is None and ("failed", "linked_folder") in j.events, "a data/ that is a link after the pull stops the run")

    os.unlink(j.data)
    os.makedirs(j.data)
    os.mkfifo(os.path.join(j.data, "pipeline.md"))
    fired = []

    def alarm(*_):
        fired.append(True)
        raise TimeoutError()
    signal.signal(signal.SIGALRM, alarm)
    signal.alarm(10)
    try:
        lines = j.pipeline_lines()
    except TimeoutError:
        lines = None
    finally:
        signal.alarm(0)
    ok(not fired and lines == [], "a FIFO where a file is read does not hang the runner")


def test_bad_values(e):
    """Wrong types in the person's state, and anything else that raises, stay that person's failure."""
    two_people(e, "jobnight")
    e.set("behavior", "noop")
    e.worker("run", "jobnight")
    state = os.path.join(e.host, "stack-a", "workdir", "jobfinder", "data", ".jobpush-state.json")
    write(state, json.dumps({"closing_told": 5, "expired_told": [{"a": 1}], "last_message": "x", "night_done": "2026-11-22"}))
    e.clear_logs()
    r = e.worker("run", "jobnight")
    ok(r.returncode == 0 and ran(e, "jobnight") == ["stack-a", "stack-b"],
       f"wrong types in the person's state file count as missing ({ran(e, 'jobnight')}) {r.stderr.strip()[-300:]}")

    cfg = worker.load_config(e.cfgfile)
    seen = []

    class Odd:
        def __init__(self, cfg, s):
            self.s = s

        def run(self):
            seen.append(self.s)
            if self.s == "stack-a":
                raise TypeError("synthetic")
            return 0
        sync = run
    real = worker.JOBS["jobnight"]
    worker.JOBS["jobnight"] = Odd
    try:
        for cmd in (lambda: worker.cmd_run(cfg, "jobnight", None), lambda: worker.cmd_sync(cfg, "jobnight")):
            seen.clear()
            try:
                rc = cmd()
            except TypeError:
                rc = None
            ok(rc == 1 and seen == ["stack-a", "stack-b"] and "crash" in reasons(e, "stack-a", "failed"),
               f"run/sync: one person's exception is their event, the next person goes on ({seen})")
    finally:
        worker.JOBS["jobnight"] = real


def test_collect(tmp):
    import collect
    wd = os.path.join(tmp, "c-wd")
    write(os.path.join(wd, "jobfinder", "noenter", "f"), "x\n")
    write(os.path.join(wd, "jobfinder", "ok"), "ok\n")
    staging = os.path.join(tmp, ".collect", "s")
    items = ["jobfinder/", "jobfinder/data/"]

    def run(its=items):
        collect.remove(staging)
        os.makedirs(staging)
        c = collect.Collector(1 << 20, [])
        try:
            return [i for i in its if not c.item(wd, staging, i)], None
        except OSError as e:
            return None, e
    os.chmod(os.path.join(wd, "jobfinder", "noenter"), 0o400)        # listable, not enterable
    refused, err = run()
    out = os.path.join(staging, "jobfinder")
    ok(err is None and refused == [] and stat.S_IMODE(os.stat(os.path.join(out, "noenter")).st_mode) == 0
       and read(os.path.join(out, "ok")) == "ok\n",
       f"collect: a folder that lists but cannot be entered is an unreadable one, the rest is copied ({err!r})")
    os.chmod(os.path.join(wd, "jobfinder", "noenter"), 0o755)

    os.makedirs(os.path.join(wd, "jobfinder", "data"))
    c = collect.Collector(1 << 20, [])
    collect.remove(staging)
    os.makedirs(staging)
    os.rmdir(os.path.join(wd, "jobfinder", "data"))
    os.symlink(os.path.join(tmp, "elsewhere"), os.path.join(wd, "jobfinder", "data"))      # a link while the folder is walked
    c.item(wd, staging, "jobfinder/")
    os.unlink(os.path.join(wd, "jobfinder", "data"))
    os.makedirs(os.path.join(wd, "jobfinder", "data"))                               # a folder when data/ is asked for
    ok(c.item(wd, staging, "jobfinder/data/") is False, "collect: data/ copied as a link is refused even if it is a folder again")

    real_open = collect.safefs.open_file

    def too_long(path, flags, mode=0o600):
        if path.endswith("/ok"):
            raise OSError(errno.ENAMETOOLONG, "synthetic")
        return real_open(path, flags, mode)
    collect.safefs.open_file = too_long
    try:
        refused, err = run()
    finally:
        collect.safefs.open_file = real_open
    ok(err is None and refused == [] and not os.path.exists(os.path.join(out, "ok")), f"collect: a name too long is left out ({err!r})")

    os.chmod(wd, 0)
    refused, err = run()
    os.chmod(wd, 0o755)
    ok(isinstance(err, PermissionError), f"collect: a workdir this user cannot enter fails, it is not 'missing' ({refused}, {err!r})")


def test_small(e):
    ok(worker.remote_abs("~/a/b") == worker.remote_abs("a/b") and "~" not in worker.remote_abs("~"),
       "remote_abs: ~/ is the home, not a folder named ~")
    ok(not worker.SAFE_NAME.match("chan\n"), "a channel name with a trailing newline is not accepted")
    two_people(e, "subs")
    j = worker.SubsJob(worker.load_config(e.cfgfile), "stack-a")
    j.collect_failed(3)
    j.collect_failed(1)
    ok([r for _, r in j.events] == ["pull_too_big", "pull"], "pull: over the disk budget has its own reason")
    j.events.clear()
    real = worker.safefs.tidy

    def cannot(root, unlink_others=False):
        raise PermissionError(errno.EACCES, "synthetic")
    worker.safefs.tidy = cannot
    try:
        cleared = j.clear_copy(j.copy)
    finally:
        worker.safefs.tidy = real
    ok(cleared is False and j.events == [("failed", "copy_unusable")], "a copy that cannot be cleaned is said, and not pulled into")
    text = read(os.path.join(HERE, "workers", "install.sh"))
    at = {n: text.index(f'put "$SRC/{n}" ') for n in ("safefs.py", "worker.py", "apply.py")}
    ok(at["safefs.py"] < min(at["worker.py"], at["apply.py"]), "install.sh puts safefs.py before what imports it")

    lw = os.path.join(e.tmp, "pend", "workdir")
    jobfinder(os.path.join(lw, "real-jf"))
    write(os.path.join(lw, "real-jf", "data", ".jobpush-pending.json"), "{}")
    link(os.path.join(lw, "jobfinder"), "real-jf")
    e.config(people={"s": {"local_workdir": lw, "jobs": {"jobnight": {"timezone": "UTC"}}}})
    j = worker.JobnightJob(worker.load_config(e.cfgfile), "s")
    ok(j.after_run("")["pending"] == 1, "local jobnight: pending counts through a link that stays inside the workdir")


def test_prefs(tmp):
    import aibridge_lang as L
    other = os.path.join(tmp, "other.json")
    write(other, json.dumps({"lang": "es"}))
    mine = os.path.join(tmp, "prefs.json")
    link(mine, other)
    cfg = os.path.join(tmp, "none.json")
    ok(L.for_person(None, mine, cfg) == "en", "language: a linked .prefs.json is not read")
    os.unlink(mine)
    os.mkfifo(mine)
    writer = os.open(mine, os.O_RDWR | os.O_NONBLOCK)              # a FIFO with a writer: a plain read would wait on it
    os.write(writer, b'{"lang": "es"}')
    signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(SystemExit("hung on a FIFO")))
    signal.alarm(10)
    try:
        got = L.for_person(None, mine, cfg)
    except SystemExit:
        got = None
    finally:
        signal.alarm(0)
        os.close(writer)
    ok(got == "en", f"language: a FIFO as .prefs.json is not read and does not hang ({got})")
    os.unlink(mine)
    write(mine, json.dumps({"lang": "es"}))
    ok(L.for_person(None, mine, cfg) == "es", "language: an ordinary .prefs.json as before")


def test_ledger_temp(tmp):
    """The person swaps the ledger's temp file for a link before it gets its mode."""
    import trabajos
    victim = os.path.join(tmp, "victim")
    write(victim, "keep\n")
    os.chmod(victim, 0o644)
    path = os.path.join(tmp, "ledger.json")
    real = os.fsync

    def swap(fd):
        real(fd)
        for n in os.listdir(tmp):
            if n.startswith(".ledger-"):
                os.unlink(os.path.join(tmp, n))
                os.symlink(victim, os.path.join(tmp, n))
    os.fsync = swap
    try:
        trabajos._write(path, {"entries": []})
    finally:
        os.fsync = real
    ok(stat.S_IMODE(os.stat(victim).st_mode) == 0o644, "ledger: a temp file swapped for a link changes no other file's mode")


def main():
    if not shutil.which("rsync"):
        print("FAIL rsync is not installed: the worker needs it (apt install rsync)")
        return 1
    tmp = tempfile.mkdtemp(prefix="worker-links-")
    try:
        for test in (test_local_mounts, test_agent_folder_never_root, test_pull, test_copy_after_container, test_agenda_tick,
                     test_apply, test_agenda, test_reader, test_ledger, test_queues, test_modes, test_outputs, test_run_modes, test_push_and_leftover,
                     test_copy_links_before_pull, test_copy_marker_data_fifo, test_bad_values, test_collect, test_small, test_prefs,
                     test_ledger_temp):
            e = None
            try:
                if test.__code__.co_varnames[0] == "e":
                    e = base.Env()
                    test(e)
                else:
                    d = os.path.join(tmp, test.__name__)
                    os.makedirs(d)
                    test(d)
            except Exception:
                traceback.print_exc()
                ok(False, f"{test.__name__} crashed")
            finally:
                if e is not None:
                    shutil.rmtree(e.tmp, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{'FAILED: ' + str(len(base.FAILS)) if base.FAILS else 'all worker link checks passed'}")
    return 1 if base.FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
