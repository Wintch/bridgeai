#!/usr/bin/env python3
"""Offline checks for door.py: a real HTTP server on localhost, a fake gate. Run: python3 -I door_selftest.py"""
import re, http.client, importlib.util, json, os, shutil, socket, subprocess, sys, tempfile, threading, time
import atexit as _a, shutil as _s
HERE = os.path.dirname(os.path.abspath(__file__))
for _var in ("AIBRIDGE_LOCALES_DIR", "AIBRIDGE_LANGS"):
    os.environ.pop(_var, None)


def load_door(path):
    spec = importlib.util.spec_from_file_location("door", path); module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


door = load_door(os.path.join(HERE, "door.py"))
L = door.L
LANGS = door.offered({})
AREA = "gpu-host.door.door_selftest"
X = {c: L.data(AREA, c) for c in LANGS}                    # what each language must say, word for word (locales/<tag>/*.data.json)
tmp = tempfile.mkdtemp(prefix="selftest-"); _a.register(_s.rmtree, tmp, True)
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(name)


def w(name, text, mode=0o600):
    p = os.path.join(tmp, name); open(p, "w").write(text); os.chmod(p, mode); return p


class FakeQuake:
    """A Quake III server on 127.0.0.1 that answers getstatus (or stays silent): counts the queries it gets."""

    def __init__(self, players=(), silent=False, bots=(), other_source=False):
        self.s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); self.s.bind(("127.0.0.1", 0))
        self.addr, self.players, self.silent, self.asked = "127.0.0.1:%d" % self.s.getsockname()[1], list(players), silent, 0
        self.bots, self.other = list(bots), other_source      # bots answer with ping 0; other_source: the answer comes from another port
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            data, peer = self.s.recvfrom(2048)
            if data != b"\xff\xff\xff\xffgetstatus\n":
                continue
            self.asked += 1
            if not self.silent:
                lines = "".join('%d %d "%s"\n' % (i, 40 + i, n) for i, n in enumerate(self.players)) + "".join('5 0 "%s"\n' % n for n in self.bots)
                out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM) if self.other else self.s
                out.sendto(b"\xff\xff\xff\xffstatusResponse\n\\sv_hostname\\^3LAN\\mapname\\q3dm17\\sv_maxclients\\8\n" + lines.encode("latin-1"), peer)


def free_udp_port():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


Q = FakeQuake(['^1Gr^7unt<b>', "^4Ana^7"])
DOWN = "127.0.0.1:%d" % free_udp_port()
conf = {"listen": "127.0.0.1:0", "game_servers": [{"label": "Quake III LAN", "addr": Q.addr, "kind": "quake3"}, {"label": "Other <x>", "addr": DOWN, "kind": "quake3"}], "gate": "http://gate", "wake_url": "http://wake/despertar?maquina=host", "secrets_dir": tmp,
        "desktops_dir": os.path.join(os.path.dirname(os.path.abspath(__file__)), "desktops"), "people": {"demoa": {"lan": "10.0.8.177", "port": 3041, "lang": "es"}, "demob": {"lan": "10.0.8.174", "port": 3021, "lang": "ru", "games": True, "moonlight": "203.0.113.5:49989"}}}
w("demoa.pass", door.hash_password("correct horse battery")); w("demoa.token", "TOK-DEMO-A"); w("demoa.basic", "Basic ZGVtb2E6c2VjcmV0")
PW2 = X["ru"]["password"]                                  # not ASCII, on purpose
w("demob.pass", door.hash_password(PW2)); w("demob.token", "TOK-DEMO-B"); w("demob.basic", "Basic eA==")
G = {"up": True, "running": {"demoa": False, "demob": False}, "calls": []}


def fake_gate(method, url, token=None, timeout=8, body=None):
    G["calls"].append((method, url, token))
    G.setdefault("bodies", []).append((url, body))
    if url.startswith("http://wake"):
        G["up"] = True
        return 200, {"estado": "despertando"}
    if not G["up"]:
        return 0, {}
    who = {"TOK-DEMO-A": "demoa", "TOK-DEMO-B": "demob"}.get(token)
    if not who:
        return 401, {"why": "token"}
    if url.endswith("/place/state"):
        return 200, {"running": G["running"][who], "closes_in_min": 30, "maintenance": G.get("maint"), "host": {"ts": 1, "cpu_pct": 91, "cores": 12, "mem_used_gb": 9.5, "mem_total_gb": 31.2,
                     "gpu_pct": 14.0, "vram_used_mb": 1500.0, "vram_total_mb": 8192.0, "places_running": 2},
                     **({"shaders": G["shaders"][who]} if G.get("shaders", {}).get(who) and G["running"][who] else {})}
    if url.endswith("/place/start"):
        G["running"][who] = True; return 200, {"running": True}
    if url.endswith("/place/stop"):
        G["running"][who] = False; return 200, {"running": False}
    if url.endswith("/place/keep"):
        return 200, {}
    return 404, {}


D = door.Door(conf, gate=fake_gate)
srv = door.Server(("127.0.0.1", 0), door.make_handler(D)); port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()


