#!/usr/bin/env python3
"""status_push.py: one always-on machine's state for the operator's overview page, pushed to it once a minute. Standard library only.

  status_push.py snapshot   print the JSON it would send (a read-only look; nothing is sent)
  status_push.py push       build it and POST it to the overview's drop (push_url, Bearer token from token_file); rc 0 = taken

Why a push. The overview runs on the wake service's machine and must show the machine that keeps the people's data (and its own
services). That data machine never accepts a new connection for this: no listener, no new inbound firewall rule, no key that opens a
shell anywhere. It only sends, once a minute, a small JSON to one port of the overview that takes nothing else (OVERVIEW_DROP_LISTEN,
POST /drop/<label>, one token per label, at most 64 KB, checked field by field again on arrival and kept in memory only). The worst a
stolen token can do is put a wrong status on the operator's page.

What travels: names, states, times and counts. Never a token, a path, a person's text, an agenda label, a job's label or command, a
chat id, a log line or an error's text.
  - units: each configured systemd unit (system and this user's): load and active state, since when (StateChangeTimestamp), the last
    result and exit status, restarts; for a timer, its last and next trigger and its service's state and result. "last_error": the
    last time a run of that unit ended in anything but success (remembered here, in ~/.local/state/aibridge-status/last.json).
  - nfs (optional): whether the NFS server is active and how many exports and client addresses /var/lib/nfs/etab lists (counts only).
  - workers (optional, the machine that runs worker.py): per type and stack the last run (time, result word, exit code, seconds) and
    what waits to be pushed; per person's agenda the counts worker.py's agenda tick keeps (entries, paused, reminders still to send,
    retries, running), its next due time, the delivery state and a problem word; how many notices wait in the workdir's
    .worker-notices/ for the person's next wake (the "held" ones); and the job ledger's counts (/workdir/.trabajos/ledger.json:
    running, queued, cut and failed in the last 24 h). A file this user cannot read is reported as unreadable, never worked around.

Config (JSON): $STATUS_CONFIG, else ~/.config/aibridge-status/status.json. Keys: label (data|waker), push_url, token_file,
system_units, user_units (names; "*" patterns are matched against this user's unit files), nfs (bool), workers (bool; worker.py's own
config is then read from $WORKERS_CONFIG or ~/.config/aibridge-workers/workers.json, and worker.py must be next to this file).
"""
import fnmatch
import glob
import json
import os
import re
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
LABELS = ("data", "waker")
UNIT_RE = re.compile(r"[A-Za-z0-9@._:-]{1,100}\.(service|timer|socket|mount|path|target)")
WORD_RE = re.compile(r"[a-z][a-z0-9_-]{0,23}")
STACK_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
PROPS = ("Id", "LoadState", "ActiveState", "SubState", "Result", "StateChangeTimestamp", "ExecMainStatus", "NRestarts",
         "LastTriggerUSec", "NextElapseUSecRealtime")
MAX_OUT = 64_000
MAX_SCAN = 5000         # entries of one person's notices folder looked at, at most
DAY = 86400
STATE_DIR = os.path.expanduser("~/.local/state/aibridge-status")


