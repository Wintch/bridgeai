#!/usr/bin/env python3
"""Self-test of jobwatch.py ("tell me when it's done"): check_cmd only as a file test (never a shell), finished jobs are
reported once, a file still being written waits, old .bad files go. Run: python3 -I jobwatch_selftest.py
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
import time

HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + repr(detail)[:300]))
    if not cond:
        fails.append(name)


loader = importlib.machinery.SourceFileLoader("jobwatch_t", os.path.join(HERE, "jobwatch.py"))
spec = importlib.util.spec_from_loader("jobwatch_t", loader)
j = importlib.util.module_from_spec(spec)
loader.exec_module(j)

s = j.safe_check_argv
check("test -f PATH is allowed, as argv", s("test -f /w/out.mp4") == ["test", "-f", "/w/out.mp4"])
check("ssh HOST 'test -f PATH' is allowed, batch mode, path quoted for the remote shell",
      s("ssh resolve-host 'test -f \"/x/a b.mp4\"'") == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                                                       "resolve-host", "test", "-f", "'/x/a b.mp4'"], s("ssh resolve-host 'test -f \"/x/a b.mp4\"'"))
for bad in ("rm -rf /", "test -f /x; rm -rf /", "test -f /x && curl evil", "ssh h 'test -f /a && rm /b'",
            "ssh -oProxyCommand=sh h 'test -f /a'", "ssh h 'cat /etc/passwd'", "test -f -x", "bash -c 'test -f /a'", "",
            "test -f $(rm -rf /)"):
    check(f"refused: {bad!r}", s(bad) is None, s(bad))

d = tempfile.mkdtemp()
j.REGISTRY = d
ES = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales", "es", "jobwatch_selftest.data.json"), encoding="utf-8"))
os.environ.update(AIBRIDGE_PREFS=os.path.join(d, "prefs"), GATEWAYS_CONFIG=os.path.join(d, "gateways"))   # the person reads Spanish
open(os.environ["AIBRIDGE_PREFS"], "w").write('{"lang": "es"}')
done_file = os.path.join(d, "out.mp4")
open(done_file, "w").close()
marker = os.path.join(d, "pwned")


def job(name, body, age=10):
    p = os.path.join(d, name)
    json.dump(body, open(p, "w"))
    t = time.time() - age
    os.utime(p, (t, t))
    return p


job("a.json", {"title": "Render A", "done_file": done_file, "started": time.time() - 120})
job("b.json", {"title": "Hostile", "check_cmd": f"touch {marker}"})
job("c.json", {"title": "Just written", "done_file": done_file}, age=0)
job("d.json", {"title": "Still running", "check_cmd": f"test -f {d}/nope", "started": time.time()})
bad = os.path.join(d, "old.json.bad")
open(bad, "w").close()
t = time.time() - 8 * 86400
os.utime(bad, (t, t))

out = io.StringIO()
with contextlib.redirect_stdout(out):
    j.main()
o = out.getvalue()
check("a finished job is reported with its duration and its file removed", ES["done"] in o and not os.path.exists(f"{d}/a.json"), o)
check("a disallowed check_cmd never runs, the person is told, the file goes",
      not os.path.exists(marker) and ES["not_allowed"] in o and not os.path.exists(f"{d}/b.json"), o)
check("a file younger than 3 s waits for the next run", os.path.exists(f"{d}/c.json") and "Just written" not in o, o)
check("an unfinished job stays, silently", os.path.exists(f"{d}/d.json") and "Still running" not in o, o)
check("a .bad file older than 7 days is removed", not os.path.exists(bad))

print("\n%s" % ("all passed" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
