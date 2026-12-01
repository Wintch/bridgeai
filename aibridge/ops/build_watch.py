#!/usr/bin/env python3
"""Build watch: the build-age, build-behind and build-review alerts of ops/after_batch.py, every 6 h on the always-on machine, waking nothing.

after_batch.py judges which build each stack runs, but only when someone runs it from the build machine (by hand or at closing), and that
machine is not always on. The rows it judges live on the Docker host, which sleeps, and the always-on machine has no ssh into it (by
design). So the Docker host pushes its rows while it is awake, and the always-on machine judges the last rows it got, with the same code
(after_batch.judge_builds) and the clock moving on. Which build a stack runs cannot change while its host sleeps, so the last rows stay
true; only "in use" does not (a host asleep has nobody using it). BUILD_WATCH.md has the placement and the install steps.

  build_watch.py snapshot [--places]   (Docker host, or a GPU host) print this host's build rows as one JSON payload; read-only
  build_watch.py push [--places]       (Docker host: hourly timer while awake, and the waker's on_sleep.d/70-build-watch after every stack
                                       stop) the snapshot, through the restricted ssh door, to the always-on machine
  build_watch.py receive LABEL         (always-on machine, the door's forced command) check the payload on stdin and keep it
  build_watch.py run [--dry-run]       (always-on machine, timer every 6 h) judge the kept rows, alert the ops bot, write the done stamp;
                                       with the Zabbix settings below also push the units' numbers (after_batch.send_build_zabbix)
  build_watch.py status                ages of the kept rows and the last stamp

Fast and light: no docker, ssh or network on the always-on side apart from the ops bot's message and, when set, one Zabbix trapper push;
a run reads two small files.
Settings (environment, or on the Docker host the untracked ~/aibridge/ops/build_watch.env, KEY=VALUE, read, never run):
  BUILD_WATCH_PUSH   user@host of the always-on machine's door (unset: push says so and does nothing)
  BUILD_WATCH_KEY    the door key (ssh -i; IdentitiesOnly)
  BUILD_WATCH_STATE  where the always-on side keeps the rows and stamps (default ~/.local/state/aibridge-build-watch)
  BUILDS_ZBX_HOST, BUILDS_ZBX_SERVER (else ZBX_SERVER), BUILDS_ZBX_PORT / ZBX_PORT, ZBX_SENDER, ZBX_SENDER_ARGS
                     (always-on machine, optional) as in after_batch.py: run pushes the judged units to the "bridgeai builds" host and,
                     when Zabbix took them, leaves build-age to Zabbix (after_batch.zabbix_owned), exactly like an after_batch pass.
                     Set them here whenever the build machine has them, or a stack's age is told twice (Zabbix's High from
                     after_batch's push and this watch's ops-bot alert). The always-on machine's address goes in {$BUILDS.TRAPPER.HOSTS}.
Privacy: stack names, short image ids, revs, times and flags only; the receiver drops anything else.
"""
import argparse, fcntl, importlib.util, json, os, re, socket, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("after_batch", os.path.join(HERE, "after_batch.py"))
ab = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ab)

ENV_FILE = os.environ.get("BUILD_WATCH_ENV", os.path.expanduser("~/aibridge/ops/build_watch.env"))
STATE_DIR = os.environ.get("BUILD_WATCH_STATE", os.path.expanduser("~/.local/state/aibridge-build-watch"))
SNAP_DIR = os.path.join(STATE_DIR, "snap")                      # <label>.json: the last rows each host pushed
STAMP_DIR = os.path.join(STATE_DIR, "stamps", "build-watch")    # <YYYY-MM-DD>.json: the done stamp (the last run of that day)
LABELS = {"docker_host": "stack", "gpu": "place"}                # the label the door passes -> the only kind of row it may carry
LIVE_S = 2 * 3600       # rows younger than this: the host was awake lately, so "running" can mean "in use" (the review alert)
MAX_IN = 256 * 1024     # a payload larger than this is refused (13 stacks are ~5 KB)
MAX_ROWS = 200
SLACK_S = 20 * 60       # the 6 h timer's random delay: an alert whose quiet time is a multiple of 6 h is due at the next run, not the one after
TARGET = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+$")    # user@host, never an ssh option
# ssh's own words for a door that will never let us in (rc 255 like a host that is down, but no next tick fixes these)
SSH_REFUSED = ("Permission denied", "Host key verification failed", "REMOTE HOST IDENTIFICATION HAS CHANGED", "no matching host key")

