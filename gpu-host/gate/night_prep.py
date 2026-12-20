#!/usr/bin/env python3
"""night_prep: while nobody uses the GPU host, open each games place that opted in, with nobody connected, let Steam download the pending game
updates and compile their Vulkan shaders in the background, then close the place cleanly. So the person who opens a game after an update plays at
once instead of waiting minutes for the download and Steam's shader pre-compile (Fossilize replay).

Who: a place whose .settings.json has "night_prep": true (place.py night-prep NAME on; default off) and that is a games place.
When: the GPU host's "before sleep" window (gpu-host-sleep's before.d hook 40-places-prep calls POST /host/nightprep and waits), so the host is
already idle: no place runs, nobody is connected, the gate has no work. At most once per place per night (a night runs noon to noon, local time),
within PLACE_PREP_HOURS when set ("1-7": only from 01:00 to 06:59). It goes on for as long as it advances: half an hour for one game is normal,
more with other work in the background. PLACE_PREP_NIGHT_S (all places together) and PLACE_PREP_GAME_S are only backstops against a run that
looks busy and never ends.
How: the gate holds the card for the task "nightprep" (its power profile applies, sleep_ok is false), starts the place's container with no
notice to anyone, waits for the desktop session, turns on Steam's "Allow background processing of Vulkan shaders" in the place's Steam
(config/config.vdf: InstallConfigStore > Software > Valve > Steam > ShaderCacheManager > "EnableShaderBackgroundProcessing" "1"; written only
while Steam is closed, a copy of the file kept once as config.vdf.bridgeai-before-prep; a Steam with pre-caching off, "DisableShaderCache"
"1", is left as it is) and starts Steam minimized (-silent, no game). Then every PLACE_PREP_POLL_S it looks:
  - somebody connects (web or Moonlight), touches the screen, or the door / the bot opens the place: it hands the place over at once (the place
    stays on, the idle clock starts from now) and the whole run ends;
  - a game is open: never closed; the place is left to the normal clock;
  - another place starts, or the gate gets work (a service, a lease, a person's game on the host): it stops this place and ends the run;
  - stalled: there is work (downloading, queued, compiling) and nothing has advanced for PLACE_PREP_STALL_S: it stops the place. Advancing
    is any of: Steam's logs show something they had not shown (a replay's counter, a download's chunks or bytes, a game's state), a game
    joins or leaves the work for the first time, the container's CPU is at or over PLACE_BUSY_CPU, or it has received, sent, read or written
    STALL_IO_BYTES more. Going round the same numbers (stuck, or retrying) is not advancing;
  - the disk that holds the places has less than PLACE_PREP_MIN_FREE_GB free (disk_low): it stops the place and opens no other;
  - the backstops: the night's time runs out (night_cap), or Steam has worked on one game for PLACE_PREP_GAME_S, queue time left out
    (game_cap): it stops the place;
  - done: after at least PLACE_PREP_MIN_S, PLACE_PREP_SETTLE_S with nothing to do (no shader replay, no download open, no update pending).
  - docker inspect fails for the place BLIND_LOOKS looks in a row (state_unknown): one or two failed looks are waited out; after the third it
    hands the place over if somebody is watching, leaves it if a game is open, and else tries the clean stop. If that stop fails too the run ends
    and the place stays marked, so the gate's clock stops it quietly later. A container that docker says is stopped ends the prep at once.
Stopping is clean: Steam is asked to shut down (steam -shutdown, up to 45 s), then docker stop. Never a notice to the person or their bot.
A write to the gate's state that fails (disk full or read-only) never ends the run: the place is still closed.
A run belongs to the night it started in, also past noon: one budget, shared by all its places.
A place marked as being prepared with no prep running is a run that was cut (reboot, power cut, gate restart). Its times are recorded once and the
mark cleared by whoever sees it first: the gate's clock (also when the container is stopped), the door or the bot opening the place, or the
next prep.
Every run is timed, also the ones that are stopped or cut: per game the seconds Steam worked on it ("busy_s"), per place the
whole run ("secs") and its longest stretch without advancing ("gap_s", what tells whether PLACE_PREP_STALL_S is well set).
Each game gets a log line (updated: bytes; shaders: pipelines and seconds; how long Steam was busy with it; or skipped and why) and the place's
summary goes into the places history (places-history.jsonl, a "prep" row: numbers and fixed words only). The dedupe (before.d 50) runs after it, so new game files get shared.
"""
import json
import os
import re
import shutil
import threading
import time

