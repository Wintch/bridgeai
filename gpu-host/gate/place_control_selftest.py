#!/usr/bin/env python3
"""Offline checks for place_control.py and the gate's /place/* with a fake docker (a script on PATH that keeps each container's state in a file).
Run: python3 -I place_control_selftest.py"""
import json, hashlib, importlib.util, json, os, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request
import atexit as _a, shutil as _s, signal as _sig
tmp = tempfile.mkdtemp(prefix="selftest-"); _a.register(_s.rmtree, tmp, True)
_sig.signal(_sig.SIGTERM, lambda *_: sys.exit(143))   # a killed run (the battery times out a slow one) still removes its folder: the test writes ~480 MB
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        fails.append(name)


root = os.path.join(tmp, "places"); fakes = os.path.join(tmp, "fake"); bindir = os.path.join(tmp, "bin")
for d in (root, fakes, bindir):
    os.makedirs(d)
open(os.path.join(bindir, "docker"), "w").write(f'''#!{sys.executable}
import os, sys, json
F = {fakes!r}
a = sys.argv[1:]
def rd(n, d=""):
    try: return open(os.path.join(F, n)).read().strip()
    except OSError: return d
def cname(x): return x[:-3] if x.endswith("doc") else x
open(os.path.join(F, "calls.txt"), "a").write(" ".join(a) + "\\n")
if a[0] == "inspect":
    n = cname(a[-1]); st = rd(n + ".state")
    if not st: sys.exit(1)
    if "PortBindings" in a[2]:
        print(json.dumps({{"3000/tcp": [{{"HostIp": "10.0.8.7", "HostPort": rd(n + ".p0", "3010")}}], "3001/tcp": [{{"HostIp": "10.0.8.7", "HostPort": rd(n + ".p1", "3011")}}]}}))
    else: print(st)
elif a[0] in ("start", "stop"):
    n = cname(a[-1])
    if not rd(n + ".state"): sys.exit(1)
    open(os.path.join(F, n + ".state"), "w").write("running" if a[0] == "start" else "exited")
elif a[0] == "exec" and "sh" in a and any(x.startswith("/api/") for x in a):
    n = cname([x for x in a if x.endswith("doc")][0]); i = len(a) - 1 - a[::-1].index("sh")
    m, pth = a[i + 1], a[i + 2]
    v = rd(n + ".api." + m + pth.replace("/", "_"))
    if not v: sys.exit(1)
    print(v)
elif a[0] == "exec" and "x11grab" in a:
    n = cname([x for x in a if x.endswith("doc")][0])
    if rd(n + ".screen") == "ok": sys.stdout.buffer.write(b"\\xff\\xd8\\xff\\xe0" + b"0" * 64)
elif a[0] == "exec" and "-c" in a and "python3" in a and any("legendaryConfig" in x for x in a):
    n = cname([x for x in a if x.endswith("doc")][0]); print(rd(n + ".games", "[]"))
elif a[0] == "exec" and "-c" in a and "python3" in a and any("selkies-stats" in x for x in a):
    n = cname([x for x in a if x.endswith("doc")][0]); print(rd(n + ".stream", "{{}}"))
elif a[0] == "exec" and "/usr/local/bin/kill-game" in a:
    n = cname([x for x in a if x.endswith("doc")][0])
    if rd(n + ".kill") == "missing": sys.exit(127)
    print(rd(n + ".kill", "no game was running"))
elif a[0] == "exec" and "-c" in a and "python3" in a:
    n = cname([x for x in a if x.endswith("doc")][0]); print(rd(n + ".prep"))
elif a[0] == "exec" and "pgrep" in a:
    n = cname([x for x in a if x.endswith("doc")][0])
    if rd(n + ".game"): print("42 CoDWaW.exe")
    else: sys.exit(1)
elif a[0] == "exec":
    n = cname([x for x in a if x.endswith("doc")][0]); v = rd(n + ".idle")
    if v == "fail": sys.exit(1)
    print(v)
elif a[0] == "update":
    open(os.path.join(F, cname(a[-1]) + ".update"), "w").write(" ".join(a[1:-1]))
elif a[0] == "stats":
    if any("{{.Name}}" in x for x in a):
        for x in a:
            if x.endswith("doc"):
                n = cname(x); print(f"{{x}}|{{rd(n + '.cpu', '1.0')}}%|{{rd(n + '.mem', '500MiB')}} / 9GiB|{{rd(n + '.net', '1MB / 1MB')}}")
    else:
        print(rd(cname(a[-1]) + ".cpu", "1.0") + "%")
''')
os.chmod(os.path.join(bindir, "docker"), 0o755)
open(os.path.join(bindir, "nvidia-smi"), "w").write(f'''#!/bin/sh
cat <<XML
<nvidia_smi_log><gpu><utilization><gpu_util>14 %</gpu_util><encoder_util>12 %</encoder_util><decoder_util>0 %</decoder_util></utilization>
<fb_memory_usage><total>8192 MiB</total><used>1500 MiB</used></fb_memory_usage><gpu_power_readings><instant_power_draw>61.50 W</instant_power_draw></gpu_power_readings>
<temperature><gpu_temp>49 C</gpu_temp></temperature>
<processes><process_info><pid>111</pid><used_memory>400 MiB</used_memory></process_info><process_info><pid>222</pid><used_memory>300 MiB</used_memory></process_info>
<process_info><pid>999</pid><used_memory>100 MiB</used_memory></process_info></processes></gpu></nvidia_smi_log>
XML
''')
os.chmod(os.path.join(bindir, "nvidia-smi"), 0o755)
open(os.path.join(bindir, "sudo"), "w").write(f'#!/bin/sh\necho "$*" >> {os.path.join(fakes, "sudo.txt")!r}\nexit 1\n')   # recorded, never real
os.chmod(os.path.join(bindir, "sudo"), 0o755)
open(os.path.join(tmp, "no-profiles.conf"), "w").close()     # never the repo's power_profiles.conf (it names the operator PC's card)


def fake(name, state="exited", idle="5000", cpu="1.0"):
    for k, v in (("state", state), ("idle", idle), ("cpu", cpu)):
        open(os.path.join(fakes, f"{name}.{k}"), "w").write(v)


def make_place(name, token):
    d = os.path.join(root, name); os.makedirs(d, exist_ok=True)
    open(os.path.join(d, ".gate.hash"), "w").write(hashlib.sha256(token.encode()).hexdigest() + "\n")
    open(os.path.join(d, ".ports"), "w").write("3010 3011\n")


TOK_A, TOK_B = "a" * 30, "b" * 30
make_place("alpha", TOK_A); make_place("beta", TOK_B)
os.makedirs(os.path.join(root, "nohash"))                     # a folder without a gate token is not drivable
fake("alpha"); fake("beta")
os.environ["PATH"] = bindir + os.pathsep + os.environ["PATH"]

spec = importlib.util.spec_from_file_location("place_control", os.path.join(HERE, "place_control.py"))
pc = importlib.util.module_from_spec(spec); sys.modules["place_control"] = pc; spec.loader.exec_module(pc)
clock = [1_000_000.0]
P = pc.Places(root=root, state_path=os.path.join(tmp, "st", "places.json"), now=lambda: clock[0], idle_s=1800, warn_s=600, busy_cpu=80, active_s=90)
calls = lambda: open(os.path.join(fakes, "calls.txt")).read().splitlines() if os.path.exists(os.path.join(fakes, "calls.txt")) else []

check("a token finds its own place and no other", (P.find_by_token(TOK_A), P.find_by_token(TOK_B)), ("alpha", "beta"))
check("a wrong, empty, short or non-string token finds nothing", [P.find_by_token(t) for t in ("c" * 30, "", "short", None, 5, "a" * 500)], [None] * 6)
check("only folders with a gate hash are listed", P.names(), ["alpha", "beta"])

# --- start / stop / keep
lockf = os.path.join(root, ".alpha.restore-lock"); open(lockf, "w").close()
check("start is refused while place.py restore holds the place's restore lock, and docker is not asked to start it", (P.start("alpha"), P.start("alpha", "clasico"), [c for c in calls() if c.startswith("start")]),
      ((409, {"why": "restoring"}), (409, {"why": "restoring"}), []))
check("another place's restore lock does not block this one", P.restoring("beta"), False)
os.remove(lockf)
# the operator's maintenance refuses a desktop start with its end time, and docker is not asked
_mdir = os.path.join(tmp, "gate-state"); os.environ["GATE_STATE_DIR"] = _mdir
mt = pc.gate_module("maintenance"); mt.turn_on(20, "limpieza", sdir=_mdir)
_before = len([c for c in calls() if c.startswith("start")])
_r = P.start("beta")
check("maintenance refuses a desktop start with its end time; docker is not asked", (_r[0], _r[1]["why"], isinstance(_r[1]["until"], int),
      len([c for c in calls() if c.startswith("start")]) - _before), (409, "maintenance", True, 0))
mt.turn_off(_mdir)
os.environ.pop("GATE_STATE_DIR")
_d = os.path.join(root, "alpha", "desktop"); os.makedirs(_d, exist_ok=True)
os.symlink("/custom-cont-init.d", os.path.join(_d, "SteamLibraryExtra"))
_sp = os.path.join(root, "alpha", ".settings.json")
_old_settings = open(_sp).read() if os.path.exists(_sp) else None
check("without an extra library in its settings, a link at SteamLibraryExtra does not matter (nothing is mounted there)", P.library_mount_ok("alpha"), True)
_v = json.loads(_old_settings) if _old_settings else {}
_v["library"] = "/srv/x/library/alpha"; open(_sp, "w").write(json.dumps(_v))
check("start is refused when the library's mount point in the home is a link (docker would follow it), and docker is not asked",
      (P.start("alpha"), [c for c in calls() if c.startswith("start")]), ((409, {"why": "bad_library_mount"}), []))
os.unlink(os.path.join(_d, "SteamLibraryExtra")); os.makedirs(os.path.join(_d, "SteamLibraryExtra"))
check("a real SteamLibraryExtra folder (or none) is fine", P.library_mount_ok("alpha") and P.library_mount_ok("beta"), True)
if _old_settings is None:
    os.remove(_sp)
else:
    open(_sp, "w").write(_old_settings)
check("commands in a place run as its uid by number: 1000 for a place made before 2026-11-26", P.user("alpha"), "1000:1000")
_v = json.loads(open(_sp).read()) if os.path.exists(_sp) else {}
_v["uid"] = 3005; open(_sp, "w").write(json.dumps(_v))
check("... and the place's own uid once it has one", P.user("alpha"), "3005:3005")
_v["uid"] = 0; open(_sp, "w").write(json.dumps(_v))
check("a uid outside 3001-3999 in the settings (e.g. root) is never used", P.user("alpha"), "1000:1000")
if _old_settings is None:
    os.remove(_sp)
