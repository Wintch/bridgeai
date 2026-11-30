#!/usr/bin/env python3
"""shader_stats: Steam's shader pre-compile (Fossilize replay) and shader downloads per game in each desktop place, so the gate can say how long a
compile will take ("about 3 min"), explain a slow one and, later, prefer a host whose cache is warm.

Sources, inside a place (the place's home is /config; Steam runs as the place's user):
  logs/shader_log*.txt   "Starting replay of FOZ databases for AppID N", "Still replaying N (P%, x/T)." (one DB segment: T pipelines in it,
                         several segments per run; P is the run's overall progress), "Done with replay", "[ App ID N ] fossilize_replay
                         completed", "Destroyed compile job N." Timestamps are UTC.
  logs/content_log*.txt  "AppID N [Shader ]update changed : flags", "AppID N update started : download a/b, ..., stage e/f",
                         "Downloading K chunks for depot D", "AppID N state changed : Fully Installed,".
Steam's folder is the first real directory of .steam/debian-installation, .local/share/Steam, .steam/steam. The gate reads them from the host
through directory fds with O_NOFOLLOW (the person can plant links in their home), and only when that is refused does it run this same file
inside the place, as the person's user, and take its JSON. Either way only numbers and fixed words come out (an appid, counts, times): never a
path, a line of the log or a file's contents, and everything read is checked again (the person can write those files).

History: one JSON line per finished run or download in places-history.jsonl next to the gate's other logs (PLACE_HISTORY_FILE; the browser
stream's per-minute rows of stream_stats.py share it), keyed by place, appid and start; 30 days of a person's detail (PLACE_LOG_DAYS), then the rates and sizes move into shaders-profile.json with no place and no time.
Each run carries what explains it when the gate saw it live: the place's CPU limit and weight, how many places ran, the card's use, whether a game
was open (unknown when the run is found only afterwards in the log), the NVIDIA driver.

  shader_stats.py table [--file F] [--place P] [--runs]     per game: runs, cold/warm rates, durations, outliers (and each run with --runs)
  shader_stats.py estimate --app N [--place P] [--file F]   how long a replay of N would take here, and on what that is based
  shader_stats.py parse LOG...                              the runs and downloads in Steam log files (test aid; prints numbers only)
Stdlib only, Python 3.8+ (the in-place copy runs on the image's python3).
"""
import calendar
import json
import os
import re
import stat
import sys
import threading
import time

STEAM_DIRS = (".steam/debian-installation", ".local/share/Steam", ".steam/steam")
SHADER_LOG = re.compile(r"shader_log[\w.-]{0,40}\.txt")
CONTENT_LOG = re.compile(r"content_log[\w.-]{0,40}\.txt")
TAIL = int(os.environ.get("PLACE_SHADER_TAIL", str(8 * 2 ** 20)))      # bytes read from the end of each log
STALL_S = 900                                    # an open run with no line for this long and no live replay: shown as paused, not recorded
OUTLIER = 3.0                                    # a run slower than a third of its game's median (same cold/warm class, 3+ runs) is flagged

TS = re.compile(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\]\s?(.*)$")
START = re.compile(r"Starting replay of FOZ databases for AppID (\d{1,10})\b")
STILL = re.compile(r"Still replaying (\d{1,10}) \((\d{1,3})%, (\d{1,9})/(\d{1,9})\)")
DONE = re.compile(r"^Done with replay\b")
COMPLETED = re.compile(r"\[ ?App ID (\d{1,10}) ?\] fossilize_replay completed")
DESTROYED = re.compile(r"Destroyed compile job (\d{1,10})\b")
CL_STATE = re.compile(r"^AppID (\d{1,10}) (Shader )?(?:update|state) changed : ?(.*)$")
CL_STARTED = re.compile(r"^AppID (\d{1,10}) update started\b(.*)$")
CL_FINISHED = re.compile(r"^AppID (\d{1,10}) finished update \(BytesDownloaded=(\d{1,15}), BytesStaged=(\d{1,15})\)")
CL_CANCELED = re.compile(r"^AppID (\d{1,10}) update canceled\b")
CL_CHUNKS = re.compile(r"Downloading (\d{1,9}) chunks for depot (\d{1,10})\b")
ACTIVE = {"Running Update", "Update Running", "Update Started", "Downloading", "Staging", "Committing", "Preallocating", "Validating",
          "Reconfiguring", "Verifying"}