PREP_TASK = "nightprep"
STALL_IO_BYTES = 20e6             # this much more received, sent, read or written is advancing (an idle Steam moves a few kB at a time)
BLIND_LOOKS = 3                   # this many looks in a row with a failed docker inspect before the prep gives up on knowing the place's state
STOPPED = ("exited", "created", "dead")   # states in which docker says the container is surely not running
_BUDGET_LOCK = threading.Lock()   # the night's file is written by the run's thread and, for a cut run, by the clock or the door


def cfg():
    e = os.environ.get
    return {"hours": e("PLACE_PREP_HOURS", "").strip(), "night_s": float(e("PLACE_PREP_NIGHT_S", "14400")), "game_s": float(e("PLACE_PREP_GAME_S", "7200")),
            "stall_s": float(e("PLACE_PREP_STALL_S", "600")), "min_free": float(e("PLACE_PREP_MIN_FREE_GB", "20")) * 1e9,
            "min_s": float(e("PLACE_PREP_MIN_S", "240")), "settle_s": float(e("PLACE_PREP_SETTLE_S", "120")), "poll_s": float(e("PLACE_PREP_POLL_S", "15")),
            "ready_s": float(e("PLACE_PREP_READY_S", "180")), "steam_s": float(e("PLACE_PREP_STEAM_S", "120")), "bg": e("PLACE_PREP_SET_BG", "1") != "0"}


def night_key(now):
    """A night runs from noon to noon (local time): a prep at 23:00 and one at 03:00 are the same night."""
    return time.strftime("%Y-%m-%d", time.localtime(now - 12 * 3600))


def in_hours(spec, now):
    """True when `spec` ("H1-H2", local hours, H2 exclusive, may wrap midnight) is empty or holds the current hour; a bad spec is never true."""
    if not spec:
        return True
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", spec)
    if not m or not (0 <= int(m.group(1)) <= 23 and 0 <= int(m.group(2)) <= 24):
        return False
    a, b, h = int(m.group(1)), int(m.group(2)), time.localtime(now).tm_hour
    return a <= h < b if a <= b else (h >= a or h < b)


def free_bytes(path):
    """Free space on the disk that holds the places, or None when it cannot be told."""
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


# ---- the night's budget: one small file next to the gate's places state
class Budget:
    def __init__(self, path, now):
        self.path, self.now = path, now

    def load(self):
        try:
            with open(self.path) as f:
                v = json.load(f)
        except (OSError, ValueError):
            v = {}
        key = night_key(self.now())
        if not isinstance(v, dict) or v.get("night") != key:
            v = {"night": key, "spent_s": 0, "done": {}}
        v.setdefault("done", {})
        return v

    def same_night(self, v):
        """`v`, a run's budget in memory, with what the file holds for that same night added (a cut run charged meanwhile). The file of another
        night is ignored: the run belongs to the night it started in."""
        try:
            with open(self.path) as f:
                w = json.load(f)
            if w.get("night") == v["night"]:
                v["spent_s"] = max(v["spent_s"], w.get("spent_s", 0))
                v["done"] = {**w.get("done", {}), **v["done"]}
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        return v

    def save(self, v):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(v, f)
        os.replace(tmp, self.path)


def plan(names, settings_of, state_of, restoring, now, c, budget, gate_busy):
    """(to do, skipped): the places to prepare now, in order, and [(place, why)] for the others. Opted-out places are left out of both."""
    todo, skipped = [], []
    opted = [n for n in names if (settings_of(n) or {}).get("night_prep") is True]
    states = {n: state_of(n) for n in names}
    common = None
    if not in_hours(c["hours"], now):
        common = "outside_hours"
    elif any(s in ("running", "paused", "restarting") for s in states.values()):
        common = "place_running"                          # somebody (or something) is on the host: not tonight's idle window
    elif budget["spent_s"] >= c["night_s"]:
        common = "night_cap"
    elif gate_busy:
        common = "gate_busy"
    for n in opted:
        s = settings_of(n) or {}
        why = common
        if why is None:
            if not s.get("games"):
                why = "not_games"
            elif n in budget["done"]:
                why = "done_tonight"
            elif states[n] == "missing":
                why = "missing"
            elif restoring(n):
                why = "restoring"
        (skipped.append((n, why)) if why else todo.append(n))
    return todo, skipped


