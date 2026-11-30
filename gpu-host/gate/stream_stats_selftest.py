#!/usr/bin/env python3
"""Offline checks for stream_stats.py: Selkies' WebRTC statistics CSV summarised per minute (columns by prefix and suffix, never by id), the
in-place read, the gate's side (history once per minute, the place's state, stutters in the log). Synthetic files shaped like the real one of
2026-11-30 (~1150 columns, fps median 57, min 52, 9 s under 55 in 6 minutes, jitter 2-6 ms, RTT up to 47 ms, counters that never moved).
Run: python3 -I stream_stats_selftest.py"""
import calendar, csv, importlib.util, json, os, subprocess, sys, tempfile, time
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


st_ = load("stream_stats"); ss = load("shader_stats")
T0 = calendar.timegm((2026, 11, 30, 5, 23, 0, 0, 0, 0))
SUF = ["framesPerSecond", "jitter", "jitterBufferDelay", "jitterBufferEmittedCount", "freezeCount", "totalFreezesDuration", "framesDropped",
       "packetsLost", "nackCount", "pliCount", "keyFramesDecoded"]


def header(vid="IT01V2320175118", aid="IT01A42"):
    h = ["timestamp"] + [f"inbound-rtp.{s}" for s in SUF] + [f"inbound-rtp-{vid}.{s}" for s in SUF] + [f"inbound-rtp-{aid}.{s}" for s in ("jitter", "packetsLost")]
    h += ["candidate-pair.currentRoundTripTime", "outbound-rtp-OT01V77.qualityLimitationReason", "outbound-rtp.qualityLimitationReason"]
    h += [f"codec-CIT01_96.c{i}" for i in range(1150 - len(h))]             # the ~1150 columns of the real file, unused
    return h


def row(h, t, fps, jit, rtt, cnt=None, vid="IT01V2320175118", aid="IT01A42", qlr="none"):
    v = {"timestamp": time.strftime("%d/%B/%Y:%H:%M:%S", time.gmtime(t)), "inbound-rtp.framesPerSecond": "30",       # the stale generic one
         f"inbound-rtp-{vid}.framesPerSecond": fps, f"inbound-rtp-{vid}.jitter": jit, f"inbound-rtp-{aid}.jitter": "0.9",
         f"inbound-rtp-{aid}.packetsLost": "7", "candidate-pair.currentRoundTripTime": rtt, "outbound-rtp-OT01V77.qualityLimitationReason": qlr}
    base = {"freezeCount": 3, "totalFreezesDuration": 1.2, "framesDropped": 12, "packetsLost": 0, "nackCount": 4, "pliCount": 1,
            "keyFramesDecoded": 9, "jitterBufferDelay": 50.0, "jitterBufferEmittedCount": 20000}
    base.update(cnt or {})
    for k, x in base.items():
        v[f"inbound-rtp-{vid}.{k}"] = x
    return [str(v.get(c, "")) for c in h]


# tonight: 6 minutes, nothing cumulative moves
LOWS = {60 + 10: 52, 60 + 11: 53, 60 + 12: 54, 60 + 13: 54, 60 + 14: 53, 180 + 30: 54, 180 + 31: 54, 180 + 32: 53, 180 + 33: 54}
H = header()
ROWS = [row(H, T0 + s, LOWS.get(s, (56, 57, 58)[s % 3]), (0.002, 0.003, 0.004, 0.006)[s % 4], 0.030 + (s % 18) / 1000) for s in range(360)]
ROWS += [row(H, T0 + 360 + s, 57, 0.003, 0.031) for s in range(6)]           # the minute that is still filling
mins = st_.summarise(H, ROWS, 0, T0 + 366, 55)
check("six finished minutes; the one still filling waits", [m["min"] - T0 for m in mins], [0, 60, 120, 180, 240, 300])
check("tonight's numbers: fps median 57, min 52, 9 s under 55, jitter 2-6 ms, RTT max 47 ms",
      (st_.median([m["fps_med"] for m in mins]), min(m["fps_min"] for m in mins), sum(m["low_s"] for m in mins), min(m["jit_med_ms"] for m in mins) >= 2,
       max(m["jit_max_ms"] for m in mins), max(m["rtt_max_ms"] for m in mins), [m["n"] for m in mins]),
      (57, 52, 9, True, 6.0, 47.0, [60] * 6))
