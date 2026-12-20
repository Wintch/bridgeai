#!/usr/bin/env python3
"""Offline checks for the bridge between the people's background queues and the isolated task worker (background_bridge.py,
ops/workers_task_cmd.py). The real pieces are used end to end: the bridge's ssh transport runs a FAKE `ssh` that starts the real forced command
(SSH_ORIGINAL_COMMAND, the prompt on stdin) over the real runner's spool, and the runner runs with a fake `docker`. Covered: a task goes out and its
result comes back to the right person, the worker sees only opaque ids and the prompt, fair sharing between people and the caps (4 each, 8 in all),
the worker down (no heartbeat, results already here still told), a crash between claim and submit repeated with the same id, a refused task, a task
the worker lost, a cancelled task forgotten, a notice that failed to send tried again, a broken person skipped, the strict grammar of the forced
command (no shell, bad ids, size limits, busy), and the ssh options. Run: python3 -I background_bridge_selftest.py"""
import importlib.machinery, importlib.util, json, os, stat, sys, tempfile, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
ES = json.load(open(os.path.join(HERE, "locales", "es", "background_bridge_selftest.data.json"), encoding="utf-8"))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "ops"))
sys.dont_write_bytecode = True
import background as bg            # noqa: E402
import background_bridge as br     # noqa: E402
import oneshot_runner as R         # noqa: E402
import workers_task_cmd as W       # noqa: E402

fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {str(detail)[:1500]}"))
    if not ok:
        fails.append(name)


tmp = tempfile.mkdtemp()
SPOOL = os.path.join(tmp, "spool")
DOCKER_LOG = os.path.join(tmp, "docker.log")
FAKE_DOCKER = os.path.join(tmp, "docker")
open(FAKE_DOCKER, "w").write('#!/usr/bin/env python3\nimport os, sys\nopen(os.environ["FAKE_LOG"], "a").write(sys.argv[-1] + "\\n")\n'
                             'p = sys.argv[-1]\nif p == "FAIL": sys.exit(3)\nprint("answer: " + p)\n')
os.chmod(FAKE_DOCKER, 0o755)
FAKE_SSH = os.path.join(tmp, "ssh")
SSH_LOG = os.path.join(tmp, "ssh.log")
open(FAKE_SSH, "w").write(f'''#!/usr/bin/env python3
import json, os, subprocess, sys
a = sys.argv[1:]
open({SSH_LOG!r}, "a").write(json.dumps(a) + "\\n")
env = dict(os.environ, SSH_ORIGINAL_COMMAND=a[-1], ONESHOT_SPOOL={SPOOL!r})
sys.exit(subprocess.run([sys.executable, {os.path.join(HERE, "ops", "workers_task_cmd.py")!r}], env=env).returncode)
''')
os.chmod(FAKE_SSH, 0o755)
os.environ.update(ONESHOT_DOCKER=FAKE_DOCKER, FAKE_LOG=DOCKER_LOG, ONESHOT_CONTAINER="guest-workers", ONESHOT_SPOOL=SPOOL)


def run_worker():
    R.run(SPOOL, 4, once=True, poll=0.05)


def person(name):
    d = os.path.join(tmp, "wd-" + name)
    os.makedirs(d, exist_ok=True)
    return {"stack": name, "workdir": d}


store = br.make_store(bg)
ssh = br.SshTransport("workers.test", user="bridge", key="/k/bridge", ssh=FAKE_SSH, known_hosts="/k/known")
told = []


def notify(p, g):
    told.append((p["stack"], g))
    return True


T = 1_800_000_000
alice, bob = person("alice"), person("bob")
bg.add(alice["workdir"], "summarise the history of tango", T, lang="es")
bg.add(alice["workdir"], "FAIL", T, lang="es")
bg.add(bob["workdir"], "compare three laptops", T, lang="en")

