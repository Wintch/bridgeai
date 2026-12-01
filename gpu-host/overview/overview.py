#!/usr/bin/env python3
"""overview.py: the operator's one page on the LAN: every machine, every desktop place, every game server. Stdlib only, read-only.

Runs on the always-on machine (the wake service's VM), bound to its LAN address only (never forwarded by the router). Each request asks:
  - the wake service's /estado: which machines are awake or asleep, when each last woke (why, how long it took), the wake requests made
    while it slept (motivos), the last Wake-on-LAN and the next alarm a machine set for itself (it never wakes anything);
  - the power budget on this same machine (aibridge/ops/power, OVERVIEW_POWER_URL, default http://127.0.0.1:8795/power, "" = off): the
    estimated watts of each machine and the total against the budget; skipped quietly when it does not answer;
  - the GPU gate with its read-only view token (file OVERVIEW_GATE_VIEW_TOKEN_FILE, 0600: GATE_VIEW_TOKEN on the gate) when there is one,
    else with the host token (file OVERVIEW_GATE_TOKEN_FILE, 0600), all skipped when that machine is asleep: /host/overview (the
    machine's load and every place: state, watchers, game, countdown, CPU, memory, VRAM, the image it runs and whether a newer build of it
    waits for a recreate, from the gate's last tick), /host/maintenance,
    /host/thermal (the gate's heat log, a row a minute while the machine is up and none while it sleeps: its newest gap is the last wake,
    so the page knows when the machine woke without asking it anything new; read at most once a minute) and /state (the card's power
    limit, free VRAM, services and leases, blocked, self-check: the view token reads it, the host token does not, so a refusal is
    remembered and /state is asked again only every 10 min), and /host/inventory (every container of the machine: the gate's services with
    their state stopped/starting/ready/busy/stopping/evicted, the places closed/open/in use/frozen with account (from a label) and type, the others; each
    with its image and build; and the model files on disk by name and size, marked in VRAM now / on disk / loaded per request: all from
    the gate's own background read, never a probe of the request). The view token reads only those five: the page can drop the host token.
    The last inventory read is kept in memory and shown, with its age, while the machine sleeps. A start is matched with the wake requests
    and the last WOL to say why the machine started, or that nobody asked for it;
  - the bots' waker (aibridge/ops/wake/waker.py, "overview" in its stacks.json) at OVERVIEW_STACKS_URL (http://<bots host>:<port>/__wake/all):
    every Hermes stack's state (asleep, awake, starting...), idle time, a turn running, the person's last turn, the next cron wake and the
    short image id with its build (rev, when it was built, since when the stack runs it, against the newest deployed one: a build older
    than BUILD_OLD_S or behind the newest is marked), from the waker's last tick; and the "Modelos" block: per bot the model level
    ops/degraded_level.py predicts (N0 normal .. N4 sin modelo, absolute tiers), since when, the model expected to answer, why, and what
    it would be if NVIDIA fell (operator only: nobody else is told anything). Skipped while OVERVIEW_STACKS_MACHINE sleeps (never woken
    to look). Only the client address the waker allows gets an answer;
  - each game server in OVERVIEW_GAME_SERVERS ("name=host:port,..."), Quake III protocol (getstatus): map, players, score, ping (ping 0 is
    one of the server's own bots: counted apart, never as a person).
NOC (phase 1), none of it ever asks a machine anything:
  - Zabbix (OVERVIEW_ZABBIX_URL, its JSON-RPC address, https only unless OVERVIEW_ZABBIX_ALLOW_HTTP=1): read by a background loop every
    OVERVIEW_ZABBIX_EVERY_S (60 s) and cached, so page views never add API calls. Only the hosts of the host groups named in
    OVERVIEW_ZABBIX_GROUPS (comma-separated exact names; "name/*" adds the groups under "name/", no other wildcard) are asked for: agent availability, CPU, memory, disk /, uptime, the
    GPU items whose keys start with OVERVIEW_ZABBIX_GPU_KEYS, and open problems with their severity. The token is a systemd credential
    (OVERVIEW_ZABBIX_TOKEN_FILE, %d/zabbix.token), sent only as "Authorization: Bearer" (Zabbix 7), never in a URL, a log, the page or an
    error; a redirect is refused (the token never follows it). No token: the module is off and the page says "Zabbix: sin token". A Zabbix
    that does not answer keeps the last data with its age and never slows the page;
  - /mapa/state.json for nodomapo (its live layer: {updatedAt, nodes: {id: up|down|warn}, links, sources, src, age}), from the wake
    service and the Zabbix cache only, mapped to nodomapo's node ids by OVERVIEW_MAPA_MAP (a JSON file on this machine's disk, never in the
    repo). Precedence: the wake service (asleep: the node is left out, grey, src "dormida (despertador)"), then Zabbix availability, then
    Zabbix problems (warn/down by severity);
  - /mapa/: a pinned nodomapo build and the real preset.json served from OVERVIEW_MAPA_DIR: files under that directory only (no "..", no
    hidden files, no symlink out of it), html/js/css/json/svg/png only, no directory listing, GET only.
Permanente and Tareas: the always-on machines push their own state (aibridge/workers/status_push.py, once a minute) to a second listener
of this page, OVERVIEW_DROP_LISTEN ("" = off): POST /drop/waker and /drop/data only, each with its own token (credentials
drop-waker.token, drop-data.token), at most 64 KB, every field checked again here and kept in memory only (names, fixed words, times
and counts: systemd units with their state, since when, last error, timers' last and next run; NFS counts; per worker type and bot the
last run and its result; per bot the agenda's counts, the notices held for the person's next wake and the job ledger's counts). This
page never connects to those machines. A push older than 3 min is shown as such.
A machine named in OVERVIEW_STACKS_MACHINE or OVERVIEW_GATE_MACHINE that the wake service does not list (or a wake service that does not
answer) is in an unknown state: its service is not asked either. The wake service, the power budget and the game servers are asked at the
same time, then the waker and the gate at the same time, each with a short timeout, so a page never takes more than about 4 s even with
everything down.
The build/image text of each bot and place has its own colour (build_look, place_build_look; the rules of after_batch.judge_builds):
green the newest build, yellow behind it, red built more than BUILD_OLD_S ago (red wins), blue a canary, grey no data; a legend under
the bots' and the desktops' headings. Only that text is coloured, and the text next to it says the same (age, atrasado, canario).
Each machine and bot card's colour says its state (asleep, on its way, awake, working, held, look now), with the same word next to its
name and a legend under each heading. The page refreshes itself every 15 s; /overview.json gives the same data. Place and stack names and numbers only: never chat content, names of
people's chats, files, windows or URLs.
"""
import datetime, hmac, html, json, math, os, re, socket, ssl, stat, threading, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LISTEN = os.environ.get("OVERVIEW_LISTEN", "127.0.0.1:8097")
WAKE = os.environ.get("OVERVIEW_WAKE_URL", "http://127.0.0.1:8090/estado")
GATE = os.environ.get("OVERVIEW_GATE_URL", "")                     # e.g. http://<gpu host>:8700
GATE_MACHINE = os.environ.get("OVERVIEW_GATE_MACHINE", "")         # its name in the wake service, to skip it while asleep
TOKEN_FILE = os.environ.get("OVERVIEW_GATE_TOKEN_FILE", "")             # the gate's host token (games, power too): the fallback
VIEW_TOKEN_FILE = os.environ.get("OVERVIEW_GATE_VIEW_TOKEN_FILE", "")   # the gate's view token (reads only): preferred
STACKS = os.environ.get("OVERVIEW_STACKS_URL", "")                 # e.g. http://<bots host>:8662/__wake/all
STACKS_MACHINE = os.environ.get("OVERVIEW_STACKS_MACHINE", "")     # the bots host's name in the wake service, to skip it while asleep
SERVERS = [s.split("=", 1) for s in os.environ.get("OVERVIEW_GAME_SERVERS", "").split(",") if "=" in s]
POWER = os.environ.get("OVERVIEW_POWER_URL", "http://127.0.0.1:8795/power")   # the power budget on this machine; "" = not asked
WAKE_S, ASK_S, GAME_S, POWER_S = 1.5, 2.0, 1.5, 1.0   # seconds: the wake service, then the waker and the gate (together), the game servers
                                                      # (all along), the power budget (along with the wake service)
START_REQ_S = 900       # a wake request up to 15 min before a start is that start's reason (a wake may wait in the power budget's queue)
STATE_RETRY_S = 600     # the gate refused the host token on /state: asked again only after this
THERMAL_TTL_S = 55      # the gate's heat log gains a row a minute: read at most once a minute
THERMAL_MIN = 120       # minutes of the heat log asked for (the gate hands out its last 120 rows)
NO_REQUEST = "alarma propia o a mano"   # the wake service's reason for a wake nobody asked for


def env_int(name, default, lo):
    try:
        return max(lo, int(os.environ.get(name, default)))
    except ValueError:
        return default


ZBX_URL = os.environ.get("OVERVIEW_ZABBIX_URL", "")                 # e.g. https://<zabbix>/api_jsonrpc.php ("" = off)
ZBX_TOKEN_FILE = os.environ.get("OVERVIEW_ZABBIX_TOKEN_FILE", "")   # %d/zabbix.token (systemd credential)
ZBX_GROUPS = [g.strip() for g in os.environ.get("OVERVIEW_ZABBIX_GROUPS", "").split(",") if g.strip()]
ZBX_GPU_KEYS = [k.strip() for k in os.environ.get("OVERVIEW_ZABBIX_GPU_KEYS", "nvml.device.utilization,nvml.device.temperature,"
                                                  "nvml.device.power.usage").split(",") if k.strip()]
ZBX_ALLOW_HTTP = os.environ.get("OVERVIEW_ZABBIX_ALLOW_HTTP", "") == "1"   # plain http sends the token in clear: off unless said so
ZBX_EVERY_S = env_int("OVERVIEW_ZABBIX_EVERY_S", 60, 30)            # one read of Zabbix per this, whatever the page views
ZBX_WARN_SEV = env_int("OVERVIEW_ZABBIX_WARN_SEV", 2, 0)            # an open problem of this severity or more: the node is warn
ZBX_DOWN_SEV = env_int("OVERVIEW_ZABBIX_DOWN_SEV", 5, 0)            # ... of this severity or more: down (5 = disaster)
ZBX_S = 4.0             # seconds per API call (they run in the background loop: the page never waits for them)
ZBX_STALE_S = 600       # the last good Zabbix read older than this is not trusted (state.json leaves it out, the page says so)
ZBX_VALUE_OLD_S = 600   # an item value older than this is old (a sleeping or dead agent's last value): shown with its age, never as now
ZBX_GROUPS_TTL_S = 600  # the host group names are resolved again after this
ZBX_MAX = 1_000_000     # bytes read from one API answer at most (parsed it is ~5x that; up to 4 answers at once under MemoryMax=96M)
ZBX_CALL_S = 10         # seconds one API call may take in all (a server that drips its answer never holds the loop)
ZBX_BASE_KEYS = {"system.cpu.util": "cpu", "vm.memory.utilization": "mem", "vfs.fs.size[/,pused]": "disk", "system.uptime": "uptime",
                 "agent.ping": "ping", "zabbix[host,active_agent,available]": "active", "zabbix[host,agent,available]": "passive"}
MAPA_DIR = os.environ.get("OVERVIEW_MAPA_DIR", "")                  # the pinned nodomapo build + the real preset.json ("" = no /mapa/)
MAPA_MAP = os.environ.get("OVERVIEW_MAPA_MAP", "")                  # node id -> {machine, on, zabbix, power} (JSON, local disk only)
MAPA_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
              ".json": "application/json", ".svg": "image/svg+xml", ".png": "image/png"}
MAPA_MAX = 8_000_000    # bytes of one static file at most (MemoryMax=96M)
WAKE_TTL_S = 10         # /mapa/state.json reads the wake service at most this often (nodomapo polls every few seconds)


def fetch(url, token=None, timeout=ASK_S):
    """(HTTP status, parsed JSON); (None, None) when nothing answers in time."""
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        e.close()
        return e.code, None
    except Exception:
        return None, None


def get_json(url, token=None, timeout=ASK_S):
    return fetch(url, token, timeout)[1]


def q3_status(addr, timeout=GAME_S):
    """{map, name, max, players: [{name, score, ping, bot}], humans, bots} from a Quake III server's getstatus, or None when it does not
    answer. A player with ping 0 is one of the server's own bots (bot True): listed, but counted apart from the people (humans).
    The socket is connected to the server: only its answer is read (the kernel drops a datagram from any other address) and a closed port
    fails at once (the ICMP error comes back on recv) instead of waiting the whole timeout."""
    host, _, port = addr.rpartition(":")
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(timeout)
    try:
        s.connect((host, int(port)))
        s.send(b"\xff\xff\xff\xffgetstatus\n")
        lines = s.recv(65535).decode("latin-1").split("\n")
    except (OSError, ValueError):
        return None
    finally:
        s.close()
    if len(lines) < 2 or "statusResponse" not in lines[0]:
        return None
    kv = lines[1].split("\\")[1:]
    v = dict(zip(kv[::2], kv[1::2]))
    players = []
    for ln in lines[2:]:
        p = ln.split(" ", 2)
        if len(p) == 3 and p[0].lstrip("-").isdigit():
            name = re.sub(r"\^.", "", p[2].strip().strip('"'))          # Quake colour codes (^1, ^7 ...)
            ping = int(p[1]) if p[1].isdigit() else None
            players.append({"name": name[:32], "score": int(p[0]), "ping": ping, "bot": ping == 0})
    bots = sum(1 for p in players if p["bot"])
    return {"map": v.get("mapname"), "name": v.get("sv_hostname"), "max": v.get("sv_maxclients"), "players": players,
            "humans": len(players) - bots, "bots": bots}


def num(v):
    """An int, or None: the numbers of another service are shown, never trusted to be numbers (json reads NaN and Infinity as floats:
    dropped, int() of them would raise and blank the page)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)) or (isinstance(v, float) and not math.isfinite(v)):
        return None
    return int(v)


BOT_STATES = ("awake", "asleep", "starting", "queued", "updating", "stopping", "unknown")
BUILD_RE = re.compile(r"[A-Za-z0-9._-]{1,40}")
HEX_RE = re.compile(r"[0-9a-f]{1,64}")
DATED_RE = re.compile(r"\d{8}-(?:[0-9a-f]{7,40}|norev)(?:-dirty)?(?:\.\d+)?")     # a place image's dated tag (gpu-host/lib/image_tag.py)
BUILD_OLD_S = 7 * 86400     # a running build older than this is marked (after_batch alerts on the same age)
LEVELS = {0: "normal", 1: "suplente", 2: "reducido", 3: "casa", 4: "sin modelo"}
REASON_ES = {"main": "su modelo principal", "main-down": "el principal está caído", "main-avoided": "el principal está en incidente o mantenimiento",
             "main-no-key": "sin clave para el principal", "main-key-rejected": "la clave del principal fue rechazada",
             "main-quota": "el principal sin cuota", "main-home-off": "el modelo de casa está apagado", "main-unknown-provider": "proveedor desconocido",
             "nothing-left": "nada puede contestar", "no-chain": "sin modelos configurados", "no-config": "no se pudo leer su configuración"}


PROVIDER_RE = re.compile(r"[A-Za-z0-9 ()._-]{1,40}")    # degraded_level's provider_label: "Token Harbor", "Casa (aishur)", ...


def text_or_none(v, rx, n):
    return v[:n] if isinstance(v, str) and rx.fullmatch(v[:n]) else None


def clean_models(m):
    """The waker's "models" (ops/degraded_level.py's levels) reduced to what the Modelos block shows."""
    out = {}
    for n, r in (m.items() if isinstance(m, dict) else ()):
        if not isinstance(r, dict):
            continue
        h = r.get("if_nvidia_down") if isinstance(r.get("if_nvidia_down"), dict) else {}
        lvl, hl = num(r.get("level")), num(h.get("level"))
        out[str(n)[:40]] = {"level": lvl if lvl in LEVELS else None, "since": num(r.get("since")),
                            "expected": r["expected"][:60] if isinstance(r.get("expected"), str) else None,
                            "provider": text_or_none(r.get("provider"), PROVIDER_RE, 40),
                            "reason": r["reason"] if r.get("reason") in REASON_ES else None, "stale": r.get("stale") is not False,
                            "explore": r.get("explore") is True, "held": isinstance(r.get("pending"), dict),
                            "nvidia_level": hl if hl in LEVELS else None,
                            "nvidia_expected": h["expected"][:60] if isinstance(h.get("expected"), str) else None,
                            "nvidia_provider": text_or_none(h.get("provider"), PROVIDER_RE, 40)}
    return out


def clean_build(b):
    """A place's build from the gate: {image, created, since, started, current, dated}, each of the expected type, or None."""
    if not isinstance(b, dict):
        return None
    return {"image": text_or_none(b.get("image"), HEX_RE, 12), "created": num(b.get("created")), "since": num(b.get("since")),
            "started": num(b.get("started")), "current": b.get("current") if isinstance(b.get("current"), bool) else None,
            "dated": text_or_none(b.get("dated"), DATED_RE, 60)}


