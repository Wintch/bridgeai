#!/usr/bin/env python3
"""Offline checks for night_prep.py: which places are prepared tonight, the run's decisions (done, a person connects, the door opens it, a game
is open, another place starts, the time caps, the gate busy), the summary per game, no notice to anyone, the gate's lost prep, Steam's setting
in config.vdf, and the before-sleep hook. The real Places (place_control.py) and shader_stats.py with a fake docker and fake time.
Run: python3 -I night_prep_selftest.py"""
import calendar, importlib.util, json, os, subprocess, sys, tempfile, time
import atexit as _a, shutil as _s
tmp = tempfile.mkdtemp(prefix="selftest-"); _a.register(_s.rmtree, tmp, True)
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        fails.append(name)


def load(mod):
    spec = importlib.util.spec_from_file_location(mod, os.path.join(HERE, mod + ".py"))
    m = importlib.util.module_from_spec(spec); sys.modules[mod] = m; spec.loader.exec_module(m)
    return m


for k in [k for k in os.environ if k.startswith("PLACE_PREP_")]:
    del os.environ[k]
os.environ["PLACES_ROOT"] = os.path.join(tmp, "places")
ss, pc, np = load("shader_stats"), load("place_control"), load("night_prep")
np.free_bytes = lambda path: W.get("free", 1e12)              # the disk of the places, faked: this machine's /tmp says nothing about it

T0 = calendar.timegm((2026, 12, 1, 6, 0, 0, 0, 0, 0))          # 03:00 in Buenos Aires
clock = [float(T0)]
root = os.path.join(tmp, "places")
G, C = "12210", "10090"


def stamp(t):
    return time.strftime("[%Y-%m-%d %H:%M:%S]", time.gmtime(t))


# ---- the world the fake docker shows: container states, who watches, a game, Steam's replay, its logs
W = {}


def reset_world():
    W.clear()
    W.update(state={}, viewers={}, idle={}, game={}, live={}, steam={}, calls=[], at={}, cpu={}, io={},
             start_answer={"session": True, "bg": "set", "steam": "started"})


def make_place(name, settings, state="exited"):
    d = os.path.join(root, name)
    os.makedirs(os.path.join(d, "desktop", ".steam", "debian-installation", "logs"), exist_ok=True)
    open(os.path.join(d, ".gate.hash"), "w").write("x" * 64)
    open(os.path.join(d, ".settings.json"), "w").write(json.dumps(settings))
    for f in ("shader_log.txt", "content_log.txt"):
        open(os.path.join(d, "desktop", ".steam", "debian-installation", "logs", f), "w").write("")
    W["state"][name] = state


def log_line(name, kind, t, text):
    with open(os.path.join(root, name, "desktop", ".steam", "debian-installation", "logs", kind + "_log.txt"), "a") as f:
        f.write(f"{stamp(t)} {text}\n")


def cname(c):
    return c[:-3] if c.endswith("doc") else c


def fake_run(argv, stdin=None, timeout=30):
    W["calls"].append(argv)
    if argv[0] == "nvidia-smi":
        return 1, ""
    if argv[0] != "docker":
        return 1, ""
    a = argv[1:]
    c = next((x for x in a if x.endswith("doc")), None)
    n = cname(c) if c else None
    if a[0] == "inspect":
        if n not in W["state"]:
            return 1, ""
        if "{{.State.Status}}" in a and W.get("blind", {}).get(n, 0) > 0:    # docker inspect fails this many times
            W["blind"][n] -= 1
            return 1, ""
        return (0, W["state"][n] + "\n") if "{{.State.Status}}" in a else (0, "")
    if a[0] == "start":
        W["state"][n] = "running"; W["at"][n] = clock[0] + W.get("xdelay", 0)
        return 0, ""
    if a[0] == "stop":
        if W.get("stop_fails"):
            return 1, ""
        W["state"][n] = "exited"
        return 0, ""
    if a[0] == "stats":
        if any("NetIO" in x for x in a):
            return 0, W["io"].get(n, "1.2kB / 800B / 0B / 0B") + "\n"
        return 0, W["cpu"].get(n, "1.0%") + "\n"
    if a[0] == "exec":
        if stdin == pc.PROBE:
            if clock[0] < W["at"].get(n, 0):
                return 3, ""                                   # X not up yet: the probe cannot open the display
            idle = W["idle"].get(n, int(clock[0] - W["at"].get(n, clock[0])))
            return 0, f"{idle} {W['viewers'].get(n, 0)} 0\n"
        if stdin == np.STEAM_PY:
            mode = a[a.index("-") + 1]
            if mode == "start":
                W["steam"][n] = True
                return 0, json.dumps(W["start_answer"]) + "\n"
            W["steam"][n] = False
            return 0, json.dumps({"session": True, "steam": "closed"}) + "\n"
        if "pgrep" in a and "-x" in a and "steam" in a:
            return (0, "77\n") if W["steam"].get(n) else (1, "")
        if "pgrep" in a:
            return (0, "42 game.exe\n") if W["game"].get(n) else (1, "")
        if "-c" in a and a[a.index("-c") + 1] == pc.Places.PREP_PY:
            v = W["live"].get(n)
            return 0, (f"{v}|40|Grand Theft Auto IV\n" if v else "\n")
        if "-c" in a and a[a.index("-c") + 1] == pc.Places.GAMES_PY:
            return 0, json.dumps([{"store": "steam", "id": G, "name": "Grand Theft Auto IV"}, {"store": "steam", "id": C, "name": "Call of Duty: World at War"}])
        return 0, ""
    return 0, ""


SCRIPT = {}                                       # time offset -> action, run when the fake clock passes it


def fake_sleep(s):
    t1 = clock[0] + s
    for off in sorted(SCRIPT):
        if clock[0] < T_RUN[0] + off <= t1:
            SCRIPT[off]()
    clock[0] = t1


T_RUN = [T0]
HOOK = {"busy": None, "hold": [], "release": 0, "log": []}


def hooks():
    return {"busy": lambda: HOOK["busy"], "hold": lambda: (HOOK["hold"].append(1), HOOK.get("hold_why"))[1],
            "release": lambda: HOOK.__setitem__("release", HOOK["release"] + 1), "log": lambda t: HOOK["log"].append(t)}


