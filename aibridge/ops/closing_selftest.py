#!/usr/bin/env python3
"""Offline checks for ops/closing.py (K4): repo lines on throwaway git repos, the sleep wait on a fake /estado and a fake clock, the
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
for k in ("WAKE_URL", "CLOSE_REPOS", "CLOSE_MACHINES", "CLOSE_NOTIFY_CMD"):
    os.environ.pop(k, None)
spec = importlib.util.spec_from_file_location("closing", os.path.join(HERE, "closing.py"))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)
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
line, clean = c.repo_line(repo)
check("a repo with everything pushed is clean", clean and "todo commiteado y subido" in line, line)
open(os.path.join(repo, "a"), "w").write("2"); open(os.path.join(repo, "new"), "w").write("x")
line, clean = c.repo_line(repo)
check("a modified file is not clean; an untracked one is said apart", not clean and "1 archivo(s) sin commitear" in line and "1 archivo(s) nuevo(s) sin seguir" in line, line)
G(repo, "commit", "-qam", "b")
line, clean = c.repo_line(repo)
check("a commit not pushed is counted", not clean and "1 sin subir" in line, line)
check("a folder that is not a repo is skipped", c.repo_line(os.path.join(tmp, "nope")) is None)

states = iter([{"pve4": {"despierta": True}, "aishur": {"despierta": False}}] * 2 + [{"pve4": {"despierta": False}, "aishur": {"despierta": False}}])
clock = [0.0]
st, took = c.wait_asleep("http://w/despertar?maquina=x", ["pve4", "aishur"], 25, every=30, fetch=lambda u: next(states),
                         sleep=lambda s: clock.__setitem__(0, clock[0] + s), now=lambda: clock[0])
check("the wait ends when every machine is asleep (read from /estado)", st == {"pve4": False, "aishur": False} and took == 1.0, (st, took))
clock[0] = 0.0
st, took = c.wait_asleep("http://w", ["pve4"], 2, every=30, fetch=lambda u: {"pve4": {"despierta": True}},
                         sleep=lambda s: clock.__setitem__(0, clock[0] + s), now=lambda: clock[0])
check("the wait is bounded: a machine still awake after M minutes is reported, not waited for", st == {"pve4": True} and took == 2.0, (st, took))
seen = []
c.machines_awake("http://w:8090/despertar?maquina=aishur", ["x"], fetch=lambda u: seen.append(u) or {})
check("the /estado address is built from the wake address", seen == ["http://w:8090/estado"], seen)
check("a wake service that does not answer: no data, not 'asleep'", c.machines_awake("http://w", ["pve4"], fetch=lambda u: 1 / 0) == {"pve4": None})

AB = ("\n59 checks in 6 s: 56 ok, 1 NEW failure(s), 2 still failing, 0 fixed\n  NEW (probably this batch): image.hereug\n"
      "  STILL failing: docker_host.inactive.herand, docker_host.inactive.hertin\n")
real_run = subprocess.run
class R:
    def __init__(self, out, rc):
        self.stdout, self.stderr, self.returncode = out, "", rc
c.subprocess.run = lambda *a, **k: R(AB, 1) if "after_batch.py" in " ".join(a[0]) else real_run(*a, **k)
rc, new, still, summary = c.run_after_batch()
check("after_batch: NEW and STILL names and the summary line are read", (rc, new, still, summary.startswith("59 checks")) ==
      (1, ["image.hereug"], ["docker_host.inactive.herand", "docker_host.inactive.hertin"], True), (rc, new, still, summary))

sent = []
os.environ.update(CLOSE_REPOS=repo, CLOSE_NOTIFY_CMD="notify-ops")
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
check("with a NEW failure: exit 1, the block says so and goes to the ops bot command", rc == 1 and "NUEVAS (hay que avisar): image.hereug" in out
      and "CIERRE con pendientes: fallas NUEVAS" in out and len(sent) == 1 and "== CIERRE ==" in sent[0], (rc, out, sent))
check("the deploy's rc 3 is told as stacks left to the waker", "el waker los actualiza" in out, out)
check("without WAKE_URL the sleep is said not checked", "4. Sueño: sin WAKE_URL" in out, out)
AB = "\n59 checks in 6 s: 59 ok, 0 NEW failure(s), 0 still failing, 0 fixed\n"
G(repo, "push", "-q"); subprocess.run(["git", "-C", repo, "checkout", "-q", "--", "."]); os.remove(os.path.join(repo, "new"))
sent.clear()
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = c.main(["--deploy-rc", "0", "--no-wait"])
check("all clean, nothing new: CIERRE OK, exit 0, nothing sent", rc == 0 and "CIERRE OK" in buf.getvalue() and not sent, buf.getvalue())
c.subprocess.run = real_run

# ---- --sleep-later: the close does not wait; a detached watcher records the sleep, tells the desktop, and the next close prints it
import json
told = []
conf = {"WAKE_URL": "http://w:8090/despertar", "BUILD_DIR": tmp}
rec = c.sleep_watch(conf, ["pve4", "aishur"], 25, wait=lambda: ({"pve4": False, "aishur": False}, 3.5), notify=lambda cf, t: told.append(t))
check("the watcher records the result in BUILD_DIR/out/sleep-watch.json", json.load(open(os.path.join(tmp, "out", "sleep-watch.json")))["line"]
      == "pve4 dormida, aishur dormida (esperé 3.5 min)", rec)
check("asleep: a 💤 notice", told == ["💤 cierre: pve4 dormida, aishur dormida (esperé 3.5 min)"], told)
c.sleep_watch(conf, ["pve4"], 25, wait=lambda: ({"pve4": True}, 25.0), notify=lambda cf, t: told.append(t))
check("still awake after the wait: a ⚠️ notice naming it", told[-1] == "⚠️ cierre: pve4 sigue(n) despierta(s) después de 25 min", told)
spawned = []
os.environ.update(WAKE_URL="http://w:8090/despertar", CLOSE_NOTIFY_CMD="")
c.subprocess.run = lambda *a, **k: R(AB.replace("1 NEW failure(s)", "0 NEW failure(s)").replace("  NEW (probably this batch): image.hereug\n", ""), 0) \
    if "after_batch.py" in " ".join(a[0]) else real_run(*a, **k)
c.wait_asleep = lambda *a, **k: (_ for _ in ()).throw(AssertionError("--sleep-later must not wait"))
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = c.main(["--deploy-rc", "0", "--sleep-later", "--wait-min", "25"], spawn=spawned.append)
out = buf.getvalue()
check("--sleep-later: the watcher is started once with the wait, the close does not wait", spawned == [25.0] and "lo vigila un proceso aparte" in out, (spawned, out))
check("the next close prints the previous sleep first", "0. Sueño del cierre anterior" in out and "pve4 sigue despierta" not in out
      and "pve4 despierta (esperé 25 min)" in out, out)
c.subprocess.run = real_run

# ---- B22: ids that commits name and the lists do not mark done
nd = os.path.join(tmp, "notes"); os.makedirs(nd)
open(os.path.join(nd, "pendientes-2026-01-01.md"), "w").write("| K4 | old file, ignored |\n")
open(os.path.join(nd, "pendientes-2026-02-01.md"), "w").write(
    "| K4 | **hecho (abc)** — closing |\n| S2 | detector |\n| S2 | S+C | 20 min |\n| N7 | gpu wake |\n| X9 | waits |\n")
open(os.path.join(nd, "bloqueantes.md"), "w").write("| B27 | P | pipeline | ... | resuelto |\n| B28 | D | shared group | propuesto |\n")
lr = os.path.join(tmp, "lagrepo"); os.makedirs(lr)
G(lr, "init", "-q", "-b", "main")
for msg in ("Closing by itself (K4)", "Page guard (S2, SEC-POL-14)", "GPU wake (N7)", "no id here", "Pipeline (B27) and (B28)",
            "Model name H3 in text, not in parentheses", "(S10 step 1) words after", "Q9 (Q9) not in any list"):
    open(os.path.join(lr, "f"), "a").write(msg + "\n"); G(lr, "add", "f"); G(lr, "commit", "-q", "-m", msg)
st = c.list_status(nd)
check("only the newest pendientes file and bloqueantes are read", "K4" in st and st["K4"] is True and st.get("X9") is False, st)
lag = dict(c.list_lag(lr, nd, 0))
check("commits naming an item not marked done are listed; done ones, ids in no list and ids outside parentheses are not",
      sorted(lag) == ["B28", "N7", "S2"], lag)
check("an id in a comma list inside parentheses counts; SEC-POL-14 is not an item id", "S2" in lag and not any(k.startswith("SEC") for k in lag), lag)
check("'(S10 step 1)' names S10 (not in the lists here: ignored), nothing else", "S10" not in lag and "step" not in lag, lag)
check("since: commits before it are left out", c.list_lag(lr, nd, 4102444800) == [], c.list_lag(lr, nd, 4102444800))
check("no notes folder: None (said, not an empty list)", c.list_lag(lr, os.path.join(tmp, "none"), 0) is None)

print("\n".join(fails) or "closing_selftest: all ok")
sys.exit(1 if fails else 0)
