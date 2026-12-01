#!/usr/bin/env python3
"""Offline checks for overview.py: a fake wake service, a fake power budget, a fake bots' waker (/__wake/all), a fake gate and a fake
Quake III server, all on 127.0.0.1. Checks that the bots' machine and the GPU machine are never asked while they sleep, that every answer is
reduced to the fields the page shows, that every name is escaped, the start of a machine (the gate's heat log, what the machine told the
wake service, the last WOL) matched with its wake requests, the GPU machine's card (heat, VRAM, limit, services, blocked, maintenance,
self-check), the estimated watts, each card's state colour with its word and legend (and their contrast), and the page's Spanish texts.
Run: python3 -I overview_selftest.py"""
import importlib.util, json, os, socket, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, got, want=True):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        fails.append(name)


NOW = int(time.time())
WAKE = {"bots": {"despierta": True, "visto": NOW, "proxima": None, "motivos": [],
                 "ultimo_despertar": {"t": NOW - 600, "motivo": "telegram:demo-a", "pedidos": 1, "tardo_s": 6}},
        "gpu": {"despierta": False, "visto": NOW - 3600, "proxima": NOW + 7200, "motivos": []}}
BOTS = {"ts": NOW, "mem_available_mb": 6144, "max_awake": 6, "awake": 2, "stacks": [
    {"name": "demo-a", "state": "awake", "web": False, "brain": True, "seen_s": 4, "idle_s": 30, "last_human_s": 40, "turn": True,
     "web_in_use": False, "busy": ["un turno del agente", "procesos en segundo plano"], "always": True, "always_suspended": False,
     "warm": True, "image": "c8bb2d3e348a", "update_pending": True, "next_cron_s": None, "chat": "SECRET CHAT TEXT"},
    {"name": "demo-b", "state": "asleep", "web": False, "brain": False, "seen_s": 400, "idle_s": None, "last_human_s": 7200,
     "turn": False, "web_in_use": False, "busy": [], "always": False, "always_suspended": False, "warm": False,
     "image": "<script>x</script>", "update_pending": False, "next_cron_s": 1800},
    {"name": "<b>demo-c</b>", "state": "hacked", "idle_s": "12", "turn": "yes", "busy": "x"},
    "not a row"]}
HITS = {"wake": 0, "bots": 0, "gate": 0}
ROUTES = {}      # path -> (code, data): the later sections' fake gate and power budget
AUTH = []        # (path, Authorization) of every request to ROUTES


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p in ROUTES:
            HITS[p] = HITS.get(p, 0) + 1; AUTH.append((self.path, self.headers.get("Authorization")))
            code, data = ROUTES[p]
            b = json.dumps(data).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
            self.end_headers(); self.wfile.write(b); return
        if p == "/estado":
            HITS["wake"] += 1; data = WAKE
        elif p == "/__wake/all":
            HITS["bots"] += 1; data = BOTS
        elif p == "/host/overview":
            HITS["gate"] += 1; data = {"places": [], "host": {}}
        elif p.startswith("/slow"):   # a service that hangs (everything-down timing check)
            HITS["slow"] = HITS.get("slow", 0) + 1; time.sleep(6); data = {}
        else:
            self.send_response(404); self.end_headers(); return
        b = json.dumps(data).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)


srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake); srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()
P = srv.server_address[1]

# a fake Quake III server: one statusResponse with two players (colour codes in one name)
udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); udp.bind(("127.0.0.1", 0))
def q3():
    while True:
        try:
            data, addr = udp.recvfrom(2048)
        except OSError:
            return
        if data.startswith(b"\xff\xff\xff\xffgetstatus"):
            udp.sendto(b"\xff\xff\xff\xffstatusResponse\n\\mapname\\q3dm17\\sv_hostname\\LAN\\sv_maxclients\\8\n"
                       b"12 35 \"^1Ra^7ven\"\n-1 0 \"bot\"\n", addr)
threading.Thread(target=q3, daemon=True).start()

os.environ.update({"OVERVIEW_WAKE_URL": f"http://127.0.0.1:{P}/estado", "OVERVIEW_POWER_URL": f"http://127.0.0.1:{P}/power", "OVERVIEW_STACKS_URL": f"http://127.0.0.1:{P}/__wake/all",
                   "OVERVIEW_STACKS_MACHINE": "bots", "OVERVIEW_GATE_URL": "", "OVERVIEW_GAME_SERVERS": f"quake=127.0.0.1:{udp.getsockname()[1]},muerto=127.0.0.1:9"})
spec = importlib.util.spec_from_file_location("overview", os.path.join(HERE, "overview.py"))
ov = importlib.util.module_from_spec(spec); spec.loader.exec_module(ov)

# ---- machine awake: the waker is asked, its answer cleaned
d = ov.collect()
check("the waker is asked while its machine is awake", HITS["bots"], 1)
b = d["bots"]
check("rows that are not stacks are dropped", [s["name"] for s in b["stacks"]], ["demo-a", "demo-b", "<b>demo-c</b>"])
a = b["stacks"][0]
check("a turn, always, warm, a pending update and the short image come through", (a["turn"], a["always"], a["warm"], a["update_pending"], a["image"]),
      (True, True, True, True, "c8bb2d3e348a"))
check("fields the page does not show are dropped (never chat content)", "chat" in a or "SECRET" in json.dumps(d), False)
check("host numbers", (b["mem_available_mb"], b["max_awake"]), (6144, 6))
check("an image id that is not hex is dropped", b["stacks"][1]["image"], None)
c = b["stacks"][2]
check("an unknown state, a string number, a string flag and a string busy list are neutralised",
      (c["state"], c["idle_s"], c["turn"], c["busy"]), ("unknown", None, False, []))
m = d["machines"]["bots"]
check("the wake service's last wake: reason, when, how long", (m["last_wake"], m["last_wake_t"], m["last_wake_took_s"]), ("telegram:demo-a", NOW - 600, 6))
check("the next alarm of a sleeping machine", d["machines"]["gpu"]["next_alarm"], NOW + 7200)

# ---- Quake: players and colour codes
q = d["servers"][0]
check("the game server answers with map, max and players", (q["up"], q["map"], q["max"], len(q["players"])), (True, "q3dm17", "8", 2))
check("Quake colour codes stripped, score and ping read", q["players"][0], {"name": "Raven", "score": 12, "ping": 35, "bot": False})
check("ping 0 is a bot: counted apart from the people", (q["players"][1]["bot"], q["humans"], q["bots"]), (True, 1, 1))
check("the GPU host's name is in the data (empty when unset)", d["gpu_machine"], "")
check("a server that does not answer is down", d["servers"][1]["up"], False)