def new_places():
    st = os.path.join(tmp, "st")
    p = pc.Places(root=root, state_path=os.path.join(st, "places.json"), run=fake_run, now=lambda: clock[0])
    return p


def run_prep(p, env=None):
    for k in [k for k in os.environ if k.startswith("PLACE_PREP_")]:
        del os.environ[k]
    os.environ.update({"PLACE_PREP_POLL_S": "15", **(env or {})})
    HOOK.update(hold=[], release=0, log=[])
    T_RUN[0] = clock[0]
    ctl = np.Controller(p, hooks(), ss, now=lambda: clock[0], sleep=fake_sleep)
    p.__dict__["_night_ctl"] = ctl
    code, out = ctl.start(wait=True)
    return code, ctl.get()


# ---- pure parts
check("a night runs noon to noon: 23:00 and 03:00 the next day are the same night", np.night_key(T0 - 4 * 3600) == np.night_key(T0), True)
check("hours: empty = any time; 1-7 holds 03:00; 22-2 wraps midnight; a bad spec never holds",
      (np.in_hours("", T0), np.in_hours("1-7", T0), np.in_hours("22-2", T0 - 5 * 3600), np.in_hours("8-20", T0), np.in_hours("x", T0)),
      (True, True, True, False, False))
base_o = {"running": True, "session": True, "steam": True, "elapsed": 300, "since_steam": 300, "budget_left": 900, "active": {}, "quiet_s": 130}
c = np.cfg()
check("verdict: nothing to do for a while after Steam started = done", np.verdict(dict(base_o), c), ("stop", "done"))
check("verdict: not before PLACE_PREP_MIN_S of Steam", np.verdict(dict(base_o, since_steam=100), c), ("wait", None))
check("verdict: a person watching hands it over, before anything else", np.verdict(dict(base_o, viewers=1, others_running=True), c), ("handover", "person"))
check("verdict: the door or the bot opened it: handed over", np.verdict(dict(base_o, handover=True), c), ("handover", "person"))
check("verdict: a game open is never closed", np.verdict(dict(base_o, game_open=True, budget_left=0), c), ("leave", "game_open"))
check("verdict: one game busy past PLACE_PREP_GAME_S, the backstop", np.verdict(dict(base_o, active={G: c["game_s"] + 1, C: 10}), c), ("stop", "game_cap:" + G))
check("verdict: half an hour of work that advances is normal: wait", np.verdict(dict(base_o, elapsed=2400, active={G: 1800}, stalled_s=15, budget_left=9999), c),
      ("wait", None))
check("verdict: work and nothing advancing for PLACE_PREP_STALL_S: stalled; a second less, wait",
      (np.verdict(dict(base_o, active={G: 700}, stalled_s=c["stall_s"]), c), np.verdict(dict(base_o, active={G: 700}, stalled_s=c["stall_s"] - 1), c)),
      (("stop", "stalled:" + G), ("wait", None)))
check("verdict: nothing to do is never stalled, it is done", np.verdict(dict(base_o, stalled_s=9999), c), ("stop", "done"))
check("sizes as docker stats prints them", [np.parse_bytes(x) for x in ("0B", "3.6GB ", "1e+03kB", "1.5KiB", "n/a", "")],
      [0.0, 3.6e9, 1e6, 1536.0, None, None])
check("verdict: the night's time is over", np.verdict(dict(base_o, active={G: 10}, budget_left=0), c), ("stop", "night_cap"))
check("verdict: still busy with a game: wait", np.verdict(dict(base_o, active={G: 10}), c), ("wait", None))
check("verdict: stopped from outside", np.verdict(dict(base_o, running=False), c), ("end", "stopped_outside"))
check("verdict: no desktop session after PLACE_PREP_READY_S", np.verdict(dict(base_o, session=False, steam=None, elapsed=181), c), ("stop", "no_session"))

# ---- which places tonight
reset_world()
make_place("beta", {"games": True, "night_prep": True, "uid": 3001})
make_place("gamma", {"games": True, "uid": 3002})                      # not opted in
make_place("delta", {"night_prep": True, "uid": 3003})                 # opted in, but not a games place
make_place("eps", {"games": True, "night_prep": False, "uid": 3004})    # opted out
P = new_places()
B = {"night": np.night_key(T0), "spent_s": 0, "done": {}}
todo, sk = np.plan(P.names(), P.settings, P.container_state, P.restoring, T0, np.cfg(), B, None)
check("only opted-in games places; opted-out places are neither done nor listed", (todo, sk), (["beta"], [("delta", "not_games")]))
W["state"]["gamma"] = "running"
check("any place running (somebody on the host): none tonight", np.plan(P.names(), P.settings, P.container_state, P.restoring, T0, np.cfg(), B, None)[0], [])
W["state"]["gamma"] = "exited"
check("the gate busy: none", np.plan(P.names(), P.settings, P.container_state, P.restoring, T0, np.cfg(), B, "services")[1][0], ("beta", "gate_busy"))
check("the night's time spent: none", np.plan(P.names(), P.settings, P.container_state, P.restoring, T0, dict(np.cfg(), night_s=100), dict(B, spent_s=100), None)[1][0],
      ("beta", "night_cap"))
check("outside PLACE_PREP_HOURS: none", np.plan(P.names(), P.settings, P.container_state, P.restoring, T0, dict(np.cfg(), hours="8-20"), B, None)[1][0],
      ("beta", "outside_hours"))
open(os.path.join(root, ".beta.restore-lock"), "w").close()
check("a place being restored is skipped", np.plan(P.names(), P.settings, P.container_state, P.restoring, T0, np.cfg(), B, None)[1][0], ("beta", "restoring"))
os.remove(os.path.join(root, ".beta.restore-lock"))