def ts_of(text):
    try:
        return calendar.timegm(time.strptime(text, "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return None


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if isinstance(t, (int, float)) else None


def median(v):
    v = sorted(x for x in v if isinstance(x, (int, float)))
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) / 2


def lines_of(texts):
    """(ts, message) of every timestamped line, oldest file first; partial, garbled and untimed lines (the DB paths) are skipped."""
    for text in texts:
        for line in text.splitlines():
            m = TS.match(line)
            if m:
                t = ts_of(m.group(1))
                if t is not None:
                    yield t, m.group(2).strip()


# ---- parsing
def scan_shader(texts):
    """Runs found in shader_log texts (oldest file first). Each: appid, start, last (last line seen), segs [[x, T]...], pct, done_at, outcome
    "completed" | "interrupted" | "open", partial (its start line was not in the logs)."""
    runs, live = [], {}

    def close(r, outcome, end):
        r["outcome"], r["end"] = outcome, end
        live.pop(r["appid"], None)

    for t, msg in lines_of(texts):
        m = START.search(msg)
        if m:
            a = m.group(1)
            if a in live:                                   # started again before its end: the earlier one was stopped
                close(live[a], "interrupted", live[a]["last"])
            r = {"appid": a, "start": t, "last": t, "segs": [], "pct": None, "done_at": None, "completed": False, "partial": False, "outcome": "open"}
            runs.append(r)
            live[a] = r
            continue
        m = STILL.search(msg)
        if m:
            a, pct, x, n = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4))
            if n <= 0 or x > n or pct > 100:
                continue
            r = live.get(a)
            if r is None:                                   # its start was rotated away or cut off by the tail read
                r = {"appid": a, "start": t, "last": t, "segs": [], "pct": None, "done_at": None, "completed": False, "partial": True, "outcome": "open"}
                runs.append(r)
                live[a] = r
            seg = r["segs"][-1] if r["segs"] else None
            if seg is None or seg[1] != n or x < seg[0]:
                r["segs"].append([x, n])
            else:
                seg[0] = max(seg[0], x)
            r["pct"], r["last"] = pct, t
            continue
        if DONE.search(msg):
            if live:
                r = max(live.values(), key=lambda v: v["last"])
                r["done_at"] = r["done_at"] or t
                r["last"] = t
            continue
        m = COMPLETED.search(msg)
        if m and m.group(1) in live:
            r = live[m.group(1)]
            r["completed"], r["done_at"], r["last"] = True, r["done_at"] or t, t
            continue
        m = DESTROYED.search(msg)
        if m and m.group(1) in live:
            r = live[m.group(1)]
            if r["completed"] or r["done_at"]:
                close(r, "completed", r["done_at"])
            else:
                close(r, "interrupted", t)
    for r in list(live.values()):
        if r["completed"] or r["done_at"]:
            close(r, "completed", r["done_at"])
        elif any(o["start"] > r["last"] for o in runs if o is not r):    # another replay began after its last line
            close(r, "interrupted", r["last"])
    return runs


def run_numbers(r):
    """pipelines (sum of the segments' totals), done so far, segments."""
    segs = r.get("segs") or []
    total = sum(n for _, n in segs)
    done = total if r.get("outcome") == "completed" else sum(n for _, n in segs[:-1]) + (segs[-1][0] if segs else 0)
    return total, done, len(segs)