def clean_bots(d):
    """The waker's /__wake/all reduced to the fields this page shows, each of the expected type (anything else is dropped)."""
    if not isinstance(d, dict) or not isinstance(d.get("stacks"), list):
        return None
    rows = []
    for s in d["stacks"]:
        if not isinstance(s, dict) or not isinstance(s.get("name"), str):
            continue
        rows.append({"name": s["name"][:40], "state": s.get("state") if s.get("state") in BOT_STATES else "unknown",
                     **{k: num(s.get(k)) for k in ("seen_s", "idle_s", "last_human_s", "next_cron_s")},
                     **{k: s.get(k) is True for k in ("turn", "web_in_use", "always", "always_suspended", "warm", "update_pending", "canary")},
                     "busy": [b[:60] for b in s.get("busy") or [] if isinstance(b, str)][:6] if isinstance(s.get("busy"), list) else [],
                     "image": s["image"][:12] if isinstance(s.get("image"), str) and re.fullmatch(r"[0-9a-f]{1,64}", s["image"]) else None,
                     "build": text_or_none(s.get("build"), BUILD_RE, 40), "image_created": num(s.get("image_created")),
                     "image_since": num(s.get("image_since"))})
    lt = d.get("latest") if isinstance(d.get("latest"), dict) else None
    latest = {"image": text_or_none(lt.get("image"), HEX_RE, 12), "build": text_or_none(lt.get("build"), BUILD_RE, 40),
              "created": num(lt.get("created"))} if lt else None
    return {"mem_available_mb": num(d.get("mem_available_mb")), "max_awake": num(d.get("max_awake")), "awake": num(d.get("awake")), "stacks": rows,
            "latest": latest, "models": clean_models(d.get("models"))}


def machine_awake(machines, name):
    """True or False from the wake service; None (unknown) for a named machine it does not list. No name: True (nothing to check)."""
    if not name:
        return True
    st = machines.get(name)
    return st.get("awake") if isinstance(st, dict) else None


def installed_counts(g):
    """This page has no login: which games each person has is not shown here (the gate gives titles to the host token only). Per place, only
    how many games and how many GB."""
    if isinstance(g, dict) and isinstance(g.get("installed"), dict):
        c = {}
        for n, gs in g["installed"].items():
            gs = [x for x in gs if isinstance(x, dict)] if isinstance(gs, list) else []
            c[str(n)] = {"games": len(gs), "gb": round(sum(x["gb"] for x in gs if isinstance(x.get("gb"), (int, float)) and not isinstance(x.get("gb"), bool)), 1)}
        g = {**g, "installed": c}
    return g


def read_token(path):
    try:
        return open(path).read().strip() if path else ""
    except OSError:
        return ""


def gate_token():
    """(token, kind): the view token when its file has one ("view"), else the host token ("host"), else ("", None)."""
    for path, kind in ((VIEW_TOKEN_FILE, "view"), (TOKEN_FILE, "host")):
        tok = read_token(path)
        if tok:
            return tok, kind
    return "", None


def clean_asks(v):
    """The wake service's motivos (a request is noted only while the machine does not answer: each one is a wake request), oldest first, as
    [(t, reason)]. A machine that tells the wake service it is back (/motivos) empties its list; one that never does keeps them all."""
    out = [(num(x.get("t")), x["motivo"][:120]) for x in (v if isinstance(v, list) else ())
           if isinstance(x, dict) and num(x.get("t")) and isinstance(x.get("motivo"), str)]
    return sorted(out)


def clean_maint(m):
    """The gate's maintenance: None (off) or {until (None: until the operator lifts it), why, owner}."""
    if not isinstance(m, dict):
        return None
    return {"until": num(m.get("until")), "why": m["why"][:80] if isinstance(m.get("why"), str) else "",
            "owner": m.get("owner") if m.get("owner") in ("operator", "power") else "operator"}


SERVICE_RE = re.compile(r"[a-z0-9-]{1,24}")


def clean_gate_state(s):
    """The gate's /state reduced to what the machine card shows, each of the expected type."""
    if not isinstance(s, dict):
        return None
    g = s.get("gpu") if isinstance(s.get("gpu"), dict) else {}
    svcs = {}
    for n, v in (s.get("services").items() if isinstance(s.get("services"), dict) else ()):
        if isinstance(n, str) and SERVICE_RE.fullmatch(n) and isinstance(v, dict) and (v.get("running") is True or num(v.get("leases"))):
            svcs[n] = {"running": v.get("running") is True, "leases": num(v.get("leases")) or 0, "idle_left_s": num(v.get("idle_left_s"))}
    sc = s.get("selfcheck") if isinstance(s.get("selfcheck"), dict) else {}
    return {**{k: num(g.get(k)) for k in ("limit_w", "default_w", "free_mb", "draw_w")},
            "blocked": s.get("blocked") if s.get("blocked") in ("vr", "busy", "maintenance") else None,
            "maintenance": clean_maint(s.get("maintenance")), "services": dict(sorted(svcs.items())), "up_s": num(s.get("up_s")),
            "selfcheck": {"verdict": sc["verdict"], "extra_cost_pct": num(sc.get("extra_cost_pct"))} if sc.get("verdict") in ("ok", "degraded", "error") else None}


def clean_thermal(d):
    """The gate's /host/thermal: its rows [{t, gpu_c, gpu_w, cpu_c, level}] oldest first and how many it had in the window (samples)."""
    if not isinstance(d, dict) or not isinstance(d.get("rows"), list):
        return None
    flt = lambda v: round(float(v), 1) if num(v) is not None else None
    rows = [{"t": num(r.get("t")), "gpu_c": flt(r.get("gpu_c")), "gpu_w": flt(r.get("gpu_w")), "cpu_c": flt(r.get("cpu_c")),
             "level": r.get("level") if r.get("level") in ("ok", "warm", "hot") else None}
            for r in d["rows"] if isinstance(r, dict) and num(r.get("t"))]
    return {"rows": sorted(rows, key=lambda r: r["t"]), "samples": num(d.get("samples"))}


LOCK = threading.Lock()
CACHE = {"thermal": None, "thermal_at": 0, "run": None, "state_refused_at": 0, "inv": None, "inv_at": 0}
STARTED = int(time.time())     # this page's own start (the Permanente section's row for it)