check("the stale generic column (30 fps) and the audio connection are never used", any(m["fps_min"] == 30 for m in mins) or any(m["jit_max_ms"] > 100 for m in mins), False)
check("counters that never moved add nothing (no lost, freezes, drops in the minutes)", sorted({k for m in mins for k in m}),
      sorted(["min", "n", "fps_min", "fps_med", "low_s", "low_run", "low_head", "low_tail", "jit_med_ms", "jit_max_ms", "rtt_med_ms", "rtt_max_ms", "qlr"]))
check("each minute keeps its longest run of low seconds and the low seconds at its edges", [(m.get("low_run"), m.get("low_head"), m.get("low_tail")) for m in mins],
      [(None, None, None), (5, 0, 0), (None, None, None), (4, 0, 0), (None, None, None), (None, None, None)])
check("the sender's quality limitation reason", {m["qlr"] for m in mins}, {"none"})
check("a stream that stopped: its last minute is given once it is 90 s old", [m["min"] - T0 for m in st_.summarise(H, ROWS, 0, T0 + 500, 55)][-1], 360)
check("only minutes after `since`", [m["min"] - T0 for m in st_.summarise(H, ROWS, T0 + 180, T0 + 366, 55)], [240, 300])

# another night: a new connection id, counters that move (and one that goes back), a stutter, garbage rows
H2 = header("IT01V999", "IT01A5")
R2 = []
for s in range(180):
    c = {"framesDropped": 12 + (3 if s >= 70 else 0), "freezeCount": 3 + (1 if s >= 75 else 0), "totalFreezesDuration": 1.2 + (0.8 if s >= 75 else 0),
         "packetsLost": 5 if 60 <= s < 130 else (2 if s >= 130 else 0), "jitterBufferDelay": 50.0 + (1.5 if s >= 61 else 0) + (0 if s < 120 else 0.6),
         "jitterBufferEmittedCount": 20000 + (60 if s >= 61 else 0) + (0 if s < 120 else 60)}
    fps = 40 if 60 <= s < 72 else 58
    R2.append(row(H2, T0 + s, fps, 0.004, 0.035, c, "IT01V999", "IT01A5", "bandwidth" if 60 <= s < 120 else "none"))
R2.insert(5, R2[5][:100])                                                      # a cut row
R2.insert(9, ["31/Nonember/2026:05:23:09"] + R2[9][1:])                         # a bad time
bad = row(H2, T0 + 20, "NaN", "x", "inf", None, "IT01V999", "IT01A5"); R2.insert(20, bad)
m2 = st_.summarise(H2, R2, 0, T0 + 1000, 55)
check("a new connection id is matched by prefix and suffix", len(m2), 3)
check("the minute with the stutter: 12 s under 55, the drops, the freeze and its length, the lost packets, the bandwidth limit, the jitter buffer",
      {k: m2[1].get(k) for k in ("low_s", "fps_min", "dropped", "freezes", "freeze_s", "lost", "qlr", "jb_ms")},
      {"low_s": 12, "fps_min": 40, "dropped": 3, "freezes": 1, "freeze_s": 0.8, "lost": 5, "qlr": "bandwidth", "jb_ms": 25.0})
check("a counter that goes back counts again from its new value (lost 5 -> 2: 2 more)", (m2[2].get("lost"), m2[2].get("jb_ms")), (2, 10.0))
check("cut rows, bad times and non-numbers are skipped", m2[0]["n"], 60)