def scan_content(texts):
    """Downloads found in content_log texts: appid, kind "shader" | "content", start, end, download/staged bytes, chunks, outcome."""
    out, live = [], {}

    def newest(appid=None):
        c = [v for (a, _), v in live.items() if appid is None or a == appid]
        return max(c, key=lambda v: (v["start"], v["seq"])) if c else None

    for t, msg in lines_of(texts):
        m = CL_STATE.match(msg)
        if m:
            a, kind = m.group(1), "shader" if m.group(2) else "content"
            flags = {f.strip() for f in m.group(3).split(",") if f.strip()}
            d = live.get((a, kind))
            if flags & ACTIVE:
                if d is None:
                    d = live[(a, kind)] = {"appid": a, "kind": kind, "start": t, "last": t, "dl_bytes": None, "staged_bytes": None, "chunks": 0,
                                           "outcome": "open", "seq": len(out)}
                    out.append(d)
                d["last"] = t
            elif d is not None:
                d["end"], d["last"] = t, t
                d["outcome"] = "completed" if (not flags or flags <= {"None", "Fully Installed"} or "Fully Installed" in flags) else "stopped"
                live.pop((a, kind))
            continue
        m = CL_STARTED.match(msg)
        if m:
            a, rest = m.group(1), m.group(2)
            d = newest(a)
            if d is None:
                d = live[(a, "content")] = {"appid": a, "kind": "content", "start": t, "last": t, "dl_bytes": None, "staged_bytes": None, "chunks": 0,
                                            "outcome": "open", "seq": len(out)}
                out.append(d)
            dl, st = re.search(r"download (\d{1,15})/(\d{1,15})", rest), re.search(r"stage (\d{1,15})/(\d{1,15})", rest)
            if dl:
                d["dl_bytes"] = max(d["dl_bytes"] or 0, int(dl.group(2)))
            if st:
                d["staged_bytes"] = max(d["staged_bytes"] or 0, int(st.group(2)))
            d["last"] = t
            continue
        m = CL_FINISHED.match(msg)
        if m:
            d = newest(m.group(1))
            if d is not None:
                d["dl_bytes"], d["staged_bytes"], d["last"] = int(m.group(2)), int(m.group(3)), t
            continue
        m = CL_CANCELED.match(msg)
        if m:
            d = newest(m.group(1))
            if d is not None:
                d["end"], d["last"], d["outcome"] = t, t, "stopped"
                live.pop((d["appid"], d["kind"]), None)
            continue
        m = CL_CHUNKS.search(msg)
        if m:
            d = newest()
            if d is not None:
                d["chunks"] += int(m.group(1))
                d["last"] = t
    for d in out:
        d.pop("seq", None)
    return out


# ---- reading the logs
def _read_tail(fd, size):
    os.lseek(fd, max(0, size - TAIL), 0)
    data = b""
    while len(data) < min(size, TAIL):
        chunk = os.read(fd, 1 << 20)
        if not chunk:
            break
        data += chunk
    text = data.decode("utf-8", "replace")
    return text.split("\n", 1)[1] if size > TAIL and "\n" in text else text    # the first line of a tail read is cut


