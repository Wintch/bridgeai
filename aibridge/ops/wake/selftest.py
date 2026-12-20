#!/usr/bin/env python3
"""Self-test of waker.py against three FAKE stacks (tiny containers), never touching a real stack.

Run on the server:  python3 ~/aibridge/ops/wake/selftest.py
It creates selftest-{a,b,c}-{web,ui,brain} containers, starts the real waker.py with short timings and a fake
MemAvailable, drives it over HTTP, checks docker state, and removes everything. Exit code 0 = all checks passed.
"""
import calendar
import json
import os
import re
import subprocess
import sys
import tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE = "aibridge-hermes-base:latest"
NAMES = ["a", "b", "c"]
PORT = {"a": 3191, "b": 3192, "c": 3193}
TMP = tempfile.mkdtemp(prefix="wake-selftest-")
MEM = os.path.join(TMP, "mem")
LOG = os.path.join(TMP, "waker.log")
REAL_NOSLEEP = os.path.join(HERE, "NO_SLEEP")      # the production maintenance switch: never touched by this test
NOSLEEP = os.path.join(TMP, "NO_SLEEP")            # the one the test waker is pointed at (WAKE_NO_SLEEP)
STATE_DIR = os.path.join(TMP, "state")             # test state files (WAKE_STATE_DIR), not the production dir
HOOKS_DIR = os.path.join(TMP, "on_wake.d")         # empty: the real hooks must not run against fake stacks (WAKE_HOOKS_DIR)
fails = []


def sh(*a, check=False):
    return subprocess.run(list(a), capture_output=True, text=True, check=check)


def running(n):
    return sh("docker", "inspect", "-f", "{{.State.Running}}", n).stdout.strip() == "true"


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what, flush=True)
    if not ok:
        fails.append(what)


def until(cond, timeout, step=0.5):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


def get(port, path="/", nav=True):
    h = {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Accept": "text/html"} if nav else {"Accept": "application/json"}
    if nav == "bot":   # a scanner / link preview: asks for HTML but is not a browser navigation
        h = {"Accept": "text/html"}
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=h)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def state(x):
    return json.loads(get(PORT[x], "/__wake/status")[1])["state"]


def log_lines():
    return open(LOG).read().splitlines() if os.path.exists(LOG) else []


def make_fakes():
    srv = "mkdir -p /srv && echo ok > /srv/health && cd /srv && exec python3 -m http.server {port}"
    for x in NAMES:
        sh("docker", "rm", "-f", f"selftest-{x}-web", f"selftest-{x}-ui", f"selftest-{x}-brain")
        sh("docker", "run", "-d", "--name", f"selftest-{x}-web", "nginx:alpine", check=True)
        sh("docker", "create", "--init", "--name", f"selftest-{x}-ui", IMAGE, "sh", "-c", srv.format(port=8080), check=True)
        sh("docker", "create", "--init", "--name", f"selftest-{x}-brain", IMAGE, "sh", "-c", srv.format(port=8642), check=True)


def put_jobs(x, jobs):
    d = tempfile.mkdtemp(dir=TMP)
    os.makedirs(os.path.join(d, "root/.hermes/cron"))
    json.dump({"jobs": jobs}, open(os.path.join(d, "root/.hermes/cron/jobs.json"), "w"))
    sh("docker", "cp", d + "/.", f"selftest-{x}-brain:/", check=True)


def cleanup(proc=None):
    if proc:
        proc.terminate()
    for x in NAMES:
        sh("docker", "rm", "-f", f"selftest-{x}-web", f"selftest-{x}-ui", f"selftest-{x}-brain")
    if os.path.exists(NOSLEEP):
        os.remove(NOSLEEP)


