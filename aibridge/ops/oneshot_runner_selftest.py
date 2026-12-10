#!/usr/bin/env python3
"""Offline test of ops/oneshot_runner.py (the folder queue + `hermes -z` workers on a guest container).

No Docker: a fake `docker` (ONESHOT_DOCKER) takes the place of `docker exec <guest> timeout ... hermes -z <prompt>`; its prompts say what it does
(SLEEP:<s>, FAIL, TIMEOUT, BIG) and it logs when each call starts and ends, so the test can see how many ran at once. Checks: the cap on
concurrent tasks (and its hard ceiling), oldest first, the prompt reaches docker as ONE argument (no shell), only a guest container is accepted,
a task a dead runner left running is taken again, one runner per spool, a claim is never given twice, results and folders are private, the log
never holds a prompt or an answer. Run from anywhere: python3 -I ops/oneshot_runner_selftest.py
"""
import atexit as _st_atexit, json, os, shutil as _st_shutil, signal as _st_signal, stat, subprocess, sys, tempfile, threading, time
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: sys.exit(143))
OPS = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, OPS)
import oneshot_runner as R   # noqa: E402

ok = True
def chk(cond, what, extra=""):
    global ok; ok &= bool(cond); print(("ok   " if cond else "FAIL ") + what + ("" if cond else "\n     " + str(extra)[-1500:]), flush=True)

tmp = tempfile.mkdtemp()
LOG = os.path.join(tmp, "docker.log")
FAKE = os.path.join(tmp, "docker")
open(FAKE, "w").write(r'''#!/usr/bin/env python3
import fcntl, json, os, sys, time
a = sys.argv[1:]
def log(kind):
    with open(os.environ["FAKE_LOG"], "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX); f.write(json.dumps({"k": kind, "t": time.time(), "argv": a}) + "\n")
log("start")
prompt = a[-1]
try:
    if prompt.startswith("SLEEP:"):
        time.sleep(float(prompt[6:].split()[0])); print("answer for " + prompt)
    elif prompt == "FAIL": sys.stderr.write("boom\n"); sys.exit(3)
    elif prompt == "TIMEOUT": sys.exit(124)
    elif prompt == "BIG": print("x" * 50000)
    else: print("answer for " + prompt)
finally:
    log("end")
''')
os.chmod(FAKE, 0o755)
os.environ.update({"ONESHOT_DOCKER": FAKE, "FAKE_LOG": LOG, "ONESHOT_CONTAINER": "guest-prueba"})

def fresh(name):
    d = os.path.join(tmp, name); shutil_rm(d); return d
def shutil_rm(d):
    if os.path.exists(d): _st_shutil.rmtree(d)
def calls():
    return [json.loads(l) for l in open(LOG).read().splitlines()] if os.path.exists(LOG) else []
def reset_log():
    if os.path.exists(LOG): os.unlink(LOG)
def max_concurrent():
    cur = peak = 0
    for c in sorted(calls(), key=lambda c: c["t"]):
        cur += 1 if c["k"] == "start" else -1; peak = max(peak, cur)
    return peak
def done(root, tid): return json.load(open(os.path.join(root, "done", tid + ".json")))

# ---- 1: submit checks
root = fresh("s1")
for what, kw in (("an empty prompt", dict(prompt="  ")), ("a prompt over the limit", dict(prompt="x" * (R.MAX_PROMPT + 1))),
                 ("a timeout of 0", dict(prompt="a", timeout=0)), ("a timeout over the limit", dict(prompt="a", timeout=R.MAX_TIMEOUT + 1)),
                 ("an id with a slash", dict(prompt="a", tid="../x")), ("an id with spaces", dict(prompt="a", tid="a b"))):
    try: R.submit(root, **kw); good = False
    except ValueError: good = True
    chk(good, f"submit: {what} is refused")
t1 = R.submit(root, "hello", tid="one")
try: R.submit(root, "again", tid="one"); dup = False
except ValueError: dup = True
chk(t1 == "one" and dup, "submit: an id that exists is refused")
modes = {n: stat.S_IMODE(os.stat(os.path.join(root, n)).st_mode) for n in ("", "inbox", "running", "done")}
chk(all(m == 0o700 for m in modes.values()) and stat.S_IMODE(os.stat(os.path.join(root, "inbox", "one.json")).st_mode) == 0o600,
    "folders are 0700 and a task file 0600", modes)