def read_logs_host(home, prev_sig=None):
    """(sig, {"shader": [texts], "content": [texts]}) from Steam's logs under `home`, every step without following links (the home itself
    may be search-only, 0751: the steps are O_PATH, only `logs` is opened for listing); texts are None when sig == prev_sig (nothing
    changed). Raises PermissionError when a folder on the way is refused; (None, None) when there is no Steam."""
    try:
        base = os.open(home, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    except PermissionError:
        raise
    except OSError:
        return None, None
    denied = False
    try:
        for rel in STEAM_DIRS:
            cur, parts = os.dup(base), rel.split("/") + ["logs"]
            try:
                for i, part in enumerate(parts):
                    mode = os.O_RDONLY if i == len(parts) - 1 else os.O_PATH
                    nxt = os.open(part, mode | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=cur)
                    os.close(cur)
                    cur = nxt
                names = os.listdir(cur)
            except PermissionError:
                denied = True
                os.close(cur)
                continue
            except OSError:                              # missing, or a link (ELOOP / ENOTDIR): the next candidate
                os.close(cur)
                continue
            try:
                files = []
                for n in names:
                    kind = "shader" if SHADER_LOG.fullmatch(n) else "content" if CONTENT_LOG.fullmatch(n) else None
                    if not kind:
                        continue
                    try:
                        fd = os.open(n, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=cur)
                    except OSError:
                        continue
                    st = os.fstat(fd)
                    if stat.S_ISREG(st.st_mode):
                        files.append((st.st_mtime_ns, n, kind, st.st_size, fd))
                    else:
                        os.close(fd)
                files.sort()
                sig = "|".join(f"{n}:{size}:{mt}" for mt, n, _, size, _ in files)
                out = {"shader": [], "content": []}
                try:
                    if sig != prev_sig:
                        for _, n, kind, size, fd in files:
                            out[kind].append(_read_tail(fd, size))
                finally:
                    for f in files:
                        os.close(f[4])
                return sig, (None if sig == prev_sig else out)
            finally:
                os.close(cur)
    finally:
        os.close(base)
    if denied:
        raise PermissionError("steam logs")
    return None, None


def inside_scan(prev_sig):
    """Run inside the place (as its user): the scan of its own logs as JSON, or {"sig", "same": true} when nothing changed."""
    try:
        sig, texts = read_logs_host("/config", prev_sig)
    except OSError:
        return {"sig": None}
    if texts is None:
        return {"sig": sig, "same": sig is not None}
    return {"sig": sig, "runs": scan_shader(texts["shader"]), "downloads": scan_content(texts["content"])}


# ---- what comes back from a place is checked again: the person can write those files and, on the fallback, the JSON
def _int(v, lo=0, hi=10 ** 15):
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def clean_run(r):
    if not isinstance(r, dict) or not re.fullmatch(r"\d{1,10}", str(r.get("appid", ""))) or _int(r.get("start"), 0, 2 ** 33) is None:
        return None
    segs = [[s[0], s[1]] for s in (r.get("segs") or [])[:10000] if isinstance(s, list) and len(s) == 2 and _int(s[0], 0, 10 ** 9) is not None
            and _int(s[1], 1, 10 ** 9) is not None and s[0] <= s[1]]
    return {"appid": str(r["appid"]), "start": r["start"], "last": _int(r.get("last"), 0, 2 ** 33) or r["start"], "segs": segs,
            "pct": _int(r.get("pct"), 0, 100), "done_at": _int(r.get("done_at"), 0, 2 ** 33), "end": _int(r.get("end"), 0, 2 ** 33),
            "outcome": r.get("outcome") if r.get("outcome") in ("completed", "interrupted", "open") else "open", "partial": bool(r.get("partial"))}


def clean_download(d):
    if not isinstance(d, dict) or not re.fullmatch(r"\d{1,10}", str(d.get("appid", ""))) or _int(d.get("start"), 0, 2 ** 33) is None:
        return None
    return {"appid": str(d["appid"]), "kind": "shader" if d.get("kind") == "shader" else "content", "start": d["start"],
            "end": _int(d.get("end"), 0, 2 ** 33), "last": _int(d.get("last"), 0, 2 ** 33), "dl_bytes": _int(d.get("dl_bytes")),
            "staged_bytes": _int(d.get("staged_bytes")), "chunks": _int(d.get("chunks"), 0, 10 ** 9) or 0,
            "outcome": d.get("outcome") if d.get("outcome") in ("completed", "stopped", "open") else "open"}


def driver_version():
    try:
        with open("/proc/driver/nvidia/version") as f:
            m = re.search(r"Kernel Module(?:\s+for\s+\S+)?\s+(\d+(?:\.\d+){1,3})", f.read(4096))
        return m.group(1) if m else None
    except OSError:
        return None


# ---- the history and the estimates
class History:
    """The per-host JSONL (runs and downloads) plus the aggregate profile; append-only between the daily retention passes."""

    def __init__(self, path, now=None):
        self.path = path
        self.profile_path = os.path.join(os.path.dirname(path), "shaders-profile.json")
        self.now = now or time.time
        self.lock = threading.Lock()
        self.rows, self.keys, self.profile = [], set(), {}
        self._loaded = False

    @staticmethod
    def key(row):
        return (row.get("t"), row.get("place"), row.get("appid"), row.get("kind", ""), row.get("start"))

    def load(self):
        if self._loaded:
            return
        self._loaded = True
        try:
            with open(self.path, errors="replace") as f:
                for line in f:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict) and row.get("t") in ("run", "dl", "stream", "session"):
                        self.rows.append(row)
                        self.keys.add(self.key(row))
        except OSError:
            pass
        try:
            with open(self.profile_path) as f:
                v = json.load(f)
            self.profile = v if isinstance(v, dict) else {}
        except (OSError, ValueError):
            self.profile = {}

    def add(self, row):
        """Appends a row once (same place, app, kind and start = the same); True when it was new."""
        with self.lock:
            self.load()
            k = self.key(row)
            if k in self.keys:
                return False
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            with open(self.path, "a") as f:
                f.write(json.dumps(row, separators=(",", ":")) + "\n")
            self.rows.append(row)
            self.keys.add(k)
            return True

    def runs(self, appid=None, place=None, completed=True):
        self.load()
        return [r for r in self.rows if r.get("t") == "run" and (appid is None or r.get("appid") == appid) and (place is None or r.get("place") == place)
                and (not completed or r.get("outcome") == "completed")]

    def retention(self, days=None):
        """A person's detail for PLACE_LOG_DAYS (30) days; older runs leave only their rate, pipelines and cold/warm in shaders-profile.json
        (no place, no time), older downloads only their size."""
        days = int(os.environ.get("PLACE_LOG_DAYS", "30")) if days is None else days
        cutoff = self.now() - days * 86400
        with self.lock:
            self.load()
            old = [r for r in self.rows if (r.get("end") or r.get("start") or 0) < cutoff]
            if not old:
                return 0
            for r in old:                            # stream rows (stream_stats.py) just go
                if r.get("t") not in ("run", "dl"):
                    continue
                p = self.profile.setdefault(str(r.get("appid")), {})
                if r.get("t") == "run" and r.get("outcome") == "completed" and r.get("rate"):
                    p.setdefault(r.get("cache") or "warm", []).append(r["rate"])
                    p.setdefault("pipelines", []).append(r.get("pipelines"))
                elif r.get("t") == "dl" and r.get("kind") == "shader" and r.get("dl_bytes"):
                    p.setdefault("shader_dl_bytes", []).append(r["dl_bytes"])
                for k in list(p):
                    p[k] = [x for x in p[k] if isinstance(x, (int, float))][-50:]
            gone = {id(r) for r in old}
            keep = [r for r in self.rows if id(r) not in gone]
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                for r in keep:
                    f.write(json.dumps(r, separators=(",", ":")) + "\n")
            os.replace(tmp, self.path)
            with open(self.profile_path + ".tmp", "w") as f:
                json.dump(self.profile, f, separators=(",", ":"))
            os.replace(self.profile_path + ".tmp", self.profile_path)
            self.rows, self.keys = keep, {self.key(r) for r in keep}
            return len(old)

    # -- reading it
    def rates(self, appid=None, cache=None):
        v = [r["rate"] for r in self.runs(appid) if r.get("rate") and (cache is None or r.get("cache") == cache) and not r.get("partial")]
        for a, p in self.profile.items():
            if appid is None or a == appid:
                for c in ((cache,) if cache else ("cold", "warm")):
                    v += [x for x in p.get(c, []) if isinstance(x, (int, float))]
        return v

    def pipelines(self, appid):
        v = [r["pipelines"] for r in self.runs(appid) if r.get("pipelines")]
        return v + [x for x in (self.profile.get(appid) or {}).get("pipelines", []) if isinstance(x, (int, float))]

    def outlier(self, row):
        """True when a completed run is slower than a third of its game's median rate in the same cold/warm class (3 runs at least)."""
        if row.get("outcome") != "completed" or not row.get("rate"):
            return False
        same = self.rates(row.get("appid"), row.get("cache") or "warm")
        med = median(same) if len(same) >= 3 else None
        return bool(med and row["rate"] < med / OUTLIER)

    def cache_guess(self, place, appid, before=None):
        """cold: no finished replay of this game in this place before; warm otherwise. A guess: a shared host cache can make a first run warm."""
        return "warm" if any(r for r in self.runs(appid, place) if before is None or r.get("start", 0) < before) else "cold"

    def estimate(self, appid, place=None, done=0, pct=None, elapsed=None):
        """{eta_s, basis, confidence, total, rate, note} for a replay of `appid` that has `done` pipelines done (0: about to start).
        The pipelines left come from the run's own percentage (from 5 %) or the game's past runs; the speed from this game's past runs here
        (same cold/warm class first), else the host's median over all games, else this run's own pace; past 25 % this run's own pace wins."""
        cache = self.cache_guess(place, appid) if place else "warm"
        total = None
        if pct is not None and pct >= 5 and done > 0:
            total = round(done * 100 / pct)
        else:
            m = median(self.pipelines(appid))
            total = round(m) if m else None
        rate, basis, conf, note = None, "none", "none", None
        for v, b, c in ((self.rates(appid, cache), "history", "high"), (self.rates(appid), "history", "medium"),
                        (self.rates(None, cache), "host-median", "low"), (self.rates(None), "host-median", "low")):
            if v:
                rate, basis, conf = median(v), b, c
                if b == "history" and len(v) < 2:
                    conf = "medium" if c == "high" else "low"
                break
        own = done / elapsed if elapsed and elapsed >= 30 and done > 0 else None
        slow = bool(own and rate and own < rate / OUTLIER)
        if own and (rate is None or (pct is not None and pct >= 25)):
            rate, basis, conf = own, "this-run", "medium" if pct and pct >= 25 else "low"
        if basis != "history":
            note = "no history for this game on this host"
        eta = None
        if total is not None and rate:
            eta = max(0, round((total - done) / rate))
        elif pct and pct >= 5 and elapsed:
            eta, basis, conf = round(elapsed * (100 - pct) / pct), "this-run", "low"
        out = {"eta_s": eta, "basis": basis if eta is not None else "none", "confidence": conf if eta is not None else "none",
               "cache": cache, "total": total, "rate": round(rate, 1) if rate else None}
        if slow:
            out["slow"] = True
        if note:
            out["note"] = note
        return out