def verdict(o, c):
    """What to do after one look at a place being prepared: ("wait", None), ("handover", why), ("leave", why), ("stop", why) or ("end", why).
    `o`: running, handover (the door or the bot opened it), viewers, touched, game_open, others_running, gate_busy, elapsed, budget_left,
    steam (Steam runs; None when not asked yet), session (the desktop session is up), since_steam (seconds since Steam was started), active
    {appid with work (downloading, queued, compiling): seconds Steam has worked on it, queue time left out}, stalled_s (seconds with work and
    nothing advancing), quiet_s (seconds with nothing active), disk_low, unknown (looks in a row in which docker inspect failed)."""
    if not o.get("running"):
        if not o.get("unknown"):
            return "end", "stopped_outside"
        if o.get("handover") or (o.get("viewers") or 0) > 0:
            return "handover", "person"
        return ("wait", None) if o["unknown"] < BLIND_LOOKS else ("stop", "state_unknown")
    if o.get("handover") or (o.get("viewers") or 0) > 0 or o.get("touched"):
        return "handover", "person"
    if o.get("game_open"):
        return "leave", "game_open"                       # never closed with a game open; the normal clock has it from now
    if o.get("others_running"):
        return "stop", "other_place"
    if o.get("gate_busy"):
        return "stop", "gate_busy"
    if o.get("disk_low"):
        return "stop", "disk_low"
    if o.get("budget_left", 1) <= 0:
        return "stop", "night_cap"
    if not o.get("session") and o.get("elapsed", 0) >= c["ready_s"]:
        return "stop", "no_session"
    if o.get("session") and o.get("steam") is False and o.get("elapsed", 0) >= c["ready_s"] + c["steam_s"]:
        return "stop", "no_steam"
    if o.get("active") and o.get("stalled_s", 0) >= c["stall_s"]:
        return "stop", "stalled:" + sorted(o["active"])[0]
    long = [a for a, s in (o.get("active") or {}).items() if s >= c["game_s"]]
    if long:
        return "stop", "game_cap:" + sorted(long)[0]
    if o.get("steam") and o.get("since_steam", 0) >= c["min_s"] and not o.get("active") and o.get("quiet_s", 0) >= c["settle_s"]:
        return "stop", "done"
    return "wait", None