else:
    open(_sp, "w").write(_old_settings)
code, out = P.start("alpha")
check("start: runs docker start on that container only, answers the web addresses and the clock", (code, out["running"], out["urls"]["http"], out["urls"]["https"], out["idle_limit_min"]),
      (200, True, "http://10.0.8.7:3010", "https://10.0.8.7:3011", 30))
check("start touched nothing else", [c for c in calls() if c.startswith("start")], ["start alphadoc"])
check("an unknown place is 404", P.start("ghost"), (404, {"why": "no_such_place"}))
code, out = P.start("alpha")
check("start on a running place only keeps it (no second docker start)", (code, len([c for c in calls() if c.startswith("start")])), (200, 1))
check("start refuses a desktop that is not one of the choices, and runs nothing for it", (P.start("alpha", "rm -rf /")[0], any("rm -rf" in c for c in calls())), (400, False))
code, out = P.start("alpha", "clasico")
check("start with a desktop writes the choice into the place's home as the person's user, as one argument", (code, out.get("desktop"), any(c.startswith("exec -u 1000:1000 alphadoc sh -c") and " sh clasico " in c + " " for c in calls())), (200, "clasico", True))
fake("beta", "running")
check("start reports only how many OTHER places run, never whose", P.info("alpha").get("others_running"), 1)
check("info of a stopped place has no clock", "closes_in_min" in P.info("alpha"), True)

# --- the clock: in use resets; idle warns at 20 min, closes at 30 min; render or touch keeps it
P.start("alpha"); P.stop("beta")
fake("alpha", "running", idle="3000", cpu="1.0")
clock[0] += 1300                                              # 21 min idle: past idle_s - warn_s
ev = P.tick()
check("21 min idle: one warning, still running", (ev, P.container_state("alpha"), "warned_at" in P.info("alpha")), ([("alpha", "warned")], "running", True))
check("the warning is given once", P.tick(), [])
check("closes_in counts down", P.info("alpha")["closes_in_min"], 8)
code, out = P.keep("alpha")
check("keep resets the clock and clears the warning", (code, out["closes_in_min"], "warned_at" in out), (200, 30, False))
clock[0] += 1300; P.tick()
fake("alpha", "running", idle="3", cpu="1.0")                 # somebody touched the screen
check("touched the screen: back to full time, event 'back'", (P.tick(), P.info("alpha")["closes_in_min"]), ([("alpha", "back")], 30))
fake("alpha", "running", idle="3000", cpu="150.0")            # a render with nobody there
clock[0] += 2000
check("a render at high CPU keeps it open however long", (P.tick(), P.container_state("alpha")), ([], "running"))
fake("alpha", "running", idle="3000", cpu="2.0")              # a game open but paused in a menu: no input, little CPU
open(os.path.join(fakes, "alpha.game"), "w").write("1")
clock[0] += 4000
check("a place with a game open is never closed for being idle", (P.tick(), P.container_state("alpha")), ([], "running"))
os.remove(os.path.join(fakes, "alpha.game"))
open(os.path.join(root, "alpha", ".hold"), "w").write("held")
clock[0] += 4000
check("a place the operator holds is never closed for being idle", (P.tick(), P.container_state("alpha")), ([], "running"))
os.remove(os.path.join(root, "alpha", ".hold"))
fake("alpha", "running", idle="fail", cpu="2.0")              # the probe fails (no X yet) and nothing is busy: counts as idle
clock[0] += 1900
check("30 min idle closes it, with the reason", (P.tick(), P.container_state("alpha"), P.info("alpha").get("closed_reason")), ([("alpha", "closed")], "exited", "idle"))
check("a closed place is not touched by the clock again", P.tick(), [])
code, out = P.stop("alpha")
check("stop on a stopped place is fine and starts nothing", (code, out["running"]), (200, False))
check("keep on a stopped place is refused", P.keep("alpha"), (409, {"why": "not_running"}))
fake("beta", "running")                                       # started by hand with place.py: the clock starts when the gate first sees it
clock[0] += 100000
check("a place started by hand gets a fresh clock, not an instant close", (P.tick(), P.container_state("beta")), ([], "running"))
P.start("alpha"); P.stop("alpha", "person")
check("a person's own close is recorded as such", P.info("alpha")["closed_reason"], "person")


# --- the metrics log
mfile = os.path.join(tmp, "metrics", "places-metrics.csv")
os.environ["PLACE_METRICS_FILE"] = mfile
clock2 = [2_000_000.0]
P2 = pc.Places(root=root, state_path=os.path.join(tmp, "st2", "places.json"), now=lambda: clock2[0], idle_s=1800, warn_s=600, busy_cpu=80, active_s=90)
P2.cgroup_place = lambda pid, ids: {111: "alpha", 222: "beta"}.get(pid)
fake("alpha", "running", idle="5", cpu="30.0"); fake("beta", "running", idle="4000", cpu="10.0")
open(os.path.join(fakes, "alpha.mem"), "w").write("600MiB"); open(os.path.join(fakes, "alpha.net"), "w").write("1MB / 10MB"); open(os.path.join(fakes, "beta.net"), "w").write("1MB / 2MB")
P2.tick()                                                     # first sight of each place: clocks start, nothing logged yet
clock2[0] += 60
P2.tick()
open(os.path.join(fakes, "alpha.net"), "w").write("1MB / 17.5MB")
clock2[0] += 60
P2.tick()
import csv as _csv
rows = list(_csv.DictReader(open(mfile)))
check("the log has a header and one row per running place per tick (2 places, 2 ticks)", [len(rows), list(rows[0].keys()) == pc.METRICS_COLUMNS], [4, True])
a1 = [r for r in rows if r["place"] == "alpha"][-1]; b1 = [r for r in rows if r["place"] == "beta"][-1]
check("a place in use is marked, an idle one is not, with its idle seconds", (a1["in_use"], b1["in_use"], b1["idle_s"]), ("1", "0", "4000"))
check("container CPU and memory are read", (a1["cpu_pct"], a1["mem_mb"], b1["cpu_pct"]), ("30.0", "629", "10.0"))
check("the network rate is the change in what leaves the place over the time between ticks (7.5 MB in 60 s = 1000 kbit/s)", a1["net_tx_kbps"], "1000.0")
check("each place's own VRAM comes from the processes in its cgroup, never the host's", (a1["place_vram_mb"], b1["place_vram_mb"]), ("400", "300"))
check("the card's totals are on every row", (a1["gpu_sm_pct"], a1["gpu_enc_pct"], a1["gpu_vram_used_mb"], a1["gpu_vram_total_mb"], a1["gpu_power_w"], a1["gpu_temp_c"], a1["places_running"]), ("14.0", "12.0", "1500.0", "8192.0", "61.5", "49.0", "2"))
os.environ["PLACE_METRICS"] = "0"
n0 = len(rows); clock2[0] += 60; P2.tick()
check("PLACE_METRICS=0 turns the log off", len(list(_csv.DictReader(open(mfile)))), n0)
os.environ["PLACE_METRICS"] = "1"
pc.METRICS_MAX = 300
clock2[0] += 60; P2.tick(); clock2[0] += 60; P2.tick()
check("past the size limit the log moves to .1 and starts again with a header", (os.path.exists(mfile + ".1"), open(mfile).readline().startswith("ts,place")), (True, True))

# --- the diagnostic on request (gateway escritorio diag): the game, the last sample, the session's averages, peaks and GPU Wh
mfile2 = os.path.join(tmp, "metrics2", "places-metrics.csv"); os.makedirs(os.path.dirname(mfile2)); os.environ["PLACE_METRICS_FILE"] = mfile2
open(mfile2, "w").write(",".join(c for c in pc.METRICS_COLUMNS if c != "game") + "\n1,alpha,1,0,1,1,,1,1,1,1,1,1,1,1,1,1\n")
P2.write_metrics([{"ts": 5, "place": "alpha"}])
check("a log with the old columns moves to .1 and the new one starts with the new header", (os.path.exists(mfile2 + ".1"), open(mfile2).readline().strip()), (True, ",".join(pc.METRICS_COLUMNS)))
t0 = clock2[0]
P2._mark("alpha", opened_at=t0)
P2.last_game_id = {"alpha": "steam:286690"}; P2._game_names = {("alpha", "steam:286690"): "Metro 2033 Redux"}
row = lambda ts, cpu, sm, w, temp, places: {"ts": ts, "place": "alpha", "cpu_pct": cpu, "mem_mb": 4100, "net_tx_kbps": 2300, "place_vram_mb": 1100,
                                             "gpu_sm_pct": sm, "gpu_enc_pct": 7, "gpu_power_w": w, "gpu_temp_c": temp, "places_running": places}
P2.write_metrics([row(t0 - 60, 5, 1, 20, 40, 1), row(t0, 150, 40, 100, 55, 1), row(t0 + 60, 190, 60, 120, 60, 2), row(t0 + 3700, 190, 80, 140, 61, 1)])
P2.settings = lambda n: {"show_energy": True}
code, d = P2.diag_report("alpha")
check("diag: the session's rows only (from opened_at), the game by name, the last sample, averages and peaks",
      (code, d["session"]["samples"], d["game"], d["now"]["gpu_power_w"], d["session"]["gpu_power_w"], d["session"]["gpu_sm_pct"]["peak"]),
      (200, 3, {"id": "steam:286690", "name": "Metro 2033 Redux"}, 140.0, {"avg": 120.0, "peak": 140.0}, 80.0))
check("diag: GPU Wh over the session skips a gap longer than 10 min (the host slept), and says whether the card was shared",
      (d["session"]["gpu_wh"], d["session"]["shared"], d["fps"]), (round(100 * 60 / 3600, 1), True, None))
P2.settings = lambda n: {}
check("diag: without show_energy the session's Wh are not shown (measured silently; testers do not see the spend)", "gpu_wh" in P2.diag_report("alpha")[1]["session"], False)
del P2.settings
os.environ["PLACE_METRICS_FILE"] = mfile

# --- a logout inside the desktop is a switch-off; the live state goes to the LAN bus
os.environ["PLACE_LOGOUT_STOPS"] = "1"                         # off by default; on here to test it
class _Sess:
    def __init__(self): self.pid = "2629"