# ---- the watcher the gate's clock drives (one per Places object)
class Watch:
    def __init__(self, history):
        self.h = history
        self.lock = threading.Lock()
        self.cache = {}           # place -> (sig, runs, downloads)
        self.ctx = {}             # (place, appid, start) -> context seen live
        self.current = {}         # place -> status dict, or None
        self.driver = None
        self._retention_ts = 0

    def read(self, place, home, inside=None):
        """The place's raw runs and downloads, parsed again only when a log changed. `inside(prev_sig)` is the fallback (the JSON of
        inside_scan) for when the host cannot enter the folders."""
        sig0, runs0, dls0 = self.cache.get(place, (None, [], []))
        try:
            sig, texts = read_logs_host(home, sig0)
            if texts is not None:
                runs, dls = scan_shader(texts["shader"]), scan_content(texts["content"])
            elif sig is None:
                runs, dls = [], []
            else:
                runs, dls = runs0, dls0
        except PermissionError:
            got = inside(sig0) if inside else None
            if not isinstance(got, dict):
                return runs0, dls0
            sig = got.get("sig") if isinstance(got.get("sig"), str) else None
            if got.get("same") and sig == sig0:
                runs, dls = runs0, dls0
            else:
                runs = [r for r in map(clean_run, got["runs"][:5000]) if r] if isinstance(got.get("runs"), list) else []
                dls = [d for d in map(clean_download, got["downloads"][:5000]) if d] if isinstance(got.get("downloads"), list) else []
        self.cache[place] = (sig, runs, dls)
        return runs, dls

    def observe(self, place, home, now, live=None, ctx=None, inside=None, game=None):
        """One look at a place: records the runs and downloads that ended (once each), keeps the live context of the run in progress and
        sets the place's status. `live`: the appid Steam is replaying now ("" when none, None when unknown). Returns short log words."""
        with self.lock:
            runs, dls = self.read(place, home, inside)
            events = []
            if self.driver is None:
                self.driver = (ctx or {}).get("driver") or driver_version() or ""
            for d in dls:
                if d["outcome"] == "open":
                    continue
                row = {"t": "dl", "place": place, "appid": d["appid"], "kind": d["kind"], "start": d["start"], "end": d.get("end"),
                       "dur": (d["end"] - d["start"]) if d.get("end") else None, "dl_bytes": d["dl_bytes"], "staged_bytes": d["staged_bytes"],
                       "chunks": d["chunks"], "outcome": d["outcome"]}
                if self.h.add(row) and d["kind"] == "shader":
                    events.append(f"shader download {d['appid']} {d['outcome']}")
            status = None
            for r in runs:
                outcome = r["outcome"]
                if outcome == "open":
                    is_live = live == r["appid"] if live is not None else None
                    if is_live is False and now - r["last"] > 300:
                        outcome = "interrupted"         # Steam replays nothing now and this one never finished
                    else:
                        if r is runs[-1] or is_live:
                            status = self._status(place, r, now, is_live, ctx, game)
                        continue
                if r["partial"]:
                    continue
                total, _, segs = run_numbers(r)
                end = r.get("end") or r["last"]
                dur = max(1, end - r["start"])
                key = (place, r["appid"], r["start"])
                c = self.ctx.pop(key, None)
                prev_dl = [d for d in self.h.rows if d.get("t") == "dl" and d.get("place") == place and d.get("appid") == r["appid"]
                           and d.get("kind") == "shader" and d.get("outcome") == "completed" and (d.get("end") or 0) <= r["start"]]
                last_run = max((x.get("end") or 0 for x in self.h.runs(r["appid"], place) if x.get("start", 0) < r["start"]), default=0)
                row = {"t": "run", "place": place, "appid": r["appid"], "start": r["start"], "end": end, "start_utc": iso(r["start"]),
                       "dur": dur, "pipelines": total, "segments": segs, "rate": round(total / dur, 1) if outcome == "completed" and total else None,
                       "cache": self.h.cache_guess(place, r["appid"], r["start"]), "outcome": outcome,
                       "after_download": any((d.get("end") or 0) >= last_run for d in prev_dl),
                       "ctx": dict(c or {}, observed=bool(c), driver=self.driver or None)}
                if c is None:
                    row["ctx"]["game_open"] = "unknown"
                if self.h.add(row):
                    flag = " outlier" if self.h.outlier(row) else ""
                    events.append(f"shaders {r['appid']} {outcome} {total} in {dur}s{flag}")
            self.current[place] = status
            if now - self._retention_ts >= 86400:
                self._retention_ts = now
                try:
                    self.h.retention()
                except OSError:
                    pass
            return events

    def _status(self, place, r, now, is_live, ctx, game):
        total, done, segs = run_numbers(r)
        elapsed = None if r["partial"] else max(0, now - r["start"])
        est = self.h.estimate(r["appid"], place, done, r.get("pct"), elapsed)
        paused = is_live is not True and now - r["last"] > STALL_S
        out = {"app": r["appid"], "pct": r.get("pct"), "done": done, "segments": segs, "elapsed_s": elapsed, "since_utc": iso(r["start"]),
               "eta_s": None if paused else est["eta_s"], "basis": "none" if paused else est["basis"], "confidence": est["confidence"],
               "cache": est["cache"], "pipelines_est": est["total"]}
        for k in ("slow", "note"):
            if est.get(k):
                out[k] = est[k]
        if paused:
            out["paused"] = True
        if game:
            out["game"] = game
        if ctx is not None and not r["partial"]:                 # what was around while it ran: kept for the record when it ends
            key = (place, r["appid"], r["start"])
            c = self.ctx.setdefault(key, {"samples": 0, "game_open": "no"})
            c["samples"] += 1
            for k in ("cpu_limit", "cpu_shares"):
                if ctx.get(k) is not None:
                    c[k + "_min"] = min(c.get(k + "_min", ctx[k]), ctx[k])
                    c[k + "_max"] = max(c.get(k + "_max", ctx[k]), ctx[k])
            for k in ("places_running", "gpu_pct", "vram_used_mb"):
                if isinstance(ctx.get(k), (int, float)):
                    c[k + "_max"] = max(c.get(k + "_max", ctx[k]), ctx[k])
            if ctx.get("game_open"):
                c["game_open"] = "yes"
        return out

    def status(self, place):
        return self.current.get(place)


