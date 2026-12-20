#!/usr/bin/env python3
"""The battery never reaches a Hermes installed on the machine that runs it: the real one installs tens of thousands of files into each
temporary HERMES_HOME (until /tmp has no inodes left) and `hermes cron pause|resume` changes that person's own jobs. Runs the part of
run_selftests.sh that builds the guard, with a fake "real" hermes first on PATH, and calls hermes the way a test would.
Run: python3 -I ops/selftest_hermes_stub_selftest.py"""
import atexit, os, re, shutil, subprocess, sys, tempfile

tmp = tempfile.mkdtemp(prefix="selftest-hermesstub-")
atexit.register(shutil.rmtree, tmp, True)
HERE = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(HERE, "run_selftests.sh"), encoding="utf-8").read()
m = re.search(r'^mkdir -p "\$work/realbin".*?^export PATH="\$work/realbin:\$PATH"$', src, re.M | re.S)
if not m:
    sys.exit("FAIL the guard block of run_selftests.sh was not found (mkdir realbin ... export PATH)")

real = os.path.join(tmp, "installed")
os.makedirs(real)
with open(os.path.join(real, "hermes"), "w") as f:
    f.write('#!/bin/sh\necho "$*" >> "%s/real-hermes-ran"\n' % tmp)
os.chmod(os.path.join(real, "hermes"), 0o755)
env = {"PATH": real + ":/usr/bin:/bin", "HOME": tmp}
script = f'work="{tmp}/work"; mkdir -p "$work"\n{m.group(0)}\nhermes config get model.default; echo "rc=$?"\nhermes cron pause job1; echo "rc=$?"\ncat "$work/realbin.log"'
r = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)

fails = []
if os.path.exists(os.path.join(tmp, "real-hermes-ran")):
    fails.append("the hermes installed on the machine was run")
if r.stdout.split() != ["rc=127", "rc=127"]:      # as on a machine without Hermes, and nothing logged as a forbidden call
    fails.append(f"want two 'rc=127' and an empty log, got {r.stdout!r} (stderr {r.stderr[-200:]!r})")
print("FAIL " + "; ".join(fails) if fails else "ok: a test in the battery reaches no installed hermes")
sys.exit(1 if fails else 0)
