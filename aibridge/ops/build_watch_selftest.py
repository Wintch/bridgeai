#!/usr/bin/env python3
"""Offline test of ops/build_watch.py: the Docker host's push, the door's receive (only known fields of the right shape), the judgement
on the always-on machine with the clock moving on, the ops-bot alerts and resolves, the done stamp, after_batch's BUILD_ALERTS=watch,
and the units (never wake a host; not installed on the Docker host by deploy_ops.sh).

Run from anywhere:  python3 -I ops/build_watch_selftest.py
"""
import configparser, datetime, importlib.util, json, os, shutil, subprocess, sys, tempfile, types

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="build-watch-selftest-")
os.environ["BUILD_WATCH_STATE"] = os.path.join(TMP, "state")
os.environ["BUILD_WATCH_ENV"] = os.path.join(TMP, "none.env")
for _k in ("BUILDS_ZBX_SERVER", "BUILDS_ZBX_PORT", "BUILDS_ZBX_HOST", "ZBX_SERVER", "ZBX_PORT", "ZBX_SENDER", "ZBX_SENDER_ARGS"):
    os.environ.pop(_k, None)     # a developer's Zabbix settings must never make this test push
spec = importlib.util.spec_from_file_location("build_watch", os.path.join(HERE, "build_watch.py"))
bw = importlib.util.module_from_spec(spec); spec.loader.exec_module(bw)
ab = bw.ab
fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


NOW = 1_800_000_000
H, D = 3600, 86400
iso = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
ZERO = "0001-01-01T00:00:00Z"


def stack(n, img, rev, built, running=False, pending_s=None, canary=False, **extra):
    return "BUILD " + json.dumps({"kind": "stack", "n": n, "img": img, "latest": "aaaaaaaaaaaa", "rev": rev, "built": iso(built), "since": iso(built),
                                  "running": running, "started": iso(NOW - 2 * D) if running else ZERO, "pending_s": pending_s, "canary": canary,
                                  "update_failed": False, **extra})


LINES = ["BUILDLATEST " + json.dumps({"img": "aaaaaaaaaaaa", "rev": "new1234"}),
         stack("fresh", "aaaaaaaaaaaa", "new1234", NOW - 2 * D),
         stack("old", "aaaaaaaaaaaa", "new1234", NOW - 9 * D),
         stack("busy", "bbbbbbbbbbbb", "old5678", NOW - 3 * D, running=True, pending_s=30 * H),
         stack("late", "bbbbbbbbbbbb", "old5678", NOW - 3 * D, running=False, pending_s=8 * H),
         stack("pinned", "cccccccccccc", "test999", NOW - D, running=True, canary=True)]

# ---- the host side: snapshot and push
seen = []
def fake_run(cmd, **k):
    seen.append((cmd, k))
    if cmd[0] == "ssh":
        return types.SimpleNamespace(returncode=fake_run.rc, stdout="ok 5 row(s)" if fake_run.rc == 0 else "", stderr="refused: x" if fake_run.rc else "")
    return types.SimpleNamespace(returncode=0, stdout="CHECK x ok y\n" + "\n".join(LINES) + "\nnoise\n", stderr="")
fake_run.rc = 0
snap = bw.snapshot(run=fake_run, cwd=TMP, now=NOW)
check("snapshot: runs the very collector after_batch.py runs on the Docker host, with this python, from ~/aibridge (here a temp dir)",
      (seen[0][1]["input"] == ab.STACK_BUILDS_PY, seen[0][0][1:], seen[0][1]["cwd"]), (True, ["-I", "-"], TMP))
check("snapshot: only BUILD lines travel, with the time taken", (snap["v"], snap["at"], len(snap["lines"]), all(l.startswith("BUILD") for l in snap["lines"])),
      (1, NOW, 6, True))