_ss = _Sess()
P3 = pc.Places(root=root, state_path=os.path.join(tmp, "st5", "places.json"), now=lambda: clock2[0], idle_s=1800, warn_s=600, busy_cpu=80, active_s=90)
P3.docker = lambda *a, stdin=None, timeout=30: ((0, _ss.pid + "\n") if _ss.pid else (1, "")) if a[:1] == ("exec",) and "xfce4-session" in a else (0, "")
check("first look at a session: nothing happens", P3.session_ended("alpha"), False)
check("the same session later: nothing", P3.session_ended("alpha"), False)
_ss.pid = "3101"
check("the session replaced (Log Out inside, the supervisor started a new empty one): ended", P3.session_ended("alpha"), True)
check("after that, the next look starts fresh", P3.session_ended("alpha"), False)
_ss.pid = ""
check("no session: one tick is not enough", P3.session_ended("alpha"), False)
check("no session for two ticks: ended", P3.session_ended("alpha"), True)
_ss.pid = None
P3.docker = lambda *a, stdin=None, timeout=30: (125, "")
check("a session that cannot be read is left alone", (P3.session_ended("beta"), P3.session_ended("beta")), (False, False))
del os.environ["PLACE_LOGOUT_STOPS"]; _ss.pid = "9"
check("off by default: a logout restarts the session (the brand screen shows meanwhile), the place stays open", P3.session_ended("alpha"), False)
sent = []
class _FakeBus:
    enabled = staticmethod(lambda: True)
    token = staticmethod(lambda x: str(x).lower())
    publish = staticmethod(lambda subj, data, msg_id=None: sent.append((subj, data, msg_id)))
P3._bus = _FakeBus; P3.last_game_id = {"alpha": "steam:286690"}
P3.publish_state([{"ts": 100, "place": "alpha", "cpu_pct": 190.5, "gpu_power_w": 118.4, "mem_mb": "", "who": "x"}])
check("live state: one message per place on state.place.<place>, numbers and the game id only, with a per-sample id",
      sent, [("state.place.alpha", {"ts": 100, "place": "alpha", "cpu_pct": 190.5, "gpu_power_w": 118.4, "game": "steam:286690"}, "alpha-100")])
P3._bus = False; sent.clear(); P3.publish_state([{"ts": 1, "place": "alpha"}])
check("no bus (no client or no config): nothing is sent and nothing fails", sent, [])
_calls = []
P3.docker = lambda *a, stdin=None, timeout=30: (_calls.append(a), (0, "set\n"))[1]
P3.settings = lambda n: {"lang": "ru", "uid": 3002}
check("the brand screen is drawn inside the place, as the person, in their language", (P3.brand_root("alpha"), _calls[-1][:3], _calls[-1][-1]),
      ("set", ("exec", "-u", "3002:3002"), "ru"))
os.environ["PLACE_BRAND"] = "0"; n_calls = len(_calls)
check("PLACE_BRAND=0 turns it off (no exec)", (P3.brand_root("alpha"), len(_calls)), (None, n_calls))
del os.environ["PLACE_BRAND"]
compile(pc.Places.BRAND_PY, "BRAND_PY", "exec")
# --- the activity probe in a Spanish place: pactl translates its labels, so the probe asks for them untranslated
pa = os.path.join(tmp, "pactlbin"); os.makedirs(pa)
open(os.path.join(pa, "pactl"), "w").write('#!/bin/sh\n[ "$LC_ALL" = C ] && { echo "Corked: no"; exit 0; }\necho "Pausado: no"\n')
os.chmod(os.path.join(pa, "pactl"), 0o755)
NOX = ("import sys, types\n"                                        # no X display here: a fake ctypes answers for libX11 and libXss
       "class _F:\n"
       "    def __call__(s, *a): return types.SimpleNamespace(contents=types.SimpleNamespace(idle=5000))\n"
       "class _L:\n"
       "    def __getattr__(s, n): f = _F(); setattr(s, n, f); return f\n"
       "c = types.ModuleType('ctypes'); c.Structure = object; c.CDLL = lambda n: _L(); c.POINTER = lambda t: None\n"
       "c.c_ulong = c.c_int = c.c_void_p = lambda v=0: v; c.byref = lambda v: v; sys.modules['ctypes'] = c\n")
rp = subprocess.run([sys.executable, "-I", "-"], input=NOX + pc.PROBE, capture_output=True, text=True, timeout=30,
                    env={"PATH": pa + ":/usr/bin:/bin", "LANG": "es_ES.UTF-8", "LC_ALL": "es_ES.UTF-8"})
check("the probe counts sound playing in a Spanish place", rp.stdout.split()[::2], ["5", "1"])
# --- "Switch off desktop" inside, FPS from MangoHud, 30-day retention
P4 = pc.Places(root=root, state_path=os.path.join(tmp, "st6", "places.json"), now=lambda: clock2[0], idle_s=1800, warn_s=600, busy_cpu=80, active_s=90)
P4._mark("alpha", opened_at=clock2[0] - 100)
hb = P4.home_path("alpha", ".bridgeai"); os.makedirs(hb, exist_ok=True)
req_f = os.path.join(hb, "apagar")
check("no request file: no switch-off", P4.apagar_requested("alpha"), False)
open(req_f, "w").write("1"); os.utime(req_f, (clock2[0] - 200, clock2[0] - 200))
check("a request older than this opening (left from before): ignored", P4.apagar_requested("alpha"), False)
os.utime(req_f, (clock2[0] - 10, clock2[0] - 10))
check("a request after the opening: switch off, once", (P4.apagar_requested("alpha"), P4.apagar_requested("alpha")), (True, False))
os.remove(req_f); os.symlink("/etc/passwd", req_f)
check("a symlink as the request is ignored", P4.apagar_requested("alpha"), False)
os.remove(req_f)
md = os.path.join(hb, "mangohud"); os.makedirs(md, exist_ok=True)
lines = ["os,cpu,gpu,ram,kernel,driver,cpu_scheduler", "Debian,x,y,32,6.12,595,none",
         "fps,frametime,cpu_load,gpu_load,cpu_temp,gpu_temp,gpu_core_clock,gpu_mem_clock,gpu_vram_used,gpu_power,ram_used,swap_used,process_rss,elapsed"]
lines += [f"{60 if i < 150 else 120},16.6,30,80,60,65,1800,7000,3.1,120,8,0,2,{i}" for i in range(200)]
lf = os.path.join(md, "MetroExodus_2026-11-28_04-40-00.csv"); open(lf, "w").write("\n".join(lines) + "\n"); os.utime(lf, (clock2[0] - 5, clock2[0] - 5))
f = P4.fps("alpha", since=clock2[0] - 100)
check("FPS from MangoHud's newest log: last 60 s (10 rows at 60, 50 at 120), the log's average, the 1 % low", (f["now"], f["avg"], f["low1"], f["seconds"]), (110, 75, 60, 200))
check("no log of this session: no FPS", P4.fps("alpha", since=clock2[0] + 10), None)
mf = os.path.join(tmp, "metrics3", "places-metrics.csv"); os.makedirs(os.path.dirname(mf)); os.environ["PLACE_METRICS_FILE"] = mf
old_t, new_t = clock2[0] - 40 * 86400, clock2[0] - 3600
with open(mf, "w") as fh:
    fh.write(",".join(pc.METRICS_COLUMNS) + "\n")
    for t, g, mem in ((old_t, "steam:286690", 4000), (old_t + 60, "steam:286690", 4200), (old_t + 120, "", 300), (new_t, "steam:286690", 3900)):
        fh.write(",".join(str({"ts": t, "place": "alpha", "game": g, "mem_mb": mem, "cpu_pct": 100, "gpu_power_w": 110}.get(c, "")) for c in pc.METRICS_COLUMNS) + "\n")
check("retention: rows older than 30 days leave the log", (P4.retention(), [r["ts"] for r in _csv.DictReader(open(mf))]), (3, [str(new_t)]))
prof = list(_csv.DictReader(open(os.path.join(os.path.dirname(mf), "games-profile.csv"))))
check("retention: they become one line per game and day, with no place", (sorted((p["game"], p["samples"], p["mem_mb_max"]) for p in prof), "place" in prof[0]),
      ([("", "1", "300.0"), ("steam:286690", "2", "4200.0")], False))
check("retention runs at most once a day", P4.retention(), 0)
os.environ["PLACE_METRICS_FILE"] = mfile
import filecmp
check("bus.py next to the gate is the same file as aibridge/ops/lib/bus.py", filecmp.cmp(os.path.join(HERE, "bus.py"), os.path.join(HERE, "..", "..", "aibridge", "ops", "lib", "bus.py"), shallow=False), True)
pc.METRICS_MAX = 5_000_000
check("an unreadable nvidia-smi answer gives no card figures but never breaks the clock", pc.gpu_snapshot("not xml"), {})

# --- the report
spec2 = importlib.util.spec_from_file_location("places_report", os.path.join(HERE, "places_report.py"))
pr = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(pr)
synth = os.path.join(tmp, "synth.csv")
with open(synth, "w", newline="") as f:
    w = _csv.writer(f); w.writerow(pc.METRICS_COLUMNS)
    for i in range(4):                                         # 1 place in use, 400 MB, 0.3 core, enc 6 %, sm 7 %; host holds 300 MB of 8192
        w.writerow([1000 + i * 60, "alpha", 1, 3, 30, 500, 600, 400, 7, 6, 0, 700, 8192, 40, 45, 1, 0.2])
    for i in range(4, 8):                                      # 2 places, the second idle
        w.writerow([1000 + i * 60, "alpha", 1, 3, 30, 500, 600, 400, 14, 12, 0, 1100, 8192, 60, 49, 2, 0.4])
        w.writerow([1000 + i * 60, "beta", 0, 4000, 10, 400, 100, 300, 14, 12, 0, 1100, 8192, 60, 49, 2, 0.4])
res = pr.analyse(pr.load(synth), threads=12, reserve=2, ram_gb=31, target=80)
check("report: the cost of a session is the mean of the in-use rows", (round(res["cost"]["cpu_cores"], 2), res["cost"]["vram_mb"], round(res["cost"]["mem_mb"])), (0.3, 400.0, 500))
check("report: the curve groups the card by places open", (sorted(res["curve"]), res["curve"][1]["enc"], res["curve"][2]["enc"], res["curve"][2]["ticks"]), ([1, 2], 6.0, 12.0, 4))
check("report: the host's own VRAM is the card's use minus the places' (700-400 and 1100-700: 350 MB on average)", round(res["host_vram"]), 350)
# VRAM (8192-350-1024)//400 = 17; NVENC 80//6 = 13; GPU 80//7 = 11; CPU (12-2)//0.3 = 33; RAM (31000-6000)//500 = 50
check("report: capacity per resource and the one that runs out first", (res["caps"], min(res["caps"], key=res["caps"].get)), ({"VRAM": 17, "NVENC": 13, "GPU use": 11, "CPU": 33, "RAM": 50}, "GPU use"))
txt = pr.render(res)
check("report text names the limiting resource and shows the scaling table", ("GPU use runs out first" in txt, "places  ticks" in txt), (True, True))
check("report with no rows says so; a missing file is rc 1", (pr.render(None).startswith("no rows"), pr.main([os.path.join(tmp, "nope.csv")])), (True, 1))
check("report --since keeps only the last minutes (3 ticks of 2 rows)", len(pr.load(synth, since_min=2)), 6)