# ---- end to end
n = br.tick([alice, bob], store, ssh, notify, T + 1)
check("first tick: all three submitted, both people beat", n["submitted"] == 3 and n["beat"] == 2 and n["worker_down"] == 0, n)
check("heartbeat written for both", bg.alive(alice["workdir"], T + 2) and bg.alive(bob["workdir"], T + 2))
spool_files = sorted(os.listdir(os.path.join(SPOOL, "inbox")))
check("the worker holds three tasks under opaque ids", len(spool_files) == 3 and all(f.startswith("w") and len(f) == 22 for f in spool_files), spool_files)
raw = "".join(open(os.path.join(SPOOL, "inbox", f)).read() for f in spool_files)
check("the worker's files hold the prompt and nothing of the person (no name, no workdir, no stack)", "tango" in raw and "alice" not in raw and "bob" not in raw
      and "wd-" not in raw and "workdir" not in raw, raw[:300])
run_worker()
n = br.tick([alice, bob], store, ssh, notify, T + 30)
check("second tick: the three results are back", n["finished"] == 3 and n["lost"] == 0, n)
check("the worker forgot them (nothing left in done/)", os.listdir(os.path.join(SPOOL, "done")) == [])
ra = bg.read(alice["workdir"])["tasks"]
check("each result is in its own person's folder", bg.result_text(alice["workdir"], "b1").endswith("answer: summarise the history of tango\n")
      and bg.result_text(bob["workdir"], "b1").endswith("answer: compare three laptops\n") and "tango" not in bg.result_text(bob["workdir"], "b1"))
check("a failing task is a failed one, with its status", ra[1]["state"] == "failed" and ra[1]["status"] == "failed" and ra[0]["state"] == "done")
check("alice got ONE notice for both tasks (al_final), bob one for his, each in its language", [(s, g["ids"]) for s, g in told] == [("alice", ["b1", "b2"]), ("bob", ["b1"])]
      and ES["group_count"] in told[0][1]["text"] and "Done in the background" in told[1][1]["text"], told)
check("they are marked told: the next tick tells nothing", br.tick([alice, bob], store, ssh, notify, T + 60)["notices"] == 0 and len(told) == 2)
check("the prompt reached docker as ONE argument (no shell)", open(DOCKER_LOG).read().splitlines() == ["summarise the history of tango", "FAIL", "compare three laptops"]
      or sorted(open(DOCKER_LOG).read().splitlines()) == sorted(["summarise the history of tango", "FAIL", "compare three laptops"]))

# ---- the ssh call
calls = [json.loads(x) for x in open(SSH_LOG).read().splitlines()]
first = calls[0]
check("ssh options: no prompts, host key checked, our key only, the forced command last", "BatchMode=yes" in first and "StrictHostKeyChecking=yes" in first
      and "IdentitiesOnly=yes" in first and first[first.index("-i") + 1] == "/k/bridge" and "UserKnownHostsFile=/k/known" in first
      and first[-2] == "bridge@workers.test" and first[-1] == "ping", first)
check("the command words are only ping / submit / results / forget", {c[-1].split(" ")[0] for c in calls} <= {"ping", "submit", "results", "forget"}, {c[-1] for c in calls})

# ---- fairness and caps
people = [person(x) for x in ("p1", "p2", "p3")]
for p in people:
    for i in range(20):
        bg.add(p["workdir"], f"task {i} of {p['stack']}", T)
os.system(f"rm -rf {SPOOL}")
n = br.tick(people, store, ssh, notify, T)
per = {p["stack"]: len([t for t in bg.read(p["workdir"])["tasks"] if t["state"] == "sent"]) for p in people}
check("8 in all, shared 3/3/2 (never more than 4 each)", n["submitted"] == 8 and sorted(per.values()) == [2, 3, 3] and max(per.values()) <= 4, (n, per))
n = br.tick(people, store, ssh, notify, T + 1)
check("a second tick adds nothing while the 8 are in flight", n["submitted"] == 0 and len(os.listdir(os.path.join(SPOOL, "inbox"))) == 8, n)
run_worker()
n = br.tick(people, store, ssh, notify, T + 2)
check("when they finish, the next 8 go out (the same sharing) and the 8 are told as results", n["finished"] == 8 and n["submitted"] == 8, n)
one = person("one")
for i in range(30):
    bg.add(one["workdir"], f"alone {i}", T)
os.system(f"rm -rf {SPOOL}")
check("one person alone: 4 in flight at most", br.tick([one], store, ssh, notify, T)["submitted"] == 4)

# ---- the worker is down
class Down:
    def ping(self):
        raise br.TransportError("down")


