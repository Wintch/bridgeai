#!/usr/bin/env python3
"""The door: one web front for every place (see ../places/DOOR.md). Runs on an always-on machine behind nginx, which terminates TLS and proxies.

  door.py serve                         the service (listens on 127.0.0.1 only; nginx is the only client)
  door.py passwd PERSON                 sets PERSON's door password (run as root; asked twice on the terminal, stored as a scrypt hash owned by
                                        the door's user; never printed)
  door.py check                         validates the configuration and the secret files, prints what is missing

For people with games, the state page also shows the game servers in door.json's "game_servers" (Quake III getstatus over UDP, cached 15 s):
map, players and their in-game names, so they see whether somebody is playing before they switch on.

What it does, per person: a login (password, rate-limited), a page with the person's place (asleep / off / starting / open, the time left) and three
actions: Encender (wakes the GPU host through the wake service when it does not answer, then opens the place through the GPU gate), Entrar (the
desktop, proxied by nginx through this door) and Cerrar. Everything the gate decides stays in the gate: idle clock, open game, hold. The door holds,
per person, only the place's gate token and its basic-auth line (files 0600 owned by the door's user), and never sends either to the browser.

nginx asks GET /_door/auth for every request outside /_door/ (auth_request): 200 with X-Door-Upstream (the place's LAN address:port) and
X-Door-Auth (the place's Authorization header) when the session is valid and the place is open, 401 otherwise (nginx then sends the browser to
the login or the state page). Stdlib only.
"""
import base64, getpass, hashlib, hmac, html, http.server, json, os, re, secrets, socket, socketserver, sys, threading, time, urllib.error, urllib.request

CONF = os.environ.get("DOOR_CONF", "/etc/bridgeai-door/door.json")
NAME_OK = re.compile(r"[a-z][a-z0-9]{1,11}")
SESSION_S = 12 * 3600
FAILS_PER_IP, FAILS_WINDOW = 10, 900          # failed logins one address may make in the window
FAILS_PER_USER = 20                           # failed logins on one name in the window (then that name waits)
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
TICKET_S, TICKETS_PER_PERSON = 300, 3          # a one-time way in lasts 5 min; at most 3 alive per person
TICKET_OK = re.compile(r"[A-Za-z0-9_-]{16,64}")


def load_conf(path=None):
    with open(path or CONF) as f:
        c = json.load(f)
    c.setdefault("listen", "127.0.0.1:8095")
    c.setdefault("people", {})
    c.setdefault("secrets_dir", os.path.dirname(path or CONF))
    c.setdefault("desktops_dir", "/usr/local/share/bridgeai-door/desktops")     # the showroom's previews (desktops/*.webp of the repo)
    c.setdefault("game_servers", [])                  # [{"label", "addr": "HOST:PORT", "kind": "quake3"}]: "Jugando ahora" for people with games
    return c


def hash_password(pw, salt=None):
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, dklen=32, **SCRYPT)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(h).decode()


def check_password(pw, stored):
    try:
        kind, salt, h = stored.split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), dklen=32, **SCRYPT)
        return hmac.compare_digest(got, base64.b64decode(h))
    except (ValueError, TypeError):
        return False


def read_secret(conf, person, kind):
    """kind: 'pass' (scrypt hash), 'token' (the place's gate token), 'basic' (the place's 'Basic ...' header value)."""
    if not NAME_OK.fullmatch(person or ""):
        return ""
    try:
        with open(os.path.join(conf["secrets_dir"], person + "." + kind)) as f:
            return f.read().strip()
    except OSError:
        return ""


class Limits:
    """Failed-login counters by address and by name, in memory (a restart forgets them: acceptable, it is not the only guard)."""

    def __init__(self):
        self.lock, self.by = threading.Lock(), {}

    def _recent(self, key, now):
        v = [t for t in self.by.get(key, []) if now - t < FAILS_WINDOW]
        self.by[key] = v
        return v

    def blocked(self, ip, user, now=None):
        now = time.time() if now is None else now
        with self.lock:
            return len(self._recent("ip:" + ip, now)) >= FAILS_PER_IP or len(self._recent("user:" + user, now)) >= FAILS_PER_USER

    def fail(self, ip, user, now=None):
        now = time.time() if now is None else now
        with self.lock:
            for k in ("ip:" + ip, "user:" + user):
                self._recent(k, now).append(now)
            if len(self.by) > 10000:
                self.by = {k: v for k, v in self.by.items() if v and now - v[-1] < FAILS_WINDOW}


class Tickets:
    """One-time ways in (the gift card's QR, later the bot's link): a random token, kept only as its hash, for one person, used once and
    gone after TICKET_S. Opening the link shows a page; only its button (a POST) uses the token, so a link preview cannot burn it."""

    def __init__(self):
        self.lock, self.by = threading.Lock(), {}

    def _sweep(self, now):
        self.by = {k: v for k, v in self.by.items() if v[1] > now}

    def mint(self, who, now, ttl=None):
        tok = secrets.token_urlsafe(16)
        with self.lock:
            self._sweep(now)
            mine = sorted((v[1], k) for k, v in self.by.items() if v[0] == who)
            for _, k in mine[:max(0, len(mine) - TICKETS_PER_PERSON + 1)]:      # at most TICKETS_PER_PERSON alive: the oldest goes
                del self.by[k]
            self.by[hashlib.sha256(tok.encode()).hexdigest()] = (who, now + (ttl or TICKET_S))
        return tok

    def peek(self, tok, now):
        with self.lock:
            self._sweep(now)
            v = self.by.get(hashlib.sha256(tok.encode()).hexdigest())
        return v[0] if v else None

    def use(self, tok, now):
        with self.lock:
            self._sweep(now)
            v = self.by.pop(hashlib.sha256(tok.encode()).hexdigest(), None)
        return v[0] if v else None


class Sessions:
    def __init__(self):
        self.lock, self.s = threading.Lock(), {}

    def new(self, person, now=None):
        now = time.time() if now is None else now
        sid, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
        with self.lock:
            self.s = {k: v for k, v in self.s.items() if v["exp"] > now}
            self.s[sid] = {"person": person, "exp": now + SESSION_S, "csrf": csrf}
        return sid

    def get(self, sid, now=None):
        now = time.time() if now is None else now
        with self.lock:
            v = self.s.get(sid or "")
            return v if v and v["exp"] > now else None

    def drop(self, sid):
        with self.lock:
            self.s.pop(sid or "", None)


def http_json(method, url, token=None, timeout=8, body=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body or {}).encode() if method == "POST" else None,
                                 headers={"Authorization": "Bearer " + token} if token else {})
    if method == "POST":
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (OSError, ValueError):
        return 0, {}


GAME_KINDS = ("quake3",)
GAME_NAMES = {"quake3": "Quake III"}                 # the label of a game server entry that has none
GAMES_TTL, GAMES_ASK_S, GAMES_WAIT_S, GAMES_NAMES = 15, 1.5, 2.0, 16
ADDR_OK = re.compile(r"[A-Za-z0-9.\-]{1,253}:\d{1,5}")


def q3_status(addr, timeout=GAMES_ASK_S):
    """{map, max, players: [names], bots: n} from a Quake III server's getstatus over UDP, or None when it does not answer (same protocol as
    ../overview/overview.py). Names lose the colour codes (^1, ^7 ...) and control characters; the caller escapes them. Players with ping 0
    are the server's own bots, not people: they are only counted (bots), never listed nor counted as players.
    The socket is connected to the server: only its answer is read (a datagram from any other address is dropped by the kernel) and a
    closed port fails at once (the ICMP error comes back on recv) instead of waiting the whole timeout."""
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
    players, bots = [], 0
    for ln in lines[2:]:
        p = ln.split(" ", 2)
        if len(p) == 3 and p[0].lstrip("-").isdigit():
            if p[1] == "0":   # ping 0: a bot the server runs, not a person
                bots += 1
                continue
            players.append(re.sub(r"[\x00-\x1f\x7f]", "", re.sub(r"\^[0-9A-Za-z]", "", p[2].strip().strip('"')))[:32])
    mx = v.get("sv_maxclients", "")
    return {"map": v.get("mapname", "")[:40], "max": int(mx) if mx.isdigit() else None, "players": players, "bots": bots}


class GameServers:
    """The game servers' status for the state page: asked in parallel, at most once per server per GAMES_TTL seconds whatever the number of page
    loads (a query in flight counts), and a page never waits more than GAMES_WAIT_S for them."""

    def __init__(self, servers, query=q3_status, now=time.time):
        # an entry without a label shows as the game's name: its HOST:PORT never reaches this internet-facing page
        self.servers = [{**s, "label": str(s.get("label") or GAME_NAMES.get(s.get("kind", "quake3"), "?"))} for s in servers or []
                        if isinstance(s, dict) and s.get("kind", "quake3") in GAME_KINDS and ADDR_OK.fullmatch(str(s.get("addr", "")))]
        self.query, self.now = query, now
        self.lock, self.seen, self.busy = threading.Lock(), {}, {}      # addr -> (time asked, result or None); addr -> Event while asking

    def _ask(self, addr, done):
        try:
            r = self.query(addr)
        except Exception:
            r = None
        with self.lock:
            self.seen[addr] = (self.seen[addr][0], r)
        done.set()

    def refresh(self):
        """Starts a query for every server not asked in the last GAMES_TTL seconds; returns what to wait for (the queries in flight)."""
        waits = []
        with self.lock:
            for a in {s["addr"] for s in self.servers}:
                if a in self.busy and not self.busy[a].is_set():
                    waits.append(self.busy[a])
                    continue
                t, old = self.seen.get(a, (None, None))
                if t is None or self.now() - t >= GAMES_TTL:
                    done = self.busy[a] = threading.Event()
                    self.seen[a] = (self.now(), old)
                    threading.Thread(target=self._ask, args=(a, done), daemon=True).start()
                    waits.append(done)
        return waits

    def status(self, waits=None, wait=GAMES_WAIT_S):
        """[{label, up, map, max, players}] once the queries in flight answered or wait seconds passed (then the last known answer)."""
        waits = self.refresh() if waits is None else waits
        end = time.monotonic() + wait
        for w in waits:
            w.wait(max(0.0, end - time.monotonic()))
        with self.lock:
            out = []
            for s in self.servers:
                r = self.seen.get(s["addr"], (0, None))[1]
                out.append({"label": s["label"], "up": r is not None, **(r or {})})
            return out


