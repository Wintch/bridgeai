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
                                     "provider": "Token Harbor", "if_nvidia_down": {"level": 4, "expected": None}, "pending": None},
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
check("Modelos: a Proveedor column right after Contestaría, with the provider of the model expected now",
      ("<th>Contestaría</th><th>Proveedor</th>" in mb, "</td><td>Token Harbor</td>" in mb, cb["models"]["b"]["provider"]), (True, True, None))
cp = ov.clean_bots({"stacks": [], "models": {
    "h": {"level": 0, "reason": "main", "stale": False, "provider": "NVIDIA", "if_nvidia_down": {"level": 3, "expected": "casa gemma-4-e4b", "provider": "Casa (aishur)"}},
    "x": {"level": 0, "reason": "main", "stale": False, "provider": "<script>", "if_nvidia_down": {"level": 2, "expected": "m", "provider": ["no"]}}}})
mp = ov.models_block(cp["models"], NOW)
check("Modelos: the NVIDIA case names the provider it would fall to; a provider of the wrong shape is dropped, never shown",
      ("N3 casa · casa gemma-4-e4b (Casa (aishur))" in mp, cp["models"]["x"]["provider"], cp["models"]["x"]["nvidia_provider"], "script" in mp,
       "N2 reducido · m</td>" in mp), (True, None, None, False, True))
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
pd = ov.place_build_line(ov.clean_build({"image": "111111111111", "dated": "20261201-b671b62-dirty"}), NOW)
check("place: the dated tag first, the id after; a junk dated tag is dropped", ("imagen 20261201-b671b62-dirty (111111111111)" in pd,
      ov.clean_build({"image": "111111111111", "dated": "<b>"})["dated"]), (True, None))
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


# ==== NOC phase 1: Zabbix (stub server), /mapa/state.json, /mapa/ static files ====
import contextlib, http.client, io
ZTOKEN = "zbx-SECRET-TOKEN-0123456789abcdef"
ZCALLS = []                  # (method, params, Authorization, path, raw body) of every request the stub got
ZMODE = {"m": "ok"}          # ok | 500 | hang | redirect | autherr | leaky | drip | huge
ZGROUPS = [{"groupid": "11", "name": "dc/core"}, {"groupid": "12", "name": "dc/gpu"}, {"groupid": "13", "name": "lab/a"},
           {"groupid": "99", "name": "tenant-zeta"}, {"groupid": "98", "name": "dc/gpu-tenant"}, {"groupid": "97", "name": "lab"},
           {"groupid": "96", "name": "labx/b"}, {"groupid": "95", "name": "dc/corE"}, {"groupid": "94", "name": "dcXcore"}]
ZT = int(time.time())
ZHOSTS = [
    {"hostid": "101", "host": "node-ok", "name": "Node OK", "g": "11", "active_available": "1", "maintenance_status": "0", "interfaces": []},
    {"hostid": "102", "host": "node-gpu", "name": "gpuhost", "g": "12", "active_available": "2", "maintenance_status": "0", "interfaces": []},
    {"hostid": "103", "host": "node-down", "name": "node-down", "g": "11", "active_available": "0", "maintenance_status": "0",
     "interfaces": [{"type": "1", "available": "2"}]},
    {"hostid": "104", "host": "node-high", "name": "node-high", "g": "11", "active_available": "1", "maintenance_status": "0", "interfaces": []},
    {"hostid": "105", "host": "node-disaster", "name": "node-disaster", "g": "11", "active_available": "1", "maintenance_status": "0", "interfaces": []},
    {"hostid": "106", "host": "node-agentdown", "name": "pve-a", "g": "11", "active_available": "2", "maintenance_status": "0", "interfaces": []},
    {"hostid": "107", "host": "node-vm", "name": "node-vm", "g": "11", "active_available": "1", "maintenance_status": "0", "interfaces": []},
    {"hostid": "199", "host": "tenant-host", "name": "Tenant Hidden Host", "g": "99", "active_available": "1", "maintenance_status": "0", "interfaces": []}]
def zitems():
    out = []
    for h in ZHOSTS:
        t = ZT - 7200 if h["host"] == "node-gpu" else ZT - 30          # the sleeping host's values are frozen two hours ago
        for k, v in (("system.cpu.util", "12.34"), ("vm.memory.utilization", "40.0"), ("vfs.fs.size[/,pused]", "55.5"), ("system.uptime", "90000"),
                     ("system.cpu.util[,iowait]", "99")):
            out.append({"hostid": h["hostid"], "key_": k, "lastvalue": v, "lastclock": str(t)})
    for k, v in (("nvml.device.utilization[GPU-1]", "37"), ("nvml.device.temperature[GPU-1]", "61"), ("nvml.device.power.usage[GPU-1]", "74.6"),
                 ("nvml.device.memory.used[GPU-1]", "1000")):
        out.append({"hostid": "102", "key_": k, "lastvalue": v, "lastclock": str(ZT - 7200)})
    out.append({"hostid": "101", "key_": "nvml.device.temperature[GPU-0]", "lastvalue": "nan", "lastclock": str(ZT)})
    return out
ZPROBLEMS = [{"eventid": "5", "objectid": "t104", "name": "High CPU <b>x</b>", "severity": "4", "clock": str(ZT - 600), "acknowledged": "0"},
             {"eventid": "6", "objectid": "t105", "name": "Disk full", "severity": "5", "clock": str(ZT - 60), "acknowledged": "0"},
             {"eventid": "7", "objectid": "t102", "name": "Agent not available", "severity": "3", "clock": str(ZT - 7000), "acknowledged": "0"},
             {"eventid": "8", "objectid": "t199", "name": "Tenant problem", "severity": "5", "clock": str(ZT - 60), "acknowledged": "0"}]
ZTRIG = {"t104": ["104"], "t105": ["105"], "t102": ["102"], "t199": ["199"]}
CATCH = []                   # Authorization headers that reached the redirect's target