d1 = person("down1")
bg.add(d1["workdir"], "x", T)
told.clear()
n = br.tick([d1], store, Down(), notify, T + 5)
check("worker down: nothing sent, no heartbeat, the queue untouched", n["worker_down"] == 1 and n["beat"] == 0 and n["submitted"] == 0
      and bg.read(d1["workdir"])["tasks"][0]["state"] == "queued" and not bg.alive(d1["workdir"], T + 6))
d2 = person("down2")
bg.add(d2["workdir"], "y", T)
bg.claim(d2["workdir"], "b1", "w" + "11" * 8, T)
bg.finish(d2["workdir"], "b1", "ok", 1, "already there", T + 1)
n = br.tick([d2], store, Down(), notify, T + 5)
check("worker down: a result already here is still told", n["notices"] == 1 and told and told[-1][1]["ids"] == ["b1"], (n, told))
bg.beat(d1["workdir"], T)
check("a stale heartbeat (11 min) = not alive, so `gateway background add` refuses to promise", not bg.alive(d1["workdir"], T + 11 * 60))

# ---- a crash between claim and submit: the same id is sent again and the worker holds one copy
class Flaky:
    def __init__(self, real):
        self.real, self.fail_submit, self.log = real, True, []

    def ping(self):
        return self.real.ping()

    def submit(self, remote, prompt, timeout):
        self.log.append(remote)
        if self.fail_submit:
            raise br.TransportError("ssh dropped")
        return self.real.submit(remote, prompt, timeout)

    def results(self, r):
        return self.real.results(r)

    def forget(self, r):
        return self.real.forget(r)


os.system(f"rm -rf {SPOOL}")
c = person("crash")
bg.add(c["workdir"], "only once", T)
fl = Flaky(ssh)
n = br.tick([c], store, fl, notify, T)
t = bg.read(c["workdir"])["tasks"][0]
check("the submit dropped: the task is `sent` but not `submitted`, the worker has nothing", t["state"] == "sent" and not t["submitted"] and n["worker_down"] == 1
      and not os.path.exists(os.path.join(SPOOL, "inbox")) or os.listdir(os.path.join(SPOOL, "inbox")) == [], (t, n))
fl.fail_submit = False
n = br.tick([c], store, fl, notify, T + 60)
check("next tick sends the SAME id; one copy at the worker", fl.log[0] == fl.log[1] == t["remote"] and os.listdir(os.path.join(SPOOL, "inbox")) == [t["remote"] + ".json"]
      and bg.read(c["workdir"])["tasks"][0]["submitted"], (fl.log, os.listdir(os.path.join(SPOOL, "inbox"))))
n = br.tick([c], store, fl, notify, T + 120)
check("and a third tick does not send it again", len(fl.log) == 2 and n["submitted"] == 0)
run_worker()
br.tick([c], store, fl, notify, T + 180)
check("it finishes once", bg.read(c["workdir"])["tasks"][0]["state"] == "done")

# ---- refused by the worker
class Refuser(Flaky):
    def submit(self, remote, prompt, timeout):
        return "refused: prompt too long"


r = person("refused")
bg.add(r["workdir"], "no", T, lang="es")
told.clear()
br.tick([r], store, Refuser(ssh), notify, T)
t = bg.read(r["workdir"])["tasks"][0]
check("a refused task is failed (status refused) and told with its reason in words", t["state"] == "failed" and t["status"] == "refused" and told and ES["why_refused"] in told[-1][1]["text"], (t, told))

# ---- lost
class Amnesia(Flaky):
    def results(self, remotes):
        return {x: {"state": "unknown"} for x in remotes}


l = person("lost")
bg.add(l["workdir"], "gets lost", T, lang="es")
am = Amnesia(ssh)
am.fail_submit = False
br.tick([l], store, am, notify, T)
check("unknown to the worker for a short while: still waiting", br.tick([l], store, am, notify, T + 60)["lost"] == 0 and bg.read(l["workdir"])["tasks"][0]["state"] == "sent")
told.clear()
n = br.tick([l], store, am, notify, T + 700)
t = bg.read(l["workdir"])["tasks"][0]
check("unknown for 10 minutes: lost, told", n["lost"] == 1 and t["state"] == "failed" and t["status"] == "lost" and told and ES["why_lost"] in told[-1][1]["text"], (n, t))