# --- files in and out (input / output only; symbolic links are never followed)
import io
pc.MIN_FREE = 1
for pl_name in ("alpha", "beta"):
    for sub in ("input", "output", "desktop"):
        os.makedirs(os.path.join(root, pl_name, sub), exist_ok=True)
secret = os.path.join(tmp, "host.env"); open(secret, "w").write("GATE_TOKEN=very-secret\n")
adir, bdir = os.path.join(root, "alpha"), os.path.join(root, "beta")
open(os.path.join(adir, "desktop", "private.txt"), "w").write("the person's own file")
os.makedirs(os.path.join(adir, "output", "sub")); open(os.path.join(adir, "output", "sub", "cut.mp4"), "wb").write(b"x" * 2000)
open(os.path.join(adir, "output", "final.mov"), "wb").write(b"y" * 5000)
open(os.path.join(adir, "output", "half.part.mov"), "wb").write(b"z")            # an export still being written
os.symlink(secret, os.path.join(adir, "output", "link.txt"))                       # a planted link to a host file
os.symlink(tmp, os.path.join(adir, "output", "linkdir"))                           # a planted link to a folder
os.symlink(os.path.join(adir, "desktop"), os.path.join(adir, "input", "home"))     # a link to the person's home
code, fl = P.files("alpha")
check("files: regular files only, nested ones with their path, links and the unfinished export not listed",
      (code, sorted(x["name"] for x in fl["output"]), fl["input"], fl["working"]), (200, ["final.mov", "sub/cut.mp4"], [], 1))
check("files: an unknown place is 404", P.files("ghost"), (404, {"why": "no_such_place"}))
fd, size = P.open_file("alpha", "output", "sub/cut.mp4")
check("open_file reads a nested file", (os.read(fd, 10), size), (b"xxxxxxxxxx", 2000)); os.close(fd)
check("open_file refuses a link to a host file", P.open_file("alpha", "output", "link.txt"), (404, {"why": "no_such_file"}))
check("open_file refuses to walk through a linked folder", P.open_file("alpha", "output", "linkdir/host.env"), (404, {"why": "no_such_file"}))
check("open_file refuses the person's home through a link and never reads `desktop`", (P.open_file("alpha", "input", "home/private.txt"), P.open_file("alpha", "desktop", "private.txt")),
      ((404, {"why": "no_such_file"}), (404, {"why": "no_such_place"})))
check("open_file refuses odd names", [P.open_file("alpha", "output", n)[1] for n in ("../beta/output/x", "/etc/passwd", "a//b", ".hidden", "-rf", "x\nzz", "a/b/c/d.mov", "x.part.mov")], [{"why": "bad_name"}] * 8)
check("open_file refuses a directory and a missing file", (P.open_file("alpha", "output", "sub"), P.open_file("alpha", "output", "nope.mov")), ((404, {"why": "no_such_file"}),) * 2)
code, out = P.put_input("alpha", "clip one.mp4", io.BytesIO(b"v" * 3000), 3000)
check("put_input writes the file and says its name", (code, out, open(os.path.join(adir, "input", "clip one.mp4"), "rb").read() == b"v" * 3000), (200, {"name": "clip one.mp4", "size": 3000}, True))
check("put_input never overwrites: the same name gets -2", P.put_input("alpha", "clip one.mp4", io.BytesIO(b"w" * 10), 10)[1]["name"], "clip one-2.mp4")
check("put_input leaves no .part file behind", [n for n in os.listdir(os.path.join(adir, "input")) if n.endswith(".part")], [])
check("put_input with a short body leaves nothing and says so", (P.put_input("alpha", "short.mp4", io.BytesIO(b"abc"), 100), os.path.exists(os.path.join(adir, "input", "short.mp4")),
      [n for n in os.listdir(os.path.join(adir, "input")) if "short" in n]), ((400, {"why": "short_body"}), False, []))
check("put_input refuses a path, a dot name, an unfinished-looking name", [P.put_input("alpha", n, io.BytesIO(b"a"), 1)[1]["why"] for n in ("../x.mp4", "a/b.mp4", ".bashrc", "x.part", "x.part.mp4")], ["bad_name"] * 5)
check("put_input refuses an empty body and a file over the limit", (P.put_input("alpha", "e.mp4", io.BytesIO(b""), 0)[0], P.put_input("alpha", "big.mp4", io.BytesIO(b""), pc.MAX_FILE + 1)[0]), (413, 413))
pc.MIN_FREE = 1 << 60
check("put_input refuses when the disk would be left too full", P.put_input("alpha", "full.mp4", io.BytesIO(b"a"), 1), (507, {"why": "no_space"})); pc.MIN_FREE = 1
os.symlink(secret, os.path.join(adir, "input", "planted.mp4"))
check("put_input never writes through a link already there (takes a new name)", (P.put_input("alpha", "planted.mp4", io.BytesIO(b"a"), 1)[1]["name"], open(secret).read()), ("planted-2.mp4", "GATE_TOKEN=very-secret\n"))
check("one place's files are not another's", (P.files("beta")[1]["input"], P.files("beta")[1]["output"]), ([], []))
check("delete_output removes a file and says how much", (P.delete_output("alpha", "final.mov"), os.path.exists(os.path.join(adir, "output", "final.mov"))), ((200, {"name": "final.mov", "freed_bytes": 5000}), False))
check("delete_output refuses a link (the link target stays) and odd names", (P.delete_output("alpha", "link.txt")[0], os.path.exists(secret), P.delete_output("alpha", "../x")[0]), (404, True, 400))
fake("alpha", "exited")
check("convert and shrink need the place open", (P.convert("alpha", "clip one.mp4")[0], P.shrink("alpha", "sub/cut.mp4")[0]), (409, 409))
fake("alpha", "running")
execs = lambda: [c for c in calls() if c.startswith("exec -d")]
code, out = P.convert("alpha", "clip one.mp4", "sq")
check("convert starts to-resolve inside the place, in the background, as the person's uid", (code, out["result"], execs()[-1].split(" sh -c ")[0]), (200, "resolve/clip one.mov", "exec -d -u 1000:1000 alphadoc"))
check("convert passes the quality and both paths as arguments, not inside the shell template", execs()[-1].endswith(" sh sq /input/clip one.mp4 /input/resolve/clip one.mov"), True)
check("convert refuses a bad tier, a link and a missing file", (P.convert("alpha", "clip one.mp4", "x; rm -rf /")[0], P.convert("alpha", "home")[0], P.convert("alpha", "nope.mp4")[0]), (400, 404, 404))
code, out = P.shrink("alpha", "sub/cut.mp4", 1500)
check("shrink starts from-resolve inside the place with the size limit", (code, out["result"], execs()[-1].endswith(" sh 1500 /output/sub/cut.mp4 /output/telegram/cut.mp4")), (200, "telegram/cut.mp4", True))
check("shrink refuses a size over what Telegram takes", (P.shrink("alpha", "sub/cut.mp4", 5000)[0], P.shrink("alpha", "sub/cut.mp4", "9; ls")[0]), (400, 400))

# --- Moonlight: confirm the PIN, list and revoke paired devices through the place's own Sunshine
def api(name, method, path, text):
    open(os.path.join(fakes, f"{name}.api.{method}{path.replace('/', '_')}"), "w").write(text)
json.dump({"sunshine": 49989}, open(os.path.join(root, "alpha", ".settings.json"), "w"))
fake("alpha", "running")
U1, U2 = "aaaabbbb-1111-2222-3333-444455556666", "ccccdddd-1111-2222-3333-444455556666"
api("alpha", "GET", "/api/clients/list", json.dumps({"named_certs": [{"name": "phone", "uuid": U1, "cert": "SECRET-CERT"}, {"name": "pc", "uuid": U2}], "status": True}))
api("alpha", "GET", "/api/pin", json.dumps({"pairings": []}))
api("alpha", "POST", "/api/pin", json.dumps({"status": True}))
api("alpha", "POST", "/api/clients/unpair", json.dumps({"status": True}))
api("alpha", "POST", "/api/clients/unpair-all", json.dumps({"status": True}))
code, out = P.moonlight_list("alpha")
check("moonlight list: devices by name and a short id, never the certificate, and how many pairings wait", (code, out, "SECRET-CERT" in json.dumps(out)), (200, {"devices": [{"name": "phone", "id": "aaaabbbb"}, {"name": "pc", "id": "ccccdddd"}], "waiting": 0}, False))
check("moonlight pin with nothing waiting says so and sends nothing", (P.moonlight_pin("alpha", "1234"), [c for c in calls() if "-d" in c and "/api/pin" in c and "alpha" in c and "pairing_id" in c]), ((409, {"why": "nothing_waiting"}), []))
api("alpha", "GET", "/api/pin", json.dumps({"pairings": [{"address": "1.2.3.4", "id": "0123456789abcdef0123456789abcdef", "name": "phone"}]}))
n0 = len(calls())
code, out = P.moonlight_pin("alpha", "1234")
post = [c for c in calls()[n0:] if "POST /api/pin" in c or c.endswith(" sh POST /api/pin " ) or "POST /api/pin" in c]
check("moonlight pin sends the PIN with the waiting pairing's id and says which device", bool((code, out) == (200, {"accepted": True, "device": "phone"}) and post and "1234" in post[-1] and "0123456789abcdef0123456789abcdef" in post[-1]), True)
check("moonlight pin: the admin password is read inside the container (env), never on the docker command line", bool(all("SUNSHINE_ADMIN_PASS" in c or "admin:" not in c for c in calls()[n0:]) and not any("admin:" in c and "$SUNSHINE_ADMIN_PASS" not in c for c in calls()[n0:])), True)
check("moonlight pin refuses anything but 4 digits", [P.moonlight_pin("alpha", x)[0] for x in ("12", "12345", "12ab", "1234; ls", None, 1234)], [400] * 6)
check("a place without Moonlight is 404 and a stopped one is 409", (P.moonlight_list("beta")[0], (fake("alpha", "exited"), P.moonlight_list("alpha")[0])[1], (fake("alpha", "running"), 0)[1]), (404, 409, 0))
n1 = len(calls())
check("unpair by short id revokes that device only and sends its full uuid", (P.moonlight_unpair("alpha", "aaaabbbb"), any(U1 in c for c in calls()[n1:]), any(U2 in c for c in calls()[n1:])), ((200, {"revoked": 1, "device": "phone"}), True, False))
check("unpair by name works (case-insensitive)", P.moonlight_unpair("alpha", "PC"), (200, {"revoked": 1, "device": "pc"}))
check("unpair of an unknown device is 404 and a too-short id matches nothing", (P.moonlight_unpair("alpha", "zzzz")[0], P.moonlight_unpair("alpha", "aa")[0]), (404, 404))
api("alpha", "GET", "/api/clients/list", json.dumps({"named_certs": [{"name": "a", "uuid": "abcd0001-x"}, {"name": "b", "uuid": "abcd0002-x"}], "status": True}))
check("unpair by an id that fits two devices is refused as ambiguous", P.moonlight_unpair("alpha", "abcd"), (409, {"why": "ambiguous"}))
check("unpair all revokes every device and counts them", P.moonlight_unpair("alpha", "all"), (200, {"revoked": 2}))
api("alpha", "POST", "/api/clients/unpair", json.dumps({"status": False}))
check("a Sunshine that refuses the unpair is reported as a failure, not as revoked", P.moonlight_unpair("alpha", "abcd0001")[0], 502)