# ---- the page
h = ov.page(d)
check("bots heading with counts, machine and cap", "Bots · bots · 1 de 3 despiertos (máximo 6), 1 con un turno en curso" in h)
check("free memory line", "Memoria libre en la máquina: 6.0 GB" in h)
check("a turn shows as running, with the other busy reasons", "turno en curso" in h and "ocupado: procesos en segundo plano" in h)
check("always-on, warm, image and pending update", "despierto · siempre prendido · tibio" in h and "imagen c8bb2d3e348a" in h and "actualización pendiente" in h)
check("asleep stack: last chat, next cron and a stale snapshot", "dormido" in h and "última charla hace 2 h" in h and "próximo cron en 30 min" in h
      and "dato de hace 7 min" in h)
check("every stack name is escaped", "<b>demo-c</b>" not in h and "&lt;b&gt;demo-c&lt;/b&gt;" in h)
check("no raw script from another service", "<script>" in h, False)
check("machine card: last wake with time and duration", "último despertar hace 10 min: telegram:demo-a, tardó 6 s" in h)
check("machine card: a sleeping machine's own alarm", "se despierta sola a las " + time.strftime("%H:%M", time.localtime(NOW + 7200)) in h)
check("players listed", "Raven" in h and "q3dm17" in h)
check("people counted apart from bots, bots marked in the table", "q3dm17 · 1/8 jugadores · +1 bot ·" in h and "<td>bot (bot)</td>" in h)
check("a server with a person is highlighted", "<div class='card watched'><b>quake</b>" in h)
only_bots = ov.page({**d, "servers": [{"label": "solo", "addr": "a:1", "up": True, "map": "m", "max": "8", "humans": 0, "bots": 3,
                                        "players": [{"name": "Sarge", "score": 0, "ping": 0, "bot": True}] * 3}]})
check("only bots: 0 people, +3 bots, never highlighted as played", "m · 0/8 jugadores · +3 bots" in only_bots and "class='card watched'><b>solo" not in only_bots
      and "class='card on'><b>solo" in only_bots)

# ---- machine asleep: the waker is NOT asked, the page says why
WAKE["bots"]["despierta"] = False
before = HITS["bots"]
d = ov.collect()
check("the bots' machine asleep: the waker is never asked", HITS["bots"], before)
check("no bots data then", d["bots"], None)
check("the page says it is asleep and not woken", "La máquina de los bots está dormida (no se la despierta para mirar)" in ov.page(d))

# ---- machine awake but the waker does not answer
WAKE["bots"]["despierta"] = True
ov.STACKS = f"http://127.0.0.1:{P}/nothing"
d = ov.collect()
check("an awake machine whose waker does not answer", "El servicio que despierta los bots no responde." in ov.page(d))

# ---- without OVERVIEW_STACKS_URL nothing about bots, nothing asked
ov.STACKS = ""
before = HITS["bots"]
d = ov.collect()
check("no URL: no bots section, nothing asked", (d["bots_machine"], "<h2>Bots" in ov.page(d), HITS["bots"]), (None, False, before))

# ---- a named machine the wake service does not list: unknown, never asked
ov.STACKS = f"http://127.0.0.1:{P}/__wake/all"
ov.STACKS_MACHINE = "ghost"
ov.GATE, ov.GATE_MACHINE = f"http://127.0.0.1:{P}", "phantom"
tok = os.path.join(tempfile.mkdtemp(prefix="overview-selftest-"), "token")
try:
    open(tok, "w").write("x"); ov.TOKEN_FILE = tok
    before = dict(HITS)
    d = ov.collect()
finally:
    os.remove(tok)
check("a machine missing from the wake data: unknown, the waker and the gate are not asked",
      (d["bots_machine"], d["gpu_machine"], d["gpu_machine_awake"], d["bots"], d["gpu"], HITS["bots"] - before["bots"], HITS["gate"] - before["gate"]),
      ({"name": "ghost", "awake": None}, "phantom", None, None, None, 0, 0))
h = ov.page(d)
check("the page says the state is unknown, for the bots and the desktops",
      "La máquina de los bots: estado desconocido" in h and "La máquina de los escritorios: estado desconocido" in h)
ov.STACKS_MACHINE, ov.GATE, ov.GATE_MACHINE, ov.TOKEN_FILE = "bots", "", "", ""

# ---- everything down or hanging: the whole collect stays well under 5 s (queries run at the same time)
silent = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); silent.bind(("127.0.0.1", 0))   # bound, never answers
saved = (ov.WAKE, ov.STACKS, ov.STACKS_MACHINE, ov.GATE, ov.GATE_MACHINE, ov.TOKEN_FILE, ov.SERVERS)
tok = os.path.join(tempfile.mkdtemp(prefix="overview-selftest-"), "token")
try:
    open(tok, "w").write("x")
    ov.WAKE, ov.STACKS, ov.STACKS_MACHINE = f"http://127.0.0.1:{P}/slow/estado", f"http://127.0.0.1:{P}/slow/all", ""
    saved_power, ov.POWER = ov.POWER, f"http://127.0.0.1:{P}/slow/power"
    ov.CACHE.update(thermal=None, thermal_at=0, state_refused_at=0)
    ov.GATE, ov.GATE_MACHINE, ov.TOKEN_FILE = f"http://127.0.0.1:{P}/slow", "", tok
    ov.SERVERS = [[f"s{i}", f"127.0.0.1:{silent.getsockname()[1]}"] for i in range(6)]
    t0 = time.monotonic(); d = ov.collect(); took = time.monotonic() - t0
finally:
    os.remove(tok)
    ov.WAKE, ov.STACKS, ov.STACKS_MACHINE, ov.GATE, ov.GATE_MACHINE, ov.TOKEN_FILE, ov.SERVERS = saved
    ov.POWER = saved_power
check("everything hanging: the wake service, the power budget, the waker, the gate (4 asks) and six silent game servers in under 4.5 s",
      (took < 4.5, d["machines"], d["bots"], d["gpu"], [s["up"] for s in d["servers"]]), (True, {}, None, None, [False] * 6))
print(f"     (took {took:.1f} s)")
t0 = time.monotonic(); r = ov.q3_status("127.0.0.1:9"); took = time.monotonic() - t0
check("a closed port fails at once (the socket is connected)", (r, took < 0.5), (None, True))

# ---- helpers
check("ago()", [ov.ago(x) for x in (5, 89, 90, 3599, 5400, 172799, 172800)], ["5 s", "89 s", "2 min", "60 min", "2 h", "48 h", "2 d"])
check("clean_bots on junk", (ov.clean_bots(None), ov.clean_bots({"stacks": "x"}), ov.clean_bots([])), (None, None, None))