# the in-place read: the newest file, never a link, the header kept when only the tail is read
shm = os.path.join(tmp, "shm"); os.makedirs(shm)
def write(name, h, rows, mtime):
    p = os.path.join(shm, name)
    with open(p, "w", newline="") as f:
        csv.writer(f).writerows([h] + rows)
    os.utime(p, (mtime, mtime))
write("selkies-stats-video-2026-11-29:22:00:00.csv", H2, R2, T0 - 3600)
write("selkies-stats-video-2026-11-30:05:22:53.csv", H, ROWS, T0 + 366)
os.symlink("/etc/passwd", os.path.join(shm, "selkies-stats-video-2026-12-01:00:00:00.csv"))
st_.TAIL = 200_000                                                             # a few rows of 1150 columns: forces the tail path
start, hh, rr = st_.read_newest(shm)
check("the newest real file is read (a link is not), from its start time in the name", (start, len(hh), hh[0]), (calendar.timegm((2026, 11, 30, 5, 22, 53, 0, 0, 0)), 1150, "timestamp"))
check("a tail read keeps the header and drops the cut first row", (len(rr) < len(ROWS), all(len(x) == 1150 for x in rr)), (True, True))
st_.TAIL = 6 * 2 ** 20
got = st_.inside(0, 55, shm)
check("the in-place answer: the stream's start and its finished minutes", (got["stream"], len(got["minutes"]) >= 6), (start, True))
src = open(os.path.join(HERE, "stream_stats.py")).read()
out = subprocess.run([sys.executable, "-I", "-c", src, "inside", "0", "55"], capture_output=True, text=True, timeout=30, env={"PATH": os.environ["PATH"]}).stdout
check("run as `python3 -c` it prints JSON (this machine's /dev/shm has no stats: nothing)", json.loads(out).get("minutes"), [])

# the gate's side: once per minute into the history, the place's state, stutters in the clock's log, checked input
class FakePlaces:
    def __init__(self, sp, now, answer, logs=""):
        self.state_path, self.now, self.answer, self.calls, self.logs, self.runs = sp, now, answer, [], logs, []
        self.last_game_id, self.game_fps = {}, None
    def user(self, name):
        return "3005:3005"
    def load(self):
        return {}
    def docker(self, *a, timeout=30):
        self.calls.append(a)
        return 0, json.dumps(self.answer(int(a[-2])))
    def run(self, argv, stdin=None, timeout=30):
        self.runs.append(argv)
        return 0, self.logs
    def fps(self, name, since=0):
        return {"now": self.game_fps} if self.game_fps is not None else None
HP = lambda d: [json.loads(l) for l in open(os.path.join(tmp, d, "places-history.jsonl"))]
clock = [T0 + 366]
sp = os.path.join(tmp, "st", "places.json")
P = FakePlaces(sp, lambda: clock[0], lambda since: st_.inside(since, 55, shm, clock[0]))
ev = st_.tick(P, "beta")
hist = HP("st")
WARN = ("stream: client WebRTC statistics are on in this place (SELKIES_ENABLE_WEBRTC_STATISTICS=true): they make the picture hitch every second; "
        "switch them off after the diagnostic")
check("the finished minutes go into the host's history, keyed by place and minute, numbers only; a stats file means the client stats are on "
      "(they cause a 1 s hitch): said once in the clock's log", ([r["t"] for r in hist], {r["place"] for r in hist}, ev), (["stream"] * 6, {"beta"}, [WARN]))
check("the history names no connection id, path or file", any(x in json.dumps(hist) for x in ("IT01", "shm", "selkies", "/")), False)
check("the exec runs as the place's user with a timeout inside, and passes the last minute it has", (P.calls[0][:6], P.calls[0][-2]),
      (("exec", "-u", "3005:3005", "betadoc", "timeout", "20"), "0"))