class FakeZabbix(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):        # the redirect's target: records what reached it
        CATCH.append(self.headers.get("Authorization")); self.send_response(200); self.end_headers()

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        req = json.loads(raw)
        m, prm = req["method"], req.get("params") or {}
        ZCALLS.append((m, prm, self.headers.get("Authorization"), self.path, raw, "auth" in req))
        if ZMODE["m"] == "hang":
            time.sleep(3)
        if ZMODE["m"] == "drip":         # a valid answer, one byte at a time: each read is quick, the whole never ends in time
            b = json.dumps({"jsonrpc": "2.0", "id": 1, "result": [{"groupid": "11", "name": "dc/core"}] * 50}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers()
            try:
                for i in range(len(b)):
                    self.wfile.write(b[i:i + 1]); self.wfile.flush(); time.sleep(0.05)
            except OSError:
                pass
            return
        if ZMODE["m"] == "huge":         # more than the cap: refused unparsed
            b = b'{"jsonrpc": "2.0", "id": 1, "result": [' + b'{"groupid": "11", "name": "dc/core"},' * 40000 + b'{}]}'
            self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers()
            try:
                self.wfile.write(b)
            except OSError:
                pass
            return
        if ZMODE["m"] == "500":
            self.send_response(500); self.end_headers(); return
        if ZMODE["m"] == "redirect":
            self.send_response(302); self.send_header("Location", f"http://127.0.0.1:{ZP}/catch"); self.end_headers(); return
        if ZMODE["m"] == "autherr":
            res = None; err = {"code": -32602, "message": "Invalid params.", "data": "Not authorized. " + ZTOKEN}
        else:
            gids = prm.get("groupids")
            inside = lambda hid: (ZMODE["m"] == "leaky" and m != "host.get") or gids is None or any(h["hostid"] == hid and h["g"] in gids for h in ZHOSTS)
            if m == "hostgroup.get":
                res = ZGROUPS
            elif m == "host.get":
                res = [{k: v for k, v in h.items() if k != "g"} for h in ZHOSTS if inside(h["hostid"])]
            elif m == "item.get":
                keys = (prm.get("filter") or {}).get("key_")
                pre = (prm.get("search") or {}).get("key_")
                res = [i for i in zitems() if inside(i["hostid"]) and (keys is None or i["key_"] in keys) and (pre is None or any(i["key_"].startswith(x) for x in pre))]
            elif m == "problem.get":
                res = [p for p in ZPROBLEMS if any(inside(h) for h in ZTRIG[p["objectid"]])]
            elif m == "trigger.get":
                res = [{"triggerid": t, "hosts": [{"hostid": h} for h in ZTRIG[t]]} for t in prm.get("triggerids", []) if t in ZTRIG]
            else:
                res = None
            err = None
        b = json.dumps({"jsonrpc": "2.0", "id": 1, **({"error": err} if err else {"result": res})}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)


zsrv = ThreadingHTTPServer(("127.0.0.1", 0), FakeZabbix); zsrv.daemon_threads = True
threading.Thread(target=zsrv.serve_forever, daemon=True).start()
ZP = zsrv.server_address[1]
ztmp = tempfile.mkdtemp(prefix="overview-noc-selftest-")
ztokf = os.path.join(ztmp, "zabbix.token"); open(ztokf, "w").write(ZTOKEN + "\n")
LOGS = io.StringIO()
WAKE3 = {"gpuhost": {"despierta": False, "visto": ZT - 3600, "motivos": []}, "pve-a": {"despierta": True, "visto": ZT, "motivos": []}}
ROUTES.update({"/estado3": (200, WAKE3), "/g3/host/overview": (200, {"places": [], "host": {}}), "/g3/state": (200, {}),
               "/g3/host/thermal": (200, {"rows": []}), "/g3/host/maintenance": (200, {}),
               "/power3": (200, {"total_w": 180, "budget_w": 600, "limit_w": 510, "hold": False, "queue": [], "at": ZT,
                                 "machines": {"pve-a": {"state": "awake", "est_w": 40, "source": "table"},
                                              "gpuhost": {"state": "asleep", "est_w": 3, "source": "table"},
                                              "rack-x": {"state": "awake", "est_w": 25, "source": "table"}}})})
mapf = os.path.join(ztmp, "map.json")
json.dump({"nodes": {"n-ok": {"zabbix": "node-ok", "power": "rack-x"}, "n-vm-on-gpu": {"on": "gpuhost", "zabbix": "node-vm"},
                     "n-gpu": {"machine": "gpuhost", "zabbix": "node-gpu"}, "n-down": {"zabbix": "node-down"}, "n-high": {"zabbix": "node-high"},
                     "n-disaster": {"zabbix": "node-disaster"}, "n-agentdown-awake": {"machine": "pve-a", "zabbix": "node-agentdown"},
                     "n-only-wake": {"machine": "pve-a"}, "n-ghost-machine": {"machine": "ghost", "zabbix": "node-ok"},
                     "n-tenant": {"zabbix": "tenant-host"}, "../bad id": {"zabbix": "node-ok"}, "n-junk": "x"}}, open(mapf, "w"))
ov.WAKE, ov.STACKS, ov.STACKS_MACHINE, ov.SERVERS, ov.POWER = f"http://127.0.0.1:{P}/estado3", "", "", [], f"http://127.0.0.1:{P}/power3"
ov.GATE, ov.GATE_MACHINE, ov.TOKEN_FILE, ov.VIEW_TOKEN_FILE = f"http://127.0.0.1:{P}/g3", "gpuhost", ztokf, ""
ZGROUPS_CONF = ["dc/core", "dc/gpu", "lab/*", "dc/g*", "dc?core", "*"]     # "dc/g*", "dc?core" and "*" are literal names: they match nothing
ov.ZBX_URL, ov.ZBX_TOKEN_FILE, ov.ZBX_GROUPS, ov.ZBX_ALLOW_HTTP = f"http://127.0.0.1:{ZP}/api_jsonrpc.php", ztokf, ZGROUPS_CONF, True
ov.MAPA_MAP, ov.WAKE_TTL_S = mapf, 0


def zreset(**kw):
    ov.ZBX.update(status="pending", why=None, at=0, tried=0, hosts={}, groups=None, groups_at=0, groups_found=0, **kw)


def zref():
    with contextlib.redirect_stdout(LOGS):
        ov.zbx_refresh()


def gate_hits():
    return sum(v for k, v in HITS.items() if k.startswith("/g3/"))


def http_get(path, method="GET"):
    c = http.client.HTTPConnection("127.0.0.1", WEB, timeout=10)
    c.request(method, path)
    r = c.getresponse(); body = r.read(); c.close()
    return r.status, body, r


web2 = ThreadingHTTPServer(("127.0.0.1", 0), ov.H); web2.daemon_threads = True
threading.Thread(target=web2.serve_forever, daemon=True).start()
WEB = web2.server_address[1]

# ---- the background loop reads Zabbix once per interval; page views, the JSON and state.json never call it
zreset(); ZCALLS.clear(); ov.ZBX_EVERY_S = 3600
with contextlib.redirect_stdout(LOGS):
    threading.Thread(target=ov.zbx_loop, daemon=True).start()
    for _ in range(100):
        if ov.ZBX["status"] != "pending":
            break
        time.sleep(0.05)
    one_round = len(ZCALLS)
    for _ in range(10):
        http_get("/"); http_get("/overview.json"); http_get("/mapa/state.json")
check("Zabbix: one read = hostgroup.get, host.get, two item.get, problem.get, trigger.get",
      sorted(c[0] for c in ZCALLS[:one_round]), ["host.get", "hostgroup.get", "item.get", "item.get", "problem.get", "trigger.get"])
check("Zabbix: 30 page views (page, JSON, state.json) add no API call", (ov.ZBX["status"], len(ZCALLS)), ("ok", one_round))
check("Zabbix: the token only in the Authorization header (never in the body, the path or a JSON-RPC 'auth')",
      ({c[2] for c in ZCALLS}, any(ZTOKEN.encode() in c[4] or ZTOKEN in c[3] or c[5] for c in ZCALLS)), ({"Bearer " + ZTOKEN}, False))
check("Zabbix: host.get, item.get and problem.get limited to the configured groups (exact names, 'x/*' the groups under 'x/'; similar names, "
      "other case and glob characters never)",
      {c[0]: c[1].get("groupids") for c in ZCALLS if c[0] in ("host.get", "item.get", "problem.get")},
      {"host.get": ["11", "12", "13"], "item.get": ["11", "12", "13"], "problem.get": ["11", "12", "13"]})
zv = ov.zbx_view()
check("Zabbix: the hosts of those groups only", sorted(zv["hosts"]), ["node-agentdown", "node-disaster", "node-down", "node-gpu", "node-high", "node-ok", "node-vm"])
n = zv["hosts"]["node-ok"]
check("Zabbix: values read, an extra key of the same item family ignored, a NaN GPU value dropped",
      (n["cpu"]["v"], n["mem"]["v"], n["disk"]["v"], n["uptime"]["v"], n["gpu"], n["avail"]), (12.3, 40.0, 55.5, 90000.0, None, "available"))
check("Zabbix: unavailable from the active agent or from an agent interface",
      [zv["hosts"][h]["avail"] for h in ("node-gpu", "node-down", "node-agentdown")], ["unavailable", "unavailable", "unavailable"])
check("Zabbix: GPU items by key prefix (utilization, temperature, power; memory not mapped)", zv["hosts"]["node-gpu"]["gpu"],
      {"pct": 37.0, "c": 61.0, "w": 74.6, "t": ZT - 7200})
check("Zabbix: problems per host with severity, worst first", (zv["hosts"]["node-high"]["worst"], zv["hosts"]["node-disaster"]["worst"],
      zv["hosts"]["node-high"]["problems"][0]["name"], zv["hosts"]["node-ok"]["n_problems"]), (4, 5, "High CPU <b>x</b>", 0))

# ---- a leaky answer (Zabbix returning another group's host): dropped, never on the page
ZMODE["m"] = "leaky"; zreset(); zref(); ZMODE["m"] = "ok"
check("items and problems of a host outside the groups in an answer: dropped", ("tenant-host" in ov.ZBX["hosts"],
      any(p["name"] == "Tenant problem" for h in ov.ZBX["hosts"].values() for p in h["problems"]), len(ov.ZBX["hosts"])), (False, False, 7))
zreset(); zref()
d = ov.collect(); h = ov.page(d)
check("the tenant's host never reaches the page or the JSON", ("Tenant" in h, "tenant" in json.dumps(d).lower()), (False, False))

# ---- the page: Zabbix columns next to each machine, the existing blocks intact
check("Zabbix table: heading, columns, a row per host", ("<h2>Zabbix · 7 equipos · 5 con problemas o sin respuesta</h2>" in h,
      "<th>CPU</th><th>Memoria</th><th>Disco /</th><th>GPU</th><th>Encendido</th><th>Consumo</th><th>Problemas</th><th>Dato</th>" in h, h.count("<tr><td>")),
      (True, True, 7))
check("Zabbix table: problem names escaped, severity in Spanish", ("alta: High CPU &lt;b&gt;x&lt;/b&gt;" in h, "<b>x</b>" in h), (True, False))
row = h[h.index("<td>gpuhost</td>"):].split("</tr>")[0]
check("Zabbix table: a host of a sleeping machine says 'dormida (despertador)', values dimmed, no uptime, problems not alarmed",
      ("dormida (despertador)" in row, "<td class=dim>12%</td>" in row, "<td>—</td>" in row, "class=warn" in row), (True, True, True, False))
row = h[h.index("<td>Node OK</td>"):].split("</tr>")[0]
check("Zabbix table: watts from the power budget through the map's power name, uptime", ("≈ 25 W" in row, "<td>25 h</td>" in row), (True, True))
cp = text(h[h.index("<b>pve-a</b>"):].split("</div></div>")[0] + "</div>")
check("machine card (awake): the Zabbix line with CPU, memory, disk, its agent down", cp[-1],
      "Zabbix: CPU 12% · memoria 40% · disco / 56% · sin problemas · agente sin respuesta")
cg = text(h[h.index("<b>gpuhost</b>"):].split("</div></div>")[0] + "</div>")
check("machine card (asleep): frozen values said so, GPU, its problem not alarmed", cg[-1],
      "Zabbix: CPU 12% · memoria 40% · disco / 56% · GPU 37% · 61 °C · 75 W · 1 problema (peor: media) · valores de antes de dormir (hace 2 h)")
row = h[h.index("<td>node-vm</td>"):].split("</tr>")[0]
check("a VM 'on' a sleeping machine: its row says the machine sleeps, it never takes that machine's card (the card shows the machine's own host)",
      ("dormida (despertador)" in row, "GPU 37%" in cg[-1]), (True, True))
check("power: what is left under the limit, the budget's machines without a card", ("Consumo estimado ≈ 180 W de 510 W permitidos (presupuesto 600 W) · quedan 330 W" in h,
      "Otras máquinas del presupuesto de consumo: rack-x ≈ 25 W" in h), (True, True))
check("the machines' legend still sits under its heading, the cards keep their colour", ("<h2>Máquinas</h2><p class=legend>" in h,
      "<div class='card s-sleep'><b>gpuhost</b>" in h), (True, True))
hm = ov.page({**d, "bots_machine": {"name": "bots", "awake": True}, "bots": {**cb, "stacks": [{**B0, **cb["stacks"][0]}]}})
check("with Zabbix on: the bots, the build age and the Modelos block are unchanged", ("<h2>Modelos" in hm, "atrasado: la última es build b1d9f38" in hm,
      hm.index("<h2>Zabbix") < hm.index("<h2>Bots") < hm.index("<h2>Modelos")), (True, True, True))
check("the GPU machine asleep: its gate never asked by the page", gate_hits(), 0)

# ---- /mapa/state.json: precedence wake service > Zabbix availability > problems; asleep left out; src and age per node
before = gate_hits()
st, body, _ = http_get("/mapa/state.json"); sj = json.loads(body)
check("state.json: nodes", sj["nodes"], {"n-ok": "up", "n-down": "down", "n-high": "warn", "n-disaster": "down", "n-agentdown-awake": "warn", "n-only-wake": "up"})
check("state.json: asleep, unknown and outside-the-groups nodes left out, each with its src",
      {k: sj["src"][k] for k in ("n-gpu", "n-vm-on-gpu", "n-ghost-machine", "n-tenant")},
      {"n-gpu": "dormida (despertador)", "n-vm-on-gpu": "su máquina gpuhost duerme (despertador)",
       "n-ghost-machine": "sin dato del despertador (no se la consulta)", "n-tenant": "zabbix: no está en los grupos leídos"})
check("state.json: a bad node id and a junk entry of the map file dropped", ("../bad id" in sj["src"], "n-junk" in sj["src"]), (False, False))
check("state.json: src names the source, an age per node, sources live, an ISO time",
      (sj["src"]["n-disaster"], sj["src"]["n-only-wake"], sorted(sj["age"]) == sorted(set(sj["nodes"]) | {"n-gpu", "n-vm-on-gpu"}),
       sj["sources"], bool(_re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", sj["updatedAt"]))),
      ("zabbix: problema desastre", "despierta (despertador)", True, [{"id": "despertador", "live": True}, {"id": "zabbix", "live": True}], True))
WAKE3["gpuhost"]["despierta"] = True
http_get("/mapa/state.json")
check("state.json never asks a machine: no gate request, asleep or awake", gate_hits(), before)
WAKE3["gpuhost"]["despierta"] = False
saved_at = ov.ZBX["at"]; ov.ZBX["at"] = time.time() - 700
sj = ov.mapa_state()
check("state.json with a stale Zabbix read: only the wake service decides, nothing claimed from Zabbix",
      (sj["nodes"], sj["src"]["n-ok"], sj["sources"][1]["live"]),
      ({"n-agentdown-awake": "up", "n-only-wake": "up"}, "zabbix: sin dato reciente", False))
check("the page says the Zabbix data is old", "Zabbix: dato viejo (de hace 12 min)" in ov.page(ov.collect()))
ov.ZBX["at"] = saved_at
ROUTES["/estado3"] = (500, {})
sj = ov.mapa_state()
check("state.json with the wake service down: machine nodes left out, Zabbix-only nodes still shown",
      (sj["nodes"].get("n-only-wake"), sj["nodes"].get("n-disaster"), sj["sources"][0]["live"]), (None, "down", False))
ROUTES["/estado3"] = (200, WAKE3)
ov.MAPA_MAP = ""
check("no map file: /mapa/state.json is 404", http_get("/mapa/state.json")[0], 404)
ov.MAPA_MAP = mapf

# ---- outages: kept data with its age, never a slow page, never the token
ZMODE["m"] = "500"; zref()
check("Zabbix answering 500: error kept apart, the last hosts kept", (ov.ZBX["status"], ov.ZBX["why"], len(ov.ZBX["hosts"])), ("error", "http", 7))
check("the page says so with the data's age", "Zabbix error HTTP: datos de hace" in ov.page(ov.collect()))
ZMODE["m"] = "hang"; ov.ZBX_S = 0.5; ov.ZBX["groups"] = None
t0 = time.monotonic(); th = threading.Thread(target=zref); th.start()
time.sleep(0.1); t1 = time.monotonic(); hp = ov.page(ov.collect()); page_s = time.monotonic() - t1
th.join(); took = time.monotonic() - t0
check("Zabbix hanging: the read gives up on its own timeout, the page meanwhile is not slowed", (ov.ZBX["why"], took < 2.5, page_s < 1.0), ("timeout", True, True))
ZMODE["m"] = "ok"; ov.ZBX_S = 4.0
ZMODE["m"] = "drip"; ov.ZBX_CALL_S = 0.5; ov.ZBX["groups"] = None
t0 = time.monotonic(); zref(); took = time.monotonic() - t0
check("Zabbix dripping its answer (each read in time, the whole too slow): the call gives up at its total deadline", (ov.ZBX["why"], took < 2.0), ("timeout", True))
ZMODE["m"] = "huge"; ov.ZBX_CALL_S = 10; ov.ZBX["groups"] = None; zref()
check("an answer over the size cap: refused, never parsed, the last hosts kept", (ov.ZBX["why"], len(ov.ZBX["hosts"])), ("too_big", 7))
ZMODE["m"] = "ok"
saved_url = ov.ZBX_URL; ov.ZBX_URL = "http://127.0.0.1:9/api_jsonrpc.php"; ov.ZBX["groups"] = None; zref(); ov.ZBX_URL = saved_url
check("Zabbix not listening: unreachable", (ov.ZBX["status"], ov.ZBX["why"]), ("error", "unreachable"))
ZMODE["m"] = "autherr"; ov.ZBX["groups"] = None; zref(); ZMODE["m"] = "ok"
d = ov.collect(); h = ov.page(d)
check("token refused (the error echoes the token): 'rechazó el token', nothing of the error's text kept",
      (ov.ZBX["why"], "Zabbix rechazó el token" in h, ZTOKEN in h, ZTOKEN in json.dumps(d), ZTOKEN in json.dumps(ov.ZBX)), ("auth", True, False, False, False))
ZMODE["m"] = "redirect"; CATCH.clear(); ov.ZBX["groups"] = None; zref(); ZMODE["m"] = "ok"
check("a redirect is refused: the token never reaches another address", (ov.ZBX["why"], CATCH), ("redirect", []))
ZCALLS.clear(); ov.ZBX_TOKEN_FILE = os.path.join(ztmp, "missing"); zreset(); zref()
check("no token: no call, the page says 'Zabbix: sin token'", (ov.ZBX["status"], len(ZCALLS), "<p class=st>Zabbix: sin token</p>" in ov.page(ov.collect())),
      ("no_token", 0, True))
ov.ZBX_TOKEN_FILE = ztokf; ov.ZBX_ALLOW_HTTP = False; zreset(); zref()
check("plain http without OVERVIEW_ZABBIX_ALLOW_HTTP: no call", (ov.ZBX["status"], len(ZCALLS)), ("not_https", 0))
ov.ZBX_ALLOW_HTTP = True; ov.ZBX_GROUPS = ["nope"]; zreset(); zref()
check("no configured group exists: host.get never called, the page says so", (ov.ZBX["status"], [c[0] for c in ZCALLS],
      "ninguno de los 1 grupos configurados" in ov.page(ov.collect())), ("no_groups_found", ["hostgroup.get"], True))
ov.ZBX_GROUPS = []; zreset(); zref()
check("no groups configured: no call", (ov.ZBX["status"], len(ZCALLS)), ("no_groups", 1))
ov.ZBX_GROUPS = ZGROUPS_CONF; zreset(); zref()
check("the journal lines are fixed words only (never the token, the URL or an error's text)",
      (ZTOKEN in LOGS.getvalue(), [ln for ln in LOGS.getvalue().splitlines() if not _re.fullmatch(r"zabbix: [a-z_]+( \([a-z_]+\))?", ln)]), (False, []))
ov.ZBX_URL = ""
check("no Zabbix URL: no section, no key data", (ov.zbx_view(), "<h2>Zabbix" in ov.page(ov.collect())), (None, False))
ov.ZBX_URL = f"http://127.0.0.1:{ZP}/api_jsonrpc.php"

# ---- /mapa/: files under the directory only, known types, no listing, GET only
mroot = os.path.join(ztmp, "mapa"); os.makedirs(os.path.join(mroot, "img")); os.makedirs(os.path.join(mroot, ".git")); os.makedirs(os.path.join(mroot, "sub"))
out_dir = os.path.join(ztmp, "outside"); os.makedirs(out_dir)
open(os.path.join(out_dir, "secret.json"), "w").write('"OUTSIDE-SECRET"')
for name, body in (("index.html", "<!doctype html>MAPA"), ("script.js", "var a=1"), ("style.css", "body{}"), ("preset.json", '{"nodes":[]}'),
                   ("img/a.png", "PNG"), ("img/b.svg", "<svg/>"), ("notes.txt", "x"), (".git/config", "OUTSIDE-SECRET"), ("sub/index.html", "SUB"),
                   ("state.json", "STATIC")):
    open(os.path.join(mroot, name), "w").write(body)
os.symlink(os.path.join(mroot, "script.js"), os.path.join(mroot, "link-in.js"))
os.symlink(os.path.join(out_dir, "secret.json"), os.path.join(mroot, "link-out.json"))
os.symlink(out_dir, os.path.join(mroot, "dir-link"))
os.symlink(os.path.join(mroot, ".git", "config"), os.path.join(mroot, "link-hidden.json"))
os.mkfifo(os.path.join(mroot, "fifo.js"))
ov.MAPA_DIR = mroot
okp = {"/mapa/": ("text/html; charset=utf-8", b"<!doctype html>MAPA"), "/mapa/script.js": ("text/javascript; charset=utf-8", b"var a=1"),
       "/mapa/style.css": ("text/css; charset=utf-8", b"body{}"), "/mapa/preset.json": ("application/json", b'{"nodes":[]}'),
       "/mapa/img/a.png": ("image/png", b"PNG"), "/mapa/img/b.svg": ("image/svg+xml", b"<svg/>"), "/mapa/link-in.js": ("text/javascript; charset=utf-8", b"var a=1"),
       "/mapa/index.html?v=19": ("text/html; charset=utf-8", b"<!doctype html>MAPA")}
got = {}
for pth, (ct, body) in okp.items():
    stt, b, r = http_get(pth); got[pth] = (stt, r.getheader("Content-Type"), b, r.getheader("X-Content-Type-Options"))
check("/mapa/: the build's files with their types, a symlink inside the directory allowed, nosniff",
      {k: v for k, v in got.items() if v != (200, okp[k][0], okp[k][1], "nosniff")}, {})
bad = ["/mapa/../overview.py", "/mapa/%2e%2e/outside/secret.json", "/mapa/..%2foutside%2fsecret.json", "/mapa/.git/config", "/mapa/%2egit/config",
       "/mapa/link-out.json", "/mapa/dir-link/secret.json", "/mapa/sub/", "/mapa/img/", "/mapa/notes.txt", "/mapa//etc/passwd", "/mapa/%00.json",
       "/mapa/img%5c..%5c..%5coutside%5csecret.json", "/mapa/%ff.json", "/mapa/img/../../outside/secret.json", "/mapa/sub", "/mapa/link-hidden.json", "/mapa/fifo.js"]
t0 = time.monotonic(); res = {pth: http_get(pth)[:2] for pth in bad}; bad_s = time.monotonic() - t0
check("/mapa/: traversal, encoded traversal, hidden files, symlinks out, directories (no listing), other types: all 404, nothing outside read",
      ({k: v[0] for k, v in res.items() if v[0] != 404 or b"OUTSIDE-SECRET" in v[1]}, bad_s < 5), ({}, True))
big = os.urandom(300_000); open(os.path.join(mroot, "big.png"), "wb").write(big)
stt, b, r = http_get("/mapa/big.png")
check("/mapa/: a larger file sent whole in chunks, its length announced", (stt, b == big, r.getheader("Content-Length")), (200, True, "300000"))
stt, b, r = http_get("/mapa")
check("/mapa redirects to /mapa/", (stt, r.getheader("Location")), (301, "/mapa/"))
check("/mapa/state.json is the live state, never a file of the same name", (json.loads(http_get("/mapa/state.json")[1]).get("nodes") is not None), True)
check("/mapa/: GET only", (http_get("/mapa/index.html", "POST")[0], http_get("/mapa/index.html", "PUT")[0]), (501, 501))
check("the page links the map when it is configured", "<a href=/mapa/" in ov.page(ov.collect()))
ov.MAPA_DIR = ""
check("no OVERVIEW_MAPA_DIR: /mapa/ is 404, no link", (http_get("/mapa/")[0], "<a href=/mapa/" in ov.page(ov.collect())), (404, False))

# ---- the unit: the Zabbix credential line, commented, and its file path like the gate's view token
unit = open(os.path.join(HERE, "bridgeai-overview.service")).read()
check("unit: commented LoadCredential for zabbix.token and OVERVIEW_ZABBIX_TOKEN_FILE=%d/zabbix.token",
      ("\n#LoadCredential=zabbix.token:/etc/bridgeai-overview/zabbix.token\n" in unit, "\nEnvironment=OVERVIEW_ZABBIX_TOKEN_FILE=%d/zabbix.token\n" in unit), (True, True))
check("no token anywhere in what the selftest printed or served", ZTOKEN in LOGS.getvalue(), False)
ov.ZBX_URL = ""

# ==== the GPU machine's containers and models (/host/inventory): read only while awake, the last one shown while asleep ====
ov.ZBX_URL, ov.POWER, ov.STACKS, ov.SERVERS, ov.MAPA_MAP = "", "", "", [], ""
ov.CACHE.update(inv=None, inv_at=0, thermal=None, thermal_at=0, run=None, state_refused_at=0)
WAKE4 = {"gpuA": {"despierta": True, "visto": NOW, "motivos": []}}
ROUTES["/estado4"] = (200, WAKE4)
tok4 = os.path.join(tempfile.mkdtemp(prefix="overview-inv-"), "view.token"); open(tok4, "w").write("view-token-4")
ov.WAKE, ov.GATE, ov.GATE_MACHINE, ov.TOKEN_FILE, ov.VIEW_TOKEN_FILE = f"http://127.0.0.1:{P}/estado4", f"http://127.0.0.1:{P}/g4", "gpuA", "", tok4
SVC4 = {n: {"state": st, "since": NOW - 300, "leases": 1 if st == "busy" else 0, "last_stop": None, "comfy": None}
        for n, st in (("llm", "ready"), ("imggen", "busy"), ("stt", "starting"), ("tts", "stopping"), ("vidgen", "stopped"))}
SVC4["imggen"]["comfy"] = True
SVC4["upscaler"] = {"state": "evicted", "since": NOW - 90, "leases": 0, "last_stop": {"reason": "evicted", "t": NOW - 90}, "comfy": None}
SVC4["mosher"] = {"state": "stopped", "since": None, "leases": 0, "last_stop": None, "comfy": None}
SVC4["<b>x</b>"] = {"state": "ready"}
img = lambda k: str(k) * 12
CONT4 = [{"name": n, "kind": "service", "state": "running" if SVC4[n]["state"] in ("ready", "busy", "starting", "stopping") else "exited",
          "image": img(i), "tag": f"{n}:latest", "created": NOW - 3 * 86400, "current": True, "started": NOW - 300, "finished": None}
         for i, n in enumerate(("llm", "imggen", "stt", "tts", "vidgen", "upscaler"), 1)]
CONT4[0]["llm"] = {"model": "main.gguf", "mmproj": "../../etc/passwd"}
CONT4 += [{"name": "anadoc", "kind": "place", "state": "running", "image": "a" * 12, "tag": "bridgeai-place-resolve:latest", "created": NOW - 9 * 86400,
           "current": True, "started": NOW - 600, "place": "ana", "account": "ana", "type": "resolve"},
          {"name": "bobgamesdoc", "kind": "place", "state": "paused", "image": "b" * 12, "tag": "bridgeai-place-steam:latest", "created": NOW - 86400,
           "current": False, "started": NOW - 7200, "place": "bobgames", "account": None, "type": "steam"},
          {"name": "caldoc", "kind": "place", "state": "running", "image": "c" * 12, "tag": "bridgeai-place:latest", "created": NOW - 86400,
           "current": True, "started": NOW - 60, "place": "cal", "account": "cal", "type": "desktop"},
          {"name": "dandoc", "kind": "place", "state": "exited", "image": "d" * 12, "tag": "bridgeai-place-quake:latest", "created": NOW - 86400,
           "current": None, "finished": NOW - 4000, "place": "dan", "account": None, "type": "quake"},
          {"name": "<script>x</script>doc", "kind": "place", "state": "running"},
          {"name": "helper", "kind": "other", "state": "running", "image": "e" * 12, "tag": "<i>tag</i>"}]
MODELS4 = [{"name": "main.gguf", "bytes": 5_154_941_280, "services": ["llm"], "loaded": True, "llm_pick": True},
           {"name": "other-4b.gguf", "bytes": 2_740_937_888, "services": ["llm"], "loaded": False, "llm_pick": False},
           {"name": "diffusion_models/flux.safetensors", "bytes": 7_751_105_712, "services": ["imggen"], "loaded": None},
           {"name": "mobiuslabs/whisper", "bytes": 1_621_667_654, "services": ["stt"], "loaded": False},
           {"name": "../../etc/shadow", "bytes": 1}, {"name": "<img src=x>.gguf", "bytes": 1}]
INV4 = {"at": NOW - 20, "ok": True, "containers": CONT4, "services": SVC4, "models": MODELS4, "models_at": NOW - 300, "skipped": 2, "truncated": False}
ROUTES["/g4/host/inventory"] = (200, INV4)
ROUTES["/g4/host/overview"] = (200, {"places": [{"place": "ana", "running": True, "viewers": 1}, {"place": "cal", "running": True, "viewers": 0}],
                                     "host": {}, "running": 2, "watched": 1})
d = ov.collect(); h = ov.page(d)
inv = d["inventory"]["data"]
check("inventory: read while the GPU machine is awake, cleaned (bad names and paths dropped, llm's odd mmproj dropped)",
      (d["inventory"]["live"], sorted(c["name"] for c in inv["containers"]), "<b>x</b>" in inv["services"],
       [m["name"] for m in inv["models"]], [c.get("llm") for c in inv["containers"] if c["name"] == "llm"]),
      (True, ["anadoc", "bobgamesdoc", "caldoc", "dandoc", "helper", "imggen", "llm", "stt", "tts", "upscaler", "vidgen"], False,
       ["main.gguf", "other-4b.gguf", "diffusion_models/flux.safetensors", "mobiuslabs/whisper"], [{"model": "main.gguf", "mmproj": None}]))
blk = h[h.index("<h2>Contenedores y modelos"):h.index("<h2>Servidores de juego")]
for svc, cls, word in (("llm", "s-on", "listo"), ("imggen", "s-busy", "trabajando"), ("stt", "s-wake", "arrancando"), ("tts", "s-wake", "apagándose"),
                       ("vidgen", "s-sleep", "parado"), ("upscaler", "s-hold", "desalojado")):
    check(f"inventory: service {svc} is '{word}' with its colour", f"<tr><td>{svc}</td><td><span class='chip {cls}'>{word}</span>" in blk)
check("inventory: a gate service with no container and no history is not listed (not installed on this host)", "<td>mosher</td>" in blk, False)
check("inventory: ComfyUI loaded, the eviction with its time, one request", ("ComfyUI cargado" in blk, "desalojado para dar lugar a otro · " in blk,
                                                                           "1 pedido</span>" in blk), (True, True, True))
for place, cls, word in (("anadoc", "s-busy", "en uso"), ("bobgamesdoc", "s-hold", "congelado"), ("caldoc", "s-on", "abierto"), ("dandoc", "s-sleep", "cerrado")):
    check(f"inventory: place {place} is '{word}'", f"<span class='chip {cls}'>{word}</span>" in blk.split(f"<td>{place}</td>")[1].split("</tr>")[0])
check("inventory: account (from the label, a dash when unknown) and type of each place", ("<td>—</td><td>juegos (Steam)</td>" in blk, "<td>ana</td><td>edición (Resolve)</td>" in blk,
                                                  "<td>dandoc</td><td>—</td><td>servidor Quake</td>" in blk), (True, True, True))
check("inventory: build colours (red: older than 7 days, yellow: a newer build waits, green: the tag's image)",
      ("class='b b-old'" in blk.split("<td>anadoc</td>")[1].split("</tr>")[0], "class='b b-behind'" in blk.split("<td>bobgamesdoc</td>")[1].split("</tr>")[0],
       "class='b b-ok'" in blk.split("<td>llm</td>")[1].split("</tr>")[0]), (True, True, True))
check("inventory: models in VRAM, on disk, and loaded per request; the llm's pick named; sizes",
      ("<div class='m vram'><span class=node></span><span class=mn>main.gguf</span><span class=ms>5.2 GB</span>" in blk, "el que carga llm" in blk,
       "<div class='m disk'><span class=node></span><span class=mn>other-4b.gguf</span>" in blk, "<div class='m maybe'>" in blk,
       "Modelos · 4 en disco, 1 en VRAM ahora" in blk, "2 archivos sin listar" in blk), (True,) * 6)
check("inventory: no markup from the gate reaches the page (names and tags outside their patterns are dropped)",
      ("<script>x" in h, "<i>tag" in h, "<img src=x>" in h, "&lt;i&gt;tag" in blk), (False, False, False, False))
check("inventory: a legend for the states and one for the builds", ("<span class='lg s-hold'>desalojado o congelado</span>" in blk, "class='legend blg'" in blk), (True, True))
n_inv = HITS.get("/g4/host/inventory", 0)
WAKE4["gpuA"]["despierta"] = False
d = ov.collect(); h = ov.page(d)
check("inventory: a sleeping machine is never asked", HITS.get("/g4/host/inventory", 0), n_inv)
check("inventory: asleep, the last read is shown with its age and why", ("Lectura de hace" in h and "la máquina duerme (no se la despierta para mirar)" in h,
                                                                        "main.gguf" in h), (True, True))
ov.CACHE.update(inv=None, inv_at=0)
check("inventory: asleep and never read: one line", "Sin inventario: la máquina duerme" in ov.page(ov.collect()))
WAKE4["gpuA"]["despierta"] = True
ROUTES["/g4/host/inventory"] = (403, {"why": "view_only"})
check("inventory: a gate without /host/inventory yet: said so", "el gate todavía no da el inventario" in ov.page(ov.collect()))
ROUTES["/g4/host/inventory"] = (200, INV4)
ov.collect()                                       # a good read in the cache
ROUTES["/g4/host/inventory"] = (200, ["not", "an", "inventory"])
d = ov.collect(); h = ov.page(d)
check("inventory: a 200 the page cannot read is not live: the cached read is shown with its age, the page still renders",
      (d["inventory"]["live"], "Lectura de hace" in h and "main.gguf" in h), (False, True))
ov.CACHE.update(inv=None, inv_at=0)
check("inventory: a 200 the page cannot read and nothing cached: one line, no error", "Sin inventario: el gate no respondió" in ov.page(ov.collect()))
ROUTES["/g4/host/inventory"] = (200, INV4)

# ==== Permanente and Tareas: the always-on machines' pushes (drop listener) ====
ddir = tempfile.mkdtemp(prefix="overview-drop-")
DTOK = {"waker": "drop-waker-token-0123456789", "data": "drop-data-token-0123456789"}
for lab, t in DTOK.items():
    open(os.path.join(ddir, lab), "w").write(t + "\n")
    os.environ[ov.DROP_LABELS[lab]] = os.path.join(ddir, lab)
ov.DROP_LISTEN = "127.0.0.1:0"
dsrv = ov.DropServer(("127.0.0.1", 0), ov.DropHandler)
threading.Thread(target=dsrv.serve_forever, daemon=True).start()
DP = dsrv.server_address[1]


def drop_post(path, body, token=None, method="POST", raw=None):
    c = http.client.HTTPConnection("127.0.0.1", DP, timeout=10)
    b = raw if raw is not None else json.dumps(body).encode()
    c.request(method, path, body=b if method == "POST" else None, headers={"Authorization": "Bearer " + token} if token else {})
    r = c.getresponse(); out = r.read(); c.close()
    return r.status, out


SECRET4 = "PERSON-TEXT-never-on-the-page"
U = lambda name, **kw: dict({"name": name, "scope": "system", "load": "loaded", "active": "active", "sub": "running", "since": NOW - 7200,
                             "result": "success", "status": 0, "restarts": 0, "last_error": None}, **kw)
PUSH_VM = {"v": 1, "label": "waker", "at": NOW - 5, "up_s": 86400 * 3, "units": [
    U("waker.service"), U("bridgeai-power.service", restarts=2),
    U("bridgeai-door.service", active="failed", sub="failed", result="exit-code", status=1, last_error={"t": NOW - 120, "result": "exit-code", "status": 1}),
    U("broker-shadow.service", load="not-found", active="inactive"),
    U("tgapi-cleanup.timer", sub="waiting", last_trigger=NOW - 1800, next=NOW + 1800),
    U("tgapi-cleanup.service", active="inactive", sub="dead", since=NOW - 1790),
    U("<script>.service"), U("x.service", description=SECRET4)], "nfs": {"active": True, "exports": 2, "clients": 1}}
PUSH_ES = {"v": 1, "label": "data", "at": NOW - 10, "up_s": 3600, "units": [
    U("nfs-server.service"), U("aibridge-worker-agenda.timer", scope="user", last_trigger=NOW - 20, next=NOW + 40),
    U("aibridge-worker-agenda.service", scope="user", active="activating", sub="start"),
    U("aibridge-worker-subs.timer", scope="user", last_trigger=NOW - 3600, next=NOW + 7200),
    U("aibridge-worker-subs.service", scope="user", active="inactive", sub="dead", result="exit-code", status=3,
      last_error={"t": NOW - 3500, "result": "exit-code", "status": 3})],
    "nfs": {"active": True, "exports": 44, "clients": 1},
    "workers": {"runs": [{"type": "subs", "stack": "ana", "last_run": NOW - 3600, "result": "ok", "rc": 0, "secs": 3300, "waiting": 0},
                         {"type": "jobnight", "stack": "bob", "last_run": NOW - 9000, "result": "send", "rc": 1, "secs": 60, "waiting": 2},
                         {"type": "revista", "stack": "cal", "last_run": None, "result": None},
                         {"type": "evil", "stack": "ana"}, {"type": "subs", "stack": "<b>x</b>"}],
                "agenda": [{"stack": "ana", "entries": 4, "paused": 1, "reminders": 2, "retrying": 1, "running": 0, "next": NOW + 600, "read": NOW - 30,
                            "send": "ok", "problem": None, "notices": 3, "label": SECRET4},
                           {"stack": "bob", "entries": None, "problem": "agenda_unreadable", "notices": None},
                           {"stack": "cal", "entries": 1, "reminders": 1, "send": "no_route", "notices": 0}],
                "jobs": [{"stack": "ana", "running": 1, "queued": 2, "cut_24h": 1, "failed_24h": 0, "labels": [SECRET4]},
                         {"stack": "bob", "unreadable": True}]}}
check("drop: no token 401, the other label's token 401, a wrong path 404, GET 405",
      (drop_post("/drop/waker", PUSH_VM)[0], drop_post("/drop/waker", PUSH_VM, DTOK["data"])[0], drop_post("/drop/other", PUSH_VM, DTOK["waker"])[0],
       drop_post("/drop/waker", None, DTOK["waker"], "GET")[0]), (401, 401, 404, 405))
check("drop: not JSON 400, a payload of another label 400, over 64 KB 413, a query string refused",
      (drop_post("/drop/waker", None, DTOK["waker"], raw=b"{nope")[0], drop_post("/drop/waker", PUSH_ES, DTOK["waker"])[0],
       drop_post("/drop/waker", None, DTOK["waker"], raw=b"x" * 70000)[0], drop_post("/drop/waker?a=1", PUSH_VM, DTOK["waker"])[0]), (400, 400, 413, 404))
import socket
t0 = time.time()
sk = socket.create_connection(("127.0.0.1", DP), timeout=5)
sk.sendall(b"POST /drop/waker HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer wrong\r\nContent-Length: 60000\r\n\r\n")
first = sk.recv(64); sk.close()
check("drop: a wrong token is refused before any body is read (no wait for the 60 KB it announced)",
      (first.startswith(b"HTTP/1.0 401"), time.time() - t0 < 3), (True, True))
idle = [socket.create_connection(("127.0.0.1", DP), timeout=5) for _ in range(8)]
time.sleep(0.3)
extra = socket.create_connection(("127.0.0.1", DP), timeout=5)
t0 = time.time()
try:
    got = extra.recv(64)
except OSError:
    got = b""
check("drop: at most 8 connections at once: one more is closed at once (no thread piles up)", (got, time.time() - t0 < 3), (b"", True))
extra.close()
for x in idle:
    x.close()
time.sleep(0.3)
check("drop: the slots come back once those connections close", drop_post("/drop/waker", None, DTOK["waker"], raw=b"{nope")[0], 400)
check("drop: an error field of the wrong type is a word, never a crash of the listener",
      ov.clean_status({"v": 1, "label": "data", "at": NOW, "units": [], "workers": {"error": ["x"]}}, "data")["workers"]["error"], "unknown")
check("drop: nothing taken from the refused pushes", ov.DROP, {})
check("drop: the right token and payload are taken (200)", (drop_post("/drop/waker", PUSH_VM, DTOK["waker"]), drop_post("/drop/data", PUSH_ES, DTOK["data"])[0]),
      ((200, b'{"ok": true}'), 200))
d = ov.collect(); h = ov.page(d)
perm = h[h.index("<h2>Permanente"):]
vm = perm[:perm.index("máquina de los datos")]
check("permanente: the wake service machine's card: a failed unit makes it 'con problemas', its error and code shown", ("<span class=tag>1 con problemas</span>" in vm,
      "<li class='s-alert'><b>bridgeai-door</b> <span class='chip s-alert'>falló</span>" in vm, "último error" in vm and "exit-code, código 1" in vm),
      (True, True, True))
check("permanente: an active service with its start and restarts; a missing one 'no instalada'; a timer with last and next run, its service inside",
      ("<b>waker</b> <span class='chip s-on'>activo</span>" in vm, "2 reinicios" in vm, "<b>broker-shadow</b> <span class='chip s-sleep'>no instalada</span>" in vm,
       "<b>tgapi-cleanup</b> <span class='chip s-on'>esperando su hora</span>" in vm and "próxima" in vm, vm.count("<b>tgapi-cleanup</b>")), (True, True, True, True, 1))
check("permanente: what this page sees itself (wake service, itself) and the NFS counts", ("<b>despertador</b> <span class='chip s-on'>contesta /estado</span>" in vm,
      "<b>esta página</b>" in vm, "2 exportaciones a 1 cliente" in vm), (True, True, True))
es = perm[perm.index("máquina de los datos"):]
check("permanente: the data machine: the agenda tick running now, the subs timer with its last run's failure",
      ("<b>aibridge-worker-agenda</b> <span class=sub>(usuario)</span> <span class='chip s-busy'>corriendo ahora</span>" in es,
       "<b>aibridge-worker-subs</b> <span class=sub>(usuario)</span> <span class='chip s-alert'>la última corrida falló</span>" in es), (True, True))
tk = h[h.index("<h2>Tareas"):]
check("tareas: last run, result, next run per worker and bot; a bad type or stack dropped",
      ("<tr><td>subs</td><td>ana</td>" in tk and "<span class='chip s-on'>bien</span>" in tk.split("<td>ana</td>")[1].split("</tr>")[0],
       "<span class='chip s-alert'>no se pudo enviar</span><span class=sub>código 1</span>" in tk, "<span class='chip s-sleep'>nunca corrió</span>" in tk,
       "evil" in tk, "&lt;b&gt;" in tk or "<b>x</b>" in tk), (True, True, True, False, False))
check("tareas: the agenda's counts, the notices held, a problem, a bot that cannot be reached with reminders pending",
      ("<tr><td>ana</td><td><span class='chip s-on'>bien</span></td><td>4 <span class=sub>1 en pausa</span></td><td>2</td><td>1</td><td>3</td>" in tk,
       "<span class='chip s-alert'>agenda ilegible</span>" in tk, "<span class='chip s-alert'>sin ruta al bot</span>" in tk), (True, True, True))
check("tareas: the job ledger counts (cut in warn colour) and an unreadable one said", ("<td>1</td><td>2</td><td><span class=warn>1</span></td><td>0</td>" in tk,
      "no legible para el usuario del worker" in tk), (True, True))
dj = json.dumps(d)
check("drop: no label, text, description or token of a push reaches the page or the JSON",
      (SECRET4 in h, SECRET4 in dj, any(t in h or t in dj for t in DTOK.values()), "<script>" in perm), (False, False, False, False))
ov.DROP["data"]["received"] = NOW - 900
h = ov.page(ov.collect())
check("drop: a push older than 3 min: the card says so, Tareas says the data is old", ("último dato hace 15 min" in h, "el envío no llega" in h), (True, True))
ov.DROP.clear(); os.environ.pop(ov.DROP_LABELS["data"])
h = ov.page(ov.collect())
check("drop: nothing pushed yet: the wake service machine still shows what the page sees itself, the data machine 'envío sin configurar' without its token",
      ("<b>esta página</b>" in h, "envío sin configurar" in h, "Sin datos: la máquina de los datos no envió su estado todavía" in h), (True, True, True))
unit = open(os.path.join(HERE, "bridgeai-overview.service")).read()
check("unit: commented LoadCredential lines for the two drop tokens and their files", all(x in unit for x in (
    "#LoadCredential=drop-waker.token:/etc/bridgeai-overview/drop-waker.token", "#LoadCredential=drop-data.token:/etc/bridgeai-overview/drop-data.token",
    "Environment=OVERVIEW_DROP_TOKEN_FILE_WAKER=%d/drop-waker.token", "Environment=OVERVIEW_DROP_TOKEN_FILE_DATA=%d/drop-data.token")))
dsrv.shutdown()

print("ALL OK" if not fails else f"{len(fails)} FAILED")
sys.exit(1 if fails else 0)
