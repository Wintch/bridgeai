#!/usr/bin/env python3
"""ops/lib/lane_lock.sh: a second run on the same lane waits (and says so) instead of colliding, and gives up after its wait."""
import os, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "lib", "lane_lock.sh")
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(name)


tmp = tempfile.mkdtemp()
env = dict(os.environ, XDG_RUNTIME_DIR=tmp)
run = lambda body: subprocess.Popen(["bash", "-c", f". {LIB}; {body}"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
holder = run("lane_lock t 5; sleep 2")
time.sleep(0.4)
t0 = time.time()
second = run("lane_lock t 10 && echo got")
out, err = second.communicate(timeout=20)
waited = time.time() - t0
holder.wait(timeout=20)
check("a second run on the same lane waits for the first, says so, then goes on", second.returncode == 0 and "got" in out and waited >= 1.2 and "waiting" in err and "free" in err,
      (second.returncode, out, err, round(waited, 2)))
other = run("lane_lock other 1 && echo got")
o2, _ = other.communicate(timeout=10)
check("another lane is not held up", other.returncode == 0 and "got" in o2)
holder = run("lane_lock t 5; sleep 3")
time.sleep(0.4)
late = run("lane_lock t 1 || echo gave-up rc=$?")
o3, e3 = late.communicate(timeout=20)
holder.wait(timeout=20)
check("a run that waits past its limit gives up with rc 75 and says so", "gave-up rc=75" in o3 and "gave up" in e3, (o3, e3))
# run_selftests.sh looks up the remembered pass BEFORE it waits for the lane: a tree that already passed answers at once while another
# battery holds the lane, and a caller that did wait looks again (the battery it waited for may have been this same tree's).
import shutil
sb = os.path.join(tmp, "repo"); os.makedirs(os.path.join(sb, "ops", "lib"))
for f in ("run_selftests.sh", "lib/lane_lock.sh", "lib/repo_cfg.sh"):
    shutil.copy(os.path.join(HERE, f), os.path.join(sb, "ops", f))
g = lambda *a: subprocess.run(["git", "-C", sb, "-c", "user.name=t", "-c", "user.email=t@t", *a], capture_output=True, text=True, check=True).stdout.strip()
g("init", "-q"); g("add", "-A"); g("commit", "-q", "-m", "sandbox")
key = subprocess.run(["bash", "-c", 'printf "%s %s %s" "$(git rev-parse "HEAD^{tree}")" "$(python3 --version 2>&1)" "$(node --version 2>/dev/null)" | sha256sum | cut -c1-24'],
                     cwd=sb, capture_output=True, text=True).stdout.strip()
pass_dir = os.path.join(sb, ".git", "selftest-pass"); os.makedirs(pass_dir)
envl = dict(os.environ, LANE_LOCK_DIR=tmp); envl.pop("SELFTEST_FORCE", None)
battery = lambda: subprocess.Popen(["bash", os.path.join(sb, "ops", "run_selftests.sh")], cwd=sb, env=envl, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
hold = lambda body: subprocess.Popen(["bash", "-c", f". {LIB}; lane_lock selftests 5; {body}"], env=envl)
open(os.path.join(pass_dir, key), "w").write("all 1 passed earlier")
holder = hold("sleep 7"); time.sleep(0.4); t0 = time.time()   # long enough that an answer under a loaded battery still shows it did not wait
o, e = battery().communicate(timeout=30); took = time.time() - t0
holder.wait(timeout=20)
check("a tree that already passed answers at once, without waiting for another battery's lane", "already passed" in o and took < 5 and "waiting" not in e,
      (o, e, round(took, 2)))
os.unlink(os.path.join(pass_dir, key))
holder = hold(f"sleep 1.5; echo 'all 1 passed by the battery waited for' > {os.path.join(pass_dir, key)}"); time.sleep(0.4)
p = battery(); o, e = p.communicate(timeout=30); holder.wait(timeout=20)
check("a caller that waited for the lane looks again and takes the pass of the battery it waited for (no second run)",
      p.returncode == 0 and "waiting" in e and "already passed: all 1 passed by the battery waited for" in o and "PASS " not in o, (o, e))
src = open(os.path.join(HERE, "run_selftests.sh")).read()
check("run_selftests.sh: the remembered pass is looked up before the lane lock and again right after it",
      src.index("pass_key_now; cached_pass") < src.index("lane_lock selftests") < src.rindex("pass_key_now; cached_pass"))
src = open(os.path.join(HERE, "run_selftests.sh")).read() + open(os.path.join(HERE, "pipeline.sh")).read()
check("the test battery and the pipeline's stages take their lanes", "lane_lock selftests" in src and "lane_lock deploy" in src and "lane_lock build" in src)
print("lane_lock_selftest: " + ("FAILED: " + ", ".join(fails) if fails else "all ok"))
sys.exit(1 if fails else 0)
