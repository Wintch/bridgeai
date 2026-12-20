#!/usr/bin/env python3
"""Offline checks for ops/closing.py: repo lines on throwaway git repos, the sleep wait on a fake /estado and a fake clock, the
after_batch summary parsing and the final verdict. Nothing reaches a real host. Run: python3 -I ops/closing_selftest.py"""
import atexit
import contextlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp(prefix="closing-")
atexit.register(shutil.rmtree, tmp, True)
os.environ.update(BUILD_DIR=tmp, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x")
for k in ("WAKE_URL", "CLOSE_REPOS", "CLOSE_MACHINES", "CLOSE_NOTIFY_CMD", "AIBRIDGE_LANGS"):
    os.environ.pop(k, None)
os.environ["CLOSE_PROC_DIR"] = os.path.join(tmp, "no-proc")   # main() never reads the real /proc here (a test battery may be running)
spec = importlib.util.spec_from_file_location("closing", os.path.join(HERE, "closing.py"))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)
EN, ES = (c.L.data("ops.closing_selftest", code) for code in ("en", "es"))   # what the block says and what the notes hold, per language
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[:300]))
    if not cond:
        fails.append(name)


def G(repo, *a):
    subprocess.run(["git", "-C", repo, *a], check=True, capture_output=True)


origin = os.path.join(tmp, "origin.git"); subprocess.run(["git", "init", "-q", "--bare", origin], check=True)
repo = os.path.join(tmp, "work"); subprocess.run(["git", "clone", "-q", origin, repo], check=True, capture_output=True)
open(os.path.join(repo, "a"), "w").write("1"); G(repo, "add", "a"); G(repo, "commit", "-qm", "a"); G(repo, "push", "-q", "-u", "origin", "HEAD")
line, clean = c.repo_line(repo, "es")
check("a repo with everything pushed is clean", clean and ES["clean"] in line, line)
check("no language asked: the line is in English", EN["clean"] in c.repo_line(repo)[0], c.repo_line(repo))
open(os.path.join(repo, "a"), "w").write("2"); open(os.path.join(repo, "new"), "w").write("x")
line, clean = c.repo_line(repo, "es")
check("a modified file is not clean; an untracked one is said apart", not clean and ES["modified"] in line and ES["untracked"] in line, line)
G(repo, "commit", "-qam", "b")
line, clean = c.repo_line(repo, "es")
check("a commit not pushed is counted", not clean and ES["not_pushed"] in line, line)
check("a folder that is not a repo is skipped", c.repo_line(os.path.join(tmp, "nope")) is None)
# a deploy worktree whose CHANGELOG entry never reached origin/main is named; one already on main is not
os.makedirs(os.path.join(repo, "aibridge"), exist_ok=True)
cl = os.path.join(repo, "aibridge", "CHANGELOG.md")
open(cl, "w").write("# Changelog\n\n## aaa1111 — 2026-11-27\n\nold\n"); G(repo, "add", "aibridge/CHANGELOG.md"); G(repo, "commit", "-qm", "cl")
G(repo, "push", "-q", "origin", "HEAD:main"); G(repo, "fetch", "-q", "origin")
wt = os.path.join(tmp, "wt-deploy-bbb2222"); G(repo, "worktree", "add", "-q", wt, "HEAD")
open(os.path.join(wt, "aibridge", "CHANGELOG.md"), "w").write("# Changelog\n\n## bbb2222 — 2026-11-28\n\nnew\n\n## aaa1111 — 2026-11-27\n\nold\n")
got = c.unshipped_changelogs(repo)
check("a deploy worktree with a changelog entry main does not have is named", [(os.path.basename(w), s) for w, s in got] == [("wt-deploy-bbb2222", ["bbb2222"])], got)
G(wt, "commit", "-qam", "changelog bbb2222"); G(wt, "push", "-q", "origin", "HEAD:main"); G(repo, "fetch", "-q", "origin")
open(os.path.join(wt, "aibridge", "CHANGELOG.md"), "a").write("\n")
check("once the entry is on main, nothing is named (a whitespace change alone is not an entry)", c.unshipped_changelogs(repo) == [], c.unshipped_changelogs(repo))
check("a folder that is not a repo gives nothing, never raises", c.unshipped_changelogs(os.path.join(tmp, "nope")) == [])