# ---- the HTTP side: the page and the JSON
ov.STACKS = f"http://127.0.0.1:{P}/__wake/all"
web = ThreadingHTTPServer(("127.0.0.1", 0), ov.H); web.daemon_threads = True
threading.Thread(target=web.serve_forever, daemon=True).start()
with urllib.request.urlopen(f"http://127.0.0.1:{web.server_address[1]}/overview.json", timeout=10) as r:
    j = json.loads(r.read())
check("/overview.json carries the bots", [s["name"] for s in j["bots"]["stacks"]][:2], ["demo-a", "demo-b"])
with urllib.request.urlopen(f"http://127.0.0.1:{web.server_address[1]}/", timeout=10) as r:
    check("/ is the page, no-store", ("Vista general" in r.read().decode(), r.headers.get("Cache-Control")), (True, "no-store"))
try:
    urllib.request.urlopen(f"http://127.0.0.1:{web.server_address[1]}/x", timeout=10); code = 200
except urllib.error.HTTPError as e:
    code = e.code
check("anything else is 404", code, 404)

dp = {**d, "gpu": {"running": 0, "watched": 0, "host": {}, "places": [],
       "profile": {"gpu": "RTX <3060>", "vram_gb": 8.0, "rt": True, "driver": "595", "cpu": "Ryzen", "cores": 12, "ram_gb": 31, "disk_gb": 586, "disk_free_gb": 380},
       "installed": {"herkos": [{"name": "Quake <III>", "gb": 0.5}, {"name": "Control", "gb": 42}]}, "games_fit": [{"name": "Control", "fits": False, "missing": ["ray tracing"]}]}}
dp["gpu"] = ov.installed_counts(dp["gpu"])
hp = ov.page(dp)
check("the page shows the machine's profile, how many games each place has (never which: the page has no login) and which games fit, escaped",
      "con ray tracing" in hp and "RTX &lt;3060&gt;" in hp and "herkos 2 (42.5 GB)" in hp and "Quake" not in hp and "Control ✗ falta ray tracing" in hp and "<3060>" not in hp, True)
check("the JSON of the page carries counts only too", dp["gpu"]["installed"], {"herkos": {"games": 2, "gb": 42.5}})

# ==== machine cards: when and why a machine started, the GPU machine's own facts, the estimated watts ====
G = f"http://127.0.0.1:{P}/g"
tokdir = tempfile.mkdtemp(prefix="overview-selftest-")
tok = os.path.join(tokdir, "token"); open(tok, "w").write("host-token")
ov.WAKE, ov.STACKS, ov.STACKS_MACHINE, ov.SERVERS = f"http://127.0.0.1:{P}/estado2", "", "", []
ov.GATE, ov.GATE_MACHINE, ov.TOKEN_FILE, ov.POWER = G, "aishur", tok, f"http://127.0.0.1:{P}/power"
START = NOW - 1800                                 # the gate's heat log: up 2 h ago to 1 h 40 min ago, a sleep, up again 30 min ago
ROWS = [{"t": NOW - 7200 + 60 * k, "gpu_c": 40.0, "gpu_w": 20.0, "cpu_c": 45.0, "level": "ok", "throttle": ""} for k in range(21)] + \
       [{"t": START + 60 * k, "gpu_c": 61.0, "gpu_w": 74.6, "cpu_c": 55.0, "level": "ok", "throttle": ""} for k in range(30)]
ROWS[-1]["t"] = NOW - 20
STIT = "hernik:stt (desde 192.0.2.64)"
WAKE2 = {"pve4": {"despierta": True, "visto": NOW, "proxima": None, "motivos": [], "ultimo_wol": NOW - 666,
                  "ultimo_despertar": {"t": NOW - 660, "motivo": "operador:pruebas (desde 192.0.2.144)", "pedidos": 1, "tardo_s": 6}},
         "aishur": {"despierta": True, "visto": NOW, "proxima": None, "ultimo_wol": START - 50,
                    "motivos": [{"t": NOW - 18000, "motivo": "puerta (desde 192.0.2.65)"}, {"t": START - 60, "motivo": STIT},
                                {"t": START - 40, "motivo": STIT}, {"t": "x", "motivo": "junk"}, "junk"]}}
POWER = {"total_w": 180, "budget_w": 600, "limit_w": 510, "release_w": 450, "hold": False, "queue": [], "at": NOW,
         "machines": {"pve4": {"state": "awake", "est_w": 40, "source": "table"}, "aishur": {"state": "working", "est_w": 140, "source": "gpu 75 W"},
                      "x": {"state": "<b>", "est_w": "9", "source": "<script>alert(1)</script>"}}}
GSTATE = {"gpu": {"name": "RTX", "limit_w": 130.0, "default_w": 170.0, "min_w": 100, "max_w": 170, "free_mb": 6144, "draw_w": 74.6},
          "blocked": "vr", "maintenance": {"until": NOW + 1800, "why": "pruebas <x>", "owner": "operator"}, "up_s": 86400,
          "services": {"llm": {"port": 8630, "running": True, "leases": 2, "mode": "interactive", "idle_left_s": 300},
                       "stt": {"port": 8620, "running": False, "leases": 0, "mode": None, "idle_left_s": None},
                       "<bad>": {"running": True, "leases": 1}},
          "selfcheck": {"verdict": "degraded", "reasons": ["ratio_low"], "age_s": 60, "driver": "595.1", "extra_cost_pct": 12}}
ROUTES.update({"/estado2": (200, WAKE2), "/power": (200, POWER),
               "/g/host/overview": (200, {"places": [], "host": {"vram_used_mb": 1024, "vram_total_mb": 8192}, "running": 0, "watched": 0}),
               "/g/host/maintenance": (200, {"maintenance": {"until": NOW + 600, "why": "power: 520/510 W", "owner": "power"}}),
               "/g/host/thermal": (200, {"minutes": 120, "samples": len(ROWS), "peaks": {}, "rows": ROWS}),
               "/g/state": (401, {"why": "token"})})


def text(card):
    import re as _re
    import html as _html
    return [_html.unescape(_re.sub(r"<[^>]+>", "", x)) for x in card.split("<div class=kv>")[1:]]


def fresh():
    ov.CACHE.update(thermal=None, thermal_at=0, run=None, state_refused_at=0)