bw.snapshot(places=True, run=fake_run, now=NOW)
check("snapshot --places: the place collector, run where it is", (seen[1][1]["input"] == ab.PLACE_BUILDS_PY, seen[1][1]["cwd"]), (True, None))
seen.clear()
check("push without BUILD_WATCH_PUSH: nothing sent, no failure", (bw.push({}, run=fake_run, snap=snap), seen), (0, []))
DOOR_KEY = os.path.join(TMP, "door"); open(DOOR_KEY, "w").close()
rc = bw.push({"BUILD_WATCH_PUSH": "u@always-on", "BUILD_WATCH_KEY": DOOR_KEY}, run=fake_run, snap=snap)
cmd, k = seen[0]
check("push: one ssh through the door with its key only, verb 'builds docker_host', the payload on stdin",
      (rc, cmd[-2:], "IdentitiesOnly=yes" in cmd, cmd[cmd.index("-i") + 1] == DOOR_KEY, json.loads(k["input"]) == snap), (0, ["u@always-on", "builds docker_host"], True, True, True))
bw.push({"BUILD_WATCH_PUSH": "u@always-on"}, places=True, run=fake_run, snap=snap)
check("push --places: verb 'builds gpu', no -i when no key is set", (seen[1][0][-1], "-i" in seen[1][0]), ("builds gpu", False))
fake_run.rc = 255
check("push: the always-on machine does not answer -> 0 (the next tick sends again; no failure alert)", bw.push({"BUILD_WATCH_PUSH": "u@h"}, run=fake_run, snap=snap), 0)
def refused_run(cmd, **k):
    return types.SimpleNamespace(returncode=255, stdout="", stderr="aibridge@h: Permission denied (publickey).")
check("push: ssh 255 because the key is refused -> 1 (no tick fixes it: the unit fails, the operator is told)",
      bw.push({"BUILD_WATCH_PUSH": "u@h"}, run=refused_run, snap=snap), 1)
fake_run.rc = 0; seen.clear()
check("push: a key file that does not exist -> 1, no ssh", (bw.push({"BUILD_WATCH_PUSH": "u@h", "BUILD_WATCH_KEY": os.path.join(TMP, "nokey")},
      run=fake_run, snap=snap), seen), (1, []))
check("push: a target that is not user@host (an ssh option) -> 1, no ssh", (bw.push({"BUILD_WATCH_PUSH": "-oProxyCommand=x"}, run=fake_run, snap=snap), seen),
      (1, []))
check("push: a failed collector sends nothing (the rows kept there stay), no failure", (bw.push({"BUILD_WATCH_PUSH": "u@h"}, run=fake_run,
      snap=dict(snap, rc=1)), seen), (0, []))
check("push: no stack row at all (docker not answering) sends nothing", (bw.push({"BUILD_WATCH_PUSH": "u@h"}, run=fake_run,
      snap=dict(snap, lines=snap["lines"][:1])), seen), (0, []))
check("push --places: no place is a real answer and is sent", (bw.push({"BUILD_WATCH_PUSH": "u@h"}, places=True, run=fake_run,
      snap=dict(snap, lines=[])), len(seen)), (0, 1))
seen.clear()
fake_run.rc = 2
check("push: the door refuses -> 1 (the unit fails, the operator is told)", bw.push({"BUILD_WATCH_PUSH": "u@h"}, run=fake_run, snap=snap), 1)

# ---- the door: receive
payload = json.dumps(snap)
check("receive: an unknown label is refused", bw.receive("elsewhere", payload, now=NOW)[0], 2)
check("receive: more than MAX_IN bytes is refused", bw.receive("docker_host", "x" * (bw.MAX_IN + 1), now=NOW)[0], 2)
check("receive: not JSON is refused", bw.receive("docker_host", "rm -rf /", now=NOW)[0], 2)
check("receive: JSON of another shape is refused", bw.receive("docker_host", json.dumps({"v": 1, "at": "x", "lines": []}), now=NOW)[0], 2)
check("receive: a time that is not a positive int is refused", [bw.receive("docker_host", json.dumps({"v": 1, "at": a, "lines": []}), now=NOW)[0]
      for a in (True, 0, -5)], [2, 2, 2])