states = iter([{"hosta": {"despierta": True}, "gpub": {"despierta": False}}] * 2 + [{"hosta": {"despierta": False}, "gpub": {"despierta": False}}])
clock = [0.0]
st, took = c.wait_asleep("http://w/despertar?maquina=x", ["hosta", "gpub"], 25, every=30, fetch=lambda u: next(states),
                         sleep=lambda s: clock.__setitem__(0, clock[0] + s), now=lambda: clock[0])
check("the wait ends when every machine is asleep (read from /estado)", st == {"hosta": False, "gpub": False} and took == 1.0, (st, took))
clock[0] = 0.0
st, took = c.wait_asleep("http://w", ["hosta"], 2, every=30, fetch=lambda u: {"hosta": {"despierta": True}},
                         sleep=lambda s: clock.__setitem__(0, clock[0] + s), now=lambda: clock[0])
check("the wait is bounded: a machine still awake after M minutes is reported, not waited for", st == {"hosta": True} and took == 2.0, (st, took))
seen = []
c.machines_awake("http://w:8090/despertar?maquina=gpub", ["x"], fetch=lambda u: seen.append(u) or {})
check("the /estado address is built from the wake address", seen == ["http://w:8090/estado"], seen)
check("a wake service that does not answer: no data, not 'asleep'", c.machines_awake("http://w", ["hosta"], fetch=lambda u: 1 / 0) == {"hosta": None})
listed = lambda names: (lambda u: {n: {"despierta": False} for n in names})
W = {"WAKE_URL": "http://w:8090/despertar"}
pair = list(c.DEFAULT_MACHINES)
check("CLOSE_MACHINES names the machines watched", c.watched_machines(dict(W, CLOSE_MACHINES="hosta, gpub"), fetch=listed(["other"])) == ["hosta", "gpub"])
check("without it: the built-in pair when the wake service knows any of them, or does not answer",
      (c.watched_machines(W, fetch=listed(pair[:1] + ["hosta"])), c.watched_machines(W, fetch=lambda u: 1 / 0)) == (pair, pair), pair)
check("without it, on a wake service that knows none of the pair: every machine it lists",
      c.watched_machines(W, fetch=listed(["hosta", "gpub"])) == ["gpub", "hosta"], c.watched_machines(W, fetch=listed(["hosta", "gpub"])))

AB = ("\n59 checks in 6 s: 56 ok, 1 NEW failure(s), 2 still failing, 0 fixed\n  NEW (probably this batch): image.user20\n"
      "  STILL failing: docker_host.inactive.user10, docker_host.inactive.user70\n")
real_run = subprocess.run
class R:
    def __init__(self, out, rc):
        self.stdout, self.stderr, self.returncode = out, "", rc
c.subprocess.run = lambda *a, **k: R(AB, 1) if "after_batch.py" in " ".join(a[0]) else real_run(*a, **k)
rc, new, still, summary = c.run_after_batch()
check("after_batch: NEW and STILL names and the summary line are read", (rc, new, still, summary.startswith("59 checks")) ==
      (1, ["image.user20"], ["docker_host.inactive.user10", "docker_host.inactive.user70"], True), (rc, new, still, summary))
c.subprocess.run = lambda *a, **k: R("\nINCOMPLETE: hv4 went away during the pass (asleep at the start)\n  checks that ran (3): a\n", 3) if "after_batch.py" in " ".join(a[0]) else real_run(*a, **k)
rc, new, still, summary = c.run_after_batch()
check("after_batch: an INCOMPLETE pass (rc 3) is named in the summary, with no NEW and no STILL", (rc, new, still, summary.startswith("INCOMPLETE: hv4")), (3, [], [], True))

sent = []
os.environ.update(CLOSE_REPOS=repo, CLOSE_NOTIFY_CMD="notify-ops", AIBRIDGE_LANGS="es")
c.REPO = os.path.join(tmp, "nope")
def fake_run(args, **k):
    if "after_batch.py" in " ".join(args):
        return R(AB, 1)
    if args[0] == "notify-ops":
        sent.append(k.get("input")); return R("", 0)
    return real_run(args, **k)
