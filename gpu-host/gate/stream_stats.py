#!/usr/bin/env python3
"""stream_stats: a per-minute summary of each place's browser stream, so a stutter is on record even when nobody looks at that moment.

WARNING, read first: the WebRTC part reads a file that exists only when the place runs with SELKIES_ENABLE_WEBRTC_STATISTICS=true, and that
setting itself breaks the stream. With it on, the Selkies page calls getStats every second and sends the result to the server, and the picture
stalls about once a second, in games and in 3D apps alike (found 2026-11-30: with it off the browser stream runs a steady 60 FPS by the page's own
meter; it had been set by hand on a games place on 2026-11-28). So it stays OFF on every place; switch it on only for a short on-demand diagnostic
and off again. With it off there is no stats file: the place's state says the WebRTC frame rate is "not measured", nothing is recorded for it,
and that is the normal case. When a stats file does show up, the gate says once per stream start in its log that the stats are on and must be
switched off after the diagnostic. The WebSocket part (Selkies' own backpressure stalls from `docker logs`) needs no client stats.

Source, inside a place (only with the stats on): Selkies writes /dev/shm/selkies-stats-video-YYYY-MM-DD:HH:MM:SS.csv (one per stream start, about
a row a second, ~1150 columns, the time as 30/November/2026:05:22:54 in UTC). /dev/shm is the container's own memory: the host cannot see it and
it is gone when the place restarts, so the gate runs this same file inside the running place (`docker exec`, the person's user, like its other
in-place reads) and gets back only the finished minutes as numbers.

Columns are matched by prefix and suffix, never by the connection id in the name (`inbound-rtp-IT01V2320175118.framesPerSecond`): the generic
`inbound-rtp.*` columns are mostly empty or stale. Per row the inbound connection with a frame rate is the video one. Per minute:
  fps_min, fps_med, low_s (seconds under PLACE_STREAM_LOW_FPS, 55), jit_med_ms, jit_max_ms, rtt_med_ms, rtt_max_ms (candidate-pair),
  qlr (the sender's qualityLimitationReason most seen: none, cpu, bandwidth, other) and, only when they moved, the deltas of the cumulative
  counters: freezes, freeze_s, dropped, lost, nack, pli, keyframes, jb_ms (jitter buffer delay per emitted frame).
Measured 2026-11-30 (with the stats on, so the stream carried their own once-a-second hitch): over 6 minutes the counters did not move while the
frame rate and jitter did, so the gauges carry the minute and a counter shows up only when it really changes (a counter that goes back restarted
from 0 and counts its new value; a new connection counts from its first value on).

The rows go into the host's history (places-history.jsonl, shader_stats.History: 30 days, numbers only, keyed by place and minute); the place's
state shows the last minutes. Stdlib only, Python 3.8+ (the in-place copy runs on the image's python3).
"""
import calendar
import collections
import csv
import io
import json
import math
import os
import re
import stat
import sys
import time

SHM = "/dev/shm"
FILE = re.compile(r"selkies-stats-video-(\d{4}-\d\d-\d\d):(\d\d:\d\d:\d\d)\.csv")
TAIL = 6 * 2 ** 20                     # bytes from the end: a few minutes of ~1150-column rows
INBOUND = re.compile(r"^inbound-rtp-([A-Za-z0-9_]{1,64})\.(\w{1,40})$")
RTT = re.compile(r"^candidate-pair(?:-[A-Za-z0-9_]{1,64})?\.currentRoundTripTime$")
QLR = re.compile(r"^outbound-rtp-[A-Za-z0-9_]{1,64}\.qualityLimitationReason$")
COUNTERS = {"freezeCount": "freezes", "totalFreezesDuration": "freeze_s", "framesDropped": "dropped", "packetsLost": "lost", "nackCount": "nack",
            "pliCount": "pli", "keyFramesDecoded": "keyframes", "jitterBufferDelay": "_jbd", "jitterBufferEmittedCount": "_jbe"}