check("receive: nothing kept after refusals", os.path.exists(os.path.join(bw.SNAP_DIR, "docker_host.json")), False)
evil = dict(snap, at=NOW + 99 * D, lines=snap["lines"] + [
    "BUILD " + json.dumps({"kind": "stack", "n": "../etc", "img": "aaaaaaaaaaaa"}),
    "BUILD " + json.dumps({"kind": "place", "n": "desk", "img": "aaaaaaaaaaaa"}),
    "BUILD " + json.dumps({"kind": "stack", "n": "odd", "img": "$(reboot)", "rev": "a b", "running": "yes", "pending_s": -5, "secret": "k", "built": "x"}),
    "BUILD 5", "BUILD " + json.dumps({"kind": "stack", "n": "num", "built": 5}), "BUILDLATEST []"])
rc, msg = bw.receive("docker_host", json.dumps(evil), now=NOW)
kept = json.load(open(os.path.join(bw.SNAP_DIR, "docker_host.json")))
odd = [r for r in kept["rows"] if r["n"] == "odd"][0]
check("receive: a bad name, a row of the other kind and lines that are not rows are dropped (no crash); a future time is capped at now", (rc, msg, len(kept["rows"]), kept["taken"]),
      (0, "ok 6 row(s), 5 dropped", 6, NOW))
check("receive: fields of the wrong shape are blanked, unknown ones gone", (odd["img"], odd["rev"], odd["running"], odd["pending_s"], odd["built"], "secret" in odd),
      (None, None, False, None, None, False))
check("receive: the file is the operator's only (0600)", oct(os.stat(os.path.join(bw.SNAP_DIR, "docker_host.json")).st_mode & 0o777), "0o600")
check("receive: the gpu label takes place rows only", bw.receive("gpu", payload, now=NOW), (0, "ok 0 row(s), 5 dropped"))
os.remove(os.path.join(bw.SNAP_DIR, "gpu.json"))
rc, msg = bw.receive("docker_host", payload, now=NOW)
check("receive: a clean payload keeps every row and the newest build", (rc, msg, json.load(open(os.path.join(bw.SNAP_DIR, "docker_host.json")))["latest"]),
      (0, "ok 5 row(s)", ["aaaaaaaaaaaa", "new1234"]))

# ---- the always-on side: judge with the clock moving on
snaps = bw.load_snaps()
checks, alerts, checked = bw.judge(snaps, NOW + 30 * 60)
res = {n: ok for n, ok, _ in checks}
check("judge (fresh rows): the old build and the stack in use the whole time fail; behind alone does not (as in after_batch)",
      res, {"docker_host.build.fresh": True, "docker_host.build.old": False, "docker_host.build.busy": False, "docker_host.build.late": True,
            "docker_host.build.pinned": True})
check("judge (fresh rows): one age alert for all old stacks, a review, a behind; the canary never behind",
      sorted(k for k, _, _ in alerts), ["build-age:stacks", "build-behind:late", "build-review:busy"])
check("judge: the units checked include the per-kind age unit (for the resolves)", checked, {"fresh", "old", "busy", "late", "pinned", "stacks"})
check("judge: the newest build is the Docker host's latest tag (behind by rev, no git needed here)", "behind build-new1234" in dict(
      (n, d) for n, _, d in checks)["docker_host.build.late"], True)
later = NOW + 5 * D
checks2, alerts2, _ = bw.judge(snaps, later)
keys2 = sorted(k for k, _, _ in alerts2)
check("judge (rows 5 days old, the host asleep since): ages grow, a waiting update keeps waiting, nobody is 'in use' (no review)",
      keys2, ["build-age:stacks", "build-behind:busy", "build-behind:late"])
txt2 = dict((k, t) for k, t, _ in alerts2)
check("judge (old rows): the age alert now names the 3-day-old ones too (8 d now), and says when the host last showed it",
      ("3 stacks run a build older than 7 days" in txt2["build-age:stacks"], "as its host last showed it" in txt2["build-age:stacks"]), (True, True))
check("judge (fresh rows): no 'last showed it' note", any("last showed it" in t for _, t, _ in alerts), False)
check("project: pending_s moves on with the clock; running only while the rows are fresh",
      [(r["n"], r["pending_s"], r["running"]) for r in bw.project(snaps["docker_host"], NOW + 3 * H) if r["n"] in ("busy", "pinned")],
      [("busy", 30 * H + 3 * H, False), ("pinned", None, False)])