def _safefs():
    """safefs.py, beside this file: a person's folders are listed and read without following a link below their workdir. Loaded only
    where a person's folder is read: a machine that runs no workers installs this file alone."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("safefs", os.path.join(HERE, "safefs.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def config_path():
    return os.environ.get("STATUS_CONFIG") or os.path.expanduser("~/.config/aibridge-status/status.json")


def load_config(path=None):
    with open(path or config_path()) as f:
        c = json.load(f)
    if not isinstance(c, dict) or c.get("label") not in LABELS:
        raise ValueError(f"label must be one of {', '.join(LABELS)}")
    for k in ("system_units", "user_units"):
        if not isinstance(c.get(k, []), list) or not all(isinstance(u, str) for u in c.get(k, [])):
            raise ValueError(f"{k} must be a list of unit names")
    return c


def run(argv, timeout=20):
    """(rc, stdout); (-1, "") when it cannot run. LC_ALL=C: fixed words, never a translated one."""
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=dict(os.environ, LC_ALL="C", SYSTEMD_PAGER=""))
        return r.returncode, r.stdout
    except (OSError, subprocess.SubprocessError):
        return -1, ""


def unix_t(v):
    """systemctl --timestamp=unix gives "@1764567600"; 0, "n/a" and anything else are None."""
    m = re.fullmatch(r"@(\d{9,11})", v or "")
    return int(m.group(1)) if m else None


def word(v):
    return v if isinstance(v, str) and WORD_RE.fullmatch(v) else None


def int_or_none(v, lo=-1, hi=10 ** 6):
    return int(v) if isinstance(v, str) and re.fullmatch(r"-?\d{1,7}", v) and lo <= int(v) <= hi else None


def expand_units(names, user, unit_dir=None):
    """Names as given, "*" patterns matched against the user's unit files; a timer brings its service with it."""
    out = []
    unit_dir = unit_dir or os.path.expanduser("~/.config/systemd/user")
    for n in names:
        found = [os.path.basename(p) for p in sorted(glob.glob(os.path.join(unit_dir, n)))] if user and "*" in n else [n]
        for u in found:
            if UNIT_RE.fullmatch(u) and u not in out:
                out.append(u)
    for u in list(out):
        if u.endswith(".timer") and u[:-6] + ".service" not in out:
            out.append(u[:-6] + ".service")
    return out


def show_units(units, user, runner=run):
    """{unit: {prop: value}} from ONE `systemctl show` (blocks separated by a blank line, in the order asked)."""
    if not units:
        return {}
    argv = ["systemctl"] + (["--user"] if user else []) + ["show", "--timestamp=unix", "-p", ",".join(PROPS), "--", *units]
    rc, out = runner(argv)
    res, cur = {}, {}
    for line in out.splitlines() + [""]:
        if not line.strip():
            if cur.get("Id") in units:
                res[cur["Id"]] = cur
            cur = {}
            continue
        k, _, v = line.partition("=")
        if k in PROPS:
            cur[k] = v.strip()
    return res


def unit_rows(units, props, scope, memory, now):
    """The rows for the payload; memory {scope/unit: last_error} is updated in place."""
    rows = []
    for u in units:
        p = props.get(u) or {}
        res = word(p.get("Result"))
        st = int_or_none(p.get("ExecMainStatus"), 0, 255)
        since = unix_t(p.get("StateChangeTimestamp"))
        key = f"{scope}/{u}"
        if u.endswith(".service") and res and res != "success" and since:
            le = memory.get(key)
            if not le or le.get("t") != since:
                memory[key] = {"t": since, "result": res, "status": st}
        row = {"name": u, "scope": scope, "load": word(p.get("LoadState")) or "unknown", "active": word(p.get("ActiveState")) or "unknown",
               "sub": word(p.get("SubState")), "since": since, "result": res, "status": st,
               "restarts": int_or_none(p.get("NRestarts"), 0), "last_error": memory.get(key)}
        if u.endswith(".timer"):
            row.update(last_trigger=unix_t(p.get("LastTriggerUSec")), next=unix_t(p.get("NextElapseUSecRealtime")))
        rows.append(row)
    return rows


def nfs_state(runner=run, etab="/var/lib/nfs/etab"):
    """{"active", "exports", "clients"}: counts only (the export paths and client addresses stay here)."""
    rc, out = runner(["systemctl", "show", "-p", "ActiveState", "--value", "nfs-server.service"])
    exports, clients = None, None
    try:
        with open(etab) as f:
            lines = [ln.split()[0:2] for ln in f.read(200_000).splitlines() if ln.strip() and not ln.startswith("#")]
        exports = len({ln[0] for ln in lines if ln})
        clients = len({ln[1].split("(")[0] for ln in lines if len(ln) > 1})
    except (OSError, IndexError):
        pass
    return {"active": out.strip() == "active" if rc == 0 else None, "exports": exports, "clients": clients}