def awake_run(th, now):
    """{start, prev_end, open, gap} of the machine's current awake run from the gate's heat log (a row a minute while it is up, none while it
    sleeps, so the newest gap is its last wake), or None when the log stopped. open: no gap in what the gate handed out, so the run began
    before that (it hands out its last 120 rows only); prev_end: the last row before the sleep. A run seen open is chained to the one read
    before when the two overlap, so a page looked at least every 2 h keeps the start of a long run (until this service restarts)."""
    ts = [r["t"] for r in th["rows"]] if th else []
    if not ts:
        return None
    steps = sorted(b - a for a, b in zip(ts, ts[1:]))
    gap = max(180, 3 * (steps[len(steps) // 2] if steps else 60))
    if now - ts[-1] > gap:
        return None
    run = None
    for i in range(len(ts) - 1, 0, -1):
        if ts[i] - ts[i - 1] > gap:
            run = {"start": ts[i], "prev_end": ts[i - 1], "open": False}
            break
    if run is None:
        cut = th.get("samples") is not None and th["samples"] > len(ts)        # the gate cut older rows of the window
        began_here = not cut and ts[0] - (now - THERMAL_MIN * 60) > gap          # nothing before it in the window: it began there
        run = {"start": ts[0], "prev_end": None, "open": not began_here}
    with LOCK:
        prev = CACHE["run"]
        if run["open"] and prev and prev["start"] <= run["start"] and prev["last"] >= run["start"] - gap:
            run = {**run, "start": prev["start"], "prev_end": prev["prev_end"], "open": prev["open"]}
        CACHE["run"] = {**run, "last": ts[-1]}
    return {**run, "gap": gap}


def gate_thermal(token):
    with LOCK:
        if CACHE["thermal"] is not None and time.time() - CACHE["thermal_at"] < THERMAL_TTL_S:
            return CACHE["thermal"]
    th = clean_thermal(get_json(GATE.rstrip("/") + f"/host/thermal?minutes={THERMAL_MIN}", token))
    if th is not None:
        with LOCK:
            CACHE["thermal"], CACHE["thermal_at"] = th, time.time()
    return th


def gate_state(token):
    """The gate's /state, or None. Refused (the host token cannot read it, the view token can): asked again in 10 min."""
    with LOCK:
        if time.time() - CACHE["state_refused_at"] < STATE_RETRY_S:
            return None
    code, d = fetch(GATE.rstrip("/") + "/state", token)
    if code in (401, 403):
        with LOCK:
            CACHE["state_refused_at"] = time.time()
    return clean_gate_state(d) if code == 200 else None


def gate_host():
    """The GPU machine's own facts for its card, all from the gate with the view token (else the host token), asked at the same time."""
    token, kind = gate_token()
    if not token:
        return {"token": False}
    base = GATE.rstrip("/")
    with ThreadPoolExecutor(max_workers=5) as pool:
        ov = pool.submit(fetch, base + "/host/overview", token)
        mt = pool.submit(get_json, base + "/host/maintenance", token)
        th = pool.submit(gate_thermal, token)
        st = pool.submit(gate_state, token)
        iv = pool.submit(fetch, base + "/host/inventory", token)
        code, overview = ov.result()
        state, maint, thermal = st.result(), mt.result(), th.result()
        icode, inv = iv.result()
    last = thermal["rows"][-1] if thermal and thermal["rows"] else None
    inv = clean_inventory(inv) if icode == 200 else None
    if inv is not None:
        with LOCK:
            CACHE["inv"], CACHE["inv_at"] = inv, time.time()
    elif icode == 200:
        icode = "bad"           # a 200 this page cannot read is not a live inventory (the cached one is shown, with its age)
    return {"token": True, "kind": kind, "code": code, "overview": overview, "state": state, "inv_code": icode,
            "maintenance": state["maintenance"] if state else clean_maint(maint.get("maintenance")) if isinstance(maint, dict) else None,
            "heat": last if last and time.time() - last["t"] <= 180 else None, "run": awake_run(thermal, time.time())}


POWER_STATES = ("asleep", "awake", "working", "unknown", "admitted")


def power_source(src):
    """The power budget's source of an estimate in fixed Spanish words (any other text is dropped)."""
    if not isinstance(src, str):
        return None
    m = re.fullmatch(r"gpu (\d{1,4}) W", src)
    if m:
        return f"placa {m.group(1)} W"
    if src.startswith("reserved for its wake"):
        return "reservada para su despertar"
    return {"table": "según la tabla", "gate silent: counted at load": "el gate no responde: contada a plena carga",
            "unknown: counted at load": "estado desconocido: contada a plena carga"}.get(src)


def clean_power(d):
    if not isinstance(d, dict) or not isinstance(d.get("machines"), dict):
        return None
    ms = {str(n)[:40]: {"state": v.get("state") if v.get("state") in POWER_STATES else "unknown", "est_w": num(v.get("est_w")),
                        "source": power_source(v.get("source"))}
          for n, v in d["machines"].items() if isinstance(v, dict)}
    return {**{k: num(d.get(k)) for k in ("total_w", "budget_w", "limit_w", "at")}, "hold": d.get("hold") is True, "machines": ms,
            "queue": [q[:40] for q in d.get("queue") or [] if isinstance(q, str)][:10] if isinstance(d.get("queue"), list) else []}


def start_of(st, asks, run, now):
    """When an awake machine started and why: {start_t, start_src, start_sure, start_open, start_reason, start_reason_t, start_requests,
    start_by_wol}. Sources, best first: the gate's heat log (the machine's own minutes, "gate"); what the machine told the wake service on
    its way back ("despertar"); else the last WOL ("wol") or the last request ("pedido"), which only say when it was last woken, not that
    it stayed awake since. A start is matched with the requests noted while the machine slept (up to 15 min before it) and the last WOL:
    its reason is the first of them, as the wake service names a machine's last wake (later ones came while it was booting)."""
    out = {"start_t": None, "start_src": None, "start_sure": False, "start_open": False, "start_reason": None, "start_reason_t": None,
           "start_requests": 0, "start_by_wol": False}
    if not st["awake"]:
        return out
    wol = st.get("last_wol_t")

    def match(t0, lo):
        hit = [a for a in asks if lo <= a[0] <= t0 + 30]
        out["start_requests"] = len(hit)
        if hit:
            out["start_reason_t"], out["start_reason"] = hit[0]     # the first one sent the WOL; later ones came while it booted
        out["start_by_wol"] = bool(wol and lo <= wol <= t0 + 30)

    told = st.get("last_wake_t")
    if run and not run["open"]:
        out.update(start_t=run["start"], start_src="gate", start_sure=True)
        if told and abs(told - run["start"]) <= run["gap"] + 60:                 # the machine told the wake service too: its reason
            out.update(start_reason=st.get("last_wake"), start_reason_t=told, start_requests=num(st.get("last_wake_asks")) or 0,
                       start_by_wol=bool(wol and told - START_REQ_S <= wol <= told))
        else:
            match(run["start"], max(run["start"] - START_REQ_S, (run["prev_end"] or 0) - 60))
        return out
    if told and (not run or told <= run["start"] + run["gap"]):               # up since before the log's first row: it can be that wake
        out.update(start_t=told, start_src="despertar", start_sure=True, start_reason=st.get("last_wake"), start_reason_t=told,
                   start_requests=num(st.get("last_wake_asks")) or 0, start_by_wol=bool(wol and told - START_REQ_S <= wol <= told))
        return out
    if run:                                                                     # awake for longer than the log shows
        out.update(start_t=run["start"], start_src="gate", start_open=True)
        if wol and wol < run["start"]:                                          # the last WOL was before: probably that one
            out.update(start_t=wol, start_src="wol")
            match(wol, wol - START_REQ_S)
        return out
    if wol:
        out.update(start_t=wol, start_src="wol")
        match(wol, wol - START_REQ_S)
    elif asks:
        out.update(start_t=asks[-1][0], start_src="pedido")
        match(asks[-1][0], asks[-1][0] - START_REQ_S)
    return out


# ==== Zabbix (read-only, background loop, cached) ====

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None             # a redirect is an error: the token never follows it to another address


ZBX_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
ZBX_LOCK = threading.Lock()     # guards ZBX
ZBX_RUN = threading.Lock()      # one refresh at a time
ZBX = {"status": "pending", "why": None, "at": 0, "tried": 0, "hosts": {}, "groups": None, "groups_at": 0, "groups_found": 0}
ZBX_WHY_ES = {"timeout": "no contestó a tiempo", "unreachable": "no responde", "tls": "el certificado no valida", "auth": "rechazó el token",
              "api": "error de la API", "bad_answer": "respuesta que no se entiende", "too_big": "respuesta demasiado grande",
              "redirect": "redirige a otro lado (no se sigue: el token no viaja)", "http": "error HTTP", "internal": "error interno"}
ZBX_SEV_ES = {0: "sin clasificar", 1: "información", 2: "aviso", 3: "media", 4: "alta", 5: "desastre"}


def zbx_call(token, method, params, timeout=None):
    """(result, None) or (None, a fixed reason word). The token only in the Authorization header; nothing of an error's text is kept."""
    body = json.dumps({"jsonrpc": "2.0", "method": method, "params": params, "id": 1}).encode()
    req = urllib.request.Request(ZBX_URL, data=body, method="POST",
                                 headers={"Content-Type": "application/json-rpc", "Authorization": "Bearer " + token})
    try:
        end = time.monotonic() + ZBX_CALL_S
        with ZBX_OPENER.open(req, timeout=timeout or ZBX_S) as r:
            raw = b""
            while len(raw) <= ZBX_MAX:
                if time.monotonic() > end:
                    return None, "timeout"
                chunk = r.read1(65536)      # what has arrived: a plain read(n) would wait for all n bytes
                if not chunk:
                    break
                raw += chunk
    except urllib.error.HTTPError as e:
        e.close()
        return None, "redirect" if 300 <= e.code < 400 else "auth" if e.code in (401, 403) else "http"
    except (socket.timeout, TimeoutError):
        return None, "timeout"
    except urllib.error.URLError as e:
        return None, "tls" if isinstance(e.reason, ssl.SSLError) else "timeout" if isinstance(e.reason, (socket.timeout, TimeoutError)) else "unreachable"
    except ssl.SSLError:
        return None, "tls"
    except Exception:
        return None, "unreachable"
    if len(raw) > ZBX_MAX:
        return None, "too_big"
    try:
        d = json.loads(raw)
    except ValueError:
        return None, "bad_answer"
    if not isinstance(d, dict):
        return None, "bad_answer"
    if "error" in d:
        err = d["error"] if isinstance(d["error"], dict) else {}
        txt = " ".join(str(err.get(k, "")) for k in ("message", "data")).lower()
        return None, "auth" if ("authoriz" in txt or "session" in txt or "token" in txt) else "api"
    return d.get("result"), None


def zbx_float(v):
    """A Zabbix lastvalue (a string) as a finite float, or None."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def zbx_name(v, n=64):
    return re.sub(r"[\x00-\x1f\x7f]", "", v)[:n] if isinstance(v, str) else None


def zbx_avail(h, vals, now):
    """'available', 'unavailable' or 'unknown' from the host's active agent (active_available), its agent interfaces and the availability
    items: any source that says available wins (a host with a working active agent and a closed passive port is up)."""
    says = []
    says.append({"1": "available", "2": "unavailable"}.get(str(h.get("active_available"))))
    for i in h.get("interfaces") if isinstance(h.get("interfaces"), list) else ():
        if isinstance(i, dict) and str(i.get("type")) == "1":
            says.append({"1": "available", "2": "unavailable"}.get(str(i.get("available"))))
    for k in ("active", "passive"):
        v = vals.get(k)
        if v and v["v"] is not None:
            says.append({1: "available", 2: "unavailable"}.get(int(v["v"])))
    p = vals.get("ping")
    if p and p["v"] == 1 and p["t"] and now - p["t"] <= ZBX_VALUE_OLD_S:
        says.append("available")
    return "available" if "available" in says else "unavailable" if "unavailable" in says else "unknown"


def zbx_gpu_field(key):
    k = key.lower()
    return "c" if "temp" in k else "w" if "power" in k else "pct" if "util" in k else None


def zbx_build(hosts, items, gpu_items, problems, trig_hosts, now):
    """The snapshot {host: {...}} from the API answers. Items and problems of a host that host.get did not list (outside the groups) are
    dropped, so a wrong answer can never put another group's host on the page."""
    byid = {}
    for h in hosts if isinstance(hosts, list) else ():
        if isinstance(h, dict) and isinstance(h.get("hostid"), str) and zbx_name(h.get("host")):
            byid[h["hostid"]] = {"h": h, "vals": {}, "gpu": {}, "problems": []}
    for it in items if isinstance(items, list) else ():
        if isinstance(it, dict) and it.get("hostid") in byid and it.get("key_") in ZBX_BASE_KEYS:
            byid[it["hostid"]]["vals"][ZBX_BASE_KEYS[it["key_"]]] = {"v": zbx_float(it.get("lastvalue")), "t": num(zbx_float(it.get("lastclock"))) or None}
    for it in gpu_items if isinstance(gpu_items, list) else ():
        if isinstance(it, dict) and it.get("hostid") in byid and isinstance(it.get("key_"), str):
            f, v, t = zbx_gpu_field(it["key_"]), zbx_float(it.get("lastvalue")), num(zbx_float(it.get("lastclock"))) or None
            g = byid[it["hostid"]]["gpu"]
            if f and v is not None and (f not in g or v > g[f]):      # several cards: the highest of each
                g[f] = round(v, 1)
                g["t"] = max(g.get("t") or 0, t or 0) or None
    for p in problems if isinstance(problems, list) else ():
        if not isinstance(p, dict):
            continue
        sev = num(zbx_float(p.get("severity")))
        for hid in trig_hosts.get(p.get("objectid"), ()):
            if hid in byid and sev is not None:
                byid[hid]["problems"].append({"name": zbx_name(p.get("name"), 120) or "?", "sev": sev, "since": num(zbx_float(p.get("clock"))),
                                              "ack": str(p.get("acknowledged")) == "1"})
    out = {}
    for hid, r in byid.items():
        h, vals = r["h"], r["vals"]
        pick = lambda k: {"v": round(vals[k]["v"], 1), "t": vals[k]["t"]} if vals.get(k) and vals[k]["v"] is not None else None
        probs = sorted(r["problems"], key=lambda x: (-x["sev"], -(x["since"] or 0)))
        out[zbx_name(h["host"])] = {"name": zbx_name(h.get("name")) or zbx_name(h["host"]), "avail": zbx_avail(h, vals, now),
                                    "maint": str(h.get("maintenance_status")) == "1", **{k: pick(k) for k in ("cpu", "mem", "disk", "uptime")},
                                    "gpu": r["gpu"] or None, "problems": probs[:20], "n_problems": len(probs),
                                    "worst": probs[0]["sev"] if probs else None}
    return dict(sorted(out.items()))


def zbx_group_wanted(name):
    """A configured group: an exact name, or "X/*" for the groups under "X/" (Zabbix's nested names). No other wildcard: "dc/g*" or
    "dc?" are taken literally, so a client's group with a similar name ("dc-tenant", "dc/gpu-client") is never matched by accident."""
    return any(name == pat or (pat.endswith("/*") and len(pat) > 2 and name.startswith(pat[:-1])) for pat in ZBX_GROUPS)


def zbx_set(**kw):
    with ZBX_LOCK:
        before = (ZBX["status"], ZBX["why"])
        ZBX.update(kw)
        after = (ZBX["status"], ZBX["why"])
    if before != after:      # a change of state goes to the journal: fixed words only (never the URL's answer, never the token)
        print(f"zabbix: {after[0]}" + (f" ({after[1]})" if after[1] else ""), flush=True)


def zbx_refresh():
    """One read of Zabbix into ZBX (the background loop calls it; nothing else does). A failed read keeps the last good hosts and their time."""
    if not ZBX_RUN.acquire(blocking=False):
        return
    try:
        now = time.time()
        if not ZBX_URL:
            return zbx_set(status="off", why=None)
        scheme = urllib.parse.urlsplit(ZBX_URL).scheme
        if scheme != "https" and not (scheme == "http" and ZBX_ALLOW_HTTP):
            return zbx_set(status="not_https", why=None)
        token = read_token(ZBX_TOKEN_FILE)
        if not token:
            return zbx_set(status="no_token", why=None)
        if not ZBX_GROUPS:
            return zbx_set(status="no_groups", why=None)
        with ZBX_LOCK:
            ids = ZBX["groups"] if ZBX["groups"] is not None and now - ZBX["groups_at"] < ZBX_GROUPS_TTL_S else None
        zbx_set(tried=now)
        if ids is None:
            res, why = zbx_call(token, "hostgroup.get", {"output": ["groupid", "name"]})
            if why:
                return zbx_set(status="error", why=why)
            ids = sorted({g["groupid"] for g in (res if isinstance(res, list) else ()) if isinstance(g, dict) and isinstance(g.get("groupid"), str)
                          and isinstance(g.get("name"), str) and zbx_group_wanted(g["name"])})
            zbx_set(groups=ids, groups_at=now, groups_found=len(ids))
        if not ids:
            return zbx_set(status="no_groups_found", why=None, hosts={})
        sel = {"groupids": ids}
        calls = {"hosts": ("host.get", {**sel, "output": ["hostid", "host", "name", "maintenance_status", "active_available"],
                                        "selectInterfaces": ["type", "available"], "filter": {"status": "0"}}),
                 "items": ("item.get", {**sel, "output": ["hostid", "key_", "lastvalue", "lastclock"], "monitored": True,
                                        "filter": {"key_": list(ZBX_BASE_KEYS)}}),
                 "problems": ("problem.get", {**sel, "output": ["eventid", "objectid", "name", "severity", "clock", "acknowledged"], "source": 0,
                                              "object": 0, "suppressed": False, "severities": list(range(min(ZBX_WARN_SEV, ZBX_DOWN_SEV, 5), 6)),
                                              "sortfield": ["eventid"], "sortorder": "DESC", "limit": 500})}
        if ZBX_GPU_KEYS:
            calls["gpu"] = ("item.get", {**sel, "output": ["hostid", "key_", "lastvalue", "lastclock"], "monitored": True,
                                         "search": {"key_": ZBX_GPU_KEYS}, "startSearch": True, "searchByAny": True, "limit": 500})
        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            futs = {k: pool.submit(zbx_call, token, m, p) for k, (m, p) in calls.items()}
            got = {k: f.result() for k, f in futs.items()}
        why = next((w for _, w in got.values() if w), None)
        if why:
            return zbx_set(status="error", why=why)
        probs = got["problems"][0] if isinstance(got["problems"][0], list) else []
        tids = sorted({p["objectid"] for p in probs if isinstance(p, dict) and isinstance(p.get("objectid"), str)})
        trig_hosts = {}
        if tids:
            res, why = zbx_call(token, "trigger.get", {"output": ["triggerid"], "triggerids": tids, "selectHosts": ["hostid"]})
            if why:
                return zbx_set(status="error", why=why)
            for t in res if isinstance(res, list) else ():
                if isinstance(t, dict) and isinstance(t.get("hosts"), list):
                    trig_hosts[t.get("triggerid")] = [h.get("hostid") for h in t["hosts"] if isinstance(h, dict)]
        hosts = zbx_build(got["hosts"][0], got["items"][0], got.get("gpu", (None,))[0], probs, trig_hosts, now)
        zbx_set(status="ok", why=None, at=time.time(), hosts=hosts)
    except Exception:
        zbx_set(status="error", why="internal")
    finally:
        ZBX_RUN.release()


def zbx_loop():
    while True:
        zbx_refresh()
        time.sleep(ZBX_EVERY_S)


def zbx_view(now=None):
    """What the page, the JSON and state.json read: a copy of the cache with its age; never an API call. None when Zabbix is not configured."""
    if not ZBX_URL:
        return None
    now = time.time() if now is None else now
    with ZBX_LOCK:
        z = {k: ZBX[k] for k in ("status", "why", "at", "tried", "hosts", "groups_found")}
    age = int(now - z["at"]) if z["at"] else None
    return {**z, "groups_wanted": len(ZBX_GROUPS), "age_s": age, "stale": age is None or age > ZBX_STALE_S}


# ==== the map file: nodomapo node id -> machine (wake service), on (the machine it runs on), zabbix host, power name ====

MAP_RE = re.compile(r"[A-Za-z0-9._:/-]{1,80}")
MAP_CACHE = {"key": None, "nodes": {}}


def mapa_nodes():
    """{node id: {machine, on, zabbix, power}} from OVERVIEW_MAPA_MAP ({"nodes": {...}}), read again when the file changes; {} without it."""
    try:
        st = os.stat(MAPA_MAP) if MAPA_MAP else None
    except OSError:
        st = None
    if st is None:
        return {}
    key = (st.st_mtime_ns, st.st_size)
    with LOCK:
        if MAP_CACHE["key"] == key:
            return MAP_CACHE["nodes"]
    try:
        d = json.load(open(MAPA_MAP)) if st.st_size < 1_000_000 else {}
    except (OSError, ValueError):
        d = {}
    nodes = {}
    for nid, e in (d.get("nodes").items() if isinstance(d, dict) and isinstance(d.get("nodes"), dict) else ()):
        if isinstance(nid, str) and MAP_RE.fullmatch(nid) and isinstance(e, dict):
            nodes[nid] = {k: e[k][:64] for k in ("machine", "on", "zabbix", "power") if isinstance(e.get(k), str) and e[k]}
    with LOCK:
        MAP_CACHE.update(key=key, nodes=nodes)
    return nodes


def machine_of_host(host, zh, machines):
    """(machine, itself) for a Zabbix host: the wake service's machine it is (itself True: the map's "machine", else the same name in any
    case) or runs on (the map's "on", itself False); (None, False) when neither."""
    nodes = mapa_nodes().values()
    for key, itself in (("machine", True), ("on", False)):
        for e in nodes:
            if e.get("zabbix") == host and e.get(key):
                return e[key], itself
    low = {m.lower(): m for m in machines}
    for n in (host, (zh or {}).get("name")):
        if isinstance(n, str) and n.lower() in low:
            return low[n.lower()], True
    return None, False


def power_of_host(host, zh, machine, power):
    """The power budget's row for a Zabbix host: the map's "power" name, else its machine's name, else the same name; None if absent."""
    ms = (power or {}).get("machines") or {}
    names = [e["power"] for e in mapa_nodes().values() if e.get("zabbix") == host and e.get("power")] + [machine, host, (zh or {}).get("name")]
    low = {m.lower(): m for m in ms}
    for n in names:
        if isinstance(n, str) and n.lower() in low:
            return ms[low[n.lower()]]
    return None


# ==== /mapa/state.json: the wake service, then Zabbix availability, then problems ====

WAKE_CACHE = {"at": 0, "ok": False, "awake": {}}
WAKE_LOCK = threading.Lock()


def wake_cached():
    """(answered, {machine: awake}, read time) from the wake service, read at most every WAKE_TTL_S (only the wake service: this never asks
    a machine)."""
    with WAKE_LOCK:
        if time.time() - WAKE_CACHE["at"] >= WAKE_TTL_S:
            d = get_json(WAKE, None, WAKE_S)
            WAKE_CACHE.update(at=time.time(), ok=isinstance(d, dict),
                              awake={m: bool(st.get("despierta")) for m, st in (d.items() if isinstance(d, dict) else ()) if isinstance(st, dict)})
        return WAKE_CACHE["ok"], dict(WAKE_CACHE["awake"]), WAKE_CACHE["at"]


def node_state(e, wake_ok, awake, zv):
    """(status or None, src, which source's age applies: "despertador", "zabbix" or None) of one node. Status None: left out of "nodes"
    (grey in nodomapo), src says why."""
    mach = e.get("machine") or e.get("on")
    mine = None
    if mach:
        mine = awake.get(mach) if wake_ok else None
        if mine is False:
            return None, "dormida (despertador)" if e.get("machine") else f"su máquina {mach} duerme (despertador)", "despertador"
        if mine is None:
            return None, "sin dato del despertador (no se la consulta)", None
    host = e.get("zabbix")
    if not host:
        return ("up", "despierta (despertador)", "despertador") if mine else (None, "sin fuente", None)
    zlive = bool(zv) and zv["status"] == "ok" and not zv["stale"]
    zh = zv["hosts"].get(host) if zlive else None
    if zh is None:
        why = "zabbix: sin dato reciente" if not zlive else "zabbix: no está en los grupos leídos"
        return ("up", "despierta (despertador); " + why, "despertador") if mine else (None, why, None)
    if zh["avail"] == "unavailable":
        return ("warn", "despierta (despertador), agente de Zabbix sin respuesta", "zabbix") if mine else ("down", "zabbix: agente sin respuesta", "zabbix")
    w = zh["worst"]
    if w is not None and w >= ZBX_DOWN_SEV:
        return "down", f"zabbix: problema {ZBX_SEV_ES.get(w, w)}", "zabbix"
    if w is not None and w >= ZBX_WARN_SEV:
        return "warn", f"zabbix: problema {ZBX_SEV_ES.get(w, w)}", "zabbix"
    if zh["avail"] == "available" or mine:
        return "up", "zabbix" + (" + despertador" if mine else ""), "zabbix"
    return None, "zabbix: disponibilidad desconocida", None


def mapa_state(now=None):
    """nodomapo's live layer. Reads the wake service (cached) and the Zabbix cache only: never a machine, never the gate or the waker.
    age: seconds since the data behind each node's status was read (the Zabbix read or the wake service's)."""
    now = time.time() if now is None else now
    wake_ok, awake, wake_at = wake_cached()
    zv = zbx_view(now)
    nodes, src, age = {}, {}, {}
    for nid, e in mapa_nodes().items():
        status, why, by = node_state(e, wake_ok, awake, zv)
        src[nid] = why
        if status:
            nodes[nid] = status
        if by == "zabbix" and zv["age_s"] is not None:
            age[nid] = zv["age_s"]
        elif by == "despertador":
            age[nid] = max(0, int(now - wake_at))
    stamp = datetime.datetime.fromtimestamp(now, datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    return {"updatedAt": stamp, "nodes": nodes, "links": {},
            "sources": [{"id": "despertador", "live": wake_ok}, {"id": "zabbix", "live": bool(zv) and zv["status"] == "ok" and not zv["stale"]}],
            "src": src, "age": age}


# ==== /mapa/: static files of a pinned nodomapo build ====

def mapa_file(rel):
    """(open binary file, size, content type) of a file under MAPA_DIR, or None: no "..", no hidden part, no empty part, no symlink out of
    the directory nor to a hidden file in it, regular files with a known extension only, no listing ("" is index.html). The caller sends
    it in chunks and closes it (never a whole file in memory per request: MemoryMax=96M)."""
    if not MAPA_DIR:
        return None
    try:
        rel = urllib.parse.unquote(rel, errors="strict")
    except UnicodeDecodeError:
        return None
    rel = rel or "index.html"
    parts = rel.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") or "\\" in p or "\x00" in p for p in parts):
        return None
    ctype = MAPA_TYPES.get(os.path.splitext(parts[-1])[1].lower())
    if not ctype:
        return None
    root = os.path.realpath(MAPA_DIR)
    full = os.path.realpath(os.path.join(root, *parts))
    if not full.startswith(root + os.sep) or any(p.startswith(".") for p in os.path.relpath(full, root).split(os.sep)):
        return None             # a symlink inside the directory may not point at a hidden file either (link.json -> .git/config)
    try:
        fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)    # O_NONBLOCK: a FIFO named *.js never hangs the request
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAPA_MAX:
            return None
        f = os.fdopen(fd, "rb")
        fd = None
        return f, st.st_size, ctype
    finally:
        if fd is not None:
            os.close(fd)


# ==== the GPU machine's containers and models (the gate's /host/inventory, read only while it is awake) ====

DOCKER_STATES = ("created", "running", "paused", "restarting", "removing", "exited", "dead", "unknown")
SVC_STATES = ("stopped", "starting", "ready", "busy", "stopping", "evicted")
PLACE_TYPES = ("steam", "resolve", "quake", "desktop", "other")
STOP_WORDS = ("idle", "evicted", "off", "released", "batch_done", "gate_stop", "other")
CNAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
TAG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]{0,120}")
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,150}(/[A-Za-z0-9][A-Za-z0-9._+-]{0,150}){0,2}")
FILE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,150}")