check("Selkies' own log is read with docker logs from the host (both streams), never inside", P.runs[0][:2] + P.runs[0][-1:], ["sh", "-c", "betadoc"])
clock[0] += 60; evn = st_.tick(P, "beta")
check("the next look asks only for later minutes and records nothing twice, and does not repeat the stats warning for the same stream",
      (P.calls[-1][-2], len(HP("st")), evn), (str(T0 + 300), 6, []))
s = st_.status(P, "beta")
check("the place's state shows the last 5 minutes with their UTC time, the seconds under the floor and the median fps",
      ([m["min_utc"] for m in s["minutes"]], s["low_s"], s["fps_med"], "place" in json.dumps(s["minutes"])), (["05:24", "05:25", "05:26", "05:27", "05:28"], 9, 57, False))
check("... and a line for the session still open, with its verdict",
      (s["last_session"]["verdict"], s["last_session"]["line"].endswith("(open)"), "fps median 57" in s["last_session"]["line"]), ("some stutter", True, True))
os.remove(os.path.join(shm, "selkies-stats-video-2026-11-30:05:22:53.csv"))
os.utime(os.path.join(shm, "selkies-stats-video-2026-11-29:22:00:00.csv"), (T0 + 2000, T0 + 2000))
P2 = FakePlaces(sp, lambda: clock[0], lambda since: st_.inside(since, 55, shm, clock[0]))
P2.__dict__["_place_history"] = P.__dict__["_place_history"]
ev2 = st_.tick(P2, "beta")
rows2 = P2.__dict__["_place_history"].rows
check("after a gate restart it goes on from the last minute in the history (an older file adds nothing)", (P2.calls[-1][-2], len([r for r in rows2 if r["t"] == "stream"])),
      (str(T0 + 300), 6))
sess = [r for r in rows2 if r["t"] == "session"]
check("a new stats file ends the session before it: one summary row (tonight's numbers) and a line in the clock's log, plus the stats warning",
      ([(r["transport"], r["start"], r["dur_s"], r["fps_med"], r["low_s"], r["worst_low_run_s"], r["verdict"]) for r in sess], len(ev2), WARN in ev2),
      ([("webrtc", calendar.timegm((2026, 11, 30, 5, 22, 53, 0, 0, 0)), 367, 57, 9, 5, "some stutter")], 2, True))
P3 = FakePlaces(os.path.join(tmp, "st3", "places.json"), lambda: T0 + 1000, lambda since: st_.inside(since, 55, shm, clock[0]))
ev3 = st_.tick(P3, "gamma")
check("a stutter minute (10+ s under the floor) and a minute with lost packets are said in the clock's log", [e for e in ev3 if e.startswith("stream stutter")],
      ["stream stutter 05:24Z: 12 s under 55 fps, fps min 40, freezes 1, lost 5", "stream stutter 05:25Z: 0 s under 55 fps, fps min 58, freezes 0, lost 2"])
s3 = [r for r in HP("st3") if r["t"] == "session"]
check("a session with no minute for 10 minutes has ended; a 12 s low run makes it bad",
      [(r["worst_low_run_s"], r["freezes"], r["lost"], r["verdict"], r["blame"]) for r in s3], [(12, 1, 7, "bad", "unknown")])
P4 = FakePlaces(os.path.join(tmp, "st4", "places.json"), lambda: T0 + 1000, lambda since: {"stream": "x", "minutes": [
    {"min": T0 + 7, "fps_med": 50}, {"min": T0, "fps_med": 5000, "fps_min": 3}, {"min": T0 + 60, "fps_med": 57, "qlr": "<script>", "lost": -4, "low_s": True},
    "nope", {"min": True, "fps_med": 1}]})
st_.tick(P4, "delta")
check("what the place answers is checked: odd minutes, impossible numbers, unknown words and non-numbers are dropped",
      [{k: v for k, v in r.items() if k not in ("t", "place", "start")} for r in HP("st4") if r["t"] == "stream"], [{"min": T0 + 60, "fps_med": 57}])