def _json(path, limit=2_000_000):
    """The JSON of a regular file of at most `limit` bytes, else None. Some of these files sit in a person's workdir, which the bot can
    write: a link to a FIFO or a device (/dev/zero) must neither hang this push nor fill its memory, so the last part is never followed,
    the open never blocks, and only a regular file is read, `limit` + 1 bytes at most."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > limit:
            return None
        with os.fdopen(fd, "rb") as f:
            fd = None
            raw = f.read(limit + 1)
        return json.loads(raw) if len(raw) <= limit else None
    except (OSError, ValueError, RecursionError):
        return None
    finally:
        if fd is not None:
            os.close(fd)


def _num(v):
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 4e9 else None


def ledger_counts(lwd, now):
    """{running, queued, cut_24h, failed_24h} of the person's job ledger, or {"unreadable": True} (never worked around)."""
    zeros = {"running": 0, "queued": 0, "cut_24h": 0, "failed_24h": 0}
    try:
        with _safefs().folder(lwd, ".trabajos") as ledger:      # a linked folder is "unreadable", never another person's ledger
            if "ledger.json" not in os.listdir(ledger):
                return zeros
            d = _json(os.path.join(ledger, "ledger.json"))
    except FileNotFoundError:
        return zeros if os.path.isdir(lwd) else {"unreadable": True}
    except OSError:
        return {"unreadable": True}
    if not isinstance(d, dict) or not isinstance(d.get("entries"), list):
        return {"unreadable": True}
    es = [e for e in d["entries"] if isinstance(e, dict)]
    recent = lambda e: (_num(e.get("ended")) or 0) >= now - DAY
    return {"running": sum(1 for e in es if e.get("state") == "corriendo"), "queued": sum(1 for e in es if e.get("state") == "pendiente"),
            "cut_24h": sum(1 for e in es if e.get("state") == "cortado" and recent(e)),
            "failed_24h": sum(1 for e in es if e.get("state") == "fallo" and recent(e))}


def notices_waiting(lwd):
    """How many notices wait in <workdir>/.worker-notices/ (files at its top; sent/ and skipped/ are done), or None if unreadable."""
    try:
        n = 0
        with _safefs().folder(lwd, ".worker-notices") as d, os.scandir(d) as it:
            for i, e in enumerate(it):
                if i >= MAX_SCAN:              # a folder the bot filled: counted up to here, never a long walk every minute
                    break
                n += e.is_file(follow_symlinks=False) and not e.name.startswith(".")
        return n
    except FileNotFoundError:
        return 0
    except OSError:
        return None