a, b = R.submit(root, "x"), R.submit(root, "y")
chk(a != b and R.valid_id(a), "submit: generated ids are different and valid", (a, b))

# ---- 2: the cap on concurrent tasks; every task answered; oldest first with one at a time
root = fresh("s2"); reset_log()
ids = [R.submit(root, "SLEEP:0.6", tid=f"t{i:02d}") for i in range(6)]
t0 = time.time(); n = R.run(root, maxn=2, once=True, poll=0.05); dt = time.time() - t0
res = [done(root, i) for i in ids]
chk(n == 6 and all(r["status"] == "ok" and r["rc"] == 0 and r["output"].startswith("answer for SLEEP:0.6") for r in res), "run: six tasks, six answers", res[:1])
chk(max_concurrent() == 2, "run: --max 2 means two at once, never three", max_concurrent())
chk(1.6 < dt < 3.5, "run: six 0.6 s tasks two at a time take about 1.8 s, not 3.6 or 0.6", dt)
root = fresh("s2b"); reset_log()
ids = [R.submit(root, "SLEEP:0.1", tid=f"o{i}") for i in range(4)]
R.run(root, maxn=1, once=True, poll=0.02)
order = [c["argv"][-1] for c in calls() if c["k"] == "start"]
starts = [done(root, i)["finished"] for i in ids]
chk(starts == sorted(starts), "run: one at a time goes oldest first", starts)
root = fresh("s2c"); reset_log()
for i in range(12): R.submit(root, "SLEEP:0.3", tid=f"h{i:02d}")
R.run(root, maxn=99, once=True, poll=0.02)
chk(max_concurrent() <= R.HARD_MAX and len(os.listdir(os.path.join(root, "done"))) == 12, "run: --max 99 is held to the hard ceiling", max_concurrent())

# ---- 3: outcomes
root = fresh("s3"); reset_log()
R.submit(root, "FAIL", tid="f"); R.submit(root, "TIMEOUT", tid="t"); R.submit(root, "BIG", tid="b"); R.submit(root, "fine", tid="g")
R.run(root, maxn=4, once=True, poll=0.02)
chk(done(root, "f")["status"] == "failed" and done(root, "f")["rc"] == 3 and "boom" in done(root, "f")["output"], "a failing task is 'failed' with its rc and stderr", done(root, "f"))
chk(done(root, "t")["status"] == "timeout" and done(root, "t")["rc"] == 124, "exit 124 (timeout inside the container) is 'timeout'", done(root, "t"))
chk(len(done(root, "b")["output"]) == R.MAX_OUTPUT and done(root, "g")["status"] == "ok", "the output kept is capped; the others are untouched", len(done(root, "b")["output"]))
chk(os.listdir(os.path.join(root, "running")) == [] and os.listdir(os.path.join(root, "inbox")) == [], "nothing is left in running/ or inbox/")
chk(stat.S_IMODE(os.stat(os.path.join(root, "done", "g.json")).st_mode) == 0o600, "a result file is 0600")

# ---- 4: the command: one argument for the prompt, a timeout inside the container, only a guest container
root = fresh("s4"); reset_log()
nasty = "say \"hi\"; $(touch %s/PWNED) `id` 'q' && rm -rf /" % tmp
R.submit(root, nasty, timeout=77, tid="n")
R.run(root, maxn=1, once=True, poll=0.02)
argv = calls()[0]["argv"]
chk(argv[:3] == ["exec", "guest-prueba", "timeout"] and argv[-3:-1] == ["hermes", "-z"] and argv[-1] == nasty and "77" in argv and "--kill-after=10" in argv,
    "docker gets: exec <guest> timeout ... 77 hermes -z <the prompt as ONE argument>", argv)
chk(not os.path.exists(os.path.join(tmp, "PWNED")), "a prompt with shell syntax is never run by a shell")
src = open(os.path.join(OPS, "oneshot_runner.py")).read()
chk("shell=True" not in src and "os.system" not in src, "the source never uses a shell")
for bad in ("stack-hereug-hermes", "guest-x;id", "hermes", ""):
    os.environ["ONESHOT_CONTAINER"] = bad; reset_log()
    try: R.run(fresh("s4b"), once=True, poll=0.01); refused = False
    except SystemExit as e: refused = "guest" in str(e)
    chk(refused and calls() == [], f"container {bad!r} is refused before anything runs")