P5 = FakePlaces(os.path.join(tmp, "st5", "places.json"), lambda: T0, lambda since: None)
P5.docker = lambda *a, timeout=30: (1, "")
P5.run = lambda *a, **k: (1, "")
check("a place that cannot answer (an old image, stopped): nothing, no error", (st_.tick(P5, "eps"), st_.status(P5, "eps")), ([], None))
clock[0] = T0 + 3600
check("the state shows minutes only from the last quarter hour", "minutes" in (st_.status(P, "beta") or {}), False)
P8 = FakePlaces(os.path.join(tmp, "st8", "places.json"), lambda: T0, lambda since: {"stream": None, "minutes": []})
ev8 = st_.tick(P8, "eta")
s8 = st_.status(P8, "eta")
check("no stats file (the client stats off, the normal case): no warning, nothing recorded, the WebRTC frame rate is 'not measured'",
      (ev8, s8.get("webrtc_fps"), "minutes" in s8, os.path.exists(os.path.join(tmp, "st8", "places-history.jsonl")) and HP("st8") or []),
      ([], "not measured", False, []))

# sessions and verdicts
def mk(i, **kw):
    return dict({"min": T0 + 60 * i, "n": 60, "fps_min": 56, "fps_med": 58, "low_s": 0}, **kw)
clean_s = st_.webrtc_session("p", T0, [mk(i) for i in range(10)])
check("a clean session is ok", (clean_s["verdict"], clean_s["blame"], clean_s["worst_low_run_s"]), ("ok", "none", 0))
joined = st_.webrtc_session("p", T0, [mk(0), mk(1, low_s=4, low_run=4, low_head=0, low_tail=4), mk(2, low_s=7, low_run=7, low_head=7, low_tail=0)] + [mk(i) for i in range(3, 20)])
check("low seconds at a minute's end and the next one's start are one run (4 + 7 = 11 s: bad)", (joined["worst_low_run_s"], joined["verdict"]), (11, "bad"))
gap = st_.webrtc_session("p", T0, [mk(1, low_s=4, low_run=4, low_head=0, low_tail=4), mk(3, low_s=7, low_run=7, low_head=7, low_tail=0)])
check("... but not across a missing minute", gap["worst_low_run_s"], 7)
allow = st_.webrtc_session("p", T0, [mk(0, low_s=2, low_run=2, low_head=0, low_tail=2), mk(1, n=60, low_s=60, low_run=60, low_head=60, low_tail=60), mk(2, low_s=3, low_run=3, low_head=3, low_tail=0)])
check("a whole low minute carries the run through it (2 + 60 + 3)", allow["worst_low_run_s"], 65)
st_mins = [mk(i, game="steam:12210", game_fps=60) for i in range(10)]
st_mins[4].update(low_s=8, low_run=8, low_head=0, low_tail=0)
stream_only = st_.webrtc_session("p", T0, st_mins)
check("stream stutters while the game is smooth: the stream's fault", (stream_only["verdict"], stream_only["blame"], stream_only["game"]), ("some stutter", "stream", "steam:12210"))
both = st_.webrtc_session("p", T0, [dict(m, game_fps=40 if i < 5 else 60) for i, m in enumerate(st_mins)])
check("both stutter: the game's", (both["verdict"], both["blame"], both["game_low_minutes"]), ("some stutter", "game", 5))
gonly = st_.webrtc_session("p", T0, [mk(i, game_fps=40) for i in range(10)])
check("the game slow and the stream fine", (gonly["verdict"], gonly["blame"]), ("ok", "game (stream fine)"))
check("tonight's minutes: some stutter (2.5 % under 55, worst run 5 s)", st_.webrtc_session("p", T0, [dict(m) for m in mins])["verdict"], "some stutter")