def worker_state(now):
    """Last runs, agendas, notices and job ledgers from worker.py's own config and state folder (worker.py next to this file)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("worker", os.path.join(HERE, "worker.py"))
    w = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(w)
    cfg = w.load_config()
    sd = cfg["state_dir"]
    runs = []
    for t in cfg["types"]:
        for s in sorted(cfg["people"]):
            if t not in (cfg["people"][s].get("jobs") or {}) or not STACK_RE.fullmatch(s):
                continue
            base = os.path.join(sd, s, t)
            m = _json(os.path.join(base, "meta.json")) or {}
            lr = m.get("last_run") if isinstance(m.get("last_run"), dict) else {}
            waiting = sum(len(f) for _, _, f in os.walk(os.path.join(base, "outgoing")))
            runs.append({"type": t, "stack": s, "last_run": _num(lr.get("ts")), "result": word(lr.get("result")), "rc": _num(lr.get("rc")),
                         "secs": _num(lr.get("secs")), "waiting": waiting})
    agendas, jobs = [], []
    for s, pc in sorted(cfg["people"].items()):
        if "local_workdir" not in pc or not STACK_RE.fullmatch(s):
            continue
        lwd = pc["local_workdir"].rstrip("/")
        c = _json(os.path.join(sd, f"agenda-cache-{w.token(s)}.json")) or {}
        sendf = _json(os.path.join(sd, f"agenda-send-{w.token(s)}.json")) or {}
        prob = _json(os.path.join(sd, f"agenda-{s}.json")) or {}
        cnt = c.get("counts") if isinstance(c.get("counts"), dict) else {}
        agendas.append({"stack": s, **{k: _num(cnt.get(k)) for k in ("entries", "paused", "reminders", "retrying", "running")},
                        "next": _num(c.get("next")), "read": _num(c.get("read")),
                        "send": sendf.get("send") if sendf.get("send") in ("ok", "no_bot", "no_route") else None,
                        "problem": word(prob.get("problem")), "notices": notices_waiting(lwd)})
        jobs.append({"stack": s, **ledger_counts(lwd, now)})
    return {"runs": runs, "agenda": agendas, "jobs": jobs}


def uptime_s():
    try:
        with open("/proc/uptime") as f:
            return int(float(f.read().split()[0]))
    except (OSError, ValueError, IndexError):
        return None


def snapshot(cfg, now=None, runner=run, unit_dir=None):
    now = int(now or time.time())
    mem_path = os.path.join(STATE_DIR, "last.json")
    memory = _json(mem_path) or {}
    memory = {k: v for k, v in memory.items() if isinstance(v, dict) and (_num(v.get("t")) or 0) > now - 30 * DAY}
    units = []
    for scope, key in (("system", "system_units"), ("user", "user_units")):
        names = expand_units(cfg.get(key) or [], scope == "user", unit_dir)
        units += unit_rows(names, show_units(names, scope == "user", runner), scope, memory, now)
    try:
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        with open(mem_path + ".tmp", "w") as f:
            json.dump(memory, f)
        os.replace(mem_path + ".tmp", mem_path)
    except OSError:
        pass
    out = {"v": 1, "label": cfg["label"], "at": now, "up_s": uptime_s(), "units": units}
    if cfg.get("nfs"):
        out["nfs"] = nfs_state(runner)
    if cfg.get("workers"):
        try:
            out["workers"] = worker_state(now)
        except Exception as e:                     # the worker's config or state unreadable: said, never a crash of the push
            out["workers"] = {"error": type(e).__name__[:40]}
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def push(cfg, data):
    """(ok, word): POST to push_url with the token; no proxies, no redirects (the token never goes elsewhere)."""
    url = cfg.get("push_url") or ""
    if not re.fullmatch(r"https?://[A-Za-z0-9.-]{1,253}(:\d{1,5})?/drop/" + cfg["label"], url):
        return False, "bad_url"
    try:
        tok = open(os.path.expanduser(cfg.get("token_file") or "")).read().strip()
    except OSError:
        return False, "no_token"
    if not tok:
        return False, "no_token"
    body = json.dumps(data, separators=(",", ":")).encode()
    if len(body) > MAX_OUT:
        return False, "too_big"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json", "Authorization": "Bearer " + tok})
    try:
        with opener.open(req, timeout=8) as r:
            return r.status == 200, "ok" if r.status == 200 else "http"
    except urllib.error.HTTPError as e:
        e.close()
        return False, {401: "token", 413: "too_big", 400: "refused"}.get(e.code, "http")
    except Exception:
        return False, "unreachable"


def main(argv):
    if len(argv) != 1 or argv[0] not in ("snapshot", "push"):
        print(__doc__.split("\n\n")[0], file=sys.stderr)
        return 2
    try:
        cfg = load_config()
    except (OSError, ValueError) as e:
        print(f"status_push: config: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    data = snapshot(cfg)
    if argv[0] == "snapshot":
        print(json.dumps(data, indent=1))
        return 0
    ok, why = push(cfg, data)
    if not ok:
        print(f"status_push: push {why}", file=sys.stderr)      # a fixed word: never the URL's answer or the token
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
