#!/usr/bin/env python3
"""night_prep: while nobody uses the GPU host, open each games place that opted in, with nobody connected, let Steam download the pending game
updates and compile their Vulkan shaders in the background, then close the place cleanly. So the person who opens a game after an update plays at
once instead of waiting minutes for the download and Steam's shader pre-compile (Fossilize replay).

Who: a place whose .settings.json has "night_prep": true (place.py night-prep NAME on; default off) and that is a games place.
When: the GPU host's "before sleep" window (gpu-host-sleep's before.d hook 40-places-prep calls POST /host/nightprep and waits), so the host is
already idle: no place runs, nobody is connected, the gate has no work. At most once per place per night (a night runs noon to noon, local time),
within PLACE_PREP_HOURS when set ("1-7": only from 01:00 to 06:59), and at most PLACE_PREP_NIGHT_S seconds per night in all places together.
How: the gate holds the card for the task "nightprep" (its power profile applies, sleep_ok is false), starts the place's container with no
notice to anyone, waits for the desktop session, turns on Steam's "Allow background processing of Vulkan shaders" in the place's Steam
(config/config.vdf: InstallConfigStore > Software > Valve > Steam > ShaderCacheManager > "EnableShaderBackgroundProcessing" "1"; written only
while Steam is closed, a copy of the file kept once as config.vdf.bridgeai-before-prep; a Steam with pre-caching off, "DisableShaderCache"
"1", is left as it is) and starts Steam minimized (-silent, no game). Then every PLACE_PREP_POLL_S it looks:
  - somebody connects (web or Moonlight), touches the screen, or the door / the bot opens the place: it hands the place over at once (the place
    stays on, the idle clock starts from now) and the whole run ends;
  - a game is open: never closed; the place is left to the normal clock;
  - another place starts, or the gate gets work (a service, a lease, a person's game on the host): it stops this place and ends the run;
  - the night's time runs out (night_cap), or one game has kept Steam busy (downloading, queued, compiling) for PLACE_PREP_GAME_S (game_cap):
    it stops the place;
  - done: after at least PLACE_PREP_MIN_S, PLACE_PREP_SETTLE_S with nothing to do (no shader replay, no download open, no update pending).
Stopping is clean: Steam is asked to shut down (steam -shutdown, up to 45 s), then docker stop. Never a notice to the person or their bot.
Each game gets a log line (updated: bytes; shaders: pipelines and seconds; or skipped and why) and the place's summary goes into the places history
(places-history.jsonl, a "prep" row: numbers and fixed words only). The dedupe (before.d 50) runs after it, so new game files get shared.
"""
import json
import os
import re
import threading
import time

PREP_TASK = "nightprep"