ZBX_KEYS = ("BUILDS_ZBX_SERVER", "BUILDS_ZBX_PORT", "BUILDS_ZBX_HOST", "ZBX_SERVER", "ZBX_PORT", "ZBX_SENDER", "ZBX_SENDER_ARGS")

NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,62}$")
IMG = re.compile(r"^[0-9a-f]{12}$")
REV = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")
TAG = re.compile(r"^[a-z0-9][a-z0-9_./:-]{0,127}$")
TIMES = ("built", "since", "started", "tag_built")
FLAGS = ("running", "canary", "update_failed")


def settings():
    conf = {}
    try:
        for line in open(ENV_FILE):
            k, sep, v = line.strip().partition("=")
            if sep and not line.lstrip().startswith("#"):
                conf[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    conf.update({k: os.environ[k] for k in ("BUILD_WATCH_PUSH", "BUILD_WATCH_KEY") + ZBX_KEYS if os.environ.get(k)})
    return conf


# ---- the host side: collect and push ----

def snapshot(places=False, run=subprocess.run, cwd=None, now=None):
    """This host's BUILD lines (the very collector after_batch.py runs over ssh) as the payload the door takes."""
    code = ab.PLACE_BUILDS_PY if places else ab.STACK_BUILDS_PY
    r = run([sys.executable, "-I", "-"], input=code, capture_output=True, text=True, timeout=120,
            cwd=cwd or (None if places else os.path.expanduser("~/aibridge")))
    lines = [l for l in (r.stdout or "").splitlines() if l.startswith(("BUILD ", "BUILDLATEST "))]
    # rc: the collector's own exit code; a broken collector's rows are never sent (they would replace good rows with a partial list)
    return {"v": 1, "at": int(now or time.time()), "rc": r.returncode, "lines": lines[:MAX_ROWS + 1]}


def push(conf, places=False, run=subprocess.run, snap=None):
    """0: sent, or not configured, or the always-on machine did not answer (the next tick sends again), or nothing worth sending (the
    collector failed: the rows kept there stay); 1: the door refused it, or the key is missing or refused (no tick fixes that).
    One push at a time on this host (the hourly timer and the waker's on_sleep.d hook): the later one collects after the earlier sent."""
    target = conf.get("BUILD_WATCH_PUSH")
    if not target:
        print("build watch push: BUILD_WATCH_PUSH is not set (build_watch.env): nothing sent")
        return 0
    if not TARGET.match(target):
        print("build watch push: BUILD_WATCH_PUSH must be user@host: nothing sent", file=sys.stderr)
        return 1
    key = os.path.expanduser(conf["BUILD_WATCH_KEY"]) if conf.get("BUILD_WATCH_KEY") else None
    if key and not os.path.isfile(key):
        print("build watch push: BUILD_WATCH_KEY names no file here: nothing sent", file=sys.stderr)
        return 1
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    with open(os.path.join(STATE_DIR, "push.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _push_locked(target, key, places, run, snap)


def _push_locked(target, key, places, run, snap):
    payload = snap or snapshot(places, run=run)
    label = "gpu" if places else "docker_host"
    if payload.get("rc", 0) != 0 or (not places and not any(l.startswith("BUILD ") for l in payload["lines"])):
        print(f"build watch push: the collector gave no usable rows (rc {payload.get('rc', 0)}; docker not answering?): nothing sent, "
              "the rows kept there stay")
        return 0
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
    if key:
        cmd += ["-i", key, "-o", "IdentitiesOnly=yes"]
    try:
        r = run(cmd + [target, f"builds {label}"], input=json.dumps(payload), capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        print("build watch push: the always-on machine did not answer in 60 s: the next tick sends again")
        return 0
    if r.returncode == 255:
        err = (r.stderr or "").strip()
        if any(x in err for x in SSH_REFUSED):
            print("build watch push: ssh refused (key or host key): " + err[-300:], file=sys.stderr)
            return 1
        print("build watch push: no ssh to the always-on machine: the next tick sends again")
        return 0
    print(f"build watch push: {len(payload['lines'])} line(s) as {label}: " + ((r.stdout or "").strip()[-200:] or f"rc {r.returncode}"))
    if r.returncode != 0:
        print((r.stderr or "").strip()[-300:], file=sys.stderr)
    return 0 if r.returncode == 0 else 1


# ---- the always-on side: receive, judge, alert, stamp ----

def clean_row(r, kind):
    """The row with only known fields of the right shape, or None. Never trusts the sender beyond these."""
    if not isinstance(r, dict) or r.get("kind", "stack") != kind or not (isinstance(r.get("n"), str) and NAME.match(r["n"])):
        return None
    out = {"kind": kind, "n": r["n"]}
    for k, rx in (("img", IMG), ("latest", IMG), ("rev", REV), ("tag", TAG)):
        v = r.get(k)
        out[k] = v if isinstance(v, str) and rx.match(v) else None
    for k in TIMES:
        v = r.get(k)
        out[k] = float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 4e9 else None
    for k in FLAGS:
        out[k] = r.get(k) is True
    out["current"] = r["current"] if isinstance(r.get("current"), bool) else None
    p = r.get("pending_s")
    out["pending_s"] = int(p) if isinstance(p, int) and not isinstance(p, bool) and 0 <= p < 10 ** 9 else None
    return out


def receive(label, data, now=None):
    """(rc, message). Keeps the payload's rows as SNAP_DIR/<label>.json (0600, atomic)."""
    if label not in LABELS:
        return 2, f"refused: label must be one of {', '.join(LABELS)}"
    if len(data) > MAX_IN:
        return 2, f"refused: more than {MAX_IN} bytes"
    try:
        d = json.loads(data)
    except ValueError:
        return 2, "refused: not JSON"
    if not (isinstance(d, dict) and d.get("v") == 1 and isinstance(d.get("at"), int) and isinstance(d.get("lines"), list)
            and len(d["lines"]) <= MAX_ROWS + 1 and all(isinstance(l, str) and len(l) < 4096 for l in d["lines"])):
        return 2, "refused: not a build watch payload"
    if isinstance(d["at"], bool) or d["at"] <= 0:
        return 2, "refused: not a build watch payload"
    now = int(now or time.time())
    rows, latest, bad = [], (None, None), 0
    for line in d["lines"]:      # one line at a time: a line after_batch.build_rows cannot read is dropped, never a crash
        try:
            r1, l1 = ab.build_rows(line)
        except (AttributeError, TypeError, ValueError, OverflowError):
            bad += 1
            continue
        rows += r1
        latest = l1 if line.startswith("BUILDLATEST ") else latest
    kept = [c for c in (clean_row(r, LABELS[label]) for r in rows) if c]
    lat_img, lat_rev = latest
    snap = {"v": 1, "host": label, "taken": min(d["at"], now), "received": now, "dropped": len(rows) - len(kept) + bad,
            "latest": [lat_img if isinstance(lat_img, str) and IMG.match(lat_img) else None,
                       lat_rev if isinstance(lat_rev, str) and REV.match(lat_rev) else None], "rows": kept}
    os.makedirs(SNAP_DIR, mode=0o700, exist_ok=True)
    path = os.path.join(SNAP_DIR, label + ".json")
    fd, tmp = tempfile.mkstemp(dir=SNAP_DIR, prefix=label + ".", suffix=".n")     # 0600, its own name: two pushes at once never mix
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(snap, f)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    return 0, f"ok {len(kept)} row(s)" + (f", {snap['dropped']} dropped" if snap["dropped"] else "")


def load_snaps():
    snaps = {}
    for label in LABELS:
        try:
            with open(os.path.join(SNAP_DIR, label + ".json")) as f:
                s = json.load(f)
            if isinstance(s, dict) and isinstance(s.get("rows"), list) and isinstance(s.get("taken"), (int, float)):
                snaps[label] = s
        except (OSError, ValueError):
            pass
    return snaps


def project(snap, now):
    """The rows as they stand now: a pending update has waited `age` longer; rows older than LIVE_S are not "in use" (their host has
    been asleep, or at least not seen awake, since)."""
    age = max(0, now - snap["taken"])
    rows = []
    for r in snap["rows"]:
        r = dict(r)
        if r.get("pending_s") is not None:
            r["pending_s"] = int(r["pending_s"] + age)
        if age > LIVE_S:
            r["running"] = False
        rows.append(r)
    return rows


def unit_label(key):
    unit = key.split(":", 1)[1]
    return "gpu" if unit.startswith("place-") or unit == ab.AGE_UNIT["place"] else "docker_host"


def judge(snaps, now, units=None):
    """(checks, alerts, checked units) over every kept snapshot, through after_batch.judge_builds. Pure. units: a list that gets the
    numbers of each unit for Zabbix (after_batch.build_unit)."""
    rows = [r for label in LABELS if label in snaps for r in project(snaps[label], now)]
    deployed = ((snaps.get("docker_host") or {}).get("latest") or [None, None])[1]
    checks, alerts = ab.judge_builds(rows, now, deployed=deployed, deployed_at=None, commit_time=None, units=units)
    out = []
    for key, text, quiet in alerts:
        s = snaps.get(unit_label(key)) or {"taken": now}
        if now - s["taken"] > LIVE_S:
            text += f"\n(as its host last showed it, {ab.when(s['taken'])}; not seen awake since)"
        out.append((key, text, quiet))
    checked = {r["n"] if r.get("kind", "stack") == "stack" else f"place-{r['n']}" for r in rows}
    checked |= {ab.AGE_UNIT[r.get("kind", "stack")] for r in rows}
    return checks, out, checked


def send(notify, alerts, checked, handed=()):
    """after_batch.NOTIFY_PY's logic, here: alert each, resolve an open build alert whose unit was checked and is fine now (saying Zabbix
    follows it when its kind was handed to Zabbix this run)."""
    keep = set()
    for key, text, quiet in alerts:
        # quiet - SLACK_S: with a 6 h quiet and a 6 h timer that starts up to 10 min late, the exact quiet skipped every other run
        notify.alert(key, text, quiet=max(0, quiet - SLACK_S) if quiet > SLACK_S else quiet)
        keep.add(key)
    resolved = 0
    for k in notify.active("build-"):
        if k not in keep and k.split(":", 1)[1] in checked:
            if k.split(":", 1)[0] in handed:
                resolved += bool(notify.resolve(k, "Now followed in Zabbix (problem 'Build ... older than 7 days', the ops hook sends it): " + k))
            else:
                resolved += bool(notify.resolve(k))
    return resolved


def load_notify():
    spec = importlib.util.spec_from_file_location("notify", os.path.join(HERE, "lib", "notify.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def write_stamp(stamp):
    os.makedirs(STAMP_DIR, mode=0o700, exist_ok=True)
    path = os.path.join(STAMP_DIR, time.strftime("%Y-%m-%d", time.localtime(stamp["finished"])) + ".json")
    with open(path + ".n", "w") as f:
        json.dump(stamp, f)
    os.replace(path + ".n", path)
    return path


def run(dry_run=False, now=None, notify=None, conf=None, push=None):
    """push: the Zabbix sender for tests (after_batch.send_build_zabbix's push); conf: the settings (default settings())."""
    started = time.time()
    now = now or started
    snaps = load_snaps()
    counts = {"units": 0, "alerts": 0, "resolved": 0, "failing": 0}
    for label, s in sorted(snaps.items()):
        counts[f"{label}_age_s"] = int(now - s["taken"])
        print(f"      {label}: {len(s['rows'])} row(s) taken {ab.when(s['taken'])} ({ab.span(max(0, now - s['taken']))} ago)")
    if not snaps:
        print("      no rows kept yet: the Docker host pushes them while it is awake (build-snapshot.timer); nothing to judge")
    else:
        units = []
        checks, alerts, checked = judge(snaps, now, units)
        for name, ok, detail in checks:
            print(f"{'ok  ' if ok else 'FAIL'}  {name}: {detail}")
        counts.update(units=len(checks), alerts=len(alerts), failing=sum(1 for _, ok, _ in checks if not ok))
        zbx = None
        if dry_run:
            for key, text, _ in alerts:
                print(f"      would alert {key}: {text.splitlines()[0][:160]}")
        else:
            # Zabbix first (the same numbers and ownership as an after_batch pass: build-age is Zabbix's when it took the values)
            zbx = ab.send_build_zabbix(settings() if conf is None else conf, units, push=push)
            alerts, handed = ab.zabbix_owned(alerts, zbx)
            counts["zabbix"] = None if zbx is None else bool(zbx[0])
            counts["resolved"] = send(notify or load_notify(), alerts, checked, handed)
        print(f"      build watch: {len(checks)} unit(s), {len(alerts)} alert(s)" + (" (dry run: nothing sent)" if dry_run else " to the ops bot")
              + (f", {counts['resolved']} resolved" if counts["resolved"] else "")
              + ("" if zbx is None else f"; Zabbix: {zbx[1]}" + ("" if zbx[0] else " (the watch sends the age alert itself)")))
    if not dry_run:
        stamp = {"job": "build-watch", "run_id": f"build-watch-{int(started)}", "host": socket.gethostname(), "started": int(started),
                 "finished": int(time.time()), "rc": 0, "counts": counts}
        print(f"      done stamp: {write_stamp(stamp)}")
    return 0


def status(now=None):
    now = now or time.time()
    snaps = load_snaps()
    for label in LABELS:
        s = snaps.get(label)
        print(f"{label}: " + (f"{len(s['rows'])} row(s), taken {ab.when(s['taken'])} ({ab.span(max(0, now - s['taken']))} ago)" if s else "no rows yet"))
    try:
        last = sorted(f for f in os.listdir(STAMP_DIR) if f.endswith(".json"))[-1]
        st = json.load(open(os.path.join(STAMP_DIR, last)))
        print(f"last run: {ab.when(st['finished'])} rc {st['rc']} {json.dumps(st['counts'])}")
    except (OSError, ValueError, IndexError, KeyError):
        print("last run: none")
    return 0


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("snapshot", "push"):
        sub.add_parser(c).add_argument("--places", action="store_true")
    sub.add_parser("receive").add_argument("label")
    sub.add_parser("run").add_argument("--dry-run", action="store_true")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    if a.cmd == "snapshot":
        print(json.dumps(snapshot(a.places)))
        return 0
    if a.cmd == "push":
        return push(settings(), a.places)
    if a.cmd == "receive":
        raw = sys.stdin.buffer.read(MAX_IN + 1)
        try:
            data = raw.decode("utf-8")
        except UnicodeDecodeError:
            data = None
        rc, msg = ((2, f"refused: more than {MAX_IN} bytes") if len(raw) > MAX_IN else
                   (2, "refused: not UTF-8") if data is None else receive(a.label, data))
        print(msg, file=sys.stderr if rc else sys.stdout)
        return rc
    if a.cmd == "status":
        return status()
    try:
        rc = run(a.dry_run)
    except Exception as e:      # noqa: BLE001 (a broken watch is said once to the operator, then the unit fails)
        if not a.dry_run:
            try:
                load_notify().alert("unit:build-watch", f"The build watch failed: {type(e).__name__}: {str(e)[:160]}")
            except Exception:   # noqa: BLE001
                pass
        raise
    if not a.dry_run:
        try:
            load_notify().resolve("unit:build-watch", "The build watch is working again")
        except Exception:       # noqa: BLE001
            pass
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