# ---- a whole run: an update is queued, downloaded, its shaders compiled, then quiet: done and closed
S = lambda off: T_RUN[0] + off
SCRIPT.clear()
SCRIPT.update({
    30: lambda: log_line("beta", "content", S(30), f"AppID {G} state changed : Update Required,Update Queued,"),
    45: lambda: (log_line("beta", "content", S(45), f"AppID {G} update started : download 0/734003200, store 0/0, reuse 0/0, delta 0/0, stage 0/734003200"),
                 log_line("beta", "content", S(46), f"AppID {G} state changed : Update Required,Update Running,Downloading,")),
    180: lambda: (log_line("beta", "content", S(180), f"AppID {G} finished update (BytesDownloaded=734003200, BytesStaged=734003200)"),
                  log_line("beta", "content", S(181), f"AppID {G} state changed : Fully Installed,")),
    190: lambda: (W["live"].__setitem__("beta", G), log_line("beta", "shader", S(190), f"Starting replay of FOZ databases for AppID {G} with x in:"),
                  log_line("beta", "shader", S(300), f"Still replaying {G} (50%, 100000/200000).")),
    400: lambda: (W["live"].pop("beta"), log_line("beta", "shader", S(399), f"Still replaying {G} (99%, 199999/200000)."),
                  log_line("beta", "shader", S(400), "Done with replay, merging x"),
                  log_line("beta", "shader", S(400), f"[ App ID {G} ] fossilize_replay completed, remove from build queue."),
                  log_line("beta", "shader", S(401), f"Destroyed compile job {G}.")),
})
code, st = run_prep(P)
r = (st.get("results") or [{}])[0]
check("the run: started, Steam's update and shaders seen, done once nothing was left, the place closed",
      (code, r.get("outcome"), r.get("why"), W["state"]["beta"], r.get("bg")), (202, "done", "done", "exited", "set"))
check("... and it ended after the replay plus the quiet time, not at the first quiet minute", (500 <= r.get("secs", 0) <= 560, r.get("secs")), (True, r.get("secs")))
check("per game: updated 734 MB and 200,000 pipelines in 210 s", r.get("games"),
      [{"appid": G, "dl_bytes": 734003200, "shader_dl_bytes": 0, "pipelines": 200000, "secs": 210, "busy_s": 315, "result": "updated+shaders"}])
check("a log line per game with its name", any("night prep beta: 12210 (Grand Theft Auto IV): updated 734 MB, shaders 200000 pipelines in 210 s" in l for l in HOOK["log"]),
      True)
stops = [a for a in W["calls"] if a[:2] == ["docker", "stop"]]
steam_stop = [a for a in W["calls"] if a[:2] == ["docker", "exec"] and "stop" in a and "python3" in a]
check("Steam is asked to shut down before the container stops (clean stop), once each", (len(steam_stop), len(stops)), (1, 1))
check("the gate held the card for the task and released it", (len(HOOK["hold"]), HOOK["release"]), (1, 1))
pst = P.load().get("beta", {})
check("the prep leaves no trace in the place's own state: no open/close times, no mark", [k for k in ("opened_at", "closed_at", "closed_reason", "night_prep", "warned_at") if pst.get(k)], [])
check("no notice to the person: nothing sent to the desktop or the bot", any("notify-send" in " ".join(a) or "xfce4-notifyd" in " ".join(a) for a in W["calls"]), False)
hist = [json.loads(l) for l in open(os.path.join(tmp, "st", "places-history.jsonl"))]
prep_rows = [h for h in hist if h["t"] == "prep"]
check("the summary goes into the places history: numbers and fixed words, no name", (len(prep_rows), prep_rows[0]["outcome"], "Grand Theft" in json.dumps(prep_rows)),
      (1, "done", False))
check("the run itself was recorded by shader_stats with its cause (first time here)", [(h["appid"], h["pipelines"], h["cause"]) for h in hist if h["t"] == "run"],
      [(G, 200000, "first")])
code2, st2 = run_prep(P)
check("the same night again: nothing to do (done tonight)", (code2, st2["state"], HOOK["hold"]), (200, "nothing", []))

# ---- a person connects in the middle: handed over at once, the place stays on, no other place is started
reset_world()
make_place("beta", {"games": True, "night_prep": True, "uid": 3001})
make_place("zeta", {"games": True, "night_prep": True, "uid": 3005})
for f in ("night-prep.json",):
    try:
        os.remove(os.path.join(tmp, "st", f))
    except OSError:
        pass
clock[0] += 86400
SCRIPT.clear()
SCRIPT.update({30: lambda: W["live"].__setitem__("beta", G), 60: lambda: W["viewers"].__setitem__("beta", 1)})
code, st = run_prep(P)
res = st["results"]
check("someone connects (web or Moonlight): handed over, the place stays on, and the run ends (no other place)",
      ([(x["place"], x["outcome"]) for x in res], W["state"]["beta"], W["state"]["zeta"]), ([("beta", "handover")], "running", "exited"))
check("... with a fresh idle clock from now, as if the person had opened it", (P.load()["beta"].get("last_active") == int(clock[0]), "night_prep" in P.load()["beta"]),
      (True, False))
check("... and the gate's idle clock treats it as the person's again", np.active(P, "beta"), False)

# ---- a desktop that comes up late is not a touch; a real touch is
reset_world()
make_place("beta", {"games": True, "night_prep": True, "uid": 3001})
os.remove(os.path.join(tmp, "st", "night-prep.json"))
clock[0] += 86400
SCRIPT.clear()
W["xdelay"] = 50                                                                 # X starts 50 s after the container: its idle counter starts then
SCRIPT.update({100: lambda: (W["at"].__setitem__("beta", S(100)), W["live"].__setitem__("beta", G))})   # someone moves the mouse at 100 s
code, st = run_prep(P)
check("X's idle counter starting late is not a touch; a touch after it hands the place over",
      (st["results"][0]["outcome"], st["results"][0]["secs"]), ("handover", 105))
W["xdelay"] = 0

# ---- the door (or the bot) opens it while the prep runs: Places.start hands it over, no second start
reset_world()
make_place("beta", {"games": True, "night_prep": True, "uid": 3001})
os.remove(os.path.join(tmp, "st", "night-prep.json"))
clock[0] += 86400
door = {}
SCRIPT.clear()
SCRIPT.update({30: lambda: door.__setitem__("start", P.start("beta"))})
code, st = run_prep(P)
check("the door's start while the prep runs: 200 at once, handed over, docker start only once",
      (door["start"][0], st["results"][0]["outcome"], len([a for a in W["calls"] if a[:2] == ["docker", "start"]]), W["state"]["beta"]),
      (200, "handover", 1, "running"))