# ---- cancel of a sent task: the worker forgets it, no result is taken
os.system(f"rm -rf {SPOOL}")
x = person("cancel")
bg.add(x["workdir"], "cancel me", T)
br.tick([x], store, ssh, notify, T)
remote = bg.read(x["workdir"])["tasks"][0]["remote"]
bg.cancel(x["workdir"], "b1", T + 1)
n = br.tick([x], store, ssh, notify, T + 2)
check("cancel: the bridge tells the worker to forget it and clears `drop`", not os.path.exists(os.path.join(SPOOL, "inbox", remote + ".json")) and bg.view(x["workdir"])["drop"] == [], n)

# ---- a notice that could not be sent is tried again; nothing is lost
y = person("retry")
bg.add(y["workdir"], "tell me", T)
bg.claim(y["workdir"], "b1", "w" + "22" * 8, T)
bg.finish(y["workdir"], "b1", "ok", 1, "ready", T + 1)
n = br.tick([y], store, ssh, lambda p, g: False, T + 2)
check("notify said no: not marked, tried again", n["notices"] == 0 and len(bg.notices(y["workdir"], T + 3)) == 1)
n = br.tick([y], store, ssh, notify, T + 62)
check("and then it goes", n["notices"] == 1 and bg.notices(y["workdir"], T + 63) == [])

# ---- a broken person does not stop the others
bad, good = person("bad"), person("good")
os.makedirs(os.path.join(bad["workdir"], "background"))
open(os.path.join(bad["workdir"], "background", "queue.json"), "w").write("{broken")
bg.add(good["workdir"], "still going", T)
os.system(f"rm -rf {SPOOL}")
n = br.tick([bad, good], store, ssh, notify, T)
check("a person whose queue cannot be read is skipped; the other is served", n["skipped"] == 1 and n["submitted"] == 1 and open(os.path.join(bad["workdir"], "background", "queue.json")).read() == "{broken" and not bg.alive(bad["workdir"], T + 1), n)

# ---- review round: one person's files can fail ANY way and the others still go (the person's bot owns those files)
def flaky_store(fail_for, ops=("claim", "submitted", "finish", "dropped", "beat")):
    def st(wd, op, **a):
        if op in ops and wd == fail_for:
            raise OSError("not a folder: " + wd)
        return store(wd, op, **a)
    return st


for op in ("claim", "submitted", "finish", "dropped"):
    os.system(f"rm -rf {SPOOL}")
    pa, pb = person("iso-a-" + op), person("iso-b-" + op)
    for pp in (pa, pb):
        bg.add(pp["workdir"], "task of " + pp["stack"], T)
    if op != "claim":                       # the failing step needs something to act on: a sent task, a result, a cancelled one
        br.tick([pa, pb], store, ssh, notify, T)
        if op == "finish":
            run_worker()
        if op == "dropped":
            bg.cancel(pa["workdir"], "b1", T + 1)
        if op == "submitted":
            bg.add(pa["workdir"], "another", T + 2)
    told.clear()
    n = br.tick([pa, pb], flaky_store(pa["workdir"], (op,)), ssh, notify, T + 5)
    ok = n["skipped"] >= 1
    if op == "claim":
        ok = ok and bg.read(pb["workdir"])["tasks"][0]["state"] == "sent"
    if op == "finish":
        ok = ok and bg.read(pb["workdir"])["tasks"][0]["state"] == "done" and any(s == "iso-b-finish" for s, _ in told)
    check(f"a person whose `{op}` fails is skipped; the other person is still carried and told", ok, (n, told))
os.system(f"rm -rf {SPOOL}")
pa, pb = person("raise-a"), person("raise-b")
for pp in (pa, pb):
    bg.add(pp["workdir"], "t", T)
n = br.tick([pa, pb], flaky_store(pa["workdir"], ("beat",)), ssh, notify, T)
check("a person whose heartbeat fails is not carried either (their files are broken), the other is", n["skipped"] == 1 and n["submitted"] == 1
      and bg.read(pa["workdir"])["tasks"][0]["state"] == "queued" and bg.read(pb["workdir"])["tasks"][0]["state"] == "sent", n)
