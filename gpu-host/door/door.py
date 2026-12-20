#!/usr/bin/env python3
"""The door: one web front for every place (see ../places/DOOR.md). Runs on an always-on machine behind nginx, which terminates TLS and proxies.

  door.py serve                         the service (listens on 127.0.0.1 only; nginx is the only client)
  door.py passwd PERSON                 sets PERSON's door password (run as root; asked twice on the terminal, stored as a scrypt hash owned by
                                        the door's user; never printed)
  door.py check                         validates the configuration and the secret files, prints what is missing

For people with games, the state page also shows the game servers in door.json's "game_servers" (Quake III getstatus over UDP, cached 15 s):
map, players and their in-game names, so they see whether somebody is playing before they switch on.

What it does, per person: a login (password, rate-limited), a page with the person's place (asleep / off / starting / open, the time left) and three
actions: Switch on (wakes the GPU host through the wake service when it does not answer, then opens the place through the GPU gate), Enter the
desktop (proxied by nginx through this door) and Switch off. Everything the gate decides stays in the gate: idle clock, open game, hold. The door holds,
per person, only the place's gate token and its basic-auth line (files 0600 owned by the door's user), and never sends either to the browser.

nginx asks GET /_door/auth for every request outside /_door/ (auth_request): 200 with X-Door-Upstream (the place's LAN address:port) and
X-Door-Auth (the place's Authorization header) when the session is valid and the place is open, 401 otherwise (nginx then sends the browser to
the login or the state page). Stdlib only.

Languages: the pages are written here in English and translated by the language packs (locales/README.md): aibridge_lang.py and locales/ from the
repository, or the copies installed in /usr/local/share/bridgeai-door; without them everything is in English. door.json "langs" (else
$AIBRIDGE_LANGS) is the installation's chosen set, the first one its default.

  door.py localize FILE                 prints FILE (nginx-door.conf, maintenance/index.html) with its static page in those languages
"""
import base64, getpass, hashlib, hmac, html, http.server, importlib.util, json, os, re, secrets, socket, socketserver, sys, threading, time, urllib.error, urllib.request

CONF = os.environ.get("DOOR_CONF", "/etc/bridgeai-door/door.json")
NAME_OK = re.compile(r"[a-z][a-z0-9]{1,11}")
SESSION_S = 12 * 3600
FAILS_PER_IP, FAILS_WINDOW = 10, 900          # failed logins one address may make in the window
FAILS_PER_USER = 20                           # failed logins on one name in the window (then that name waits)
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}
TICKET_S, TICKETS_PER_PERSON = 300, 3          # a one-time way in lasts 5 min; at most 3 alive per person
TICKET_OK = re.compile(r"[A-Za-z0-9_-]{16,64}")
HERE = os.path.dirname(os.path.abspath(__file__))
LANG_PLACES = (HERE, os.path.join(HERE, "..", "..", "aibridge"), "/usr/local/share/bridgeai-door")
AREA = "gpu-host.door.door.json"             # this program's messages inside each language pack


class _English:
    """Stands in for aibridge_lang where it is not installed: every page shows the source text, English."""
    mark = staticmethod(lambda text: text)
    markc = staticmethod(lambda context, text: text)
    normalize = staticmethod(lambda value: None)
    parse_set = staticmethod(lambda value: [])
    choose = staticmethod(lambda *wanted, langs=None: "en")
    available = staticmethod(lambda: {"en": {"name": "English"}})
    pack_file = staticmethod(lambda code, name: None)

    def tr(self, text, code=None, /, **values):
        return re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)

    def trc(self, context, text, code=None, /, **values):
        return self.tr(text, code, **values)

    def trn(self, one, other, n, code=None, /, **values):
        values.setdefault("n", n)
        return self.tr(one if abs(n) == 1 else other, code, **values)


