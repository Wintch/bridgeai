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
    W.update(state={}, viewers={}, idle={}, game={}, live={}, steam={}, calls=[], at={}, start_answer={"session": True, "bg": "set", "steam": "started"})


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
        return (0, W["state"][n] + "\n") if "{{.State.Status}}" in a else (0, "")
    if a[0] == "start":
        W["state"][n] = "running"; W["at"][n] = clock[0] + W.get("xdelay", 0)
        return 0, ""
    if a[0] == "stop":
        W["state"][n] = "exited"
        return 0, ""
    if a[0] == "stats":
        return 0, "1.0%\n"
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
check("verdict: one game busy past PLACE_PREP_GAME_S", np.verdict(dict(base_o, active={G: 901, C: 10}), c), ("stop", "game_cap:" + G))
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
      [{"appid": G, "dl_bytes": 734003200, "shader_dl_bytes": 0, "pipelines": 200000, "secs": 210, "result": "updated+shaders"}])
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