# ---- a game open: never closed
reset_world()
make_place("beta", {"games": True, "night_prep": True, "uid": 3001})
os.remove(os.path.join(tmp, "st", "night-prep.json"))
clock[0] += 86400
SCRIPT.clear()
SCRIPT.update({45: lambda: W["game"].__setitem__("beta", True)})
code, st = run_prep(P)
check("a game open: left running for the normal clock, never stopped",
      (st["results"][0]["outcome"], W["state"]["beta"], [a for a in W["calls"] if a[:2] == ["docker", "stop"]]), ("left", "running", []))

# ---- the per-game cap and the night cap
reset_world()
make_place("beta", {"games": True, "night_prep": True, "uid": 3001})
make_place("zeta", {"games": True, "night_prep": True, "uid": 3005})
os.remove(os.path.join(tmp, "st", "night-prep.json"))
clock[0] += 86400
SCRIPT.clear()
SCRIPT.update({15: lambda: (W["live"].__setitem__("beta", G), log_line("beta", "shader", S(15), f"Starting replay of FOZ databases for AppID {G} with x in:"))})
code, st = run_prep(P, {"PLACE_PREP_GAME_S": "300"})
r = st["results"][0]
check("one game keeps Steam busy past PLACE_PREP_GAME_S: stopped, the game said skipped and why",
      (r["outcome"], r["why"], [(g["appid"], g["result"]) for g in r["games"]], W["state"]["beta"]), ("stopped", "game_cap:" + G, [(G, "skipped:game_cap:" + G)], "exited"))
check("... and the next place is prepared after it", [x["place"] for x in st["results"]], ["beta", "zeta"])
reset_world()
make_place("beta", {"games": True, "night_prep": True, "uid": 3001})
make_place("zeta", {"games": True, "night_prep": True, "uid": 3005})
os.remove(os.path.join(tmp, "st", "night-prep.json"))
clock[0] += 86400
SCRIPT.clear()
SCRIPT.update({15: lambda: W["live"].__setitem__("beta", G)})
code, st = run_prep(P, {"PLACE_PREP_NIGHT_S": "200"})
check("the night's time runs out: the place stops (night_cap) and the next one is not started",
      ([(x["place"], x["outcome"], x["why"]) for x in st["results"]], W["state"]["zeta"]),
      ([("beta", "stopped", "night_cap"), ("zeta", "skipped", "night_cap")], "exited"))

# ---- advancing, not the clock, decides: long work goes on, stuck work is stopped, and both are timed
def one_place():
    reset_world()
    make_place("beta", {"games": True, "night_prep": True, "uid": 3001})
    if os.path.exists(os.path.join(tmp, "st", "night-prep.json")):
        os.remove(os.path.join(tmp, "st", "night-prep.json"))
    clock[0] += 86400
    SCRIPT.clear()


def replay(off, done, total=200000):
    log_line("beta", "shader", S(off), f"Still replaying {G} ({int(100 * done / total)}%, {done}/{total}).")


def finish(off):
    W["live"].pop("beta", None)
    log_line("beta", "shader", S(off), "Done with replay, merging x")
    log_line("beta", "shader", S(off), f"[ App ID {G} ] fossilize_replay completed, remove from build queue.")
    log_line("beta", "shader", S(off), f"Destroyed compile job {G}.")


def begin(off):
    W["live"]["beta"] = G
    log_line("beta", "shader", S(off), f"Starting replay of FOZ databases for AppID {G} with x in:")


one_place()
SCRIPT.update({15: lambda: begin(15)})
SCRIPT.update({k: (lambda k=k: replay(k, k * 50)) for k in range(300, 2701, 300)})    # a number that moves every 5 minutes
SCRIPT.update({2900: lambda: finish(2900)})
code, st = run_prep(P)
r = st["results"][0]
check("45 minutes of compiling that advances: not cut by any limit, done", (r["outcome"], r["why"], r["secs"] > 2900), ("done", "done", True))
check("... and timed: the replay's seconds, how long Steam was busy, the longest stretch without advancing",
      (r["games"][0]["secs"], 2850 <= r["games"][0]["busy_s"] <= 2920, 250 <= r["gap_s"] < 600), (2885, True, True))

one_place()
SCRIPT.update({15: lambda: begin(15)})
SCRIPT.update({k: (lambda k=k: replay(k, 1000)) for k in range(30, 1500, 100)})       # Steam repeats the same numbers: stuck
code, st = run_prep(P)
r = st["results"][0]
check("stuck (the same numbers again and again, no CPU, no bytes): stopped after PLACE_PREP_STALL_S",
      (r["outcome"], r["why"], 615 <= r["secs"] <= 700, W["state"]["beta"]), ("stopped", "stalled:" + G, True, "exited"))
check("... the game said skipped and why, with its time", ([(g["result"], 580 <= g["busy_s"] <= 680) for g in r["games"]], r["gap_s"] >= 600),
      ([("skipped:stalled:" + G, True)], True))
check("... and both times are in the log", [any(x in l for l in HOOK["log"]) for x in ("busy ", "longest without advancing ")], [True, True])
rows = [json.loads(l) for l in open(os.path.join(tmp, "st", "places-history.jsonl"))]
last = [h for h in rows if h["t"] == "prep"][-1]
check("... and in the history", (last["gap_s"] == r["gap_s"], last["games"][0]["busy_s"] == r["games"][0]["busy_s"]), (True, True))

one_place()
SCRIPT.update({15: lambda: (begin(15), W["cpu"].__setitem__("beta", "350.0%"))})
SCRIPT.update({1500: lambda: (finish(1500), W["cpu"].pop("beta"))})
code, st = run_prep(P)
check("the counter stands still but the CPU works: not stalled", (st["results"][0]["why"], st["results"][0]["secs"] > 1500), ("done", True))

one_place()
SCRIPT.update({15: lambda: log_line("beta", "content", S(15), f"AppID {G} state changed : Update Required,Update Queued,")})
SCRIPT.update({k: (lambda k=k: W["io"].__setitem__("beta", f"{k}MB / 1MB / 0B / {k}MB")) for k in range(100, 1500, 200)})    # a slow download
SCRIPT.update({1500: lambda: log_line("beta", "content", S(1500), f"AppID {G} state changed : Fully Installed,")})
code, st = run_prep(P)
check("a slow download with nothing new in the logs: the bytes moving count as advancing", (st["results"][0]["why"], st["results"][0]["secs"] > 1500), ("done", True))