fresh(); AUTH.clear()
d = ov.collect()
a, p4 = d["machines"]["aishur"], d["machines"]["pve4"]
check("aishur: the start from the gate's heat log (first row after its newest gap), sure", (a["start_t"], a["start_src"], a["start_sure"], a["start_open"]),
      (START, "gate", True, False))
check("aishur: the reason is the first request before the start, two requests, by WOL", (a["start_reason"], a["start_reason_t"], a["start_requests"], a["start_by_wol"]),
      (STIT, START - 60, 2, True))
check("motivos: junk rows dropped, the newest request and the last WOL", (a["asks"], a["last_ask_t"], a["last_wol_t"]), (3, START - 40, START - 50))
check("the gate is asked with the host token only", {h for _, h in AUTH if _.startswith("/g/")}, {"Bearer host-token"})
check("the host token refused on /state: remembered", ov.CACHE["state_refused_at"] > 0 and d["gpu_host"]["state"] is None)
check("/state refused: the maintenance comes from /host/maintenance", d["gpu_host"]["maintenance"], {"until": NOW + 600, "why": "power: 520/510 W", "owner": "power"})
check("power: per machine, unknown state and a source that is not a fixed word dropped",
      (p4["power"], a["power"], d["power"]["machines"]["x"]), ({"state": "awake", "est_w": 40, "source": "según la tabla"},
                                                               {"state": "working", "est_w": 140, "source": "placa 75 W"}, {"state": "unknown", "est_w": None, "source": None}))
h = ov.page(d)
ca = h[h.index("<b>aishur</b>"):]; ca = ca[:ca.index("</div></div>") + 6]
cp = h[h.index("<b>pve4</b>"):]; cp = cp[:cp.index("</div></div>") + 6]
ta, tp = text(ca), text(cp)
check("aishur card: awake since, reason with WOL and requests, no separate last request or WOL line",
      (ta[0], ta[1], any(x.startswith("último pedido") or x.startswith("último WOL") for x in ta)),
      (f"despierta desde {ov.at(START)} (hace 30 min)", f"motivo de inicio: {STIT} · 2 pedidos · por WOL", False))
check("aishur card: heat and watts, free VRAM from the places' load, maintenance of the power budget, estimated watts",
      ("placa 75 W · 61 °C · CPU 55 °C" in ta, "VRAM libre 7.0 de 8.0 GB" in ta,
       f"en mantenimiento por consumo hasta las {time.strftime('%H:%M', time.localtime(NOW + 600))}: power: 520/510 W" in ta,
       ta[-1]), (True, True, True, "consumo estimado ≈ 140 W · placa 75 W"))
check("pve4 card: awake since, today's last-wake line unchanged, no reason or WOL line (the wake covers them), its watts",
      tp, [f"despierta desde {ov.at(NOW - 660)} (hace 11 min)", "último despertar hace 11 min: operador:pruebas (desde 192.0.2.144), tardó 6 s",
           "consumo estimado ≈ 40 W · según la tabla"])
check("the total against the budget", "Consumo estimado ≈ 180 W de 510 W permitidos (presupuesto 600 W)" in h)
check("nothing raw from the power budget", "alert(1)" in h, False)
print("\n     -- the two machine cards (selftest data) --")
for name, t in (("aishur", ta), ("pve4", tp)):
    print("     [" + name + "]"); [print("       " + x) for x in t]
print()

# ---- the refusal is remembered: /state not asked again within 10 min, the heat log read at most once a minute
before = (HITS.get("/g/state", 0), HITS.get("/g/host/thermal", 0))
d = ov.collect()
check("refused /state and a fresh heat log are not asked again", (HITS.get("/g/state", 0), HITS.get("/g/host/thermal", 0)), before)
check("the start holds from the cached log", d["machines"]["aishur"]["start_t"], START)

# ---- a gate that gives /state: limit, services, blocked, maintenance, self-check, boot time
fresh(); ROUTES["/g/state"] = (200, GSTATE)
d = ov.collect()
gs = d["gpu_host"]["state"]
check("/state cleaned: numbers, running or leased services only, a bad name dropped", (gs["limit_w"], gs["default_w"], gs["free_mb"], list(gs["services"]), gs["blocked"]),
      (130, 170, 6144, ["llm"], "vr"))
ta = text(ov.machine_card("aishur", d["machines"]["aishur"], d["ts"], {**d["gpu_host"], "overview_host": d["gpu"]["host"]}))
check("aishur card with /state: free VRAM, limit and default, services and leases, blocked, the operator's maintenance (escaped), self-check, boot",
      ("VRAM libre 6.0 GB" in ta, "límite de la placa 130 W (por defecto 170 W)" in ta, "servicios: llm · 2 pedidos" in ta,
       "bloqueada: alguien la usa (VR, un juego o Resolve)" in ta,
       f"en mantenimiento hasta las {time.strftime('%H:%M', time.localtime(NOW + 1800))}: pruebas <x>" in ta,
       "autochequeo: rendimiento bajo (+12% de costo)" in ta, f"encendida desde {ov.at(d['ts'] - 86400)} (cuenta las suspensiones)" in ta),
      (True,) * 7)
check("the maintenance's why is escaped in the html", "pruebas &lt;x&gt;" in ov.page(d) and "pruebas <x>" not in ov.page(d))
ROUTES["/g/state"] = (401, {"why": "token"})

# ---- a request after the start (the machine did not answer for a moment) shows apart; a start nobody asked for
WAKE2["aishur"]["motivos"].append({"t": NOW - 300, "motivo": "puerta (desde 192.0.2.65)"})
fresh(); d = ov.collect(); ta = text(ov.page(d).split("<b>aishur</b>")[1].split("</div></div>")[0] + "</div>")
check("a later request: 'último pedido' line", "último pedido: hace 5 min · puerta (desde 192.0.2.65)" in ta)
WAKE2["aishur"]["motivos"] = [{"t": NOW - 18000, "motivo": "puerta (desde 192.0.2.65)"}]
WAKE2["aishur"]["ultimo_wol"] = NOW - 18000
fresh(); d = ov.collect(); a = d["machines"]["aishur"]
ta = text(ov.machine_card("aishur", a, d["ts"], d["gpu_host"]))
check("no request near the start: started without a request, the old request and WOL listed apart",
      (a["start_reason"], a["start_by_wol"], "motivo de inicio: arranque sin pedido registrado (alarma propia, a mano o encendido)" in ta,
       "último pedido: hace 5 h · puerta (desde 192.0.2.65)" in ta, "último WOL: hace 5 h" in ta), (None, False, True, True, True))