lone = person("lone")
bg.add(lone["workdir"], "x", T)
bg.add(lone["workdir"], "good", T)
q = json.load(open(os.path.join(lone["workdir"], "background", "queue.json")))
q["tasks"][0]["prompt"] = "\ud800"                   # valid JSON, not encodable as UTF-8
open(os.path.join(lone["workdir"], "background", "queue.json"), "w").write(json.dumps(q))
good2 = person("good2")
bg.add(good2["workdir"], "y", T)
os.system(f"rm -rf {SPOOL}")
n = br.tick([lone, good2], store, ssh, notify, T)
check("a hand-edited task with a lone surrogate is dropped as junk: the person's good task and the other person are served", n["skipped"] == 0
      and [t["prompt"] for t in bg.read(lone["workdir"])["tasks"]] == ["good"] and bg.read(lone["workdir"])["tasks"][0]["state"] == "sent"
      and bg.read(good2["workdir"])["tasks"][0]["state"] == "sent", n)
check("and the ssh transport itself refuses text that is not UTF-8 instead of crashing", ssh.submit("w" + "12" * 8, "\ud800", 60).startswith("refused"))
# a folder swapped for a link (res/) and a lock held by the bot do not stop the tick either
sw = person("swapped")
bg.add(sw["workdir"], "z", T)
bg.claim(sw["workdir"], "b1", "w" + "77" * 8, T)
shutil_rm = os.path.join(sw["workdir"], "background", "res")
os.rmdir(shutil_rm)
os.symlink(tmp, shutil_rm)
ok_p = person("okp")
bg.add(ok_p["workdir"], "w", T)
os.system(f"rm -rf {SPOOL}")
n = br.tick([sw, ok_p], store, ssh, notify, T)
check("a `res` folder swapped for a link: that person is skipped, the tick goes on", n["skipped"] >= 1 and bg.read(ok_p["workdir"])["tasks"][0]["state"] == "sent", n)
bg.LOCK_WAIT_S = 0.3
hold = person("locked")
bg.add(hold["workdir"], "q", T)
import subprocess
holder = subprocess.Popen([sys.executable, "-c", "import fcntl,os,sys,time;fd=os.open(sys.argv[1],os.O_RDWR);fcntl.lockf(fd,fcntl.LOCK_EX);print('held',flush=True);time.sleep(30)",
                           os.path.join(hold["workdir"], "background", ".lock")], stdout=subprocess.PIPE, text=True)
holder.stdout.readline()                                        # the bot's process holds the lock
t0 = time.time()
ok_q = person("okq")
bg.add(ok_q["workdir"], "w", T)
os.system(f"rm -rf {SPOOL}")
n = br.tick([hold, ok_q], store, ssh, notify, T)
holder.kill()
holder.wait()
check("a lock the bot holds does not hang the tick: that person times out, the other is served", time.time() - t0 < 10 and n["skipped"] >= 1
      and bg.read(ok_q["workdir"])["tasks"][0]["state"] == "sent", n)
bg.LOCK_WAIT_S = 5

# ---- the bridge's own cap: what the person's file says is not trusted
os.system(f"rm -rf {SPOOL}")
flood = person("flood")
q = {"v": 1, "next": 1000, "day": "2027-01-01", "today": 0, "tasks": [{"id": f"b{i}", "state": "queued", "prompt": "p", "title": "t", "created": T, "timeout": 600}
                                                                  for i in range(1, 700)]}
os.makedirs(os.path.join(flood["workdir"], "background"), exist_ok=True)
open(os.path.join(flood["workdir"], "background", "queue.json"), "w").write(json.dumps(q))
memo = {}
sent_total = 0
for i in range(200):                                            # many ticks, the worker finishing everything each time
    n = br.tick([flood], store, ssh, notify, T + i * 60, memo=memo)
    sent_total += n["submitted"]
    run_worker()
check("a hand-written queue of 700 is carried only up to the bridge's own daily cap (600)", sent_total == br.DAY_BACKSTOP and memo["carried"]["flood"] == br.DAY_BACKSTOP, (sent_total, memo))

# ---- fairness: a freed slot goes to the person with the fewest in flight, not always to the first in the list
os.system(f"rm -rf {SPOOL}")
fa, fb, fc = person("fa"), person("fb"), person("fc")
for pp in (fa, fb):
    for i in range(10):
        bg.add(pp["workdir"], f"t{i}", T)