one_place()
SCRIPT.update({15: lambda: (begin(15), W["cpu"].__setitem__("beta", "100.0%"))})
code, st = run_prep(P, {"PLACE_PREP_GAME_S": "1200"})
check("busy for ever without ending: the backstop stops it", (st["results"][0]["why"], 1200 <= st["results"][0]["secs"] <= 1260, W["state"]["beta"]),
      ("game_cap:" + G, True, "exited"))

# ---- a download with no new line for longer than the stall time, bytes still moving: still at work, not "done" and not cut
one_place()
SCRIPT.update({15: lambda: (log_line("beta", "content", S(15), f"AppID {G} state changed : Fully Installed,Update Running,Downloading,"),
                            log_line("beta", "content", S(16), f"AppID {G} update started : download 0/900, store 0/0, reuse 0/0, delta 0/0, stage 0/900"))})
SCRIPT.update({k: (lambda k=k: W["io"].__setitem__("beta", f"{k}MB / 1MB / 0B / {k}MB")) for k in range(100, 1500, 100)})
SCRIPT.update({1500: lambda: log_line("beta", "content", S(1500), f"AppID {G} state changed : Fully Installed,")})
code, st = run_prep(P)
r = st["results"][0]
check("an open download silent for 25 minutes while bytes move: waited for, then done", (r["why"], r["secs"] > 1500, [g["result"] for g in r["games"]]),
      ("done", True, ["updated"]))

# ---- a failing download that Steam retries over and over is not advancing
one_place()
for k in range(30, 1500, 60):
    SCRIPT[k] = lambda k=k: log_line("beta", "content", S(k), f"AppID {G} state changed : Fully Installed,Update Running,Downloading,")
    SCRIPT[k + 30] = lambda k=k: log_line("beta", "content", S(k + 30), f"AppID {G} state changed : Fully Installed,Update Required,")
code, st = run_prep(P)
r = st["results"][0]
check("a download retried every minute with nothing moving: stalled", (r["why"], r["secs"] <= 800, W["state"]["beta"]), ("stalled:" + G, True, "exited"))

# ---- time waiting in Steam's queue is not the game's time
one_place()
installed = "Fully Installed,"
SCRIPT.update({15: lambda: (log_line("beta", "content", S(15), f"AppID {G} state changed : Update Required,Update Running,Downloading,"),
                            log_line("beta", "content", S(16), f"AppID {C} state changed : Update Required,Update Queued,")),
               1000: lambda: (log_line("beta", "content", S(1000), f"AppID {G} state changed : {installed}"),
                              log_line("beta", "content", S(1001), f"AppID {C} state changed : Update Required,Update Running,Downloading,")),
               2000: lambda: log_line("beta", "content", S(2000), f"AppID {C} state changed : {installed}")})
SCRIPT.update({k: (lambda k=k: W["io"].__setitem__("beta", f"{k}MB / 1MB / 0B / {k}MB")) for k in range(100, 2000, 200)})
code, st = run_prep(P, {"PLACE_PREP_GAME_S": "1500"})
r = st["results"][0]
busy = {g["appid"]: g["busy_s"] for g in r["games"]}
check("two games in a queue, each under the per-game backstop: both done", (r["why"], W["state"]["beta"]), ("done", "exited"))
check("... each timed for what Steam worked on it, the queue left out", (950 <= busy.get(G, 0) <= 1010, 950 <= busy.get(C, 0) <= 1010, busy),
      (True, True, busy))

# ---- Steam updating itself writes nothing in its logs: a busy CPU keeps it from being "done", for a while
one_place()
SCRIPT.update({15: lambda: W["cpu"].__setitem__("beta", "150.0%"), 400: lambda: W["cpu"].pop("beta")})
code, st = run_prep(P)
r = st["results"][0]
check("Steam still updating itself at PLACE_PREP_MIN_S: not closed under it", (r["why"], r["secs"] >= 500), ("done", True))
one_place()
SCRIPT.update({15: lambda: W["cpu"].__setitem__("beta", "150.0%")})
code, st = run_prep(P)
r = st["results"][0]
check("... and a CPU that stays busy with no work does not hold the place for ever", (r["why"], r["secs"] <= 900), ("done", True))

# ---- the disk that holds the places
one_place()
W["free"] = 5e9
code, st = run_prep(P)
check("less than PLACE_PREP_MIN_FREE_GB free: no place is opened", ([(x["outcome"], x["why"]) for x in st["results"]], W["state"]["beta"]),
      ([("skipped", "disk_low")], "exited"))
one_place()
SCRIPT.update({15: lambda: begin(15), 100: lambda: W.__setitem__("free", 5e9)})
code, st = run_prep(P)
r = st["results"][0]
check("the disk fills up during the run: the place is stopped", (r["why"], W["state"]["beta"], [g["result"] for g in r["games"]]),
      ("disk_low", "exited", ["skipped:disk_low"]))

# ---- hours, restores and the night of a long run are looked at place by place
def two_places():
    one_place()
    make_place("zeta", {"games": True, "night_prep": True, "uid": 3005})


two_places()
clock[0] += (3600 - clock[0] % 3600) - 300                    # five minutes before the hours end
h = time.localtime(clock[0]).tm_hour
SCRIPT.update({15: lambda: begin(15), 600: lambda: finish(600)})
code, st = run_prep(P, {"PLACE_PREP_HOURS": f"{h}-{h + 1}"})
check("a run that advances past the hours goes on; no other place is opened outside them",
      ([(x["place"], x["why"]) for x in st["results"]], W["state"]["zeta"]), ([("beta", "done"), ("zeta", "outside_hours")], "exited"))
two_places()
lock = os.path.join(root, ".zeta.restore-lock")
SCRIPT.update({30: lambda: open(lock, "w").close()})
code, st = run_prep(P)
os.remove(lock)
check("a restore that starts while another place is prepared: that place is not opened",
      ([(x["place"], x["why"]) for x in st["results"]], W["state"]["zeta"]), ([("beta", "done"), ("zeta", "restoring")], "exited"))