# ---- the gate's side: a few lines in place_control.py call these two
def history(places):
    """The host's one history file (shaders here, the stream's minutes in stream_stats.py), one object per Places."""
    h = places.__dict__.get("_place_history")
    if h is None:
        path = os.environ.get("PLACE_HISTORY_FILE") or os.path.join(os.path.dirname(places.state_path), "places-history.jsonl")
        h = places.__dict__.setdefault("_place_history", History(path, places.now))
    return h


def _watch(places):
    w = places.__dict__.get("_shader_watch")
    if w is None:
        w = places.__dict__.setdefault("_shader_watch", Watch(history(places)))
    return w


def tick(places, name):
    """Called by the gate's clock for each running place (after watch_prep). Returns short log words for the runs that ended."""
    if os.environ.get("PLACE_SHADER_STATS", "1") == "0":
        return []
    st = places.load().get(name, {}) or {}
    prep = st.get("prep")
    live = str(prep.get("appid")) if isinstance(prep, dict) and prep.get("appid") else ""     # watch_prep's answer this tick ("" none)
    load = getattr(places, "last_load", None) or {}
    ctx = {"places_running": load.get("places_running"), "gpu_pct": load.get("gpu_pct"), "vram_used_mb": load.get("vram_used_mb"),
           "game_open": bool((getattr(places, "last_game", {}) or {}).get(name)), "driver": (getattr(places, "_profile", None) or {}).get("driver")}
    w = _watch(places)
    if w.current.get(name):                         # a replay is running: its CPU limit and weight now (one inspect a tick, only then)
        rc, out = places.docker("inspect", "-f", "{{.HostConfig.NanoCpus}} {{.HostConfig.CpuShares}}", places_container(name), timeout=10)
        p = out.split() if rc == 0 else []
        if len(p) == 2 and p[0].isdigit() and p[1].isdigit():
            ctx["cpu_limit"] = round(int(p[0]) / 1e9, 2) if int(p[0]) else None
            ctx["cpu_shares"] = int(p[1]) or None

    def inside(prev_sig):
        with open(os.path.abspath(__file__)) as f:
            src = f.read()
        rc, out = places.docker("exec", "-u", places.user(name), places_container(name), "timeout", "20", "python3", "-c", src, "inside", prev_sig or "",
                                timeout=30)
        try:
            return json.loads(out) if rc == 0 else None
        except ValueError:
            return None

    game = prep.get("name") if isinstance(prep, dict) and prep.get("name") else None
    return w.observe(name, places.home_path(name), int(places.now()), live, ctx, inside, game)