# ---- a long run: the log has no gap and the gate cut older rows; chained to the run read before, else the last WOL, else 'more than'
WAKE2["aishur"]["motivos"] = [{"t": START - 40, "motivo": STIT}]; WAKE2["aishur"]["ultimo_wol"] = START - 50
fresh(); ov.collect()                                                   # reads the run with its gap: starts at START
ROUTES["/g/host/thermal"] = (200, {"minutes": 120, "samples": 200, "rows": ROWS[-25:]})   # later: only rows after START, cut
ov.CACHE.update(thermal=None, thermal_at=0)
d = ov.collect(); a = d["machines"]["aishur"]
check("a long run chained to the one read before: the start holds, sure", (a["start_t"], a["start_src"], a["start_open"]), (START, "gate", False))
fresh(); d = ov.collect(); a = d["machines"]["aishur"]               # the page restarted: no run read before
ta = text(ov.machine_card("aishur", a, d["ts"], d["gpu_host"]))
check("an open run with the last WOL before it: probably that WOL, said so",
      (a["start_t"], a["start_src"], a["start_reason"], ta[0]),
      (START - 50, "wol", STIT, f"despierta desde {ov.at(START - 50)} (hace 31 min) · probable: el último WOL (el registro del gate no tiene cortes en las últimas {ov.ago(NOW - ROWS[-25]['t'])})"))
WAKE2["aishur"]["ultimo_wol"] = None
fresh(); d = ov.collect(); a = d["machines"]["aishur"]
ta = text(ov.machine_card("aishur", a, d["ts"], d["gpu_host"]))
check("an open run and no WOL: awake for more than the log shows, no reason claimed",
      (ta[0], any(x.startswith("motivo de inicio") for x in ta)), (f"despierta hace más de {ov.ago(NOW - ROWS[-25]['t'])} (el registro del gate no tiene cortes)", False))
ROUTES["/g/host/thermal"] = (200, {"minutes": 120, "samples": len(ROWS), "peaks": {}, "rows": ROWS})
WAKE2["aishur"]["ultimo_wol"] = START - 50

# ---- no heat log (gate silent on it): the last WOL, said so
ROUTES["/g/host/thermal"] = (404, {"why": "not_found"})
fresh(); d = ov.collect(); a = d["machines"]["aishur"]
ta = text(ov.machine_card("aishur", a, d["ts"], d["gpu_host"]))
check("no heat log: the start from the last WOL, marked probable, reason matched",
      (a["start_src"], ta[0], ta[1]), ("wol", f"despierta desde {ov.at(START - 50)} (hace 31 min) · probable: el último WOL; la máquina no dio su dato",
                                       f"motivo de inicio: {STIT} · por WOL"))
ROUTES["/g/host/thermal"] = (200, {"minutes": 120, "samples": len(ROWS), "peaks": {}, "rows": ROWS})

# ---- the host token refused on /host/overview: the desktops section says so
ROUTES["/g/host/overview"] = (401, {"why": "token"})
fresh(); d = ov.collect()
check("the gate refuses the host token: the page says so", "el gate rechaza el token del host" in ov.page(d))
ROUTES["/g/host/overview"] = (200, {"places": [], "host": {"vram_used_mb": 1024, "vram_total_mb": 8192}, "running": 0, "watched": 0})

# ---- no token file: nothing asked of the gate, the page says the token is missing, the card still has its start from the WOL
ov.TOKEN_FILE = os.path.join(tokdir, "missing")
fresh(); before = {k: v for k, v in HITS.items() if k.startswith("/g/")}
d = ov.collect()
check("no token: the gate is not asked, the page says so, the start comes from the last WOL",
      ({k: v for k, v in HITS.items() if k.startswith("/g/")} == before, "no tiene el token del host" in ov.page(d), d["machines"]["aishur"]["start_src"]),
      (True, True, "wol"))
ov.TOKEN_FILE = tok

# ---- the view token (GATE_VIEW_TOKEN: reads only) is preferred; the host token stays the fallback
vtok = os.path.join(tokdir, "view-token"); open(vtok, "w").write("view-token\n")
ov.VIEW_TOKEN_FILE = vtok
ROUTES["/g/state"] = (200, GSTATE)
fresh(); AUTH.clear(); d = ov.collect()
check("view token: every gate ask carries it, never the host token", {h for _, h in AUTH if _.startswith("/g/")}, {"Bearer view-token"})
check("view token: the gate reads /state with it (the card's limit), the kind is noted", (d["gpu_host"]["kind"], (d["gpu_host"]["state"] or {}).get("limit_w")), ("view", 130))
ROUTES["/g/host/overview"] = (401, {"why": "token"})
fresh(); d = ov.collect()
check("view token refused: the page names the view token, not the host token", ("rechaza el token de lectura" in ov.page(d), "GATE_HOST_TOKEN" in ov.page(d)), (True, False))
ROUTES["/g/host/overview"] = (200, {"places": [], "host": {"vram_used_mb": 1024, "vram_total_mb": 8192}, "running": 0, "watched": 0})
open(vtok, "w").write("  \n")
fresh(); AUTH.clear(); d = ov.collect()
check("an empty view token file: back to the host token", ({h for _, h in AUTH if _.startswith("/g/")}, d["gpu_host"]["kind"]), ({"Bearer host-token"}, "host"))
ov.VIEW_TOKEN_FILE = os.path.join(tokdir, "missing-view")
fresh(); AUTH.clear(); d = ov.collect()
check("a missing view token file (credential not loaded): the host token", d["gpu_host"]["kind"], "host")
ov.VIEW_TOKEN_FILE = ""
ROUTES["/g/state"] = (401, {"why": "token"})

# ---- aishur asleep: the gate is never asked; the card: last request, last WOL, last seen, its watts asleep
WAKE2["aishur"].update(despierta=False, visto=NOW - 900)
POWER["machines"]["aishur"] = {"state": "asleep", "est_w": 3, "source": "table"}
fresh(); before = {k: v for k, v in HITS.items() if k.startswith("/g/")}
d = ov.collect(); a = d["machines"]["aishur"]
check("the GPU machine asleep: nothing asked of its gate", {k: v for k, v in HITS.items() if k.startswith("/g/")}, before)
ta = text(ov.machine_card("aishur", a, d["ts"], d["gpu_host"]))
check("asleep card", ta, ["dormida", f"último pedido: hace 31 min · {STIT}", "último WOL: hace 31 min", "vista despierta por última vez hace 15 min",
                          "consumo estimado ≈ 3 W · según la tabla"])