# ---- run: alerts, resolves, stamp
class FakeNotify:
    def __init__(self, open_keys=()):
        self.log, self.open = [], set(open_keys)
    def alert(self, k, t, quiet=0):
        self.log.append(("alert", k, quiet)); self.open.add(k); return True
    def resolve(self, k, t=None):
        self.log.append(("resolve", k)); had = k in self.open; self.open.discard(k); return had
    def active(self, p=""):
        return {k: {} for k in self.open if k.startswith(p)}
fn = FakeNotify(["build-behind:fresh", "build-review:place-desk", "build-age:places", "other:x"])
check("run: rc 0", bw.run(now=NOW + 30 * 60, notify=fn), 0)
check("run: each alert with its quiet time less the timer's random delay (a 6 h quiet is due at the next 6 h run, not every other one); a stack checked and fine is resolved; places (not checked here) keep theirs; other alerts untouched",
      sorted(fn.log, key=lambda x: (x[0], x[1])), [("alert", "build-age:stacks", 86400 - bw.SLACK_S), ("alert", "build-behind:late", 21600 - bw.SLACK_S),
                                                   ("alert", "build-review:busy", 604800 - bw.SLACK_S), ("resolve", "build-behind:fresh")])
stamps = os.listdir(bw.STAMP_DIR)
st = json.load(open(os.path.join(bw.STAMP_DIR, stamps[0])))
check("run: the done stamp (job, rc, counts, the age of the rows), one file per day", (len(stamps), st["job"], st["rc"], st["counts"]["units"],
      st["counts"]["alerts"], st["counts"]["resolved"], st["counts"]["docker_host_age_s"], stamps[0].endswith(".json")),
      (1, "build-watch", 0, 5, 3, 1, 1800, True))
fn2 = FakeNotify()
bw.run(dry_run=True, now=NOW, notify=fn2)
check("run --dry-run: nothing sent, no stamp written", (fn2.log, len(os.listdir(bw.STAMP_DIR))), ([], 1))
# run with Zabbix set: the numbers of every unit are pushed, build-age is Zabbix's (an open one is closed saying so), the rest stays here
ZC = {"BUILDS_ZBX_SERVER": "192.0.2.1", "BUILDS_ZBX_HOST": "bridgeai-builds"}
pushed = []
class NotifyMsg(FakeNotify):
    def resolve(self, k, t=None):
        self.log.append(("resolve", k, (t or "")[:22])); had = k in self.open; self.open.discard(k); return had
fz = NotifyMsg(["build-age:stacks", "build-behind:fresh"])
bw.run(now=NOW + 30 * 60, notify=fz, conf=ZC, push=lambda items, zc: pushed.append((items, zc)) or (True, "processed: 22"))
units_pushed = json.loads(pushed[0][0][0][2])
check("run + Zabbix: one push to the builds host with every unit checked (the discovery first)",
      (len(pushed), pushed[0][0][0][:2], sorted(u["{#UNIT}"] for u in units_pushed), pushed[0][1]["ZBX_SERVER"]),
      (1, ("bridgeai-builds", "bridgeai.build.discovery"), ["busy", "fresh", "late", "old", "pinned"], "192.0.2.1"))
check("run + Zabbix took it: no build-age alert from the watch, the open one closed saying Zabbix follows it, behind/review still sent",
      sorted(fz.log, key=lambda x: (x[0], x[1])), [("alert", "build-behind:late", 21600 - bw.SLACK_S), ("alert", "build-review:busy", 604800 - bw.SLACK_S),
                                                   ("resolve", "build-age:stacks", "Now followed in Zabbix"), ("resolve", "build-behind:fresh", "")])