def cfg():
    e = os.environ.get
    return {"hours": e("PLACE_PREP_HOURS", "").strip(), "night_s": float(e("PLACE_PREP_NIGHT_S", "1500")), "game_s": float(e("PLACE_PREP_GAME_S", "900")),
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
    {appid: seconds Steam has been busy with it: downloading, queued, compiling}, quiet_s (seconds with nothing active)."""
    if not o.get("running"):
        return "end", "stopped_outside"
    if o.get("handover") or (o.get("viewers") or 0) > 0 or o.get("touched"):
        return "handover", "person"
    if o.get("game_open"):
        return "leave", "game_open"                       # never closed with a game open; the normal clock has it from now
    if o.get("others_running"):
        return "stop", "other_place"
    if o.get("gate_busy"):
        return "stop", "gate_busy"
    if o.get("budget_left", 1) <= 0:
        return "stop", "night_cap"
    if not o.get("session") and o.get("elapsed", 0) >= c["ready_s"]:
        return "stop", "no_session"
    if o.get("session") and o.get("steam") is False and o.get("elapsed", 0) >= c["ready_s"] + c["steam_s"]:
        return "stop", "no_steam"
    long = [a for a, s in (o.get("active") or {}).items() if s >= c["game_s"]]
    if long:
        return "stop", "game_cap:" + sorted(long)[0]
    if o.get("steam") and o.get("since_steam", 0) >= c["min_s"] and not o.get("active") and o.get("quiet_s", 0) >= c["settle_s"]:
        return "stop", "done"
    return "wait", None


def summarize(runs, dls, t0, end_active, why):
    """Per game, what happened since t0: [{"appid", "dl_bytes", "shader_dl_bytes", "pipelines", "secs", "result"}], result one of
    updated, shaders, updated+shaders, cut (a replay or download stopped before its end), skipped:<why> (still busy at the stop)."""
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
    for a in end_active:
        games.setdefault(a, {"appid": a, "dl_bytes": 0, "shader_dl_bytes": 0, "pipelines": 0, "secs": 0, "cut": False})
    out = []
    for a, g in sorted(games.items()):
        parts = (["updated"] if g["dl_bytes"] or g["shader_dl_bytes"] else []) + (["shaders"] if g["pipelines"] else [])
        if a in end_active:
            res = "skipped:" + (why if why in ("night_cap", "other_place", "gate_busy") or str(why).startswith("game_cap") else "busy_at_stop")
        elif g["cut"]:
            res = "cut"
        else:
            res = "+".join(parts) or "nothing"
        g.pop("cut")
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
            for n in todo:
                b = self.budget.load()
                left = c["night_s"] - b["spent_s"]
                if left <= 0:
                    self._result(n, {"place": n, "outcome": "skipped", "why": "night_cap"})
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
                b = self.budget.load()
                b["spent_s"] = b["spent_s"] + res.get("secs", 0)
                b["done"][n] = res["outcome"]
                self.budget.save(b)
                self._result(n, res)
                if res["outcome"] in ("handover", "left") or res.get("why") in ("other_place", "gate_busy"):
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
                                "-", *args, stdin=STEAM_PY, timeout=timeout)
        try:
            v = json.loads(out.strip().splitlines()[-1]) if rc == 0 and out.strip() else None
            return v if isinstance(v, dict) else None
        except (ValueError, IndexError):
            return None

    def _steam_up(self, name):
        rc, out = self.p.docker("exec", _container(name), "pgrep", "-x", "steam", timeout=20)
        return rc == 0 and bool(out.strip())

    def prep_one(self, n, c, budget_left):
        p, t0 = self.p, int(self.now())
        night = p.__dict__.setdefault("_night", {})
        night[n] = {"since": t0, "handover": False, "wake": self.wake}
        p._mark(n, night_prep={"since": t0})
        res = {"place": n, "start": t0}
        try:
            rc, _ = p.docker("start", _container(n), timeout=120)
            if rc != 0:
                res.update(outcome="skipped", why="start_failed", secs=0)
                return res
            self.log(f"night prep {n}: started (nobody connected)")
            steam, session, bg, first_seen, last_busy, t_steam, x_base = None, False, None, {}, t0, None, None
            while True:
                now = int(self.now())
                elapsed = now - t0
                o = {"running": p.container_state(n) == "running", "handover": night.get(n, {}).get("handover"), "elapsed": elapsed,
                     "budget_left": budget_left - elapsed}
                if o["running"] and not o["handover"]:
                    idle, _ = p.activity(n)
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
                    act = set()
                    if live.get("appid"):
                        act.add(str(live["appid"]))
                    act |= {d["appid"] for d in dls if d.get("outcome") == "open" and now - (d.get("last") or 0) < 600 and d.get("start", 0) >= t0 - 60}
                    act |= {a for a, s in (states or {}).items() if s.get("pending")}
                    for a in list(first_seen):
                        if a not in act:
                            first_seen.pop(a)
                    for a in act:
                        first_seen.setdefault(a, now)
                    if act:
                        last_busy = now
                    o["active"] = {a: now - first_seen[a] for a in act}
                    o["quiet_s"] = now - last_busy
                    o["since_steam"] = now - t_steam if t_steam is not None else 0
                action, why = verdict(o, c)
                if action == "wait":
                    self.sleep(c["poll_s"])
                    continue
                end_active = sorted((o.get("active") or {}).keys()) if action == "stop" else []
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
            games = summarize(runs, dls, t0, end_active, why)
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
                        why = (why or "") + "+stop_failed"
            if action in ("handover", "leave"):
                now = int(self.now())
                p._mark(n, last_active=now, opened_at=now, warned_at=None, warn_step=None, closed_at=None, closed_reason=None)
            outcome = {"stop": "done" if why == "done" else "stopped", "handover": "handover", "leave": "left", "end": "ended"}[action]
            res.update(outcome=outcome, why=why, secs=int(self.now()) - t0, games=games, bg=bg)
            for g in games:
                self.log(game_line(n, g, names.get(g["appid"], "")))
            self.log(f"night prep {n}: {outcome} ({why}) after {res['secs']} s, {len(games)} game(s)")
            try:
                self.ss.history(p).add({"t": "prep", "place": n, "appid": "", "kind": "", "start": t0, "end": int(self.now()), "outcome": outcome,
                                        "why": why, "secs": res["secs"], "bg": bg if bg in ("set", "already", "precache_off", "no_config", "steam_busy", "off") else None,
                                        "games": games})
            except OSError:
                pass
            return res
        finally:
            night.pop(n, None)
            p._mark(n, night_prep=None)


# ---- the gate's side
def controller(places, hooks=None):
    ctl = places.__dict__.get("_night_ctl")
    if ctl is None and hooks is not None:
        import importlib.util, sys
        ss = sys.modules.get("shader_stats")
        if ss is None:
            spec = importlib.util.spec_from_file_location("shader_stats", os.path.join(os.path.dirname(os.path.abspath(__file__)), "shader_stats.py"))
            ss = importlib.util.module_from_spec(spec)
            sys.modules["shader_stats"] = ss
            spec.loader.exec_module(ss)
        ctl = places.__dict__.setdefault("_night_ctl", Controller(places, hooks, ss))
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