def parse_bytes(text):
    """Bytes in one size as docker stats prints it ("0B", "3.6GB", "1e+03kB", "1.5GiB"), or None."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?(?:e\+?\d+)?)\s*(?:([kKMGTP])(i?))?B", text.strip())
    if not m:
        return None
    power = " kmgtp".index(m.group(2).lower()) if m.group(2) else 0
    return float(m.group(1)) * (1024 if m.group(3) else 1000) ** power


def steam_marks(runs, dls, states, t0):
    """Every number and state Steam's logs show for work since t0, as a set: progress is a member never seen before. Times of lines are left
    out on purpose: Steam repeats a line with the same numbers while it is stuck, and what it retries shows the same ones again."""
    return ({("run", str(r.get("appid")), str(r.get("outcome")), len(r.get("segs") or []), sum(x for x, _ in r.get("segs") or []))
             for r in runs if r.get("start", 0) >= t0 - 60}
            | {("dl", str(d.get("appid")), str(d.get("kind")), str(d.get("outcome")), d.get("chunks") or 0, d.get("dl_bytes") or 0,
                d.get("staged_bytes") or 0) for d in dls if d.get("start", 0) >= t0 - 60}
            | {("state", str(a), bool(v.get("pending"))) for a, v in (states or {}).items()})


def summarize(runs, dls, t0, end_active, why, busy=None):
    """Per game, what happened since t0: [{"appid", "dl_bytes", "shader_dl_bytes", "pipelines", "secs", "busy_s", "result"}], result one of
    updated, shaders, updated+shaders, cut (a replay or download stopped before its end), skipped:<why> (still busy at the stop). `secs` is the
    time of the completed replays; `busy` ({appid: seconds}) is how long Steam was busy with each game, whatever came of it."""
    busy = busy or {}
    games = {}
    for d in dls:
        if d.get("start", 0) < t0:
            continue
        g = games.setdefault(d["appid"], {"appid": d["appid"], "dl_bytes": 0, "shader_dl_bytes": 0, "pipelines": 0, "secs": 0, "cut": False})
        if d.get("outcome") == "open":
            g["cut"] = True
        k = "shader_dl_bytes" if d.get("kind") == "shader" else "dl_bytes"
        g[k] += int(d.get("dl_bytes") or 0)
    for r in runs:
        if r.get("start", 0) < t0 or r.get("partial"):
            continue
        g = games.setdefault(r["appid"], {"appid": r["appid"], "dl_bytes": 0, "shader_dl_bytes": 0, "pipelines": 0, "secs": 0, "cut": False})
        total = sum(n for _, n in r.get("segs") or [])
        if r.get("outcome") == "completed":
            g["pipelines"] += total
            g["secs"] += max(0, (r.get("end") or r.get("last") or r["start"]) - r["start"])
        else:
            g["cut"] = True
    for a in list(end_active) + sorted(busy):
        games.setdefault(a, {"appid": a, "dl_bytes": 0, "shader_dl_bytes": 0, "pipelines": 0, "secs": 0, "cut": False})
    out = []
    for a, g in sorted(games.items()):
        parts = (["updated"] if g["dl_bytes"] or g["shader_dl_bytes"] else []) + (["shaders"] if g["pipelines"] else [])
        if a in end_active:
            res = "skipped:" + (why if why in ("night_cap", "other_place", "gate_busy", "disk_low") or str(why).startswith(("game_cap", "stalled"))
                                else "busy_at_stop")
        elif g["cut"]:
            res = "cut"
        else:
            res = "+".join(parts) or "nothing"
        g.pop("cut")
        g["busy_s"] = int(busy.get(a, 0))
        g["result"] = res
        out.append(g)
    return out


def game_line(place, g, name=""):
    who = f"{g['appid']}{(' (' + name + ')') if name else ''}"
    bits = []
    if g["dl_bytes"]:
        bits.append(f"updated {g['dl_bytes'] / 1e6:,.0f} MB")
    if g["shader_dl_bytes"]:
        bits.append(f"shader download {g['shader_dl_bytes'] / 1e6:,.0f} MB")
    if g["pipelines"]:
        bits.append(f"shaders {g['pipelines']} pipelines in {g['secs']} s")
    if g.get("busy_s"):
        bits.append(f"busy {g['busy_s']} s")
    if g["result"].startswith("skipped") or g["result"] in ("cut", "nothing"):
        bits.append(g["result"])
    return f"night prep {place}: {who}: " + (", ".join(bits) or "nothing")


# ---- inside the place, as the person: Steam's setting, and Steam started or closed with the desktop session's own environment
STEAM_PY = r'''
import json, os, re, subprocess, sys, time
mode, want_bg = sys.argv[1], sys.argv[2:3] == ["1"]
uid = str(os.getuid())
HOME, STEAM = os.environ.get("PLACE_PREP_HOME", "/config"), os.environ.get("PLACE_PREP_STEAM", "/usr/local/bin/steam")   # the selftest's own
def env_of_session():
    p = subprocess.run(["pgrep", "-u", uid, "-x", "xfce4-session"], capture_output=True, text=True).stdout.split()
    if not p:
        return None
    try:
        raw = open("/proc/%s/environ" % p[0], "rb").read()
    except OSError:
        return None
    env = {}
    for kv in raw.split(b"\0"):
        k, _, v = kv.partition(b"=")
        if k:
            env[k.decode("utf-8", "replace")] = v.decode("utf-8", "replace")
    return env
def steam_up():
    return subprocess.run(["pgrep", "-u", uid, "-x", "steam"], capture_output=True).returncode == 0
def close_steam(env, wait):
    if not steam_up():
        return "none"
    subprocess.run([STEAM, "-shutdown"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30)
    t = time.time()
    while time.time() - t < wait:
        if not steam_up():
            return "closed"
        time.sleep(2)
    return "still"
def steam_dir():
    for rel in (".steam/debian-installation", ".local/share/Steam", ".steam/steam"):
        p, ok = HOME, True
        for part in rel.split("/"):
            p += "/" + part
            if os.path.islink(p) or not os.path.isdir(p):
                ok = False
                break
        if ok:
            return p
    return None
TOK = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])')
def block(text, path):
    stack, pending = [], None
    for m in TOK.finditer(text):
        if m.group(2) == "{":
            stack.append(((pending or "").lower(), m.start()))
            pending = None
        elif m.group(2) == "}":
            if not stack:
                return None
            k, o = stack.pop()
            if [x for x, _ in stack] + [k] == path:
                return o, m.start()
            pending = None
        elif pending is None:
            pending = m.group(1)
        else:
            pending = None
    return None
def values(text, o, c):
    out, depth, pending = {}, 0, None
    for m in TOK.finditer(text, o + 1, c):
        if m.group(2) == "{":
            depth += 1; pending = None
        elif m.group(2) == "}":
            depth -= 1
        elif depth == 0:
            if pending is None:
                pending = m
            else:
                out[pending.group(1).lower()] = (m.group(1), m.start(1), m.end(1)); pending = None
    return out
def line_start(text, i):
    return text.rfind("\n", 0, i) + 1
def set_key(text, path, key, val):
    b = block(text, path)
    if b is None:
        pb = block(text, path[:-1])
        if pb is None:
            return None
        ls = line_start(text, pb[1]); ind = text[ls:pb[1]]
        text = text[:ls] + '%s\t"%s"\n%s\t{\n%s\t}\n' % (ind, "ShaderCacheManager", ind, ind) + text[ls:]
        b = block(text, path)
        if b is None:
            return None
    v = values(text, *b)
    if key.lower() in v:
        _, s, e = v[key.lower()]
        return text[:s] + val + text[e:]
    ls = line_start(text, b[1]); ind = text[ls:b[1]]
    return text[:ls] + '%s\t"%s"\t\t"%s"\n' % (ind, key, val) + text[ls:]
PATH = ["installconfigstore", "software", "valve", "steam", "shadercachemanager"]
env = env_of_session()
if env is None:
    print(json.dumps({"session": False})); sys.exit(0)
out = {"session": True}
if mode == "stop":
    out["steam"] = close_steam(env, 45)
    print(json.dumps(out)); sys.exit(0)
d = steam_dir()
f = d + "/config/config.vdf" if d else None
bg = "no_config"
if f and os.path.isfile(f) and not os.path.islink(f):
    text = open(f, encoding="utf-8", errors="replace").read()
    b = block(text, PATH)
    v = values(text, *b) if b else {}
    if v.get("disableshadercache", ("0",))[0] == "1":
        bg = "precache_off"                       # the person turned pre-caching off: left as it is
    elif v.get("enableshaderbackgroundprocessing", ("0",))[0] == "1":
        bg = "already"
    elif not want_bg:
        bg = "off"
    else:
        if steam_up() and close_steam(env, 60) == "still":
            bg = "steam_busy"                     # Steam keeps its settings in memory and writes them at exit: never edit under it
        else:
            text = open(f, encoding="utf-8", errors="replace").read()
            new = set_key(text, PATH, "EnableShaderBackgroundProcessing", "1")
            if new is None:
                bg = "no_config"
            else:
                bak = f + ".bridgeai-before-prep"
                if not os.path.lexists(bak):
                    open(bak, "w", encoding="utf-8").write(text)
                open(f + ".bridgeai-tmp", "w", encoding="utf-8").write(new)
                os.replace(f + ".bridgeai-tmp", f)
                bg = "set"
out["bg"] = bg
if steam_up():
    out["steam"] = "running"
else:
    subprocess.Popen(["setsid", "-f", STEAM, "-silent"], env=env, cwd=HOME, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    out["steam"] = "started"
print(json.dumps(out))
'''


def _container(name):
    return f"{name}doc"


class Controller:
    """One per Places object: at most one run at a time, in its own thread. hooks: busy() -> None|word, hold() -> None|word, release(), log(text)."""

    def __init__(self, places, hooks, ss, now=None, sleep=None):
        self.p, self.hooks, self.ss = places, hooks, ss
        self.now = now or places.now
        self.wake = threading.Event()
        self._sleep = sleep
        self.lock = threading.Lock()
        self.status = {"state": "idle"}
        self.thread = None
        self.budget = Budget(os.path.join(os.path.dirname(places.state_path), "night-prep.json"), self.now)

    def log(self, text):
        try:
            (self.hooks.get("log") or print)(text)
        except Exception:
            pass

    def sleep(self, s):
        if self._sleep:
            self._sleep(s)
        else:
            self.wake.wait(s)
            self.wake.clear()

    # -- what the gate calls
    def start(self, wait=False):
        with self.lock:
            if self.status.get("state") == "running":
                return 409, dict(self.status)
            c = cfg()
            b = self.budget.load()
            todo, skipped = plan(self.p.names(), self.p.settings, self.p.container_state, self.p.restoring, self.now(), c, b, self.hooks["busy"]())
            self.status = {"state": "running" if todo else "nothing", "night": b["night"], "todo": list(todo),
                           "skipped": [{"place": n, "why": w} for n, w in skipped], "results": [], "started": int(self.now())}
            for n, w in skipped:
                if w not in ("done_tonight",):
                    self.log(f"night prep {n}: skipped ({w})")
            if not todo:
                return 200, dict(self.status)
            self.thread = threading.Thread(target=self._run, args=(todo, c), daemon=True)
            self.thread.start()
        if wait:
            self.thread.join()
        return 202, dict(self.status)

    def get(self):
        with self.lock:
            return dict(self.status)

    # -- the run
    def _run(self, todo, c):
        why = self.hooks["hold"]()
        if why:
            with self.lock:
                self.status.update(state="done", stopped=f"gate_busy:{why}")
            self.log(f"night prep: the card is not free ({why}): nothing tonight")
            return
        try:
            b = self.budget.load()                            # once: the whole run belongs to the night it started in, past noon too
            for n in todo:
                b = self.budget.same_night(b)
                left = c["night_s"] - b["spent_s"]
                if left <= 0:
                    self._result(n, {"place": n, "outcome": "skipped", "why": "night_cap"})
                    continue
                if not in_hours(c["hours"], self.now()):      # a run that advances goes on; no new place is opened outside the hours
                    self._result(n, {"place": n, "outcome": "skipped", "why": "outside_hours"})
                    continue
                free = free_bytes(self.p.root)
                if free is not None and free < c["min_free"]:
                    self._result(n, {"place": n, "outcome": "skipped", "why": "disk_low"})
                    continue
                if self.p.restoring(n):                       # it may have started hours after the plan was made
                    self._result(n, {"place": n, "outcome": "skipped", "why": "restoring"})
                    continue
                others = [x for x in self.p.names() if x != n and self.p.container_state(x) in ("running", "paused", "restarting")]
                if others:
                    self._result(n, {"place": n, "outcome": "skipped", "why": "place_running"})
                    break
                busy = self.hooks["busy"]()
                if busy:
                    self._result(n, {"place": n, "outcome": "skipped", "why": "gate_busy"})
                    break
                res = self.prep_one(n, c, left)
                with _BUDGET_LOCK:
                    b = self.budget.same_night(b)
                    b["spent_s"] = b["spent_s"] + res.get("secs", 0)
                    b["done"][n] = res["outcome"]
                    try:
                        self.budget.save(b)
                    except OSError as e:                      # `b` still holds it for the rest of this run
                        self.log(f"night prep {n}: the night's file could not be written ({type(e).__name__})")
                self._result(n, res)
                if res["outcome"] in ("handover", "left") or res.get("why") in ("other_place", "gate_busy", "state_unknown+stop_failed"):
                    break                                     # a person (or other work) is on the host now: no more places tonight
        finally:
            self.hooks["release"]()
            with self.lock:
                self.status["state"] = "done"
                self.status["ended"] = int(self.now())

    def _result(self, n, res):
        with self.lock:
            self.status["results"].append(res)
        if res.get("outcome") == "skipped":
            self.log(f"night prep {n}: skipped ({res.get('why')})")

    def _exec_py(self, name, *args, timeout=100):
        rc, out = self.p.docker("exec", "-i", "-u", self.p.user(name), "-e", "HOME=/config", _container(name), "timeout", str(int(timeout - 10)), "python3",
                                "-I", "-B", "-", *args, stdin=STEAM_PY, timeout=timeout)
        try:
            v = json.loads(out.strip().splitlines()[-1]) if rc == 0 and out.strip() else None
            return v if isinstance(v, dict) else None
        except (ValueError, IndexError):
            return None

    def _steam_up(self, name):
        rc, out = self.p.docker("exec", _container(name), "pgrep", "-x", "steam", timeout=20)
        return rc == 0 and bool(out.strip())

    def _io_bytes(self, name):
        """Bytes the place's container has received, sent, read and written since it started, or None when docker cannot tell."""
        rc, out = self.p.docker("stats", "--no-stream", "--format", "{{.NetIO}} / {{.BlockIO}}", _container(name), timeout=20)
        v = [parse_bytes(x) for x in out.strip().split("/")] if rc == 0 else []
        return sum(v) if len(v) == 4 and None not in v else None

    def prep_one(self, n, c, budget_left):
        p, t0 = self.p, int(self.now())
        night = p.__dict__.setdefault("_night", {})
        settle(p, n)                                          # a cut run's mark is recorded before this one overwrites it
        night[n] = {"since": t0, "handover": False, "wake": self.wake}
        set_mark(p, n, night_prep={"since": t0})
        res, keep_mark = {"place": n, "start": t0}, False
        try:
            rc, _ = p.docker("start", _container(n), timeout=120)
            if rc != 0:
                res.update(outcome="skipped", why="start_failed", secs=0)
                return res
            self.log(f"night prep {n}: started (nobody connected)")
            steam, session, bg, last_busy, t_steam, x_base = None, False, None, t0, None, None
            busy_s, prev_work, prev_act, t_look, seen, io_mark, t_moved, gap = {}, set(), set(), t0, set(), None, t0, 0
            blind = 0
            while True:
                now = int(self.now())
                elapsed = now - t0
                cs = p.container_state(n)
                blind = blind + 1 if cs == "missing" else 0   # "missing" is also what a failed docker inspect gives
                o = {"running": cs == "running", "unknown": blind, "handover": night.get(n, {}).get("handover"), "elapsed": elapsed,
                     "budget_left": budget_left - elapsed}
                if blind >= BLIND_LOOKS:                      # before giving up: somebody may be in it
                    p.activity(n)
                    o["viewers"] = (getattr(p, "viewers", {}) or {}).get(n)
                if o["running"] and not o["handover"]:
                    idle, cpu = p.activity(n)
                    o["viewers"] = (getattr(p, "viewers", {}) or {}).get(n)
                    if idle is not None:                      # X's idle time counts from its start: a touch is a last input later than that
                        last_in = now - idle
                        x_base = last_in if x_base is None else min(x_base, last_in)
                        o["touched"] = idle <= p.active_s and last_in - x_base > 10
                    o["game_open"] = bool(p.game_open(n))
                    o["others_running"] = any(p.container_state(x) in ("running", "paused", "restarting") for x in p.names() if x != n)
                    o["gate_busy"] = self.hooks["busy"]()
                    if not session:
                        got = self._exec_py(n, "start", "1" if c["bg"] else "0")
                        if got and got.get("session"):
                            session, bg, steam = True, got.get("bg"), got.get("steam") in ("started", "running")
                            t_steam = last_busy = now                 # Steam's own clock: it needs a while to log in and look for updates
                            self.log(f"night prep {n}: Steam {got.get('steam')}, background shader processing: {bg}")
                    elif not steam:
                        steam = self._steam_up(n)
                    o["session"], o["steam"] = session, (steam if session else None)
                    runs, dls, states = self.ss.read_place(p, n)
                    live = p.prep(n) or {}
                    # working: what Steam is at now (a replay, an open download, however long since its last line); act adds what waits
                    working = {d["appid"] for d in dls if d.get("outcome") == "open" and d.get("start", 0) >= t0 - 60}
                    if live.get("appid"):
                        working.add(str(live["appid"]))
                    act = working | {a for a, s in (states or {}).items() if s.get("pending")}
                    for a in act:                             # measured for every game, whatever comes of it; queue time is not counted
                        busy_s[a] = busy_s.get(a, 0) + (now - t_look if a in working and a in prev_work else 0)
                    # is it advancing? something Steam's logs had not shown, a game entering or leaving the work for the first time, a busy
                    # CPU, or bytes moving. A retry that goes round the same numbers is none of these.
                    marks = steam_marks(runs, dls, states, t0) | {("work", a) for a in act} | {("left", a) for a in busy_s if a not in act}
                    new, seen = marks - seen, seen | marks
                    io = self._io_bytes(n)
                    grew = io is not None and io_mark is not None and io - io_mark >= STALL_IO_BYTES
                    if io is not None and (io_mark is None or grew):
                        io_mark = io
                    hot = cpu is not None and cpu >= p.busy_cpu
                    if act:
                        last_busy = now
                    elif (hot or grew) and t_steam is not None and now - t_steam < c["stall_s"]:
                        last_busy = now                       # Steam updating itself or logging in: nothing in its logs yet
                    if act and prev_act:
                        gap = max(gap, now - t_moved)
                    if new or hot or grew:
                        t_moved = now
                    prev_work, prev_act, t_look = working, act, now
                    free = free_bytes(p.root)
                    o["disk_low"] = free is not None and free < c["min_free"]
                    o["stalled_s"] = now - t_moved
                    o["active"] = {a: busy_s[a] for a in act}
                    o["quiet_s"] = now - last_busy
                    o["since_steam"] = now - t_steam if t_steam is not None else 0
                    set_mark(p, n, night_prep={"since": t0, "last": now, "gap_s": int(gap), "busy": {a: int(s) for a, s in busy_s.items()}})
                action, why = verdict(o, c)
                if action == "wait":
                    self.sleep(c["poll_s"])
                    continue
                end_active = sorted(o.get("active") or (prev_act if why == "state_unknown" else ())) if action == "stop" else []
                break
            # the end
            if o.get("running"):
                try:
                    self.ss.tick(p, n)                       # a replay that ended since the clock's last look goes into the history now
                except Exception:
                    pass
                runs, dls, _ = self.ss.read_place(p, n)
            else:
                runs, dls = (self.ss._watch(p).cache.get(n) or (None, [], []))[1:]
            games = summarize(runs, dls, t0, end_active, why, busy_s)
            names = {}
            if o.get("running"):
                for g in games:
                    try:
                        names[g["appid"]] = p.game_name(n, "steam:" + g["appid"])
                    except Exception:
                        names[g["appid"]] = ""
            if action == "stop":
                if p.game_open(n):                           # a game opened in the last seconds: never closed
                    action, why = "leave", "game_open"
                else:
                    self._exec_py(n, "stop", timeout=70)
                    rc, _ = p.docker("stop", "-t", "20", _container(n), timeout=60)
                    if rc != 0:
                        keep_mark = why == "state_unknown"    # it may still run: left marked, the gate's clock stops it quietly later
                        why = (why or "") + "+stop_failed"
            if action in ("handover", "leave"):
                now = int(self.now())
                p.__dict__.setdefault("_night_kept", set()).add((n, t0))     # the person's now, even if the mark cannot be cleared
                set_mark(p, n, last_active=now, opened_at=now, warned_at=None, warn_step=None, closed_at=None, closed_reason=None)
            outcome = {"stop": "done" if why == "done" else "stopped", "handover": "handover", "leave": "left", "end": "ended"}[action]
            res.update(outcome=outcome, why=why, secs=int(self.now()) - t0, gap_s=int(gap), games=games, bg=bg)
            for g in games:
                self.log(game_line(n, g, names.get(g["appid"], "")))
            self.log(f"night prep {n}: {outcome} ({why}) after {res['secs']} s, {len(games)} game(s), longest without advancing {res['gap_s']} s")
            try:
                self.ss.history(p).add({"t": "prep", "place": n, "appid": "", "kind": "", "start": t0, "end": int(self.now()), "outcome": outcome,
                                        "why": why, "secs": res["secs"], "gap_s": res["gap_s"], "bg": bg if bg in ("set", "already", "precache_off", "no_config", "steam_busy", "off") else None,
                                        "games": games})
            except OSError:
                pass
            return res
        finally:
            if not keep_mark:
                set_mark(p, n, night_prep=None)      # cleared while the prep still counts as active: no look takes it for a cut run
            night.pop(n, None)