# --- over HTTP through the real gate
with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
fake("alpha"); fake("beta")
env = {k: v for k, v in os.environ.items() if not k.startswith("GATE_")}
env.update(GATE_TEST_PARENT=str(os.getpid()), GATE_TEST_SENTINEL=bindir, GATE_TOKEN="stack-token-for-tests-xx", GATE_HOST_TOKEN="host-token-for-tests-xx", GATE_PORT=str(port), GATE_BIND="127.0.0.1", GATE_ENV_FILE=os.path.join(tmp, "none.env"),
           GATE_STATE_DIR=os.path.join(tmp, "gstate"), HOME=tmp, PLACES_ROOT=root, PLACE_TICK_S="3600", GATE_TICK_S="5",
           GATE_POWER_PROFILES=os.path.join(tmp, "no-profiles.conf"),
           PLACE_MIN_FREE="1")   # the real gate keeps 8 GB free after an upload: the test must not depend on how full this machine's /tmp is
log = open(os.path.join(tmp, "gate.log"), "w+")
proc = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "gate.py")], env=env, stdout=log, stderr=subprocess.STDOUT)
for _ in range(80):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1); break
    except Exception:
        time.sleep(0.1)


def rq(path, token=None, method=None, body=None):
    h = {"Authorization": "Bearer " + token} if token else {}
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, headers=h, method=method or ("POST" if body is not None else "GET"))
    try:
        with urllib.request.urlopen(r, timeout=20) as x:
            return x.status, json.loads(x.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


try:
    check("http: no token, a wrong one, the stacks' token and the HOST token are all 401 on /place/state",
          [rq("/place/state", t)[0] for t in (None, "x" * 30, env["GATE_TOKEN"], env["GATE_HOST_TOKEN"])], [401] * 4)
    check("http: alpha's token reads alpha's state", rq("/place/state", TOK_A)[1]["place"], "alpha")
    code, out = rq("/place/start", TOK_A, body=b"{}")
    check("http: a desktop outside the choices is 400", rq("/place/start", TOK_A, body=b'{"desktop": "kde; reboot"}')[0], 400)
    check("http: start opens alpha and only alpha", (code, out["place"], out["running"], P.container_state("beta")), (200, "alpha", True, "exited"))
    check("http: beta's token sees beta, never alpha's", rq("/place/state", TOK_B)[1]["place"], "beta")
    check("http: keep and stop", (rq("/place/keep", TOK_A, body=b"{}")[0], rq("/place/stop", TOK_A, body=b"{}")[1]["running"]), (200, False))
    check("http: unknown path 404, GET on a POST path 404", (rq("/place/nope", TOK_A)[0], rq("/place/start", TOK_A)[0]), (404, 404))
    check("http: the host token cannot open a place and a place token cannot touch /host/*", (rq("/place/start", env["GATE_HOST_TOKEN"], body=b"{}")[0], rq("/host/state", TOK_A)[0]), (401, 401))
    check("http: the stacks' token cannot use /host/ either (unchanged)", rq("/host/state", env["GATE_TOKEN"])[0], 401)
    # files over HTTP
    def raw(path, token, method=None, body=None):
        r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, headers={"Authorization": "Bearer " + token}, method=method)
        try:
            with urllib.request.urlopen(r, timeout=20) as x:
                return x.status, x.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()
    open(os.path.join(adir, "output", "net.mp4"), "wb").write(os.urandom(300000) * 5)
    code, out = rq("/place/files", TOK_A)
    check("http: files lists alpha's output with sizes", (code, [x["size"] for x in out["output"] if x["name"] == "net.mp4"]), (200, [1500000]))
    code, data = raw("/place/file?name=net.mp4", TOK_A)
    check("http: file streams the whole file", (code, len(data), data == open(os.path.join(adir, "output", "net.mp4"), "rb").read()), (200, 1500000, True))
    check("http: file refuses a planted link and beta's token cannot read alpha's file", (raw("/place/file?name=link.txt", TOK_A)[0], raw("/place/file?name=net.mp4", TOK_B)[0]), (404, 404))
    check("http: file name is URL-decoded (a space)", raw("/place/file?name=" + urllib.parse.quote("a b.mp4"), TOK_A)[0], 404)
    up = os.urandom(200000) * 3
    code, out = rq("/place/input?name=" + urllib.parse.quote("from stack.mp4"), TOK_A, body=up)
    check("http: input stores the streamed body", (code, out, open(os.path.join(adir, "input", "from stack.mp4"), "rb").read() == up), (200, {"name": "from stack.mp4", "size": 600000}, True))
    check("http: input with a bad name is 400 and the host token cannot upload", (rq("/place/input?name=..%2Fx", TOK_A, body=b"abc")[0], rq("/place/input?name=a.mp4", env["GATE_HOST_TOKEN"], body=b"abc")[0]), (400, 401))
    check("http: delete removes the output file; a second delete is 404", (rq("/place/delete", TOK_A, body=json.dumps({"name": "net.mp4"}).encode())[0], rq("/place/delete", TOK_A, body=json.dumps({"name": "net.mp4"}).encode())[0]), (200, 404))
    check("http: convert on a stopped place is 409", rq("/place/convert", TOK_A, body=json.dumps({"name": "from stack.mp4"}).encode())[0], 409)
    check("http: the gate still answers after an upload that was refused", rq("/place/state", TOK_A)[0], 200)
    # moonlight over HTTP
    api("alpha", "GET", "/api/clients/list", json.dumps({"named_certs": [{"name": "phone", "uuid": U1}], "status": True}))
    api("alpha", "POST", "/api/clients/unpair", json.dumps({"status": True}))
    api("alpha", "GET", "/api/pin", json.dumps({"pairings": []}))
    fake("alpha", "running")
    check("http: moonlight list through the place's own token", rq("/place/moonlight", TOK_A)[1].get("devices"), [{"name": "phone", "id": "aaaabbbb"}])
    check("http: another place's token cannot see it (beta has no Moonlight: 404) and the host token is refused", (rq("/place/moonlight", TOK_B)[0], rq("/place/moonlight", env["GATE_HOST_TOKEN"])[0]), (404, 401))
    check("http: pin with nothing waiting is 409; a bad pin is 400", (rq("/place/moonlight/pin", TOK_A, body=json.dumps({"pin": "1234"}).encode())[0], rq("/place/moonlight/pin", TOK_A, body=json.dumps({"pin": "abcd"}).encode())[0]), (409, 400))
    check("http: unpair by id", rq("/place/moonlight/unpair", TOK_A, body=json.dumps({"device": "aaaabbbb"}).encode()), (200, {"revoked": 1, "device": "phone"}))
    check("http: the gate says how many places it watches", "places: 2 with a gate token" in (log.flush() or open(log.name).read()), True)
    check("http: the gate never ran sudo (B36)", os.path.exists(os.path.join(fakes, "sudo.txt")), False)
finally:
    proc.terminate()
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()

# --- the same gate without a places folder: /place/* is simply off
env2 = dict(env, PLACES_ROOT=os.path.join(tmp, "absent"))
with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]
env2["GATE_PORT"] = str(port)
proc = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "gate.py")], env=env2, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
for _ in range(80):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1); break
    except Exception:
        time.sleep(0.1)
try:
    check("no places folder on the host: /place/* answers 403 places_disabled", rq("/place/state", TOK_A), (403, {"why": "places_disabled"}))
finally:
    proc.terminate()

# --- the warning escalates: 10 min before (soft), 5 min before, 1 min before (stays); then the close
P.stop("alpha"); fake("beta", "exited"); P.start("beta"); fake("beta", "running", idle="3000", cpu="1.0")
clock[0] += 1260; e1 = P.tick()
clock[0] += 300; e2 = P.tick()
clock[0] += 30; e3 = P.tick()
clock[0] += 170; e4 = P.tick()
clock[0] += 30; e5 = P.tick()
clock[0] += 60; e6 = P.tick()
check("the warning escalates once per step (10, 5, 1 min before) and then the place is closed", [e1, e2, e3, e4, e5, e6],
      [[("beta", "warned")], [("beta", "warned_again")], [], [("beta", "warned_again")], [], [("beta", "closed")]])

# --- notices: the gate tells the wake service (and through it the person's bot) about open / warned / closed / stopped
import http.server as _hs, threading as _th, urllib.parse as _up
got = []
class _N(_hs.BaseHTTPRequestHandler):
    def do_GET(self):
        got.append(dict(_up.parse_qsl(_up.urlparse(self.path).query))); self.send_response(200); self.end_headers(); self.wfile.write(b"{}")
    def log_message(self, *a): pass
_srv = _hs.HTTPServer(("127.0.0.1", 0), _N); _th.Thread(target=_srv.serve_forever, daemon=True).start()
pc.NOTIFY_URL = f"http://127.0.0.1:{_srv.server_address[1]}/aviso_lugar"
fake("beta", "exited"); got.clear()
P.ready_probe = lambda name: True                 # the desktop answers at once here (its real probe is an HTTPS request)
P.start("beta"); time.sleep(0.3); P.stop("beta")
for _ in range(50):
    if len(got) >= 2: break
    time.sleep(0.05)
check("normal level: the desktop being ready reaches the bot; its stop (the person closed it) does not", sorted((g.get("lugar"), g.get("evento")) for g in got), [("beta", "open")])
# notice levels: critical = only "open" (ready); normal = also "warned"; detailed = everything; "open" waits for the desktop to answer
_s0 = json.load(open(os.path.join(P.root, "beta", ".settings.json"))) if os.path.exists(os.path.join(P.root, "beta", ".settings.json")) else {}
def _lvl(level):
    json.dump(dict(_s0, notice_level=level) if level else _s0, open(os.path.join(P.root, "beta", ".settings.json"), "w"))