one_place()
noon = time.mktime(time.localtime(clock[0] + 86400)[:3] + (11, 55, 0, 0, 0, -1))
clock[0] = noon
first_night = np.night_key(noon)
SCRIPT.update({15: lambda: begin(15), 600: lambda: finish(600)})
code, st = run_prep(P)
with open(os.path.join(tmp, "st", "night-prep.json")) as f:
    v = json.load(f)
check("a run that crosses noon is charged to the night it started in", (v["night"], v["done"], v["spent_s"] >= 600), (first_night, {"beta": "done"}, True))

# ---- the gate restarts in the middle: the time is measured all the same
one_place()
clock[0] = time.mktime(time.localtime(clock[0] + 86400)[:3] + (3, 0, 0, 0, 0, -1))      # well inside one night
since = int(clock[0]) - 900
P._mark("beta", night_prep={"since": since, "last": since + 840, "gap_s": 30, "busy": {G: 700}})
W["state"]["beta"] = "running"
open(os.path.join(tmp, "st", "night-prep.json"), "w").write(json.dumps({"night": np.night_key(since), "spent_s": 100, "done": {}}))
ev = P.tick()
with open(os.path.join(tmp, "st", "places-history.jsonl")) as f:
    last = [h for h in map(json.loads, f) if h["t"] == "prep"][-1]
with open(os.path.join(tmp, "st", "night-prep.json")) as f:
    v = json.load(f)
check("a prep lost to a gate restart is written to the history with its times",
      (last["outcome"], last["why"], last["secs"], last["gap_s"], [(g["appid"], g["busy_s"]) for g in last["games"]]),
      ("lost", "gate_restart", 840, 30, [(G, 700)]))
check("... and charged to the night", (v["spent_s"], "night_prep" in P.load()["beta"]), (940, False))

# ---- one night's budget for the whole run, past noon too
two_places()
noon = time.mktime(time.localtime(clock[0] + 86400)[:3] + (11, 55, 0, 0, 0, -1))
clock[0] = noon
SCRIPT.update({15: lambda: begin(15), 600: lambda: finish(600)})
code, st = run_prep(P, {"PLACE_PREP_NIGHT_S": "900"})
with open(os.path.join(tmp, "st", "night-prep.json")) as f:
    v = json.load(f)
check("two places across noon: the second gets only what the first left of the night",
      [(x["place"], x["why"]) for x in st["results"]], [("beta", "done"), ("zeta", "night_cap")])
check("... and both are kept as done in the night the run started in",
      (v["night"], v["done"], v["spent_s"] == sum(x["secs"] for x in st["results"])), (np.night_key(noon), {"beta": "done", "zeta": "stopped"}, True))


# ---- a state disk that cannot be written (full or read-only) never ends the run
real_replace = os.replace


def break_state():
    def broken(a, b):
        if os.path.dirname(b) == os.path.join(tmp, "st"):
            raise OSError(28, "No space left on device")
        return real_replace(a, b)
    os.replace = broken


def heal_state():
    os.replace = real_replace


def leftovers():
    return [x for x in os.listdir(os.path.join(tmp, "st")) if x.startswith(".places-")]


for label, at in (("from the first write", 0), ("in the middle", 45)):
    two_places()
    P = new_places()
    if at:
        SCRIPT[at] = break_state
    else:
        break_state()
    code, st = run_prep(P)
    heal_state()
    check(f"state writes fail {label}: both places are still prepared and closed, the card released",
          ([(x["place"], x["why"]) for x in st["results"]], W["state"]["beta"], W["state"]["zeta"], HOOK["release"], np.active(P, "beta")),
          ([("beta", "done"), ("zeta", "done")], "exited", "exited", 1, False))
    check("... with no half-written state file left behind", leftovers(), [])

one_place()
P = new_places()
SCRIPT.update({30: break_state, 60: lambda: W["viewers"].__setitem__("beta", 1)})
code, st = run_prep(P)
heal_state()
W["viewers"]["beta"] = 0
marked = "night_prep" in P.load()["beta"]
P.tick()
check("handed over while the mark cannot be cleared: the clock does not stop the person's place later",
      (st["results"][0]["outcome"], marked, W["state"]["beta"], "night_prep" in P.load()["beta"]), ("handover", True, "running", False))


# ---- a run cut by a reboot or a power cut: recorded once, whoever sees the mark first
def cut_run(state):
    one_place()
    p = new_places()
    clock[0] = time.mktime(time.localtime(clock[0] + 86400)[:3] + (3, 0, 0, 0, 0, -1))
    since = int(clock[0]) - 900
    mark = {"since": since, "last": since + 600, "gap_s": 30, "busy": {G: 500}}
    p._mark("beta", night_prep=mark)
    W["state"]["beta"] = state
    open(os.path.join(tmp, "st", "night-prep.json"), "w").write(json.dumps({"night": np.night_key(since), "spent_s": 100, "done": {}}))
    return p, since, mark


def rows_of(since):
    with open(os.path.join(tmp, "st", "places-history.jsonl")) as f:
        return [(h["outcome"], h["secs"]) for h in map(json.loads, f) if h["t"] == "prep" and h["place"] == "beta" and h["start"] == since]


def spent():
    with open(os.path.join(tmp, "st", "night-prep.json")) as f:
        return json.load(f)["spent_s"]


P, since, mark = cut_run("exited")
P.tick()
check("a stopped place that still carries the mark (power cut): the clock records it, charges it and clears it",
      (rows_of(since), spent(), "night_prep" in P.load()["beta"]), ([("lost", 600)], 700, False))
P._mark("beta", night_prep=mark)
P.tick()
P2 = new_places()
P2._mark("beta", night_prep=mark)
P2.tick()
check("... the same run seen again, also after another restart, is neither written nor charged twice", (rows_of(since), spent()), ([("lost", 600)], 700))

P, since, mark = cut_run("exited")
code, _ = P.start("beta")
check("the person opens a stopped place with a cut run: recorded before the start, the mark gone",
      (code, rows_of(since), "night_prep" in P.load()["beta"], W["state"]["beta"]), (200, [("lost", 600)], False, "running"))

P, since, mark = cut_run("running")
code, _ = P.start("beta")
P.tick()
check("the person opens a running place with a cut run: it is theirs, the clock does not close it as an orphan",
      (code, rows_of(since), "night_prep" in P.load()["beta"], W["state"]["beta"], P.load()["beta"].get("opened_at") == int(clock[0])),
      (200, [("lost", 600)], False, "running", True))