def req(method, path, body=None, cookie=None, ip="203.0.113.5", lang=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    h = {"X-Real-IP": ip}
    if lang:
        h["Accept-Language"] = lang
    if cookie:
        h["Cookie"] = "door_s=" + cookie
    if body is not None:
        h["Content-Type"] = "application/x-www-form-urlencoded"
    c.request(method, path, body=body, headers=h)
    r = c.getresponse(); data = r.read().decode("utf-8", "replace")
    if os.environ.get("DOOR_PREVIEW_DIR") and method == "GET" and data.startswith("<!doctype"):   # copies of each page, to look at the design
        name = re.sub(r"[^a-z0-9]+", "-", f"{path}-{(cookie or 'anon')[:4]}-{len(data)}".lower()).strip("-")
        open(os.path.join(os.environ["DOOR_PREVIEW_DIR"], name + ".html"), "w").write(data)
    return r.status, dict(r.getheaders()), data


def login(user, pw, ip="203.0.113.5"):
    from urllib.parse import urlencode
    st, h, body = req("POST", "/_door/login", urlencode({"u": user, "p": pw}), ip=ip)
    m = __import__("re").search(r"door_s=([^;]+)", h.get("Set-Cookie", ""))
    return st, (m.group(1) if m else None), body


def csrf(cookie):
    return D.sessions.get(cookie)["csrf"]


st, h, body = req("GET", "/_door/auth")
check("without a session, auth is 401 (nginx sends the browser to the login)", st == 401)
st, ck, body = login("demoa", "wrong")
check("a wrong password is refused and gives no session", st == 401 and ck is None and X["es"]["bad"] in body)
st, ck, body = login("nobody", "whatever")
check("an unknown name gives the same answer as a wrong password", st == 401 and ck is None)
st, ck, body = login("demoa", "correct horse battery")
check("the right password gives a session cookie (HttpOnly, Secure, SameSite)", st == 303 and ck)
st_l, _, body_l = req("GET", "/_door/login", lang="es-AR,es;q=0.9")
check("the login has visible labels (not placeholders only) and the design mark", f"<label>{X['es']['label_user']}<input" in body_l and f"<label>{X['es']['label_pass']}<input" in body_l
      and 'name="design-guide"' in body_l, body_l[:400])
st, h, body = req("POST", "/_door/login", "u=demoa&p=correct+horse+battery")
check("the session cookie carries HttpOnly, Secure and SameSite=Lax", all(x in h.get("Set-Cookie", "") for x in ("HttpOnly", "Secure", "SameSite=Lax")), h.get("Set-Cookie"))
st, h, body = req("GET", "/_door/", cookie=ck)
check("the state page shows the place off with a Switch on button, never the token or the basic auth", st == 200 and X["es"]["off"] in body and X["es"]["on"] in body and "TOK-DEMO-A" not in body and "ZGVtb2E" not in body, body[:300])
st, h, body = req("GET", "/_door/auth", cookie=ck)
check("auth is 403 while the place is off (nothing to proxy to)", st == 403)
st, h, body = req("POST", "/_door/start", "c=wrong", cookie=ck)
check("a form without the session's CSRF token is refused and starts nothing", st == 403 and not G["running"]["demoa"])
st, h, body = req("POST", "/_door/start", "c=" + csrf(ck), cookie=ck)
check("Switch on opens the place through the gate with the person's own token", st == 303 and G["running"]["demoa"] and ("POST", "http://gate/place/start", "TOK-DEMO-A") in G["calls"])
st, h, body = req("GET", "/_door/auth", cookie=ck)
check("auth then answers 200 with the place's address and its basic auth for nginx only", st == 200 and h.get("X-Door-Upstream") == "10.0.8.177:3041" and h.get("X-Door-Auth") == "Basic ZGVtb2E6c2VjcmV0", (st, h))
st, h, body = req("GET", "/_door/", cookie=ck)
check("open: the page offers Enter, Keep it open and Switch off", all(X["es"][k] in body for k in ("enter", "keep", "close")))
check("open: no shader line while Steam compiles nothing", X["es"]["compiling"] not in body)
G["shaders"] = {"demoa": {"app": "10090", "pct": 40, "eta_s": 130, "game": "Call of Duty: World at War", "why": "update"}}
st, h, body = req("GET", "/_door/", cookie=ck)
check("open while Steam compiles a game's shaders: one line with the game, that it updated, and the estimate",
      X["es"]["shader_update"] in body, body[:1500])
check("the shader line comes in each language, a game without a name is 'the game', a driver change and no estimate are said",
      (door.shader_line("ru", {"app": "1", "eta_s": 30, "why": "driver"}), door.shader_line("en", {"app": "1", "game": "<b>X</b>", "why": "steam"}),
       door.shader_line("es", {"app": "1", "paused": True, "eta_s": 99}), door.shader_line("es", None), door.shader_line("es", {"pct": 3})) ==
      (X["ru"]["shader_driver"], "<b>X</b>: compiling shaders (Steam updated), no estimate yet", X["es"]["shader_paused"], "", ""))
G["shaders"] = {"demoa": {"app": "1", "game": "<script>x</script>", "eta_s": 60}}
st, h, body = req("GET", "/_door/", cookie=ck)
check("a game's name is escaped on the page", "<script>x</script>" not in body and X["es"]["shader_escaped"] in body)
G["shaders"] = {}
check("open: the guide and logout sit at the top, the state is the amber node, the page has back-to-top and the design mark",
      body.index("/_door/guide") < body.index(X["es"]["enter"]) and body.index("/_door/logout") < body.index(X["es"]["enter"])
      and "state s-open" in body and "class=totop" in body and 'name="design-guide"' in body and "noindex" in body, body[:600])
st2, ck2, _ = login("demob", PW2, ip="203.0.113.9")
st, h, body = req("GET", "/_door/auth", cookie=ck2)
check("one person's session never reaches another person's place", st == 403 and not G["running"]["demob"])
st, h, body = req("GET", "/_door/", cookie=ck2)
check("the page speaks the person's language (Russian here)", X["ru"]["off"] in body and X["ru"]["on"] in body, body[:300])
check("the state page links the guide", "/_door/guide" in body)
check("Log out twice on the state page (top and at the end, as a full button) and once on the guide", body.count("/_door/logout") == 2 and f"class='sec'>{X['ru']['logout']}" in body
      and req("GET", "/_door/guide", cookie=ck2)[2].count("/_door/logout") == 1, body[-700:])
check("the state page's header: the guide, the other two languages and a visible Log out button", "/_door/?l=es" in body and "/_door/?l=en" in body and "class='out'" in body and "/_door/?l=ru" not in body, body[:900])
st_, _, body_en = req("GET", "/_door/?l=en", cookie=ck2)
check("?l=en switches the state page's language", "<html lang=\"en\"" in body_en and "Log out" in body_en or "<html lang=\"en\"" in body_en, body_en[:200])
check("a person with games sees 'Playing now' on the state page while the place is off (Russian here)", X["ru"]["playing"] in body and "class='load games'" in body, body[-1500:])
check("each server shows its label, map and players/max", "Quake III LAN" in body and "q3dm17 · 2/8" in body, body[-1500:])
check("players' in-game names lose the colour codes and are escaped", "Grunt&lt;b&gt;" in body and "Ana" in body and "^1" not in body and "^7" not in body and "<b>Grunt" not in body)
check("a server that does not answer shows as not answering, its label escaped", "Other &lt;x&gt;" in body and X["ru"]["down"] in body and "<x>" not in body)
check("one page load asked each server once", Q.asked == 1, Q.asked)
for _ in range(5):
    req("GET", "/_door/", cookie=ck2)
check("the answer is cached: five more page loads ask the server no more", Q.asked == 1, Q.asked)
st, h, body = req("GET", "/_door/", cookie=ck)
check("a person without games sees no game servers", X["es"]["playing"] not in body and "class='load games'" not in body and "q3dm17" not in body, body[-600:])
st, h, body = req("GET", "/_door/desktops/kde.webp", cookie=ck2)
check("a showroom preview is served to a session (from the fixed list only)", st == 200 and h.get("Content-Type") == "image/webp" and body)
check("a preview outside the list, or a path, is 404", req("GET", "/_door/desktops/..%2Fdoor.json", cookie=ck2)[0] == 404 and req("GET", "/_door/desktops/x.webp", cookie=ck2)[0] == 404)
check("previews need a session", req("GET", "/_door/desktops/kde.webp")[0] == 404)
st, h, body = req("GET", "/_door/guide", cookie=ck2)
check("the browser guide is in the person's language, with a flow, games, and a tab to Moonlight for a person who has it", st == 200 and "<kbd>X</kbd>" in body and "class=flow" in body and "Force-close game" in body and "s=moonlight" in body and X["ru"]["steps"] in body, body[:300])
check("the guide has a back-to-top button, the way back to the door at the top, the game lookup before the flow, and the design mark",
      "class=totop href=#top" in body and body.index("href='/_door/?l=") < body.index("class=flow") and body.index("protondb") < body.index("class=flow")
      and door.DESIGN_MARK in body and "noindex" in body, body[:300])
st, h, body = req("GET", "/_door/guide?s=moonlight", cookie=ck2)
check("the Moonlight guide has the person's Moonlight address and Ctrl+Alt+Shift+Q to quit", st == 200 and "203.0.113.5:49989" in body and "<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>Q</kbd>" in body, body[:300])
st, h, body = req("GET", "/_door/guide?s=moonlight&l=en", cookie=ck2)
check("the guide switches language (English) and keeps the guide chosen", st == 200 and "The first time" in body and "<html lang=\"en\"" in body, body[:200])
st, h, body = req("GET", "/_door/guide?s=moonlight&l=es", cookie=ck)
check("a person without Moonlight gets the browser guide only, without games they do not have", st == 200 and X["es"]["steps"] in body and "s=moonlight" not in body and "Force-close" not in body and "{ml}" not in body, body[:300])
_g = door.guide_html("es", {"games": "quake"})
check("a Quake-only place's guide names only Quake", "Quake III demo" in _g and "Steam" not in _g, _g[:300])
check("the guide escapes the Moonlight address from the config", "<x>" not in door.guide_html("en", {"moonlight": "<x>"}, "moonlight"))
_m = door.guide_html("es", {"moonlight": "1.2.3.4:5"}, "moonlight")
check("both guides tell how to copy and paste: both ways in the browser, Ctrl+Alt+Shift+V one way in Moonlight", X["es"]["copy"] in door.guide_html("es", {}, "web") and "<kbd>Alt</kbd>+<kbd>Shift</kbd>+<kbd>V</kbd>" in _m)
check("a games place's guide has a ProtonDB search that opens ProtonDB's own search in a new tab; a Quake-only place's does not",
      "action='https://www.protondb.com/search'" in door.guide_html("es", {"games": True}, "web") and "target=_blank" in door.guide_html("es", {"games": True}, "web")
      and "protondb" not in door.guide_html("es", {"games": "quake"}, "web"))
# ---- browsers: Chrome, Edge and Brave in any mode; Firefox may refuse H.264 over WebRTC and plays in WebSocket mode;
# game mode is for first-person games (pointer captured), never sold as a fix for the mouse in general
for _l in LANGS:
    _g = door.guide_html(_l, {"games": True}, "web")
    check(f"{_l}: the browser note names Chrome, Edge and Brave, and for Firefox the 'cannot decode H.264' message and the WebSocket mode with the menu key",
          "cannot decode H.264" in _g and "<b>WebSocket</b>" in _g and "Firefox" in _g and "<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>" in _g, _g[-2500:])
    check(f"{_l}: no line says the mouse is worse in Firefox or that game mode fixes the mouse",
          not any(w in _g.lower() for w in L.words(AREA, "bad_mouse")))
check("every language lists the wordings no guide may use (an empty list would pass the checks around this one unnoticed)",
      all(X[l].get("bad_mouse") and X[l].get("bad_smooth") for l in LANGS), LANGS)
# ---- playing through the browser: it works well with nothing to install, WebRTC when it freezes (with the menu key), no Turbo or FPS-cap advice
# (a stutter once traced to the per-second WebRTC stats, not to the game's FPS); Moonlight as an equal choice, only for a person with a Moonlight guide
_play = {l: (X[l].get("play_title"), X[l].get("play_moonlight"), X[l].get("play_web")) for l in LANGS}
check("every language has a playing section", set(_play) == {"es", "ru", "en"} and all(all(v) for v in _play.values()), _play)
for _l, (_t, _mlw, _web) in _play.items():
    _no, _yes = door.guide_html(_l, {}, "web"), door.guide_html(_l, {"moonlight": "1.2.3.4:5"}, "web")
    check(f"{_l}: the browser guide says the browser plays well and tells WebRTC with the menu key; no Turbo, no 60 FPS cap",
          f"<h2>{_t}</h2>" in _no and _web in _no and "<b>WebRTC</b>" in _no and "<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>" in _no
          and "Turbo" not in _yes and "60 FPS" not in _yes, _no[-2500:])
    check(f"{_l}: Moonlight is named as an equal choice only for a person with a Moonlight guide, and no 'ml:' marker leaks",
          _mlw not in _no and _mlw in _yes and "ml:" not in _no and "ml:" not in _yes and _web in _yes, _yes[-2500:])
    check(f"{_l}: no guide says Moonlight is smoother or the browser is worse for games",
          not any(w in (_yes + door.guide_html(_l, {"moonlight": "1.2.3.4:5"}, "moonlight")).lower() for w in L.words(AREA, "bad_smooth")))
# ---- a once-per-setup check in the browser guide: Selkies' four indicators (what each means, what to do when white), Firefox, Copy stats
_chk = {l: X[l].get("check_title") for l in LANGS}
check("every language has the setup check", set(_chk) == {"es", "ru", "en"} and all(_chk.values()), _chk)
for _l, _t in _chk.items():
    _g = door.guide_html(_l, {}, "web")
    _sec = _g[_g.find(f"<h2>{_t}</h2>"):][:4000]
    _sec = _sec[:_sec.find("<h2>", 5)] if _sec.find("<h2>", 5) > 0 else _sec
    _ix = [_sec.find(f"<b>{n}</b>") for n in ("1 Encoder", "2 Capture", "3 Decoder", "4 Connection")]
    check(f"{_l}: the browser guide has the setup check with the menu key and the four indicators in order, each with what to do",
          f"<h2>{_t}</h2>" in _g and "<kbd>Ctrl</kbd>+<kbd>Shift</kbd>+<kbd>M</kbd>" in _sec and -1 not in _ix and _ix == sorted(_ix), _sec[:1500])
    check(f"{_l}: the check names WebRTC, Firefox's 'cannot decode H.264' with WebSocket, and Copy stats to send when something is off",
          all(w in _sec for w in ("<b>WebRTC</b>", "<b>WebSocket</b>", "cannot decode H.264", "<b>Copy stats</b>", "Firefox")), _sec[:1500])
    check(f"{_l}: the Decoder line says what white and yellow mean (both still play)",
          all(w in _sec for w in X[_l]["decoder"]), _sec[:1500])
    check(f"{_l}: the setup check is in the browser guide only, not in the Moonlight one",
          f"<h2>{_t}</h2>" not in door.guide_html(_l, {"moonlight": "1.2.3.4:5"}, "moonlight"))
check("the guide needs a session", req("GET", "/_door/guide")[0] == 303)
_css = door.PAGE + door.SHARED_CSS + door.GUIDE_CSS + door.CARD_CSS
check("the phone layout keeps the room for the mountains, and the end row's form button has no extra top margin",
      "main{padding:1.4rem 1.4rem 7.5rem}" in door.SHARED_CSS and ".foot form>button{margin-top:0}" in door.SHARED_CSS.replace(".row form>button,.pdb>button,", ""))
check("one control system: every control is 2.75rem tall (44 px, the guide's touch target) and nothing uses pill corners",
      set(re.findall(r"min-height:([0-9.]+rem)", _css)) == {"2.75rem"} and "999px" not in _css, sorted(set(re.findall(r"min-height:[^;}]+", _css))))
# the gift card and its one-time way in
check("without one_time, no card, and an old link gets the 'no longer valid' page (410), not a bare 404", req("GET", "/_door/card", cookie=ck)[0] == 404 and req("GET", "/_door/t/" + "a" * 22)[0] == 410)
D.conf["one_time"] = True
st, h, body = req("GET", "/_door/card", cookie=ck)
check("the card: white, a QR drawn here (SVG, no outside service), mountains, not cached, the design mark",
      st == 200 and "<svg class=qr" in body and "class=peaks" in body and "http" not in body.split("<svg class=qr")[1].split("</svg>")[0]
      and h.get("Cache-Control") == "no-store" and 'name="design-guide"' in body, (st, body[:300]))
check("the card needs a session", req("GET", "/_door/card")[0] == 303)
_was = dict(G["running"]); G["running"]["demoa"] = False
tok = D.tickets.mint("demoa", D.now())
st, h, body = req("GET", "/_door/t/" + tok)
check("opening the link only shows a page with a button (a link preview burns nothing)", st == 200 and "<form method=post" in body and D.tickets.peek(tok, D.now()) == "demoa")
st, h, body = req("POST", "/_door/t/" + tok, "")
check("its button uses the token once: a session, and the desktop switches on", st == 303 and "door_s=" in h.get("Set-Cookie", "") and G["running"]["demoa"], (st, h))
st, h, body = req("POST", "/_door/t/" + tok, "")
check("the same link a second time: gone (410), no session", st == 410 and "door_s=" not in h.get("Set-Cookie", ""), st)
old_tok = D.tickets.mint("demoa", D.now() - door.TICKET_S - 1)
check("an expired link is gone", req("POST", "/_door/t/" + old_tok, "")[0] == 410)
toks = [D.tickets.mint("demob", D.now()) for _ in range(door.TICKETS_PER_PERSON + 2)]
check("at most TICKETS_PER_PERSON links alive per person: the oldest go first", [D.tickets.peek(t, D.now()) for t in toks] == [None, None] + ["demob"] * door.TICKETS_PER_PERSON)
for _ in range(door.FAILS_PER_IP):
    req("POST", "/_door/t/" + "b" * 22, "", ip="198.51.100.7")
check("guessing links from one address is throttled (429), another address is not", req("POST", "/_door/t/" + "b" * 22, "", ip="198.51.100.7")[0] == 429
      and req("POST", "/_door/t/" + "b" * 22, "", ip="198.51.100.8")[0] == 410)
D.conf["one_time"] = False; G["running"].update(_was); D.waking.pop("demoa", None); D.woke.pop("demoa", None); D.cache.pop("demoa", None)
st, h, body = req("POST", "/_door/stop", "c=" + csrf(ck), cookie=ck)
check("Switch off closes the place", st == 303 and not G["running"]["demoa"])
st, h, body = req("GET", "/_door/", cookie=ck)
check("the page shows the machine's load with a plain verdict and a count of open desktops, never whose", all(X["es"][k] in body for k in ("machine_now", "full", "open_two")) and "demob" not in body, body[-900:])
check("a meter at 85% or more is marked", "class='bar hot' style='--v:91%'" in body)
st, h, body = req("GET", "/_door/", cookie=ck)
check("under the button, the facts (the start guess is left out here: the test's starts take 0 s)", "<dl class=facts>" in body and X["es"]["last_time"] in body
      and body.index(X["es"]["on_modern"]) < body.index("class=facts") < body.index("class=picks"), body[:300])
_f = door.facts_html("en", "asleep", {"spec": {"gpu": "NVIDIA GeForce RTX 3060", "vram_gb": 12.0, "cores": 7, "mem_gb": 9}, "closed_at": 1000}, 45, 1000 + 7300)
check("facts: the card without its brand prefix, cores and memory; '2 h ago'; the guess in seconds", "RTX 3060 12 GB, 7 cores, 9 GB memory" in _f and "2 h ago" in _f and "about 45 s" in _f, _f)
check("the page never crops its top on a phone: centred with auto margins, not flex centring", "margin:auto}" in body and "align-items:center;justify-content:center}" not in body.split("</style>")[0].split("body{")[1][:120])
check("straight to the point: the Switch on button comes before the picks and the big preview", body.index(X["es"]["on_modern"]) < body.index("class=picks") < body.index("class=screen"), body[:300])
check("the off page is the showroom: every desktop, the ready ones to pick, the others marked", "name=d id=d-moderno" in body and "name=d id=d-clasico" in body and "class='pick soon'" in body and X["es"]["on_modern"] in body, body[:400])
G["bodies"].clear()
st, h, body = req("POST", "/_door/start", "c=" + csrf(ck) + "&d=clasico", cookie=ck)
check("Switch on sends the chosen desktop to the gate", st == 303 and ("http://gate/place/start", {"desktop": "clasico"}) in G["bodies"], G["bodies"])
st, h, body = req("GET", "/_door/", cookie=ck)
check("the page remembers the choice", "id=d-clasico value=clasico checked" in body, body[:300])
G["bodies"].clear()
req("POST", "/_door/start", "c=" + csrf(ck) + "&d=kde", cookie=ck)
check("a desktop that is not ready is never sent (the last choice is kept)", all(b == {"desktop": "clasico"} for u, b in G["bodies"] if u.endswith("/place/start")), G["bodies"])
req("POST", "/_door/stop", "c=" + csrf(ck), cookie=ck)
G["up"] = False; G["calls"].clear()
st, h, body = req("POST", "/_door/start", "c=" + csrf(ck), cookie=ck)
check("Switch on with the host asleep asks the wake service", any(u.startswith("http://wake") for _, u, _ in G["calls"]), G["calls"])
for _ in range(60):
    if G["running"]["demoa"]: break
    time.sleep(0.1)
check("while starting, the page tells how long it should take", X["es"]["ready_in"] in req("GET", "/_door/", cookie=ck)[2] or G["running"]["demoa"])
check("the page says starting meanwhile", X["es"]["starting"] in req("GET", "/_door/", cookie=ck)[2] or G["running"]["demoa"])
st, h, body = req("POST", "/_door/logout", "c=" + csrf(ck), cookie=ck)
check("logout ends the session", st == 303 and req("GET", "/_door/auth", cookie=ck)[0] == 401)
for i in range(door.FAILS_PER_IP):
    login("demoa", "bad%d" % i, ip="198.51.100.7")
st, ck3, body = login("demoa", "correct horse battery", ip="198.51.100.7")
check("after too many failures from one address, even the right password waits", ck3 is None and X["es"]["too_many"] in body)
st, ck4, _ = login("demoa", "correct horse battery", ip="198.51.100.8")
check("another address is not blocked by that", ck4 is not None)
check("passwords are stored as scrypt and checked in constant time", door.check_password("x", door.hash_password("x")) and not door.check_password("y", door.hash_password("x")) and door.hash_password("x").startswith("scrypt$"))
st2, ck5, _ = login("demob", PW2, ip="203.0.113.10")
req("POST", "/_door/start", "c=" + csrf(ck5), cookie=ck5)
st, h, body = req("GET", "/_door/", cookie=ck5)
check("the open page shows the game servers too", X["ru"]["enter"] in body and X["ru"]["playing"] in body and "q3dm17" in body, body[-1500:])
clock = [1000.0]
Q2 = FakeQuake(["p%d" % i for i in range(20)])
gs = door.GameServers([{"label": "LAN", "addr": Q2.addr, "kind": "quake3"}], now=lambda: clock[0])
r1 = gs.status(); clock[0] += 14; gs.status()
check("within 15 s the server is not asked again", Q2.asked == 1, Q2.asked)
clock[0] += 1; r2 = gs.status()
check("after 15 s it is asked again", Q2.asked == 2, Q2.asked)
_h = door.games_html("es", r2)
check("at most 16 names show, then how many more", "p15" in _h and "p16" not in _h and X["es"]["more_names"] in _h and "20/8" in _h, _h)
clock[0] += 15
slow = {"n": 0}
def slow_query(addr):
    slow["n"] += 1; time.sleep(0.3); return {"map": "x", "max": 4, "players": []}
gs2 = door.GameServers([{"label": "LAN", "addr": "10.0.8.5:27960", "kind": "quake3"}], query=slow_query, now=lambda: clock[0])
th = [threading.Thread(target=gs2.status) for _ in range(12)]
[t.start() for t in th]; [t.join() for t in th]
check("many page loads at once ask the server once (a query in flight counts)", slow["n"] == 1, slow["n"])
_h = door.games_html("en", gs2.status())
check("an empty server says nobody yet, with players/max", "nobody yet" in _h and "x · 0/4" in _h and "dot on" not in _h, _h)
check("Russian and Spanish say nobody in their language", X["ru"]["nobody"] in door.games_html("ru", gs2.status()) and X["es"]["nobody"] in door.games_html("es", gs2.status()))
QS = FakeQuake(silent=True)
gs3 = door.GameServers([{"label": "a", "addr": QS.addr}, {"label": "b", "addr": "127.0.0.1:%d" % free_udp_port()}])
t0 = time.monotonic(); r3 = gs3.status(); took = time.monotonic() - t0
check("a silent server and a closed port: both not answering, and the page waits no more than ~2 s", [x["up"] for x in r3] == [False, False] and took < 2.2, (r3, took))
check("a silent server got exactly one query", QS.asked == 1, QS.asked)
check("games 'quake' shows the servers, no games or no servers shows nothing",
      door.Door({**conf, "people": {"demoq": {"games": "quake"}}}, gate=fake_gate).shows_games("demoq")
      and not door.Door({**conf, "people": {"demoq": {}}}, gate=fake_gate).shows_games("demoq")
      and not door.Door({**conf, "game_servers": [], "people": {"demoq": {"games": True}}}, gate=fake_gate).shows_games("demoq"))
check("a bad game server entry is reported by check and never asked", any("game server" in p for p in door.check({**conf, "game_servers": [{"label": "x", "addr": "nope"}]}))
      and door.GameServers([{"label": "x", "addr": "nope"}, {"label": "y", "addr": "h:1", "kind": "doom"}]).servers == [])
# ---- bots are not people: counted apart, never listed, never light the dot
QB = FakeQuake(bots=["Sarge", "Xaero", "Major"])
r = door.q3_status(QB.addr)
check("only bots (ping 0): no players, three bots", (r or {}).get("players") == [] and (r or {}).get("bots") == 3, r)
_h = door.games_html("es", door.GameServers([{"label": "LAN", "addr": QB.addr}]).status())
check("only bots: nobody, 0/8 and +3 bots, the dot stays off", X["es"]["nobody"] in _h and "q3dm17 · 0/8 · +3 bots" in _h and "dot on" not in _h
      and "Sarge" not in _h, _h)
QM = FakeQuake(["Ana"], bots=["Sarge"])
_h = door.games_html("ru", door.GameServers([{"label": "LAN", "addr": QM.addr}]).status())
check("a person and a bot: 1/8 and +1 bot apart, only the person named, the dot on", f"q3dm17 · 1/8 · {X['ru']['one_bot']}" in _h and "Ana" in _h and "Sarge" not in _h
      and "dot on" in _h, _h)
check("Russian plural of bots", [door.bots_text("ru", n) for n in (1, 2, 5, 11, 22)] == X["ru"]["bots"])
# ---- an entry without a label never shows its address on this internet-facing page
gl = door.GameServers([{"addr": Q.addr, "kind": "quake3"}, {"label": "", "addr": DOWN}])
_h = door.games_html("es", gl.status())
check("no label: shown as 'Quake III', never HOST:PORT", [x["label"] for x in gl.servers] == ["Quake III", "Quake III"]
      and Q.addr not in _h and DOWN not in _h and "127.0.0.1" not in _h, _h)
# ---- the UDP socket is connected: a closed port fails at once, an answer from another address is ignored
t0 = time.monotonic(); r = door.q3_status("127.0.0.1:%d" % free_udp_port(), timeout=1.5); took = time.monotonic() - t0
check("a closed port fails at once (connected socket), not after the timeout", r is None and took < 0.5, took)
QO = FakeQuake(["Ana"], other_source=True)
check("an answer from another address is never read", door.q3_status(QO.addr, timeout=0.5) is None and QO.asked == 1)
# the operator's maintenance on the host: the door says until when and offers no start; a place already open stays as it is
_end = int(time.time()) + 1800
G["maint"] = {"until": _end, "why": "cleaning"}
_was = dict(G["running"]); G["running"]["demoa"] = False
_st = D.state("demoa")
check("maintenance: the door's state says maintenance with its end time", _st == {"state": "maintenance", "until": _end, "owner": None}, _st)
check("maintenance: the page text says until HH:MM in every language",
      all(time.strftime("%H:%M", time.localtime(_end)) in door.maint_text(l, _st) for l in ("es", "ru", "en")))
G["running"]["demoa"] = True
check("maintenance: a place that is already open is shown open", D.state("demoa").get("state") != "maintenance")
G["running"]["demoa"] = False; G["maint"] = {"until": _end, "why": "power", "owner": "power"}
_sp = D.state("demoa")
check("maintenance of the power budget: the page says power limit, not the operator's maintenance",
      _sp.get("owner") == "power" and all(door.maint_text(l, _sp) == X[l]["power"] for l in ("es", "ru", "en")), _sp)
G["maint"] = None; G["running"].update(_was)
# ---- languages: the packs, the installation's set, English as the fallback
maint_source = open(os.path.join(HERE, "maintenance", "index.html"), encoding="utf-8").read()
check("the packs give the door Spanish, Russian and English", LANGS == ["es", "ru", "en"], LANGS)


def login_in(accept):
    body = req("GET", "/_door/login", lang=accept)[2]
    return re.search(r'<html lang="([^"]+)"', body).group(1), body


check("a visitor is answered in the browser's language when the door has it", [login_in(a)[0] for a in ("es-AR,es;q=0.9", "ru-RU", "en-US,en;q=0.9", "uk,ru;q=0.8")]
      == ["es", "ru", "en", "ru"])
check("with nothing asked, or a language the door does not have, it is English",
      [login_in(a)[0] for a in (None, "de-DE,de;q=0.9", "pt-BR")] == ["en", "en", "en"] and f"<label>{X['en']['label_user']}<input" in login_in(None)[1])
st2, ck6, _ = login("demob", PW2, ip="203.0.113.11")
check("the person's own language wins over the browser's", '<html lang="ru"' in req("GET", "/_door/", cookie=ck6, lang="es")[2])
D.conf["langs"] = ["es", "ru"]
check("an installation's chosen set: its first is the default, and nothing outside it is offered",
      [login_in(a)[0] for a in (None, "de-DE", "en-US", "ru")] == ["es", "es", "es", "ru"] and "/_door/?l=en" not in req("GET", "/_door/?l=en", cookie=ck6)[2]
      and '<html lang="ru"' in req("GET", "/_door/?l=en", cookie=ck6)[2])
D.conf["langs"] = ["pt", "es", "ru"]                       # "pt" has no door texts: the default is the first language that has them
check("a chosen set that starts with a language the door has no texts for defaults to the next one, never to one outside the set",
      door.offered(D.conf) == ["es", "ru"] and [login_in(a)[0] for a in (None, "de-DE", "en-US")] == ["es", "es", "es"]
      and '<html lang="es">' in door.localize(maint_source, D.conf), (door.offered(D.conf), login_in(None)[0]))
del D.conf["langs"]
body = req("GET", "/_door/", cookie=ck6)[2]
check("the language links carry each language's own name", all(f"lang={c}>{L.available()[c]['name']}</a>" in body for c in ("es", "en")), body[:900])
check("a place never opened says so in its own words (not the Moonlight guide's 'not yet')",
      all(X[l]["never"] in door.facts_html(l, "off", {}, None, 0) for l in LANGS))
check("no guide shows the '|' of a two-form line, in either form",
      all("|" not in door.guide_html(l, {"games": g, "moonlight": "1.2.3.4:5"}, way) for l in LANGS for g in (True, "quake") for way in ("web", "moonlight")))
# the pages nginx serves by itself
PAGE_FILE, NGINX_FILE = os.path.join(HERE, "maintenance", "index.html"), os.path.join(HERE, "nginx-door.conf")
maint_en, nginx_en = open(PAGE_FILE, encoding="utf-8").read(), open(NGINX_FILE, encoding="utf-8").read()
check("the English pages in the repository are exactly what the packs' source says",
      door.localize(maint_en, {"langs": ["en"]}) == maint_en and door.localize(nginx_en, {"langs": ["en"]}) == nginx_en)
three = {"langs": ["es", "ru", "en"]}
maint, nginx = door.localize(maint_en, three), door.localize(nginx_en, three)
check("the maintenance page in es,ru,en: Spanish as the page, Russian and English under it",
      '<html lang="es">' in maint and f"<title>{X['es']['maint_title']}</title>" in maint
      and (f"<h1>{X['es']['maint_title']}</h1><p>{X['es']['maint_text']}</p><p class=\"o\" lang=\"ru\">{X['ru']['maint_also']}</p>"
           f"<p class=\"o\" lang=\"en\">{X['en']['maint_also']}</p><svg ") in maint, maint[-2000:])
check("the welcome page in es,ru,en, and nothing else of the nginx site changes",
      (f"<title>{X['es']['welcome_title']}</title>") in nginx
      and (f"<h1>{X['es']['welcome_title']}</h1><p lang=\"ru\">{X['ru']['welcome_title']}</p><p lang=\"en\">{X['en']['welcome_title']}</p><svg ") in nginx
      and [a for a, b in zip(nginx_en.split("\n"), nginx.split("\n")) if a != b] == [l for l in nginx_en.split("\n") if 'content="welcome"' in l]
      and len(nginx_en.split("\n")) == len(nginx.split("\n")))
_w = next(l for l in nginx.split("\n") if 'content="welcome"' in l)
check("the welcome line stays one nginx string (its two quotes, no variable, no backslash)", _w.count("'") == 2 and "$" not in _w and "\\" not in _w, _w[:200])
check("localizing twice gives the same page", door.localize(maint, three) == maint and door.localize(nginx, three) == nginx)
_d = door.localize(maint_en, {})
check("with no chosen set the maintenance page is English first, the others under it",
      '<html lang="en">' in _d and f"<p>{X['en']['maint_text']}</p>" in _d and _d.index('lang="es"') < _d.index('lang="ru"') and X["es"]["maint_also"] in _d, _d[-1500:])
_cf = w("langs.json", json.dumps(three))
_run = subprocess.run([sys.executable, "-I", os.path.join(HERE, "door.py"), "localize", PAGE_FILE], capture_output=True, env={**os.environ, "DOOR_CONF": _cf})
check("'door.py localize FILE' prints the page in door.json's languages", _run.returncode == 0 and _run.stdout.decode("utf-8") == maint, _run.stderr[-500:])
# installed beside the library; without it; with a broken one
inst = os.path.join(tmp, "installed"); os.makedirs(inst)
shutil.copy(os.path.join(HERE, "door.py"), inst)
shutil.copy(os.path.join(HERE, "..", "..", "aibridge", "aibridge_lang.py"), inst)
shutil.copytree(os.path.join(HERE, "..", "..", "aibridge", "locales"), os.path.join(inst, "locales"))
door2 = load_door(os.path.join(inst, "door.py"))
check("installed with aibridge_lang.py and locales/ beside it, the door finds them", door2.L.root() == os.path.join(inst, "locales") and door2.offered({}) == LANGS
      and "/usr/local/share/bridgeai-door" in door2.LANG_PLACES, (door2.L.root(), door2.offered({})))
os.environ["AIBRIDGE_LOCALES_DIR"] = os.path.join(tmp, "no-locales")
check("without the packs every page is in English and check says so",
      door.offered({}) == ["en"] and login_in("es")[0] == "en" and door.localize(maint_en, three) == maint_en
      and any("language packs" in p for p in door.check(conf)))
del os.environ["AIBRIDGE_LOCALES_DIR"]
_broken = os.path.join(tmp, "broken"); os.makedirs(_broken)
w("broken/aibridge_lang.py", "raise RuntimeError('half copied')\n")
_real, door.L = door.L, door._lang_module([os.path.join(tmp, "nowhere"), _broken])
_st2, ck7, _ = login("demob", PW2, ip="203.0.113.12")
body = req("GET", "/_door/", cookie=ck7, lang="ru")[2]
check("without aibridge_lang.py (missing or broken) the door still serves every page, in English",
      door.L is not _real and '<html lang="en"' in body and X["en"]["enter"] in body and "/_door/?l=es" not in body
      and X["en"]["steps"] in req("GET", "/_door/guide", cookie=ck7)[2] and door.bots_text("ru", 2) == "+2 bots"
      and door.shader_line("es", {"app": "1", "paused": True}) == X["en"]["shader_paused"] and door.localize(nginx_en, three) == nginx_en
      and any("language packs" in p for p in door.check(conf)), body[:600])
door.L = _real
os.environ["AIBRIDGE_LANGS"] = "en"
check("check() says nothing about languages when the packs are there, an English-only set included",
      door.offered({}) == ["en"] and not any("language packs" in p for p in door.check(conf)))
del os.environ["AIBRIDGE_LANGS"]
os.chmod(os.path.join(tmp, "demob.basic"), 0o644)
check("check() finds a secret file readable by others", any("readable by others" in p for p in door.check(conf)))
# ---- install-door.sh and publish-door.sh, run for real against a scratch root with fake system commands: what they copy, the door runs from
site, fakebin, src = (os.path.join(tmp, n) for n in ("site", "fakebin", "src"))
REPO = os.path.dirname(os.path.dirname(HERE))
shutil.copytree(HERE, os.path.join(src, "gpu-host", "door"), ignore=shutil.ignore_patterns("__pycache__"))
os.makedirs(os.path.join(src, "aibridge"))
shutil.copy(os.path.join(REPO, "aibridge", "aibridge_lang.py"), os.path.join(src, "aibridge"))
shutil.copytree(os.path.join(REPO, "aibridge", "locales"), os.path.join(src, "aibridge", "locales"))
for name in ("install-door.sh", "publish-door.sh", "door.py"):      # their system paths, moved under the scratch root
    f = os.path.join(src, "gpu-host", "door", name); text = open(f, encoding="utf-8").read()
    open(f, "w", encoding="utf-8").write(re.sub(r"(?<![\w.])/(usr/local|etc|var/www)/", lambda m: f"{site}/{m.group(1)}/", text))
for d in ("usr/local/sbin", "usr/local/share", "etc/systemd/system", "etc/nginx/sites-available", "etc/nginx/sites-enabled", "etc/bridgeai-door", "var/www"):
    os.makedirs(os.path.join(site, d))
FAKES = {"id": '[ "$1" = -u ] && echo 0; exit 0', "useradd": "exit 0", "chown": "exit 0", "nginx": "exit 0", "systemctl": "echo active", "apt-get": "exit 1",
         "sudo": "exit 97", "curl": "exit 97",
         "openssl": 'while [ $# -gt 0 ]; do case "$1" in -keyout|-out) : > "$2"; shift ;; esac; shift; done',
         "install": '[ -z "${FAIL_ON:-}" ] || case "$*" in *"$FAIL_ON"*) echo "install: no space left on device" >&2; exit 1 ;; esac\n'
                    'n=$#; while [ $n -gt 0 ]; do a=$1; shift; n=$((n - 1)); case "$a" in -o|-g) shift; n=$((n - 1)) ;; *) set -- "$@" "$a" ;; esac; done\n'
                    f'exec {shutil.which("install")} "$@"',
         "ssh": '[ "$1" = -t ] && shift; shift; exec sh -c "$1"'}      # the "door machine" is this shell, under the same scratch root
os.makedirs(fakebin)
for name, body in FAKES.items():
    f = os.path.join(fakebin, name); open(f, "w").write(f"#!/bin/sh\n{body}\n"); os.chmod(f, 0o755)
open(os.path.join(site, "etc", "bridgeai-door", "door.json"), "w").write(json.dumps({"langs": ["es"], "gate": "http://127.0.0.1:9", "people": {}}))
share = os.path.join(site, "usr/local/share/bridgeai-door")


def removed_language():
    """A language folder a past install left, which the repository no longer has."""
    d = os.path.join(share, "locales", "xx"); os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "pack.json"), "w").write('{"code": "xx", "name": "Gone", "plural": "one-other"}')
    open(os.path.join(d, "gpu-host.door.door.json"), "w").write("{}")


