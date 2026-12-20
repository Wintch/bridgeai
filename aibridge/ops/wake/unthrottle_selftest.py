#!/usr/bin/env python3
"""Selftest of unthrottle.py with a made-up cgroup tree and a fake docker: nothing real is read or changed."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.append(HERE)
import unthrottle as U   # noqa: E402

A, B = "a" * 64, "b" * 64
KA, KB = "cpu:throttled:" + A[:12], "cpu:throttled:" + B[:12]
QUOTA, PERIOD = 200000, 100000
ALLOWED = 100 * QUOTA          # CPU time the limit allows in a window of 100 periods
fails = 0


def check(name, ok):
    global fails
    print(("ok   " if ok else "FAIL ") + name)
    fails += 0 if ok else 1


class Tree:
    def __init__(self, layout="system.slice/docker-{}.scope"):
        self.root, self.layout, self.count = tempfile.mkdtemp(), layout, {}

    def dir(self, cid):
        return os.path.join(self.root, self.layout.format(cid))

    def put(self, cid, periods=0, throttled=0, used=0, quota=QUOTA):
        """Write the counters of one container (absolute values)."""
        os.makedirs(self.dir(cid), exist_ok=True)
        with open(os.path.join(self.dir(cid), "cpu.max"), "w") as f:
            f.write(f"{quota} {PERIOD}\n")
        with open(os.path.join(self.dir(cid), "cpu.stat"), "w") as f:
            f.write(f"usage_usec {used}\nnr_periods {periods}\nnr_throttled {throttled}\nthrottled_usec 1\n")
        self.count[cid] = (periods, throttled, used)

    def step(self, cid, periods, throttled, used, quota=QUOTA):
        p, t, u = self.count[cid]
        self.put(cid, p + periods, t + throttled, u + used, quota)

    def gone(self, cid):
        for name in ("cpu.max", "cpu.stat"):
            os.remove(os.path.join(self.dir(cid), name))
        os.rmdir(self.dir(cid))


class Docker:
    def __init__(self, nano=2_000_000_000, quota=0, fail=False, slow=False, inspect_fails=False):
        self.nano, self.quota, self.fail, self.slow, self.inspect_fails, self.calls = nano, quota, fail, slow, inspect_fails, []

    def __call__(self, *args):
        if args[0] == "inspect":
            return subprocess.CompletedProcess(args, 1, "", "") if self.inspect_fails else \
                subprocess.CompletedProcess(args, 0, f"/stack-x-hermes {self.nano} {self.quota}\n", "")
        self.calls.append(args)
        if self.slow:
            raise subprocess.TimeoutExpired("docker", 30)
        return subprocess.CompletedProcess(args, 1 if self.fail else 0, "", "")


def watch(tree, docker, **kw):
    out = {"log": [], "alert": [], "resolve": []}
    clock = [0.0]
    w = U.Watch(out["log"].append, lambda k, t: out["alert"].append(k), out["resolve"].append,
                root=tree.root, run=docker, now=lambda: clock[0], **kw)
    return w, out, clock


def start(open_alerts=(), **kw):
    tree, docker = Tree(), Docker(**kw)
    tree.put(A, periods=1000, throttled=10, used=5_000_000)
    w, out, clock = watch(tree, docker, open_alerts=open_alerts)
    w.check()
    return tree, docker, w, out, clock


def window(w, tree, periods=100, throttled=100, used=0, cid=A, quota=QUOTA):
    tree.step(cid, periods, throttled, used, quota)
    w.check()


REWRITE = ("update", "--cpus", "2", A)

# the signature
tree, docker, w, out, _ = start()
check("one sample alone does nothing", docker.calls == [])
window(w, tree)
check("throttled and no CPU used: the same limit is written again, once", docker.calls == [REWRITE])
check("and it is logged with the container's name", out["log"] and "stack-x-hermes" in out["log"][0] and not out["alert"])
for label, step, acts in (("using 1 % of its quota is still stuck", {"used": ALLOWED // 100}, True),
                          ("using 3 % of its quota is left alone", {"used": ALLOWED * 3 // 100}, False),
                          ("throttled in 91 of 100 periods is stuck", {"throttled": 91}, True),
                          ("throttled in 89 of 100 periods is left alone", {"throttled": 89}, False),
                          ("busy and throttled, using its quota, is left alone", {"used": ALLOWED * 99 // 100}, False),
                          ("idle (no periods) is left alone", {"periods": 0, "throttled": 0}, False),
                          ("too short a window is left alone", {"periods": U.MIN_PERIODS - 1, "throttled": U.MIN_PERIODS - 1}, False),
                          ("counters back to zero after a restart are left alone", {"periods": -900, "throttled": -5, "used": -4_000_000}, False),
                          ("a limit that changed between the samples is left alone", {"quota": QUOTA * 2}, False)):
    tree, docker, w, out, _ = start()
    window(w, tree, **step)
    check(label, bool(docker.calls) == acts)

tree, docker, w, out, _ = start()
tree.put(B, periods=1000, quota="max")
w.check()
tree.put(B, periods=2000, throttled=1000, quota="max")
w.check()
check("a container without a CPU limit is left alone", docker.calls == [])

tree, docker, w, out, _ = start()
os.makedirs(tree.dir(B))   # stopped between the listing and the read: no files
window(w, tree)
check("a scope that vanishes while being read does not stop the round", docker.calls == [REWRITE])

tree = Tree("docker/{}")
tree.put(A, periods=1000, throttled=10, used=5)
docker = Docker()
w, out, _ = watch(tree, docker)
w.check()
window(w, tree)
check("the cgroupfs driver layout is found too", docker.calls == [REWRITE])

# the kind of limit, and what can go wrong
tree, docker, w, out, _ = start(nano=0, quota=1000)
window(w, tree)
check("a limit set as cpu quota is written as cpu quota, unchanged", docker.calls == [("update", "--cpu-quota", "1000", A)])
tree, docker, w, out, _ = start(nano=0, quota=0)
window(w, tree)
check("no limit of its own: nothing is changed and the operator is told", docker.calls == [] and out["alert"] == [KA])
for label, kw in (("docker update failing", {"fail": True}), ("docker update timing out", {"slow": True})):
    tree, docker, w, out, _ = start(**kw)
    window(w, tree)
    check(f"{label}: the operator is told at once", out["alert"] == [KA] and "NOT fixed" in out["log"][0])
tree, docker, w, out, _ = start(inspect_fails=True)
window(w, tree)
check("a container that cannot be inspected raises no alert", out["alert"] == [] and docker.calls == [])

# cooldown, alerts, a second episode
tree, docker, w, out, clock = start()
window(w, tree)
clock[0] = U.COOLDOWN_S - 1
window(w, tree)
check("no second reset within the cooldown", len(docker.calls) == 1)
for n in range(1, U.ALERT_AFTER):
    clock[0] = n * U.COOLDOWN_S
    window(w, tree)
check("no alert while the tries are within ALERT_AFTER", len(docker.calls) == U.ALERT_AFTER and out["alert"] == [])
clock[0] = U.ALERT_AFTER * U.COOLDOWN_S
window(w, tree)
check("one alert on the next try", out["alert"] == [KA])
clock[0] += U.COOLDOWN_S
window(w, tree)
check("and only one", out["alert"] == [KA] and out["resolve"] == [])
window(w, tree, throttled=0, used=3_000_000)
check("the alert is resolved when it runs again", out["resolve"] == [KA])
done = len(docker.calls)
window(w, tree)
check("a second episode is handled at once, with no cooldown left over", len(docker.calls) == done + 1)
check("and starts counting again: no alert on its first try", out["alert"] == [KA])
for n in range(1, U.ALERT_AFTER + 1):
    clock[0] += U.COOLDOWN_S
    window(w, tree)
check("and alerts again if it keeps failing", out["alert"] == [KA, KA])
tree.gone(A)
w.check()
check("an alert is resolved when the container is gone", out["resolve"] == [KA, KA] and w.tries == {})

tree, docker, w, out, _ = start(open_alerts=[KA, KB])
check("an alert a previous waker left for a container that is gone is resolved", out["resolve"] == [KB])
window(w, tree, throttled=0, used=3_000_000)
check("and the one of a container that runs is resolved when seen running", out["resolve"] == [KB, KA])

# the thread
check("the interval gives enough periods for a verdict", U.INTERVAL_S * 1_000_000 / PERIOD >= U.MIN_PERIODS)


class Stop(BaseException):
    pass


rounds, said, slept = [], [], []


class Flaky:
    log = said.append

    def check(self):
        rounds.append(1)
        if len(rounds) == 1:
            raise RuntimeError("boom")
        raise Stop


real_sleep, U.time.sleep = U.time.sleep, slept.append
try:
    U.loop(Flaky())
except Stop:
    pass
finally:
    U.time.sleep = real_sleep
check("the loop checks again after an error", len(rounds) == 2 and "boom" in said[0] and slept == [U.INTERVAL_S] * 2)

seen = []
real_run, U.subprocess.run = U.subprocess.run, lambda cmd, **kw: seen.append((cmd, kw))
try:
    U.docker("update", "x")
finally:
    U.subprocess.run = real_run
check("docker is called with a timeout", seen[0][0] == ["docker", "update", "x"] and seen[0][1]["timeout"] > 0)


# the waker starts it: run main() with everything else replaced
def run_main(env):
    spec = importlib.util.spec_from_file_location("waker", os.path.join(HERE, "waker.py"))
    waker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(waker)
    conf = os.path.join(tempfile.mkdtemp(), "stacks.json")
    with open(conf, "w") as f:
        json.dump({"stacks": []}, f)
    ops, started, asked = [], [], []

    class Notify:
        def active(self, prefix):
            asked.append(prefix)
            return {KB: {}}

    waker.CONFIG, waker.bus, waker.notify = conf, None, Notify()
    waker.log = lambda *a, **k: None
    waker.ops = lambda *a: ops.append(a)
    waker.watchdog_loop = waker.suspend_watch_loop = lambda: None
    waker.sleeper_loop = lambda: None
    waker.unthrottle.loop = lambda w: started.append(w)
    old = os.environ.pop("WAKE_TEST_MEMINFO", None)
    os.environ.update(env)
    try:
        waker.main()
        for t in waker.threading.enumerate():
            if t is not waker.threading.current_thread() and t.daemon:
                t.join(5)
    finally:
        os.environ.pop("WAKE_TEST_MEMINFO", None)
        if old is not None:
            os.environ["WAKE_TEST_MEMINFO"] = old
    return started, ops, asked


started, ops, asked = run_main({})
check("the waker starts the watch", len(started) == 1 and isinstance(started[0], U.Watch))
if started:
    started[0].alert(KA, "text")
    started[0].resolve(KA)
check("its alerts and resolves go to the operator", ops == [("alert", KA, "text"), ("resolve", KA)])
check("and it takes over the alerts left open", asked == [U.KEY] and started and started[0].alerted == {KB})
started, ops, asked = run_main({"WAKE_TEST_MEMINFO": os.devnull})
check("the test waker does not start it", started == [])

sys.exit(1 if fails else 0)