_lvl("critical"); got.clear()
P.start("beta"); time.sleep(0.3); P.stop("beta"); time.sleep(0.3)
check("critical: only the desktop being ready (open) reaches the bot, not the stop", [(g.get("lugar"), g.get("evento")) for g in got], [("beta", "open")])
_lvl("detailed"); got.clear()
P.start("beta"); time.sleep(0.3); P.stop("beta")
for _ in range(50):
    if len(got) >= 2: break
    time.sleep(0.05)
check("detailed: every event", sorted(g.get("evento") for g in got), ["open", "stopped"])
_lvl(None); got.clear()
_ready = [False]
P.ready_probe = lambda name: _ready[0]
P.start("beta"); time.sleep(0.5)
check("open is not sent while the desktop does not answer yet (no 'it is starting' notice)", got, [])
_ready[0] = True
for _ in range(60):
    if got: break
    time.sleep(0.1)
check("open is sent once the desktop answers", [g.get("evento") for g in got], ["open"])
P.stop("beta"); time.sleep(0.2); P.ready_probe = lambda name: True
# a muted place (diagnostics): no message to the bot until the mute ends by itself
st_path = os.path.join(P.root, "beta", ".settings.json")
_s = json.load(open(st_path)) if os.path.exists(st_path) else {}
json.dump(dict(_s, mute_bot_until=time.time() + 3600), open(st_path, "w")); got.clear()
P.start("beta"); P.stop("beta"); time.sleep(0.5)
check("a muted place sends nothing to the bot", got, [])
json.dump(dict(_s, mute_bot_until=time.time() - 1), open(st_path, "w")); got.clear()
P.start("beta")
for _ in range(50):
    if got: break
    time.sleep(0.05)
check("the mute ends by itself (an expired one is ignored)", [(g.get("lugar"), g.get("evento")) for g in got], [("beta", "open")])
P.stop("beta"); time.sleep(0.2)
_srv.shutdown(); pc.NOTIFY_URL = ""

# --- "in use" means human activity: somebody watching (web or Moonlight) AND touching or playing
def use_case(idle, viewers, game, cpu="1.0"):
    fake("gamma", "running", idle=f"{idle} {viewers}", cpu=cpu)
    g = os.path.join(fakes, "gamma.game")
    if game: open(g, "w").write("1")
    elif os.path.exists(g): os.remove(g)
os.makedirs(os.path.join(root, "gamma"), exist_ok=True)
open(os.path.join(root, "gamma", ".gate.hash"), "w").write(hashlib.sha256(b"g" * 40).hexdigest() + "\n")
use_case(5, 0, True); P.start("gamma"); P._mark("gamma", warned_at=None, warn_step=None)
clock[0] += 60; e1 = [e for e in P.tick() if e[0] == "gamma"]
clock[0] += 540; e2 = [e for e in P.tick() if e[0] == "gamma"]
check("a game left open with nobody watching is not use (even if the game keeps the screen 'touched'): warned, then closed after 10 min",
      (e1, e2, P.container_state("gamma")), ([("gamma", "warned")], [("gamma", "closed")], "exited"))
use_case(5, 1, True); P.start("gamma"); clock[0] += 900; e3 = [e for e in P.tick() if e[0] == "gamma"]
check("somebody watching a game is use", (e3, P.container_state("gamma")), ([], "running"))
use_case(4000, 0, False, cpu="95.0"); clock[0] += 1700; P.tick(); clock[0] += 200; P.tick()
check("a render with nobody watching and no game still keeps it open", P.container_state("gamma"), "running")
use_case(4000, 0, True, cpu="95.0"); P._mark("gamma", last_active=int(clock[0])); clock[0] += 300; P.tick(); clock[0] += 400; e4 = [e for e in P.tick() if e[0] == "gamma"]
check("a hung game spinning the CPU with nobody watching is freed (not mistaken for a render)", (e4[-1:], P.container_state("gamma")), ([("gamma", "closed")], "exited"))
use_case(4000, 1, False); P.start("gamma"); P._mark("gamma", last_active=int(clock[0])); clock[0] += 1900; e5 = [e for e in P.tick() if e[0] == "gamma"]
check("an open tab nobody touches is not use", (e5[-1:], P.container_state("gamma")), ([("gamma", "closed")], "exited"))
fake("gamma", "running", idle="4000 1 1"); P.start("gamma"); P._mark("gamma", last_active=int(clock[0])); clock[0] += 1900; e6 = [e for e in P.tick() if e[0] == "gamma"]
check("somebody watching a video (sound playing) without touching is use", (e6, P.container_state("gamma")), ([], "running"))
fake("gamma", "running", idle="4000 0 1"); clock[0] += 1900; P.tick(); clock[0] += 100; P.tick()
check("sound with nobody watching is not use", P.container_state("gamma"), "exited")
P.stop("gamma")

check("the game check never runs through a wrapper whose command line holds the pattern (it would find itself)",
      any("timeout" in c and "pgrep" in c for c in calls()), False)
# --- the operator's overview: every place, from the last tick, names and numbers only
fake("beta", "running", idle="10 1 0"); P.start("beta"); clock[0] += 60; P.tick()
ov = P.overview()
b = [p for p in ov["places"] if p["place"] == "beta"][0]
check("the overview has every place with its state, watchers, countdown and the machine's load",
      (sorted(p["place"] for p in ov["places"]) == sorted(P.names()), b["running"], b["viewers"], isinstance(b["closes_in_min"], int), "host" in ov, ov["watched"] >= 1),
      (True, True, 1, True, True, True))
check("the overview never carries file names, URLs or window titles", any(k in json.dumps(ov) for k in ("/config", "http", "title")), False)
P.stop("beta")

# --- the person's own bot in their place: read-only verbs, only where the operator turned the assistant on
fake("beta", "running"); P.start("beta")
check("without the assistant switch, screen and games are refused", (P.screen("beta")[0], P.games("beta")[0]), (403, 403))
open(os.path.join(root, "beta", ".settings.json"), "w").write('{"assistant": true}')
open(os.path.join(fakes, "beta.games"), "w").write('[{"store": "steam", "id": "12210", "name": "Grand Theft Auto IV"}]')
open(os.path.join(fakes, "beta.screen"), "w").write("ok")
code, img = P.screen("beta")
check("with it, the screen comes back as a JPEG", (code, img[:2]), (200, b"\xff\xd8"))
check("and the installed games as a list", P.games("beta"), (200, {"games": [{"store": "steam", "id": "12210", "name": "Grand Theft Auto IV"}]}))
open(os.path.join(fakes, "beta.screen"), "w").write("")
check("no picture is a clear error, not an empty image", P.screen("beta")[0], 502)
# force-closing a hung game: the image's own kill-game, as the person's user, only with the assistant on, only while the place runs
open(os.path.join(root, "beta", ".settings.json"), "w").write('{}')
check("without the assistant switch, close-game is refused and runs nothing", (P.kill_game("beta"), any("kill-game" in c for c in calls())), ((403, {"why": "assistant_off"}), False))
open(os.path.join(root, "beta", ".settings.json"), "w").write('{"assistant": true}')
open(os.path.join(fakes, "beta.kill"), "w").write("2 game process(es) closed")
code, out = P.kill_game("beta")
check("with it, close-game runs the image's kill-game and says how many programs it ended", (code, out), (200, {"closed": 2}))
check("it runs as the person's uid, with a time limit, and no shell", [c for c in calls() if "kill-game" in c][-1], "exec -u 1000:1000 betadoc timeout 30 /usr/local/bin/kill-game")
open(os.path.join(fakes, "beta.kill"), "w").write("no game was running")
check("when no game was running it says 0, not an error", P.kill_game("beta"), (200, {"closed": 0}))
open(os.path.join(fakes, "beta.kill"), "w").write("missing")
check("an image without kill-game is a clear error", P.kill_game("beta"), (502, {"why": "kill_failed"}))
os.remove(os.path.join(fakes, "beta.kill"))
P.stop("beta")
check("a closed place says so", P.screen("beta")[0], 409)
check("a closed place cannot close a game", P.kill_game("beta")[0], 409)
open(os.path.join(root, "beta", ".settings.json"), "w").write('{}')

# --- the machine's load, for the door: the same for everybody, numbers only
P.tick(); clock[0] += 60; P.tick()
fake("alpha", "running"); P.start("alpha")
h = P.info("alpha").get("host") or {}
check("the state carries the machine's load (CPU, memory, card), as numbers only", (isinstance(h.get("cpu_pct"), int), h.get("mem_total_gb", 0) > 0, h.get("gpu_pct"), h.get("vram_total_mb"), isinstance(h.get("places_running"), int)),
      (True, True, 14.0, 8192.0, True))
check("the load names nobody", any(k in json.dumps(h) for k in ("alpha", "beta")), False)
P.stop("alpha")

# --- CPU by weight: up to all but one core each, a game weighs most, an untouched place least; applied live and only on change
os.environ["PLACE_CPU_CEIL"] = "11"
fake("alpha", "running", idle="3000"); P.start("alpha"); P._mark("alpha", cpu=None)
if os.path.exists(os.path.join(fakes, "alpha.update")): os.remove(os.path.join(fakes, "alpha.update"))
ups = lambda: open(os.path.join(fakes, "alpha.update")).read() if os.path.exists(os.path.join(fakes, "alpha.update")) else ""
P.tick(); u1 = ups()
fake("alpha", "running", idle="5"); clock[0] += 60; P.tick(); u2 = ups()
open(os.path.join(fakes, "alpha.game"), "w").write("1"); clock[0] += 60; ev = P.tick(); u3 = ups()
n_before = len([c for c in calls() if c.startswith("update")]); clock[0] += 60; P.tick(); n_after = len([c for c in calls() if c.startswith("update")])
check("untouched, in use, a game: weights 256, 1024, 4096 with a ceiling of 11 cores", (u1, u2, u3),
      ("--cpus 11 --cpu-shares 256", "--cpus 11 --cpu-shares 1024", "--cpus 11 --cpu-shares 4096"))
check("nothing is changed when nothing changed", n_after - n_before, 0)
os.remove(os.path.join(fakes, "alpha.game")); P.stop("alpha"); os.environ.pop("PLACE_CPU_CEIL")