fz2 = NotifyMsg()
bw.run(now=NOW + 30 * 60, notify=fz2, conf=ZC, push=lambda items, zc: (False, "connection refused"))
check("run + Zabbix refused: the watch sends the age alert itself (the fallback)", "build-age:stacks" in [x[1] for x in fz2.log if x[0] == "alert"], True)
fz3 = NotifyMsg()
bw.run(now=NOW + 30 * 60, notify=fz3, conf={}, push=lambda *a: fails.append("pushed without settings"))
check("run without Zabbix settings: no push, the age alert as before", "build-age:stacks" in [x[1] for x in fz3.log if x[0] == "alert"], True)
pushed.clear()
bw.run(dry_run=True, now=NOW, notify=FakeNotify(), conf=ZC, push=lambda items, zc: pushed.append(items) or (True, ""))
check("run --dry-run: no Zabbix push either", pushed, [])
check("settings() takes the Zabbix keys from the environment too", all(k in bw.ZBX_KEYS for k in ("BUILDS_ZBX_SERVER", "BUILDS_ZBX_HOST", "ZBX_SERVER")), True)
for f in os.listdir(bw.STAMP_DIR):
    os.remove(os.path.join(bw.STAMP_DIR, f))
os.rename(bw.SNAP_DIR, bw.SNAP_DIR + ".away")
fn3 = FakeNotify(["build-age:stacks"])
check("run with no rows yet: rc 0, nothing sent or resolved (an alert stays until its unit is checked)", (bw.run(now=NOW, notify=fn3), fn3.log), (0, []))
os.rename(bw.SNAP_DIR + ".away", bw.SNAP_DIR)
side = open(os.path.join(HERE, "build_watch.py")).read().split("# ---- the always-on side")[1]
check("the always-on side touches no other host: no subprocess, ssh, http or wake-service call in receive/judge/run",
      [x for x in ("subprocess", "\"ssh\"", "urlopen", "urllib", "despertar", "/estado") if x in side], [])

# ---- the CLI end to end: receive from stdin, run --dry-run, status (a separate process, as the door and the timer run it)
env = {**os.environ, "BUILD_WATCH_STATE": os.path.join(TMP, "cli"), "HOME": TMP}
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "build_watch.py"), "receive", "docker_host"], input=payload, capture_output=True, text=True, env=env)
r2 = subprocess.run([sys.executable, "-I", os.path.join(HERE, "build_watch.py"), "run", "--dry-run"], capture_output=True, text=True, env=env)
r3 = subprocess.run([sys.executable, "-I", os.path.join(HERE, "build_watch.py"), "status"], capture_output=True, text=True, env=env)
check("CLI: receive, run --dry-run and status work as the door and the timer call them", (r.returncode, r.stdout.strip(), r2.returncode,
      "build watch: 5 unit(s)" in r2.stdout, r3.returncode, "docker_host: 5 row(s)" in r3.stdout, "last run: none" in r3.stdout),
      (0, "ok 5 row(s)", 0, True, 0, True, True))
r4 = subprocess.run([sys.executable, "-I", os.path.join(HERE, "build_watch.py"), "receive", "elsewhere"], input=payload, capture_output=True, text=True, env=env)
check("CLI: a refused receive exits 2 and says why on stderr", (r4.returncode, "refused" in r4.stderr), (2, True))
cli_in = lambda data: subprocess.run([sys.executable, "-I", os.path.join(HERE, "build_watch.py"), "receive", "docker_host"], input=data,
                                     capture_output=True, env=env)