class Door:
    def __init__(self, conf, gate=http_json, now=time.time):
        self.conf, self.gate, self.now = conf, gate, now
        self.sessions, self.limits, self.tickets = Sessions(), Limits(), Tickets()
        self.known = {}            # person -> the last spec / opened_at / closed_at the gate gave: still shown while the machine sleeps
        self.games = GameServers(conf.get("game_servers"))
        self.waking = {}                                  # person -> time Encender was pressed (the page shows "starting")
        self.cache = {}                                   # person -> (time, state): nginx asks /_door/auth on every request
        self.choice = {}                                  # person -> the desktop look they last chose here
        self.woke, self.timings = {}, []                  # person -> the host was asleep at Encender; [(kind, seconds)] of the last starts

    def state_cached(self, who, ttl=10):
        t, st = self.cache.get(who, (0, None))
        if st is None or self.now() - t > ttl:
            st = self.state(who)
            self.cache[who] = (self.now(), st)
        return st

    def person(self, name):
        return self.conf["people"].get(name) if NAME_OK.fullmatch(name or "") else None

    def state(self, who):
        """{state: asleep|off|starting|open, closes_in_min, ...} of the person's place, from the gate."""
        p = self.person(who)
        code, st = self.gate("GET", self.conf["gate"].rstrip("/") + "/place/state", read_secret(self.conf, who, "token"))
        if code == 0:
            return {"state": "starting" if self.now() - self.waking.get(who, 0) < 180 else "asleep"}
        if code != 200:
            return {"state": "error", "why": st.get("why", code)}
        m = st.get("maintenance") if isinstance(st.get("maintenance"), dict) else None
        if m and not st.get("running"):         # B29: the operator's maintenance on the host: say until when, offer no start
            return {"state": "maintenance", "until": m.get("until") if isinstance(m.get("until"), int) else None, "owner": m.get("owner")}
        host = st.get("host") if isinstance(st.get("host"), dict) else None
        k = self.known.setdefault(who, {})
        k.update({f: st[f] for f in ("spec", "opened_at", "closed_at") if st.get(f)})
        if st.get("running"):
            t0 = self.waking.pop(who, None)
            if t0:                                        # how long this start took: the next estimate learns from it
                self.timings.append(("wake" if self.woke.pop(who, False) else "warm", round(self.now() - t0)))
                del self.timings[:-20]
            return {"state": "open", "closes_in_min": st.get("closes_in_min"), "label": p.get("label", who), "host": host, "prep": st.get("prep"),
                    "shaders": st.get("shaders") if isinstance(st.get("shaders"), dict) else None}
        return {"state": "starting" if self.now() - self.waking.get(who, 0) < 180 else "off", "host": host}

    def eta_guess(self, kind):
        """Seconds a start takes, before pressing Encender: the median of the last starts of that kind (host asleep: wake; awake: warm)."""
        past = sorted(sec for k, sec in self.timings if k == kind)[-5:]
        return past[len(past) // 2] if past else (60 if kind == "wake" else 20)

    def eta(self, who):
        """(seconds left, estimate) while a start is under way: the median of the last starts of the same kind (host asleep or awake)."""
        t0 = self.waking.get(who)
        if not t0:
            return None
        kind = "wake" if self.woke.get(who) else "warm"
        past = sorted(sec for k, sec in self.timings if k == kind)[-5:]
        est = past[len(past) // 2] if past else (60 if kind == "wake" else 20)
        return max(0, round(est - (self.now() - t0))), est

    def desktop(self, who):
        """The look this person last chose (kept while the door runs), else their door.json default, else the first ready one."""
        d = self.choice.get(who) or (self.person(who) or {}).get("desktop")
        return d if d in READY else READY[0]

    def start(self, who, desktop=None):
        tok, base = read_secret(self.conf, who, "token"), self.conf["gate"].rstrip("/")
        if desktop in READY:
            self.choice[who] = desktop
        desktop = self.desktop(who)
        self.waking[who] = self.now()
        code, out = self.gate("POST", base + "/place/start", tok, 120, body={"desktop": desktop})
        self.woke[who] = code == 0
        if code == 0 and self.conf.get("wake_url"):         # the host does not answer: it sleeps; wake it and let the page poll
            self.gate("GET", self.conf["wake_url"], None, 10)
            threading.Thread(target=self._start_when_up, args=(who, desktop), daemon=True).start()
            return {"state": "starting"}
        return {"state": "open" if code == 200 else "error", "why": out.get("why")}

    def _start_when_up(self, who, desktop=None, tries=40, every=5):
        tok, base = read_secret(self.conf, who, "token"), self.conf["gate"].rstrip("/")
        for _ in range(tries):
            time.sleep(every)
            code, _ = self.gate("POST", base + "/place/start", tok, 120, body={"desktop": desktop} if desktop else None)
            if code == 200:
                return
            if code not in (0, 502, 503):
                return

    def act(self, who, what, desktop=None):
        self.cache.pop(who, None)
        if what == "start":
            return self.start(who, desktop)
        tok, base = read_secret(self.conf, who, "token"), self.conf["gate"].rstrip("/")
        code, out = self.gate("POST", base + {"stop": "/place/stop", "keep": "/place/keep"}[what], tok, 60)
        return {"ok": code == 200, "why": out.get("why")}

    def shows_games(self, who):
        """"Jugando ahora" is for people whose door.json entry has games (true or "quake"), and only when servers are configured."""
        return bool((self.person(who) or {}).get("games")) and bool(self.games.servers)

    def upstream(self, who):
        p = self.person(who)
        return f"{p['lan']}:{int(p['port'])}" if p and p.get("lan") and p.get("port") else ""


PAGE = """<!doctype html><html lang="{lang}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">{head}<title>{title}</title><style>
:root{{--bg:#fff;--surface:#fff;--tile:#f4f6f9;--line:#dfe3ea;--text:#1c2233;--muted:#5d6578;--amber:#f0b44c;--link:#8a5800;--stop:#b3402f;--ink:#1c2233;
font:16px/1.5 Ubuntu,Cantarell,"Segoe UI Variable","Segoe UI",system-ui,sans-serif;color:var(--text);background:var(--bg)}}
body{{margin:0;min-height:100vh;display:flex;padding:1rem 0;box-sizing:border-box}}
main{{position:relative;overflow:hidden;background:var(--surface);border:1px solid var(--line);padding:2rem 2rem 7.5rem;border-radius:18px;width:min(100% - 2rem,420px);box-sizing:border-box;margin:auto}}
main>*{{position:relative;z-index:1}}main>.peaks{{position:absolute;left:0;right:0;bottom:0;width:100%;height:6.5rem;z-index:0;pointer-events:none}}
main:has(.panel),main:has(.guide){{width:min(100% - 2rem,920px)}}
h1{{font-size:1.875rem;line-height:1.2;margin:0 0 .25rem;font-weight:500}}h2{{font-size:1.3rem;font-weight:500;margin:1.6rem 0 .5rem}}
p{{margin:.4rem 0}}.st{{color:var(--muted);margin-bottom:1.2rem}}.err{{color:var(--stop)}}a{{color:var(--link)}}
ul{{margin:0;padding-left:1.2em}}li{{margin:.35em 0;line-height:1.5}}nav{{margin:.8em 0}}nav a{{margin-right:1em}}
code{{background:var(--tile);padding:0 .3em;border-radius:4px}}
kbd{{background:var(--tile);border:1px solid var(--line);border-bottom-width:2px;border-radius:5px;padding:0 .35em;font-size:.85em;white-space:nowrap}}
input,button{{font:inherit;min-height:2.75rem;padding:0 1rem;border-radius:10px;border:1px solid var(--line);background:var(--surface);color:var(--text);width:100%;box-sizing:border-box;margin:0}}
button{{background:var(--amber);color:var(--ink);border:1px solid var(--amber);cursor:pointer;font-weight:500;line-height:1.2}}button.sec{{background:var(--tile);color:var(--text);border:1px solid var(--line)}}button.stop{{background:transparent;color:var(--stop);border:1px solid var(--stop)}}
button:disabled{{background:transparent;color:var(--muted);border:1px dashed var(--line);cursor:default}}
:focus-visible{{outline:2px solid var(--ink);outline-offset:2px}}
.row{{display:flex;gap:.6rem;flex-wrap:wrap;margin:.4rem 0}}.row form{{flex:1 1 10rem}}.foot{{margin-top:1.6rem;display:flex;flex-wrap:wrap;gap:.6rem;align-items:center;color:var(--muted)}}.foot form button{{width:auto}}
.screen{{position:relative;aspect-ratio:16/9;background:#000;border-radius:10px;border:10px solid #0d1019;border-bottom-width:16px;overflow:hidden}}
.screen img{{position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:0;transition:opacity .18s}}
.picks{{display:grid;grid-template-columns:repeat(auto-fit,minmax(9.5rem,1fr));gap:.7rem;margin:1rem 0 .6rem;border:0;padding:0}}
.picks input{{position:absolute;opacity:0;width:1px;height:1px}}
.pick{{display:block;cursor:pointer;border:2px solid transparent;border-radius:10px;padding:.35rem;background:var(--tile)}}
.pick img{{display:block;width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:6px}}.pick b{{display:block;font-weight:500;margin:.35rem .2rem 0}}
.pick small{{display:block;color:var(--muted);margin:0 .2rem .15rem}}.pick.soon{{border:2px dashed var(--line)}}
.picks input:focus-visible+.pick{{outline:2px solid var(--ink);outline-offset:2px}}.picks input:checked+.pick{{border:2px solid var(--amber)}}
.say,.go{{display:none}}
.pdb{{display:flex;gap:.5rem;flex-wrap:wrap}}.pdb input{{flex:1 1 14rem;width:auto}}.pdb button{{flex:0 0 auto;width:auto}}
.load,.sec{{margin-top:1.5rem;padding-top:.1rem;border-top:1px solid var(--line)}}.load h2,.sec h2,.picks legend{{font-size:1.15rem;font-weight:500;color:var(--text);margin:.9rem 0 .45rem;padding:0}}
.load dl{{display:grid;grid-template-columns:repeat(auto-fit,minmax(12rem,1fr));gap:.4rem 1.2rem;margin:.6rem 0}}.load dt{{color:var(--muted);font-size:.9rem}}
.load dd{{margin:0;font-variant-numeric:tabular-nums}}.bar{{display:block;height:6px;border-radius:3px;background:var(--tile);margin:.25rem 0;position:relative;overflow:hidden}}
.bar::after{{content:"";position:absolute;inset:0 auto 0 0;width:var(--v);background:var(--muted)}}.bar.hot::after{{background:var(--stop)}}
.games ul{{list-style:none;padding:0}}.games li{{margin:.6em 0}}.games small{{color:var(--muted);font-variant-numeric:tabular-nums}}
.games .who{{display:block;margin-left:1.05em;overflow-wrap:anywhere}}.games .who.none{{color:var(--muted)}}
.dot{{display:inline-block;width:.6em;height:.6em;border-radius:50%;background:var(--muted);margin-right:.45em}}.dot.on{{background:var(--amber)}}.dot.down{{background:var(--stop)}}
@media (prefers-reduced-motion:reduce){{.screen img{{transition:none}}}}
{extra}</style></head>
<body><main>{body}{peaks}</main></body></html>"""

def maint_text(t, st):
    """"The machine is under maintenance until HH:MM." in the page's language (B29); without an end time, no time."""
    if st.get("owner") == "power":
        return t["power"]
    u = st.get("until")
    try:
        h = t["maint_h"].format(t=time.strftime("%H:%M", time.localtime(int(u)))) if u else ""
    except (TypeError, ValueError, OverflowError, OSError):
        h = ""
    return t["maintenance"].format(h=h)


T = {
    "es": {"title": "Escritorio", "user": "Usuario", "pass": "Clave", "login": "Entrar", "bad": "Usuario o clave incorrectos.", "slow": "Demasiados intentos. Esperá unos minutos.",
           "asleep": "La máquina está en reposo.", "off": "Tu escritorio está apagado.", "starting": "Encendiendo… (puede tardar hasta un minuto)", "open": "Tu escritorio está abierto.",
           "error": "No se pudo consultar el estado.", "on": "Encender", "enter": "Entrar al escritorio", "close": "Apagar el escritorio", "keep": "Mantener abierto",
           "closes": "Se apaga solo si nadie lo usa en {m} min.", "logout": "Salir",
           "maintenance": "La máquina está en mantenimiento{h}.", "maint_h": " hasta las {t}", "power": "Las máquinas están al límite de consumo eléctrico: tu escritorio se abre apenas haya lugar (suele ser cuestión de minutos).", "maint_more": "Tus archivos están a salvo. Volvé a probar después; esta página se actualiza sola."},
    "ru": {"title": "Рабочий стол", "user": "Логин", "pass": "Пароль", "login": "Войти", "bad": "Неверный логин или пароль.", "slow": "Слишком много попыток. Подожди несколько минут.",
           "asleep": "Машина в режиме ожидания.", "off": "Твой рабочий стол выключен.", "starting": "Включается… (может занять до минуты)", "open": "Твой рабочий стол открыт.",
           "error": "Не удалось узнать состояние.", "on": "Включить", "enter": "Войти на рабочий стол", "close": "Выключить рабочий стол", "keep": "Оставить открытым",
           "closes": "Выключится сам, если им не пользоваться {m} мин.", "logout": "Выйти",
           "maintenance": "Машина на техобслуживании{h}.", "maint_h": " до {t}", "power": "Машины сейчас на пределе потребления электроэнергии: рабочий стол откроется, как только освободится место (обычно несколько минут).", "maint_more": "Твои файлы в безопасности. Попробуй позже; страница обновится сама."},
    "en": {"title": "Desktop", "user": "User", "pass": "Password", "login": "Log in", "bad": "Wrong user or password.", "slow": "Too many attempts. Wait a few minutes.",
           "asleep": "The machine is resting.", "off": "Your desktop is off.", "starting": "Switching on… (can take up to a minute)", "open": "Your desktop is open.",
           "error": "Could not read the state.", "on": "Switch on", "enter": "Enter the desktop", "close": "Switch the desktop off", "keep": "Keep it open",
           "closes": "It switches off by itself after {m} min without use.", "logout": "Log out",
           "maintenance": "The machine is under maintenance{h}.", "maint_h": " until {t}", "power": "The machines are at their power limit: your desktop opens as soon as there is room (usually a few minutes).", "maint_more": "Your files are safe. Try again later; this page updates by itself."},
}
# The showroom: the desktops a person can pick at the door. "ready" ones can be chosen (the gate passes the word to the place, which applies it
# live); the others are shown so people see what is coming. Names and descriptions per language; img is a preview in desktops_dir.
DESKTOPS = [
    {"id": "moderno", "img": "xfce-moderno.webp", "ready": True,
     "es": ("XFCE moderno", "Oscuro, con íconos nuevos y un fondo suave."),
     "ru": ("XFCE современный", "Тёмная тема, новые иконки и мягкий фон."),
     "en": ("XFCE modern", "Dark, with new icons and a soft background.")},
    {"id": "clasico", "img": "xfce-clasico.webp", "ready": True,
     "es": ("XFCE clásico", "El escritorio de siempre: liviano y sin vueltas."),
     "ru": ("XFCE классический", "Привычный рабочий стол: лёгкий и простой."),
     "en": ("XFCE classic", "The usual desktop: light and simple.")},
    {"id": "kde", "img": "kde.webp", "ready": False,
     "es": ("KDE Plasma", "Completo y vistoso, con una barra como la de Windows. Lo estamos preparando."),
     "ru": ("KDE Plasma", "Полный и красивый, с панелью как в Windows. Готовим."),
     "en": ("KDE Plasma", "Complete and polished, with a Windows-like bar. Being prepared.")},
]
READY = [d["id"] for d in DESKTOPS if d["ready"]]
# Which preview, description and button show: pure CSS on the checked radio (no script on the page).
SHOW_CSS = "".join(f".show:has(#d-{d['id']}:checked) [data-d={d['id']}]{{display:block;opacity:1}}" for d in DESKTOPS)
LOAD_T = {"es": {"title": "La máquina ahora", "cpu": "Procesador", "mem": "Memoria", "gpu": "Placa de video", "vram": "Memoria de video",
                 "light": "Liviana: hay lugar para algo pesado.", "mid": "Con carga: algo pesado puede ir más lento.", "full": "A tope: mejor esperar para algo pesado.",
                 "open": "Escritorios abiertos: {n}", "asleep": "La máquina descansa: Encender la despierta.", "of_cores": "de {n} núcleos",
                 "eta": "Listo en unos {s} s.", "late": "Tarda más de lo normal; sigue encendiendo.",
                 "prep": "Diagnóstico: Steam prepara los shaders de {g} ({p}%).", "took": "Diagnóstico: últimos encendidos {t}."},
          "ru": {"title": "Машина сейчас", "cpu": "Процессор", "mem": "Память", "gpu": "Видеокарта", "vram": "Видеопамять",
                 "light": "Свободна: можно запускать что-то тяжёлое.", "mid": "Под нагрузкой: тяжёлое может идти медленнее.", "full": "На пределе: тяжёлое лучше отложить.",
                 "open": "Открытых рабочих столов: {n}", "of_cores": "из {n} ядер", "asleep": "Машина отдыхает: «Включить» её разбудит.",
                 "eta": "Будет готово примерно через {s} с.", "late": "Дольше обычного; всё ещё включается.",
                 "prep": "Диагностика: Steam готовит шейдеры {g} ({p}%).", "took": "Диагностика: последние включения {t}."},
          "en": {"title": "The machine now", "cpu": "Processor", "mem": "Memory", "gpu": "Graphics card", "vram": "Video memory",
                 "light": "Light: there is room for something heavy.", "mid": "Busy: something heavy may run slower.", "full": "Full: better wait for anything heavy.",
                 "open": "Desktops open: {n}", "of_cores": "of {n} cores", "asleep": "The machine is resting: Switch on wakes it.",
                 "eta": "Ready in about {s} s.", "late": "Taking longer than usual; still switching on.",
                 "prep": "Diagnostic: Steam is preparing {g}'s shaders ({p}%).", "took": "Diagnostic: last starts {t}."}}


# One line while Steam compiles a game's shaders in the person's place (the gate's live `shaders` state, shader_stats.py): which game, why when
# known (the game updated, the video driver or Steam changed) and about how long. Everybody sees it, not only the diagnostic mode.
SHADER_T = {"es": {"game": "El juego", "update": "{g} actualizó: compilando shaders", "driver": "{g}: compilando shaders (cambió el driver de video)",
                   "steam": "{g}: compilando shaders (Steam se actualizó)", "plain": "{g}: compilando shaders", "eta": "~{m} min", "none": "sin estimación todavía",
                   "paused": "en pausa"},
            "ru": {"game": "Игра", "update": "{g} обновилась: компилируются шейдеры", "driver": "{g}: компилируются шейдеры (сменился видеодрайвер)",
                   "steam": "{g}: компилируются шейдеры (обновился Steam)", "plain": "{g}: компилируются шейдеры", "eta": "~{m} мин", "none": "оценки пока нет",
                   "paused": "на паузе"},
            "en": {"game": "The game", "update": "{g} updated: compiling shaders", "driver": "{g}: compiling shaders (the video driver changed)",
                   "steam": "{g}: compiling shaders (Steam updated)", "plain": "{g}: compiling shaders", "eta": "~{m} min", "none": "no estimate yet",
                   "paused": "paused"}}


def shader_line(lang, sh):
    """"CoD: World at War actualizó: compilando shaders, ~2 min" from the gate's `shaders` state; "" when there is none."""
    if not isinstance(sh, dict) or not sh.get("app"):
        return ""
    t = SHADER_T.get(lang) or SHADER_T["es"]
    g = str(sh.get("game") or "").strip()[:80] or t["game"]
    head = t.get(sh.get("why")) if sh.get("why") in ("update", "driver", "steam") else t["plain"]
    eta = sh.get("eta_s")
    tail = t["paused"] if sh.get("paused") else (t["eta"].format(m=max(1, round(eta / 60))) if isinstance(eta, (int, float)) and eta >= 0 else t["none"])
    return head.format(g=g) + ", " + tail


def load_html(lang, host, state):
    """The machine's load as four meters and one plain verdict; the same for everybody, numbers only."""
    t = LOAD_T[lang]
    if state == "asleep" or not host:
        return f"<section class=load><p class=st>{t['asleep'] if state == 'asleep' else ''}</p></section>" if state == "asleep" else ""
    pct = lambda a, b: round(100 * float(a) / float(b)) if a not in (None, "") and b not in (None, "", 0, "0") else None
    rows = [("cpu", host.get("cpu_pct"), f"{host.get('cpu_pct', '?')}% " + t["of_cores"].format(n=host.get("cores", "?"))),
            ("mem", pct(host.get("mem_used_gb"), host.get("mem_total_gb")), f"{host.get('mem_used_gb', '?')} / {host.get('mem_total_gb', '?')} GB"),
            ("gpu", None if host.get("gpu_pct") in (None, "") else round(float(host["gpu_pct"])), f"{host.get('gpu_pct', '?')}%".replace(".0%", "%")),
            ("vram", pct(host.get("vram_used_mb"), host.get("vram_total_mb")),
             f"{round(float(host.get('vram_used_mb') or 0) / 1024, 1)} / {round(float(host.get('vram_total_mb') or 0) / 1024, 1)} GB")]
    vals = [v for _, v, _ in rows if isinstance(v, (int, float))]
    top = max(vals) if vals else 0
    verdict = t["light"] if top < 50 else t["mid"] if top < 85 else t["full"]
    out = f"<section class=load aria-label='{t['title']}'><h2>{t['title']}</h2><p>{verdict}</p><dl>"
    for k, v, txt in rows:
        if v is None:
            continue
        v = max(0, min(100, int(v)))
        out += f"<div><dt>{t[k]}</dt><dd><span class='bar{' hot' if v >= 85 else ''}' style='--v:{v}%'></span>{html.escape(txt)}</dd></div>"
    return out + f"</dl><p class=st>{t['open'].format(n=int(host.get('places_running') or 0))}</p></section>"


GAMES_T = {"es": {"title": "Jugando ahora", "none": "nadie por ahora", "down": "no responde", "more": "y {n} más"},
           "ru": {"title": "Сейчас играют", "none": "пока никого", "down": "не отвечает", "more": "и ещё {n}"},
           "en": {"title": "Playing now", "none": "nobody yet", "down": "not answering", "more": "and {n} more"}}


def bots_text(lang, n):
    """"+3 bots" in the page's language (the server's own bots, shown apart from the people playing)."""
    if lang == "ru":
        w = "бот" if n % 10 == 1 and n % 100 != 11 else "бота" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else "ботов"
    else:
        w = "bot" if n == 1 else "bots"
    return f"+{n} {w}"


def games_html(lang, servers):
    """Per game server: its label, map, players/max and the players' in-game names (at most GAMES_NAMES), so a person sees whether somebody plays."""
    if not servers:
        return ""
    t = GAMES_T[lang]
    out = f"<section class='load games' aria-label='{t['title']}'><h2>{t['title']}</h2><ul>"
    for s in servers:
        label = html.escape(s["label"])
        if not s["up"]:
            out += f"<li><span class='dot down'></span><b>{label}</b> <small>· {t['down']}</small></li>"
            continue
        ps, mx, nb = s.get("players") or [], s.get("max"), s.get("bots") if isinstance(s.get("bots"), int) else 0   # ps: people only
        meta = " · ".join(x for x in (html.escape(s.get("map") or ""), f"{len(ps)}/{mx}" if isinstance(mx, int) else str(len(ps)),
                                      bots_text(lang, nb) if nb > 0 else "") if x)
        names = ", ".join(html.escape(n) for n in ps[:GAMES_NAMES] if n) + (f" {t['more'].format(n=len(ps) - GAMES_NAMES)}" if len(ps) > GAMES_NAMES else "")
        who = f"<span class=who>{names}</span>" if ps else f"<span class='who none'>{t['none']}</span>"
        out += f"<li><span class='dot{' on' if ps else ''}'></span><b>{label}</b> <small>· {meta}</small>{who}</li>"
    return out + "</ul></section>"


FACTS_T = {"es": {"last": "Última vez", "never": "Todavía no", "open": "Abierto", "eta": "Prende en", "eta_v": "unos {s} s", "spec": "La máquina",
                  "min": "hace {n} min", "h": "hace {n} h", "yday": "ayer", "days": "hace {n} días", "cores": "{n} núcleos", "mem": "{n} GB de memoria"},
           "ru": {"last": "Последний раз", "never": "Ещё не было", "open": "Открыт", "eta": "Включится за", "eta_v": "около {s} с", "spec": "Машина",
                  "min": "{n} мин назад", "h": "{n} ч назад", "yday": "вчера", "days": "{n} дн. назад", "cores": "ядер: {n}", "mem": "память {n} ГБ"},
           "en": {"last": "Last time", "never": "Not yet", "open": "Open", "eta": "Ready in", "eta_v": "about {s} s", "spec": "The machine",
                  "min": "{n} min ago", "h": "{n} h ago", "yday": "yesterday", "days": "{n} days ago", "cores": "{n} cores", "mem": "{n} GB memory"}}


def ago(lang, t, now):
    f, d = FACTS_T[lang], max(0, now - float(t))
    return (f["min"].format(n=max(1, int(d // 60))) if d < 3600 else f["h"].format(n=int(d // 3600)) if d < 86400
            else f["yday"] if d < 172800 else f["days"].format(n=int(d // 86400)))


def facts_html(lang, state, known, eta_s, now):
    """Three facts under the button, nothing more: when it was last open (or since when it is), how long it takes to switch on, what it has."""
    f, k, rows = FACTS_T[lang], known or {}, []
    if state == "open" and k.get("opened_at"):
        rows.append((f["open"], ago(lang, k["opened_at"], now)))
    elif state != "open":
        last = k.get("closed_at") or k.get("opened_at")
        rows.append((f["last"], ago(lang, last, now) if last else f["never"]))
        if eta_s:
            rows.append((f["eta"], f["eta_v"].format(s=eta_s)))
    sp = k.get("spec") or {}
    gpu = re.sub(r"^(NVIDIA\s+)?(GeForce\s+)?", "", str(sp.get("gpu") or "")).strip()
    parts = [f"{gpu} {sp['vram_gb']:g} GB".strip() if gpu and sp.get("vram_gb") else gpu,
             f["cores"].format(n=sp["cores"]) if sp.get("cores") else "", f["mem"].format(n=sp["mem_gb"]) if sp.get("mem_gb") else ""]
    if any(parts):
        rows.append((f["spec"], ", ".join(x for x in parts if x)))
    return ("<dl class=facts>" + "".join(f"<div><dt>{a}</dt><dd>{html.escape(str(b))}</dd></div>" for a, b in rows) + "</dl>") if rows else ""


SHOW_T = {"es": {"pick": "Elegí tu escritorio", "on": "Encender con {n}", "change": "Cambiar a {n}", "soon": "Pronto", "now": "Ahora: {n}"},
          "ru": {"pick": "Выбери рабочий стол", "on": "Включить: {n}", "change": "Сменить на {n}", "soon": "Скоро", "now": "Сейчас: {n}"},
          "en": {"pick": "Pick your desktop", "on": "Switch on with {n}", "change": "Switch to {n}", "soon": "Soon", "now": "Now: {n}"}}

for _l, _g in (("es", "Guía"), ("ru", "Инструкция"), ("en", "Guide")):
    T[_l]["guide"] = _g

# The how-to on the door: one guide per way in (the browser, Moonlight), each a flow drawn in plain HTML (nothing loaded from outside) and short
# lists. Per person, only what they have: door.json may carry "games": true (or "quake" for a Quake-only place) and "moonlight": "ADDRESS:PORT"
# (what they type in Moonlight; no Moonlight guide without it). "full|quake-only" lines pick the second form for a Quake-only place; {ml} is the address.
# An "ml:" line is shown only to a person who has the Moonlight guide.
K = lambda *keys: "+".join(f"<kbd>{k}</kbd>" for k in keys)
GUIDE = {'es': {'tabs': {'web': 'Navegador', 'moonlight': 'Moonlight'},
        'web': {'flow': ['Encender', 'Entrar al escritorio', 'Jugar con <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd>', 'Apagar el escritorio'],
                'sections': [['Paso a paso',
                              ['<b>Encender con …</b> (debajo de «Elegí tu escritorio»): abre tu escritorio con el aspecto elegido y, si la máquina duerme, '
                               'primero la despierta.',
                               'Si la máquina dormía, mientras despierta verás «Listo en unos N s», calculado con los últimos encendidos; la página se '
                               'actualiza sola.',
                               '<b>Entrar al escritorio</b>: lo abre a través de esta página, sin otra contraseña.',
                               'Al terminar, volvé acá y <b>Apagar el escritorio</b>: libera la máquina para los demás. Tus archivos quedan.',
                               'Ojo: <b>Apagar el escritorio</b> cierra también un juego abierto, sin guardar. Guardá la partida antes.']],
                             ['Si te olvidás de apagarlo',
                              ['Se apaga solo tras 30 minutos sin uso. Cuenta como uso estar conectado y tocar, jugar o mirar algo con sonido; o un trabajo pesado sin juego.',
                               'Una pestaña abierta que nadie toca no cuenta. Un juego abierto que nadie mira se apaga a los 10 minutos.',
                               'El escritorio avisa 10, 5 y 1 minuto antes; si tenés bot, el primer aviso también te llega por ahí.',
                               'Para seguir: mové el mouse, tocá <b>Mantener abierto</b> acá o decile a tu bot <code>escritorio seguir</code>.']],
                             ['La máquina ahora',
                              ['Abajo, en esta página, ves la carga de la máquina compartida: procesador, memoria, placa de video y su memoria.',
                               '<b>Liviana</b>: hay lugar para algo pesado. <b>Con carga</b>: puede ir más lento. <b>A tope</b>: mejor esperar.',
                               'Una barra en rojo pasa el 85%. «Escritorios abiertos» dice cuántos hay, sin nombres.',
                               'Si la máquina descansa, solo <b>Encender</b> desde esta página la despierta; el bot no puede.']],
                             ['Atajos',
                              ['<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd> modo juego: pantalla completa, mouse atrapado y todas las teclas al juego. '
                               'Hace falta en juegos en primera persona, que necesitan el mouse atrapado.',
                               '<kbd>Esc</kbd> tres veces seguidas, o <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd> de nuevo: salir del modo juego.',
                               '<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>F</kbd> solo pantalla completa · <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>G</kbd> joystick '
                               'en pantalla.']],
                             ['Para jugar',
                              ['En el navegador se juega bien, a 60 cuadros por segundo, sin instalar nada.',
                               'ml:Moonlight también anda bien: es una app que se instala, con la menor demora en una conexión floja, y se empareja una '
                               'vez con un PIN (pestaña <b>Moonlight</b>).',
                               'Si la imagen se congela cada tanto, sobre todo por WiFi o desde afuera, elegí el modo de conexión <b>WebRTC</b> en el '
                               'menú del costado del escritorio (<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>), si aparece: no frena la imagen por un '
                               'paquete perdido. En una red de casa sin problemas andan los dos.']],
                             ['Revisá tu equipo una vez',
                              ['Una vez por equipo y navegador: abrí el menú del costado (<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>) y mirá los cuatro '
                               'indicadores. Verde es lo mejor.',
                               '<b>1 Encoder</b>: el escritorio codifica la imagen con su placa de video. Si está blanco, avisale al admin o a tu bot: se '
                               'arregla del lado del escritorio.',
                               '<b>2 Capture</b>: el escritorio toma la pantalla directo de su placa de video, sin copias. Si está blanco, avisale al admin o '
                               'a tu bot.',
                               '<b>3 Decoder</b>: tu navegador decodifica el video con la placa de video de tu equipo. Blanco: anda igual, pero usa más el '
                               'procesador de tu equipo. Amarillo: tu navegador intentó usar la placa y volvió a software; anda igual. Para que quede verde hay que '
                               'activar la decodificación por hardware en tu navegador: preguntale al admin cómo, según tu equipo.',
                               '<b>4 Connection</b>: verde es WebRTC, blanco es WebSocket. Si tu navegador puede, elegí <b>WebRTC</b> en el mismo menú. En '
                               'Firefox, si aparece «cannot decode H.264», quedate en <b>WebSocket</b>.',
                               'Si algo se ve raro (cortes, demora, la imagen trabada), tocá <b>Copy stats</b> en ese menú y pegáselo al admin o a tu bot: '
                               'lleva la demora, los cuadros perdidos o no mostrados y los congelamientos.']],
                             ['Copiar y pegar',
                              ['Copiá y pegá como siempre (<kbd>Ctrl</kbd>+<kbd>C</kbd> / <kbd>Ctrl</kbd>+<kbd>V</kbd>) entre tu equipo y el escritorio, en '
                               'los dos sentidos.',
                               'La primera vez el navegador pide permiso para ver el portapapeles: aceptalo. Anda en Chrome, Edge y Brave.']],
                             ['Navegador y joystick',
                              ['Chrome, Edge o Brave andan en cualquier modo. En Firefox, si aparece «cannot decode H.264», elegí el modo <b>WebSocket</b> en el menú del '
                               'costado (<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>).',
                               'Joystick: uno conectado por ahora no anda en el navegador. <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>G</kbd> muestra uno en '
                               'pantalla, todavía en prueba.']],
                             ['Tu escritorio',
                              ['Es tuyo: red propia y salida solo a internet; no ve tu red ni otros escritorios, salvo el puerto de juego para jugar juntos.',
                               'Tu carpeta no se revisa ni se copia sin tu permiso.',
                               'No hay sudo: instalá en tu carpeta con AppImage, proot-apps o <code>pip --user</code>.']]]},
        'moonlight': {'flow': ['Encender acá',
                               'Moonlight → Desktop',
                               'Jugar',
                               'Salir con <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Q</kbd>',
                               'Apagar acá'],
                      'sections': [['La primera vez',
                                    ['Instalá Moonlight (moonlight-stream.org) y agregá el equipo <b>{ml}</b>, con el puerto.',
                                     'Con el escritorio encendido, Moonlight muestra un PIN de 4 cifras que dura menos de un minuto.',
                                     'Mandalo enseguida al admin o a tu bot: <code>escritorio pin NNNN</code>.',
                                     'En Ajustes: resolución 1080p y apagá «Optimize mouse for remote desktop».']],
                                   ['Cada vez',
                                    ['Primero <b>Encender</b> en esta página.',
                                     'En Moonlight: el equipo → <b>Desktop</b>. La pantalla se ajusta al tamaño de tu equipo.',
                                     'Donde hay Steam también aparecen <b>Steam Big Picture</b> y cada juego instalado (los de Steam, con su portada).',
                                     'Al terminar, salí de Moonlight y <b>Apagar el escritorio</b> acá: cerrar Moonlight no lo apaga.']],
                                   ['Atajos',
                                    ['<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Q</kbd> salir de Moonlight.',
                                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Z</kbd> soltar o atrapar el mouse.',
                                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd> pantalla completa o ventana · '
                                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>S</kbd> estadísticas.']],
                                   ['Copiar y pegar',
                                    ['Para pegar texto de tu equipo: copialo y, en Moonlight, <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>V</kbd>: lo '
                                     'escribe en el escritorio.',
                                     'Al revés, del escritorio a tu equipo, Moonlight no puede: para eso entrá por el navegador.']],
                                   ['Tus equipos',
                                    ['<code>escritorio dispositivos</code> le pide a tu bot la lista de equipos emparejados.',
                                     '<code>escritorio revocar NOMBRE</code> quita uno, que tendrá que emparejarse de nuevo. Las dos, con el escritorio '
                                     'abierto.']],
                                   ['Todavía no', ['Los joysticks no pasan por Moonlight.']]]},
        'games': ['Juegos y escritorio',
                  ['Menú → Games: Steam, Heroic (Epic) y Quake III demo.|Menú → Games: Quake III demo.',
                   'La primera vez Steam se instala en tu carpeta (unos minutos). Entrás con tu propia cuenta de Steam o Epic.|Quake III demo arranca llenando '
                   'la ventana, o en una ventana de 1280×720.',
                   'Cada juego instalado tiene su ícono en el escritorio en menos de un minuto; si lo desinstalás, el ícono se va.|Quake y Force-close game '
                   'tienen su ícono en el escritorio.',
                   'Elegí el aspecto en esta página: <b>XFCE moderno</b> (oscuro, íconos nuevos, fondo suave) o <b>XFCE clásico</b> (el de siempre, liviano).',
                   'Con el escritorio abierto, el cambio se aplica en segundos, sin reiniciar. KDE Plasma llega pronto.',
                   'En la barra de arriba: <b>Máquina</b> (toda la máquina), <b>Mío</b> (tu escritorio contra su tope de CPU) y <b>GPU</b>.',
                   'Si varios usan la máquina, un escritorio con un juego abierto tiene prioridad de CPU.',
                   'Jugar juntos en Quake: Multiplayer → Local → Refresh y elegí el servidor compartido o la partida de otro.',
                   'Pronto: el <b>coop de la semana</b>, un juego para jugar todos juntos; cada uno con su cuenta y su copia comprada.',
                   'Juego colgado: Menú → Games → <b>Force-close game</b>. Cierra juegos de Windows (Proton) y Quake; Steam queda abierto.|Juego colgado: Menú '
                   '→ Games → <b>Force-close game</b> cierra Quake; el escritorio sigue.',
                   'Force-close game no cierra juegos nativos de Linux: ahí, cerralo desde su ventana o avisale al admin.|Si Quake no responde ni así, avisale '
                   'al admin.']],
        'trouble': ['Si algo falla',
                    ['«Demasiados intentos»: esperá unos minutos y probá de nuevo.',
                     '«Tarda más de lo normal»: sigue encendiendo; dale un rato más.',
                     'No entra: recargá en un minuto. <b>Entrar al escritorio</b> solo anda con el escritorio abierto.',
                     'El mouse se escapa en un juego: <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd>, y usá Chrome, Edge o Brave.',
                     'La sesión de esta página dura 12 horas; después volvé a entrar con tu usuario.',
                     'Si sigue fallando, avisale al admin y contale qué decía la página.']]},
 'ru': {'tabs': {'web': 'Браузер', 'moonlight': 'Moonlight'},
        'web': {'flow': ['Включить', 'Войти на рабочий стол', 'Играть с <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd>', 'Выключить рабочий стол'],
                'sections': [['По шагам',
                              ['<b>Включить: …</b> (под «Выбери рабочий стол»): открывает стол в выбранном виде, а если машина спит, сначала будит её.',
                               'Если машина спала, пока она просыпается, видно «Будет готово примерно через N с» — по прошлым включениям; страница обновляется '
                               'сама.',
                               '<b>Войти на рабочий стол</b>: открывает его через эту страницу, без другого пароля.',
                               'В конце вернись сюда и нажми <b>Выключить рабочий стол</b>: машина освободится для других. Файлы останутся.',
                               'Внимание: <b>Выключить рабочий стол</b> закрывает и открытую игру, без сохранения. Сохранись заранее.']],
                             ['Если забудешь выключить',
                              ['Он выключится сам через 30 минут без дела. Дело — когда ты подключён и работаешь, играешь или смотришь что-то со звуком; или тяжёлая задача без игры.',
                               'Открытая вкладка, которую никто не трогает, не считается. Открытая игра, на которую никто не смотрит, выключится через 10 минут.',
                               'Рабочий стол предупредит за 10, 5 и 1 минуту; если у тебя есть бот, первое предупреждение придёт и туда.',
                               'Чтобы продолжить: подвигай мышью, нажми здесь <b>Оставить открытым</b> или напиши боту <code>escritorio seguir</code>.']],
                             ['Машина сейчас',
                              ['Внизу этой страницы видна нагрузка общей машины: процессор, память, видеокарта и её память.',
                               '<b>Свободна</b>: можно запускать тяжёлое. <b>Под нагрузкой</b>: тяжёлое может идти медленнее. <b>На пределе</b>: тяжёлое лучше '
                               'отложить.',
                               'Красная полоса — больше 85%. «Открытых рабочих столов» — сколько их, без имён.',
                               'Если машина отдыхает, разбудить её может только <b>Включить</b> на этой странице; бот не может.']],
                             ['Клавиши',
                              ['<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd> игровой режим: полный экран, мышь захвачена, все клавиши идут в игру. Нужен в '
                               'играх от первого лица: им нужна захваченная мышь.',
                               '<kbd>Esc</kbd> три раза подряд или снова <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd>: выйти из игрового режима.',
                               '<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>F</kbd> только полный экран · <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>G</kbd> джойстик на '
                               'экране.']],
                             ['Для игр',
                              ['В браузере играть хорошо, 60 кадров в секунду, ничего не нужно устанавливать.',
                               'ml:Moonlight тоже работает хорошо: это приложение, которое нужно установить, с наименьшей задержкой на слабом '
                               'соединении; связывается один раз по PIN (вкладка <b>Moonlight</b>).',
                               'Если картинка иногда замирает, особенно по WiFi или не из дома, выбери режим соединения <b>WebRTC</b> в боковом меню '
                               'рабочего стола (<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>), если он есть: он не держит картинку из-за потерянного '
                               'пакета. В нормальной домашней сети работают оба.']],
                             ['Проверь свой компьютер один раз',
                              ['Один раз для каждого компьютера и браузера: открой боковое меню (<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>) и посмотри на '
                               'четыре индикатора. Зелёный — лучший вариант.',
                               '<b>1 Encoder</b>: рабочий стол кодирует картинку своей видеокартой. Если он белый, напиши админу или своему боту: это чинится '
                               'на стороне рабочего стола.',
                               '<b>2 Capture</b>: рабочий стол берёт экран прямо с видеокарты, без копий. Если он белый, напиши админу или своему боту.',
                               '<b>3 Decoder</b>: твой браузер декодирует видео видеокартой твоего компьютера. Белый: всё работает, но больше нагружает '
                               'процессор. Жёлтый: браузер попробовал видеокарту и вернулся к программному декодированию; всё работает. Чтобы был зелёный, '
                               'нужно включить аппаратное декодирование в браузере — спроси у админа, как это сделать на твоём компьютере.',
                               '<b>4 Connection</b>: зелёный — WebRTC, белый — WebSocket. Если браузер умеет, выбери в том же меню <b>WebRTC</b>. В Firefox, '
                               'если появится «cannot decode H.264», оставайся на <b>WebSocket</b>.',
                               'Если что-то не так (рывки, задержка, картинка застыла), нажми в этом меню <b>Copy stats</b> и вставь это админу или своему '
                               'боту: там задержка, потерянные или непоказанные кадры и замирания.']],
                             ['Копировать и вставлять',
                              ['Копируй и вставляй как обычно (<kbd>Ctrl</kbd>+<kbd>C</kbd> / <kbd>Ctrl</kbd>+<kbd>V</kbd>) между своим компьютером и рабочим '
                               'столом, в обе стороны.',
                               'В первый раз браузер спросит доступ к буферу обмена — разреши. Работает в Chrome, Edge и Brave.']],
                             ['Браузер и джойстик',
                              ['Chrome, Edge и Brave работают в любом режиме. В Firefox, если появится «cannot decode H.264», выбери режим <b>WebSocket</b> в боковом '
                               'меню (<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>).',
                               'Джойстик: подключённый в браузере пока не работает. <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>G</kbd> показывает джойстик на '
                               'экране, пока в проверке.']],
                             ['Твой рабочий стол',
                              ['Он твой: своя сеть, выход только в интернет; твоя сеть и другие столы ему не видны, кроме игрового порта для совместной игры.',
                               'Твою папку не смотрят и не копируют без твоего согласия.',
                               'Sudo нет: ставь программы в свою папку через AppImage, proot-apps или <code>pip --user</code>.']]]},
        'moonlight': {'flow': ['Включить здесь',
                               'Moonlight → Desktop',
                               'Играть',
                               'Выйти: <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Q</kbd>',
                               'Выключить здесь'],
                      'sections': [['В первый раз',
                                    ['Установи Moonlight (moonlight-stream.org) и добавь компьютер <b>{ml}</b>, с портом.',
                                     'Когда стол включён, Moonlight покажет PIN из 4 цифр; он живёт меньше минуты.',
                                     'Сразу отправь его админу или своему боту: <code>escritorio pin NNNN</code>.',
                                     'В настройках: разрешение 1080p и выключи «Optimize mouse for remote desktop».']],
                                   ['Каждый раз',
                                    ['Сначала <b>Включить</b> на этой странице.',
                                     'В Moonlight: компьютер → <b>Desktop</b>. Экран подстроится под размер твоего устройства.',
                                     'Где есть Steam, там же <b>Steam Big Picture</b> и каждая установленная игра, с обложкой.',
                                     'В конце выйди из Moonlight и нажми здесь <b>Выключить рабочий стол</b>: закрытие Moonlight его не выключает.']],
                                   ['Клавиши',
                                    ['<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Q</kbd> выйти из Moonlight.',
                                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Z</kbd> отпустить или захватить мышь.',
                                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd> полный экран или окно · '
                                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>S</kbd> статистика.']],
                                   ['Копировать и вставлять',
                                    ['Вставить текст со своего компьютера: скопируй его и в Moonlight нажми '
                                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>V</kbd> — он напечатается на столе.',
                                     'Обратно, со стола на свой компьютер, Moonlight не умеет: для этого заходи через браузер.']],
                                   ['Твои устройства',
                                    ['<code>escritorio dispositivos</code> — бот покажет список сопряжённых устройств.',
                                     '<code>escritorio revocar ИМЯ</code> убирает одно, ему придётся сопрягаться заново. Обе — при открытом столе.']],
                                   ['Пока нет', ['Джойстики через Moonlight пока не работают.']]]},
        'games': ['Игры и рабочий стол',
                  ['Меню → Games: Steam, Heroic (Epic) и Quake III demo.|Меню → Games: Quake III demo.',
                   'В первый раз Steam ставится в твою папку (несколько минут). Входишь со своим аккаунтом Steam или Epic.|Quake III demo запускается на всё '
                   'окно или в окне 1280×720.',
                   'У каждой установленной игры меньше чем за минуту появляется значок на столе; удалишь игру — значок уйдёт.|У Quake и Force-close game есть '
                   'значки на столе.',
                   'Вид выбирается на этой странице: <b>XFCE современный</b> (тёмный, новые иконки, мягкий фон) или <b>XFCE классический</b> (привычный, '
                   'лёгкий).',
                   'При открытом столе смена вида применяется за секунды, без перезапуска. KDE Plasma скоро.',
                   'На верхней панели: <b>Машина</b> (вся машина), <b>Мой</b> (твой стол от его лимита CPU) и <b>GPU</b>.',
                   'Когда машиной пользуются несколько человек, стол с открытой игрой получает бо́льшую долю CPU.',
                   'Играть вместе в Quake: Multiplayer → Local → Refresh и выбери общий сервер или чужую игру.',
                   'Скоро: <b>кооп недели</b> — одна игра, чтобы играть всем вместе; каждый со своим аккаунтом и своей купленной копией.',
                   'Игра зависла: Меню → Games → <b>Force-close game</b>. Закрывает Windows-игры (Proton) и Quake; Steam остаётся.|Игра зависла: Меню → Games '
                   '→ <b>Force-close game</b> закроет Quake; стол останется.',
                   'Нативные Linux-игры Force-close game не закрывает: закрой из её окна или напиши админу.|Если Quake и так не отвечает, напиши админу.']],
        'trouble': ['Если не получается',
                    ['«Слишком много попыток»: подожди несколько минут и попробуй снова.',
                     '«Дольше обычного»: он всё ещё включается, подожди ещё немного.',
                     'Не входит: обнови страницу через минуту. <b>Войти на рабочий стол</b> работает только при открытом столе.',
                     'Мышь убегает в игре: <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd>, и пользуйся Chrome, Edge или Brave.',
                     'Вход на эту страницу действует 12 часов; потом войди снова со своим логином.',
                     'Если не помогло, напиши админу и расскажи, что было на странице.']]},
 'en': {'tabs': {'web': 'Browser', 'moonlight': 'Moonlight'},
        'web': {'flow': ['Switch on', 'Enter the desktop', 'Play with <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd>', 'Switch the desktop off'],
                'sections': [['Step by step',
                              ['<b>Switch on with …</b> (under “Pick your desktop”): opens your desktop with the chosen look, and wakes the machine first if '
                               'it is asleep.',
                               'If the machine was asleep, while it wakes you see “Ready in about N s”, learned from the last starts; the page refreshes by '
                               'itself.',
                               '<b>Enter the desktop</b>: opens it through this page, with no other password.',
                               'When done, come back and <b>Switch the desktop off</b>: it frees the machine for others. Your files stay.',
                               'Careful: <b>Switch the desktop off</b> also closes an open game without saving. Save first.']],
                             ['If you forget to switch it off',
                              ['It switches off after 30 minutes without use. Use is being connected and touching, playing or watching something with sound; or a heavy job without a game.',
                               'An open tab nobody touches does not count. An open game nobody is watching switches off after 10 minutes.',
                               'The desktop warns 10, 5 and 1 minute before (that notice is in Spanish or Russian, not English); with a bot, the first warning '
                               'goes there too.',
                               'To keep going: move the mouse, press <b>Keep it open</b> here, or tell your bot <code>escritorio seguir</code>.']],
                             ['The machine now',
                              ["At the bottom of this page you see the shared machine's load: processor, memory, graphics card and its memory.",
                               '<b>Light</b>: room for something heavy. <b>Busy</b>: something heavy may run slower. <b>Full</b>: better wait.',
                               'A red bar is over 85%. “Desktops open” counts them, with no names.',
                               'When the machine is resting, only <b>Switch on</b> on this page wakes it; the bot cannot.']],
                             ['Shortcuts',
                              ['<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd> game mode: fullscreen, mouse captured, every key goes to the game. First-person '
                               'games need it: they need the mouse captured.',
                               '<kbd>Esc</kbd> three times in a row, or <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd> again: leave game mode.',
                               '<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>F</kbd> fullscreen only · <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>G</kbd> on-screen '
                               'gamepad.']],
                             ['For games',
                              ['Games play well in the browser, at 60 frames per second, with nothing to install.',
                               'ml:Moonlight works well too: an app you install, with the lowest delay on a weak connection, paired once with a PIN '
                               '(the <b>Moonlight</b> tab).',
                               "If the picture freezes now and then, above all over WiFi or from outside, pick the <b>WebRTC</b> connection mode in the "
                               "desktop's side menu (<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>), if it is there: a lost packet does not hold the "
                               'picture. On a clean home network both work.']],
                             ['Check your setup once',
                              ['Once per computer and browser: open the side menu (<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>) and look at the four '
                               'indicators. Green is best.',
                               '<b>1 Encoder</b>: the desktop encodes the picture on its graphics card. If it is white, tell the admin or your bot: it is '
                               "fixed on the desktop's side.",
                               '<b>2 Capture</b>: the desktop takes the screen straight from its graphics card, with no copies. If it is white, tell the '
                               'admin or your bot.',
                               "<b>3 Decoder</b>: your browser decodes the video on your computer's graphics card. White: it works, but uses more of your "
                               "computer's processor. Yellow: your browser tried the graphics card and went back to software; it works. To make it green, "
                               'hardware decoding has to be on in your browser: ask the admin how for your computer.',
                               '<b>4 Connection</b>: green is WebRTC, white is WebSocket. If your browser can, pick <b>WebRTC</b> in the same menu. In '
                               'Firefox, if “cannot decode H.264” shows up, stay on <b>WebSocket</b>.',
                               'If something looks off (stutter, delay, a stuck picture), press <b>Copy stats</b> in that menu and paste it to the admin or '
                               'your bot: it carries the delay, the frames lost or not shown, and the freezes.']],
                             ['Copy and paste',
                              ['Copy and paste as usual (<kbd>Ctrl</kbd>+<kbd>C</kbd> / <kbd>Ctrl</kbd>+<kbd>V</kbd>) between your computer and the desktop, '
                               'both ways.',
                               'The first time, the browser asks to see the clipboard: allow it. Works in Chrome, Edge and Brave.']],
                             ['Browser and gamepad',
                              ['Chrome, Edge or Brave work in any mode. In Firefox, if “cannot decode H.264” shows up, pick the <b>WebSocket</b> mode in the side menu '
                               '(<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>).',
                               'Gamepad: a plugged-in pad does not work in the browser yet. <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>G</kbd> shows one on screen, '
                               'still being tested.']],
                             ['Your desktop',
                              ['It is yours: its own network, internet only; it cannot see your home network or other desktops, except the game port for '
                               'playing together.',
                               'Your folder is not looked at or copied without your word.',
                               'No sudo: install into your folder with AppImage, proot-apps or <code>pip --user</code>.']]]},
        'moonlight': {'flow': ['Switch on here',
                               'Moonlight → Desktop',
                               'Play',
                               'Quit with <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Q</kbd>',
                               'Switch off here'],
                      'sections': [['The first time',
                                    ['Install Moonlight (moonlight-stream.org) and add the host <b>{ml}</b>, with the port.',
                                     'With the desktop on, Moonlight shows a 4-digit PIN that lasts under a minute.',
                                     'Send it right away to the admin or your bot: <code>escritorio pin NNNN</code>.',
                                     'In Settings: resolution 1080p, and turn off “Optimize mouse for remote desktop”.']],
                                   ['Every time',
                                    ['First <b>Switch on</b> on this page.',
                                     "In Moonlight: the host → <b>Desktop</b>. The screen adjusts to your device's size.",
                                     'Where Steam is installed you also get <b>Steam Big Picture</b> and each installed game, with its cover.',
                                     'When done, quit Moonlight and <b>Switch the desktop off</b> here: closing Moonlight does not switch it off.']],
                                   ['Shortcuts',
                                    ['<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Q</kbd> quit Moonlight.',
                                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Z</kbd> release or capture the mouse.',
                                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd> fullscreen or window · '
                                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>S</kbd> statistics.']],
                                   ['Copy and paste',
                                    ['To paste text from your computer: copy it and, in Moonlight, press '
                                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>V</kbd>: it is typed into the desktop.',
                                     'The other way, from the desktop to your computer, Moonlight cannot: use the browser for that.']],
                                   ['Your devices',
                                    ['<code>escritorio dispositivos</code> asks your bot for the list of paired devices.',
                                     '<code>escritorio revocar NAME</code> removes one; it must pair again. Both need the desktop open.']],
                                   ['Not yet', ['Gamepads do not pass through Moonlight.']]]},
        'games': ['Games and desktop',
                  ['Menu → Games: Steam, Heroic (Epic) and the Quake III demo.|Menu → Games: the Quake III demo.',
                   'The first time, Steam installs into your folder (a few minutes). You sign in with your own Steam or Epic account.|The Quake III demo fills '
                   'the window, or runs in a 1280×720 window.',
                   'Each installed game gets a desktop icon within a minute; uninstall it and the icon goes.|Quake and Force-close game have desktop icons.',
                   'Pick the look on this page: <b>XFCE modern</b> (dark, new icons, soft background) or <b>XFCE classic</b> (the usual, light).',
                   'With the desktop open, the change applies in seconds, no restart. KDE Plasma is coming soon.',
                   'On the top bar: <b>Machine</b> (the whole machine), <b>Mine</b> (your desktop against its CPU cap) and <b>GPU</b>.',
                   'When several people share the machine, a desktop with an open game gets a bigger share of the CPU.',
                   "Playing together in Quake: Multiplayer → Local → Refresh, then pick the shared server or someone's game.",
                   'Coming soon: the <b>co-op of the week</b>, one game for everybody; each plays with their own account and bought copy.',
                   'A game hung: Menu → Games → <b>Force-close game</b>. It closes Windows games (Proton) and Quake; Steam stays open.|A game hung: Menu → '
                   'Games → <b>Force-close game</b> closes Quake; the desktop stays.',
                   'Force-close game does not close native Linux games: quit from its window or tell the admin.|If Quake still does not respond, tell the '
                   'admin.']],
        'trouble': ['If something fails',
                    ['“Too many attempts”: wait a few minutes and try again.',
                     '“Taking longer than usual”: it is still switching on; give it a bit more.',
                     'It does not let you in: reload in a minute. <b>Enter the desktop</b> only works while the desktop is open.',
                     'The mouse escapes in a game: <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd>, and use Chrome, Edge or Brave.',
                     'Your login here lasts 12 hours; after that, log in again.',
                     'If it still fails, tell the admin what the page said.']]}}


# A search box for ProtonDB (how well a Windows game runs on Linux): it opens ProtonDB's own search in a new tab, nothing is fetched by the door.
PROTON_T = {"es": ("¿Anda en Linux?", "Antes de comprar o instalar, buscá el juego en ProtonDB: Platinum y Gold andan bien; Silver con detalles; Bronze y Borked, mejor no.", "Nombre del juego", "Buscar en ProtonDB"),
            "ru": ("Пойдёт ли на Linux?", "Перед покупкой или установкой найди игру на ProtonDB: Platinum и Gold работают хорошо; Silver с мелочами; Bronze и Borked — лучше не надо.", "Название игры", "Искать на ProtonDB"),
            "en": ("Does it run on Linux?", "Before buying or installing, look the game up on ProtonDB: Platinum and Gold run well; Silver with small issues; Bronze and Borked, better not.", "Game name", "Search ProtonDB")}


def proton_html(lang):
    t = PROTON_T[lang]
    return (f"<div class=proton><h2>{t[0]}</h2><p>{t[1]}</p><form class=pdb method=get action='https://www.protondb.com/search' target=_blank rel='noopener noreferrer'>"
            f"<input name=q placeholder='{t[2]}' required maxlength=80 aria-label='{t[2]}'><button>{t[3]}</button></form></div>")


TOP_T = {"es": "↑ Arriba", "ru": "↑ Наверх", "en": "↑ Top"}
LANG_NAMES = (("es", "Español"), ("ru", "Русский"), ("en", "English"))

# The gift card: a white card with mountains (the door's amber node as their sun) and a one-time QR; with it a phone enters and the desktop
# switches on. On only where door.json has "one_time": true. The QR is drawn here (vendored qrcodegen.py, MIT): nothing is sent to an
# outside QR service, which would see the token.
CARD_T = {"es": {"phone": "Abrir en el teléfono", "title": "Tu escritorio", "scan": "Escaneá con el teléfono: entrás y se prende.",
                 "once": "Sirve una sola vez y vence en 5 minutos. Para otra, recargá esta página.", "go": "Entrar y prender",
                 "here": "Con este enlace entrás a tu escritorio y se prende solo.",
                 "gone": "Este enlace ya se usó o venció. Pedí otro desde tu sesión o a tu bot."},
          "ru": {"phone": "Открыть на телефоне", "title": "Твой рабочий стол", "scan": "Отсканируй телефоном: войдёшь, и он включится.",
                 "once": "Работает один раз и действует 5 минут. Для нового обнови страницу.", "go": "Войти и включить",
                 "here": "По этой ссылке ты войдёшь в свой рабочий стол, и он включится сам.",
                 "gone": "Эта ссылка уже использована или истекла. Попроси новую в своей сессии или у бота."},
          "en": {"phone": "Open on your phone", "title": "Your desktop", "scan": "Scan it with your phone: you are in and it switches on.",
                 "once": "Works once and expires in 5 minutes. For another, reload this page.", "go": "Enter and switch on",
                 "here": "This link takes you into your desktop and switches it on.",
                 "gone": "This link was already used or has expired. Ask for a new one from your session or your bot."}}
PEAKS = ("<svg class=peaks viewBox='0 0 600 150' aria-hidden=true preserveAspectRatio='xMidYMax slice'>"
         "<circle cx='468' cy='52' r='15' fill='#f0b44c'/>"
         "<path d='M0 150V108L70 70l50 25 70-55 60 50 50-25 60 40 60-45 60 40 60-25 60 20v55z' fill='#eef1f5'/>"
         "<path d='M0 150V126l90-36 60 28 80-46 70 48 80-32 70 36 70-28 80 32v24z' fill='#fff' stroke='#1c2233' stroke-width='1.5' stroke-linejoin='round'/>"
         "<path d='M216 80l14-8 14 9M366 98l14-10 15 10M506 104l14-8 12 8' fill='none' stroke='#1c2233' stroke-width='1.2' stroke-linecap='round'/></svg>")
CARD_CSS = (
    "main:has(.gift){background:transparent;border:0;padding:1rem;width:min(100% - 2rem,760px)}"
    ".card{position:relative;overflow:hidden;margin-top:1rem;border:1px solid #dfe3ea;border-radius:18px;aspect-ratio:1.586;box-sizing:border-box;"
    "display:grid;grid-template-columns:auto 1fr;gap:1.6rem;align-items:start;padding:1.6rem;background:#fff}"
    ".qr{display:block;width:clamp(9.5rem,28vw,13rem);height:auto;position:relative;z-index:1}"
    ".card h1{font-size:1.9rem;margin:.2rem 0 .5rem;color:#1c2233}.card p{color:#4a5368;margin:.35rem 0;max-width:32ch;position:relative;z-index:1}"
    ".card .small{font-size:.9rem;color:#5d6578}.peaks{position:absolute;left:0;right:0;bottom:0;width:100%;height:40%;z-index:0}"
    ".card form{position:relative;z-index:1}.card button{width:auto}"
    "@media (max-width:640px){.card{aspect-ratio:auto;grid-template-columns:1fr;justify-items:center;text-align:center;padding-bottom:8rem}}"
    ".card .peaks{position:absolute;height:40%}")


def qr_svg(text):
    """The QR as inline SVG: dark on white, quiet zone of 4, error correction HIGH so the amber node can sit in its middle (it covers
    about 3% of the code; HIGH recovers 30%)."""
    for d in (os.path.dirname(os.path.abspath(__file__)), "/usr/local/share/bridgeai-door"):
        if d not in sys.path:
            sys.path.append(d)
    import qrcodegen
    q = qrcodegen.QrCode.encode_text(text, qrcodegen.QrCode.Ecc.HIGH)
    n, b = q.get_size(), 4
    c, r = n / 2, max(2.0, n * 0.075)
    keep = lambda x, y: q.get_module(x, y) and (x + .5 - c) ** 2 + (y + .5 - c) ** 2 > (r + .8) ** 2
    path = "".join(f"M{x + b} {y + b}h1v1h-1z" for y in range(n) for x in range(n) if keep(x, y))
    return (f"<svg class=qr viewBox='0 0 {n + 2 * b} {n + 2 * b}' role=img aria-label='QR' shape-rendering=crispEdges>"
            f"<rect width='100%' height='100%' fill='#fff'/><path d='{path}' fill='#1c2233'/>"
            f"<circle cx='{c + b}' cy='{c + b}' r='{r}' fill='#f0b44c'/></svg>")


def guide_ways(person):
    return ["web"] + (["moonlight"] if (person or {}).get("moonlight") else [])


# Shared by every door page (the guide's design pass, extended to all pages): the node is the door's one mark, the same one as the guide's flow:
# filled amber = on, amber ring = switching on, grey ring = off or resting, red ring = something failed. Plain CSS, nothing from outside.
SHARED_CSS = (
    "header.bar{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:.4rem 1.5rem}header.bar h1{margin:0}"
    ".links{display:flex;flex-wrap:wrap;gap:.4rem .7rem;align-items:center}.links a{color:var(--muted);text-decoration:none;font-size:.92rem}"
    ".links a:hover{color:var(--text);text-decoration:underline}.links form{display:inline}"
    ".links .pill,.links button,.btnlike{all:unset;box-sizing:border-box;cursor:pointer;display:inline-flex;align-items:center;min-height:2.75rem;"
    "padding:0 1rem;border:1px solid var(--line);border-radius:10px;background:var(--tile);color:var(--text);font-weight:500;line-height:1.2}"
    ".links .pill:hover,.links button:hover,.btnlike:hover{border-color:var(--text);text-decoration:none}"
    ".links .pill:focus-visible,.links button:focus-visible{outline:2px solid var(--ink);outline-offset:2px}"
    ".btnlike:focus-visible{outline:2px solid var(--ink);outline-offset:2px}"
    ".state{display:flex;align-items:center;gap:.65rem;font-size:1.15rem;color:var(--text);margin:.9rem 0 1rem}"
    ".state::before,.mark::before{content:'';flex:0 0 1.05rem;height:1.05rem;box-sizing:border-box;border-radius:50%;border:2px solid var(--muted)}"
    ".s-open::before,.mark::before{background:var(--amber);border-color:var(--amber)}.s-starting::before{border-color:var(--amber);animation:node 1.6s ease-in-out infinite}"
    ".s-error::before{border-color:var(--stop)}@keyframes node{50%{box-shadow:0 0 0 .4rem color-mix(in srgb,var(--amber) 25%,transparent)}}"
    ".mark{display:flex;align-items:center;gap:.65rem}"
    "kbd{background:var(--tile);border:1px solid var(--line);border-bottom:3px solid #c9cfda;border-radius:5px;padding:.05em .45em;font-weight:500}"
    ".totop{position:fixed;right:1rem;bottom:1rem;z-index:5;min-width:2.75rem;height:2.75rem;padding:0 1rem;box-sizing:border-box;border-radius:10px;"
    "display:grid;place-items:center;background:var(--surface);border:2px solid var(--amber);color:var(--ink);text-decoration:none;font-weight:500}"
    ".totop:hover{background:var(--amber);color:var(--ink)}html{scroll-behavior:smooth}"
    "label{display:block;color:var(--muted);font-size:.92rem;margin-top:.7rem}label input{margin-top:.25rem}form>button{margin-top:1rem}"
    ".row form>button,.pdb>button,.foot form>button{margin-top:0}"
    ".show{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr);gap:1.6rem;align-items:start;margin-top:.4rem}"
    ".show .go{margin:0}.show .say{color:var(--muted);margin:.5rem 0 0}.show .picks{margin-top:1rem}"
    ".facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(7.5rem,1fr));gap:.3rem 1rem;margin:.9rem 0 0}.facts dt{color:var(--muted);font-size:.82rem}"
    ".facts dd{margin:0;font-variant-numeric:tabular-nums}"
    "@media (max-width:720px){.show{grid-template-columns:1fr}.show .screen{display:none}"
    ".show .picks{grid-template-columns:repeat(3,minmax(0,1fr));gap:.4rem}.pick{padding:.25rem}.pick b{font-size:.85rem;margin:.25rem .1rem 0}"
    ".pick small{font-size:.75rem}header.bar h1{font-size:1.5rem}.links{font-size:.92rem;gap:.2rem .9em}.state{margin:.5rem 0 .8rem}}"
    "@media (prefers-reduced-motion:reduce){html{scroll-behavior:auto}.s-starting::before{animation:none}}"
    "@media (max-width:640px){main{padding:1.4rem 1.4rem 7.5rem}}")

# The guide page went through the design pass of GUIA_SITIOS.md §0 (the frontend-design plugin + the sites guide); the mark says which guide
# version. Change it only after a new pass against a newer guide, never by hand without one.
DESIGN_MARK = '<meta name="design-guide" content="guia-sitios@a787438 frontend-design 2026-11-28">'
# One bold thing: the flow is a power-up sequence on a line (first stop filled amber = switch on, last ringed red = switch off), vertical on a
# phone. Everything else stays quiet: hairline-ruled sections in two columns, lines under 70 characters, keys drawn as keycaps.
GUIDE_CSS = (
    ".tabs{display:inline-flex;margin:1.1rem 0 0;border:1px solid var(--line);border-radius:10px;padding:3px}"
    ".tabs a{display:inline-flex;align-items:center;min-height:calc(2.75rem - 8px);padding:0 1rem;border-radius:7px;color:var(--muted);text-decoration:none;margin:0}.tabs a.on{background:var(--tile);color:var(--text)}"
    ".flow{list-style:none;counter-reset:f;display:grid;grid-auto-flow:column;grid-auto-columns:1fr;margin:1.9rem 0 .4rem;padding:0}"
    ".flow li{counter-increment:f;position:relative;margin:0;padding:2.2rem 1rem 0 0;line-height:1.35}"
    ".flow li::before{content:counter(f);position:absolute;z-index:1;top:0;left:0;width:1.6rem;height:1.6rem;box-sizing:border-box;border-radius:50%;"
    "display:grid;place-items:center;font-size:.8rem;font-weight:600;background:var(--surface);border:2px solid var(--amber);color:var(--ink)}"
    ".flow li::after{content:'';position:absolute;top:calc(.8rem - 1px);left:1.6rem;right:0;height:2px;background:color-mix(in srgb,var(--amber) 40%,var(--line))}"
    ".flow li:first-child::before{background:var(--amber);color:var(--ink)}.flow li:last-child::before{border-color:var(--stop);color:var(--stop)}"
    ".flow li:last-child::after{display:none}"
    ".guide section{border-top:1px solid var(--line);margin-top:1.5rem;padding-top:.1rem}.guide section h2{font-size:1.15rem;margin:.9rem 0 .45rem}"
    ".guide li{max-width:68ch}.cols{columns:2 22rem;column-gap:2.5rem}.cols section{break-inside:avoid}"
    ".guide .proton{margin-top:1.4rem;padding:.2rem 1rem 1rem;background:var(--tile);border-radius:10px}.guide .proton h2{margin-top:.8rem}"
    "@media (max-width:640px){.flow{grid-auto-flow:row}.flow li{padding:0 0 1.2rem 2.5rem}"
    ".flow li::after{top:1.6rem;bottom:0;left:calc(.8rem - 1px);right:auto;width:2px;height:auto}}")


def guide_html(lang, person, way="web"):
    g, p = GUIDE[lang], person or {}
    way = way if way in guide_ways(p) else "web"
    ml = html.escape(str(p.get("moonlight") or ""))
    pick = lambda ln: ln.split("|")[1 if p.get("games") == "quake" else 0] if "|" in ln else ln
    # "ml:" lines point at the Moonlight tab: only for a person who has that guide (the same test as guide_ways).
    shown = lambda lines: [ln[3:] if ln.startswith("ml:") else ln for ln in lines if not ln.startswith("ml:") or "moonlight" in guide_ways(p)]
    sec = lambda title, lines: f"<section><h2>{title}</h2><ul>" + "".join(f"<li>{pick(ln).format(ml=ml)}</li>" for ln in shown(lines)) + "</ul>"
    first, *rest = g[way]["sections"]
    out = proton_html(lang) if p.get("games") and p.get("games") != "quake" else ""      # the game lookup on top: it is what people come back for
    out += "<ol class=flow>" + "".join(f"<li>{s}</li>" for s in g[way]["flow"]) + "</ol>"
    out += sec(*first) + "</section><div class=cols>" + "".join(sec(*x) + "</section>" for x in rest) + "</div>"
    if p.get("games"):
        out += sec(*g["games"]) + "</section>"
    return out + sec(*g["trouble"]) + "</section>"


def make_handler(door):
    class H(http.server.BaseHTTPRequestHandler):
        server_version = "door"
        sys_version = ""

        def log_message(self, fmt, *a):
            pass

        def ip(self):
            return (self.headers.get("X-Real-IP") or self.client_address[0])[:64]

        def cookie(self):
            m = re.search(r"(?:^|;\s*)door_s=([A-Za-z0-9_-]{20,64})", self.headers.get("Cookie", ""))
            return m.group(1) if m else ""

        def sess(self):
            return door.sessions.get(self.cookie())

        def lang(self, who=None):
            p = door.person(who) if who else None
            if (p or {}).get("lang") in T:
                return p["lang"]
            al = self.headers.get("Accept-Language", "")[:5]
            return "ru" if "ru" in al else "en" if al.startswith("en") else "es"

        def send(self, code, body=b"", ctype="text/html; charset=utf-8", headers=()):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store" if not ctype.startswith("image/") else "private, max-age=86400")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def page(self, lang, body, code=200, headers=(), head="", css="", peaks=True):
            self.send(code, PAGE.format(lang=lang, title=T[lang]["title"], body=body, extra=SHOW_CSS + SHARED_CSS + css, head=head or DESIGN_MARK,
                                        peaks=PEAKS if peaks else "").encode(), headers=headers)

        def redirect(self, to, headers=()):
            self.send(303, b"", headers=(("Location", to),) + tuple(headers))

        def form(self):
            n = min(int(self.headers.get("Content-Length", "0") or 0), 4096)
            raw = self.rfile.read(n).decode("utf-8", "replace")
            return {k: urllib.request.unquote(v.replace("+", " ")) for k, v in (x.split("=", 1) for x in raw.split("&") if "=" in x)}

        def login_page(self, lang, msg=""):
            t = T[lang]
            self.page(lang, f"<h1 class=mark>{t['title']}</h1>"
                            f"{f'<p class=err role=alert>{msg}</p>' if msg else ''}<form method=post action=/_door/login>"
                            f"<label>{t['user']}<input name=u autocomplete=username required maxlength=12 autocapitalize=none spellcheck=false></label>"
                            f"<label>{t['pass']}<input name=p type=password autocomplete=current-password required maxlength=200></label>"
                            f"<button>{t['login']}</button></form>", 200 if not msg else 401)

        def showroom(self, who, lang, csrf, act, facts=""):
            """The desktops as a picker: a big screen with the chosen one, small previews to pick from, one button for the chosen one.
            act: "start" (Encender with it) or "change" (the place is open: the look changes live)."""
            st, cur = SHOW_T[lang], door.desktop(who)
            src = lambda d: f"/_door/desktops/{d['img']}"
            # the button first (straight to the point, and no scrolling on a phone), then the picks; the big preview sits beside them on a
            # wide screen and is left out on a phone (the picks already show each desktop)
            out = f"<section class=show><form method=post action=/_door/start><input type=hidden name=c value='{csrf}'>"
            for d in DESKTOPS:
                name, desc = d[lang]
                label = (st["on"] if act == "start" else st["change"]).format(n=name)
                out += (f"<button class=go data-d={d['id']}>{label}</button>" if d["ready"] else f"<button class=go data-d={d['id']} disabled>{st['soon']}</button>")
                out += f"<p class=say data-d={d['id']}>{desc}</p>"
            out += facts + f"<fieldset class=picks><legend>{st['pick']}</legend>"
            for d in DESKTOPS:
                name, desc = d[lang]
                out += (f"<input type=radio name=d id=d-{d['id']} value={d['id']}{' checked' if d['id'] == cur else ''}>"
                        f"<label for=d-{d['id']} class='pick{'' if d['ready'] else ' soon'}'><img src='{src(d)}' alt=''><b>{name}</b>"
                        f"<small>{'' if d['ready'] else st['soon']}</small></label>")
            out += "</fieldset></form><div class=screen>" + "".join(f"<img data-d={d['id']} src='{src(d)}' alt=''>" for d in DESKTOPS) + "</div>"
            return out + "</section>"

        def state_page(self, s, want=""):
            who = s["person"]
            lang = want if want in T else self.lang(who)
            games = door.games.refresh() if door.shows_games(who) else None     # asked while the gate answers below
            t, st = T[lang], door.state(who)
            c = html.escape(s["csrf"])
            btn = lambda act, label, cls="": f"<form method=post action=/_door/{act}><input type=hidden name=c value='{c}'><button class='{cls}'>{label}</button></form>"
            node = {"open": "s-open", "starting": "s-starting", "error": "s-error"}.get(st["state"], "s-off")
            card = f"<a class=pill href=/_door/card>{CARD_T[lang]['phone']}</a>" if door.conf.get("one_time") else ""
            langs = "".join(f"<a href='/_door/?l={l}' lang={l}>{n}</a>" for l, n in LANG_NAMES if l != lang)
            body = (f"<div class=panel id=top><header class=bar><h1>{html.escape(who)}</h1><nav class=links>{card}<a class=pill href='/_door/guide?l={lang}'>{t['guide']}</a>"
                    f"{langs}" + btn("logout", t["logout"], "out") + "</nav></header>"
                    f"<p class='st state {node}' role=status>{maint_text(t, st) if st['state'] == 'maintenance' else t.get(st['state'], t['error'])}</p>")
            if st["state"] == "open":
                body += f"<p>{t['closes'].format(m=st.get('closes_in_min', '?'))}</p>"
                if shader_line(lang, st.get("shaders")):
                    body += f"<p class=st role=status>{html.escape(shader_line(lang, st.get('shaders')))}</p>"
                body += f"<div class=row><form method=get action=/><button>{t['enter']}</button></form>"
                body += btn("keep", t["keep"], "sec") + btn("stop", t["close"], "stop") + "</div>"
                body += self.showroom(who, lang, c, "change", facts_html(lang, "open", door.known.get(who), None, door.now()))
            elif st["state"] == "maintenance":
                body += f"<p>{t['maint_more']}</p><script>setTimeout(()=>location.reload(),60000)</script>"
            elif st["state"] in ("off", "asleep", "error"):
                body += self.showroom(who, lang, c, "start", facts_html(lang, st["state"], door.known.get(who),
                                                                      door.eta_guess("wake" if st["state"] == "asleep" else "warm"), door.now()))
            else:
                e, lt = door.eta(who), LOAD_T[lang]
                if e:
                    body += f"<p>{lt['eta'].format(s=e[0]) if e[0] > 0 else lt['late']}</p>"
                body += "<script>setTimeout(()=>location.reload(),5000)</script>"
            diag = bool((door.person(who) or {}).get("diag"))
            if diag and st.get("prep"):
                pr = st["prep"]
                body += f"<p class=st>{html.escape(LOAD_T[lang]['prep'].format(g=pr.get('name') or pr.get('appid'), p=pr.get('pct') if pr.get('pct') is not None else '?'))}</p>"
            if diag and door.timings:
                body += f"<p class=st>{html.escape(LOAD_T[lang]['took'].format(t=', '.join(f'{k} {v} s' for k, v in door.timings[-5:])))}</p>"
            if games is not None:
                body += games_html(lang, door.games.status(games))
            body += load_html(lang, st.get("host"), st["state"])
            long_page = st["state"] in ("open", "off", "asleep", "error")          # the showroom makes it more than a screen on a phone
            body += f"<div class=foot><a class=btnlike href='/_door/guide?l={lang}'>{t['guide']}</a>" + btn("logout", t["logout"], "sec") + "</div>"   # Salir at the end too
            body += (f"<a class=totop href=#top>{TOP_T[lang]}</a>" if long_page else "") + "</div>"
            self.page(lang, body)

        def base_url(self):
            return (door.conf.get("public_url") or "https://" + (self.headers.get("Host") or "localhost")).rstrip("/")

        def card_page(self, s):
            who = s["person"]
            lang, c = self.lang(who), CARD_T[self.lang(who)]
            url = f"{self.base_url()}/_door/t/{door.tickets.mint(who, door.now())}"
            back = f"<a class=pill href=/_door/>← {T[lang]['title']}</a>"
            self.page(lang, f"<div class=gift><header class=bar><span></span><nav class=links>{back}</nav></header><div class=card>{qr_svg(url)}"
                            f"<div><h1>{c['title']}</h1><p>{c['scan']}</p><p class=small>{c['once']}</p></div>{PEAKS}</div></div>",
                      headers=(("Cache-Control", "no-store"),), css=CARD_CSS, peaks=False)

        def ticket_page(self, tok, lang, ok, code=200, headers=()):
            c = CARD_T[lang]
            inner = (f"<h1>{c['title']}</h1><p>{c['here']}</p><form method=post action=/_door/t/{tok}><button>{c['go']}</button></form>" if ok
                     else f"<h1>{c['title']}</h1><p>{c['gone']}</p>")
            self.page(lang, f"<div class=gift><div class=card style='grid-template-columns:1fr'><div>{inner}</div>{PEAKS}</div></div>", code,
                      headers=(("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer")) + tuple(headers), css=CARD_CSS, peaks=False)

        def guide_page(self, s, want, way):
            who = s["person"]
            p, lang = door.person(who), want if want in GUIDE else self.lang(who)
            ways = guide_ways(p)
            way = way if way in ways else "web"
            tabs = "".join(f"<a class='{'on' if w == way else ''}' href='/_door/guide?s={w}&l={lang}'"
                           f"{' aria-current=page' if w == way else ''}>{GUIDE[lang]['tabs'][w]}</a>" for w in ways)
            langs = "".join(f"<a href='/_door/guide?s={way}&l={l}' lang={l}>{n}</a>" for l, n in LANG_NAMES if l != lang)
            back = f"<a class=pill href='/_door/?l={lang}'>← {T[lang]['title']}</a>"
            out = (f"<form method=post action=/_door/logout><input type=hidden name=c value='{html.escape(s['csrf'])}'>"
                   f"<button class='out'>{T[lang]['logout']}</button></form>")
            self.page(lang, f"<div class=guide id=top><header class=bar><h1>{T[lang]['guide']}: {html.escape(who)}</h1><nav class=links>{back}{langs}{out}</nav></header>"
                      + (f"<nav class=tabs>{tabs}</nav>" if len(ways) > 1 else "") + guide_html(lang, p, way)
                      + f"<a class=totop href=#top>{TOP_T[lang]}</a></div>", head=DESIGN_MARK, css=GUIDE_CSS)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            s = self.sess()
            if path == "/_door/auth":                      # nginx auth_request: is this session allowed through to its open place?
                if not s:
                    return self.send(401)
                up, basic = door.upstream(s["person"]), read_secret(door.conf, s["person"], "basic")
                if not up or not basic or door.state_cached(s["person"])["state"] != "open":
                    return self.send(403)
                return self.send(200, headers=(("X-Door-Upstream", up), ("X-Door-Auth", basic)))
            if path in ("/_door/", "/_door"):
                if not s:
                    return self.redirect("/_door/login")
                q = self.path.split("?", 1)[1] if "?" in self.path else ""
                m = re.search(r"(?:^|&)l=([a-z]{2})(?:&|$)", q)
                return self.state_page(s, m.group(1) if m else "")
            if path.startswith("/_door/desktops/"):          # the showroom's previews: a fixed list of names, never a path from the request
                name = path.rsplit("/", 1)[1]
                if not s or name not in {d["img"] for d in DESKTOPS}:
                    return self.send(404, b"not found", "text/plain")
                try:
                    with open(os.path.join(door.conf.get("desktops_dir", "/usr/local/share/bridgeai-door/desktops"), name), "rb") as fh:
                        return self.send(200, fh.read(), "image/webp")
                except OSError:
                    return self.send(404, b"not found", "text/plain")
            if path == "/_door/guide":
                if not s:
                    return self.redirect("/_door/login")
                q = self.path.split("?", 1)[1] if "?" in self.path else ""
                m, w = re.search(r"(?:^|&)l=([a-z]{2})(?:&|$)", q), re.search(r"(?:^|&)s=([a-z]{3,9})(?:&|$)", q)
                return self.guide_page(s, m.group(1) if m else "", w.group(1) if w else "web")
            if path == "/_door/state":
                return self.send(200, json.dumps(door.state(s["person"]) if s else {"state": "login"}).encode(), "application/json") if s else self.send(401)
            if path == "/_door/login":
                return self.redirect("/_door/") if s else self.login_page(self.lang())
            if path == "/_door/card" and door.conf.get("one_time"):
                return self.card_page(s) if s else self.redirect("/_door/login")
            m = re.fullmatch(r"/_door/t/([^/]+)", path)
            if m and not door.conf.get("one_time"):          # a card from when it was on: say so in words, not a bare 404
                return self.ticket_page("", self.lang(), False, 410)
            if m and door.conf.get("one_time"):                # looking only: the button below uses the token, so a link preview burns nothing
                tok = m.group(1) if TICKET_OK.fullmatch(m.group(1)) else ""
                who = door.tickets.peek(tok, door.now()) if tok else None
                return self.ticket_page(tok, self.lang(who), bool(who), 200 if who else 410)
            self.send(404, b"not found", "text/plain")

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            f = self.form()
            if path == "/_door/login":
                user, ip = (f.get("u") or "").strip().lower(), self.ip()
                lang = self.lang(user if door.person(user) else None)
                if door.limits.blocked(ip, user, door.now()):
                    return self.login_page(lang, T[lang]["slow"])
                stored = read_secret(door.conf, user, "pass") if door.person(user) else ""
                ok = check_password(f.get("p", ""), stored or hash_password("x", b"0" * 16))     # same work whether the name exists or not
                if not (ok and stored):
                    door.limits.fail(ip, user, door.now())
                    return self.login_page(lang, T[lang]["bad"])
                sid = door.sessions.new(user, door.now())
                return self.redirect("/_door/", headers=(("Set-Cookie", f"door_s={sid}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age={SESSION_S}"),))
            m = re.fullmatch(r"/_door/t/([^/]+)", path)
            if m and door.conf.get("one_time"):                # the token is the credential: used once, then a normal session, and the desktop starts
                ip, tok = self.ip(), m.group(1) if TICKET_OK.fullmatch(m.group(1)) else ""
                if door.limits.blocked(ip, "~t:" + ip, door.now()):
                    return self.ticket_page("", self.lang(), False, 429)
                who = door.tickets.use(tok, door.now()) if tok else None
                if not who or not door.person(who):
                    door.limits.fail(ip, "~t:" + ip, door.now())
                    return self.ticket_page("", self.lang(), False, 410)
                sid = door.sessions.new(who, door.now())
                if door.state(who).get("state") in ("off", "asleep"):
                    door.act(who, "start")
                return self.redirect("/_door/", headers=(("Set-Cookie", f"door_s={sid}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age={SESSION_S}"),))
            s = self.sess()
            if not s:
                return self.redirect("/_door/login")
            if not hmac.compare_digest(f.get("c", ""), s["csrf"]):
                return self.send(403, b"bad form", "text/plain")
            if path == "/_door/logout":
                door.sessions.drop(self.cookie())
                return self.redirect("/_door/login", headers=(("Set-Cookie", "door_s=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0"),))
            if path in ("/_door/start", "/_door/stop", "/_door/keep"):
                door.act(s["person"], path.rsplit("/", 1)[1], f.get("d") if f.get("d") in READY else None)
                return self.redirect("/_door/")
            self.send(404, b"not found", "text/plain")

    return H


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def check(conf):
    problems = []
    if not conf.get("gate"):
        problems.append("no gate URL")
    for who, p in conf["people"].items():
        if not NAME_OK.fullmatch(who):
            problems.append(f"{who}: bad name")
            continue
        for k in ("pass", "token", "basic"):
            fpath = os.path.join(conf["secrets_dir"], f"{who}.{k}")
            if not os.path.isfile(fpath):
                problems.append(f"{who}: missing {fpath}")
            elif os.stat(fpath).st_mode & 0o077:
                problems.append(f"{who}: {fpath} is readable by others (chmod 600)")
        if not p.get("lan") or not p.get("port"):
            problems.append(f"{who}: no lan/port of the place")
    for g in conf.get("game_servers") or []:
        if not isinstance(g, dict) or not ADDR_OK.fullmatch(str(g.get("addr", ""))) or g.get("kind", "quake3") not in GAME_KINDS or not g.get("label"):
            problems.append(f"game server {g!r}: needs label, addr HOST:PORT and kind {'|'.join(GAME_KINDS)}")
    return problems


def main(argv=None):
    a = (argv or sys.argv)[1:]
    if not a or a[0] not in ("serve", "passwd", "check"):
        sys.exit(__doc__)
    conf = load_conf()
    if a[0] == "check":
        p = check(conf)
        print("\n".join(p) if p else "ok")
        sys.exit(1 if p else 0)
    if a[0] == "passwd":
        who = a[1] if len(a) > 1 else ""
        if who not in conf["people"]:
            sys.exit(f"{who!r} is not in {CONF}")
        pw = getpass.getpass("new door password: ")
        if len(pw) < 10 or pw != getpass.getpass("again: "):
            sys.exit("passwords differ or shorter than 10 characters: nothing changed")
        fpath = os.path.join(conf["secrets_dir"], who + ".pass")
        fd = os.open(fpath + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(hash_password(pw) + "\n")
        if os.geteuid() == 0:                                  # run as root (the folder is root's): the file belongs to the door's user
            import pwd
            u = pwd.getpwnam("door")
            os.chown(fpath + ".new", u.pw_uid, u.pw_gid)
        os.replace(fpath + ".new", fpath)
        print(f"door password for {who} set")
        return
    host, port = conf["listen"].rsplit(":", 1)
    if host not in ("127.0.0.1", "::1"):
        sys.exit("the door listens on localhost only (nginx in front)")
    srv = Server((host, int(port)), make_handler(Door(conf)))
    print(f"door on {host}:{port}, {len(conf['people'])} people", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