def places_container(name):
    return f"{name}doc"                              # place_control.container(): kept here so this module needs nothing from it


def status(places, name):
    """{"app", "pct", "eta_s", "basis", ...} while Steam prepares a game's shaders in the place, else None. Numbers and fixed words only."""
    if os.environ.get("PLACE_SHADER_STATS", "1") == "0":
        return None
    w = places.__dict__.get("_shader_watch")
    return w.status(name) if w else None


# ---- command line
def _default_file():
    return os.environ.get("PLACE_HISTORY_FILE") or os.path.join(os.path.expanduser("~"), ".local", "state", "bridgeai-gate", "places-history.jsonl")


def table(h, place=None, runs=False):
    lines, by = [], {}
    for r in h.runs(None, place, completed=False):
        by.setdefault(r["appid"], []).append(r)
    lines.append(f"{'app':>10} {'runs':>4} {'done':>4} {'cold/s':>8} {'warm/s':>8} {'med s':>6} {'pipelines':>10} {'outl':>4}  last (UTC)")
    for a, rs in sorted(by.items(), key=lambda kv: -max(r.get("start", 0) for r in kv[1])):
        ok = [r for r in rs if r.get("outcome") == "completed"]
        cold, warm = median([r["rate"] for r in ok if r.get("cache") == "cold" and r.get("rate")]), median([r["rate"] for r in ok if r.get("cache") == "warm" and r.get("rate")])
        f = lambda v: f"{v:.0f}" if v else "-"
        lines.append(f"{a:>10} {len(rs):>4} {len(ok):>4} {f(cold):>8} {f(warm):>8} {f(median([r.get('dur') for r in ok])):>6} "
                     f"{f(median([r.get('pipelines') for r in ok])):>10} {sum(1 for r in ok if h.outlier(r)):>4}  {iso(max(r['start'] for r in rs))}")
        if runs:
            for r in sorted(rs, key=lambda r: r.get("start", 0)):
                c = r.get("ctx") or {}
                extra = " ".join(f"{k}={c[k]}" for k in ("cpu_limit_min", "places_running_max", "gpu_pct_max", "game_open", "driver") if c.get(k) not in (None, ""))
                lines.append(f"{'':>10}   {r.get('start_utc')} {r.get('place')} {r.get('outcome')} {r.get('pipelines')} in {r.get('dur')}s "
                             f"{r.get('rate') or '-'}/s {r.get('cache')}{' after-download' if r.get('after_download') else ''}"
                             f"{' OUTLIER' if h.outlier(r) else ''} {extra}".rstrip())
    return "\n".join(lines)