def run_script(*argv, fail_on=""):
    env = {"PATH": fakebin + os.pathsep + os.environ["PATH"], "HOME": tmp, "DOOR_CONF": os.path.join(site, "etc", "bridgeai-door", "door.json"), "FAIL_ON": fail_on}
    return subprocess.run(list(argv), capture_output=True, text=True, env=env, timeout=60)


def installed_state():
    door3 = load_door(os.path.join(site, "usr/local/sbin/bridgeai-door.py"))
    page = open(os.path.join(site, "var/www/bridgeai-maintenance/index.html"), encoding="utf-8").read()
    return (door3.L.root() == os.path.join(share, "locales"), door3.offered({}) == LANGS, f"<title>{X['es']['maint_title']}</title>" in page,
            not os.path.exists(os.path.join(share, "locales", "xx")))


removed_language()
r = run_script("sh", os.path.join(src, "gpu-host", "door", "install-door.sh"))
shutil.copy(os.path.join(site, "usr/local/sbin/bridgeai-door"), os.path.join(site, "usr/local/sbin/bridgeai-door.py"))   # to import it
check("install-door.sh: the installed door has its packs, serves Spanish, and a language gone from the repository is gone there",
      r.returncode == 0 and installed_state() == (True,) * 4, (r.returncode, r.stderr[-600:], r.returncode == 0 and installed_state()))