QLR_OK = ("none", "cpu", "bandwidth", "other")
KEEP = 5                               # minutes shown in the place's state


def num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def median(v):
    v = sorted(v)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2


def ts_of(text):
    try:
        return calendar.timegm(time.strptime(text.strip(), "%d/%B/%Y:%H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def columns(header):
    """Which columns matter: {"ts", "fps": {id: i}, "jit": {id: i}, "cnt": {(id, key): i}, "rtt": [i], "qlr": [i]}."""
    c = {"ts": None, "fps": {}, "jit": {}, "cnt": {}, "rtt": [], "qlr": []}
    for i, h in enumerate(header):
        h = h.strip()
        if c["ts"] is None and "timestamp" in h.lower():
            c["ts"] = i
        m = INBOUND.match(h)
        if m:
            cid, suf = m.groups()
            if suf == "framesPerSecond":
                c["fps"][cid] = i
            elif suf == "jitter":
                c["jit"][cid] = i
            elif suf in COUNTERS:
                c["cnt"][(cid, COUNTERS[suf])] = i
        elif RTT.match(h):
            c["rtt"].append(i)
        elif QLR.match(h):
            c["qlr"].append(i)
    if c["ts"] is None:
        c["ts"] = 0
    return c


def summarise(header, rows, since=0, now=None, low_fps=55.0):
    """Finished minutes after `since` (epoch of a minute's start). A minute is finished when a later row exists or its last row is 90 s old."""
    c = columns(header)
    by, prev, order = {}, {}, []
    for row in rows:
        if len(row) != len(header):
            continue                                   # a cut or half-written line
        t = ts_of(row[c["ts"]])
        if t is None:
            continue
        mi = t - t % 60
        fid = next((cid for cid, i in c["fps"].items() if num(row[i]) is not None), None)
        fps = num(row[c["fps"][fid]]) if fid else None
        if fps is None or not 0 <= fps <= 1000:
            continue                                   # nobody receiving: not a stream second
        m = by.get(mi)
        if m is None:
            m = by[mi] = {"fps": [], "jit": [], "rtt": [], "qlr": collections.Counter(), "cnt": collections.Counter(), "last": t}
            order.append(mi)
        m["fps"].append(fps)
        m["last"] = max(m["last"], t)
        j = num(row[c["jit"][fid]]) if fid in c["jit"] else None
        if j is not None and 0 <= j < 60:
            m["jit"].append(j * 1000)
        r = next((x for x in (num(row[i]) for i in c["rtt"]) if x is not None and 0 <= x < 60), None)
        if r is not None:
            m["rtt"].append(r * 1000)
        q = next((row[i].strip().lower() for i in c["qlr"] if row[i].strip()), "")
        if q:
            m["qlr"][q if q in QLR_OK else "other"] += 1
        for (cid, key), i in c["cnt"].items():         # deltas: steps up count, a counter that goes back starts again
            v = num(row[i])
            if v is None or v < 0:
                continue
            p = prev.get((cid, key))
            if p is not None:
                m["cnt"][key] += v - p if v >= p else v       # gone back: it restarted from 0
            prev[(cid, key)] = v
    now = time.time() if now is None else now
    last_t = max((by[mi]["last"] for mi in order), default=None)
    out = []
    for mi in sorted(order):
        if mi <= since:
            continue
        m = by[mi]
        if mi + 60 > last_t and now - m["last"] < 90:
            continue                                   # the current minute: next time
        row = {"min": mi, "n": len(m["fps"]), "fps_min": round(min(m["fps"]), 1), "fps_med": round(median(m["fps"]), 1),
               "low_s": sum(1 for f in m["fps"] if f < low_fps)}
        lows = [f < low_fps for f in m["fps"]]
        run = best = 0
        for x in lows:
            run = run + 1 if x else 0
            best = max(best, run)
        if best:                                       # the longest run of low seconds, and the low seconds at each edge (to join minutes)
            row["low_run"] = best
            row["low_head"] = next((i for i, x in enumerate(lows) if not x), len(lows))
            row["low_tail"] = next((i for i, x in enumerate(reversed(lows)) if not x), len(lows))
        for k, v in (("jit", m["jit"]), ("rtt", m["rtt"])):
            if v:
                row[k + "_med_ms"], row[k + "_max_ms"] = round(median(v), 1), round(max(v), 1)
        if m["qlr"]:
            row["qlr"] = m["qlr"].most_common(1)[0][0]
        cnt = m["cnt"]
        for k in ("freezes", "freeze_s", "dropped", "lost", "nack", "pli", "keyframes"):
            if cnt.get(k, 0) > 0:
                row[k] = round(cnt[k], 2) if k == "freeze_s" else int(cnt[k])
        if cnt.get("_jbe", 0) > 0:
            row["jb_ms"] = round(1000 * cnt.get("_jbd", 0) / cnt["_jbe"], 1)
        out.append(row)
    return out


def read_newest(d=SHM):
    """(stream start epoch, header, rows) of the newest stats file in `d`, never through a link; (None, None, None) when there is none."""
    try:
        dfd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return None, None, None
    try:
        best = None
        for n in os.listdir(dfd):
            m = FILE.fullmatch(n)
            if not m:
                continue
            try:
                st = os.stat(n, dir_fd=dfd, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and (best is None or st.st_mtime > best[0]):
                best = (st.st_mtime, n, m)
        if not best:
            return None, None, None
        try:
            start = calendar.timegm(time.strptime(best[2].group(1) + " " + best[2].group(2), "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            start = None
        fd = os.open(best[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dfd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return None, None, None
            with os.fdopen(os.dup(fd), "rb") as f:
                head = f.readline(4 * 2 ** 20).decode("utf-8", "replace")
                f.seek(max(f.tell(), st.st_size - TAIL))
                if f.tell() > len(head.encode()):
                    f.readline()                        # a tail read starts in the middle of a row
                body = f.read(TAIL).decode("utf-8", "replace")
        finally:
            os.close(fd)
    finally:
        os.close(dfd)
    header = next(csv.reader([head]), [])
    rows = list(csv.reader(io.StringIO(body)))
    return start, header, rows


def inside(since, low_fps, d=SHM, now=None):
    """In the place: {"stream": start, "minutes": [...]} as JSON-ready numbers."""
    start, header, rows = read_newest(d)
    if header is None:
        return {"stream": None, "minutes": []}
    return {"stream": start, "minutes": summarise(header, rows, since, now, low_fps)}


# ---- the gate's side: what comes back from the place is checked again (the person can write /dev/shm)
NUMS = {"n": (0, 100000), "fps_min": (0, 1000), "fps_med": (0, 1000), "low_s": (0, 100000), "low_run": (0, 100000), "low_head": (0, 100000),
        "low_tail": (0, 100000), "jit_med_ms": (0, 60000), "jit_max_ms": (0, 60000), "rtt_med_ms": (0, 60000), "rtt_max_ms": (0, 60000),
        "freezes": (0, 10 ** 9), "freeze_s": (0, 10 ** 9), "dropped": (0, 10 ** 12), "lost": (0, 10 ** 12), "nack": (0, 10 ** 12),
        "pli": (0, 10 ** 12), "keyframes": (0, 10 ** 12), "jb_ms": (0, 10 ** 6)}
GAME_OK = re.compile(r"(steam:\d{1,10}|quake3)")
GONE_S = 600            # a WebRTC session whose last minute is this old has ended (the page closed, the place stopped)

# The verdict of a session, measured on what was received (WebRTC) or on Selkies' own stalls (WebSocket):
#   ok            under 1 % of the seconds below the floor, no run of 3 low seconds, no freeze, no lost packet; WebSocket: under 6 stalls an hour
#   bad           5 % or more below the floor, or a run of 10 low seconds, or 3 freezes, or 50 lost packets; WebSocket: 30 stalls an hour or more
#   some stutter  anything between
# With the game's own frame rate (MangoHud) for the same minutes: stream not ok and the game fine -> "stream"; both not ok -> "game";
# only the game -> "game (stream fine)"; no game figures -> "unknown". A game is not fine when 20 % of its minutes average under the floor.
OK_LOW_SHARE, BAD_LOW_SHARE, OK_RUN, BAD_RUN, BAD_FREEZES, BAD_LOST = 0.01, 0.05, 3, 10, 3, 50
WS_OK_PER_H, WS_BAD_PER_H, GAME_BAD_SHARE = 6, 30, 0.2


def clean(m):
    if not isinstance(m, dict) or not isinstance(m.get("min"), int) or isinstance(m.get("min"), bool) or not 0 < m["min"] < 2 ** 33 or m["min"] % 60:
        return None
    out = {"min": m["min"]}
    for k, (lo, hi) in NUMS.items():
        v = m.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and lo <= v <= hi:
            out[k] = v
    if m.get("qlr") in QLR_OK:
        out["qlr"] = m["qlr"]
    return out if "fps_med" in out else None


def verdict(s):
    """(verdict, blame) of a session summary (thresholds above)."""
    if s.get("transport") == "websocket":
        per_h = s.get("stalls_per_h")
        v = "unknown" if per_h is None else "ok" if per_h < WS_OK_PER_H else "bad" if per_h >= WS_BAD_PER_H else "some stutter"
    else:
        share, run = s.get("low_share") or 0, s.get("worst_low_run_s") or 0
        if share >= BAD_LOW_SHARE or run >= BAD_RUN or (s.get("freezes") or 0) >= BAD_FREEZES or (s.get("lost") or 0) >= BAD_LOST:
            v = "bad"
        elif share < OK_LOW_SHARE and run < OK_RUN and not s.get("freezes") and not s.get("lost"):
            v = "ok"
        else:
            v = "some stutter"
    gm = s.get("game_minutes") or 0
    game_bad = None if not gm else (s.get("game_low_minutes") or 0) / gm >= GAME_BAD_SHARE
    if v in ("ok", "unknown"):
        blame = "game (stream fine)" if game_bad else "none"
    else:
        blame = "unknown" if game_bad is None else "game" if game_bad else "stream"
    return v, blame


def webrtc_session(place, stream, mins, low_fps=55.0):
    """One WebRTC session (one stats file) from its minute rows."""
    mins = sorted(mins, key=lambda m: m["min"])
    n = sum(m.get("n", 0) for m in mins)
    low = sum(m.get("low_s", 0) for m in mins)
    worst = running = 0
    prev = None
    for m in mins:
        joined = running + m.get("low_head", 0) if prev is not None and m["min"] == prev + 60 else 0
        worst = max(worst, m.get("low_run", 0), joined)
        head_all = m.get("low_head", 0) == m.get("n") and m.get("n")
        running = (joined if head_all else m.get("low_tail", 0)) if prev is not None and m["min"] == prev + 60 else m.get("low_tail", 0)
        prev = m["min"]
    games = collections.Counter(m.get("game") for m in mins if m.get("game"))
    gfps = [m["game_fps"] for m in mins if isinstance(m.get("game_fps"), (int, float))]
    s = {"t": "session", "kind": "webrtc", "transport": "webrtc", "place": place, "start": stream or mins[0]["min"], "end": mins[-1]["min"] + 60,
         "minutes": len(mins), "seconds": n, "fps_med": median([m["fps_med"] for m in mins]), "fps_min": min(m.get("fps_min", m["fps_med"]) for m in mins),
         "low_s": low, "low_share": round(low / n, 4) if n else None, "worst_low_run_s": worst}
    s["dur_s"] = s["end"] - s["start"]
    for k in ("freezes", "freeze_s", "dropped", "lost"):
        v = sum(m.get(k, 0) for m in mins)
        if v:
            s[k] = round(v, 2)
    for k in ("jit_max_ms", "rtt_max_ms"):
        v = [m[k] for m in mins if k in m]
        if v:
            s[k] = max(v)
    if games:
        s["game"] = games.most_common(1)[0][0]
    if gfps:
        s["game_fps_med"], s["game_minutes"], s["game_low_minutes"] = median(gfps), len(gfps), sum(1 for f in gfps if f < low_fps)
    s["verdict"], s["blame"] = verdict(s)
    return s


def ws_session(place, w, low_fps=55.0):
    """One WebSocket session from Selkies' log: connect..disconnect and its stalls. No frame rate: the page does not report one there."""
    dur = max(1, (w.get("end") or w["last"]) - w["start"])
    st = w.get("stalls") or []
    s = {"t": "session", "kind": "websocket", "transport": "websocket", "place": place, "start": w["start"], "end": w.get("end") or w["last"],
         "dur_s": dur, "fps": "not measured", "stalls": len(st), "stalls_per_h": round(len(st) * 3600 / dur, 1),
         "stalls_network": sum(1 for _, p in st if p == "holding"), "stalls_browser": sum(1 for _, p in st if p == "delivered"),
         "behind_max_f": max((b for b, _ in st), default=0), "game": w.get("game")}
    if w.get("partial"):
        s["partial"] = True                       # its connect line was before the gate's first read
    gfps = w.get("game_fps") or []
    if gfps:
        s["game_fps_med"], s["game_minutes"], s["game_low_minutes"] = median(gfps), len(gfps), sum(1 for f in gfps if f < low_fps)
    if not s["game"]:
        s.pop("game")
    s["verdict"], s["blame"] = verdict(s)
    return s


def line(s):
    """One line for a person or the operator."""
    t = time.strftime("%m-%d %H:%M", time.gmtime(s["start"]))
    g = f" {s['game']}" if s.get("game") else ""
    if s.get("transport") == "websocket":
        body = f"websocket {round(s['dur_s'] / 60)} min: fps not measured, {s['stalls']} stalls ({s['stalls_per_h']}/h; network {s['stalls_network']}, browser {s['stalls_browser']})"
    else:
        extra = "".join(f", {k} {s[k]}" for k in ("freezes", "dropped", "lost") if s.get(k))
        body = (f"webrtc {round(s['dur_s'] / 60)} min: fps median {s['fps_med']:g} (min {s['fps_min']:g}), {s['low_s']} s under the floor"
                f" (worst run {s['worst_low_run_s']} s){extra}, jitter max {s.get('jit_max_ms', '-')} ms, rtt max {s.get('rtt_max_ms', '-')} ms")
    game = f"; game {s['game_fps_med']:g} fps ({s['game_low_minutes']}/{s['game_minutes']} min low)" if s.get("game_minutes") else ""
    open_ = " (open)" if s.get("open") else ""
    return f"{t}Z {s['place']}{g} {body}{game} -> {s['verdict']}{'' if s['blame'] in ('none', 'unknown') else ', ' + s['blame']}{open_}"


def sessions(h, place=None, since=0, now=None, low_fps=55.0):
    """Every session after `since`: the recorded ones plus the WebRTC ones still open (built from their minutes), oldest first."""
    h.load()
    now = time.time() if now is None else now
    out = [r for r in h.rows if r.get("t") == "session" and (place is None or r.get("place") == place) and r.get("start", 0) >= since]
    done = {(r["place"], r.get("start")) for r in out if r.get("kind") == "webrtc"}
    by = {}
    for r in h.rows:
        if r.get("t") == "stream" and (place is None or r.get("place") == place) and r.get("min", 0) >= since:
            by.setdefault((r["place"], r.get("stream") or 0), []).append(r)
    for (p, stream), mins in by.items():
        if (p, stream or min(m["min"] for m in mins)) not in done:
            s = webrtc_session(p, stream, mins, low_fps)
            s["open"] = now - s["end"] < GONE_S
            out.append(s)
    return sorted(out, key=lambda r: r.get("start", 0))


def _shader_stats():
    mod = sys.modules.get("shader_stats")
    if mod is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("shader_stats", os.path.join(os.path.dirname(os.path.abspath(__file__)), "shader_stats.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sys.modules["shader_stats"] = mod
    return mod


def low_fps():
    try:
        return float(os.environ.get("PLACE_STREAM_LOW_FPS", "55"))
    except ValueError:
        return 55.0


LOG_TS = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?Z\s")
WS_CONNECT = re.compile(r"Client \(.*\) connected")                  # the same lines selkies-stalls.py reads (places/diag)
WS_DISCONNECT = re.compile(r"Client \S+ disconnected")
WS_STALL = re.compile(r"Backpressure TRIGGERED .*EffDesync:([0-9.]{1,12})f .*path (holding|delivered)")


def ws_log(places, name, since):
    """(last ts, [(ts, event, behind, path)]) from Selkies' own log after `since` (docker logs, both streams). Only fixed words and numbers."""
    rc, out = places.run(["sh", "-c", 'docker logs --timestamps --since "$1" "$2" 2>&1 | tail -n 50000', "sh", str(int(since)), f"{name}doc"], stdin=None,
                         timeout=30)
    ev, last = [], since
    for l in (out or "").splitlines() if rc == 0 else []:
        m = LOG_TS.match(l)
        if not m:
            continue
        try:
            t = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S"))
        except ValueError:
            continue
        if t < since:
            continue
        last = max(last, t)
        st = WS_STALL.search(l)
        if st:
            b = num(st.group(1))
            ev.append((t, "stall", min(b, 1e6) if b is not None else 0, st.group(2)))
        elif WS_CONNECT.search(l):
            ev.append((t, "connect", 0, ""))
        elif WS_DISCONNECT.search(l):
            ev.append((t, "disconnect", 0, ""))
    return last, ev


def tick(places, name):
    """Called by the gate's clock for each running place: the minutes finished since the last look go into the history once each, with the
    game the gate saw and its MangoHud frame rate; finished sessions (WebRTC: one stats file; WebSocket: connect..disconnect in Selkies' log)
    go in as one summary each. A stutter minute and a finished session are said in the clock's log."""
    if os.environ.get("PLACE_STREAM_STATS", "1") == "0":
        return []
    h = _shader_stats().history(places)
    seen = places.__dict__.setdefault("_stream_seen", {})
    recent = places.__dict__.setdefault("_stream_recent", {})
    samples = places.__dict__.setdefault("_stream_gamefps", {}).setdefault(name, [])
    now = int(places.now())
    gid = (getattr(places, "last_game_id", {}) or {}).get(name) or ""
    gid = gid if GAME_OK.fullmatch(gid) else ""
    fps = None
    if gid and hasattr(places, "fps"):
        try:
            fps = (places.fps(name, now - 120) or {}).get("now")    # MangoHud's last 60 s, the same reading as /place/diag
        except Exception:
            fps = None
    samples.append((now, gid, fps))
    del samples[:-30]
    if name not in seen:                               # after a gate restart: from the last minute already in the history
        h.load()
        seen[name] = max((r.get("start", 0) for r in h.rows if r.get("t") == "stream" and r.get("place") == name), default=0)
        recent[name] = [dict(r) for r in h.rows if r.get("t") == "stream" and r.get("place") == name][-KEEP:]
    with open(os.path.abspath(__file__)) as f:
        src = f.read()
    rc, out = places.docker("exec", "-u", places.user(name), f"{name}doc", "timeout", "20", "python3", "-c", src, "inside", str(int(seen[name])),
                            str(low_fps()), timeout=30)
    try:
        got = json.loads(out) if rc == 0 else {}
    except ValueError:
        got = {}
    mins = got.get("minutes") if isinstance(got, dict) and isinstance(got.get("minutes"), list) else []
    stream = got.get("stream") if isinstance(got, dict) and isinstance(got.get("stream"), int) else None
    events, limit = [], float(os.environ.get("PLACE_STREAM_STUTTER_S", "10"))
    if isinstance(got, dict) and "minutes" in got:      # the place answered: None = no stats file (the normal case, stats off)
        csv_seen = places.__dict__.setdefault("_stream_csv", {})
        if stream and csv_seen.get(name) != stream:
            events.append("stream: client WebRTC statistics are on in this place (SELKIES_ENABLE_WEBRTC_STATISTICS=true): they make the picture "
                          "hitch every second; switch them off after the diagnostic")
        csv_seen[name] = stream
    for m in sorted(filter(None, map(clean, mins[:240])), key=lambda m: m["min"]):
        if m["min"] <= seen[name]:
            continue
        seen[name] = m["min"]
        row = dict(m, t="stream", place=name, start=m["min"])
        if stream:
            row["stream"] = stream
        near = [x for x in samples if abs(x[0] - (m["min"] + 60)) <= 45]   # the tick closest to the minute's end: its game and fps
        if near:
            _, g, f = min(near, key=lambda x: abs(x[0] - (m["min"] + 60)))
            if g:
                row["game"] = g
            if isinstance(f, (int, float)):
                row["game_fps"] = f
        if h.add(row):
            recent[name] = (recent.get(name, []) + [row])[-KEEP:]
            if m.get("low_s", 0) >= limit or m.get("freezes") or m.get("lost"):
                events.append(f"stream stutter {time.strftime('%H:%M', time.gmtime(m['min']))}Z: {m.get('low_s', 0)} s under {low_fps():g} fps, "
                              f"fps min {m.get('fps_min', 0):g}, freezes {m.get('freezes', 0)}, lost {m.get('lost', 0)}")
    # WebRTC sessions that ended: an older stats file, or no minute for GONE_S
    for s in sessions(h, name, now=now, low_fps=low_fps()):
        if s.get("kind") == "webrtc" and "open" in s and ((stream and s["start"] != stream) or not s["open"]):
            s.pop("open")
            if h.add(s):
                events.append("stream session: " + line(s))
    # WebSocket: Selkies' own log (stalls; the page reports no frame rate on that transport)
    ws = places.__dict__.setdefault("_stream_ws", {})
    w = ws.get(name)
    since = w["log_ts"] if w else int((places.load().get(name) or {}).get("opened_at") or now - 600)
    last, ev = ws_log(places, name, since + 1 if w else since)
    w = ws.setdefault(name, {"log_ts": since, "open": None})
    w["log_ts"] = max(w["log_ts"], last)

    def close(o, end):
        o["end"] = end
        overlap = any(r for r in h.rows if r.get("t") == "stream" and r.get("place") == name and o["start"] - 60 <= r.get("min", 0) <= end)
        if not overlap:                                  # a log session that overlaps a stats file is that WebRTC session's page
            s = ws_session(name, o, low_fps())
            if h.add(s):
                events.append("stream session: " + line(s))

    for t, kind, behind, path in ev:
        o = w["open"]
        if kind == "connect":
            if o:
                close(o, t)
            w["open"] = {"start": t, "last": t, "stalls": [], "game": gid or None, "game_fps": []}
        elif kind == "disconnect":
            if o:
                close(o, t)
            w["open"] = None
        else:
            if o is None:
                o = w["open"] = {"start": t, "last": t, "stalls": [], "game": gid or None, "game_fps": [], "partial": True}
            o["stalls"].append((behind, path))
            o["last"] = t
    o = w["open"]
    if o is not None:
        o["last"] = max(o["last"], now)
        o["game"] = o.get("game") or gid or None
        if isinstance(fps, (int, float)):
            o["game_fps"].append(fps)
    return events


def status(places, name):
    """The stream's last minutes for the place's state: {"minutes": [...], "low_s", "fps_med", "last_session"} or None. Numbers only."""
    if os.environ.get("PLACE_STREAM_STATS", "1") == "0":
        return None
    rows = (places.__dict__.get("_stream_recent") or {}).get(name) or []
    rows = [r for r in rows if places.now() - r["min"] <= 15 * 60]          # the last quarter hour only: an old session is not "now"
    out = {}
    if rows:
        mins = [{k: v for k, v in r.items() if k not in ("t", "place", "start", "stream")} for r in rows]
        for m in mins:
            m["min_utc"] = time.strftime("%H:%M", time.gmtime(m["min"]))
        out = {"minutes": mins, "low_s": sum(m.get("low_s", 0) for m in mins), "fps_med": median([m["fps_med"] for m in mins]), "low_fps": low_fps()}
    if not rows and name in (places.__dict__.get("_stream_csv") or {}) and places.__dict__["_stream_csv"][name] is None:
        out["webrtc_fps"] = "not measured"             # no stats file: the client stats are off, as they should be (see the top of this file)
    h = places.__dict__.get("_place_history")
    o = ((places.__dict__.get("_stream_ws") or {}).get(name) or {}).get("open")
    if o:
        out["transport"] = "websocket"                  # a WebSocket page now: no frame rate there, Selkies' stalls only
        out["ws_stalls"] = len(o["stalls"])
    if h is not None:
        ss = [s for s in sessions(h, name, now=places.now(), low_fps=low_fps()) if places.now() - s.get("end", 0) <= 12 * 3600]
        if ss:
            out["last_session"] = {"line": line(ss[-1]), "verdict": ss[-1]["verdict"], "blame": ss[-1]["blame"]}
    return out or None


def _default_file():
    return os.environ.get("PLACE_HISTORY_FILE") or os.path.join(os.path.expanduser("~"), ".local", "state", "bridgeai-gate", "places-history.jsonl")


if __name__ == "__main__":
    if sys.argv[1:2] == ["inside"]:
        a = sys.argv[2:]
        since = int(a[0]) if a and a[0].isdigit() else 0
        lf = num(a[1]) if len(a) > 1 else None
        print(json.dumps(inside(since, lf if lf is not None else 55.0), separators=(",", ":")))
    elif sys.argv[1:2] == ["sessions"]:              # "how did the stream go tonight": the last sessions, one line each
        import argparse
        ap = argparse.ArgumentParser(prog="stream_stats.py sessions")
        ap.add_argument("--file", default=_default_file())
        ap.add_argument("--place")
        ap.add_argument("--hours", type=float, default=12)
        ap.add_argument("--json", action="store_true")
        a = ap.parse_args(sys.argv[2:])
        hist = _shader_stats().History(a.file)
        ss = sessions(hist, a.place, time.time() - a.hours * 3600, low_fps=low_fps())
        for s in ss:
            print(json.dumps(s) if a.json else line(s))
        if not ss:
            print(f"no stream session in the last {a.hours:g} h")
    elif sys.argv[1:2] == ["summary"] and len(sys.argv) > 2:      # a test aid: the minutes of one stats file
        with open(sys.argv[2], newline="", errors="replace") as f:
            r = list(csv.reader(f))
        for m in summarise(r[0], r[1:], 0, float("inf")):
            print(json.dumps(m))
    else:
        print("usage: stream_stats.py sessions [--hours 12] [--place P] [--json] | inside SINCE LOW_FPS | summary FILE.csv", file=sys.stderr)
        sys.exit(2)
