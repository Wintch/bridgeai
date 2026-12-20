#!/usr/bin/env python3
"""ops/run_selftests.sh gives each test a temporary folder of its own and removes it when the test ends: what a test creates with
tempfile and never removes does not stay in /tmp. Runs the runner's own run_one() on a small command. Offline."""
import os, shutil, signal, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
src = open(os.path.join(HERE, "run_selftests.sh"), encoding="utf-8").read()
def function(name):
    start = src.index("\n" + name + "() {") + 1
    first = src[start:src.index("\n", start)]
    if "; }" in first:   # a one-line function
        return first + "\n"
    return src[start:src.index("\n}\n", start) + 3]


TRAP = next(line for line in src.split("\n") if line.startswith("trap "))
RUN_ONE = function("stop_tests") + function("open_dirs") + function("run_one")
top = tempfile.mkdtemp(prefix="selftest-")
work = os.path.join(top, "work")
os.makedirs(work)
leaky = os.path.join(top, "leaky.py")
with open(leaky, "w") as f:   # like most tests: makes a folder, leaves it, one of its subfolders without write permission
    f.write("import os, tempfile\nd = tempfile.mkdtemp(prefix='selftest-')\nos.makedirs(os.path.join(d, 'ro', 'x'))\n"
            "os.chmod(os.path.join(d, 'ro'), 0o500)\nprint(d)\n")
try:
    r = subprocess.run(["bash", "-c", RUN_ONE + '\nrun_one 7 "python3 -I $LEAKY"'], capture_output=True, text=True,
                       env={**os.environ, "work": work, "LEAKY": leaky, "TMPDIR": top}, timeout=60)
    assert r.returncode == 0, r.stderr[-300:]
    with open(os.path.join(work, "7.out")) as f:
        made = f.read().strip()
    with open(os.path.join(work, "7.rc")) as f:
        rc = f.read().split()[0]
    assert rc == "0", (rc, made)
    assert made.startswith(os.path.join(work, "")), f"the test's temporary folder is not inside the runner's: {made}"
    assert not os.path.exists(made), f"left behind: {made}"

    # interrupted: a kill of the runner reaches the running test before its stubs (the work folder) go away
    work2, pidfile = os.path.join(top, "work2"), os.path.join(top, "pid")
    os.makedirs(work2)
    slow = os.path.join(top, "slow.py")
    with open(slow, "w") as f:
        f.write("import os, time\nopen(os.environ['PIDFILE'] + '.n', 'w').write(str(os.getpid()))\n"
                "os.rename(os.environ['PIDFILE'] + '.n', os.environ['PIDFILE'])\ntime.sleep(60)\n")
    p = subprocess.Popen(["bash", "-c", RUN_ONE + TRAP + '\nrun_one 1 "python3 -I $SLOW" & wait'], start_new_session=True,
                         env={**os.environ, "work": work2, "SLOW": slow, "PIDFILE": pidfile, "TMPDIR": top})
    pid = None

    def alive():
        try:
            with open(f"/proc/{pid}/stat") as f:
                return f.read().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return False
    try:
        for _ in range(200):
            if os.path.exists(pidfile):
                pid = int(open(pidfile).read())
                break
            time.sleep(0.05)
        assert pid, "the slow test did not start"
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(timeout=20)
        for _ in range(100):
            if not alive():
                break
            time.sleep(0.05)
        assert not alive(), "the test outlived the interrupted runner"
        assert not os.path.exists(work2), "the work folder stayed after the interruption"
    finally:
        if pid and alive():
            os.kill(pid, signal.SIGKILL)
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
finally:
    for root, dirs, _ in os.walk(top):
        for d in dirs:
            p = os.path.join(root, d)
            if not os.path.islink(p):
                os.chmod(p, 0o700)
    shutil.rmtree(top, ignore_errors=True)
print("selftest_tmpdir_selftest: all ok")