c.subprocess.run = fake_run
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = c.main(["--deploy-rc", "3", "--no-wait"])
out = buf.getvalue()
check("with a NEW failure: exit 1, the block says so and goes to the ops bot command", rc == 1 and ES["new_line"] in out
      and ES["pending_new"] in out and len(sent) == 1 and ES["head"] in sent[0], (rc, out, sent))
check("the deploy's rc 3 is told as stacks left to the waker", ES["waker"] in out, out)
check("without WAKE_URL the sleep is said not checked", ES["no_wake"] in out, out)
AB = "\n59 checks in 6 s: 59 ok, 0 NEW failure(s), 0 still failing, 0 fixed\n"
G(repo, "push", "-q"); subprocess.run(["git", "-C", repo, "checkout", "-q", "--", "."]); os.remove(os.path.join(repo, "new"))
sent.clear()
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = c.main(["--deploy-rc", "0", "--no-wait"])
check("all clean, nothing new: CLOSE OK, exit 0, nothing sent", rc == 0 and ES["ok"] in buf.getvalue() and not sent, buf.getvalue())
del os.environ["AIBRIDGE_LANGS"]
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = c.main(["--deploy-rc", "0", "--no-wait"])
check("no language set: the block is in English", rc == 0 and EN["head"] in buf.getvalue() and EN["ok"] in buf.getvalue() and ES["ok"] not in buf.getvalue(), buf.getvalue())
os.environ["AIBRIDGE_LANGS"] = "es"
c.subprocess.run = real_run

# ---- a gate.py of a test left running is warned about, read from a (fake) /proc tree, nothing killed
fp = os.path.join(tmp, "fakeproc"); os.makedirs(fp)
def fake_proc(pid, argv, cwd="/home/op/x", env=b"HOME=/x\0", start=100):
    d = os.path.join(fp, str(pid)); os.makedirs(d)
    open(os.path.join(d, "cmdline"), "wb").write("\0".join(argv).encode() + b"\0")
    open(os.path.join(d, "environ"), "wb").write(env)
    os.symlink(cwd, os.path.join(d, "cwd"))
    open(os.path.join(d, "stat"), "w").write(f"{pid} (python3) S " + " ".join(["1"] * 18) + f" {start} 0 0\n")
fake_proc(11, ["/usr/bin/python3", "-I", "/tmp/selftest-abc/gate.py"], start=100 * os.sysconf("SC_CLK_TCK"))          # under /tmp
fake_proc(12, ["/usr/bin/python3", "-I", "/home/op/Documents/bridgeai-wt-x/gpu-host/gate/gate.py"])                    # a worktree
fake_proc(13, ["python3", "gate.py"], cwd="/tmp/gate-test-9")                                                         # relative script, cwd in /tmp
fake_proc(14, ["python3", "-I", "/opt/bridgeai/gate/gate.py"], env=b"A=1\0GATE_TEST_PARENT=77\0")                     # test variable
fake_proc(15, ["python3", "-I", "/opt/bridgeai/gate/gate.py"])                                                       # the real, installed gate
fake_proc(16, ["vim", "/tmp/notes/gate.py.txt"])                                                                       # not a gate
fake_proc(17, ["grep", "gate.py", "/tmp/x"])                                                                           # not a gate
open(os.path.join(fp, "uptime"), "w").write("500.0 1000.0\n")
open(os.path.join(fp, "self"), "w").close()
got = c.stray_gates(fp)
check("stray_gates: lists the gates under /tmp, in a worktree, with a /tmp cwd or with a test variable; not the installed one nor other programs",
      [g[0] for g in got] == [11, 12, 13, 14], got)
check("stray_gates: the age comes from the process start and the uptime; a relative script is resolved against its cwd",
      (got[0][3], got[2][1]), (400, "/tmp/gate-test-9/gate.py"))