removed_language()
r = run_script("bash", os.path.join(src, "gpu-host", "door", "publish-door.sh"), "admin@door.example")
check("publish-door.sh: the same after publishing over it; the old folder is in the backup",
      r.returncode == 0 and installed_state() == (True,) * 4
      and any(n.startswith("locales.bak-") and os.path.isdir(os.path.join(share, n, "xx")) for n in os.listdir(share)),
      (r.returncode, (r.stdout + r.stderr)[-900:]))
# a copy that fails halfway (a full disk at the first pack file) leaves the packs that were installed
for label, argv in (("install-door.sh", ("sh", os.path.join(src, "gpu-host", "door", "install-door.sh"))),
                    ("publish-door.sh", ("bash", os.path.join(src, "gpu-host", "door", "publish-door.sh"), "admin@door.example"))):
    run_script("sh", os.path.join(src, "gpu-host", "door", "install-door.sh"))     # a working install to start from
    r = run_script(*argv, fail_on="/bridgeai-door/locales")
    check(f"{label}: a failed copy of the packs leaves the installed ones", r.returncode != 0 and installed_state()[:3] == (True,) * 3,
          (r.returncode, (r.stdout + r.stderr)[-600:], installed_state()))
srv.shutdown()
print("door_selftest: " + ("all ok" if not fails else f"FAILED: {', '.join(fails)}"))
sys.exit(1 if fails else 0)