def main():
    if os.path.exists(REAL_NOSLEEP):
        print(f"refusing to run: {REAL_NOSLEEP} exists (maintenance in progress); remove it first")
        return 2
    os.makedirs(STATE_DIR)
    os.makedirs(HOOKS_DIR)
    make_fakes()
    long_ago = "2020-01-01T00:00:00+00:00"
    put_jobs("a", [{"id": "ja", "name": "daily-a", "enabled": True, "next_run_at": long_ago}])
    put_jobs("b", [{"id": "jb", "name": "daily-b", "enabled": True, "next_run_at": long_ago}])
    put_jobs("c", [{"id": "jc", "name": "jobwatch", "enabled": True, "next_run_at": long_ago}])
    open(MEM, "w").write("4000")
    stacks = []
    for i, x in enumerate(NAMES):
        stacks.append({"name": x, "bind": "127.0.0.1", "port": PORT[x], "front": f"selftest-{x}-web",
                       "web": [f"selftest-{x}-ui"], "brain": f"selftest-{x}-brain",
                       "lang": "es",        # the loading page is checked by its Spanish words
                       "idle_web": 8 if x == "c" else 600, "idle_brain": 8 if x == "c" else 600,
                       "est_brain_mb": 400, "est_web_mb": 100})
    cfg = {"reserve_mb": 1000, "critical_mb": 400, "max_awake": 2, "evict_min_idle_seconds": 15,
           "cron": {"min_interval_min": 0.3, "grid_minutes": 0.5, "slot_seconds": 20, "stack_offset_seconds": 10,
                    "hold_seconds": 10, "retry_seconds": 12},
           "task": {"hold_seconds": 10, "retry_seconds": 12, "max_age_seconds": 3600}, "stacks": stacks}
    cfgp = os.path.join(TMP, "stacks.json")
    json.dump(cfg, open(cfgp, "w"))
    # the cron planner would wake a/b right away (their fake jobs are overdue): park them for the first scenarios
    for x in ("a", "b"):
        put_jobs(x, [])
    env = dict(os.environ, WAKE_CONFIG=cfgp, WAKE_TICK="2", WAKE_TEST_MEMINFO=MEM,
               WAKE_NO_SLEEP=NOSLEEP, WAKE_STATE_DIR=STATE_DIR, WAKE_HOOKS_DIR=HOOKS_DIR, WAKE_WARM_MAX_S="0")
    proc = subprocess.Popen([sys.executable, os.path.join(HERE, "waker.py")], env=env,
                            stdout=open(LOG, "w"), stderr=subprocess.STDOUT)
    try:
        time.sleep(2)
        # 0. two people enter at the same moment: boots are taken in turns, never overlapped
        import threading
        ts = [threading.Thread(target=get, args=(PORT[x],)) for x in ("a", "b")]
        [t.start() for t in ts]
        [t.join() for t in ts]
        check(until(lambda: state("a") == "ready" and state("b") == "ready", 45), "two simultaneous visitors both end up awake")
        seq = [re.search(r"\[(\w)\] (waking \(web\)|ready after)", l) for l in log_lines()]
        seq = [(m.group(1), "W" if m.group(2).startswith("waking") else "R") for m in seq if m]
        order = "".join(k for _, k in seq)
        check(order[:4] in ("WRWR",), f"boots never overlap: {order[:4]} (W=start R=ready, one at a time)")
        sh("docker", "stop", "-t", "2", "selftest-a-ui", "selftest-a-brain", "selftest-b-ui", "selftest-b-brain")
        time.sleep(1)
        # 1. a visit wakes the stack; background traffic does not
        code, body = get(PORT["b"], "/api/x", nav=False)
        time.sleep(1)
        check(code == 503 and not running("selftest-b-brain"), "background request answers 503 and does NOT wake")
        code, body = get(PORT["b"], "/", nav="bot")
        time.sleep(1)
        check(code == 503 and "Despertando" not in body and not running("selftest-b-brain"),
              "an HTML-asking client without Sec-Fetch / Upgrade-Insecure-Requests does NOT wake")
        code, body = get(PORT["a"])
        check(code == 503 and "Despertando" in body, "navigation gets the loading page")
        check(until(lambda: state("a") == "ready", 30), "stack A wakes (web + brain) and reports ready")
        # 2. idle sleep: C wakes, then web sleeps, then brain sleeps
        get(PORT["c"])
        check(until(lambda: state("c") == "ready", 30), "stack C wakes")
        check(until(lambda: not running("selftest-c-ui"), 40), "C web sleeps after its idle time")
        check(until(lambda: not running("selftest-c-brain"), 40), "C brain sleeps after the web (reverse order)")
        # 2b. a forgotten tab polling /_app/version.json every few seconds must not keep the stack awake
        get(PORT["c"])
        until(lambda: state("c") == "ready", 30)
        t_end = time.time() + 40
        while time.time() < t_end and running("selftest-c-ui"):
            sh("docker", "exec", "selftest-c-web", "wget", "-q", "-O", "/dev/null", "http://localhost/_app/version.json")
            time.sleep(2)
        check(not running("selftest-c-ui"), "a forgotten tab polling /_app/version.json does not keep the stack awake")
        until(lambda: not running("selftest-c-brain"), 40)
        # 2c. a background process the agent started (a download) keeps the brain awake past its idle time; when it ends,
        # the brain sleeps (without this a brain is put to sleep in the middle of a long download)
        get(PORT["c"])
        until(lambda: state("c") == "ready", 30)
        sh("docker", "exec", "-d", "selftest-c-brain", "sh", "-c", "echo $$ > /tmp/bgpid; exec sleep 600")
        time.sleep(1)
        pid = sh("docker", "exec", "selftest-c-brain", "cat", "/tmp/bgpid").stdout.strip()
        reg = json.dumps([{"pid": int(pid or 0), "command": "sleep 600"}])
        sh("docker", "exec", "selftest-c-brain", "sh", "-c", f"mkdir -p /root/.hermes && echo '{reg}' > /root/.hermes/processes.json")
        time.sleep(26)   # idle_brain is 8 s: without the check it would be asleep by now
        check(running("selftest-c-brain"), "a live background process registered by the agent keeps the brain awake")
        sh("docker", "exec", "selftest-c-brain", "kill", pid)
        check(until(lambda: not running("selftest-c-brain"), 45), "...and the brain sleeps once that process has ended")
        # 3. NO_SLEEP switch
        get(PORT["c"])
        until(lambda: state("c") == "ready", 30)
        open(NOSLEEP, "w").close()
        time.sleep(22)
        check(running("selftest-c-ui") and running("selftest-c-brain"), "NO_SLEEP keeps an idle stack awake")
        os.remove(NOSLEEP)
        check(until(lambda: not running("selftest-c-brain"), 45), "removing NO_SLEEP lets it sleep again")
        # 4. max_awake=2: with A and B awake, C must evict the least recently used idle stack
        get(PORT["a"])
        check(until(lambda: state("a") == "ready", 30), "stack A is awake again")
        time.sleep(1)
        get(PORT["b"])
        check(until(lambda: state("b") == "ready", 30), "stack B wakes (2 awake = max_awake)")
        get(PORT["c"])
        time.sleep(2)
        check(not running("selftest-c-brain"), "C waits while A and B are both recently active (nothing evictable yet)")
        check(until(lambda: running("selftest-c-brain"), 40), "C starts once an idle stack was evicted")
        check(any("[a] evicted by the RAM guard" in l for l in log_lines()), "the LEAST recently used stack (A) was the one evicted")
        check(not running("selftest-a-brain") and not running("selftest-a-ui"), "evicted stack stopped web and brain")
        until(lambda: not running("selftest-c-brain"), 40)   # let C go back to sleep by itself
        # 5. low RAM: wake must wait, never start anyway
        open(MEM, "w").write("900")
        get(PORT["a"])
        time.sleep(8)
        check(not running("selftest-a-brain"), "with MemAvailable below reserve, A does NOT start (it waits)")
        check(until(lambda: any("evicted by the RAM guard" in l for l in log_lines()[-30:]) and not running("selftest-b-brain"), 30),
              "idle stacks were evicted trying to make room")
        check(not running("selftest-a-brain"), "...and A still did not start while memory stayed low")
        open(MEM, "w").write("4000")
        check(until(lambda: running("selftest-a-brain"), 30), "A starts as soon as memory is available again")
        # 6. watchdog: critical memory stops idle stacks
        get(PORT["b"])
        until(lambda: running("selftest-b-brain"), 30)
        time.sleep(7)
        open(MEM, "w").write("300")
        check(until(lambda: not running("selftest-a-brain") and not running("selftest-b-brain"), 40),
              "below critical_mb the watchdog stops the idle stacks")
        open(MEM, "w").write("4000")
        # 7a. nothing to run => no wake: empty jobs.json, and a job that is not due for a long time
        until(lambda: not running("selftest-a-brain") and not running("selftest-b-brain"), 30)
        n0 = sum("waking (cron)" in l for l in log_lines())
        put_jobs("a", [])
        put_jobs("b", [{"id": "jb0", "name": "far-future", "enabled": True, "next_run_at": "2099-01-01T00:00:00+00:00"}])
        time.sleep(40)
        check(sum("waking (cron)" in l for l in log_lines()) == n0 and not running("selftest-a-brain") and not running("selftest-b-brain"),
              "empty cron list and a job due in 2099 wake nothing")
        # 7b. a due cron with no free RAM is postponed and NEVER evicts another stack
        get(PORT["b"])
        until(lambda: running("selftest-b-brain"), 30)
        time.sleep(1)
        put_jobs("a", [{"id": "ja", "name": "daily-a", "enabled": True, "next_run_at": "2020-01-01T00:00:00+00:00"}])
        ev0 = sum("evicted" in l for l in log_lines())
        open(MEM, "w").write("900")
        check(until(lambda: any("cron wake postponed" in l for l in log_lines()), 70), "cron with no free RAM is postponed")
        time.sleep(3)
        check(sum("evicted" in l for l in log_lines()) == ev0 and running("selftest-b-brain") and not running("selftest-a-brain"),
              "...without evicting the idle stack that a person could be using")
        open(MEM, "w").write("4000")
        check(until(lambda: running("selftest-a-brain"), 70), "...and it runs once memory is free again")
        until(lambda: not running("selftest-a-brain") and not running("selftest-b-brain"), 60)
        # 7. crons: overdue jobs wake sleeping stacks one at a time, staggered, rate limited; jobwatch ignored
        put_jobs("a", [{"id": "ja", "name": "daily-a", "enabled": True, "next_run_at": "2020-01-01T00:00:00+00:00"}])
        put_jobs("b", [{"id": "jb", "name": "daily-b", "enabled": True, "next_run_at": "2020-01-01T00:00:00+00:00"}])
        sh("docker", "stop", "-t", "2", "selftest-a-ui", "selftest-a-brain", "selftest-b-ui", "selftest-b-brain")
        base = len(log_lines())
        check(until(lambda: sum("] waking (cron)" in l for l in log_lines()[base:]) >= 2, 120),
              "both overdue crons wake their (sleeping) stacks")
        wakes = [l for l in log_lines()[base:] if "] waking (cron)" in l]
        stamp = lambda l: calendar.timegm(time.strptime(l[:19], "%Y-%m-%d %H:%M:%S"))   # the waker logs UTC
        gap = abs(stamp(wakes[1]) - stamp(wakes[0])) if len(wakes) > 1 else 0
        check(gap >= 15, f"cron wakes are staggered, not simultaneous (gap {gap:.0f}s, slot 20s)")
        check(not any("[c] waking" in l and "cron" in l for l in log_lines()), "a job named jobwatch never wakes its stack")
        first_a = next((stamp(l) for l in wakes if "[a]" in l), 0)
        check((first_a % 30) < 8, f"a cron wake lands on the grid (offset {first_a % 30:.0f}s into a 30s period)")
        until(lambda: sum("[a] waking (cron)" in l for l in log_lines()[base:]) >= 2, 90)
        again = [stamp(l) for l in log_lines()[base:] if "[a] waking (cron)" in l]
        check(len(again) < 2 or again[1] - again[0] >= 17, "the same cron is not woken again before min_interval (18s)")
        check(until(lambda: not running("selftest-a-brain"), 40), "after the cron's hold time the stack sleeps again")
        # 8. a task request (ops/wake/tareas_hook.py writes <stack>.task.json): wakes like a cron (reason "task"), never evicts, never waits,
        # sleeps again after task.hold_seconds, and a stale request is dropped without waking anything. No hooks run here (HOOKS_DIR is empty),
        # so the request file stays after the wake: the test removes it itself.
        until(lambda: not running("selftest-a-brain") and not running("selftest-b-brain"), 60)
        put_jobs("a", [])
        put_jobs("b", [])
        taskf = lambda x: os.path.join(STATE_DIR, f"{x}.task.json")
        def task_req(x, **kw):
            t0 = time.time()
            json.dump({"stack": x, "repo": "o/r", "issues": [1], "count": 1, "first_ts": t0, "not_before": t0, **kw}, open(taskf(x), "w"))
        open(MEM, "w").write("900")
        task_req("a")
        check(until(lambda: any("[a] task wake postponed" in l for l in log_lines()), 40), "a task with no free RAM is postponed")
        check(not running("selftest-a-brain") and os.path.exists(taskf("a")), "...the stack stays asleep and the request is kept")
        open(MEM, "w").write("4000")
        check(until(lambda: running("selftest-a-brain"), 40) and any("[a] waking (task)" in l for l in log_lines()),
              "...and it wakes with reason task once memory is free")
        os.remove(taskf("a"))
        check(until(lambda: not running("selftest-a-brain"), 60), "after the task hold the stack sleeps again")
        task_req("b", first_ts=time.time() - 7200)
        check(until(lambda: not os.path.exists(taskf("b")), 40) and not running("selftest-b-brain"), "a stale request is dropped and wakes nothing")
    finally:
        cleanup(proc)
        print("\n--- waker log (tail) ---")
        print("\n".join(log_lines()[-25:]))
    print("\nRESULT:", "ALL PASSED" if not fails else f"{len(fails)} FAILED: {fails}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