WAKE2["aishur"]["espera_potencia"] = {"t": NOW - 120, "posicion": 1, "total_w": 500, "limite_w": 510}
d = ov.collect()
check("a wake waiting for power is shown on a sleeping machine", "en espera por consumo (puesto 1) desde hace 2 min" in text(ov.machine_card("aishur", d["machines"]["aishur"], d["ts"]))[-2])

# ---- pve4 with a request after its last wake (it differs): shown; power absent or off: no line, nothing breaks
WAKE2["pve4"]["motivos"] = [{"t": int(time.time()) - 30, "motivo": "telegram:demo"}]
ov.POWER = f"http://127.0.0.1:{P}/nothing"
d = ov.collect(); tp = text(ov.machine_card("pve4", d["machines"]["pve4"], d["ts"]))
check("pve4: a request that differs from its last wake is added; power absent: no watts", (tp[-1], d["power"], "Consumo estimado" in ov.page(d)),
      ("último pedido: hace 30 s · telegram:demo", None, False))
ov.POWER = ""; before = HITS.get("/power", 0); d = ov.collect()
check("power off: not asked", (HITS.get("/power", 0), d["power"]), (before, None))
os.remove(tok)
check("start_of on a sleeping machine is empty", ov.start_of({"awake": False}, [], None, NOW)["start_t"], None)

# ---- two different requests before a start: the first one sent the WOL (as the wake service names a last wake); the later one, made while
# it booted, is not listed apart; one after the start is
asks = [(START - 60, "a:primero"), (START - 20, "b:mientras-arrancaba")]
run = {"start": START, "prev_end": NOW - 6000, "open": False, "gap": 180}
so = ov.start_of({"awake": True, "last_wol_t": START - 60}, asks, run, NOW)
check("the start's reason is the first request in its window", (so["start_reason"], so["start_reason_t"], so["start_requests"]), ("a:primero", START - 60, 2))
st = {"awake": True, "last_wol_t": START - 60, "asks": 2, "last_ask_t": START - 20, "last_ask": "b:mientras-arrancaba", **so}
check("a later request of the same start is not listed apart", any(x.startswith("último pedido") for x in text(ov.machine_card("aishur", st, NOW))), False)
st.update(last_ask_t=NOW - 60, last_ask="c:despues")
check("a request after the start is", "último pedido: hace 60 s · c:despues" in text(ov.machine_card("aishur", st, NOW)))

# ---- odd values from the other services never blank the page: NaN, Infinity, out-of-range times, wrong types
open(tok, "w").write("host-token")
WAKE2["aishur"] = {"despierta": True, "visto": float("inf"), "proxima": 1e300, "ultimo_wol": float("nan"), "motivos": [{"t": float("inf"), "motivo": "x"}, {"t": None, "motivo": "y"}],
                   "ultimo_despertar": {"t": 10 ** 20, "motivo": 42, "pedidos": "1", "tardo_s": float("nan")}, "espera_potencia": {"t": float("-inf")}}
WAKE2["pve4"] = {"despierta": False, "visto": 10 ** 20, "proxima": 10 ** 20, "motivos": None, "ultimo_wol": "ayer", "ultimo_despertar": []}
ROUTES["/g/host/thermal"] = (200, {"samples": float("nan"), "rows": [{"t": NOW - 60, "gpu_w": float("nan"), "gpu_c": float("inf"), "cpu_c": "50", "level": "hot"}, "x"]})
ROUTES["/g/host/maintenance"] = (200, {"maintenance": {"until": 10 ** 20, "why": 7, "owner": "x"}})
ROUTES["/g/host/overview"] = (200, ["not", "a", "dict"])
ov.POWER = f"http://127.0.0.1:{P}/power"
POWER.update(total_w=float("inf"), machines={"aishur": {"state": "awake", "est_w": float("nan"), "source": None}})
fresh()
try:
    d = ov.collect(); h = ov.page(d); err = None
except Exception as ex:   # the check below names it
    err, h = repr(ex), ""
ta = text(h[h.index("<b>aishur</b>"):].split("</div></div>")[0] + "</div>") if "<b>aishur</b>" in h else []
check("odd values: the page renders, the bad numbers dropped, the out-of-range times shown as '?'",
      (err, d["machines"]["aishur"]["last_wake"], d["machines"]["aishur"]["seen"], d["gpu"], "en mantenimiento hasta las ?" in ta, "Consumo estimado" in h),
      (None, None, None, None, True, False))
ov.POWER = ""
os.remove(tok)

# ==== the colour of each card says its state, with the same word next to the name, and a legend under each heading ====
import re as _re


def look(card):
    """(class, word) of a rendered card."""
    m = _re.match(r"<div class='card (s-[a-z]+)'><b>[^<]*</b> <span class=tag>([^<]*)</span>", card)
    return (m.group(1), m.group(2)) if m else card[:80]


B0 = {"name": "x", "state": "asleep", "seen_s": 20, "idle_s": None, "last_human_s": None, "next_cron_s": None, "turn": False, "web_in_use": False,
      "always": False, "always_suspended": False, "warm": False, "busy": [], "image": None, "update_pending": False}
for name, over, want in (("asleep", {}, ("s-sleep", "dormido")),
                         ("queued", {"state": "queued"}, ("s-wake", "en cola")),
                         ("starting", {"state": "starting"}, ("s-wake", "arrancando")),
                         ("updating", {"state": "updating"}, ("s-wake", "actualizando")),
                         ("stopping", {"state": "stopping"}, ("s-wake", "apagándose")),
                         ("starting with an old snapshot (a live flag: still on its way)", {"state": "starting", "seen_s": 900}, ("s-wake", "arrancando")),
                         ("awake idle", {"state": "awake", "idle_s": 60}, ("s-on", "despierto")),
                         ("awake with a turn", {"state": "awake", "turn": True}, ("s-busy", "turno en curso")),
                         ("awake with the web in use", {"state": "awake", "web_in_use": True}, ("s-busy", "usando la web")),
                         ("no tick yet", {"state": "unknown", "seen_s": None}, ("s-alert", "sin datos")),
                         ("awake from a stale snapshot", {"state": "awake", "seen_s": 400}, ("s-alert", "dato viejo")),
                         ("asleep from a stale snapshot", {"seen_s": 400}, ("s-alert", "dato viejo"))):
    check(f"bot colour: {name}", look(ov.bot_card({**B0, **over})), want)

