#!/usr/bin/env python3
"""ops/run_selftests.sh: the cached pass answers before the lane lock (no wait for a battery that is running for someone else), the
check is made again under the lock from the tree as it is then, and the tests start longest first (ops/selftest_order.py) while the
results print in the list's order. A throwaway repo with three tiny tests; its own LANE_LOCK_DIR, so it never waits for the real battery."""
import os, re, shutil, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import selftest_order as so  # noqa: E402

fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(name)


# --- the order itself
names = ["python3 -I a.py", "python3 -I b.py", "python3 -I c.py", "python3 -I d.py", "python3 -I e.py"]
times = {"python3 -I a.py": 3, "python3 -I b.py": 80, "python3 -I d.py": 3, "python3 -I e.py": 40}
check("order: a test with no time starts first, then longest first, ties in the list's order", so.order(names, times) == [2, 1, 4, 0, 3],
      so.order(names, times))
check("order: no times at all keeps the list's order", so.order(names, {}) == [0, 1, 2, 3, 4])
tmp = tempfile.mkdtemp(prefix="selftest-order-")
tf = os.path.join(tmp, "times")
so.record(tf, ["python3 -I a.py\t3\n", "python3 -I b.py\t80\n", "junk line\n", "python3 -I c.py\tx\n", "\t5\n"])
check("record keeps the good lines only; load reads them back", so.load(tf) == {"python3 -I a.py": 3.0, "python3 -I b.py": 80.0}, so.load(tf))
open(tf, "a").write("not a number\tzz\nno tab here\n")
check("a damaged times file only loses its bad lines", so.load(tf) == {"python3 -I a.py": 3.0, "python3 -I b.py": 80.0}, so.load(tf))
check("a missing times file is no times", so.load(os.path.join(tmp, "nope")) == {})
so.record(tf, [])
check("an empty record leaves the old times alone", so.load(tf) != {})
check("no temp files left next to it", [f for f in os.listdir(tmp) if f.startswith(".selftest-times.")] == [])

# --- the runner, in a throwaway repo
env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "SELFTEST_"))}   # a SELFTEST_FORCE=1 battery runs this one too
repo = os.path.join(tmp, "repo"); ab = os.path.join(repo, "aibridge"); os.makedirs(os.path.join(ab, "ops", "lib"))
for f in ("run_selftests.sh", "selftest_order.py", "change_kind.py", "lib/lane_lock.sh", "lib/repo_cfg.sh"):
    shutil.copy(os.path.join(HERE, f), os.path.join(ab, "ops", f))
log = os.path.join(tmp, "started")
for name, secs in (("a", 0), ("b", 0.3), ("c", 0)):
    open(os.path.join(ab, f"{name}_selftest.py"), "w").write(
        f"import os, time\nopen(os.environ['ORDER_LOG'], 'a').write('{name}\\n')\ntime.sleep({secs})\nprint('ok {name}')\n")
open(os.path.join(ab, "content_guard.py"), "w").write("import os\nopen(os.environ['ORDER_LOG'], 'a').write('guard\\n')\n")
for f in ("buscar_empleos_selftest.cjs", "browse_page_selftest.cjs"):
    open(os.path.join(ab, f), "w").write("\n")