# --- Steam preparing a game's shaders: watched each tick, logged at start and end, told to the person only in diagnostic mode
pfile = os.path.join(tmp, "st", "prep.csv"); os.environ["PLACE_PREP_FILE"] = pfile
fake("beta", "running", idle="1000", cpu="1.0"); P.start("beta")
open(os.path.join(fakes, "beta.prep"), "w").write("12210|49|Grand Theft Auto IV")
# Steam's own log in the place's home (shader_stats.py); the history goes next to the gate's state (places-history.jsonl)
_lg = os.path.join(root, "beta", "desktop", ".steam", "debian-installation", "logs"); os.makedirs(_lg, exist_ok=True)
_ts = lambda t: time.strftime("[%Y-%m-%d %H:%M:%S]", time.gmtime(t))
open(os.path.join(_lg, "shader_log.txt"), "w").write(f"{_ts(clock[0] - 60)} Starting replay of FOZ databases for AppID 12210 with /x in:\n"
                                                     f"{_ts(clock[0] - 1)} Still replaying 12210 (49%, 4900/10000).\n")
ev1 = [e for e in P.tick() if e[0] == "beta"]
sh = P.info("beta").get("shaders") or {}
check("the place's state carries the shader pre-compile: game, progress, ETA and its basis (no history yet: this run's pace)",
      (sh.get("app"), sh.get("pct"), sh.get("done"), sh.get("basis"), sh.get("eta_s"), sh.get("game")), ("12210", 49, 4900, "this-run", round(5100 / (4900 / 60)), "Grand Theft Auto IV"))
check("... and so does the diagnostic", (P.diag_report("beta")[1].get("shaders") or {}).get("app"), "12210")
_m = int(clock[0] - clock[0] % 60)
open(os.path.join(fakes, "beta.stream"), "w").write(json.dumps({"stream": _m - 600, "minutes": [{"min": _m - 60, "n": 60, "fps_min": 41, "fps_med": 57, "low_s": 12}]}))
P.tick()
_hs = [json.loads(l) for l in open(os.path.join(tmp, "st", "places-history.jsonl")) if '"stream"' in l]
check("the browser stream's finished minutes (stream_stats.py) go into the same history and show in the state and the diagnostic, a stutter in the clock's log",
      ([(r["place"], r["low_s"]) for r in _hs], (P.info("beta").get("stream") or {}).get("low_s"), (P.diag_report("beta")[1].get("stream") or {}).get("fps_med"),
       [e for e in P.cpu_events if "stream stutter" in e[1]] != []), ([("beta", 12)], 12, 57, True))
check("a shader preparation is seen with its game and progress", (ev1, (P.info("beta").get("prep") or {}).get("name"), (P.info("beta").get("prep") or {}).get("pct")),
      ([("beta", "prep_start")], "Grand Theft Auto IV", 49))
clock[0] += 60; ev2 = [e for e in P.tick() if e[0] == "beta"]
open(os.path.join(fakes, "beta.prep"), "w").write("")
open(os.path.join(_lg, "shader_log.txt"), "a").write(f"{_ts(clock[0] + 30)} Done with replay, merging x\n{_ts(clock[0] + 31)} [ App ID 12210 ] fossilize_replay completed, remove from build queue.\n")
clock[0] += 60; ev3 = [e for e in P.tick() if e[0] == "beta"]
_h = [r for r in map(json.loads, open(os.path.join(tmp, "st", "places-history.jsonl"))) if r["t"] == "run"]
check("when it ends the run goes into the host's shader history with what was around it, the clock logs it, the state drops it",
      ([(r["place"], r["appid"], r["pipelines"], r["dur"], r["outcome"], r["ctx"]["observed"]) for r in _h], [e for e in P.cpu_events if "shaders" in e[1]],
       "shaders" in P.info("beta")),
      ([("beta", "12210", 10000, 150, "completed", True)], [("beta", "shaders 12210 completed 10000 in 150s cause first")], False))
rows = list(_csv.DictReader(open(pfile)))
check("its start and end are logged once each, with the game, whether a game was open and how long it took", ([e for e in ev2 if "prep" in e[1]], ev3, [(r["event"], r["appid"], r["duration_s"]) for r in rows]),
      ([], [("beta", "prep_end")], [("prep_start", "12210", ""), ("prep_end", "12210", "120")]))
check("without diagnostic mode the person is not told", P.diag("beta"), False)
os.makedirs(os.path.join(root, "beta"), exist_ok=True); open(os.path.join(root, "beta", ".settings.json"), "w").write('{"diag": true}')
check("diagnostic mode is the operator's flag in the place's settings", P.diag("beta"), True)
P.stop("beta")

# --- the machine's profile, the inventory and which games fit
mn = pc.missing_needs
prof = {"gpu": "NVIDIA GeForce RTX 3060 Ti", "vram_gb": 8.0, "rt": True, "disk_free_gb": 380, "ram_gb": 31}
check("a game whose needs the machine meets: nothing missing", mn(prof, {"rt": True, "vram_gb": 6, "disk_gb": 45}), [])
check("missing ray tracing, VRAM and disk are each named", mn({**prof, "rt": False, "vram_gb": 6.0, "disk_free_gb": 10}, {"rt": True, "vram_gb": 8, "disk_gb": 45}),
      ["ray tracing", "VRAM 8 GB", "free disk 45 GB"])
check("a value the machine does not report counts as missing (never a guess in favour)", mn({}, {"rt": True, "vram_gb": 2}), ["ray tracing", "VRAM 2 GB"])
check("no needs, or needs that are not numbers (a true as VRAM), ask for nothing", (mn(prof, None), mn(prof, {"vram_gb": True, "rt": "yes"})), ([], []))
calls_p = []
def fake_run(argv, stdin=None, timeout=30):
    calls_p.append(argv[0])
    if argv[0] == "nvidia-smi":
        return 0, "NVIDIA GeForce RTX 3060 Ti, 8192, 595.112.07\n"
    if argv[0] == "vulkaninfo":
        return 0, "head\nGPU0:\n\tdeviceName = NVIDIA GeForce RTX 3060 Ti\nDevice Extensions:\n\tVK_KHR_ray_tracing_pipeline : extension revision 1\nGPU1:\n\tdeviceName = llvmpipe\n\tVK_KHR_ray_tracing_pipeline : 1\n"
    return 1, ""
Q = pc.Places(root=root, state_path=os.path.join(tmp, "st2", "places.json"), now=lambda: clock[0], run=fake_run, idle_s=1800, warn_s=600, busy_cpu=80, active_s=90)
pr = Q.host_profile()
check("the profile is read from the machine: card, VRAM, driver, ray tracing from Vulkan, CPU, RAM, disk",
      (pr["gpu"], pr["vram_gb"], pr["driver"], pr["rt"], pr["rt_from"], isinstance(pr.get("ram_gb"), int), isinstance(pr.get("disk_free_gb"), int)),
      ("NVIDIA GeForce RTX 3060 Ti", 8.0, "595.112.07", True, "vulkan", True, True))
n0 = len(calls_p); Q.host_profile()
check("and kept an hour (no new probe on every call)", len(calls_p), n0)
R = pc.Places(root=root, state_path=os.path.join(tmp, "st3", "places.json"), now=lambda: clock[0], run=lambda a, stdin=None, timeout=30: (0, "NVIDIA GeForce GTX 1060 6GB, 6144, 595.1\n") if a[0] == "nvidia-smi" else (1, ""), idle_s=1800, warn_s=600, busy_cpu=80, active_s=90)
check("ray tracing is read from the NVIDIA card's own Vulkan section, never from llvmpipe's", (pc.vulkan_rt("GPU0:\n deviceName = NVIDIA GeForce GTX 1060 6GB\n x\nGPU1:\n deviceName = llvmpipe\n VK_KHR_ray_tracing_pipeline\n", "NVIDIA GeForce GTX 1060 6GB"),
      pc.vulkan_rt("GPU0:\n deviceName = other\n", "NVIDIA GeForce GTX 1060 6GB")), (False, None))
check("without vulkaninfo, ray tracing from the name (a GTX has none)", (R.host_profile()["rt"], R.host_profile()["rt_from"]), (False, "name"))
open(os.path.join(root, ".inventory.json"), "w").write(json.dumps({"ts": 5, "places": {"alpha": [{"store": "steam", "id": "10090", "name": "Call of Duty: World at War", "gb": 8.3}]}}))
Z = pc.Places(root=root, state_path=os.path.join(tmp, "st4", "places.json"), now=lambda: clock[0], run=fake_run, idle_s=1800, warn_s=600, busy_cpu=80, active_s=90)
check("before the first probe, which games fit is unknown (empty), never 'does not fit'", Z.games_fit(), [])
check("the overview never probes the machine itself (the tick does, hourly)", (Q.overview()["profile"] is Q._profile, len([c for c in calls_p if c in ("nvidia-smi", "vulkaninfo")])), (True, 2))
ov = Q.overview()
check("the overview carries the profile, the games installed per place and which game profiles fit here",
      (ov["profile"]["gpu"], ov["installed"]["alpha"][0]["name"], ov["installed_ts"], all("fits" in g for g in ov["games_fit"]) and len(ov["games_fit"]) >= 1),
      ("NVIDIA GeForce RTX 3060 Ti", "Call of Duty: World at War", 5, True))
open(os.path.join(root, ".inventory.json"), "w").write("not json")
check("a broken inventory file is nothing, not an error", Q.overview()["installed"].get("alpha"), [])
os.remove(os.path.join(root, ".inventory.json"))

# ---- the memory guardian's incidents: the person is told (desktop + bot) once per kill, logged, and an old or broken file is skipped
spool = os.path.join(tmp, "incidents"); os.makedirs(spool)
P5 = pc.Places(root=root, state_path=os.path.join(tmp, "st9", "places.json"), now=lambda: 5000.0, idle_s=1800, warn_s=600, busy_cpu=80, active_s=90)
told = []
P5.notify = lambda name, event, minutes=None, urgency="critical", show_s=0, bot=True, extra="": told.append((name, event, extra, bot))
places_here = sorted(n for n in os.listdir(root) if os.path.isdir(os.path.join(root, n)) and not n.startswith("."))
pl = places_here[0]
json.dump({"ts": 4990, "event": "memguard_kill", "place": pl, "program": "metro", "game": "", "rss_mb": 15000, "reason": "over_place_limit",
           "host_available_mb": 9000, "place_limit_mb": 12288, "killed": True}, open(os.path.join(spool, f"4990000-{pl}.json"), "w"))