M0 = {"awake": True, "seen": NOW, "power": {"state": "awake", "est_w": 40, "source": None}}
HOST = {"token": True, "code": 200, "state": None, "maintenance": None, "heat": {"t": NOW, "gpu_c": 50.0, "gpu_w": 20.0, "cpu_c": 40.0, "level": "ok"}, "run": None}
for name, st, gh, want in (
        ("asleep", {"awake": False, "seen": NOW - 3600, "last_wol_t": NOW - 7000}, None, ("s-sleep", "dormida")),
        ("asleep, a WOL just sent", {"awake": False, "seen": NOW - 3600, "last_wol_t": NOW - 20}, None, ("s-wake", "despertando")),
        ("asleep, the WOL older than its last sighting", {"awake": False, "seen": NOW - 10, "last_wol_t": NOW - 60}, None, ("s-sleep", "dormida")),
        ("asleep, admitted by the power budget", {"awake": False, "power": {"state": "admitted"}}, None, ("s-wake", "despertando")),
        ("asleep, waiting for power", {"awake": False, "power_wait": {"t": NOW - 60, "position": 1}, "last_wol_t": NOW - 20}, None, ("s-hold", "en espera por consumo")),
        ("awake", M0, None, ("s-on", "despierta")),
        ("awake, working", {**M0, "power": {"state": "working"}}, None, ("s-busy", "trabajando")),
        ("awake, blocked", M0, {**HOST, "state": {"blocked": "vr"}}, ("s-hold", "bloqueada")),
        ("awake, in maintenance", {**M0, "power": {"state": "working"}}, {**HOST, "maintenance": {"until": None, "why": "", "owner": "operator"}}, ("s-hold", "en mantenimiento")),
        ("awake, hot (before blocked)", M0, {**HOST, "state": {"blocked": "vr"}, "heat": {**HOST["heat"], "level": "hot"}}, ("s-alert", "caliente")),
        ("awake, warm only: the word in the card, no alert", M0, {**HOST, "heat": {**HOST["heat"], "level": "warm"}}, ("s-on", "despierta")),
        ("awake, the gate silent", M0, {**HOST, "code": None, "heat": None}, ("s-alert", "el gate no responde")),
        ("awake, no token (a page setting, not the machine)", M0, {"token": False}, ("s-on", "despierta")),
        ("awake but not seen for 10 min", {**M0, "seen": NOW - 600}, None, ("s-alert", "sin respuesta"))):
    check(f"machine colour: {name}", look(ov.machine_card("m", st, NOW, gh)), want)

BASE = {"ts": NOW, "machines": {}, "gpu_machine": "", "gpu": None, "gpu_host": None, "servers": [], "power": None, "bots_machine": None, "bots": None}
lp = ov.page({**BASE, "machines": {"m1": M0}, "bots_machine": {"name": "bots", "awake": True},
              "bots": {"mem_available_mb": None, "max_awake": None, "stacks": [B0]}})
legends = _re.findall(r"<p class=legend>(.*?)</p>", lp)
check("one legend under the machines' heading and one under the bots', every state with its word",
      [_re.findall(r"<span class='lg (s-[a-z]+)'>([^<]*)</span>", x) for x in legends], [list(ov.MACHINE_LEGEND), list(ov.BOT_LEGEND)])
check("the legends sit right under their headings", ("<h2>Máquinas</h2><p class=legend>" in lp, _re.search(r"<h2>Bots[^<]*</h2><p class=legend>", lp) is not None), (True, True))
check("every class the cards use has a colour in the CSS", [c for c, _ in ov.MACHINE_LEGEND if not _re.search(r"[},\n]\." + c + r"\{--c:", ov.CSS)], [])
check("no machines and no bots: no legend", "class=legend" in ov.page(BASE), False)

# ---- build age (A1) and the Modelos block (degraded mode, first slice)
cb = ov.clean_bots({"stacks": [{"name": "a", "state": "awake", "image": "c8bb2d3e348a", "build": "0ldrev1", "image_created": NOW - 9 * 86400,
                                "image_since": NOW - 8 * 86400}, {"name": "b", "state": "asleep", "image": "abababababab", "build": "<x>",
                                "image_created": "soon"}],
                    "latest": {"image": "abababababab", "build": "b1d9f38", "created": NOW - 3600},
                    "models": {"a": {"level": 2, "since": NOW - 600, "expected": "Token Harbor <mimo>", "reason": "main-down", "stale": False,
                                     "if_nvidia_down": {"level": 4, "expected": None}, "pending": None},
                               "b": {"level": 9, "reason": "rm -rf", "stale": False}, "c": "junk"}})
check("clean_bots: build, build time and since kept; a build that is not a rev and a time that is not a number dropped",
      [(r["build"], r["image_created"] is not None, r["image_since"] is not None) for r in cb["stacks"]], [("0ldrev1", True, True), (None, False, False)])
check("clean_bots: latest and the models, unknown levels and reasons dropped", (cb["latest"]["build"], sorted(cb["models"]), cb["models"]["b"]["level"],
      cb["models"]["b"]["reason"], cb["models"]["a"]["nvidia_level"]), ("b1d9f38", ["a", "b"], None, None, 4))
card_a = ov.bot_card({**B0, **cb["stacks"][0]}, cb["latest"], NOW)
check("bot card: the build, its age marked past 7 days, since when, and behind the newest deployed build",
      ("build 0ldrev1" in card_a, "<span class=warn>hecha hace 9 d</span>" in card_a, "desde " in card_a, "atrasado: la última es build b1d9f38" in card_a),
      (True, True, True, True))
card_b = ov.bot_card({**B0, **cb["stacks"][1]}, cb["latest"], NOW)
check("bot card: on the newest image, no build tag: the short id, not marked", ("imagen abababababab" in card_b, "atrasado" in card_b, "class=warn" in card_b),
      (True, False, False))
mb = ov.models_block(cb["models"], NOW)
check("Modelos: one row per bot with level, the expected model escaped, the reason in Spanish and the NVIDIA case",
      ("N2 reducido" in mb, "Token Harbor &lt;mimo&gt;" in mb, "el principal está caído" in mb, "N4 sin modelo" in mb, mb.count("<tr>")),
      (True, True, True, True, 3))
check("Modelos: a stale file says so; no models, no block", ("Dato vencido" in ov.models_block({"a": {**cb["models"]["a"], "stale": True}}, NOW), ov.models_block({}, NOW)),
      (True, ""))
ms = ov.models_block({"a": {**cb["models"]["a"], "stale": True}}, NOW)
check("Modelos: a stale row is 'sin datos', its old level only as 'último', never shown as now (and not marked)",
      ("sin datos (último N2 reducido)" in ms, "<td class=warn>" in ms), (True, False))