br.tick([fa, fb, fc], store, ssh, notify, T)
inf = lambda pp: len([t for t in bg.read(pp["workdir"])["tasks"] if t["state"] == "sent"])
check("two people with backlogs hold the 8 slots (4 and 4)", (inf(fa), inf(fb)) == (4, 4))
bg.add(fc["workdir"], "late arrival", T + 1)
for stack in (fa, fb):                                          # one task of each finishes, freeing two slots
    first = next(t for t in bg.read(stack["workdir"])["tasks"] if t["state"] == "sent")
    run_worker()
    break
br.tick([fa, fb, fc], store, ssh, notify, T + 2)
br.tick([fa, fb, fc], store, ssh, notify, T + 3)
check("the third person, arriving later, gets a slot as soon as the runner frees some (fewest in flight first)", inf(fc) == 1, (inf(fa), inf(fb), inf(fc)))

# ---- an outage of the worker is not task age
class Held:
    """The worker answers, holds the task as `running`, never finishes it (a stuck runner)."""
    def ping(self): return True
    def submit(self, remote, prompt, timeout): return "ok"
    def results(self, remotes): return {x: {"state": "running"} for x in remotes}
    def forget(self, remotes): pass


class Out(Held):
    def ping(self): raise br.TransportError("down")


og = person("outage")
bg.add(og["workdir"], "larga", T)
memo = {}
br.tick([og], store, Held(), notify, T, memo=memo)
for i in range(1, 4):
    br.tick([og], store, Held(), notify, T + 60 * i, memo=memo)
k = 5
while k < 180:                                                  # the worker VM is out of reach for 3 hours; the ticks keep coming
    br.tick([og], store, Out(), notify, T + 60 * k, memo=memo)
    k += 1
