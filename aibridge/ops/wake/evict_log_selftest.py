#!/usr/bin/env python3
"""Offline test of the RAM guard's journal line (waker.py evict_one). No docker.

The line says how long the stopped stack was idle, when its person was last seen and for whom the memory was taken: what is needed to
judge evict_min_idle_seconds on a small host. It still starts with the text ops/telemetry.py counts evictions by.

Run from anywhere:  python3 -I ops/wake/evict_log_selftest.py
"""
import importlib.util, os, re, sys, tempfile, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("waker", os.path.join(HERE, "waker.py"))
w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
ok = True


def chk(cond, what, detail=""):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + what + ("" if cond or not detail else f"  got={detail!r}"), flush=True)


LOG = []
w.log = LOG.append
w.mem_available_mb = lambda: 321
w.NO_SLEEP = os.path.join(tempfile.mkdtemp(), "NO_SLEEP")
w.CFG = {"evict_min_idle_seconds": 120}


class S:
    always = warm_kept = False

    def __init__(self, name, idle, person):
        self.name, self.last_activity, self.person = name, time.time() - idle, person

    def web_up(self):
        return False

    def brain_up(self):
        return True

    def busy(self):
        return False

    def last_human(self):
        return None if self.person is None else time.time() - self.person

    def sleep_brain(self):
        pass

    def announce_sleep(self, **kw):
        pass


victim, asker = S("alpha", 200, 300), S("beta", 0, 0)
w.STACKS.clear(); w.STACKS.update({"alpha": victim, "beta": asker})
chk(w.evict_one(exclude=asker), "the idle stack is stopped")
line = LOG[-1]
chk(line.startswith("[alpha] evicted by the RAM guard (avail=321MB"), "the line telemetry counts keeps its start", line)
chk(re.search(r"idle (199|200|201) s, person (299|300|301) s ago, for beta\)", line), "idle time, the person's last use, for whom", line)
victim.person = None
chk(w.evict_one() and re.search(r"person never, critical memory\)", LOG[-1]), "no person seen; the watchdog's eviction", LOG[-1])

print("all ok" if ok else "FAILED")
sys.exit(0 if ok else 1)