def tri(v):
    return v if isinstance(v, bool) else None


def clean_inventory(d):
    """The gate's /host/inventory reduced to the fields the page shows, each of the expected type (anything else is dropped)."""
    if not isinstance(d, dict) or not isinstance(d.get("containers"), list):
        return None
    conts = []
    for c in d["containers"][:200]:
        if not isinstance(c, dict) or not isinstance(c.get("name"), str) or not CNAME_RE.fullmatch(c["name"]):
            continue
        kind = c.get("kind") if c.get("kind") in ("service", "place", "other") else "other"
        row = {"name": c["name"], "kind": kind, "state": c.get("state") if c.get("state") in DOCKER_STATES else "unknown",
               "image": text_or_none(c.get("image"), HEX_RE, 12), "tag": text_or_none(c.get("tag"), TAG_RE, 120),
               **{k: num(c.get(k)) for k in ("created", "started", "finished", "exit_code")}, "current": tri(c.get("current")), "oom": c.get("oom") is True}
        if kind == "place":
            row.update(place=text_or_none(c.get("place"), CNAME_RE, 64), account=text_or_none(c.get("account"), CNAME_RE, 64),
                       type=c.get("type") if c.get("type") in PLACE_TYPES else "other")
        if c["name"] == "llm" and isinstance(c.get("llm"), dict):
            row["llm"] = {k: text_or_none(c["llm"].get(k), FILE_RE, 151) for k in ("model", "mmproj")}
        conts.append(row)
    svcs = {}
    for n, v in (d.get("services").items() if isinstance(d.get("services"), dict) else ()):
        if isinstance(n, str) and SERVICE_RE.fullmatch(n) and isinstance(v, dict):
            ls = v.get("last_stop") if isinstance(v.get("last_stop"), dict) else None
            svcs[n] = {"state": v.get("state") if v.get("state") in SVC_STATES else "stopped", "since": num(v.get("since")), "leases": num(v.get("leases")) or 0,
                       "last_stop": {"reason": ls.get("reason") if ls.get("reason") in STOP_WORDS else "other", "t": num(ls.get("t"))} if ls else None,
                       "comfy": tri(v.get("comfy"))}
    models = []
    for m in (d.get("models") if isinstance(d.get("models"), list) else [])[:400]:
        if not isinstance(m, dict) or not isinstance(m.get("name"), str) or not MODEL_RE.fullmatch(m["name"]) or ".." in m["name"]:
            continue
        models.append({"name": m["name"], "bytes": num(m.get("bytes")), "loaded": tri(m.get("loaded")), "llm_pick": m.get("llm_pick") is True,
                       "services": [x for x in (m.get("services") or []) if isinstance(x, str) and SERVICE_RE.fullmatch(x)][:6]
                       if isinstance(m.get("services"), list) else []})
    return {"at": num(d.get("at")), "ok": d.get("ok") is True, "containers": conts, "services": dict(sorted(svcs.items())), "models": models,
            "models_at": num(d.get("models_at")), "skipped": num(d.get("skipped")) or 0, "truncated": d.get("truncated") is True}


# ==== the always-on machines' status, pushed to the drop listener (aibridge/workers/status_push.py) ====

DROP_LISTEN = os.environ.get("OVERVIEW_DROP_LISTEN", "")            # e.g. <this machine's LAN address>:8098 ("" = off)
DROP_LABELS = {"waker": "OVERVIEW_DROP_TOKEN_FILE_WAKER", "data": "OVERVIEW_DROP_TOKEN_FILE_DATA"}
DROP_NAMES = {"waker": os.environ.get("OVERVIEW_DROP_NAME_WAKER", "máquina del despertador"),
              "data": os.environ.get("OVERVIEW_DROP_NAME_DATA", "máquina de los datos (espacios y tareas de los bots)")}
DROP_MAX = 65536        # bytes of one push at most
DROP_STALE_S = 180      # a push older than this: the machine (or its push) is not answering
DROP = {}               # label -> {"data": cleaned payload, "received": time}
DROP_LOCK = threading.Lock()
DROP_SLOTS = threading.BoundedSemaphore(4)
UNIT_RE = re.compile(r"[A-Za-z0-9@._:-]{1,100}\.(service|timer|socket|mount|path|target)")
WORD_RE = re.compile(r"[a-z][a-z0-9_-]{0,23}")
STACK_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
JOB_TYPES = ("subs", "jobnight", "revista")


def word_or_none(v):
    return v if isinstance(v, str) and WORD_RE.fullmatch(v) else None


def clean_status(d, label):
    """A push from status_push.py, checked field by field (the sender is trusted with nothing): names, fixed words, times, counts."""
    if not isinstance(d, dict) or d.get("v") != 1 or d.get("label") != label or not num(d.get("at")):
        return None
    units = []
    for u in (d.get("units") if isinstance(d.get("units"), list) else [])[:80]:
        if not isinstance(u, dict) or not isinstance(u.get("name"), str) or not UNIT_RE.fullmatch(u["name"]):
            continue
        le = u.get("last_error") if isinstance(u.get("last_error"), dict) else None
        units.append({"name": u["name"], "scope": "user" if u.get("scope") == "user" else "system",
                      **{k: word_or_none(u.get(k)) for k in ("load", "active", "sub", "result")},
                      **{k: num(u.get(k)) for k in ("since", "status", "restarts", "last_trigger", "next")},
                      "last_error": {"t": num(le.get("t")), "result": word_or_none(le.get("result")), "status": num(le.get("status"))}
                      if le and num(le.get("t")) else None})
    out = {"at": num(d["at"]), "up_s": num(d.get("up_s")), "units": units, "nfs": None, "workers": None}
    n = d.get("nfs")
    if isinstance(n, dict):
        out["nfs"] = {"active": tri(n.get("active")), "exports": num(n.get("exports")), "clients": num(n.get("clients"))}
    w = d.get("workers")
    if isinstance(w, dict):
        lst = lambda k: [x for x in (w.get(k) if isinstance(w.get(k), list) else [])[:100] if isinstance(x, dict)
                         and isinstance(x.get("stack"), str) and STACK_RE.fullmatch(x["stack"])]
        out["workers"] = {
            "error": (word_or_none(w["error"].lower()[:24]) if isinstance(w["error"], str) else None) or "unknown" if w.get("error") else None,
            "runs": [{"type": r["type"], "stack": r["stack"], "last_run": num(r.get("last_run")), "result": word_or_none(r.get("result")),
                      "rc": num(r.get("rc")), "secs": num(r.get("secs")), "waiting": num(r.get("waiting"))}
                     for r in lst("runs") if r.get("type") in JOB_TYPES],
            "agenda": [{"stack": a["stack"], **{k: num(a.get(k)) for k in ("entries", "paused", "reminders", "retrying", "running", "next", "read", "notices")},
                        "send": a.get("send") if a.get("send") in ("ok", "no_bot", "no_route") else None, "problem": word_or_none(a.get("problem"))}
                       for a in lst("agenda")],
            "jobs": [{"stack": j["stack"], "unreadable": True} if j.get("unreadable") is True else
                     {"stack": j["stack"], **{k: num(j.get(k)) for k in ("running", "queued", "cut_24h", "failed_24h")}} for j in lst("jobs")]}
    return out


def drop_auth(label, auth):
    """None when the label exists and auth is its own token (a token opens only its label), else (HTTP code, word)."""
    if label not in DROP_LABELS:
        return 404, "not_found"
    tok = read_token(os.environ.get(DROP_LABELS[label], ""))
    if not tok or not hmac.compare_digest((auth or "").encode(), ("Bearer " + tok).encode()):
        return 401, "token"
    return None


def drop_take(label, auth, body, now=None):
    """(HTTP code, word) for one push: the label's own token, at most DROP_MAX bytes, a clean payload."""
    refused = drop_auth(label, auth)
    if refused:
        return refused
    if body is None or len(body) > DROP_MAX:
        return 413, "too_big"
    try:
        d = clean_status(json.loads(body), label)
    except (ValueError, UnicodeDecodeError, RecursionError):
        d = None
    if d is None:
        return 400, "refused"
    with DROP_LOCK:
        DROP[label] = {"data": d, "received": int(now or time.time())}
    return 200, "ok"


def drop_view(now):
    """{label: {"name", "data", "received", "age_s", "stale", "configured"}}: what the page reads (memory only, never a request)."""
    out = {}
    with DROP_LOCK:
        got = {k: dict(v) for k, v in DROP.items()}
    for label in DROP_LABELS:
        g = got.get(label)
        age = int(now - g["received"]) if g else None
        out[label] = {"name": DROP_NAMES[label], "data": g["data"] if g else None, "received": g["received"] if g else None, "age_s": age,
                      "stale": age is None or age > DROP_STALE_S, "configured": bool(DROP_LISTEN and read_token(os.environ.get(DROP_LABELS[label], "")))}
    return out


class DropServer(ThreadingHTTPServer):
    """The drop's server: at most 8 connections at once (a thread each, even before its headers arrive); one more is closed at
    once, so a slow or stuck sender can never pile up threads under MemoryMax."""
    daemon_threads = True
    conns = threading.BoundedSemaphore(8)

    def process_request(self, request, client_address):
        if not self.conns.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.conns.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.conns.release()


