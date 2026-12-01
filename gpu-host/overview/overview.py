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
    remembered and /state is asked again only every 10 min). The view token reads only those four: the page can drop the host token. A start is matched with the wake requests and the last WOL to say why the
    machine started, or that nobody asked for it;
  - the bots' waker (aibridge/ops/wake/waker.py, "overview" in its stacks.json) at OVERVIEW_STACKS_URL (http://<bots host>:<port>/__wake/all):
    every Hermes stack's state (asleep, awake, starting...), idle time, a turn running, the person's last turn, the next cron wake and the
    short image id with its build (rev, when it was built, since when the stack runs it, against the newest deployed one: a build older
    than BUILD_OLD_S or behind the newest is marked), from the waker's last tick; and the "Modelos" block: per bot the model level
    ops/degraded_level.py predicts (N0 normal .. N4 sin modelo, absolute tiers), since when, the model expected to answer, why, and what
    it would be if NVIDIA fell (operator only: nobody else is told anything). Skipped while OVERVIEW_STACKS_MACHINE sleeps (never woken
    to look). Only the client address the waker allows gets an answer;
  - each game server in OVERVIEW_GAME_SERVERS ("name=host:port,..."), Quake III protocol (getstatus): map, players, score, ping (ping 0 is
    one of the server's own bots: counted apart, never as a person).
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
import html, json, math, os, re, socket, threading, time, urllib.error, urllib.request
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
BUILD_OLD_S = 7 * 86400     # a running build older than this is marked (after_batch alerts on the same age)
LEVELS = {0: "normal", 1: "suplente", 2: "reducido", 3: "casa", 4: "sin modelo"}
REASON_ES = {"main": "su modelo principal", "main-down": "el principal está caído", "main-avoided": "el principal está en incidente o mantenimiento",
             "main-no-key": "sin clave para el principal", "main-key-rejected": "la clave del principal fue rechazada",
             "main-quota": "el principal sin cuota", "main-home-off": "el modelo de casa está apagado", "main-unknown-provider": "proveedor desconocido",
             "nothing-left": "nada puede contestar", "no-chain": "sin modelos configurados", "no-config": "no se pudo leer su configuración"}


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
                            "reason": r["reason"] if r.get("reason") in REASON_ES else None, "stale": r.get("stale") is not False,
                            "explore": r.get("explore") is True, "held": isinstance(r.get("pending"), dict),
                            "nvidia_level": hl if hl in LEVELS else None,
                            "nvidia_expected": h["expected"][:60] if isinstance(h.get("expected"), str) else None}
    return out


def clean_build(b):
    """A place's build from the gate: {image, created, since, started, current}, each of the expected type, or None."""
    if not isinstance(b, dict):
        return None
    return {"image": text_or_none(b.get("image"), HEX_RE, 12), "created": num(b.get("created")), "since": num(b.get("since")),
            "started": num(b.get("started")), "current": b.get("current") if isinstance(b.get("current"), bool) else None}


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
CACHE = {"thermal": None, "thermal_at": 0, "run": None, "state_refused_at": 0}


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
    with ThreadPoolExecutor(max_workers=4) as pool:
        ov = pool.submit(fetch, base + "/host/overview", token)
        mt = pool.submit(get_json, base + "/host/maintenance", token)
        th = pool.submit(gate_thermal, token)
        st = pool.submit(gate_state, token)
        code, overview = ov.result()
        state, maint, thermal = st.result(), mt.result(), th.result()
    last = thermal["rows"][-1] if thermal and thermal["rows"] else None
    return {"token": True, "kind": kind, "code": code, "overview": overview, "state": state,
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


def collect():
    out = {"ts": int(time.time()), "machines": {}, "gpu": None, "gpu_machine": GATE_MACHINE, "gpu_host": None, "bots": None, "servers": [], "power": None}
    asks = {}
    with ThreadPoolExecutor(max_workers=min(24, 4 + len(SERVERS))) as pool:
        games = [(name, addr, pool.submit(q3_status, addr)) for name, addr in SERVERS]   # all along, they never depend on a machine's state
        power = pool.submit(get_json, POWER, None, POWER_S) if POWER else None          # this machine's own service: never wakes anything
        wake = pool.submit(get_json, WAKE, None, WAKE_S).result() or {}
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
        for name, addr, f in games:
            st = f.result()
            out["servers"].append({"label": name, "addr": addr, "up": st is not None, **(st or {})})
    for m, st in out["machines"].items():
        gh = out["gpu_host"] if m == GATE_MACHINE else None
        st.update(start_of(st, asks.get(m, []), gh.get("run") if gh else None, out["ts"]))
        pw = (out["power"] or {}).get("machines", {}).get(m)
        st["power"] = pw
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
    """The "Modelos" table: per bot its predicted level, since when, the model expected to answer, why, and the NVIDIA case."""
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
                 f"<td>{e(r['expected'] or '—')}{' · rota (explore)' if r['explore'] else ''}</td><td>{e(REASON_ES.get(r['reason'], '?'))}</td>"
                 f"<td>{lvl(r['nvidia_level'])}{' · ' + e(r['nvidia_expected']) if r['nvidia_expected'] else ''}</td></tr>")
    stale = any(r["stale"] for r in m.values())
    note = "<p class=st><span class=warn>Dato vencido: degraded_level.py no corrió en los últimos 15 min (sin datos).</span></p>" if stale else ""
    return ("<h2>Modelos · nivel previsto por bot (solo para vos: no se avisa ni se restringe nada)</h2>" + note +
            "<table><tr><th>Bot</th><th>Nivel</th><th>Desde</th><th>Contestaría</th><th>Motivo</th><th>Si cae NVIDIA</th></tr>" + rows + "</table>")