check("stray_gates: a missing or empty proc root gives [] and never raises", (c.stray_gates(os.path.join(tmp, "no-proc")), c.stray_gates(os.path.join(tmp, "fakeproc", "11"))), ([], []))
os.environ["CLOSE_PROC_DIR"] = fp
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    c.subprocess.run = lambda *a, **k: R(AB, 0) if "after_batch.py" in " ".join(a[0]) else real_run(*a, **k)
    rc = c.main(["--deploy-rc", "0", "--no-wait"])
    c.subprocess.run = real_run
out = buf.getvalue()
check("the close warns by pid and does not say CLOSE OK while a test gate runs", ES["gate_11"] in out and "pid 14" in out
      and ES["pending"] in out and ES["gate_pending"] in out.split(ES["pending"])[1] and ES["ok"] not in out, out)
os.environ["CLOSE_PROC_DIR"] = os.path.join(tmp, "no-proc")
check("the warning killed nothing (every fake process entry is still there)", sorted(os.listdir(fp)), sorted(["11", "12", "13", "14", "15", "16", "17", "uptime", "self"]))


# ---- --sleep-later: the close does not wait; a detached watcher records the sleep, tells the desktop, and the next close prints it
import json
told = []
conf = {"WAKE_URL": "http://w:8090/despertar", "BUILD_DIR": tmp}
rec = c.sleep_watch(conf, ["hosta", "gpub"], 25, wait=lambda: ({"hosta": False, "gpub": False}, 3.5), notify=lambda cf, t: told.append(t))
check("the watcher records the result in BUILD_DIR/out/sleep-watch.json", json.load(open(os.path.join(tmp, "out", "sleep-watch.json")))["line"]
      == ES["asleep_line"], rec)
check("asleep: a 💤 notice", told == [ES["asleep_notice"]], told)
c.sleep_watch(conf, ["hosta"], 25, wait=lambda: ({"hosta": True}, 25.0), notify=lambda cf, t: told.append(t))
check("still awake after the wait: a ⚠️ notice naming it", told[-1] == ES["awake_notice"], told)
spawned = []
os.environ.update(WAKE_URL="http://w:8090/despertar", CLOSE_NOTIFY_CMD="")
c.subprocess.run = lambda *a, **k: R(AB.replace("1 NEW failure(s)", "0 NEW failure(s)").replace("  NEW (probably this batch): image.user20\n", ""), 0) \
    if "after_batch.py" in " ".join(a[0]) else real_run(*a, **k)
c.wait_asleep = lambda *a, **k: (_ for _ in ()).throw(AssertionError("--sleep-later must not wait"))
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = c.main(["--deploy-rc", "0", "--sleep-later", "--wait-min", "25"], spawn=spawned.append)
out = buf.getvalue()
check("--sleep-later: the watcher is started once with the wait, the close does not wait", spawned == [25.0] and ES["watching"] in out, (spawned, out))
check("the next close prints the previous sleep first", ES["previous"] in out and ES["still_awake"] not in out
      and ES["awake_line"] in out, out)
c.subprocess.run = real_run

# ---- ids that commits name and the lists do not mark done (status only, sha window, segment rule, safety)
def notes(folder, words):
    os.makedirs(folder)
    for name, rows in (("old_list", "old_rows"), ("new_list", "new_rows"), ("blocked_list", "blocked_rows")):
        open(os.path.join(folder, words[name]), "w").write(words[rows])


nd = os.path.join(tmp, "notes"); notes(nd, ES)
st = c.list_status(nd)
check("done only from the status: '**done' first cell, or the blockers' last cell 'resolved' (Spanish words)", (st["K4"], st["B27"]) == (True, True), st)
notes(os.path.join(tmp, "notes-en"), EN)
st_en = c.list_status(os.path.join(tmp, "notes-en"))
check("the English file names and status words work the same", st_en == {"K4": True, "S2": False, "N11": False, "S10": False, "B27": True, "B28": False}, st_en)
check("a done word elsewhere in the row is not done (negation, partial step, 'on a branch', a ✅ in the test column, another item's step)",
      not any(st[i] for i in ("J1", "S10", "N11", "A5", "B28")), {i: st[i] for i in ("J1", "S10", "N11", "A5", "B28")})