json.dump({"ts": 100, "place": pl}, open(os.path.join(spool, f"100000-{pl}.json"), "w"))
open(os.path.join(spool, "broken.json"), "w").write("{nope")
ev = P5.watch_incidents(spool=spool)
check("an incident tells the person once: desktop and bot, with the program's name", (ev, told), ([(pl, "game_crash")], [(pl, "game_crash", "metro", True)]))
check("the incident is logged in places-incidents.csv", "over_place_limit" in open(os.path.join(tmp, "st9", "places-incidents.csv")).read(), True)
told.clear()
check("a second look tells nothing new", (P5.watch_incidents(spool=spool), told), ([], []))
check("game_crash reaches every notice level", all("game_crash" in v for v in pc.NOTICE_EVENTS.values() if v is not None), True)
check("the desktop text exists in every language", "game_crash" in pc.DESKTOP_TEXT and all(pc.L.tr(x, c) != x for c in ("es", "ru") for v in pc.DESKTOP_TEXT.values() for x in v), True)
check("titles and bodies take the game's name (no raw {g} on the desktop)", all("{" not in pc.L.tr(x, c, minutes=1, game="GTA IV") for c in ("en", "es", "ru") for v in pc.DESKTOP_TEXT.values() for x in v), True)

# --- build age: which image each place runs, read by the tick at most every IMAGE_TTL, never by the overview
P6 = pc.Places(root=root, state_path=os.path.join(tmp, "st10", "places.json"), now=lambda: clock[0], idle_s=1800, warn_s=600, busy_cpu=80, active_s=90)
OLD, NEW = "sha256:" + "1" * 64, "sha256:" + "2" * 64
_dk = []
def _docker(*a, stdin=None, timeout=30):
    _dk.append(a)
    if a[0] == "inspect":
        return (0, f"{OLD}|bridgeai-place-steam:latest|2026-11-20T10:00:00Z|{'true' if a[-1] == 'alphadoc' else 'false'}|2026-11-21T09:00:00.5Z\n")
    if a[:2] == ("image", "inspect"):
        return (0, {"bridgeai-place-steam:latest": f"{NEW}|2026-11-29T22:19:07Z|bridgeai-place-steam:latest,bridgeai-place-steam:20261129-bbbbbbb",
                    OLD: f"{OLD}|2026-11-19T08:00:00Z|bridgeai-place-steam:prev,bridgeai-place-steam:20261119-aaaaaaa-dirty"}[a[-1]] + "\n")
    return (1, "")
P6.docker = _docker
P6.refresh_images()
ep = lambda v: pc.docker_time(v)
a6 = P6.place_images["alpha"]
check("build age: image, when built, since when the container is on it, running since; the tag now names a newer build (not current)",
      (a6["image"], a6["created"], a6["since"], a6["started"], a6["current"], a6["tag"]),
      ("111111111111", ep("2026-11-19T08:00:00Z"), ep("2026-11-20T10:00:00Z"), ep("2026-11-21T09:00:00Z"), False, "bridgeai-place-steam:latest"))
check("build age: a stopped place has no running-since; each tag and image asked once for all places", (P6.place_images["beta"]["started"],
      len([c for c in _dk if c[:2] == ("image", "inspect")])), (None, 2))
n6 = len(_dk); P6.refresh_images()
check("build age: not asked again before IMAGE_TTL", len(_dk), n6)
check("build age: the dated tag of the image the place runs (image_tag.py), not the one :latest names now", a6["dated"], "20261119-aaaaaaa-dirty")
check("dated tag: the newest of several, None without one (a build from before image_tag)",
      (pc.dated_tag("r:20261130-1111111,r:20261201-2222222.2,r:latest"), pc.dated_tag("r:latest,r:prev"), pc.dated_tag("")), ("20261201-2222222.2", None, None))
check("dated tag: on one day a commit beats norev, .10 beats .9",
      (pc.dated_tag("r:20261201-norev,r:20261201-abcdef1"), pc.dated_tag("r:20261201-abcdef1.9,r:20261201-abcdef1.10")), ("20261201-abcdef1", "20261201-abcdef1.10"))
P6.names = lambda: ["alpha"]; P6.place_spec = lambda n: None; P6.info = lambda n: {"running": True}
P6.inventory = lambda: {}
check("the overview carries the place's build from the last read, no docker call", ([p["build"]["current"] for p in P6.overview()["places"]], len(_dk)), ([False], n6))
check("docker's zero time and a bad time are None", (pc.docker_time("0001-01-01T00:00:00Z"), pc.docker_time("x")), (None, None))

# --- languages: what the person reads is translated (aibridge/locales); the expected words are in this test's data files
import shutil
os.environ.pop("AIBRIDGE_LANGS", None)
os.environ["GATE_ENV_FILE"] = os.path.join(tmp, "lang-host.env")      # not there yet: a host's own host.env must not decide these checks
W = {c: pc.L.data("gpu-host.gate.place_control_selftest", c) for c in ("en", "es", "ru")}
L7 = pc.Places(root=root, state_path=os.path.join(tmp, "st11", "places.json"), now=lambda: 5000.0, idle_s=1800, warn_s=600, busy_cpu=80, active_s=90)
_sent = []
L7.docker = lambda *a, stdin=None, timeout=30: (_sent.append(a), (0, "set\n"))[1]
L7.container_state = lambda n: "running"
def said(event, lang):
    L7.settings = lambda n: {"lang": lang} if lang else {}
    n = len(_sent)
    L7.notify("alpha", event, 5, "low", 1, bot=False, extra="Doom")
    for _ in range(100):
        if len(_sent) > n: break
        time.sleep(0.02)
    a = _sent[-1]
    i = a.index(pc.NOTIFY_DESKTOP_SH)
    return [a[i + 2], a[i + 3]]
for code, person in (("es", "es"), ("ru", "ru"), ("en", "en"), ("en", None), ("en", "xx")):
    got = {e: said(e, person) for e in pc.DESKTOP_TEXT}
    check(f"desktop notices of a place with lang {person}: {code}", got, {e: W[code][e] for e in pc.DESKTOP_TEXT})
    L7.brand_root("alpha")
    check(f"brand screen of a place with lang {person}: {code}", list(_sent[-1][-3:]), W[code]["brand"] + [code])
L7.settings = lambda n: {}
os.environ["AIBRIDGE_LANGS"] = "ru,es"
check("a place with no language takes the installation's first one", (L7.lang("alpha"), said("shot", None)), ("ru", W["ru"]["shot"]))
os.environ.pop("AIBRIDGE_LANGS")
open(os.environ["GATE_ENV_FILE"], "w").write('# languages\nexport AIBRIDGE_LANGS="ru,es"\n')
check("a place with no language takes host.env's first one (the gate does not export that file)", (L7.lang("alpha"), said("shot", None)), ("ru", W["ru"]["shot"]))
os.environ["AIBRIDGE_LANGS"] = "es"
check("the process's own AIBRIDGE_LANGS wins over host.env", L7.lang("alpha"), "es")
os.environ.pop("AIBRIDGE_LANGS")
os.remove(os.environ["GATE_ENV_FILE"])
bare = pc._lang_module(())
check("without the packs the gate's words are English and the person's code still reaches the desktop",
      (bare.tr("Restarting your desktop", "es"), bare.choose("es"), bare.choose(None, langs="ru,es"), bare.choose("x; y"), bare.choose(None)),
      ("Restarting your desktop", "es", "ru", "en", "en"))
spool2 = os.path.join(tmp, "incidents2"); os.makedirs(spool2)
open(os.path.join(spool2, "1.json"), "w").write(json.dumps({"ts": 4990, "place": pl}))
for code in ("es", "ru", "en"):
    L8 = pc.Places(root=root, state_path=os.path.join(tmp, "st12" + code, "places.json"), now=lambda: 5000.0)
    heard = []
    L8.settings = lambda n: {"lang": code}
    L8.notify = lambda name, event, minutes=None, urgency="critical", show_s=0, bot=True, extra="": heard.append(extra)
    L8.watch_incidents(spool=spool2)
    check(f"a kill with no program name says so in the person's language ({code})", heard, [W[code]["unknown_game"]])

# the programs inside the desktop: the load panel and the switch-off question
PLACES_DIR = os.path.join(HERE, "..", "places")
def home_with(lang, *where):
    h = tempfile.mkdtemp(dir=tmp)
    if lang:
        os.makedirs(os.path.join(h, *where), exist_ok=True)
        open(os.path.join(h, *where, "lang"), "w").write(lang + "\n")
    return h
def run_in(h, *argv, **env):
    e = {k: v for k, v in os.environ.items() if k != "AIBRIDGE_LANGS"}
    e.update(HOME=h, **env)
    return subprocess.run([sys.executable, "-I", *argv], env=e, capture_output=True, text=True, timeout=60)
for code, person, where in (("es", "es", (".config", "bridgeai")), ("ru", "ru", (".bridgeai",)), ("en", None, ())):
    out = run_in(home_with(person, *where), os.path.join(PLACES_DIR, "place-load")).stdout
    w = W[code]["load"]
    check(f"the load panel in {code}: label, tooltip", [x for x in w[:-2] if x not in out], [])
zb = tempfile.mkdtemp(dir=tmp)
for name in ("zenity", "notify-send"):
    open(os.path.join(zb, name), "w").write(f"#!{sys.executable}\nimport json, os, sys\nopen(os.path.join(os.environ['HOME'], '{name}.args'), 'w').write(json.dumps(sys.argv[1:]))\n")
    os.chmod(os.path.join(zb, name), 0o755)
for code, person in (("es", "es"), ("ru", "ru"), ("en", None)):
    h = home_with(person, ".bridgeai")
    r = run_in(h, os.path.join(PLACES_DIR, "place-apagar"), PATH=zb + os.pathsep + os.environ["PATH"])
    z = json.load(open(os.path.join(h, "zenity.args"))); n = json.load(open(os.path.join(h, "notify-send.args")))
    t, q, yes, no, done = W[code]["ask"]
    check(f"the switch-off question in {code}, then the request file",
          (r.returncode, z, n[-2:], os.path.isfile(os.path.join(h, ".bridgeai", "apagar"))),
          (0, ["--question", "--title=" + t, "--text=" + q, "--ok-label=" + yes, "--cancel-label=" + no, "--width=380"], [t, done], True))
entry = os.path.join(tmp, "place-apagar.desktop")
shutil.copy(os.path.join(PLACES_DIR, "place-apagar.desktop"), entry)
run_in(tmp, os.path.join(PLACES_DIR, "place-apagar"), "localize", entry)
run_in(tmp, os.path.join(PLACES_DIR, "place-apagar"), "localize", entry)
lines = open(entry, encoding="utf-8").read().splitlines()
check("the desktop entry gets one name per installed language, once", [l for l in lines if l.startswith("Name")],
      ["Name=" + W["en"]["entry_name"], "Name[es]=" + W["es"]["entry_name"], "Name[ru]=" + W["ru"]["entry_name"]])

print("\n%s" % ("all passed" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