P, since, mark = cut_run("exited")
code, st = run_prep(P)
check("the next prep records the cut run before it overwrites the mark, and keeps its charge",
      (rows_of(since), spent() == 700 + st["results"][0]["secs"]), ([("lost", 600)], True))


# ---- docker inspect failing is not a stopped container
def looks(n):
    return lambda: W.setdefault("blind", {}).__setitem__("beta", n)


for n in (1, 2):
    one_place()
    P = new_places()
    SCRIPT.update({15: lambda: begin(15), 100: looks(n), 600: lambda: finish(600)})
    code, st = run_prep(P)
    r = st["results"][0]
    check(f"docker inspect fails {n} time(s) in a row: the prep goes on to the end", (r["why"], r["secs"] > 600, W["state"]["beta"]), ("done", True, "exited"))

one_place()
P = new_places()
SCRIPT.update({15: lambda: begin(15), 100: looks(10 ** 6)})
code, st = run_prep(P)
r = st["results"][0]
check("it keeps failing: after three looks, a clean stop (Steam asked to close, then docker stop)",
      (r["outcome"], r["why"], 120 <= r["secs"] <= 150, W["steam"]["beta"], W["state"]["beta"], [g["result"] for g in r["games"]]),
      ("stopped", "state_unknown", True, False, "exited", ["skipped:busy_at_stop"]))

one_place()
P = new_places()
SCRIPT.update({100: lambda: (looks(10 ** 6)(), W["viewers"].__setitem__("beta", 1))})
code, st = run_prep(P)
check("cannot tell the state but somebody is watching: handed over, never stopped",
      (st["results"][0]["outcome"], W["state"]["beta"]), ("handover", "running"))

two_places()
P = new_places()
SCRIPT.update({100: lambda: (looks(10 ** 6)(), W.__setitem__("stop_fails", True))})
code, st = run_prep(P)
since = st["results"][0]["start"]
check("docker does not answer the stop either: the run ends and the place stays marked",
      ([(x["place"], x["why"]) for x in st["results"]], W["state"]["beta"], "night_prep" in P.load()["beta"]),
      ([("beta", "state_unknown+stop_failed")], "running", True))
W["blind"].clear(); W["stop_fails"] = False
P.tick()
check("... and once docker answers, the clock stops it quietly, with no second history row",
      (W["state"]["beta"], "night_prep" in P.load()["beta"], len(rows_of(since))), ("exited", False, 1))

# ---- another place starts, or the gate gets work: the prep gives way
reset_world()
make_place("beta", {"games": True, "night_prep": True, "uid": 3001})
make_place("gamma", {"games": True, "uid": 3002})
os.remove(os.path.join(tmp, "st", "night-prep.json"))
clock[0] += 86400
SCRIPT.clear()
SCRIPT.update({15: lambda: W["live"].__setitem__("beta", G), 60: lambda: W["state"].__setitem__("gamma", "running")})
code, st = run_prep(P)
check("another place starts (a person at the door): this one stops (other_place)", (st["results"][0]["why"], W["state"]["beta"]), ("other_place", "exited"))
reset_world()
make_place("beta", {"games": True, "night_prep": True, "uid": 3001})
os.remove(os.path.join(tmp, "st", "night-prep.json"))
clock[0] += 86400
SCRIPT.clear()
SCRIPT.update({15: lambda: W["live"].__setitem__("beta", G), 60: lambda: HOOK.__setitem__("busy", "services")})
code, st = run_prep(P)
HOOK["busy"] = None
check("the gate gets work (a service, a lease): stopped (gate_busy)", (st["results"][0]["why"], W["state"]["beta"]), ("gate_busy", "exited"))
reset_world()
make_place("beta", {"games": True, "night_prep": True, "uid": 3001})
os.remove(os.path.join(tmp, "st", "night-prep.json"))
HOOK["hold_why"] = "vr"
code, st = run_prep(P)
HOOK["hold_why"] = None
check("the card is not free when the run begins: no place is started", (st.get("stopped"), W["state"]["beta"], HOOK["release"]), ("gate_busy:vr", "exited", 0))

# ---- the gate's idle clock: never warns or closes a place the prep runs; a prep the gate lost (restart) is closed quietly
reset_world()
make_place("beta", {"games": True, "night_prep": True, "uid": 3001}, state="running")
P._mark("beta", last_active=int(clock[0]) - 7200)
P.__dict__.setdefault("_night", {})["beta"] = {"since": int(clock[0]), "handover": False}
try:
    P.tick()
except Exception as e:
    print("tick:", e)
check("while the prep runs the idle clock leaves it alone (no warning, no close)", (W["state"]["beta"], bool(P.load()["beta"].get("warned_at"))), ("running", False))
P.__dict__["_night"].pop("beta")
P._mark("beta", night_prep={"since": int(clock[0]) - 600})
W["calls"].clear()
try:
    ev = P.tick()
except Exception as e:
    ev = [("tick", str(e))]
check("a prep the gate lost (it restarted meanwhile), nobody in it: closed quietly, the mark gone",
      (("beta", "night_prep_orphan_stopped") in ev, W["state"]["beta"], "night_prep" in P.load()["beta"]), (True, "exited", False))

# ---- Steam's setting in config.vdf, inside the place (the script run here with a fake session and a fake Steam)
home = os.path.join(tmp, "home"); cfgdir = os.path.join(home, ".steam", "debian-installation", "config"); os.makedirs(cfgdir)
bindir = os.path.join(tmp, "bin"); os.makedirs(bindir)
sess = subprocess.Popen(["sleep", "120"], env=dict(os.environ, PATH=bindir + ":" + os.environ.get("PATH", "")))   # the "desktop session": Steam gets its environment
_a.register(sess.kill)
open(os.path.join(bindir, "pgrep"), "w").write(f"#!/bin/sh\ncase \"$*\" in *xfce4-session*) echo {sess.pid};; *) [ -f {tmp}/steam.up ] && echo 77 || exit 1;; esac\n")
open(os.path.join(bindir, "setsid"), "w").write(f"#!/bin/sh\ntouch {tmp}/steam.up; echo \"$@\" > {tmp}/steam.args\n")
open(os.path.join(bindir, "steam"), "w").write(f"#!/bin/sh\n[ \"$1\" = -shutdown ] && rm -f {tmp}/steam.up\n")
for f in ("pgrep", "setsid", "steam"):
    os.chmod(os.path.join(bindir, f), 0o755)