check("ids in subjects: lead 'S7:', segment openers, id-only segments; model and hardware names are not ids",
      [c.ids_in_subject(x) for x in ("S7: shared group", "Video bench (MiniMax H3, 2/3/5 s)", "Voice (Fish S2 Pro)", "(S10 step 1)",
                                    "(P14/P15)", "(T4+T5)", "(K4-K6)", "(S7 shared group, B28)", "(S2, SEC-POL-14)", "(VM042, x)")]
      == [["S7"], [], [], ["S10"], ["P14", "P15"], ["T4", "T5"], ["K4", "K6"], ["S7", "B28"], ["S2"], ["VM042"]], "ids_in_subject")
lr = os.path.join(tmp, "lagrepo"); os.makedirs(lr)
G(lr, "init", "-q", "-b", "main")
def commit(msg, date=None, name="f"):
    open(os.path.join(lr, name), "a").write(msg + "\n"); G(lr, "add", name)
    env = dict(os.environ, **({"GIT_COMMITTER_DATE": date, "GIT_AUTHOR_DATE": date} if date else {}))
    subprocess.run(["git", "-C", lr, "commit", "-q", "-m", msg], env=env, check=True)
for msg in ("Closing by itself (K4)", "Page guard (S2, SEC-POL-14)", "GPU wake (N7)", "no id here", "Pipeline (B27) and (B28)",
            "Video bench (MiniMax H3, 2/3/5 s)", "Q9 (Q9) not in any list"):
    commit(msg)
lag, unknown = c.list_lag(lr, nd, 0)
check("named and not done are listed; done ones and names in text are not", [i for i, _ in lag] == ["B28", "N7", "S2"], lag)
check("ids no list knows are said apart", unknown == ["Q9"], unknown)
mark = subprocess.run(["git", "-C", lr, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
G(lr, "checkout", "-q", "-b", "side", "HEAD~2"); commit("Old branch work (X9)", "2000-01-01T00:00:00+0000", name="g")
G(lr, "checkout", "-q", "main"); G(lr, "merge", "-q", "--no-ff", "-m", "merge", "side")
lag2, _ = c.list_lag(lr, nd, since_sha=mark)
check("a branch commit dated long ago but merged after the last close is seen (sha window, not dates)", [i for i, _ in lag2] == ["X9"], lag2)
check("since the newest commit: nothing", c.list_lag(lr, nd, since_sha=subprocess.run(["git", "-C", lr, "rev-parse", "HEAD"],
      capture_output=True, text=True).stdout.strip()) == ([], []))
check("no notes folder: None (said, not an empty list)", c.list_lag(lr, os.path.join(tmp, "none"), 0) is None)
os.environ["CLOSE_NOTES"] = nd
c.REPO, saved_repo = os.path.join(tmp, "not-a-repo"), c.REPO
conf5 = {"BUILD_DIR": tmp}
lp = c.last_close_path(conf5)
if os.path.exists(lp):
    os.remove(lp)
line5, behind = c.list_step(conf5)
check("git cannot answer: 'could not look', nothing pending, the window does not move", line5.startswith(ES["list_fail"])
      and not behind and not os.path.exists(lp), line5)
c.REPO = lr
line5, behind = c.list_step(conf5)
check("a good look moves the window to origin/main's (or HEAD's) sha", behind and json.load(open(lp)).get("sha"), line5)
json.dump(["junk"], open(lp, "w"))
line5, _ = c.list_step(conf5)
check("a corrupt record does not get stuck: the look runs and rewrites it", not line5.startswith(ES["list_fail"])
      and isinstance(json.load(open(lp)), dict), line5)
check("S5/SEC-POL-13 keeps S5; an en dash range is read", (c.ids_in_subject("(S5/SEC-POL-13)"), c.ids_in_subject("(K4–K6)")) == (["S5"], ["K4", "K6"]))
for words in (ES, EN):
    check("done only on a branch is open in either column", tuple(c.row_done(words[k]) for k in ("branch_cell", "branch_first", "resolved_row")) == (False, False, True),
          words["branch_cell"])
c.REPO = saved_repo
os.environ.pop("CLOSE_NOTES", None)

print("\n".join(fails) or "closing_selftest: all ok")
sys.exit(1 if fails else 0)