def place_build_line(b, now):
    """A place's image: "imagen <id> (hecha hace N d) · desde dd/mm", marked when a newer build waits or it is older than BUILD_OLD_S."""
    if not b or not b.get("image"):
        return ""
    made = b.get("created")
    age = f" (hecha hace {ago(now - made)})" if made else ""
    if made and now - made > BUILD_OLD_S:
        age = f" (<span class=warn>hecha hace {ago(now - made)}</span>)"
    since = f" · desde {at(b['since'])}" if b.get("since") else ""
    newer = " · <span class=warn>hay una imagen más nueva: recrearlo cerrado</span>" if b.get("current") is False else ""
    return f"<div class=kv>{build_ident('imagen ' + html.escape(b['image']), place_build_look(b, now))}{age}{since}{newer}</div>"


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
    cls, word = machine_look(st, now, gh)
    return f"<div class='card {cls}'><b>{e(m)}</b> <span class=tag>{e(word)}</span>" + "".join(f"<div class=kv>{x}</div>" for x in lines) + "</div>"


def page(d):
    e = html.escape
    t = time.strftime("%H:%M:%S", time.localtime(d["ts"]))
    body = f"<h1>Vista general</h1><p class=st>Actualizado {t} · se refresca cada 15 s · <a href=/overview.json style='color:var(--amber)'>JSON</a></p>"
    body += "<h2>Máquinas</h2>" + (legend(MACHINE_LEGEND) if d["machines"] else "")
    pw = d.get("power")
    if pw and pw.get("total_w") is not None:
        cap = f" de {pw['limit_w']} W permitidos (presupuesto {pw['budget_w']} W)" if pw.get("limit_w") is not None and pw.get("budget_w") is not None else ""
        hold = " · <span class=warn>al tope: no entra nada nuevo</span>" if pw.get("hold") else ""
        queue = f" · en cola: {e(', '.join(pw['queue']))}" if pw.get("queue") else ""
        body += f"<p class=kv>Consumo estimado ≈ {pw['total_w']} W{cap}{hold}{queue}</p>"
    body += "<div class=grid>"
    gh = d.get("gpu_host")
    if gh is not None:
        gh = {**gh, "overview_host": (d.get("gpu") or {}).get("host") if isinstance((d.get("gpu") or {}).get("host"), dict) else {}}
    for m, st in d["machines"].items():
        body += machine_card(m, st, d["ts"], gh if m == d.get("gpu_machine") else None)
    body += "</div>"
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
        path = self.path.split("?", 1)[0]
        if path not in ("/", "/overview.json"):
            return self._send(404, b"not found", "text/plain")
        d = collect()
        if path == "/overview.json":
            return self._send(200, json.dumps(d).encode(), "application/json")
        return self._send(200, page(d).encode(), "text/html; charset=utf-8")

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)


def main():
    host, _, port = LISTEN.rpartition(":")
    srv = ThreadingHTTPServer((host, int(port)), H)
    print(f"overview on {LISTEN}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