VDF = '''"InstallConfigStore"
{
\t"Software"
\t{
\t\t"%s"
\t\t{
\t\t\t"%s"
\t\t\t{
\t\t\t\t"AutoUpdateWindowEnabled"\t\t"0"
%s\t\t\t}
\t\t}
\t}
}
'''
SCM = '\t\t\t\t"ShaderCacheManager"\n\t\t\t\t{\n\t\t\t\t\t"HasCurrentBucket"\t\t"1"\n%s\t\t\t\t}\n'


def steam_py(vdf, steam_up=False):
    open(os.path.join(cfgdir, "config.vdf"), "w").write(vdf)
    for f in ("config.vdf.bridgeai-before-prep", ):
        try:
            os.remove(os.path.join(cfgdir, f))
        except OSError:
            pass
    if steam_up:
        open(os.path.join(tmp, "steam.up"), "w").close()
    elif os.path.exists(os.path.join(tmp, "steam.up")):
        os.remove(os.path.join(tmp, "steam.up"))
    env = dict(os.environ, PATH=bindir + ":" + os.environ.get("PATH", ""), PLACE_PREP_HOME=home, PLACE_PREP_STEAM=os.path.join(bindir, "steam"))
    out = subprocess.run([sys.executable, "-I", "-", "start", "1"], input=np.STEAM_PY, capture_output=True, text=True, env=env, timeout=60).stdout
    return json.loads(out.strip().splitlines()[-1]), open(os.path.join(cfgdir, "config.vdf")).read()


got, text = steam_py(VDF % ("Valve", "Steam", SCM % '\t\t\t\t\t"EnableShaderBackgroundProcessing"\t\t"0"\n'))
check("the setting off: turned on in place, Steam started minimized, a copy of the file kept",
      (got, '"EnableShaderBackgroundProcessing"\t\t"1"' in text, text.count("EnableShaderBackgroundProcessing"),
       os.path.exists(os.path.join(cfgdir, "config.vdf.bridgeai-before-prep")), open(os.path.join(tmp, "steam.args")).read().split()[2:]),
      ({"session": True, "bg": "set", "steam": "started"}, True, 1, True, ["-silent"]))
got, text = steam_py(VDF % ("valve", "steam", SCM % ""))
check("the key missing (lower-case keys too): added inside ShaderCacheManager", (got["bg"], '\t\t\t\t\t"EnableShaderBackgroundProcessing"\t\t"1"\n\t\t\t\t}' in text), ("set", True))
got, text = steam_py(VDF % ("Valve", "Steam", ""))
check("no ShaderCacheManager block yet: made, with the key", (got["bg"], '"ShaderCacheManager"' in text and '"EnableShaderBackgroundProcessing"\t\t"1"' in text), ("set", True))
orig = VDF % ("Valve", "Steam", SCM % '\t\t\t\t\t"DisableShaderCache"\t\t"1"\n')
got, text = steam_py(orig)
check("pre-caching turned off by the person: left as it is", (got["bg"], text == orig), ("precache_off", True))
got, text = steam_py(VDF % ("Valve", "Steam", SCM % '\t\t\t\t\t"EnableShaderBackgroundProcessing"\t\t"0"\n'), steam_up=True)
check("Steam already running: closed first (it writes its settings at exit), then the file, then started again",
      (got["bg"], got["steam"], '"EnableShaderBackgroundProcessing"\t\t"1"' in text), ("set", "started", True))
got, text = steam_py(VDF % ("Valve", "Steam", SCM % '\t\t\t\t\t"EnableShaderBackgroundProcessing"\t\t"1"\n'), steam_up=True)
check("already on and Steam running: nothing touched", (got["bg"], got["steam"]), ("already", "running"))

# ---- the before-sleep hook: asks the gate, waits, prints the outcome
hk = os.path.join(tmp, "hook"); os.makedirs(hk)
open(os.path.join(hk, "host.env"), "w").write("GATE_TOKEN=a\nGATE_HOST_TOKEN='hosttok'\n")
open(os.path.join(hk, "sleep.conf"), "w").write(f"HOST_ENV={hk}/host.env\nGATE_URL=http://127.0.0.1:1/state\n")
open(os.path.join(hk, "curl"), "w").write(f'''#!/bin/sh
echo "$*" >> {hk}/curl.log
case "$*" in *POST*) echo '{{"state": "running"}}';; *) n=$(cat {hk}/n 2>/dev/null || echo 0); n=$((n+1)); echo $n > {hk}/n
  if [ $n -lt 2 ]; then echo '{{"state": "running"}}'; else echo '{{"state": "done", "results": [{{"place": "beta", "outcome": "done", "why": "done"}}]}}'; fi;; esac
''')
os.chmod(os.path.join(hk, "curl"), 0o755)
hook = os.path.join(HERE, "..", "places", "before-sleep-places-prep")
r = subprocess.run(["bash", hook], capture_output=True, text=True, timeout=60,
                   env=dict(os.environ, GPU_SLEEP_CONF=os.path.join(hk, "sleep.conf"), PLACES_CONF="/nonexistent", CURL=os.path.join(hk, "curl"), PLACE_PREP_HOOK_POLL_S="0"))
calls = open(os.path.join(hk, "curl.log")).read()
check("the hook posts to the gate with the host token, waits for the end and prints each place's outcome",
      (r.stdout.strip(), "Bearer hosttok" in calls, "http://127.0.0.1:1/host/nightprep" in calls), ("night prep: beta done (done)", True, True))
r = subprocess.run(["bash", hook], capture_output=True, text=True, timeout=30,
                   env=dict(os.environ, GPU_SLEEP_CONF=os.path.join(hk, "none.conf"), PLACES_CONF="/nonexistent", CURL=os.path.join(hk, "curl")))
check("without the host token it does nothing", (r.returncode, "no GATE_HOST_TOKEN" in r.stdout), (0, True))

print("\n%s" % ("all passed" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