def _lang_module(places=LANG_PLACES):
    """aibridge_lang.py, with the locales/ folder beside it: next to this file, in the repository, else where the door is installed."""
    for folder in places:
        path = os.path.join(folder, "aibridge_lang.py")
        if os.path.isfile(path):
            try:
                spec = importlib.util.spec_from_file_location("aibridge_lang", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
            except Exception as exc:      # a broken install must not take the door down
                print(f"door: cannot load {path} ({type(exc).__name__}): the pages are in English", file=sys.stderr)
    return _English()


L = _lang_module()


def with_texts():
    """Every installed language that has the door's texts, English last."""
    return [c for c in sorted(L.available(), key=lambda c: (c == "en", c)) if c == "en" or L.pack_file(c, AREA) != L.pack_file("en", AREA)]


def offered(conf):
    """The languages the pages can be shown in: the installation's chosen set (door.json "langs", else $AIBRIDGE_LANGS) in its order, else all
    of with_texts()."""
    have, chosen = with_texts(), L.parse_set(conf.get("langs") or os.environ.get("AIBRIDGE_LANGS", ""))
    return [c for c in chosen or have if c in have] or ["en"]


def choose_lang(conf, *wanted):
    """The first of `wanted` the door can show, else the installation's first language, else English."""
    have = offered(conf)
    code = L.choose(*[w for w in wanted if L.normalize(w) in have], langs=conf.get("langs"))
    return code if code in have else have[0]


def load_conf(path=None):
    with open(path or CONF) as f:
        c = json.load(f)
    c.setdefault("listen", "127.0.0.1:8095")
    c.setdefault("people", {})
    c.setdefault("secrets_dir", os.path.dirname(path or CONF))
    c.setdefault("desktops_dir", "/usr/local/share/bridgeai-door/desktops")     # the showroom's previews (desktops/*.webp of the repo)
    c.setdefault("game_servers", [])                  # [{"label", "addr": "HOST:PORT", "kind": "quake3"}]: "Playing now" for people with games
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
        self.waking = {}                                  # person -> time Switch on was pressed (the page shows "starting")
        self.cache = {}                                   # person -> (time, state): nginx asks /_door/auth on every request
        self.choice = {}                                  # person -> the desktop look they last chose here
        self.woke, self.timings = {}, []                  # person -> the host was asleep at Switch on; [(kind, seconds)] of the last starts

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
        if m and not st.get("running"):         # the operator's maintenance on the host: say until when, offer no start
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
        """Seconds a start takes, before pressing Switch on: the median of the last starts of that kind (host asleep: wake; awake: warm)."""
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
        """"Playing now" is for people whose door.json entry has games (true or "quake"), and only when servers are configured."""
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

def maint_text(lang, st):
    """"The machine is under maintenance until HH:MM." in the page's language; without an end time, no time."""
    if st.get("owner") == "power":
        return L.tr(T["power"], lang)
    u = st.get("until")
    try:
        h = L.tr(T["maint_h"], lang, t=time.strftime("%H:%M", time.localtime(int(u)))) if u else ""
    except (TypeError, ValueError, OverflowError, OSError):
        h = ""
    return L.tr(T["maintenance"], lang, h=h)


T = {"title": L.mark("Desktop"), "user": L.mark("User"), "pass": L.mark("Password"), "login": L.mark("Log in"),
     "bad": L.mark("Wrong user or password."), "slow": L.mark("Too many attempts. Wait a few minutes."), "asleep": L.mark("The machine is resting."),
     "off": L.mark("Your desktop is off."), "starting": L.mark("Switching on… (can take up to a minute)"), "open": L.mark("Your desktop is open."),
     "error": L.mark("Could not read the state."), "on": L.mark("Switch on"), "enter": L.mark("Enter the desktop"),
     "close": L.mark("Switch the desktop off"), "keep": L.mark("Keep it open"),
     "closes": L.mark("It switches off by itself after {m} min without use."), "logout": L.mark("Log out"),
     "maintenance": L.mark("The machine is under maintenance{h}."), "maint_h": L.mark(" until {t}"),
     "power": L.mark("The machines are at their power limit: your desktop opens as soon as there is room (usually a few minutes)."),
     "maint_more": L.mark("Your files are safe. Try again later; this page updates by itself."), "guide": L.mark("Guide")}
# The showroom: the desktops a person can pick at the door. "ready" ones can be chosen (the gate passes the word to the place, which applies it
# live); the others are shown so people see what is coming. Names and descriptions are messages of the packs; img is a preview in desktops_dir.
DESKTOPS = [
    {"id": "moderno", "img": "xfce-moderno.webp", "ready": True,
     "name": L.mark("XFCE modern"), "desc": L.mark("Dark, with new icons and a soft background.")},
    {"id": "clasico", "img": "xfce-clasico.webp", "ready": True,
     "name": L.mark("XFCE classic"), "desc": L.mark("The usual desktop: light and simple.")},
    {"id": "kde", "img": "kde.webp", "ready": False,
     "name": L.mark("KDE Plasma"), "desc": L.mark("Complete and polished, with a Windows-like bar. Being prepared.")},
]
READY = [d["id"] for d in DESKTOPS if d["ready"]]
# Which preview, description and button show: pure CSS on the checked radio (no script on the page).
SHOW_CSS = "".join(f".show:has(#d-{d['id']}:checked) [data-d={d['id']}]{{display:block;opacity:1}}" for d in DESKTOPS)
LOAD = {"title": L.mark("The machine now"), "cpu": L.mark("Processor"), "mem": L.mark("Memory"), "gpu": L.mark("Graphics card"),
        "vram": L.mark("Video memory"), "light": L.mark("Light: there is room for something heavy."),
        "mid": L.mark("Busy: something heavy may run slower."), "full": L.mark("Full: better wait for anything heavy."),
        "open": L.mark("Desktops open: {n}"), "of_cores": L.mark("of {n} cores"), "asleep": L.mark("The machine is resting: Switch on wakes it."),
        "eta": L.mark("Ready in about {s} s."), "late": L.mark("Taking longer than usual; still switching on."),
        "prep": L.mark("Diagnostic: Steam is preparing {g}'s shaders ({p}%)."), "took": L.mark("Diagnostic: last starts {t}.")}


# One line while Steam compiles a game's shaders in the person's place (the gate's live `shaders` state, shader_stats.py): which game, why when
# known (the game updated, the video driver or Steam changed) and about how long. Everybody sees it, not only the diagnostic mode.
SHADER = {"game": L.mark("The game"), "update": L.mark("{g} updated: compiling shaders"),
          "driver": L.mark("{g}: compiling shaders (the video driver changed)"), "steam": L.mark("{g}: compiling shaders (Steam updated)"),
          "plain": L.mark("{g}: compiling shaders"), "eta": L.mark("~{m} min"), "none": L.mark("no estimate yet"), "paused": L.mark("paused")}


def shader_line(lang, sh):
    """"CoD: World at War updated: compiling shaders, ~2 min" from the gate's `shaders` state; "" when there is none."""
    if not isinstance(sh, dict) or not sh.get("app"):
        return ""
    g = str(sh.get("game") or "").strip()[:80] or L.tr(SHADER["game"], lang)
    why = sh.get("why") if sh.get("why") in ("update", "driver", "steam") else "plain"
    head = L.tr(SHADER[why], lang, g=g)
    eta = sh.get("eta_s")
    if sh.get("paused"):
        tail = L.tr(SHADER["paused"], lang)
    elif isinstance(eta, (int, float)) and eta >= 0:
        tail = L.tr(SHADER["eta"], lang, m=max(1, round(eta / 60)))
    else:
        tail = L.tr(SHADER["none"], lang)
    return head + ", " + tail


def load_html(lang, host, state):
    """The machine's load as four meters and one plain verdict; the same for everybody, numbers only."""
    if state == "asleep" or not host:
        return f"<section class=load><p class=st>{L.tr(LOAD['asleep'], lang)}</p></section>" if state == "asleep" else ""
    pct = lambda a, b: round(100 * float(a) / float(b)) if a not in (None, "") and b not in (None, "", 0, "0") else None
    rows = [("cpu", host.get("cpu_pct"), f"{host.get('cpu_pct', '?')}% " + L.tr(LOAD["of_cores"], lang, n=host.get("cores", "?"))),
            ("mem", pct(host.get("mem_used_gb"), host.get("mem_total_gb")), f"{host.get('mem_used_gb', '?')} / {host.get('mem_total_gb', '?')} GB"),
            ("gpu", None if host.get("gpu_pct") in (None, "") else round(float(host["gpu_pct"])), f"{host.get('gpu_pct', '?')}%".replace(".0%", "%")),
            ("vram", pct(host.get("vram_used_mb"), host.get("vram_total_mb")),
             f"{round(float(host.get('vram_used_mb') or 0) / 1024, 1)} / {round(float(host.get('vram_total_mb') or 0) / 1024, 1)} GB")]
    vals = [v for _, v, _ in rows if isinstance(v, (int, float))]
    top = max(vals) if vals else 0
    verdict = L.tr(LOAD["light" if top < 50 else "mid" if top < 85 else "full"], lang)
    title = L.tr(LOAD["title"], lang)
    out = f"<section class=load aria-label='{html.escape(title)}'><h2>{title}</h2><p>{verdict}</p><dl>"
    for k, v, txt in rows:
        if v is None:
            continue
        v = max(0, min(100, int(v)))
        out += f"<div><dt>{L.tr(LOAD[k], lang)}</dt><dd><span class='bar{' hot' if v >= 85 else ''}' style='--v:{v}%'></span>{html.escape(txt)}</dd></div>"
    return out + f"</dl><p class=st>{L.tr(LOAD['open'], lang, n=int(host.get('places_running') or 0))}</p></section>"


GAMES = {"title": L.mark("Playing now"), "none": L.mark("nobody yet"), "down": L.mark("not answering"), "more": L.mark("and {n} more")}


def bots_text(lang, n):
    """"+3 bots" in the page's language (the server's own bots, shown apart from the people playing)."""
    return L.trn("+{n} bot", "+{n} bots", n, lang)


def games_html(lang, servers):
    """Per game server: its label, map, players/max and the players' in-game names (at most GAMES_NAMES), so a person sees whether somebody plays."""
    if not servers:
        return ""
    title = L.tr(GAMES["title"], lang)
    out = f"<section class='load games' aria-label='{html.escape(title)}'><h2>{title}</h2><ul>"
    for s in servers:
        label = html.escape(s["label"])
        if not s["up"]:
            out += f"<li><span class='dot down'></span><b>{label}</b> <small>· {L.tr(GAMES['down'], lang)}</small></li>"
            continue
        ps, mx, nb = s.get("players") or [], s.get("max"), s.get("bots") if isinstance(s.get("bots"), int) else 0   # ps: people only
        meta = " · ".join(x for x in (html.escape(s.get("map") or ""), f"{len(ps)}/{mx}" if isinstance(mx, int) else str(len(ps)),
                                      bots_text(lang, nb) if nb > 0 else "") if x)
        names = ", ".join(html.escape(n) for n in ps[:GAMES_NAMES] if n) + (f" {L.tr(GAMES['more'], lang, n=len(ps) - GAMES_NAMES)}" if len(ps) > GAMES_NAMES else "")
        who = f"<span class=who>{names}</span>" if ps else f"<span class='who none'>{L.tr(GAMES['none'], lang)}</span>"
        out += f"<li><span class='dot{' on' if ps else ''}'></span><b>{label}</b> <small>· {meta}</small>{who}</li>"
    return out + "</ul></section>"


FACTS = {"last": L.mark("Last time"), "never": L.markc("last time", "Not yet"), "open": L.mark("Open"), "eta": L.mark("Ready in"),
         "eta_v": L.mark("about {s} s"), "spec": L.mark("The machine"), "min": L.mark("{n} min ago"), "h": L.mark("{n} h ago"),
         "yday": L.mark("yesterday"), "days": L.mark("{n} days ago"), "cores": L.mark("{n} cores"), "mem": L.mark("{n} GB memory")}


def ago(lang, t, now):
    d = max(0, now - float(t))
    return (L.tr(FACTS["min"], lang, n=max(1, int(d // 60))) if d < 3600 else L.tr(FACTS["h"], lang, n=int(d // 3600)) if d < 86400
            else L.tr(FACTS["yday"], lang) if d < 172800 else L.tr(FACTS["days"], lang, n=int(d // 86400)))


def facts_html(lang, state, known, eta_s, now):
    """Three facts under the button, nothing more: when it was last open (or since when it is), how long it takes to switch on, what it has."""
    k, rows = known or {}, []
    if state == "open" and k.get("opened_at"):
        rows.append((L.tr(FACTS["open"], lang), ago(lang, k["opened_at"], now)))
    elif state != "open":
        last = k.get("closed_at") or k.get("opened_at")
        rows.append((L.tr(FACTS["last"], lang), ago(lang, last, now) if last else L.trc("last time", FACTS["never"], lang)))
        if eta_s:
            rows.append((L.tr(FACTS["eta"], lang), L.tr(FACTS["eta_v"], lang, s=eta_s)))
    sp = k.get("spec") or {}
    gpu = re.sub(r"^(NVIDIA\s+)?(GeForce\s+)?", "", str(sp.get("gpu") or "")).strip()
    parts = [f"{gpu} {sp['vram_gb']:g} GB".strip() if gpu and sp.get("vram_gb") else gpu,
             L.tr(FACTS["cores"], lang, n=sp["cores"]) if sp.get("cores") else "", L.tr(FACTS["mem"], lang, n=sp["mem_gb"]) if sp.get("mem_gb") else ""]
    if any(parts):
        rows.append((L.tr(FACTS["spec"], lang), ", ".join(x for x in parts if x)))
    return ("<dl class=facts>" + "".join(f"<div><dt>{a}</dt><dd>{html.escape(str(b))}</dd></div>" for a, b in rows) + "</dl>") if rows else ""


SHOW = {"pick": L.mark("Pick your desktop"), "on": L.mark("Switch on with {n}"), "change": L.mark("Switch to {n}"), "soon": L.mark("Soon"),
        "now": L.mark("Now: {n}")}

# The how-to on the door: one guide per way in (the browser, Moonlight), each a flow drawn in plain HTML (nothing loaded from outside) and short
# lists. Per person, only what they have: door.json may carry "games": true (or "quake" for a Quake-only place) and "moonlight": "ADDRESS:PORT"
# (what they type in Moonlight; no Moonlight guide without it). "full|quake-only" lines pick the second form for a Quake-only place; {ml} is the address.
# An "ml:" line is shown only to a person who has the Moonlight guide. Every line is one message of the packs: a translation keeps the "|" and "ml:".
K = lambda *keys: "+".join(f"<kbd>{k}</kbd>" for k in keys)
GUIDE = {
    "web": {
        "flow": [L.mark("Switch on"),
                 L.mark("Enter the desktop"),
                 L.mark("Play with <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd>"),
                 L.mark("Switch the desktop off")],
        "sections": [
            [L.mark("Step by step"),
             [L.mark('<b>Switch on with …</b> (under “Pick your desktop”): opens your desktop with the chosen look, and wakes the machine first if '
                     'it is asleep.'),
              L.mark('If the machine was asleep, while it wakes you see “Ready in about N s”, learned from the last starts; the page refreshes by '
                     'itself.'),
              L.mark("<b>Enter the desktop</b>: opens it through this page, with no other password."),
              L.mark("When done, come back and <b>Switch the desktop off</b>: it frees the machine for others. Your files stay."),
              L.mark("Careful: <b>Switch the desktop off</b> also closes an open game without saving. Save first.")]],
            [L.mark("If you forget to switch it off"),
             [L.mark('It switches off after 30 minutes without use. Use is being connected and touching, playing or watching something with sound; '
                     'or a heavy job without a game.'),
              L.mark("An open tab nobody touches does not count. An open game nobody is watching switches off after 10 minutes."),
              L.mark("The desktop warns 10, 5 and 1 minute before; with a bot, the first warning goes there too."),
              L.mark("To keep going: move the mouse, press <b>Keep it open</b> here, or tell your bot <code>desktop keep</code>.")]],
            [L.mark("The machine now"),
             [L.mark("At the bottom of this page you see the shared machine's load: processor, memory, graphics card and its memory."),
              L.mark("<b>Light</b>: room for something heavy. <b>Busy</b>: something heavy may run slower. <b>Full</b>: better wait."),
              L.mark("A red bar is over 85%. “Desktops open” counts them, with no names."),
              L.mark("When the machine is resting, only <b>Switch on</b> on this page wakes it; the bot cannot.")]],
            [L.mark("Shortcuts"),
             [L.mark('<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd> game mode: fullscreen, mouse captured, every key goes to the game. '
                     'First-person games need it: they need the mouse captured.'),
              L.mark("<kbd>Esc</kbd> three times in a row, or <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd> again: leave game mode."),
              L.mark('<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>F</kbd> fullscreen only · <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>G</kbd> on-screen '
                     'gamepad.')]],
            [L.mark("For games"),
             [L.mark("Games play well in the browser, at 60 frames per second, with nothing to install."),
              L.mark('ml:Moonlight works well too: an app you install, with the lowest delay on a weak connection, paired once with a PIN (the '
                     '<b>Moonlight</b> tab).'),
              L.mark('If the picture freezes now and then, above all over WiFi or from outside, pick the <b>WebRTC</b> connection mode in the '
                     "desktop's side menu (<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>), if it is there: a lost packet does not hold the "
                     'picture. On a clean home network both work.')]],
            [L.mark("Check your setup once"),
             [L.mark('Once per computer and browser: open the side menu (<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>) and look at the four '
                     'indicators. Green is best.'),
              L.mark('<b>1 Encoder</b>: the desktop encodes the picture on its graphics card. If it is white, tell the admin or your bot: it is '
                     "fixed on the desktop's side."),
              L.mark('<b>2 Capture</b>: the desktop takes the screen straight from its graphics card, with no copies. If it is white, tell the '
                     'admin or your bot.'),
              L.mark("<b>3 Decoder</b>: your browser decodes the video on your computer's graphics card. White: it works, but uses more of your "
                     "computer's processor. Yellow: your browser tried the graphics card and went back to software; it works. To make it green, "
                     'hardware decoding has to be on in your browser: ask the admin how for your computer.'),
              L.mark('<b>4 Connection</b>: green is WebRTC, white is WebSocket. If your browser can, pick <b>WebRTC</b> in the same menu. In '
                     'Firefox, if “cannot decode H.264” shows up, stay on <b>WebSocket</b>.'),
              L.mark('If something looks off (stutter, delay, a stuck picture), press <b>Copy stats</b> in that menu and paste it to the admin or '
                     'your bot: it carries the delay, the frames lost or not shown, and the freezes.')]],
            [L.mark("Copy and paste"),
             [L.mark('Copy and paste as usual (<kbd>Ctrl</kbd>+<kbd>C</kbd> / <kbd>Ctrl</kbd>+<kbd>V</kbd>) between your computer and the desktop, '
                     'both ways.'),
              L.mark("The first time, the browser asks to see the clipboard: allow it. Works in Chrome, Edge and Brave.")]],
            [L.mark("Browser and gamepad"),
             [L.mark('Chrome, Edge or Brave work in any mode. In Firefox, if “cannot decode H.264” shows up, pick the <b>WebSocket</b> mode in the '
                     'side menu (<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>).'),
              L.mark('Gamepad: a plugged-in pad does not work in the browser yet. <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>G</kbd> shows one on '
                     'screen, still being tested.')]],
            [L.mark("Your desktop"),
             [L.mark('It is yours: its own network, internet only; it cannot see your home network or other desktops, except the game port for '
                     'playing together.'),
              L.mark("Your folder is not looked at or copied without your word."),
              L.mark("No sudo: install into your folder with AppImage, proot-apps or <code>pip --user</code>.")]],
        ]},
    "moonlight": {
        "flow": [L.mark("Switch on here"),
                 "Moonlight → Desktop",
                 L.mark("Play"),
                 L.mark("Quit with <kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Q</kbd>"),
                 L.mark("Switch off here")],
        "sections": [
            [L.mark("The first time"),
             [L.mark("Install Moonlight (moonlight-stream.org) and add the host <b>{ml}</b>, with the port."),
              L.mark("With the desktop on, Moonlight shows a 4-digit PIN that lasts under a minute."),
              L.mark("Send it right away to the admin or your bot: <code>desktop pin NNNN</code>."),
              L.mark("In Settings: resolution 1080p, and turn off “Optimize mouse for remote desktop”.")]],
            [L.mark("Every time"),
             [L.mark("First <b>Switch on</b> on this page."),
              L.mark("In Moonlight: the host → <b>Desktop</b>. The screen adjusts to your device's size."),
              L.mark("Where Steam is installed you also get <b>Steam Big Picture</b> and each installed game, with its cover."),
              L.mark("When done, quit Moonlight and <b>Switch the desktop off</b> here: closing Moonlight does not switch it off.")]],
            [L.mark("Shortcuts"),
             [L.mark("<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Q</kbd> quit Moonlight."),
              L.mark("<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Z</kbd> release or capture the mouse."),
              L.mark('<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd> fullscreen or window · '
                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>S</kbd> statistics.')]],
            [L.mark("Copy and paste"),
             [L.mark('To paste text from your computer: copy it and, in Moonlight, press '
                     '<kbd>Ctrl</kbd>+<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>V</kbd>: it is typed into the desktop.'),
              L.mark("The other way, from the desktop to your computer, Moonlight cannot: use the browser for that.")]],
            [L.mark("Your devices"),
             [L.mark("<code>desktop devices</code> asks your bot for the list of paired devices."),
              L.mark("<code>desktop revoke NAME</code> removes one; it must pair again. Both need the desktop open.")]],
            [L.mark("Not yet"),
             [L.mark("Gamepads do not pass through Moonlight.")]],
        ]},
    "games": [L.mark("Games and desktop"),
        [L.mark("Menu → Games: Steam, Heroic (Epic) and the Quake III demo.|Menu → Games: the Quake III demo."),
         L.mark('The first time, Steam installs into your folder (a few minutes). You sign in with your own Steam or Epic account.|The Quake III '
                'demo fills the window, or runs in a 1280×720 window.'),
         L.mark('Each installed game gets a desktop icon within a minute; uninstall it and the icon goes.|Quake and Force-close game have desktop '
                'icons.'),
         L.mark("Pick the look on this page: <b>XFCE modern</b> (dark, new icons, soft background) or <b>XFCE classic</b> (the usual, light)."),
         L.mark("With the desktop open, the change applies in seconds, no restart. KDE Plasma is coming soon."),
         L.mark("On the top bar: <b>Machine</b> (the whole machine), <b>Mine</b> (your desktop against its CPU cap) and <b>GPU</b>."),
         L.mark("When several people share the machine, a desktop with an open game gets a bigger share of the CPU."),
         L.mark("Playing together in Quake: Multiplayer → Local → Refresh, then pick the shared server or someone's game."),
         L.mark("Coming soon: the <b>co-op of the week</b>, one game for everybody; each plays with their own account and bought copy."),
         L.mark('A game hung: Menu → Games → <b>Force-close game</b>. It closes Windows games (Proton) and Quake; Steam stays open.|A game hung: '
                'Menu → Games → <b>Force-close game</b> closes Quake; the desktop stays.'),
         L.mark('Force-close game does not close native Linux games: quit from its window or tell the admin.|If Quake still does not respond, tell '
                'the admin.')]],
    "trouble": [L.mark("If something fails"),
        [L.mark("“Too many attempts”: wait a few minutes and try again."),
         L.mark("“Taking longer than usual”: it is still switching on; give it a bit more."),
         L.mark("It does not let you in: reload in a minute. <b>Enter the desktop</b> only works while the desktop is open."),
         L.mark("The mouse escapes in a game: <kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>X</kbd>, and use Chrome, Edge or Brave."),
         L.mark("Your login here lasts 12 hours; after that, log in again."),
         L.mark("If it still fails, tell the admin what the page said.")]],
}
TABS = {"web": L.mark("Browser"), "moonlight": "Moonlight"}


# A search box for ProtonDB (how well a Windows game runs on Linux): it opens ProtonDB's own search in a new tab, nothing is fetched by the door.
PROTON = {"title": L.mark("Does it run on Linux?"),
          "text": L.mark("Before buying or installing, look the game up on ProtonDB: Platinum and Gold run well; Silver with small issues; Bronze and Borked, better not."),
          "name": L.mark("Game name"), "button": L.mark("Search ProtonDB")}


def proton_html(lang):
    t = {k: L.tr(v, lang) for k, v in PROTON.items()}
    name = html.escape(t["name"])
    return (f"<div class=proton><h2>{t['title']}</h2><p>{t['text']}</p><form class=pdb method=get action='https://www.protondb.com/search' target=_blank rel='noopener noreferrer'>"
            f"<input name=q placeholder='{name}' required maxlength=80 aria-label='{name}'><button>{t['button']}</button></form></div>")


TOP = L.mark("↑ Top")

# The gift card: a white card with mountains (the door's amber node as their sun) and a one-time QR; with it a phone enters and the desktop
# switches on. On only where door.json has "one_time": true. The QR is drawn here (vendored qrcodegen.py, MIT): nothing is sent to an
# outside QR service, which would see the token.
CARD = {"phone": L.mark("Open on your phone"), "title": L.mark("Your desktop"),
        "scan": L.mark("Scan it with your phone: you are in and it switches on."),
        "once": L.mark("Works once and expires in 5 minutes. For another, reload this page."), "go": L.mark("Enter and switch on"),
        "here": L.mark("This link takes you into your desktop and switches it on."),
        "gone": L.mark("This link was already used or has expired. Ask for a new one from your session or your bot.")}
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
    for d in (HERE, "/usr/local/share/bridgeai-door"):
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

# The design mark on every page: which version of the design guide (kept outside this repository) the pages were reviewed against. The same
# tag is in nginx-door.conf and maintenance/index.html. Change it only when the design is reviewed again.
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
    g, p = GUIDE, person or {}
    way = way if way in guide_ways(p) else "web"
    ml = html.escape(str(p.get("moonlight") or ""))

    def line(source):
        text = L.tr(source, lang, ml=ml)
        if "|" in source:
            if text.count("|") != 1:         # a translation that lost the separator: the English line
                text = source
            text = text.split("|")[1 if p.get("games") == "quake" else 0]
        return text.removeprefix("ml:")

    # "ml:" lines point at the Moonlight tab: only for a person who has that guide (the same test as guide_ways).
    shown = lambda lines: [ln for ln in lines if not ln.startswith("ml:") or "moonlight" in guide_ways(p)]
    sec = lambda title, lines: f"<section><h2>{L.tr(title, lang)}</h2><ul>" + "".join(f"<li>{line(ln)}</li>" for ln in shown(lines)) + "</ul>"
    first, *rest = g[way]["sections"]
    out = proton_html(lang) if p.get("games") and p.get("games") != "quake" else ""      # the game lookup on top: it is what people come back for
    out += "<ol class=flow>" + "".join(f"<li>{L.tr(s, lang)}</li>" for s in g[way]["flow"]) + "</ol>"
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
            al = self.headers.get("Accept-Language", "")
            return choose_lang(door.conf, (p or {}).get("lang"), re.split(r"[,;]", al)[0], *re.split(r"[,;]", al[:5]))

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
            self.send(code, PAGE.format(lang=lang, title=L.tr(T["title"], lang), body=body, extra=SHOW_CSS + SHARED_CSS + css, head=head or DESIGN_MARK,
                                        peaks=PEAKS if peaks else "").encode(), headers=headers)

        def redirect(self, to, headers=()):
            self.send(303, b"", headers=(("Location", to),) + tuple(headers))

        def form(self):
            n = min(int(self.headers.get("Content-Length", "0") or 0), 4096)
            raw = self.rfile.read(n).decode("utf-8", "replace")
            return {k: urllib.request.unquote(v.replace("+", " ")) for k, v in (x.split("=", 1) for x in raw.split("&") if "=" in x)}

        def login_page(self, lang, msg=""):
            t = {k: L.tr(v, lang) for k, v in T.items() if k in ("title", "user", "pass", "login")}
            self.page(lang, f"<h1 class=mark>{t['title']}</h1>"
                            f"{f'<p class=err role=alert>{msg}</p>' if msg else ''}<form method=post action=/_door/login>"
                            f"<label>{t['user']}<input name=u autocomplete=username required maxlength=12 autocapitalize=none spellcheck=false></label>"
                            f"<label>{t['pass']}<input name=p type=password autocomplete=current-password required maxlength=200></label>"
                            f"<button>{t['login']}</button></form>", 200 if not msg else 401)

        def showroom(self, who, lang, csrf, act, facts=""):
            """The desktops as a picker: a big screen with the chosen one, small previews to pick from, one button for the chosen one.
            act: "start" (Switch on with it) or "change" (the place is open: the look changes live)."""
            cur = door.desktop(who)
            src = lambda d: f"/_door/desktops/{d['img']}"
            # the button first (straight to the point, and no scrolling on a phone), then the picks; the big preview sits beside them on a
            # wide screen and is left out on a phone (the picks already show each desktop)
            out = f"<section class=show><form method=post action=/_door/start><input type=hidden name=c value='{csrf}'>"
            soon = L.tr(SHOW["soon"], lang)
            for d in DESKTOPS:
                name, desc = L.tr(d["name"], lang), L.tr(d["desc"], lang)
                label = L.tr(SHOW["on" if act == "start" else "change"], lang, n=name)
                out += (f"<button class=go data-d={d['id']}>{label}</button>" if d["ready"] else f"<button class=go data-d={d['id']} disabled>{soon}</button>")
                out += f"<p class=say data-d={d['id']}>{desc}</p>"
            out += facts + f"<fieldset class=picks><legend>{L.tr(SHOW['pick'], lang)}</legend>"
            for d in DESKTOPS:
                name = L.tr(d["name"], lang)
                out += (f"<input type=radio name=d id=d-{d['id']} value={d['id']}{' checked' if d['id'] == cur else ''}>"
                        f"<label for=d-{d['id']} class='pick{'' if d['ready'] else ' soon'}'><img src='{src(d)}' alt=''><b>{name}</b>"
                        f"<small>{'' if d['ready'] else soon}</small></label>")
            out += "</fieldset></form><div class=screen>" + "".join(f"<img data-d={d['id']} src='{src(d)}' alt=''>" for d in DESKTOPS) + "</div>"
            return out + "</section>"

        def state_page(self, s, want=""):
            who = s["person"]
            lang = want if want in offered(door.conf) else self.lang(who)
            games = door.games.refresh() if door.shows_games(who) else None     # asked while the gate answers below
            st = door.state(who)
            t = {k: L.tr(T[k], lang) for k in ("guide", "logout", "enter", "keep", "close", "maint_more")}
            c = html.escape(s["csrf"])
            btn = lambda act, label, cls="": f"<form method=post action=/_door/{act}><input type=hidden name=c value='{c}'><button class='{cls}'>{label}</button></form>"
            node = {"open": "s-open", "starting": "s-starting", "error": "s-error"}.get(st["state"], "s-off")
            card = f"<a class=pill href=/_door/card>{L.tr(CARD['phone'], lang)}</a>" if door.conf.get("one_time") else ""
            langs = self.lang_links("/_door/?l=", lang)
            body = (f"<div class=panel id=top><header class=bar><h1>{html.escape(who)}</h1><nav class=links>{card}<a class=pill href='/_door/guide?l={lang}'>{t['guide']}</a>"
                    f"{langs}" + btn("logout", t["logout"], "out") + "</nav></header>"
                    f"<p class='st state {node}' role=status>{maint_text(lang, st) if st['state'] == 'maintenance' else self.state_word(st['state'], lang)}</p>")
            if st["state"] == "open":
                body += f"<p>{L.tr(T['closes'], lang, m=st.get('closes_in_min', '?'))}</p>"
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
                e = door.eta(who)
                if e:
                    body += f"<p>{L.tr(LOAD['eta'], lang, s=e[0]) if e[0] > 0 else L.tr(LOAD['late'], lang)}</p>"
                body += "<script>setTimeout(()=>location.reload(),5000)</script>"
            diag = bool((door.person(who) or {}).get("diag"))
            if diag and st.get("prep"):
                pr = st["prep"]
                prep = L.tr(LOAD["prep"], lang, g=pr.get("name") or pr.get("appid"), p=pr.get("pct") if pr.get("pct") is not None else "?")
                body += f"<p class=st>{html.escape(prep)}</p>"
            if diag and door.timings:
                took = ", ".join(f"{k} {v} s" for k, v in door.timings[-5:])
                body += f"<p class=st>{html.escape(L.tr(LOAD['took'], lang, t=took))}</p>"
            if games is not None:
                body += games_html(lang, door.games.status(games))
            body += load_html(lang, st.get("host"), st["state"])
            long_page = st["state"] in ("open", "off", "asleep", "error")          # the showroom makes it more than a screen on a phone
            body += f"<div class=foot><a class=btnlike href='/_door/guide?l={lang}'>{t['guide']}</a>" + btn("logout", t["logout"], "sec") + "</div>"   # Log out at the end too
            body += (f"<a class=totop href=#top>{L.tr(TOP, lang)}</a>" if long_page else "") + "</div>"
            self.page(lang, body)

        def state_word(self, state, lang):
            return L.tr(T[state if state in T else "error"], lang)

        def lang_links(self, href, current):
            """A link per other language the door can show, under its own name."""
            return "".join(f"<a href='{href}{code}' lang={code}>{html.escape(L.available()[code].get('name') or code)}</a>"
                           for code in offered(door.conf) if code != current)

        def base_url(self):
            return (door.conf.get("public_url") or "https://" + (self.headers.get("Host") or "localhost")).rstrip("/")

        def card_page(self, s):
            who = s["person"]
            lang = self.lang(who)
            c = {k: L.tr(v, lang) for k, v in CARD.items()}
            url = f"{self.base_url()}/_door/t/{door.tickets.mint(who, door.now())}"
            back = f"<a class=pill href=/_door/>← {L.tr(T['title'], lang)}</a>"
            self.page(lang, f"<div class=gift><header class=bar><span></span><nav class=links>{back}</nav></header><div class=card>{qr_svg(url)}"
                            f"<div><h1>{c['title']}</h1><p>{c['scan']}</p><p class=small>{c['once']}</p></div>{PEAKS}</div></div>",
                      headers=(("Cache-Control", "no-store"),), css=CARD_CSS, peaks=False)

        def ticket_page(self, tok, lang, ok, code=200, headers=()):
            c = {k: L.tr(v, lang) for k, v in CARD.items()}
            inner = (f"<h1>{c['title']}</h1><p>{c['here']}</p><form method=post action=/_door/t/{tok}><button>{c['go']}</button></form>" if ok
                     else f"<h1>{c['title']}</h1><p>{c['gone']}</p>")
            self.page(lang, f"<div class=gift><div class=card style='grid-template-columns:1fr'><div>{inner}</div>{PEAKS}</div></div>", code,
                      headers=(("Cache-Control", "no-store"), ("Referrer-Policy", "no-referrer")) + tuple(headers), css=CARD_CSS, peaks=False)

        def guide_page(self, s, want, way):
            who = s["person"]
            p, lang = door.person(who), want if want in offered(door.conf) else self.lang(who)
            ways = guide_ways(p)
            way = way if way in ways else "web"
            tabs = "".join(f"<a class='{'on' if w == way else ''}' href='/_door/guide?s={w}&l={lang}'"
                           f"{' aria-current=page' if w == way else ''}>{L.tr(TABS[w], lang)}</a>" for w in ways)
            langs = self.lang_links(f"/_door/guide?s={way}&l=", lang)
            back = f"<a class=pill href='/_door/?l={lang}'>← {L.tr(T['title'], lang)}</a>"
            out = (f"<form method=post action=/_door/logout><input type=hidden name=c value='{html.escape(s['csrf'])}'>"
                   f"<button class='out'>{L.tr(T['logout'], lang)}</button></form>")
            self.page(lang, f"<div class=guide id=top><header class=bar><h1>{L.tr(T['guide'], lang)}: {html.escape(who)}</h1><nav class=links>{back}{langs}{out}</nav></header>"
                      + (f"<nav class=tabs>{tabs}</nav>" if len(ways) > 1 else "") + guide_html(lang, p, way)
                      + f"<a class=totop href=#top>{L.tr(TOP, lang)}</a></div>", head=DESIGN_MARK, css=GUIDE_CSS)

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
                m = re.search(r"(?:^|&)l=([A-Za-z0-9-]{2,12})(?:&|$)", q)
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
                m, w = re.search(r"(?:^|&)l=([A-Za-z0-9-]{2,12})(?:&|$)", q), re.search(r"(?:^|&)s=([a-z]{3,9})(?:&|$)", q)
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
                    return self.login_page(lang, L.tr(T["slow"], lang))
                stored = read_secret(door.conf, user, "pass") if door.person(user) else ""
                ok = check_password(f.get("p", ""), stored or hash_password("x", b"0" * 16))     # same work whether the name exists or not
                if not (ok and stored):
                    door.limits.fail(ip, user, door.now())
                    return self.login_page(lang, L.tr(T["bad"], lang))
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


# The two pages nginx serves by itself (the welcome without a session, inside nginx-door.conf; maintenance/index.html) are written in English in
# the repository. `door.py localize FILE` rewrites them in the installation's languages: the first one as the page, the others under it.
STATIC = {"welcome": {"title": L.mark("Welcome")},
          "maintenance": {"title": L.mark("Maintenance"),
                          "text": L.mark("The desktops are moving to a new disk. Back in a few minutes; your files are safe."),
                          "also": L.mark("Maintenance: the desktops are moving to a new disk. Back in a few minutes; your files are safe.")}}
STATIC_PAGE = re.compile(r'<!doctype html><html lang="[^"]*">[^\n]*?<meta name="door-page" content="(welcome|maintenance)">[^\n]*?</html>')


def localize(text, conf):
    """`text` with every static page in it (one line each, told apart by its door-page mark) in the installation's languages."""
    first = choose_lang(conf)
    others = [c for c in offered(conf) if c != first]

    def page(m):
        texts = STATIC[m.group(1)]

        def say(key, code):      # safe inside HTML and inside the single-quoted nginx string
            return html.escape(L.tr(texts[key], code)).replace("\n", " ").replace("$", "&#36;").replace("\\", "&#92;")

        if m.group(1) == "maintenance":
            body = f"<p>{say('text', first)}</p>" + "".join(f'<p class="o" lang="{c}">{say("also", c)}</p>' for c in others)
        else:
            body = "".join(f'<p lang="{c}">{say("title", c)}</p>' for c in others)
        out = m.group(0)
        for pattern, new in ((r'(?<=<html lang=")[^"]*', first), (r"(?<=<title>).*?(?=</title>)", say("title", first)),
                             (r"(?<=<h1>).*?(?=</h1>)", say("title", first)), (r"(?<=</h1>).*?(?=<svg )", body)):
            out = re.sub(pattern, lambda _, new=new: new, out, count=1)
        return out

    return STATIC_PAGE.sub(page, text)


def check(conf):
    problems = []
    if not conf.get("gate"):
        problems.append("no gate URL")
    if with_texts() == ["en"]:
        problems.append("no language packs found (aibridge_lang.py and locales/ beside the door): every page is in English")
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
    if not a or a[0] not in ("serve", "passwd", "check", "localize"):
        sys.exit(__doc__)
    if a[0] == "localize":
        if len(a) != 2:
            sys.exit(__doc__)
        try:
            conf = load_conf()
        except OSError:                  # no door.json here: every pack, English first
            conf = {}
        with open(a[1], encoding="utf-8") as f:
            sys.stdout.buffer.write(localize(f.read(), conf).encode("utf-8"))
        return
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