back = T + 60 * 180
n = br.tick([og], store, Held(), notify, back, memo=memo)
check("after an outage a task the worker still holds is NOT declared lost on the first tick back", n["lost"] == 0 and bg.read(og["workdir"])["tasks"][0]["state"] == "sent", n)
lost = 0
for i in range(1, br.LOST_MAX_S // 60 + 10):
    lost += br.tick([og], store, Held(), notify, back + 60 * i, memo=memo)["lost"]
check("and a task really stuck is lost once the grace (2 h 10 after the outage) is over", lost == 1 and bg.read(og["workdir"])["tasks"][0]["status"] == "lost", lost)
og2 = person("outage2")
bg.add(og2["workdir"], "larga", T)
br.tick([og2], store, Held(), notify, T)
n = br.tick([og2], store, Held(), notify, T + br.LOST_MAX_S + 60)
check("without any outage a stuck task is lost after LOST_MAX_S as before", n["lost"] == 1, n)

# ---- cancel of a task the runner already started: `drop` stays until the worker lets go of it
os.system(f"rm -rf {SPOOL}")
rc_ = person("cancelrun")
bg.add(rc_["workdir"], "ya corre", T)
br.tick([rc_], store, ssh, notify, T)
rem = bg.read(rc_["workdir"])["tasks"][0]["remote"]
os.rename(os.path.join(R.folders(SPOOL)["inbox"], rem + ".json"), os.path.join(R.folders(SPOOL)["running"], rem + ".json"))    # the runner took it
bg.cancel(rc_["workdir"], "b1", T + 1)
br.tick([rc_], store, ssh, notify, T + 2)
check("a cancelled task that is running stays in `drop` (the worker cannot forget it yet)", bg.view(rc_["workdir"])["drop"] == [rem])
os.rename(os.path.join(R.folders(SPOOL)["running"], rem + ".json"), os.path.join(R.folders(SPOOL)["done"], rem + ".json"))        # it finished
open(os.path.join(R.folders(SPOOL)["done"], rem + ".json"), "w").write(json.dumps({"status": "ok", "secs": 1, "output": "late"}))
br.tick([rc_], store, ssh, notify, T + 3)
check("when it has finished the next tick forgets its result and clears `drop`", bg.view(rc_["workdir"])["drop"] == [] and os.listdir(R.folders(SPOOL)["done"]) == [])
old = os.path.join(R.folders(SPOOL)["done"], "w" + "55" * 8 + ".json")
open(old, "w").write("{}")
os.utime(old, (T - 5 * 86400, T - 5 * 86400))
W._sweep(SPOOL, T)
check("the worker sweeps a finished result nobody fetched for 3 days", not os.path.exists(old))
open(old, "w").write("{}")
os.utime(old, (T - 3600, T - 3600))
W._sweep(SPOOL, T)
check("and keeps a recent one", os.path.exists(old))

# ---- the forced command's grammar (no shell, strict ids, limits)
rid = "w" + "ab" * 8
os.system(f"rm -rf {SPOOL}")
H = lambda cmd, data=b"": W.handle(cmd, data, SPOOL)
check("bad commands exit 2", all(H(c)[0] == 2 for c in ("", "ls", "ping extra", "ping; id", "submit", f"submit {rid}", f"submit {rid} abc", f"submit {rid.upper()} 60", "submit w123 60",
      f"submit {rid} 60 extra", "results", f"results {rid};id", "results abc", "results w123", "results W" + "ab" * 8, "forget", "forget ../x", "forget abc123", "forget w" + "AB" * 8, "results " + " ".join([rid] * 17), f"results  {rid}", "$(id)", "ping\nid")), [H(c) for c in ("", "ls")])
check("ping counts", H("ping") == (0, {"inbox": 0, "running": 0, "done": 0, "ok": True}))
check("submit: ok; again: existing", H(f"submit {rid} 60", b"hola") == (0, {"ok": True}) and H(f"submit {rid} 60", b"hola") == (0, {"ok": True, "existing": True}))
check("submit: the runner's rules come back as refused (timeout out of range)", H("submit w" + "cd" * 8 + " 99999", b"x")[1].get("refused", "").startswith("timeout"))
check("submit: empty, too long, not UTF-8", [H("submit w" + f"{i}{i}" * 8 + " 60", d)[1].get("refused") for i, d in ((1, b"  "), (2, b"x" * 40000), (3, b"\xff\xfe"))] == ["empty prompt", "prompt too long", "prompt is not UTF-8"])
check("results: waiting, then done after the runner, unknown for a stranger", H(f"results {rid}")[1]["results"][rid] == {"state": "waiting"} and H("results w" + "ee" * 8)[1]["results"]["w" + "ee" * 8] == {"state": "unknown"})
run_worker()
d = H(f"results {rid}")[1]["results"][rid]
check("done carries status, seconds and output", d["state"] == "done" and d["status"] == "ok" and d["output"] == "answer: hola" and isinstance(d["secs"], (int, float)), d)
check("forget removes it", H(f"forget {rid}") == (0, {"forgot": 1}) and H(f"results {rid}")[1]["results"][rid]["state"] == "unknown")
f = R.folders(SPOOL)
open(os.path.join(f["running"], "w" + "99" * 8 + ".json"), "w").write("{}")
check("a running task is never forgotten", H("forget w" + "99" * 8) == (0, {"forgot": 0}) and os.path.exists(os.path.join(f["running"], "w" + "99" * 8 + ".json")) and H("results w" + "99" * 8)[1]["results"]["w" + "99" * 8]["state"] == "running")
for i in range(100):
    open(os.path.join(f["inbox"], f"w{i:016x}.json"), "w").write("{}")
check("100 waiting: the 101st is told busy", H("submit w" + "fa" * 8 + " 60", b"x") == (0, {"ok": False, "busy": True}))
src = open(os.path.join(HERE, "ops", "workers_task_cmd.py")).read()
check("the forced command never starts a process or a shell", all(w not in src.split('"""', 2)[2] for w in ("subprocess", "os.system", "os.popen", "shell=True", "eval(", "exec(")))

# ---- SshTransport errors are TransportError, never a crash
for what, kw in (("no ssh binary", {"ssh": "/nonexistent/ssh"}), ("ssh that prints nothing", {"ssh": "/bin/true"})):
    try:
        br.SshTransport("h", **kw).ping()
        ok = False
    except br.TransportError:
        ok = True
    check(f"{what}: TransportError", ok)
try:
    br.SshTransport("h", ssh="/bin/sleep", timeout=0.2)._run("ping")
    ok = False
except br.TransportError:
    ok = True
check("ssh timeout -> TransportError", ok)

print("\n".join(fails) or "background_bridge_selftest: all ok")
sys.exit(1 if fails else 0)