# ---- the gate's side
def _shader_stats():
    import importlib.util, sys
    ss = sys.modules.get("shader_stats")
    if ss is None:
        spec = importlib.util.spec_from_file_location("shader_stats", os.path.join(os.path.dirname(os.path.abspath(__file__)), "shader_stats.py"))
        ss = importlib.util.module_from_spec(spec)
        sys.modules["shader_stats"] = ss
        spec.loader.exec_module(ss)
    return ss


def set_mark(places, name, **kv):
    """A write to the place's state that never raises: a full or read-only state disk must not end the run and leave the place running."""
    try:
        places._mark(name, **kv)
    except OSError:
        pass


def settle(places, name):
    """A night_prep mark with no prep running is a run that was cut (reboot, power cut, gate restart): its times are recorded and the mark
    cleared. True when there was one. Never raises."""
    if active(places, name):
        return False
    mark = (places.load().get(name) or {}).get("night_prep")
    if not mark or active(places, name):             # asked again: a prep may have begun while the state was read
        return False
    try:
        lost(places, name, mark)
    except Exception:
        pass
    set_mark(places, name, night_prep=None)
    return True


def lost(places, name, mark):
    """A prep that was cut: its time is still measured, from what the last look left in the place's mark, written to the history and charged
    to the night (unless that night is over). A run already in the history (same place, same start) is neither written nor charged again."""
    since = mark.get("since") if isinstance(mark, dict) else None
    if not isinstance(since, (int, float)):
        return
    since, last = int(since), int(mark.get("last") or since)
    games = [{"appid": a, "dl_bytes": 0, "shader_dl_bytes": 0, "pipelines": 0, "secs": 0, "busy_s": int(s), "result": "cut"}
             for a, s in sorted((mark.get("busy") or {}).items())]
    if not _shader_stats().history(places).add({"t": "prep", "place": name, "appid": "", "kind": "", "start": since, "end": last, "outcome": "lost",
                                                "why": "gate_restart", "secs": last - since, "gap_s": int(mark.get("gap_s") or 0), "bg": None,
                                                "games": games}):
        return
    budget = Budget(os.path.join(os.path.dirname(places.state_path), "night-prep.json"), places.now)
    with _BUDGET_LOCK:
        v = budget.load()
        if v["night"] == night_key(since):
            v["spent_s"] += last - since
            budget.save(v)


def controller(places, hooks=None):
    ctl = places.__dict__.get("_night_ctl")
    if ctl is None and hooks is not None:
        ctl = places.__dict__.setdefault("_night_ctl", Controller(places, hooks, _shader_stats()))
    return ctl


def start(places, hooks):
    return controller(places, hooks).start()


def status(places):
    ctl = controller(places)
    return ctl.get() if ctl else {"state": "idle"}


def handover(places, name):
    """The door or the bot opened a place that the night prep runs: hand it over now (the prep sees it at its next look, woken at once)."""
    n = (places.__dict__.get("_night") or {}).get(name)
    if n is None:
        return False
    n["handover"] = True
    if n.get("wake"):
        n["wake"].set()
    return True


def active(places, name):
    return name in (places.__dict__.get("_night") or {})