def main(argv):
    if argv[:1] == ["inside"]:                     # inside a place (the fallback): numbers only on stdout
        print(json.dumps(inside_scan(argv[1] if len(argv) > 1 and argv[1] else None), separators=(",", ":")))
        return 0
    import argparse
    ap = argparse.ArgumentParser(description="Steam shader pre-compile history of the desktop places")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("table")
    t.add_argument("--file", default=_default_file())
    t.add_argument("--place")
    t.add_argument("--runs", action="store_true")
    e = sub.add_parser("estimate")
    e.add_argument("--app", required=True)
    e.add_argument("--place")
    e.add_argument("--file", default=_default_file())
    p = sub.add_parser("parse")
    p.add_argument("logs", nargs="+")
    a = ap.parse_args(argv)
    if a.cmd == "table":
        print(table(History(a.file), a.place, a.runs))
    elif a.cmd == "estimate":
        print(json.dumps(History(a.file).estimate(a.app, a.place)))
    else:
        texts = {"shader": [], "content": []}
        for f in sorted(a.logs, key=os.path.getmtime):
            kind = "content" if "content_log" in os.path.basename(f) else "shader"
            with open(f, errors="replace") as fh:
                texts[kind].append(fh.read())
        for r in scan_shader(texts["shader"]):
            total, done, segs = run_numbers(r)
            end = r.get("end") or r["last"]
            print(f"run {r['appid']} {iso(r['start'])} {r['outcome']}{' partial' if r['partial'] else ''} pipelines={total} done={done} "
                  f"segments={segs} dur={end - r['start']}s")
        for d in scan_content(texts["content"]):
            print(f"download {d['appid']} {d['kind']} {iso(d['start'])} {d['outcome']} bytes={d['dl_bytes']} staged={d['staged_bytes']} chunks={d['chunks']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
