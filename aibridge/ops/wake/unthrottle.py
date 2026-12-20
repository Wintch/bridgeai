#!/usr/bin/env python3
"""Free a container that the kernel left throttled (run by waker.py).

When the machine that runs Docker is paused from outside and resumed, its clocks jump forward and the kernel can charge the whole
pause as CPU time to a task that was running. In a container with a CPU limit that becomes a debt of many minutes: until it is
repaid, no task of that container runs, and every `docker exec` into it hangs. The guest clocks jump together, so the waker's
suspend detector (CLOCK_BOOTTIME against CLOCK_MONOTONIC) does not see such a pause. This looks for the symptom instead.

The signature, between two samples of the cgroup: throttled in almost every period while using almost no CPU. A container that is
only busy is throttled too, but it uses its whole quota, so it never matches. Writing the limit again clears the debt, and the
kernel does it on any write, so `docker update` with the value the container already has is enough: nothing restarts and no other
limit is ever in place, even if the waker stops halfway.
"""
import glob
import os
import re
import subprocess
import time

CGROUP_ROOT = "/sys/fs/cgroup"
SCOPES = ("system.slice/docker-*.scope", "docker/*")   # the systemd and the cgroupfs drivers
SCOPE_ID = re.compile(r"(?:docker-)?([0-9a-f]{64})(?:\.scope)?")
INTERVAL_S = 10.0
MIN_PERIODS = 50          # 5 s of the default 100 ms period: a shorter window says nothing
THROTTLED_SHARE = 0.9     # of the periods in the window
USED_SHARE = 0.02         # of the CPU time the limit allowed in the window
COOLDOWN_S = 120.0        # between two resets of one container
ALERT_AFTER = 3           # resets in a row that did not help
KEY = "cpu:throttled:"    # operator alerts, followed by the short container id


def read_cgroup(path):
    """(quota_us, period_us, nr_periods, nr_throttled, usage_us), or None for a cgroup without a CPU limit."""
    with open(os.path.join(path, "cpu.max")) as f:
        quota, period = f.read().split()
    if quota == "max":
        return None
    with open(os.path.join(path, "cpu.stat")) as f:
        stat = dict(line.split() for line in f)
    return int(quota), int(period), int(stat["nr_periods"]), int(stat["nr_throttled"]), int(stat["usage_usec"])


def sample(root=CGROUP_ROOT):
    """{container id: read_cgroup()} of every running container that has a CPU limit."""
    out = {}
    for pattern in SCOPES:
        for path in glob.glob(os.path.join(root, pattern)):
            m = SCOPE_ID.fullmatch(os.path.basename(path))
            if not m:
                continue
            try:
                seen = read_cgroup(path)
            except (OSError, ValueError, KeyError):   # stopped between the listing and the read
                continue
            if seen:
                out[m.group(1)] = seen
    return out


def stuck(before, after):
    """True when the container was throttled through the window and still used no CPU to speak of."""
    quota, period, periods, throttled, used = after
    if before[:2] != (quota, period):   # the limit changed in between
        return False
    n = periods - before[2]
    if n < MIN_PERIODS:                 # idle, or new counters after a restart
        return False
    return throttled - before[3] >= THROTTLED_SHARE * n and used - before[4] <= USED_SHARE * n * quota


def docker(*args, timeout=30):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def _ok(run, *args):
    try:
        return run(*args).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _cpus(nano):
    return f"{nano / 1e9:.9f}".rstrip("0").rstrip(".")


def reset(cid, run=docker):
    """Write the CPU limit a container already has once more. -> (name or None when it cannot be inspected, done, what went wrong)."""
    try:
        r = run("inspect", "-f", "{{.Name}} {{.HostConfig.NanoCpus}} {{.HostConfig.CpuQuota}}", cid)
        name, nano, quota = r.stdout.split()
        nano, quota = int(nano), int(quota)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, False, "docker inspect failed"
    name = name.lstrip("/")
    if nano > 0:
        flag, value = "--cpus", _cpus(nano)
    elif quota > 0:
        flag, value = "--cpu-quota", str(quota)
    else:
        return name, False, "no CPU limit of its own to rewrite"
    done = _ok(run, "update", flag, value, cid)
    return name, done, "" if done else f"docker update {flag} {value} failed"


class Watch:
    """Keeps the previous sample; check() resets what is stuck since then. open_alerts: the keys a previous waker left open."""

    def __init__(self, log, alert=None, resolve=None, root=CGROUP_ROOT, run=docker, now=time.monotonic, open_alerts=()):
        self.log, self.alert, self.resolve = log, alert, resolve
        self.root, self.run, self.now = root, run, now
        self.before, self.tries, self.wait, self.alerted = {}, {}, {}, set(open_alerts)

    def check(self):
        seen = sample(self.root)
        running = set()
        for cid, after in seen.items():
            before = self.before.get(cid)
            if before is None:
                continue
            if not stuck(before, after):
                if after[4] > before[4]:   # it runs: the next time starts from zero
                    running.add(KEY + cid[:12])
                    self.tries.pop(cid, None)
                    self.wait.pop(cid, None)
                continue
            if self.now() < self.wait.get(cid, 0):
                continue
            self.wait[cid] = self.now() + COOLDOWN_S
            self.tries[cid] = self.tries.get(cid, 0) + 1
            name, done, why = reset(cid, self.run)
            self.log(f"{name or cid[:12]}: throttled with no CPU used (was the machine paused?): "
                     + ("CPU limit rewritten" if done else f"NOT fixed, {why}"))
            key = KEY + cid[:12]
            # a container that cannot even be inspected is most likely gone: nothing to tell anybody
            if name and (not done or self.tries[cid] > ALERT_AFTER) and key not in self.alerted and self.alert:
                self.alerted.add(key)
                self.alert(key, f"{name} gets no CPU (throttled) and rewriting its limit did not fix it: {why or 'still stuck'}")
        present = {KEY + cid[:12] for cid in seen}
        for key in sorted(self.alerted):   # it runs again, or it is no longer there (recreated, stopped)
            if key in running or key not in present:
                self.alerted.discard(key)
                if self.resolve:
                    self.resolve(key)
        for cid in [c for c in self.tries if c not in seen]:
            del self.tries[cid]
            self.wait.pop(cid, None)
        self.before = seen


def loop(watch, interval=INTERVAL_S):
    while True:
        time.sleep(interval)
        try:
            watch.check()
        except Exception as exc:   # never die: this thread is the only thing that frees a stuck container
            watch.log(f"unthrottle: {type(exc).__name__}: {exc}")