N = 4 + (2 if shutil.which("node") else 0)      # a, b, c, content_guard (+ the two node tests the runner always lists)
git = lambda *a: subprocess.run(["git", "-C", repo, "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *a], capture_output=True, text=True, env=env)
git("init", "-q"); git("config", "user.email", "t@example.invalid"); git("config", "user.name", "t")
git("add", "-A"); git("commit", "-qm", "sandbox")
locks = os.path.join(tmp, "locks"); os.makedirs(locks)
renv = dict(env, LANE_LOCK_DIR=locks, ORDER_LOG=log, SELFTEST_JOBS="1")
runner = os.path.join(ab, "ops", "run_selftests.sh")
common = os.path.join(repo, ".git")


def battery(**kw):
    return subprocess.run(["bash", runner], capture_output=True, text=True, env=dict(renv, **kw), timeout=120)


def started():
    s = open(log).read().split() if os.path.exists(log) else []
    if os.path.exists(log):
        os.remove(log)
    return s


# first run: no times yet, list order (one by one, so the start order is exact); then the times are kept
open(os.path.join(common, "selftest-times"), "w").write("python3 -I c_selftest.py\t50\npython3 -I a_selftest.py\t1\n")
r = battery()
check("a full run passes and records the pass", r.returncode == 0 and f"all {N} selftests passed" in r.stdout, r.stdout[-600:] + r.stderr[-300:])
order = started()
check("start order: tests with no time first (list order), then by last time, longest first", order[:2] == ["b", "guard"] and order[-2:] == ["c", "a"],
      order)
pl = [l.split()[1] for l in r.stdout.splitlines() if l.startswith("PASS ")]
check("results still print in the list's order", pl[:3] == ["a_selftest.py", "b_selftest.py", "c_selftest.py"], pl)
t = so.load(os.path.join(common, "selftest-times"))
check("the run's times are recorded for every test", len(t) == 6 and "python3 -I b_selftest.py" in t, t)
SUMMARY = re.compile(r"^selftests: (\d+) in (\d+) s \((\d+) at a time: parallel (\d+) s, (\d+) alone after (\d+) s(, solo re-runs (\d+) s: (\d+) flaky \(passed alone\)(, (\d+) failed again)?)?\), (\d+) WARN line\(s\)$", re.M)
m = SUMMARY.search(r.stdout)
check("the summary line: the total, then the parallel part and the tests alone after (one at a time here: all of them), no re-runs",
      bool(m) and (int(m[1]), m[3], m[4], int(m[5]), m[7]) == (N, "1", "0", N, None), r.stdout[-400:])

# No fixed sleeps below: a holder keeps the lane until the test closes its stdin, and the runner's "waiting" line on stderr says it reached
# the lock. With sleeps a loaded machine (a 2 s `node --version` before the first check) failed the test: the runner read the pass back
# before it ever waited.
def hold():
    h = subprocess.Popen(["bash", "-c", f". {ab}/ops/lib/lane_lock.sh; lane_lock selftests 5 && echo held && read _"], env=renv,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    check("the holder took the lane", h.stdout.readline().strip() == "held")
    return h


def release(h):
    h.stdin.close(); h.wait(timeout=20)


def start_waiting():   # a runner that has reached the held lane: returns it and the stderr line that says so
    p = subprocess.Popen(["bash", runner], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=renv)
    return p, p.stderr.readline()


# the pass is answered even while another battery holds the lane: no wait (the holder only lets go after the answer)
holder = hold()
t0 = time.time()
try:
    r = subprocess.run(["bash", runner], capture_output=True, text=True, env=renv, timeout=30)   # a runner that waits never ends here
except subprocess.TimeoutExpired as e:
    txt = lambda b: b.decode(errors="replace") if isinstance(b, bytes) else (b or "")
    r = subprocess.CompletedProcess(e.cmd, -1, txt(e.stdout), txt(e.stderr) + " (still waiting after 30 s)")
took = time.time() - t0
check("a cached pass answers at once while another battery holds the lane (no wait)",
      r.returncode == 0 and "already passed" in r.stdout and "waiting" not in r.stderr and holder.poll() is None and started() == [],
      (round(took, 1), r.stdout, r.stderr))

# no pass yet: it waits; the battery it waited for passes this same code meanwhile -> the check under the lock answers, nothing runs
passes = [f for f in os.listdir(os.path.join(common, "selftest-pass")) if f != "last-full-tree"]
moved = os.path.join(tmp, "pass-aside"); os.makedirs(moved)
for f in passes:
    shutil.move(os.path.join(common, "selftest-pass", f), moved)
w, first = start_waiting()
for f in passes:
    shutil.move(os.path.join(moved, f), os.path.join(common, "selftest-pass", f))
release(holder)
out, err = w.communicate(timeout=60)
check("waiting for the lane, then the pass the other battery recorded answers under the lock (nothing run twice)",
      w.returncode == 0 and "waiting" in first and "already passed" in out and started() == [], (first, out, err))

# the tree changes while it waits (no pass for the old one either): the key is computed again under the lock, the new code is tested
for f in os.listdir(os.path.join(common, "selftest-pass")):
    shutil.move(os.path.join(common, "selftest-pass", f), os.path.join(moved, f + ".old"))
holder = hold()
w, first = start_waiting()
open(os.path.join(ab, "d_selftest.py"), "w").write("import os\nopen(os.environ['ORDER_LOG'], 'a').write('d\\n')\n")
git("add", "-A"); git("commit", "-qm", "new test")
release(holder)
out, err = w.communicate(timeout=60)
check("a tree that changed during the wait is the one tested, and its new test starts first",
      w.returncode == 0 and "waiting" in first and f"all {N + 1} selftests passed" in out and started()[:1] == ["d"], (first, out[-400:], err[-300:]))
tree = git("rev-parse", "HEAD^{tree}").stdout.strip()
check("the pass recorded names the tree that ran", open(os.path.join(common, "selftest-pass", "last-full-tree")).read().strip() == tree
      and len([f for f in os.listdir(os.path.join(common, "selftest-pass")) if f != "last-full-tree"]) == 1)

# a test that fails among the parallel ones and passes alone (FLAKY): the summary gives the solo re-runs' time apart from the parallel part
mark = os.path.join(tmp, "flaky-mark")
open(os.path.join(ab, "f_selftest.py"), "w").write(
    "import os, sys, time\nif not os.path.exists(%r):\n    open(%r, 'w').close(); print('FAIL first run'); sys.exit(1)\ntime.sleep(1.2)\nprint('ok f')\n" % (mark, mark))
git("add", "-A"); git("commit", "-qm", "a flaky test")
r = battery(SELFTEST_JOBS="2"); started()
m = SUMMARY.search(r.stdout)
check("a flaky test: FLAKY line, and the summary splits the parallel time from the solo re-runs (1 flaky, none failed again)",
      r.returncode == 0 and "FLAKY f_selftest.py" in r.stdout and bool(m) and (m[3], m[9], m[11]) == ("2", "1", None) and int(m[8]) >= 1
      and int(m[2]) >= int(m[4]) + int(m[6]) + int(m[8]), r.stdout[-700:])
src = open(os.path.join(HERE, "run_selftests.sh")).read()
i_lock, i_first = src.find("lane_lock selftests"), src.find("pass_key_now; cached_pass")
check("run_selftests.sh checks the cached pass before the lane lock and again after it",
      0 < i_first < i_lock < src.find("pass_key_now; cached_pass", i_lock), (i_first, i_lock))
shutil.rmtree(tmp, ignore_errors=True)
print("selftest_order_selftest: " + ("FAILED: " + ", ".join(fails) if fails else "all ok"))
sys.exit(1 if fails else 0)