os.environ["ONESHOT_CONTAINER"] = "guest-prueba"

# ---- 5: a dead runner's task, one runner per spool, a claim is never given twice
root = fresh("s5"); reset_log(); f = R.folders(root)
R.write_private(os.path.join(f["running"], "dead.json"), {"id": "dead", "prompt": "left behind", "timeout": 30, "created": 0})
R.write_private(os.path.join(f["running"], "fin.json"), {"id": "fin", "prompt": "already answered", "timeout": 30, "created": 0})
R.write_private(os.path.join(f["done"], "fin.json"), {"id": "fin", "status": "ok"})
R.run(root, maxn=2, once=True, poll=0.02)
chk(done(root, "dead")["status"] == "ok" and [c["argv"][-1] for c in calls() if c["k"] == "start"] == ["left behind"],
    "a task a dead runner left in running/ is run again; one that already has a result is not", calls())
lockf = open(os.path.join(root, ".lock"), "w"); import fcntl; fcntl.flock(lockf, fcntl.LOCK_EX)
try: R.run(root, once=True, poll=0.01); one = False
except SystemExit as e: one = "another runner" in str(e)
chk(one, "a second runner on the same spool refuses to start")
lockf.close()
root = fresh("s5b"); f = R.folders(root)
for i in range(40): R.write_private(os.path.join(f["inbox"], f"c{i:02d}.json"), {"id": f"c{i:02d}", "prompt": "p", "timeout": 30, "created": 0})
got, lk = [], threading.Lock()
def grab():
    while True:
        t = R.claim(f)
        if not t: return
        with lk: got.append(t["id"])
th = [threading.Thread(target=grab) for _ in range(6)]; [t.start() for t in th]; [t.join() for t in th]
chk(len(got) == 40 and len(set(got)) == 40, "claim: six threads take 40 tasks, each exactly once", (len(got), len(set(got))))
R.write_private(os.path.join(f["inbox"], "zz.json"), {"id": "zz"})   # no prompt: a broken task file
open(os.path.join(f["inbox"], "zy.json"), "w").write("not json")
while R.claim(f): pass
chk(done(root, "zz")["status"] == "failed" and done(root, "zy")["status"] == "failed" and not {"zz.json", "zy.json"} & set(os.listdir(f["running"])), "a broken task file becomes a 'failed' result, it does not stop the runner")

# ---- 6: the command line, and what the log holds
root = fresh("s6"); env = {**os.environ, "ONESHOT_SPOOL": root}; reset_log()
sub = subprocess.run([sys.executable, "-I", os.path.join(OPS, "oneshot_runner.py"), "submit", "--prompt", "TOPSECRET-PROMPT-7731", "--id", "cli"], env=env, capture_output=True, text=True)
st = subprocess.run([sys.executable, "-I", os.path.join(OPS, "oneshot_runner.py"), "status"], env=env, capture_output=True, text=True)
run_ = subprocess.run([sys.executable, "-I", os.path.join(OPS, "oneshot_runner.py"), "run", "--once", "--poll", "0.02"], env=env, capture_output=True, text=True)
res = subprocess.run([sys.executable, "-I", os.path.join(OPS, "oneshot_runner.py"), "result", "cli"], env=env, capture_output=True, text=True)
bad = subprocess.run([sys.executable, "-I", os.path.join(OPS, "oneshot_runner.py"), "submit", "--prompt", ""], env=env, capture_output=True, text=True)
chk(sub.stdout.strip() == "cli" and json.loads(st.stdout) == {"inbox": 1, "running": 0, "done": 0} and run_.returncode == 0
    and json.loads(res.stdout)["status"] == "ok" and bad.returncode == 2, "the command line: submit, status, run --once, result, a refusal exits 2",
    (sub.stdout, st.stdout, run_.stderr, res.stdout, bad.stderr))
chk("TOPSECRET-PROMPT-7731" not in run_.stderr and "TOPSECRET-PROMPT-7731" not in run_.stdout and "started cli" in run_.stderr,
    "the log (stderr) names the task id and counts, never the prompt or the answer", run_.stderr)
chk(subprocess.run(["python3", "-m", "py_compile", os.path.join(OPS, "oneshot_runner.py")]).returncode == 0, "oneshot_runner.py compiles")
_st_shutil.rmtree(tmp, ignore_errors=True)
print("ALL OK" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