# WebSocket: Selkies' log only (the page reports no frame rate there)
LOGL = lambda t, msg: time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".123456789Z " + msg
WS0 = T0 + 50000
logs = "\n".join([LOGL(WS0, "INFO Client ('192.0.2.1', 5555) connected"), "garbage",
                  LOGL(WS0 + 100, "WARNING Backpressure TRIGGERED for 'primary'. S:1, C:2 (EffDesync:31.5f > Allowed:15.0f; path holding, page heard 0.2 s ago)."),
                  LOGL(WS0 + 200, "WARNING Backpressure TRIGGERED for 'primary'. S:1, C:2 (EffDesync:12.0f > Allowed:15.0f; path delivered, page heard 0.1 s ago)."),
                  LOGL(WS0 + 400, "WARNING Backpressure TRIGGERED for 'primary'. S:1, C:2 (EffDesync:20.0f > Allowed:15.0f; path holding, page heard 0.1 s ago).")])
P6 = FakePlaces(os.path.join(tmp, "st6", "places.json"), lambda: WS0 + 600, lambda since: {"stream": None, "minutes": []}, logs)
P6.last_game_id, P6.game_fps = {"zeta": "steam:12210"}, 60
st_.tick(P6, "zeta")
s6 = st_.status(P6, "zeta")
check("a WebSocket page now: the state says so with Selkies' stalls, no invented frame rate", (s6.get("transport"), s6.get("ws_stalls"), "minutes" in s6), ("websocket", 3, False))
P6.logs = logs + "\n" + LOGL(WS0 + 1800, "INFO Client 192.0.2.1:5555 disconnected: closed")
P6.now = lambda: WS0 + 1900
ev6 = st_.tick(P6, "zeta")
w6 = [r for r in HP("st6") if r["t"] == "session"]
check("its session on disconnect: transport websocket, fps not measured, 3 stalls (2 network, 1 browser), 6 an hour, some stutter",
      [(r["transport"], r["fps"], r["stalls"], r["stalls_network"], r["stalls_browser"], r["stalls_per_h"], r["behind_max_f"], r["game"], r["verdict"]) for r in w6],
      [("websocket", "not measured", 3, 2, 1, 6.0, 31.5, "steam:12210", "some stutter")])
check("the log line says it", any("websocket 30 min: fps not measured, 3 stalls" in e for e in ev6), True)
check("each read of the log starts after the last line the one before saw", (P6.runs[-1][-2], P6._stream_ws["zeta"]["log_ts"]), (str(WS0 + 400 + 1), WS0 + 1800))
P7 = FakePlaces(os.path.join(tmp, "st7", "places.json"), lambda: T0 + 2000, lambda since: st_.inside(since, 55, shm, T0 + 2000),
                "\n".join([LOGL(T0 - 5, "INFO Client ('192.0.2.1', 1) connected"), LOGL(T0 + 400, "INFO Client 192.0.2.1:1 disconnected: x")]))
st_.tick(P7, "eta")
check("a log session that overlaps a stats file is that WebRTC session's page, not a second session",
      sorted(r["transport"] for r in HP("st7") if r["t"] == "session"), ["webrtc"])

# the command line: "how did the stream go tonight"
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "stream_stats.py"), "sessions", "--hours", "100000", "--file", os.path.join(tmp, "st6", "places-history.jsonl")],
                   capture_output=True, text=True, timeout=30)
check("the sessions command prints one line per session with its verdict", (r.returncode, r.stdout.count("\n"), "-> some stutter" in r.stdout), (0, 1, True))


# retention: the stream rows go after 30 days and leave nothing in the profile
h = P.__dict__["_place_history"]; h.now = lambda: T0 + 31 * 86400
check("after 30 days the stream minutes and sessions are dropped and the profile gets nothing from them", (h.retention(30), len(h.rows), h.profile), (7, 0, {}))

print("\n%s" % ("all passed" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