cc = ov.clean_bots({"stacks": [{"name": "t", "state": "asleep", "image": "cccccccccccc", "canary": True}], "latest": {"image": "abababababab"}})
card_c = ov.bot_card({**B0, **cc["stacks"][0]}, cc["latest"], NOW)
check("bot card: a canary on its test image is 'canario', not 'atrasado'", ("canario" in card_c, "atrasado" in card_c), (True, False))
hp2 = ov.page({**BASE, "bots_machine": {"name": "bots", "awake": True}, "bots": {**cb, "stacks": [{**B0, **cb["stacks"][0]}]}})
check("the page shows the Modelos block under the bots", "<h2>Modelos" in hp2 and hp2.index("<h2>Modelos") > hp2.index("<h2>Bots"), True)
pb = ov.clean_build({"image": "111111111111", "created": NOW - 10 * 86400, "since": NOW - 86400, "started": "x", "current": False})
pl = ov.place_build_line(pb, NOW)
check("place: image, age marked past 7 days, a newer build waiting", ("imagen 111111111111" in pl, "<span class=warn>hecha hace 10 d</span>" in pl,
      "hay una imagen más nueva" in pl, pb["started"]), (True, True, True, None))
check("place: no build from the gate, no line; junk is dropped", (ov.place_build_line(ov.clean_build(None), NOW), ov.clean_build({"image": "<x>"})["image"]), ("", None))


# ---- the build/image text's colour (build_look, place_build_look): green newest, yellow behind, red > 7 d (red wins), blue canary, grey no data
LT = {"image": "abababababab", "build": "new1234", "created": NOW - 3600}
for name, st, want in (("on the latest, fresh", {"image": "abababababab", "image_created": NOW - 3600}, "b-ok"),
                       ("on the latest, no build time: the latest's", {"image": "abababababab"}, "b-ok"),
                       ("behind the latest, 2 d old", {"image": "cdcdcdcdcdcd", "image_created": NOW - 2 * 86400}, "b-behind"),
                       ("behind and 9 d old: red wins", {"image": "cdcdcdcdcdcd", "image_created": NOW - 9 * 86400}, "b-old"),
                       ("on the latest but the latest is 8 d old", {"image": "abababababab"}, "b-old"),
                       ("a canary on another image", {"image": "cdcdcdcdcdcd", "image_created": NOW - 86400, "canary": True}, "b-canary"),
                       ("an old canary is still old", {"image": "cdcdcdcdcdcd", "image_created": NOW - 9 * 86400, "canary": True}, "b-old"),
                       ("a guest on a build newer than the latest: not behind", {"image": "efefefefefef", "image_created": NOW - 60}, "b-ok"),
                       ("no image", {"image": None}, "b-unknown")):
    lt = {**LT, "created": NOW - 8 * 86400} if "8 d old" in name else LT
    check(f"build colour: {name}", ov.build_look(st, lt, NOW)[0], want)
check("the text agrees with the colour: a guest newer than the latest is not called atrasado; red with no own build time shows the latest's age",
      ("atrasado" in ov.build_line({"image": "efefefefefef", "image_created": NOW - 60}, LT, NOW),
       "<span class=warn>hecha hace 8 d</span>" in ov.build_line({"image": "abababababab"}, {**LT, "created": NOW - 8 * 86400}, NOW)), (False, True))
check("build colour: nothing to compare with and fresh is grey", ov.build_look({"image": "abababababab", "image_created": NOW - 60}, None, NOW)[0], "b-unknown")
for name, b, want in (("place on its tag's image", {"image": "1", "created": NOW - 86400, "current": True}, "b-ok"),
                      ("place, the tag moved", {"image": "1", "created": NOW - 86400, "current": False}, "b-behind"),
                      ("place, tag moved and 10 d old: red", {"image": "1", "created": NOW - 10 * 86400, "current": False}, "b-old"),
                      ("place, the gate cannot tell", {"image": "1", "created": NOW - 86400, "current": None}, "b-unknown")):
    check(f"build colour: {name}", ov.place_build_look(b, NOW)[0], want)
check("the bot card colours only the build text, with its word as the title",
      (_re.search(r"<span class='b b-old' title='[^']+'>build 0ldrev1</span>", card_a) is not None,
       "<span class='b b-ok' title='la última'>imagen abababababab</span>" in card_b, "<span class='b b-canary'" in card_c, card_a.startswith("<div class='card s-")),
      (True, True, True, True))
check("the place line colours the image", ("<span class='b b-old'" in pl, "imagen 111111111111</span>" in pl), (True, True))
blp = ov.page({**BASE, "bots_machine": {"name": "bots", "awake": True}, "bots": {**cb, "stacks": [{**B0, **cb["stacks"][0]}]},
               "gpu": {"places": [{"place": "p1", "running": False, "build": {"image": "111111111111", "current": True}}]}})
blg = _re.findall(r"<p class='legend blg'>(.*?)</p>", blp)
check("a build legend under the bots and one under the desktops, every colour with its word",
      [_re.findall(r"<span class='lg (b-[a-z]+)'>([^<]*)</span>", x) for x in blg], [list(ov.BUILD_LEGEND)] * 2)
check("the state legends are unchanged by it", len(_re.findall(r"<p class=legend>", blp)), 1)
check("no place with a build: no build legend for the desktops",
      ov.page({**BASE, "gpu": {"places": [{"place": "p1", "running": False}]}}).count("legend blg"), 0)
check("every build class has a colour in the CSS", [c for c, _ in ov.BUILD_LEGEND if not _re.search(r"\." + c + r"\{--c:var\(--[a-z]+\)\}", ov.CSS)], [])


def contrast(a, b):
    def lum(h):
        c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
        return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


VARS = dict(_re.findall(r"--([a-z]+):(#[0-9a-f]{6})", ov.CSS))
check("every state word's colour reads on a card (4.5:1 or more; asleep's word uses the muted colour)",
      {k: round(contrast(VARS[k], VARS["surface"]), 2) for k in ("amber", "ok", "wake", "hold", "stop", "muted") if contrast(VARS[k], VARS["surface"]) < 4.5}, {})
check("every build colour reads on a card (4.5:1 or more: green, yellow, red, blue, grey)",
      {k: round(contrast(VARS[k], VARS["surface"]), 2) for k in ("ok", "yellow", "stop", "wake", "muted") if contrast(VARS[k], VARS["surface"]) < 4.5}, {})
check("yellow (behind) stands apart from the amber of an awake card and from green", (VARS["yellow"] not in (VARS["amber"], VARS["ok"])), True)
check("the asleep border stands apart from a card (3:1 or more for a border)", contrast(VARS["sleep"], VARS["surface"]) >= 3, True)

print("ALL OK" if not fails else f"{len(fails)} FAILED")
sys.exit(1 if fails else 0)