class DropHandler(BaseHTTPRequestHandler):
    """The drop listener: POST /drop/<label> and nothing else (no page, no JSON of the page: a pushing machine reads nothing here)."""
    timeout = 10                # a half-sent push is dropped, never held

    def log_message(self, *a):
        pass

    def do_POST(self):
        if not DROP_SLOTS.acquire(blocking=False):
            return self._reply(503, "busy")
        try:
            path = self.path.split("?", 1)[0]
            label = path[len("/drop/"):] if path.startswith("/drop/") and "?" not in self.path else ""
            try:
                n = int(self.headers.get("Content-Length", ""))
            except ValueError:
                n = -1
            refused = drop_auth(label, self.headers.get("Authorization"))
            if refused:                 # the label and its token first: no body is read for a sender without the token
                self.close_connection = True
                return self._reply(*refused)
            body = self.rfile.read(n) if 0 < n <= DROP_MAX else None
            if body is not None and len(body) != n:
                body = None
            code, why = drop_take(label, self.headers.get("Authorization"), body)
            if code == 413 and label in DROP_LABELS and n > DROP_MAX:
                self.close_connection = True
            self._reply(code, why)
        finally:
            DROP_SLOTS.release()

    def do_GET(self):
        self._reply(405, "post_only")

    do_PUT = do_DELETE = do_HEAD = do_GET

    def _reply(self, code, why):
        b = json.dumps({"ok": code == 200} if code == 200 else {"why": why}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(b)


def collect():
    out = {"ts": int(time.time()), "machines": {}, "gpu": None, "gpu_machine": GATE_MACHINE, "gpu_host": None, "bots": None, "servers": [], "power": None}
    asks = {}
    with ThreadPoolExecutor(max_workers=min(24, 4 + len(SERVERS))) as pool:
        games = [(name, addr, pool.submit(q3_status, addr)) for name, addr in SERVERS]   # all along, they never depend on a machine's state
        power = pool.submit(get_json, POWER, None, POWER_S) if POWER else None          # this machine's own service: never wakes anything
        wake_raw = pool.submit(get_json, WAKE, None, WAKE_S).result()
        wake = wake_raw or {}
        for m, st in (wake.items() if isinstance(wake, dict) else ()):
            if isinstance(st, dict):
                last = st.get("ultimo_despertar") if isinstance(st.get("ultimo_despertar"), dict) else {}
                wait = st.get("espera_potencia") if isinstance(st.get("espera_potencia"), dict) else {}
                asks[m] = clean_asks(st.get("motivos"))
                out["machines"][m] = {"awake": bool(st.get("despierta")), "seen": num(st.get("visto")),
                                      "last_wake": last["motivo"][:120] if isinstance(last.get("motivo"), str) else None,
                                      "last_wake_t": num(last.get("t")), "last_wake_took_s": num(last.get("tardo_s")), "next_alarm": num(st.get("proxima")),
                                      "last_wake_asks": num(last.get("pedidos")), "last_wol_t": num(st.get("ultimo_wol")), "asks": len(asks[m]),
                                      "last_ask_t": asks[m][-1][0] if asks[m] else None, "last_ask": asks[m][-1][1] if asks[m] else None,
                                      "power_wait": {"t": num(wait.get("t")), "position": num(wait.get("posicion"))} if num(wait.get("t")) else None}
        # a machine asleep, or in an unknown state, is never asked: a request must not be what keeps it, or makes it, awake
        bots_awake, gpu_awake = machine_awake(out["machines"], STACKS_MACHINE), machine_awake(out["machines"], GATE_MACHINE)
        bots = pool.submit(get_json, STACKS) if STACKS and bots_awake else None
        gate = pool.submit(gate_host) if GATE and gpu_awake else None
        out["bots"] = clean_bots(bots.result()) if bots else None
        out["bots_machine"] = {"name": STACKS_MACHINE, "awake": bots_awake} if STACKS else None
        out["gpu_machine_awake"] = gpu_awake if GATE else None
        gh = gate.result() if gate else None
        if gh:
            ovw = gh.pop("overview", None)
            out["gpu"] = installed_counts(ovw) if isinstance(ovw, dict) else None
            out["gpu_host"] = gh
        out["power"] = clean_power(power.result()) if power else None
        out["probes"] = {"wake": isinstance(wake_raw, dict), "power": (out["power"] is not None) if power else None}
        for name, addr, f in games:
            st = f.result()
            out["servers"].append({"label": name, "addr": addr, "up": st is not None, **(st or {})})
    if GATE:      # the last inventory the gate gave while the machine was awake (asleep: the cached one, with its age; never a request)
        with LOCK:
            inv, inv_at = CACHE["inv"], CACHE["inv_at"]
        gh = out["gpu_host"] or {}
        out["inventory"] = {"data": inv, "at": int(inv_at) if inv_at else None, "live": bool(gh.get("inv_code") == 200),
                            "code": gh.get("inv_code"), "machine_awake": out.get("gpu_machine_awake")}
    else:
        out["inventory"] = None
    out["drop"] = drop_view(out["ts"])  # what the always-on machines pushed (memory only)
    out["started"] = STARTED
    zv = zbx_view(out["ts"])          # the cache only: a page view never calls Zabbix
    by_machine = {}
    if zv:
        rows = {}
        for host, zh in zv["hosts"].items():
            m, itself = machine_of_host(host, zh, out["machines"])
            rows[host] = {**zh, "machine": m, "power": power_of_host(host, zh, m if itself else None, out["power"])}
            if m and itself and m not in by_machine:
                by_machine[m] = {"host": host, **zh}
        zv = {**zv, "hosts": rows}
    out["zabbix"], out["mapa"] = zv, bool(MAPA_DIR)
    for m, st in out["machines"].items():
        gh = out["gpu_host"] if m == GATE_MACHINE else None
        st.update(start_of(st, asks.get(m, []), gh.get("run") if gh else None, out["ts"]))
        pw = (out["power"] or {}).get("machines", {}).get(m)
        st["power"] = pw
        st["zabbix"] = by_machine.get(m)
    return out


CSS = """:root{--bg:#1c2233;--surface:#262d42;--line:#3a4360;--text:#ece8de;--muted:#9aa4b8;--amber:#f0b44c;--stop:#f07b6b;--ok:#7fc29b;
--sleep:#7d88a3;--wake:#6cb6f0;--hold:#b79cf2;
font:15px/1.45 Ubuntu,Cantarell,"Segoe UI",system-ui,sans-serif;color:var(--text);background:var(--bg)}
body{margin:0;padding:1.4rem;max-width:1200px;margin:auto}h1{font-size:1.6rem;font-weight:500;margin:0 0 .2rem}h2{font-size:1.1rem;font-weight:500;margin:1.4rem 0 .5rem;color:var(--muted)}
.st{color:var(--muted)}.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(15rem,1fr));gap:.8rem}
.card{background:var(--surface);border-radius:12px;padding:.8rem 1rem;border-left:4px solid var(--c,var(--line))}
.on,.s-on{--c:var(--amber)}.watched,.s-busy{--c:var(--ok)}.s-sleep{--c:var(--sleep)}.s-wake{--c:var(--wake)}.s-hold{--c:var(--hold)}.s-alert{--c:var(--stop)}
.tag{color:var(--c);font-size:.85rem;margin-left:.2rem}.s-sleep .tag{color:var(--muted)}
.legend{display:flex;flex-wrap:wrap;gap:.2rem 1rem;color:var(--muted);font-size:.85rem;margin:-.2rem 0 .6rem}
.lg::before{content:"";display:inline-block;width:.7rem;height:.7rem;border-radius:2px;background:var(--c);margin-right:.35rem;vertical-align:-.05rem}
.card b{font-weight:500;font-size:1.05rem}.kv{color:var(--muted);font-size:.9rem;font-variant-numeric:tabular-nums}.warn{color:var(--stop)}
.scroll{overflow-x:auto}.dim{color:var(--muted)}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}td,th{text-align:left;padding:.25rem .6rem .25rem 0;border-bottom:1px solid var(--line)}th{color:var(--muted);font-weight:400}"""
# The build/image text of each bot and place (build_look, place_build_look): green the newest build, yellow behind it, red older than
# BUILD_OLD_S (red wins), blue a canary (different on purpose), grey no data. Only that text is coloured, never the card (the card says the state).
CSS += """
:root{--yellow:#e3cf5f}.b{color:var(--c);font-weight:500}.b-ok{--c:var(--ok)}.b-behind{--c:var(--yellow)}.b-old{--c:var(--stop)}.b-canary{--c:var(--wake)}.b-unknown{--c:var(--muted)}"""


def ago(s):
    """Seconds as a short Spanish span: 45 s, 12 min, 5 h, 3 d."""
    s = max(0, int(s))
    return f"{s} s" if s < 90 else f"{round(s / 60)} min" if s < 5400 else f"{round(s / 3600)} h" if s < 172800 else f"{round(s / 86400)} d"


BOT_STATE_ES = {"awake": "despierto", "asleep": "dormido", "starting": "arrancando", "queued": "en cola para arrancar",
                "updating": "actualizando", "stopping": "apagándose", "unknown": "sin datos todavía"}


# Each card's colour says its state (the left border) and a word next to its name says the same, so colour is never the only signal; one
# legend line under each heading. The same six classes for the bots and the machines (the desktops and game servers keep on/watched, the
# same amber and green): s-sleep asleep (expected), s-wake on its way (queued, starting, waking, updating, stopping), s-on awake with
# nothing running, s-busy something running (a turn, the web in use, the machine working), s-hold awake or waking but held (blocked,
# maintenance, waiting for power), s-alert look now (hot, not answering, no data, a stale snapshot).
STALE_S = 120           # a stack snapshot older than this is not trusted for its colour (the card says "dato de hace ...")
WAKING_S = 300          # a sleeping machine sent a WOL less than this ago (after it was last seen) is waking
POWER_WAIT_S = 1800     # a wake waiting for power is shown this long
SILENT_S = 300          # an awake machine the wake service has not seen for this long does not answer
BOT_WAKE_ES = {"queued": "en cola", "starting": "arrancando", "updating": "actualizando", "stopping": "apagándose"}
BOT_LEGEND = (("s-sleep", "dormido"), ("s-wake", "en cola, arrancando, actualizando o apagándose"), ("s-on", "despierto sin turno"),
              ("s-busy", "turno en curso o usando la web"), ("s-alert", "sin datos o dato viejo"))
MACHINE_LEGEND = (("s-sleep", "dormida"), ("s-wake", "despertando"), ("s-on", "despierta"), ("s-busy", "trabajando"),
                  ("s-hold", "bloqueada, en mantenimiento o en espera por consumo"), ("s-alert", "caliente o sin respuesta"))


def legend(items):
    return "<p class=legend>" + "".join(f"<span class='lg {c}'>{html.escape(w)}</span>" for c, w in items) + "</p>"


def bot_look(s):
    """(class, word) of a stack's card. queued/starting/updating/stopping are the waker's live flags; awake and asleep come from its last
    tick, so a stale snapshot is not trusted for them."""
    if s["state"] in BOT_WAKE_ES:
        return "s-wake", BOT_WAKE_ES[s["state"]]
    if s["state"] == "unknown":
        return "s-alert", "sin datos"
    if s["seen_s"] is not None and s["seen_s"] > STALE_S:
        return "s-alert", "dato viejo"
    if s["turn"]:
        return "s-busy", "turno en curso"
    if s["web_in_use"]:
        return "s-busy", "usando la web"
    return ("s-on", "despierto") if s["state"] == "awake" else ("s-sleep", "dormido")


def machine_look(st, now, gh=None):
    """(class, word) of a machine's card: the wake service's awake, its WOL and power wait, the power budget's state (admitted: its wake
    was let in; working: the card draws well above idle) and, for the GPU machine, the gate (heat level, blocked, maintenance, silent)."""
    pw = (st.get("power") or {}).get("state")
    if not st.get("awake"):
        pwt = st.get("power_wait") or {}
        if pwt.get("t") and now - pwt["t"] < POWER_WAIT_S:
            return "s-hold", "en espera por consumo"
        wol = st.get("last_wol_t")
        if pw == "admitted" or (wol and 0 <= now - wol < WAKING_S and wol >= (st.get("seen") or 0)):
            return "s-wake", "despertando"
        return "s-sleep", "dormida"
    gh = gh or {}
    if (gh.get("heat") or {}).get("level") == "hot":
        return "s-alert", "caliente"
    if gh.get("token") and gh.get("code") is None:
        return "s-alert", "el gate no responde"
    if st.get("seen") and now - st["seen"] > SILENT_S:
        return "s-alert", "sin respuesta"
    gs = gh.get("state") or {}
    if gs.get("blocked") in ("vr", "busy"):
        return "s-hold", "bloqueada"
    if gs.get("blocked") == "maintenance" or gh.get("maintenance"):
        return "s-hold", "en mantenimiento"
    return ("s-busy", "trabajando") if pw == "working" else ("s-on", "despierta")


BUILD_LEGEND = (("b-ok", "build: la última"), ("b-behind", "build atrasada"), ("b-old", f"build de más de {BUILD_OLD_S // 86400} días"),
                ("b-canary", "canario: distinta a propósito"), ("b-unknown", "build sin datos"))


def build_look(s, latest=None, now=None):
    """(class, word) of a stack's build text; the same rules as after_batch.judge_builds, from what the waker hands out: older than
    BUILD_OLD_S by its build time is b-old (red wins over the rest, a canary included: an old canary is still old); a canary is b-canary
    (pinned on purpose, never behind); an image other than the waker's latest is b-behind, unless it was built after the latest (a guest
    left on a newer build is not behind); the latest is b-ok; no image, or nothing to compare with, is b-unknown."""
    now = time.time() if now is None else now
    lt = latest or {}
    same, made = bool(lt.get("image") and s.get("image") == lt["image"]), build_made(s, latest)
    if not s.get("image"):
        return "b-unknown", "sin datos"
    if made and now - made > BUILD_OLD_S:
        return "b-old", f"hecha hace más de {BUILD_OLD_S // 86400} días"
    if s.get("canary"):
        return "b-canary", "canario"
    if same:
        return "b-ok", "la última"
    if not lt.get("image"):
        return "b-unknown", "sin la última para comparar"
    if build_ahead(s, latest):
        return "b-ok", "más nueva que la última desplegada"
    return "b-behind", "atrasada"


def build_made(s, latest=None):
    """When a stack's image was built: its own time, else the latest's when it runs the latest (the same image)."""
    lt = latest or {}
    return s.get("image_created") or (lt.get("created") if lt.get("image") and s.get("image") == lt["image"] else None)


def build_ahead(s, latest=None):
    """A stack on an image other than the latest but built after it (a guest left on a newer build): not behind (judge_builds' "ahead")."""
    lt, made = latest or {}, s.get("image_created")
    return bool(lt.get("image") and s.get("image") and s["image"] != lt["image"] and made and lt.get("created") and made > lt["created"])


def place_build_look(b, now):
    """(class, word) of a place's image: b-old past BUILD_OLD_S (red wins), b-behind when the gate says its tag moved to a newer image
    (current false), b-ok when it is the tag's image, b-unknown otherwise (the gate could not tell)."""
    made = b.get("created")
    if made and now - made > BUILD_OLD_S:
        return "b-old", f"hecha hace más de {BUILD_OLD_S // 86400} días"
    return {False: ("b-behind", "atrasada"), True: ("b-ok", "la última")}.get(b.get("current"), ("b-unknown", "sin datos"))


def build_ident(text, look):
    """The build/image text in its colour; the word goes in the title (the text next to it says the same: age, atrasado, canario)."""
    return f"<span class='b {look[0]}' title='{html.escape(look[1], quote=True)}'>{text}</span>"


def build_legend():
    return "<p class='legend blg'>" + "".join(f"<span class='lg {c}'>{html.escape(w)}</span>" for c, w in BUILD_LEGEND) + "</p>"


def build_line(s, latest=None, now=None):
    """"build <rev> (hecha hace N d) · desde dd/mm", marked when older than BUILD_OLD_S or not the newest deployed image."""
    e = html.escape
    now = time.time() if now is None else now
    what = build_ident(f"build {e(s['build'])}" if s.get("build") else f"imagen {e(s['image'])}", build_look(s, latest, now))
    made = build_made(s, latest)
    if made:
        age = f"hecha hace {ago(now - made)}"
        what += f" ({age})" if now - made <= BUILD_OLD_S else f" (<span class=warn>{age}</span>)"
    if s.get("image_since"):
        what += f" · desde {at(s['image_since'])}"
    if s.get("canary"):
        what += " · canario (imagen de prueba a propósito)"
    elif build_ahead(s, latest):
        what += " · más nueva que la última desplegada"
    elif latest and latest.get("image") and s.get("image") and s["image"] != latest["image"]:
        newest = f"build {e(latest['build'])}" if latest.get("build") else f"imagen {e(latest['image'])}"
        what += f" · <span class=warn>atrasado: la última es {newest}</span>"
    return what


def bot_card(s, latest=None, now=None):
    e = html.escape
    cls, word = bot_look(s)
    head = BOT_STATE_ES[s["state"]] + (" · siempre prendido" if s["always"] and not s["always_suspended"] else "") + (" · tibio" if s["warm"] else "")
    lines = [head]
    if s["turn"]:
        lines.append("turno en curso")
    elif s["web_in_use"]:
        lines.append("usando la web")
    elif s["state"] == "awake" and s["idle_s"] is not None:
        lines.append(f"sin actividad hace {ago(s['idle_s'])}")
    other = [b for b in s["busy"] if b not in ("un turno del agente", "un turno reciente")]
    if other:
        lines.append("ocupado: " + e(", ".join(other)))
    if s["last_human_s"] is not None:
        lines.append(f"última charla hace {ago(s['last_human_s'])}")
    if s["next_cron_s"] is not None:
        lines.append(f"próximo cron en {ago(s['next_cron_s'])}")
    if s["image"]:
        lines.append(build_line(s, latest, now) + (" · <span class=warn>actualización pendiente</span>" if s["update_pending"] else ""))
    if s["seen_s"] is not None and s["seen_s"] > 120:
        lines.append(f"<span class=warn>dato de hace {ago(s['seen_s'])}</span>")
    return f"<div class='card {cls}'><b>{e(s['name'])}</b> <span class=tag>{e(word)}</span>" + "".join(f"<div class=kv>{x}</div>" for x in lines) + "</div>"


def models_block(m, now):
    """The "Modelos" table: per bot its predicted level, since when, the model expected to answer and its provider, why, and the NVIDIA
    case (level, model and the provider it would fall to)."""
    if not m:
        return ""
    e = html.escape
    lvl = lambda v: f"N{v} {LEVELS[v]}" if v in LEVELS else "?"
    rows = ""
    for n, r in m.items():
        cls = " class=warn" if r["level"] is not None and r["level"] >= 2 and not r["stale"] else ""
        held = " · por confirmar" if r["held"] else ""
        # a stale row is no data: the old level is shown only as "último", never as the level now
        now_lvl = f"sin datos (último {lvl(r['level'])})" if r["stale"] else lvl(r["level"]) + held
        rows += (f"<tr><td>{e(n)}</td><td{cls}>{now_lvl}</td><td>{at(r['since']) if r['since'] else ''}</td>"
                 f"<td>{e(r['expected'] or '—')}{' · rota (explore)' if r['explore'] else ''}</td><td>{e(r.get('provider') or '—')}</td>"
                 f"<td>{e(REASON_ES.get(r['reason'], '?'))}</td>"
                 f"<td>{lvl(r['nvidia_level'])}{' · ' + e(r['nvidia_expected']) if r['nvidia_expected'] else ''}"
                 f"{' (' + e(r['nvidia_provider']) + ')' if r.get('nvidia_provider') else ''}</td></tr>")
    stale = any(r["stale"] for r in m.values())
    note = "<p class=st><span class=warn>Dato vencido: degraded_level.py no corrió en los últimos 15 min (sin datos).</span></p>" if stale else ""
    return ("<h2>Modelos · nivel previsto por bot (solo para vos: no se avisa ni se restringe nada)</h2>" + note +
            "<table><tr><th>Bot</th><th>Nivel</th><th>Desde</th><th>Contestaría</th><th>Proveedor</th><th>Motivo</th><th>Si cae NVIDIA</th></tr>" + rows + "</table>")


def place_build_line(b, now):
    """A place's image: "imagen [<dated tag> (]<id>[)] (hecha hace N d) · desde dd/mm", marked when a newer build waits or it is older than BUILD_OLD_S."""
    if not b or not b.get("image"):
        return ""
    made = b.get("created")
    age = f" (hecha hace {ago(now - made)})" if made else ""
    if made and now - made > BUILD_OLD_S:
        age = f" (<span class=warn>hecha hace {ago(now - made)}</span>)"
    since = f" · desde {at(b['since'])}" if b.get("since") else ""
    newer = " · <span class=warn>hay una imagen más nueva: recrearlo cerrado</span>" if b.get("current") is False else ""
    dated = f"{html.escape(b['dated'])} ({html.escape(b['image'])})" if b.get("dated") else html.escape(b["image"])   # the dated tag (image_tag.py) first
    return f"<div class=kv>{build_ident('imagen ' + dated, place_build_look(b, now))}{age}{since}{newer}</div>"


def at(t, fmt="%d/%m %H:%M"):
    """A time of another service as local time; "?" for one out of range (it must never blank the page)."""
    try:
        return time.strftime(fmt, time.localtime(t))
    except (OverflowError, ValueError, OSError, TypeError):
        return "?"


BLOCKED_ES = {"vr": "bloqueada: alguien la usa (VR, un juego o Resolve)", "busy": "bloqueada: ocupada por algo fuera del gate"}
SELFCHECK_ES = {"ok": "bien", "degraded": "rendimiento bajo", "error": "con error"}


def gpu_lines(gh, now):
    """The GPU machine's own facts (gate, host token): heat and watts, free VRAM, power limit, services, blocked, maintenance, self-check."""
    e = html.escape
    lines = []
    h, st = gh.get("heat"), gh.get("state") or {}
    ov = gh.get("overview_host") if isinstance(gh.get("overview_host"), dict) else {}
    vt, vu = num(ov.get("vram_total_mb")), num(ov.get("vram_used_mb"))
    if h:
        lvl = {"warm": " · <span class=warn>tibia</span>", "hot": " · <span class=warn>caliente</span>"}.get(h.get("level"), "")
        parts = [f"{round(h['gpu_w'])} W" if h.get("gpu_w") is not None else None, f"{round(h['gpu_c'])} °C" if h.get("gpu_c") is not None else None]
        cpu = f" · CPU {round(h['cpu_c'])} °C" if h.get("cpu_c") is not None else ""
        if any(parts):
            lines.append("placa " + " · ".join(x for x in parts if x) + cpu + lvl)
    if st.get("free_mb") is not None:
        lines.append(f"VRAM libre {round(st['free_mb'] / 1024, 1)} GB")
    elif vt:
        lines.append(f"VRAM libre {round((vt - (vu or 0)) / 1024, 1)} de {round(vt / 1024, 1)} GB")
    if st.get("limit_w") is not None:
        lines.append(f"límite de la placa {st['limit_w']} W" + (f" (por defecto {st['default_w']} W)" if st.get("default_w") is not None else ""))
    svcs = st.get("services") or {}
    if svcs:
        lines.append("servicios: " + ", ".join(e(n) + ("" if v["running"] else " (arrancando)") + (f" · {v['leases']} pedido{'' if v['leases'] == 1 else 's'}" if v["leases"] else "")
                                               for n, v in svcs.items()))
    elif gh.get("state"):
        lines.append("servicios: ninguno prendido")
    if st.get("blocked") in BLOCKED_ES:
        lines.append(f"<span class=warn>{BLOCKED_ES[st['blocked']]}</span>")
    mt = gh.get("maintenance")
    if mt:
        end = f"hasta las {at(mt['until'], '%H:%M')}" if mt.get("until") else "sin hora de fin"
        who = " por consumo" if mt.get("owner") == "power" else ""
        lines.append(f"<span class=warn>en mantenimiento{who} {end}</span>" + (f": {e(mt['why'])}" if mt.get("why") else ""))
    sc = st.get("selfcheck")
    if sc:
        cost = f" (+{sc['extra_cost_pct']}% de costo)" if sc.get("extra_cost_pct") else ""
        txt = f"autochequeo: {SELFCHECK_ES[sc['verdict']]}{cost}"
        lines.append(txt if sc["verdict"] == "ok" else f"<span class=warn>{txt}</span>")
    if st.get("up_s") is not None:
        lines.append(f"encendida desde {at(now - st['up_s'])} (cuenta las suspensiones)")
    return lines


def pct(v):
    return f"{round(v['v'])}%" if v and v.get("v") is not None else "—"


def zbx_newest(zh):
    """The time of the host's newest value (CPU, memory, disk, uptime, GPU), or None."""
    ts = [v["t"] for v in (zh.get(k) for k in ("cpu", "mem", "disk", "uptime")) if v and v.get("t")] + [(zh.get("gpu") or {}).get("t") or 0]
    return max(ts) or None


def gpu_text(g):
    if not g:
        return "—"
    parts = [f"{round(g['pct'])}%" if g.get("pct") is not None else None, f"{round(g['c'])} °C" if g.get("c") is not None else None,
             f"{round(g['w'])} W" if g.get("w") is not None else None]
    return " · ".join(x for x in parts if x) or "—"


def problems_text(zh, asleep=False):
    """"2 problemas (peor: alta)", in the warn colour unless the machine sleeps (its agent's silence is expected then)."""
    n = zh.get("n_problems") or 0
    if not n:
        return "sin problemas"
    worst = ZBX_SEV_ES.get(zh.get("worst"), "?")
    txt = f"{n} problema{'' if n == 1 else 's'} (peor: {worst})"
    return txt if asleep or (zh.get("worst") or 0) < ZBX_WARN_SEV else f"<span class=warn>{txt}</span>"


def zabbix_line(zh, awake, now):
    """The machine card's Zabbix line: CPU, memory, disk /, GPU, problems and the age of the values (a sleeping machine's are frozen)."""
    if not zh:
        return ""
    parts = [f"CPU {pct(zh.get('cpu'))}", f"memoria {pct(zh.get('mem'))}", f"disco / {pct(zh.get('disk'))}"]
    if zh.get("gpu"):
        parts.append("GPU " + gpu_text(zh["gpu"]))
    parts.append(problems_text(zh, asleep=not awake))
    if awake and zh.get("avail") == "unavailable":
        parts.append("<span class=warn>agente sin respuesta</span>")
    t = zbx_newest(zh)
    if not awake:
        tail = f" · valores de antes de dormir (hace {ago(now - t)})" if t else " · dormida: sin valores"
    elif t and now - t > ZBX_VALUE_OLD_S:
        tail = f" · <span class=warn>dato de hace {ago(now - t)}</span>"
    else:
        tail = ""
    return "Zabbix: " + " · ".join(parts) + tail


ZBX_STATUS_ES = {"pending": "primera lectura en curso", "no_token": "sin token",
                 "not_https": "la dirección no es https (el token viajaría sin cifrar): no se consulta",
                 "no_groups": "sin grupos configurados (OVERVIEW_ZABBIX_GROUPS): no se consulta"}


def zabbix_block(zv, machines, now):
    """The "Zabbix" section: one row per host of the configured groups, next to its machine's state and its watts."""
    if not zv:
        return ""
    e = html.escape
    st = zv["status"]
    if st in ZBX_STATUS_ES:
        return f"<h2>Zabbix</h2><p class=st>Zabbix: {ZBX_STATUS_ES[st]}</p>"
    if st == "no_groups_found":
        return f"<h2>Zabbix</h2><p class=st>Zabbix: ninguno de los {zv['groups_wanted']} grupos configurados existe o el token no lo ve.</p>"
    hosts = zv["hosts"]
    note = ""
    if st == "error":
        when = f": datos de hace {ago(zv['age_s'])}" if zv.get("age_s") is not None else ": sin datos todavía"
        note = f"<p class=st><span class=warn>Zabbix {ZBX_WHY_ES.get(zv.get('why'), 'no responde')}{when}</span></p>"
    elif zv["stale"]:
        note = f"<p class=st><span class=warn>Zabbix: dato viejo (de hace {ago(zv['age_s'])})</span></p>"
    bad = sum(1 for h in hosts.values() if h["n_problems"] or h["avail"] == "unavailable")
    head = (f"<h2>Zabbix · {len(hosts)} equipo{'' if len(hosts) == 1 else 's'} · {bad} con problemas o sin respuesta</h2>"
            f"<p class=st>Leído cada {ZBX_EVERY_S} s" + (f", el último hace {ago(zv['age_s'])}" if zv.get("age_s") is not None else "") +
            " · solo los grupos configurados · un valor viejo es de un agente dormido o caído, nunca de ahora</p>")
    if not hosts:
        return head + note
    rows = ""
    for host, h in hosts.items():
        m = h.get("machine")
        asleep = bool(m) and (machines.get(m) or {}).get("awake") is False
        if asleep:
            word = "<span class=dim>dormida (despertador)</span>"
        elif h.get("maint"):
            word = "en mantenimiento"
        else:
            word = {"available": "disponible", "unavailable": "<span class=warn>sin respuesta</span>"}.get(h["avail"], "desconocido")
        t = zbx_newest(h)
        old = bool(t) and now - t > ZBX_VALUE_OLD_S
        age = (f"hace {ago(now - t)}" if t else "—")
        age = f"<span class=dim>{age}</span>" if asleep else f"<span class=warn>{age}</span>" if old else age
        pw = h.get("power") or {}
        watts = f"≈ {pw['est_w']} W" if pw.get("est_w") is not None else "—"
        up = ago(h["uptime"]["v"]) if h.get("uptime") and not asleep else "—"
        probs = problems_text(h, asleep)
        if h["problems"]:
            probs += "".join(f"<div class=kv>{e(ZBX_SEV_ES.get(p['sev'], '?'))}: {e(p['name'])}</div>" for p in h["problems"][:3])
        vals = "".join(f"<td{' class=dim' if asleep or old else ''}>{x}</td>" for x in (pct(h.get("cpu")), pct(h.get("mem")), pct(h.get("disk")), gpu_text(h.get("gpu"))))
        rows += f"<tr><td>{e(h['name'])}</td><td>{word}</td>{vals}<td>{up}</td><td>{watts}</td><td>{probs}</td><td>{age}</td></tr>"
    return (head + note + "<div class=scroll><table><tr><th>Equipo</th><th>Estado</th><th>CPU</th><th>Memoria</th><th>Disco /</th><th>GPU</th>"
            "<th>Encendido</th><th>Consumo</th><th>Problemas</th><th>Dato</th></tr>" + rows + "</table></div>")


def machine_card(m, st, now, gh=None):
    e = html.escape
    awake = st["awake"]
    src, t0 = st.get("start_src"), st.get("start_t")
    if not awake:
        head = "dormida"
    elif t0 and src == "gate" and st.get("start_open"):
        head = f"despierta hace más de {ago(now - t0)} (el registro del gate no tiene cortes)"
    elif t0:
        head = f"despierta desde {at(t0)} (hace {ago(now - t0)})" + {
            "wol": " · probable: el último WOL" + (f" (el registro del gate no tiene cortes en las últimas {ago(now - gh['run']['start'])})"
                                                 if gh and gh.get("run") else "; la máquina no dio su dato"),
            "pedido": " · probable: el último pedido; la máquina no dio su dato"}.get(src, "")
    else:
        head = "despierta (sin dato de cuándo arrancó)"
    lines = [head]
    if st.get("last_wake"):
        when = f" hace {ago(now - st['last_wake_t'])}" if st.get("last_wake_t") else ""
        took = f", tardó {st['last_wake_took_s']} s" if st.get("last_wake_took_s") is not None else ""
        lines.append(f"último despertar{when}: {e(str(st['last_wake']))}{took}")
    if awake and t0 and src != "despertar" and not (src == "gate" and st.get("start_open")) and not (st.get("last_wake_t") and st.get("start_reason_t") == st["last_wake_t"]):
        wol = " · por WOL" if st.get("start_by_wol") else ""
        n = f" · {st['start_requests']} pedidos" if (st.get("start_requests") or 0) > 1 else ""
        if st.get("start_reason"):
            lines.append(f"motivo de inicio: {e(st['start_reason'])}{n}{wol}")
        elif st.get("start_by_wol"):
            lines.append("motivo de inicio: un WOL sin pedido anotado")
        else:
            lines.append("motivo de inicio: arranque sin pedido registrado (alarma propia, a mano o encendido)")
    ask_t = st.get("last_ask_t")
    in_start = bool(ask_t and awake and t0 and (st.get("start_requests") or 0) > 0 and ask_t <= t0 + 30)   # one of the start's requests
    if ask_t and not in_start and ask_t != st.get("last_wake_t"):
        lines.append(f"último pedido: hace {ago(now - st['last_ask_t'])} · {e(st['last_ask'])}")
    if st.get("last_wol_t") and not (awake and st.get("start_by_wol")):
        lines.append(f"último WOL: hace {ago(now - st['last_wol_t'])}")
    if not awake and st.get("seen") and st["seen"] < now - 60:
        lines.append(f"vista despierta por última vez hace {ago(now - st['seen'])}")
    if st.get("next_alarm") and not awake and st["next_alarm"] > now:
        lines.append("se despierta sola a las " + at(st["next_alarm"], "%H:%M"))
    pwt = st.get("power_wait") or {}
    if not awake and pwt.get("t") and now - pwt["t"] < POWER_WAIT_S:
        lines.append("<span class=warn>en espera por consumo</span>" + (f" (puesto {pwt['position']})" if pwt.get("position") else "") + f" desde hace {ago(now - pwt['t'])}")
    if awake and gh:
        lines += gpu_lines(gh, now)
    pw = st.get("power") or {}
    if pw.get("est_w") is not None:
        lines.append(f"consumo estimado ≈ {pw['est_w']} W" + (f" · {pw['source']}" if pw.get("source") else ""))
    zl = zabbix_line(st.get("zabbix"), awake, now)
    if zl:
        lines.append(zl)
    cls, word = machine_look(st, now, gh)
    return f"<div class='card {cls}'><b>{e(m)}</b> <span class=tag>{e(word)}</span>" + "".join(f"<div class=kv>{x}</div>" for x in lines) + "</div>"


# ---- the GPU machine's containers and models; the always-on machines (Permanente); the scheduled work (Tareas)
# Every state word sits next to its colour (a chip: a dot in the state's colour, the word in the text colour), so colour is never the only
# signal and every word keeps the page's text contrast. The models shelf: a bar per file, its length the file's size against the largest,
# filled when the file is in the card's memory now, an outline when it is on disk only (the door's mark: filled = on, ring = off).
CSS += """
.chip{white-space:nowrap}.chip::before{content:"";display:inline-block;width:.6rem;height:.6rem;border-radius:50%;background:var(--c,var(--line));
margin-right:.35rem;vertical-align:.02rem}.s-sleep.chip::before{background:transparent;box-shadow:inset 0 0 0 2px var(--sleep)}
.sub{color:var(--muted);font-size:.85rem}td .sub{display:block}
h3{font-size:.95rem;font-weight:500;margin:1rem 0 .3rem;color:var(--text)}
.shelf{display:grid;gap:.15rem}.m{display:grid;grid-template-columns:1rem minmax(0,1fr) 5.5rem;column-gap:.5rem;align-items:center;padding:.2rem 0;
border-bottom:1px solid var(--line)}.m .node{width:.7rem;height:.7rem;border-radius:50%;box-shadow:inset 0 0 0 2px var(--muted)}
.m.vram .node{background:var(--amber);box-shadow:none}.m.maybe .node{background:linear-gradient(90deg,var(--wake) 50%,transparent 50%);box-shadow:inset 0 0 0 2px var(--wake)}
.m .mn{overflow-wrap:anywhere}.m .ms{text-align:right;font-variant-numeric:tabular-nums;color:var(--muted)}
.m .bar{grid-column:2/4;height:.3rem;border-radius:2px;background:transparent}.m .bar i{display:block;height:100%;border-radius:2px;box-shadow:inset 0 0 0 1px var(--muted)}
.m.vram .bar i{background:var(--amber);box-shadow:none}.m.maybe .bar i{box-shadow:inset 0 0 0 1px var(--wake)}
.m .mw{grid-column:2/4;color:var(--muted);font-size:.85rem}
.units{list-style:none;margin:.4rem 0 0;padding:0}.units li{border-left:3px solid var(--c,var(--line));padding:.15rem 0 .15rem .5rem;margin:.25rem 0;
font-size:.9rem}.units li b{font-weight:500}.units .s-sleep{border-left-style:dashed}
.grid2{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(19rem,100%),1fr));gap:.8rem}.units li{overflow-wrap:anywhere}
@media (max-width:30rem){body{padding:1rem}td,th{padding-right:.4rem}}"""

SVC_LOOK = {"stopped": ("s-sleep", "parado"), "starting": ("s-wake", "arrancando"), "ready": ("s-on", "listo"), "busy": ("s-busy", "trabajando"),
            "stopping": ("s-wake", "apagándose"), "evicted": ("s-hold", "desalojado")}
STOP_ES = {"idle": "por inactividad", "evicted": "desalojado para dar lugar a otro", "off": "apagado por un bot", "released": "liberado",
           "batch_done": "terminó su tanda", "gate_stop": "parado fuera del gate", "other": "otro motivo"}
PLACE_TYPE_ES = {"steam": "juegos (Steam)", "resolve": "edición (Resolve)", "quake": "servidor Quake", "desktop": "escritorio", "other": "otro"}
INV_LEGEND = (("s-sleep", "parado o cerrado"), ("s-wake", "arrancando, apagándose o reiniciando"), ("s-on", "listo o abierto"), ("s-busy", "trabajando o en uso"),
              ("s-hold", "desalojado o congelado"), ("s-alert", "caído o sin contenedor"))
PERM_LEGEND = (("s-on", "activo o esperando su hora"), ("s-busy", "corriendo ahora"), ("s-wake", "arrancando o parando"),
               ("s-sleep", "no instalado"), ("s-alert", "falló, parado o sin datos"))
TASK_LEGEND = (("s-on", "bien"), ("s-busy", "corriendo"), ("s-sleep", "todavía no corrió"), ("s-alert", "falló o no puede enviar"))
RESULT_ES = {"ok": "bien", "send": "no se pudo enviar", "model": "falló el modelo", "fail": "falló", "timeout": "se pasó de tiempo",
             "skipped": "salteada", "nothing": "nada para hacer"}
SEND_ES = {"ok": "puede enviar", "no_bot": "sin bot", "no_route": "sin ruta al bot"}


def chip(cls, word):
    return f"<span class='chip {cls}'>{html.escape(word)}</span>"


def size_text(b):
    if b is None:
        return "?"
    return f"{b / 1e9:.1f} GB" if b >= 1e9 else f"{max(1, round(b / 1e6))} MB"


def when(t, now):
    """"dd/mm HH:MM (hace N)" for a past time, "HH:MM (en N)" for a future one."""
    if not t:
        return "—"
    return f"{at(t)} (hace {ago(now - t)})" if t <= now else f"{at(t, '%d/%m %H:%M')} (en {ago(t - now)})"


def image_cell(c, now):
    if not c.get("image"):
        return "—"
    made = c.get("created")
    look = place_build_look({"created": made, "current": c.get("current")}, now)
    age = f" <span class=sub>hecha hace {ago(now - made)}" + (" · hay una más nueva: recrearlo" if c.get("current") is False else "") + "</span>" if made else ""
    tag = f" <span class=sub>{html.escape(c['tag'])}</span>" if c.get("tag") else ""
    return build_ident("imagen " + html.escape(c["image"]), look) + tag + age


def place_look(c, live):
    st = c["state"]
    if st == "paused":
        return "s-hold", "congelado"
    if st == "running":
        return ("s-busy", "en uso") if live and ((live.get("viewers") or 0) > 0 or live.get("game_open")) else ("s-on", "abierto")
    if st == "restarting":
        return "s-wake", "reiniciando"
    if st == "dead" or c.get("oom"):
        return "s-alert", "caído" + (" (sin memoria)" if c.get("oom") else "")
    return "s-sleep", "cerrado"


def models_shelf(models, now):
    if not models:
        return "<p class=st>Sin archivos de modelos en las carpetas del gate.</p>"
    e = html.escape
    big = max((m["bytes"] or 0) for m in models) or 1
    order = sorted(models, key=lambda m: ({True: 0, None: 1, False: 2}[m["loaded"]], (m["services"] or ["~"])[0], m["name"]))
    rows = ""
    for m in order:
        cls, where = {True: ("vram", "en VRAM ahora"), None: ("maybe", "su servicio está arriba: carga el modelo que pida cada trabajo"),
                      False: ("disk", "en disco")}[m["loaded"]]
        if m["llm_pick"]:
            where += " · el que carga llm"
        width = max(1.5, round(100 * (m["bytes"] or 0) / big, 1))
        rows += (f"<div class='m {cls}'><span class=node></span><span class=mn>{e(m['name'])}</span><span class=ms>{size_text(m['bytes'])}</span>"
                 f"<span class=bar><i style='width:{width}%'></i></span><span class=mw>{e(', '.join(m['services']) or '?')} · {where}</span></div>")
    return f"<div class=shelf>{rows}</div>"


def inventory_block(d):
    """The GPU machine's containers (services and places) and models, from the gate's /host/inventory: read only while the machine is
    awake; asleep, the last one read is shown with its age."""
    inv = d.get("inventory")
    if not inv:
        return ""
    e, now = html.escape, d["ts"]
    head = f"<h2>Contenedores y modelos · {e(d.get('gpu_machine') or 'máquina GPU')}</h2>"
    data = inv.get("data")
    if not inv["live"]:
        if inv.get("machine_awake") is False:
            why = "la máquina duerme (no se la despierta para mirar)"
        elif inv.get("machine_awake") is None:
            why = "estado de la máquina desconocido (no se la consulta)"
        elif inv.get("code") in (403, 404):
            why = "el gate todavía no da el inventario (/host/inventory llega con la próxima instalación del gate)"
        else:
            why = "el gate no respondió el inventario"
        if not data:
            return head + f"<p class=st>Sin inventario: {why}.</p>"
        head += f"<p class=st><span class=warn>Lectura de hace {ago(now - inv['at'])}</span>: {why}. Lo de abajo es de entonces.</p>"
    if data.get("ok") is False and data.get("at"):
        head += f"<p class=st><span class=warn>Docker no respondió al gate en su última vuelta: la lista es de hace {ago(now - data['at'])}.</span></p>"
    live_places = {p.get("place"): p for p in ((d.get("gpu") or {}).get("places") or []) if isinstance(p, dict)} if inv["live"] else {}
    conts = data["containers"]
    by_name = {c["name"]: c for c in conts}
    rows = ""
    for n, sv in data["services"].items():
        c = by_name.get(n)
        if not c and sv["state"] == "stopped" and not sv.get("last_stop"):
            continue                               # a service of the gate's table that this host never created (not installed here)
        cls, word = SVC_LOOK[sv["state"]] if c else ("s-alert", "sin contenedor")
        if c and c.get("oom") and c["state"] != "running":
            cls, word = "s-alert", "lo mató la falta de memoria"
        since = when(sv["since"], now) if sv["state"] not in ("stopped", "evicted") else "—"
        ls = sv.get("last_stop")
        stop = f"{STOP_ES.get(ls['reason'], 'otro motivo')} · {when(ls['t'], now)}" if ls and ls.get("t") else "—"
        extra = f"<span class=sub>{sv['leases']} pedido{'' if sv['leases'] == 1 else 's'}</span>" if sv["leases"] else ""
        comfy = {True: "<span class=sub>ComfyUI cargado</span>", False: "<span class=sub>sin modelo cargado</span>"}.get(sv.get("comfy"), "")
        rows += f"<tr><td>{e(n)}</td><td>{chip(cls, word)}{extra}{comfy}</td><td>{since}</td><td>{image_cell(c, now) if c else '—'}</td><td>{stop}</td></tr>"
    body = (f"<p class=sub>Lectura del gate hace {ago(now - data['at'])} (la hace él solo cada minuto; esta página no le hace trabajar).</p>"
            if inv["live"] and data.get("at") else "") + legend(INV_LEGEND) + build_legend()
    if rows:
        body += ("<h3>Servicios</h3><div class=scroll><table><tr><th>Servicio</th><th>Estado</th><th>Desde</th><th>Imagen</th><th>Último paro</th></tr>"
                 + rows + "</table></div>")
    places = [c for c in conts if c["kind"] == "place"]
    if places:
        prow = ""
        for c in places:
            cls, word = place_look(c, live_places.get(c.get("place")))
            since = when(c["started"], now) if c["state"] in ("running", "paused") else (f"cerrado {when(c['finished'], now)}" if c.get("finished") else "nunca abierto")
            prow += (f"<tr><td>{e(c['name'])}</td><td>{e(c.get('account') or '—')}</td><td>{e(PLACE_TYPE_ES.get(c.get('type'), 'otro'))}</td>"
                     f"<td>{chip(cls, word)}</td><td>{since}</td><td>{image_cell(c, now)}</td></tr>")
        body += ("<h3>Escritorios (contenedores)</h3><div class=scroll><table><tr><th>Contenedor</th><th>Cuenta</th><th>Tipo</th><th>Estado</th><th>Desde</th><th>Imagen</th></tr>"
                 + prow + "</table></div>")
    other = [c for c in conts if c["kind"] == "other"]
    if other:
        orow = "".join(f"<tr><td>{e(c['name'])}</td><td>{chip(*(('s-on', 'corriendo') if c['state'] == 'running' else place_look(c, None)))}</td>"
                       f"<td>{image_cell(c, now)}</td></tr>" for c in other)
        body += "<h3>Otros contenedores</h3><div class=scroll><table><tr><th>Contenedor</th><th>Estado</th><th>Imagen</th></tr>" + orow + "</table></div>"
    ms = data["models"]
    inram = sum(1 for m in ms if m["loaded"])
    scan = f" · carpetas leídas hace {ago(now - data['models_at'])}" if data.get("models_at") else ""
    more = f" · {data['skipped']} archivo{'' if data['skipped'] == 1 else 's'} sin listar (nombre raro o más de la cuenta)" if data.get("skipped") else ""
    body += (f"<h3>Modelos · {len(ms)} en disco, {inram} en VRAM ahora</h3><p class=sub>Nombre y tamaño solamente{scan}{more}. "
             "Relleno: en la memoria de la placa; medio relleno azul: su servicio está arriba y elige el modelo en cada trabajo; contorno: solo en disco.</p>" + models_shelf(ms, now))
    return head + body


def unit_look(u, svc=None):
    """(class, word) of a unit; a timer is judged with its service (running now, the last run's result)."""
    if u.get("load") == "not-found":
        return "s-sleep", "no instalada"
    if u["name"].endswith(".timer"):
        if svc and svc.get("active") in ("activating", "active", "reloading"):
            return "s-busy", "corriendo ahora"
        if u.get("active") != "active":
            return "s-alert", "timer parado"
        if svc and svc.get("result") not in (None, "success"):
            return "s-alert", "la última corrida falló"
        return "s-on", "esperando su hora"
    a = u.get("active")
    if a == "active":
        return "s-on", "activo"
    if a in ("activating", "reloading"):
        return "s-wake", "arrancando"
    if a == "deactivating":
        return "s-wake", "parando"
    if a == "failed" or u.get("result") not in (None, "success"):
        return "s-alert", "falló"
    return "s-alert", "parado"


def unit_line(u, svc, now):
    e = html.escape
    cls, word = unit_look(u, svc)
    name = u["name"][:-6] if u["name"].endswith(".timer") else u["name"][:-8] if u["name"].endswith(".service") else u["name"]
    bits = []
    if u["name"].endswith(".timer"):
        if u.get("last_trigger"):
            res = (svc or {}).get("result")
            bits.append(f"última {when(u['last_trigger'], now)}" + ("" if res in (None, "success") else f" <span class=warn>({e(res)})</span>"))
        if u.get("next"):
            bits.append(f"próxima {when(u['next'], now)}")
    elif u.get("since") and u.get("load") != "not-found":
        bits.append(("activo desde " if u.get("active") == "active" else "desde ") + when(u["since"], now))
    if u.get("restarts"):
        bits.append(f"{u['restarts']} reinicio{'' if u['restarts'] == 1 else 's'}")
    le = (svc or {}).get("last_error") or u.get("last_error")
    if le and le.get("t") and now - le["t"] < 7 * 86400:
        txt = f"último error {when(le['t'], now)}: {e(le.get('result') or '?')}" + (f", código {le['status']}" if le.get("status") else "")
        bits.append(f"<span class=warn>{txt}</span>" if now - le["t"] < 86400 else txt)
    scope = " <span class=sub>(usuario)</span>" if u.get("scope") == "user" else ""
    return f"<li class='{cls}'><b>{e(name)}</b>{scope} {chip(cls, word)}" + (f"<div class=sub>{' · '.join(bits)}</div>" if bits else "") + "</li>"


def perm_card(label, v, d):
    """One always-on machine: what its push said (units, NFS) and, for the overview's own machine, what this page sees itself."""
    e, now = html.escape, d["ts"]
    data = v.get("data")
    items, bad = [], 0
    if label == "waker":       # what this page knows without any push: its own answers from the wake service and the power budget
        pr = d.get("probes") or {}
        items.append(f"<li class='{'s-on' if pr.get('wake') else 's-alert'}'><b>despertador</b> {chip(*(('s-on', 'contesta /estado') if pr.get('wake') else ('s-alert', 'no contesta /estado')))}</li>")
        if pr.get("power") is not None:
            items.append(f"<li class='{'s-on' if pr['power'] else 's-alert'}'><b>presupuesto de consumo</b> "
                         f"{chip(*(('s-on', 'contesta /power') if pr['power'] else ('s-alert', 'no contesta /power')))}</li>")
        zs = (d.get("zabbix") or {}).get("status")
        zw = f" · Zabbix: {e(ZBX_STATUS_ES.get(zs, {'ok': 'leído', 'error': 'con error', 'off': 'apagado'}.get(zs, zs or 'apagado')))}" if d.get("zabbix") else ""
        items.append(f"<li class=s-on><b>esta página</b> {chip('s-on', 'activa')}<div class=sub>desde {when(d.get('started'), now)}{zw}</div></li>")
        bad += sum(1 for x in items if "s-alert" in x[:20])
    if data:
        units = {u["name"]: u for u in data["units"]}
        for u in data["units"]:
            if u["name"].endswith(".service") and u["name"][:-8] + ".timer" in units:
                continue                           # shown inside its timer's line
            svc = units.get(u["name"][:-6] + ".service") if u["name"].endswith(".timer") else None
            line = unit_line(u, svc, now)
            bad += line.startswith("<li class='s-alert'")
            items.append(line)
        nf = data.get("nfs")
        if nf:
            act = nf.get("active")
            cls = "s-on" if act else "s-alert" if act is False else "s-sleep"
            cnt = f"{nf['exports']} exportacion{'' if nf['exports'] == 1 else 'es'} a {nf['clients']} cliente{'' if nf['clients'] == 1 else 's'}" if nf.get("exports") is not None else "exportaciones sin leer"
            items.append(f"<li class='{cls}'><b>NFS</b> {chip(cls, 'activo' if act else 'parado' if act is False else 'sin dato')}<div class=sub>{cnt}</div></li>")
            bad += act is False
    if v["stale"]:
        cls, word = ("s-alert", "sin datos recientes") if v.get("received") else (("s-alert", "el envío no llegó todavía") if v["configured"] else ("s-sleep", "envío sin configurar"))
    else:
        cls, word = ("s-alert", f"{bad} con problemas") if bad else ("s-on", "todo en marcha")
    meta = []
    if v.get("received"):
        meta.append(("dato de hace " if not v["stale"] else "<span class=warn>último dato hace ") + ago(v["age_s"]) + ("" if not v["stale"] else "</span>"))
    if data and data.get("up_s") is not None and not v["stale"]:
        meta.append(f"encendida hace {ago(data['up_s'])}")
    if not v.get("received"):
        meta.append("falta su envío de estado (status_push.py): sin él solo se ve lo que esta página mira por su cuenta" if label == "waker"
                    else "falta su envío de estado (status_push.py en esa máquina): esta página no la consulta")
    return (f"<div class='card {cls}'><b>{e(v['name'])}</b> <span class=tag>{e(word)}</span><div class=kv>{' · '.join(meta)}</div>"
            f"<ul class=units>{''.join(items)}</ul></div>")


def permanent_block(d):
    dv = d.get("drop") or {}
    if not dv:
        return ""
    return ("<h2>Permanente · las máquinas que nunca duermen</h2>" + legend(PERM_LEGEND) + "<div class=grid2>"
            + "".join(perm_card(k, v, d) for k, v in dv.items()) + "</div>")


def run_look(r, unit_svc):
    if unit_svc and unit_svc.get("active") in ("activating", "active"):
        return "s-busy", "corriendo"
    if not r.get("last_run"):
        return "s-sleep", "nunca corrió"
    if r.get("result") == "ok" and not r.get("rc"):
        return "s-on", "bien"
    return "s-alert", RESULT_ES.get(r.get("result"), r.get("result") or "falló")


def tasks_block(d):
    """Per worker the last run, next run and result; per bot its agenda (reminders pending, retrying, notices held for the person's next
    wake) and its job ledger (running, queued, cut, failed): all from the data machine's push, where those files live, so nothing here
    wakes the bots' machine."""
    e, now = html.escape, d["ts"]
    v = (d.get("drop") or {}).get("data")
    if v is None:
        return ""
    head = "<h2>Tareas · lo programado en la máquina de los datos</h2>"
    data = v.get("data")
    if not data:
        return head + "<p class=st>Sin datos: la máquina de los datos no envió su estado todavía (status_push.py). Esta página no la consulta.</p>"
    w = data.get("workers")
    if not w:
        return head + "<p class=st>El envío de la máquina de los datos no trae las tareas (workers: false en su status.json).</p>"
    note = f"<p class=st><span class=warn>Datos de hace {ago(v['age_s'])}: el envío no llega.</span></p>" if v["stale"] else ""
    if w.get("error"):
        note += f"<p class=st><span class=warn>El worker no se pudo leer ({e(w['error'])}).</span></p>"
    units = {u["name"]: u for u in data["units"]}
    body = legend(TASK_LEGEND)
    rows = ""
    for r in w["runs"]:
        tm, svc = units.get(f"aibridge-worker-{r['type']}.timer"), units.get(f"aibridge-worker-{r['type']}.service")
        cls, word = run_look(r, svc)
        dur = f"{ago(r['secs'])}" if r.get("secs") is not None else "—"
        wait = f"{r['waiting']}" if r.get("waiting") else "—"
        rows += (f"<tr><td>{e(r['type'])}</td><td>{e(r['stack'])}</td><td>{when(r['last_run'], now)}</td><td>{chip(cls, word)}"
                 + (f"<span class=sub>código {r['rc']}</span>" if r.get("rc") else "") + f"</td><td>{dur}</td>"
                 f"<td>{when((tm or {}).get('next'), now) if tm else '<span class=sub>sin timer fijo</span>'}</td><td>{wait}</td></tr>")
    tick = units.get("aibridge-worker-agenda.timer")
    if tick:
        ts = units.get("aibridge-worker-agenda.service")
        cls, word = unit_look(tick, ts)
        rows += (f"<tr><td>agenda</td><td><span class=sub>todos</span></td><td>{when(tick.get('last_trigger'), now)}</td><td>{chip(cls, word)}</td>"
                 f"<td>—</td><td>{when(tick.get('next'), now)}</td><td>—</td></tr>")
    if rows:
        body += ("<h3>Trabajos programados</h3><div class=scroll><table><tr><th>Tarea</th><th>Bot</th><th>Última corrida</th><th>Resultado</th>"
                 "<th>Duró</th><th>Próxima</th><th>Por entregar</th></tr>" + rows + "</table></div>")
    arow = ""
    for a in w["agenda"]:
        if a.get("problem"):
            cls, word = "s-alert", {"agenda_unreadable": "agenda ilegible", "local_missing": "falta su carpeta"}.get(a["problem"], a["problem"])
        elif a.get("send") in ("no_bot", "no_route") and (a.get("reminders") or 0) > 0:
            cls, word = "s-alert", SEND_ES[a["send"]]
        elif a.get("running"):
            cls, word = "s-busy", "corriendo"
        elif a.get("entries") is None:
            cls, word = "s-sleep", "sin leer todavía"
        else:
            cls, word = "s-on", "bien"
        cnt = lambda k: "—" if a.get(k) is None else str(a[k])
        held = "<span class=sub>no legible</span>" if a.get("notices") is None else cnt("notices")
        ent = "—" if a.get("entries") is None else f"{a['entries']}" + (f" <span class=sub>{a['paused']} en pausa</span>" if a.get("paused") else "")
        arow += (f"<tr><td>{e(a['stack'])}</td><td>{chip(cls, word)}</td><td>{ent}</td><td>{cnt('reminders')}</td><td>{cnt('retrying')}</td><td>{held}</td>"
                 f"<td>{when(a.get('next'), now)}</td><td>{e(SEND_ES.get(a.get('send'), '—'))}</td></tr>")
    if arow:
        body += ("<h3>Agenda por bot</h3><p class=sub>Recordatorios: los que todavía tienen hora. Retenidos: avisos que esperan a que la persona "
                 "le escriba al bot (se entregan al despertar por su mensaje). Solo cuentas, nunca el texto.</p>"
                 "<div class=scroll><table><tr><th>Bot</th><th>Estado</th><th>Entradas</th><th>Recordatorios</th><th>Reintentando</th><th>Retenidos</th>"
                 "<th>Próximo</th><th>Envío</th></tr>" + arow + "</table></div>")
    jrow = ""
    for j in w["jobs"]:
        if j.get("unreadable"):
            jrow += f"<tr><td>{e(j['stack'])}</td><td colspan=4><span class=sub>no legible para el usuario del worker</span></td></tr>"
            continue
        cell = lambda k, bad=False: ("—" if j.get(k) is None else f"<span class=warn>{j[k]}</span>" if bad and j[k] else str(j[k]))
        jrow += (f"<tr><td>{e(j['stack'])}</td><td>{cell('running')}</td><td>{cell('queued')}</td><td>{cell('cut_24h', True)}</td>"
                 f"<td>{cell('failed_24h', True)}</td></tr>")
    if jrow:
        body += ("<h3>Registro de trabajos por bot</h3><p class=sub>El registro (trabajos) vive en el espacio de cada persona, en la máquina de "
                 "de los datos: se lee sin despertar a la máquina de los bots.</p><div class=scroll><table><tr><th>Bot</th><th>Corriendo</th>"
                 "<th>En cola</th><th>Cortados (24 h)</th><th>Fallidos (24 h)</th></tr>" + jrow + "</table></div>")
    return head + note + body


def page(d):
    e = html.escape
    t = time.strftime("%H:%M:%S", time.localtime(d["ts"]))
    mapa = " · <a href=/mapa/ style='color:var(--amber)'>mapa</a>" if d.get("mapa") else ""
    body = f"<h1>Vista general</h1><p class=st>Actualizado {t} · se refresca cada 15 s · <a href=/overview.json style='color:var(--amber)'>JSON</a>{mapa}</p>"
    body += "<h2>Máquinas</h2>" + (legend(MACHINE_LEGEND) if d["machines"] else "")
    pw = d.get("power")
    if pw and pw.get("total_w") is not None:
        cap = f" de {pw['limit_w']} W permitidos (presupuesto {pw['budget_w']} W)" if pw.get("limit_w") is not None and pw.get("budget_w") is not None else ""
        hold = " · <span class=warn>al tope: no entra nada nuevo</span>" if pw.get("hold") else ""
        queue = f" · en cola: {e(', '.join(pw['queue']))}" if pw.get("queue") else ""
        room = ""
        if pw.get("limit_w") is not None:
            r = pw["limit_w"] - pw["total_w"]
            room = f" · quedan {r} W" if r >= 0 else f" · <span class=warn>pasado por {-r} W</span>"
        body += f"<p class=kv>Consumo estimado ≈ {pw['total_w']} W{cap}{room}{hold}{queue}</p>"
    if pw:
        other = [(n, v) for n, v in pw["machines"].items() if n not in d["machines"] and v.get("est_w") is not None]
        if other:
            body += "<p class=kv>Otras máquinas del presupuesto de consumo: " + " · ".join(f"{e(n)} ≈ {v['est_w']} W" for n, v in other) + "</p>"
    body += "<div class=grid>"
    gh = d.get("gpu_host")
    if gh is not None:
        gh = {**gh, "overview_host": (d.get("gpu") or {}).get("host") if isinstance((d.get("gpu") or {}).get("host"), dict) else {}}
    for m, st in d["machines"].items():
        body += machine_card(m, st, d["ts"], gh if m == d.get("gpu_machine") else None)
    body += "</div>"
    body += permanent_block(d)
    body += zabbix_block(d.get("zabbix"), d["machines"], d["ts"])
    bm, b = d.get("bots_machine"), d.get("bots")
    if bm:
        where = f" · {e(bm['name'])}" if bm.get("name") else ""
        if b:
            n = sum(1 for s in b["stacks"] if s["state"] in ("awake", "starting", "updating", "stopping"))
            turns = sum(1 for s in b["stacks"] if s["turn"])
            mem = f"<p class=kv>Memoria libre en la máquina: {round(b['mem_available_mb'] / 1024, 1)} GB</p>" if b.get("mem_available_mb") is not None else ""
            cap = f" (máximo {b['max_awake']})" if b.get("max_awake") is not None else ""
            body += (f"<h2>Bots{where} · {n} de {len(b['stacks'])} despiertos{cap}, {turns} con un turno en curso</h2>"
                     f"{legend(BOT_LEGEND)}{build_legend()}{mem}<div class=grid>" + "".join(bot_card(s, b.get("latest"), d["ts"]) for s in b["stacks"]) + "</div>")
            body += models_block(b.get("models") or {}, d["ts"])
        elif bm["awake"] is None:
            body += f"<h2>Bots{where}</h2><p class=st>La máquina de los bots: estado desconocido (el servicio que despierta las máquinas no la conoce o no responde; no se la consulta).</p>"
        elif not bm["awake"]:
            body += f"<h2>Bots{where}</h2><p class=st>La máquina de los bots está dormida (no se la despierta para mirar): cada bot se despierta solo cuando le escriben.</p>"
        else:
            body += f"<h2>Bots{where}</h2><p class=st>El servicio que despierta los bots no responde.</p>"
    body += tasks_block(d)
    g = d.get("gpu")
    if g and g.get("places") is not None:
        h = g.get("host") if isinstance(g.get("host"), dict) else {}
        body += (f"<h2>Escritorios · {g.get('running', 0)} prendidos, {g.get('watched', 0)} con alguien mirando</h2>"
                 f"<p class=kv>Máquina: CPU {h.get('cpu_pct', '…')}% · memoria {h.get('mem_used_gb', '?')}/{h.get('mem_total_gb', '?')} GB · placa {h.get('gpu_pct', '?')}% · "
                 f"video {round((num(h.get('vram_used_mb')) or 0) / 1024, 1)}/{round((num(h.get('vram_total_mb')) or 0) / 1024, 1)} GB</p>"
                 + (build_legend() if any(isinstance(p, dict) and isinstance(p.get("build"), dict) for p in g["places"]) else "") + "<div class=grid>")
        for p in g["places"]:
            cls = "watched" if p.get("running") and (p.get("viewers") or 0) > 0 else "on" if p.get("running") else ""
            if p.get("running"):
                who = f"{p.get('viewers') or 0} mirando" + (" · juego abierto" if p.get("game_open") else "") + (" · sonido" if p.get("sound") else "")
                left = f"se apaga en {p.get('closes_in_min')} min" if p.get("closes_in_min") is not None else ""
                res = f"CPU {p.get('cpu_pct', '?')}% · {p.get('mem_mb', '?')} MB · VRAM {p.get('vram_mb', '?')} MB"
                extra = (" · <span class=warn>avisado</span>" if p.get("warned") else "") + (" · retenido" if p.get("held") else "")
                prep = f"<div class=kv>shaders: {e(str((p.get('prep') or {}).get('name') or ''))} {(p.get('prep') or {}).get('pct', '')}%</div>" if p.get("prep") else ""
                pb = place_build_line(clean_build(p.get("build")), d["ts"])
                body += f"<div class='card {cls}'><b>{e(p['place'])}</b><div class=kv>{who}</div><div class=kv>{left}{extra}</div><div class=kv>{res}</div>{prep}{pb}</div>"
            else:
                why = {"idle": "apagado por inactividad", "person": "apagado por la persona"}.get(p.get("closed_reason") or "", "apagado")
                body += f"<div class='card'><b>{e(p['place'])}</b><div class=kv>{why}</div>{place_build_line(clean_build(p.get('build')), d['ts'])}</div>"
        body += "</div>"
        pr = g.get("profile") if isinstance(g.get("profile"), dict) else {}
        if pr:
            rt = {True: "con ray tracing", False: "sin ray tracing"}.get(pr.get("rt"), "ray tracing ?")
            body += (f"<p class=kv>Perfil: {e(str(pr.get('gpu', '?')))} · {e(str(pr.get('vram_gb', '?')))} GB de video · {rt} · driver {e(str(pr.get('driver', '?')))} · "
                     f"{e(str(pr.get('cpu', '?')))} ({e(str(pr.get('cores', '?')))} hilos) · {e(str(pr.get('ram_gb', '?')))} GB · "
                     f"disco de escritorios {e(str(pr.get('disk_free_gb', '?')))}/{e(str(pr.get('disk_gb', '?')))} GB libres</p>")
        inst = g.get("installed") if isinstance(g.get("installed"), dict) else {}
        rows = [(n, c) for n, c in sorted(inst.items()) if isinstance(c, dict) and c.get("games")]
        if rows:
            body += "<p class=kv>Juegos instalados: " + " · ".join(f"{e(str(n))} {e(str(c.get('games')))} ({e(str(c.get('gb')))} GB)" for n, c in rows) + "</p>"
        fits = [x for x in (g.get("games_fit") or []) if isinstance(x, dict)]
        if fits:
            body += "<p class=kv>Perfiles de juego en esta máquina: " + " · ".join(
                e(str(x.get("name", "?"))) + (" ✓" if x.get("fits") else " ✗ falta " + e(", ".join(str(m) for m in (x.get("missing") or []))))
                for x in fits) + "</p>"
    elif d.get("gpu_machine_awake") is None and d.get("gpu_machine"):
        body += "<h2>Escritorios</h2><p class=st>La máquina de los escritorios: estado desconocido (el servicio que despierta las máquinas no la conoce o no responde; no se la consulta).</p>"
    elif d.get("gpu_machine_awake") and (d.get("gpu_host") or {}).get("token") is False:
        body += "<h2>Escritorios</h2><p class=st>La máquina de los escritorios está despierta, pero esta página no tiene el token del host (gate-view.token o gate.token).</p>"
    elif d.get("gpu_machine_awake") and (d.get("gpu_host") or {}).get("code") in (401, 403) and (d.get("gpu_host") or {}).get("kind") == "view":
        body += "<h2>Escritorios</h2><p class=st>La máquina de los escritorios está despierta, pero el gate rechaza el token de lectura (revisar gate-view.token y GATE_VIEW_TOKEN).</p>"
    elif d.get("gpu_machine_awake") and (d.get("gpu_host") or {}).get("code") in (401, 403):
        body += "<h2>Escritorios</h2><p class=st>La máquina de los escritorios está despierta, pero el gate rechaza el token del host (revisar gate.token y GATE_HOST_TOKEN).</p>"
    elif d.get("gpu_machine_awake"):
        body += "<h2>Escritorios</h2><p class=st>La máquina de los escritorios está despierta, pero el gate no responde.</p>"
    else:
        body += "<h2>Escritorios</h2><p class=st>La máquina de los escritorios está dormida (no se la despierta para mirar).</p>"
    body += inventory_block(d)
    body += "<h2>Servidores de juego</h2>"
    for s in d["servers"]:
        if not s["up"]:
            body += f"<div class=card><b>{e(s['label'])}</b><div class=kv>no responde ({e(s['addr'])})</div></div>"
            continue
        humans, bots = s.get("humans") or 0, s.get("bots") or 0   # people only: bots (ping 0) never light the card
        more = f" · +{bots} bot{'' if bots == 1 else 's'}" if bots else ""
        body += (f"<div class='card{' watched' if humans else ' on'}'><b>{e(s['label'])}</b> <span class=kv>{e(str(s.get('name') or ''))}</span>"
                 f"<div class=kv>{e(str(s.get('map')))} · {humans}/{e(str(s.get('max')))} jugadores{more} · {e(s['addr'])}</div>")
        if s.get("players"):
            body += "<table><tr><th>Jugador</th><th>Puntos</th><th>Ping</th></tr>" + "".join(
                f"<tr><td>{e(pl['name'])}{' (bot)' if pl.get('bot') else ''}</td><td>{pl['score']}</td><td>{pl['ping'] if pl['ping'] is not None else ''}</td></tr>"
                for pl in s["players"]) + "</table>"
        body += "</div>"
    return f"<!doctype html><html lang=es><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><meta http-equiv=refresh content=15><title>Vista general</title><style>{CSS}</style></head><body>{body}</body></html>"


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        if path == "/mapa":
            return self._send(301, b"", "text/plain", {"Location": "/mapa/"})
        if path == "/mapa/state.json":
            if not MAPA_MAP:
                return self._send(404, b"not found", "text/plain")
            return self._send(200, json.dumps(mapa_state()).encode(), "application/json")
        if path.startswith("/mapa/"):
            f = mapa_file(path[len("/mapa/"):])
            if f is None:
                return self._send(404, b"not found", "text/plain")
            fh, size, ctype = f
            with fh:
                self._send(200, b"", ctype, {"Content-Length": str(size)}, cache="no-cache")
                left = size                 # the size checked at open: a file that grows meanwhile never sends more than announced
                while left > 0:
                    chunk = fh.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            return
        if path not in ("/", "/overview.json"):
            return self._send(404, b"not found", "text/plain")
        d = collect()
        if path == "/overview.json":
            return self._send(200, json.dumps(d).encode(), "application/json")
        return self._send(200, page(d).encode(), "text/html; charset=utf-8")

    def _send(self, code, body, ctype, extra=None, cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        if "Content-Length" not in (extra or {}):
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)


def main():
    host, _, port = LISTEN.rpartition(":")
    srv = ThreadingHTTPServer((host, int(port)), H)
    print(f"overview on {LISTEN}", flush=True)
    if DROP_LISTEN:     # the always-on machines' status pushes: POST /drop/<label> only, on its own port (never the page's)
        dh, _, dp = DROP_LISTEN.rpartition(":")
        drop = DropServer((dh, int(dp)), DropHandler)
        threading.Thread(target=drop.serve_forever, daemon=True).start()
        print(f"drop on {DROP_LISTEN}", flush=True)
    if ZBX_URL:
        threading.Thread(target=zbx_loop, daemon=True).start()     # the only caller of Zabbix: one read every ZBX_EVERY_S
    srv.serve_forever()


if __name__ == "__main__":
    main()