r5, r6 = cli_in(b"\xff\xfe{}"), cli_in(("\u00e9" * (bw.MAX_IN // 2 + 1)).encode())
check("CLI: bytes that are not UTF-8, or more than MAX_IN bytes however few characters, are refused with exit 2 (no traceback)",
      (r5.returncode, b"Traceback" in r5.stderr, r6.returncode, b"bytes" in r6.stderr), (2, False, 2, True))

# ---- the waker's sleep hook: a push after every stop, so an update the waker applied just before the host slept reaches the watch
HOOK = os.path.join(HERE, "wake", "on_sleep.d", "70-build-watch")
hook_src = open(HOOK).read()
check("on_sleep.d/70-build-watch: valid shell, executable, does nothing without build_watch.env, runs push",
      (subprocess.run(["bash", "-n", HOOK]).returncode, os.access(HOOK, os.X_OK), "[ -f ops/build_watch.env ] || exit 0" in hook_src,
       "ops/build_watch.py push" in hook_src), (0, True, True, True))
fake_home = os.path.join(TMP, "hookhome"); os.makedirs(os.path.join(fake_home, "aibridge", "ops", "wake", "on_sleep.d"))
shutil.copy(HOOK, os.path.join(fake_home, "aibridge", "ops", "wake", "on_sleep.d"))
rh = subprocess.run([os.path.join(fake_home, "aibridge", "ops", "wake", "on_sleep.d", "70-build-watch")], capture_output=True, text=True,
                    env={"PATH": os.environ["PATH"], "HOME": fake_home, "WAKE_NAME": "x"})
check("on_sleep.d/70-build-watch: not configured -> exit 0 at once, nothing printed", (rh.returncode, rh.stdout, rh.stderr), (0, "", ""))

# ---- after_batch: BUILD_ALERTS=watch leaves the stacks to the watch
al = [("build-age:stacks", "t", 1), ("build-age:places", "t", 1), ("build-review:busy", "t", 1), ("build-behind:place-desk", "t", 1)]
a2, c2 = ab.for_watch(al, {"busy", "stacks", "places", "place-desk", "late"})
check("after_batch BUILD_ALERTS=watch: only the places' alerts and units stay", ([k for k, _, _ in a2], sorted(c2)),
      (["build-age:places", "build-behind:place-desk"], ["place-desk", "places"]))
abs_src = open(os.path.join(HERE, "after_batch.py")).read()
check("after_batch reads BUILD_ALERTS and applies it before sending", ('"BUILD_ALERTS")' in abs_src, 'watch = conf.get("BUILD_ALERTS") == "watch"' in abs_src,
      "alerts, checked = for_watch(alerts, checked)" in abs_src), (True, True, True))
check("after_batch's ssh passes still carry the shared collectors", (ab.STACK_BUILDS_PY.strip() in ab.DOCKER_HOST_SCRIPT,
      ab.PLACE_BUILDS_PY.strip() in ab.GPU_SCRIPT), (True, True))

# ---- the units
UD = os.path.join(HERE, "build_watch_units")
def unit(name):
    c = configparser.ConfigParser(strict=False, interpolation=None); c.optionxform = str
    c.read(os.path.join(UD, name)); return c
wt, ws, st_, ss = unit("build-watch.timer"), unit("build-watch.service"), unit("build-snapshot.timer"), unit("build-snapshot.service")
check("build-watch.timer: every 6 h, catches up once after the always-on machine was down", (wt["Timer"]["OnCalendar"], wt["Timer"]["Persistent"]),
      ("*-*-* 00/6:20:00", "true"))
check("build-watch.service: the run mode, nothing else", [os.path.basename(x) for x in ws["Service"]["ExecStart"].split()[-2:]], ["build_watch.py", "run"])
check("build-snapshot.timer: only while awake (not Persistent)", (st_["Timer"]["OnCalendar"], st_["Timer"]["Persistent"]), ("hourly", "false"))
check("build-snapshot.service: the push mode from ~/aibridge, low priority, failures to the ops bot",
      ([os.path.basename(x) for x in ss["Service"]["ExecStart"].split()[-2:]], ss["Service"]["WorkingDirectory"], ss["Service"]["Nice"], ss["Unit"]["OnFailure"]),
      (["build_watch.py", "push"], "%h/aibridge", "19", "ops-alert@%n.service"))
check("no unit can wake a machine (no WakeSystem=true)", any("WakeSystem=true" in open(os.path.join(UD, f)).read().replace(" ", "") for f in os.listdir(UD)), False)
check("the units live outside ops/*.service|timer, so ops/deploy_ops.sh never installs them on the Docker host by itself",
      (sorted(os.listdir(UD)), any(os.path.exists(os.path.join(HERE, f)) for f in os.listdir(UD))),
      (["build-snapshot.service", "build-snapshot.timer", "build-watch.service", "build-watch.timer"], False))
check("the doc exists and names every mode", all(m in open(os.path.join(HERE, "BUILD_WATCH.md")).read() for m in ("snapshot", "push", "receive", "run", "status")), True)

shutil.rmtree(TMP, ignore_errors=True)
if fails:
    print("build_watch_selftest: FAIL\n  " + "\n  ".join(fails))
    sys.exit(1)
print("build_watch_selftest: all ok")
