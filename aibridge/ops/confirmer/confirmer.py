#!/usr/bin/env python3
"""The confirmer: the person's yes from outside the agent's container (SEC-POL-13). Runs on the always-on wake service VM, where no agent runs.

  confirmer.py serve                         the service: the stacks' API on the LAN plus its own Telegram bot (long polling getUpdates)
  confirmer.py check                         validates the configuration and the bot token file, prints what is missing (no network)
  confirmer.py getme                         asks Telegram who the bot is (username, id) and prints the token's sha256 prefix, never the token
  confirmer.py add-stack STACK --token-sha256 HEX --person KEY [--telegram-id ID] [--lang TAG] [--actions A,B] [--conf PATH]
                                             adds or updates one stack and one of its people in the configuration (run as root on the VM)
  confirmer.py stack-token STACK PERSON [--master PATH]
                                             on the DOCKER HOST: a new random token for STACK, written into the master gateways.json
                                             (stacks.STACK.confirmer = {token, person}); prints only its sha256, which is what the VM keeps

Why: `/production` used to leave a file in the bot's own folder, and anything the agent's container can write the agent can forge. Here the yes is a button sent by a bot whose token never enters an agent container, and the callback must come from the person's
own Telegram id, for that request id, once, before it expires. The agent may ask; it can never answer.

API (LAN only: the source address must be in "allow"; every call carries "Authorization: Bearer <stack token>", which names the stack):
  POST /request {action, stack, person_id, summary, ttl_s}  -> 201 {id, status: "pending", expires, summary_sha256}
       a single-use request bound to stack + person + action + sha256(summary); the person gets a message from the confirmer bot with ✅/❌.
       409 {"error": "web_only"} when the person has no Telegram (a passkey page is designed, not built); 429 when the stack asks too often.
  GET  /request/<id>         -> {id, status: pending|approved|denied|expired|consumed, action, person_id, summary_sha256, expires,
                                 created, decided (null until the person answers)}
  POST /request/<id>/consume -> 200 once, only for an approved, unexpired request; then it is "consumed" and never valid again (replay)
  GET  /health               -> {ok, telegram: seconds since the last good poll}
A stack only ever sees its own requests (another stack's id is a 404). The service renders the action's label from its own catalogue; the
summary the stack sends is shown under it as the stack's detail, plain text. Over SUMMARY_MAX characters it is refused (summary_too_long),
never cut: the person sees all they approve.
A stack without "actions" may ask web_produccion and prueba; releasing held work (release_delete, release_restart, release_data_out) is
only for a stack whose list names it.

Configuration (JSON, 0600 root, handed to the service by systemd's LoadCredential=; see confirmer.json.example):
  {"listen": "0.0.0.0:8790", "allow": ["<docker-host-lan-ip>/32"],
   "stacks": {"<stack>": {"token_sha256": "<hex>", "persons": {"<key>": {"telegram": <user id or null>, "lang": "es"}}, "actions": [optional subset]}},
   "ttl_default": 600, "ttl_max": 900, "per_hour": 20, "pending_max": 3}
State: STATE_DIR/state.json (requests, no summaries) and STATE_DIR/audit.log (time, event, stack, person key, action, id, outcome; never content).
Languages: the messages are written here in English and translated by the language packs (locales/README.md), per person ("lang",
the tag of a pack such as en, es or ru; empty or unknown = English): aibridge_lang.py and locales/ from the repository, or the copies
install-confirmer.sh puts in /usr/local/share/bridgeai-confirmer; without them everything is in English.
Stdlib only.
"""
import argparse, hashlib, hmac, http.server, importlib.util, ipaddress, json, os, re, secrets, socketserver, sys, threading, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
# aibridge_lang.py with locales/ beside it: next to this file, in the repository (aibridge/), else where install-confirmer.sh puts them
LANG_PLACES = (HERE, os.path.join(HERE, "..", ".."), "/usr/local/share/bridgeai-confirmer")


class _English:
    """Stands in for aibridge_lang where it is not installed: every message is the source text, English. A language setting is
    kept as written, so it works once the packs are there."""
    mark = staticmethod(lambda text: text)
    markc = staticmethod(lambda context, text: text)
    choose = staticmethod(lambda *wanted, langs=None: "en")
    available = staticmethod(lambda: {"en": {}})
    normalize = staticmethod(lambda value: value if isinstance(value, str) and re.fullmatch(r"[a-z]{2,3}(-[A-Z]{2})?", value) else None)

    def tr(self, text, code=None, /, **values):
        return re.sub(r"\{([A-Za-z_]\w*)\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)

    def trc(self, context, text, code=None, /, **values):
        return self.tr(text, code, **values)


def _lang_module(places=LANG_PLACES):
    for folder in places:
        path = os.path.join(folder, "aibridge_lang.py")
        if os.path.isfile(path):
            try:
                spec = importlib.util.spec_from_file_location("aibridge_lang", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
            except Exception as exc:      # a broken install must not take the confirmer down
                print(f"confirmer: cannot load {path} ({type(exc).__name__}): the messages are in English", file=sys.stderr)
    return _English()


L = _lang_module()

CRED_DIR = os.environ.get("CREDENTIALS_DIRECTORY", "")
CONF = os.environ.get("CONFIRMER_CONF") or (os.path.join(CRED_DIR, "confirmer.json") if CRED_DIR else "/etc/bridgeai-confirmer/confirmer.json")
TOKEN_FILE = os.environ.get("CONFIRMER_BOT_TOKEN_FILE") or (os.path.join(CRED_DIR, "bot.token") if CRED_DIR else "/etc/bridgeai-confirmer/bot.token")
STATE_DIR = os.environ.get("STATE_DIRECTORY") or os.environ.get("CONFIRMER_STATE", "/var/lib/bridgeai-confirmer")
TG_API = os.environ.get("CONFIRMER_TG_API", "https://api.telegram.org")

NAME_OK = re.compile(r"[A-Za-z0-9_:-]{1,40}")         # stack names (a guest is "guest:<name>") and person keys
ID_OK = re.compile(r"[A-Za-z0-9_-]{16,32}")
ACTION_OK = re.compile(r"[a-z][a-z0-9_]{1,31}")
SUMMARY_MAX, BODY_MAX = 400, 4096
AUTH_FAILS, AUTH_WINDOW = 10, 900                     # failed bearer tokens one address may send in the window, then 429
KEEP_S = 86400                                        # decided or expired requests are kept a day (GET answers), then dropped
ECHO = True                                           # audit lines also to stdout (the journal); the selftest turns it off

# The catalogue: what the person reads is the service's own words, never the agent's. A request for an action not here is refused.
ACTIONS = {
    "web_produccion": L.mark("Publish your website FOR EVERYBODY (move the preview to production)"),
    "prueba": L.mark("Confirmer test (does nothing)"),
    "release_delete": L.mark("Release held work that DELETES data"),
    "release_restart": L.mark("Release held work that RESTARTS OR STOPS something"),
    "release_data_out": L.mark("Release held work that TAKES DATA OUTSIDE"),
}
DEFAULT_ACTIONS = ("web_produccion", "prueba")        # what a stack without an "actions" list may ask; any other action must be listed
TEXT = {
    "head": L.mark("🔐 Your assistant ({stack}) asks for your confirmation"),
    "detail": L.mark("Detail sent by the assistant:"),
    "foot": L.mark("Expires in {min} min. Only you can tap the button: the assistant cannot. Code {code}."),
    "yes": L.markc("confirmer", "✅ Yes"),
    "no": L.markc("confirmer", "❌ No"),
    "approved": L.markc("confirmer", "✅ Approved"),
    "denied": L.markc("confirmer", "❌ Denied"),
    "gone": L.mark("This request is no longer valid (expired or used)."),
    "notyou": L.mark("This button is not for you."),
    "start": L.mark("I am the confirmer: I send you buttons to approve what your assistant asks for. I do not read messages."),
}


def sha256(s):
    return hashlib.sha256(s.encode() if isinstance(s, str) else s).hexdigest()


def load_conf(path=None):
    with open(path or CONF) as f:
        c = json.load(f)
    if not isinstance(c, dict):
        raise ValueError("the configuration is not a JSON object")
    c.setdefault("listen", "0.0.0.0:8790")
    c.setdefault("allow", [])
    c.setdefault("stacks", {})
    c.setdefault("ttl_default", 600)
    c.setdefault("ttl_max", 900)
    c.setdefault("per_hour", 20)
    c.setdefault("pending_max", 3)
    c["_nets"] = [ipaddress.ip_network(n, strict=False) for n in c["allow"]]
    return c


def conf_problems(c):
    """What is wrong or missing in a configuration (empty = usable)."""
    out = []
    if not c.get("_nets"):
        out.append("\"allow\" is empty: no stack can reach the service (list the Docker host's LAN address, e.g. <docker-host-lan-ip>/32)")
    for n in c.get("_nets", []):
        if n.prefixlen == 0:
            out.append(f"\"allow\" holds {n}: the whole internet; list the Docker host(s) only")
    if not c.get("stacks"):
        out.append("no stacks yet (confirmer.py add-stack ...)")
    for name, s in c.get("stacks", {}).items():
        if not NAME_OK.fullmatch(name):
            out.append(f"stack {name!r}: bad name")
        if not isinstance(s, dict) or not re.fullmatch(r"[0-9a-f]{64}", str(s.get("token_sha256", ""))):
            out.append(f"stack {name}: token_sha256 must be 64 hex characters (confirmer.py stack-token on the Docker host prints it)")
            continue
        persons = s.get("persons")
        if not isinstance(persons, dict) or not persons:
            out.append(f"stack {name}: no persons")
            continue
        for k, p in persons.items():
            tg = p.get("telegram") if isinstance(p, dict) else "bad"
            if not NAME_OK.fullmatch(k) or not (tg is None or (isinstance(tg, int) and not isinstance(tg, bool) and tg > 0)):
                out.append(f"stack {name}: person {k!r} needs \"telegram\": a positive user id, or null for a web-only person")
    hashes = [s.get("token_sha256") for s in c.get("stacks", {}).values() if isinstance(s, dict)]
    if len(hashes) != len(set(hashes)):
        out.append("two stacks share one token: each stack needs its own")
    return out


class Store:
    """The requests, in memory and in STATE_DIR/state.json (rewritten atomically after every change). Summaries are never kept: only their hash."""

    def __init__(self, state_dir, now=time.time):
        self.dir, self.now, self.lock = state_dir, now, threading.RLock()
        self.path, self.audit_path = os.path.join(state_dir, "state.json"), os.path.join(state_dir, "audit.log")
        self.reqs, self.offset = {}, 0
        try:
            with open(self.path) as f:
                d = json.load(f)
            self.reqs, self.offset = d.get("requests", {}), int(d.get("offset", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def save(self):
        with self.lock:
            tmp = self.path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"requests": self.reqs, "offset": self.offset}, f)
            os.replace(tmp, self.path)

    def audit(self, event, r=None, outcome="", **extra):
        """One line per event: time, event, stack, person key, action, id, outcome. Never a summary, a token or a Telegram id."""
        rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(self.now())), "event": event}
        if r:
            rec.update(stack=r["stack"], person=r["person"], action=r["action"], id=r["id"])
        if outcome:
            rec["outcome"] = outcome
        rec.update({k: v for k, v in extra.items() if k in ("stack", "ip", "status")})
        line = json.dumps(rec, ensure_ascii=False)
        try:
            fd = os.open(self.audit_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as f:
                f.write(line + "\n")
        except OSError:
            pass
        if ECHO:
            print("confirmer: " + line, flush=True)

    def status(self, r):
        """The request's state now: a pending or approved request past its expiry is expired (an approval not consumed in time is dead too)."""
        if r["status"] in ("pending", "approved") and self.now() > r["expires"]:
            r["status"] = "expired"
            self.audit("expired", r)
        return r["status"]

    def sweep(self):
        with self.lock:
            now = self.now()
            for r in list(self.reqs.values()):
                self.status(r)
            self.reqs = {k: r for k, r in self.reqs.items() if r["status"] in ("pending", "approved") or now - r.get("decided", r["expires"]) < KEEP_S}

    def create(self, stack, person, action, digest, ttl, tg):
        with self.lock:
            rid = secrets.token_urlsafe(16)          # 22 characters: fits Telegram's 64-byte callback data with the verb
            now = self.now()
            r = {"id": rid, "stack": stack, "person": person, "action": action, "summary_sha256": digest, "created": now,
                 "expires": now + ttl, "status": "pending", "tg": tg}
            self.reqs[rid] = r
            return r

    def recent(self, stack, now, window=3600):
        with self.lock:
            mine = [r for r in self.reqs.values() if r["stack"] == stack]
            return (sum(1 for r in mine if now - r["created"] < window),
                    sum(1 for r in mine if self.status(r) == "pending"))

    def decide(self, rid, from_id, yes):
        """A callback: (outcome, request). outcome is 'approved'/'denied' (done now), 'notyou' (another Telegram user: nothing changes) or
        'gone' (unknown, expired, already decided or consumed). Only the bound person, only once, only before the expiry."""
        with self.lock:
            r = self.reqs.get(rid)
            if not r:
                return "gone", None
            if r.get("tg") is None or from_id != r["tg"]:
                self.audit("callback_wrong_person", r, "ignored")
                return "notyou", r
            if self.status(r) != "pending":
                self.audit("callback_late", r, r["status"])
                return "gone", r
            r["status"], r["decided"] = ("approved" if yes else "denied"), self.now()
            self.audit("decided", r, r["status"])
            self.save()
            return r["status"], r

    def consume(self, rid, stack):
        """(HTTP code, request). 200 only for this stack's approved, unexpired request, once."""
        with self.lock:
            r = self.reqs.get(rid)
            if not r or r["stack"] != stack:
                return 404, None
            st = self.status(r)
            if st != "approved":
                self.audit("consume_refused", r, st)
                return 409, r
            r["status"], r["consumed"] = "consumed", self.now()
            self.audit("consumed", r, "ok")
            self.save()
            return 200, r


class Telegram:
    """The Bot API through urllib. The token is only ever in the URL of a request; no error message carries the URL."""

    def __init__(self, token, api=TG_API, timeout=35):
        self.token, self.api, self.timeout = token, api.rstrip("/"), timeout

    def call(self, method, payload, timeout=None):
        req = urllib.request.Request(f"{self.api}/bot{self.token}/{method}", data=json.dumps(payload).encode(),
                                     headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                d = json.loads(r.read(1 << 20))
        except urllib.error.HTTPError as e:
            try:
                d = json.loads(e.read(65536))
            except ValueError:
                d = {"ok": False, "error_code": e.code, "description": f"HTTP {e.code}"}
        except (OSError, ValueError) as e:
            return {"ok": False, "error_code": 0, "description": type(e).__name__}
        return d if isinstance(d, dict) else {"ok": False, "error_code": 0, "description": "bad answer"}


def render(c, r, summary):
    p = c["stacks"][r["stack"]]["persons"][r["person"]]
    lang = L.choose(p.get("lang"))
    label = L.tr(ACTIONS[r["action"]], lang)
    mins = max(1, round((r["expires"] - r["created"]) / 60))
    text = "\n".join([L.tr(TEXT["head"], lang, stack=r["stack"]), "", label, "", L.tr(TEXT["detail"], lang), summary, "",
                      L.tr(TEXT["foot"], lang, min=mins, code=r["id"][:6])])
    kb = {"inline_keyboard": [[{"text": L.trc("confirmer", TEXT["yes"], lang), "callback_data": "a:" + r["id"]},
                               {"text": L.trc("confirmer", TEXT["no"], lang), "callback_data": "d:" + r["id"]}]]}
    return text, kb, lang


def clean_summary(s):
    """Plain text, no control characters but newlines (it is shown as the stack's words, not the service's). The length is checked by the
    caller and a longer text is refused: cutting it would have the person approve something they did not read."""
    s = re.sub(r"[\x00-\x09\x0b-\x1f\x7f​-‏‪-‮⁦-⁩]", " ", s)
    return s.strip()


class Service:
    def __init__(self, conf, store, tg, now=time.time):
        self.c, self.store, self.tg, self.now = conf, store, tg, now
        self.fails, self.flock = {}, threading.Lock()
        self.last_poll = 0.0

    # ---- access: source address first, then the bearer token, which names the stack
    def allowed_ip(self, ip):
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return False
        if a.version == 6 and a.ipv4_mapped:
            a = a.ipv4_mapped
        return any(a in n for n in self.c["_nets"])

    def auth_blocked(self, ip):
        with self.flock:
            now = self.now()
            v = self.fails[ip] = [t for t in self.fails.get(ip, []) if now - t < AUTH_WINDOW]
            return len(v) >= AUTH_FAILS

    def auth_fail(self, ip):
        with self.flock:
            self.fails.setdefault(ip, []).append(self.now())

    def stack_of(self, header):
        m = re.fullmatch(r"Bearer ([A-Za-z0-9_.~+/=-]{16,200})", header or "")
        if not m:
            return None
        h = sha256(m.group(1))
        found = None
        for name, s in self.c["stacks"].items():      # every entry compared, constant time each: no early exit on a match
            if isinstance(s, dict) and hmac.compare_digest(str(s.get("token_sha256", "")), h):
                found = name
        return found

    # ---- the API
    def create(self, stack, body):
        if not isinstance(body, dict):
            return 400, {"error": "bad_body"}
        action, person, summary = body.get("action"), body.get("person_id"), body.get("summary")
        st = self.c["stacks"][stack]
        if body.get("stack") not in (None, stack):
            return 403, {"error": "stack_mismatch", "message": "the token is for another stack"}
        allowed = st["actions"] if isinstance(st.get("actions"), list) else DEFAULT_ACTIONS
        if not isinstance(action, str) or action not in ACTIONS or action not in allowed:
            return 400, {"error": "unknown_action", "message": f"actions: {', '.join(sorted(allowed))}"}
        persons = st.get("persons") or {}
        if person is None and len(persons) == 1:
            person = next(iter(persons))
        if not isinstance(person, str) or person not in persons:
            return 400, {"error": "unknown_person", "message": "person_id is not one of this stack's people"}
        if not isinstance(summary, str) or not clean_summary(summary):
            return 400, {"error": "bad_summary", "message": f"summary: plain text, 1 to {SUMMARY_MAX} characters"}
        if len(clean_summary(summary)) > SUMMARY_MAX:
            return 400, {"error": "summary_too_long", "message": f"summary: at most {SUMMARY_MAX} characters; it is not cut"}
        ttl = body.get("ttl_s", self.c["ttl_default"])
        if not isinstance(ttl, int) or isinstance(ttl, bool) or not 30 <= ttl <= self.c["ttl_max"]:
            return 400, {"error": "bad_ttl", "message": f"ttl_s: 30 to {self.c['ttl_max']} seconds"}
        tg = persons[person].get("telegram") if isinstance(persons[person], dict) else None
        if tg is None:
            self.store.audit("refused", None, "web_only", stack=stack)
            return 409, {"error": "web_only", "message": "this person has no Telegram: confirming on the web (a passkey page) is not built yet"}
        self.store.sweep()
        hour, pending = self.store.recent(stack, self.now())
        if pending >= self.c["pending_max"] or hour >= self.c["per_hour"]:
            self.store.audit("refused", None, "rate_limited", stack=stack)
            return 429, {"error": "rate_limited", "message": f"at most {self.c['pending_max']} open requests and {self.c['per_hour']} per hour per stack"}
        summary = clean_summary(summary)
        r = self.store.create(stack, person, action, sha256(summary), ttl, tg)
        text, kb, _ = render(self.c, r, summary)
        d = self.tg.call("sendMessage", {"chat_id": tg, "text": text, "reply_markup": kb, "disable_web_page_preview": True}, timeout=15)
        if not d.get("ok"):
            with self.store.lock:
                self.store.reqs.pop(r["id"], None)
            code = d.get("error_code")
            why = "person_not_started" if code in (400, 403) else "telegram_unreachable"
            self.store.audit("send_failed", r, why)
            msg = ("the person has not opened the confirmer bot yet (or blocked it): ask them to open it and press Start once"
                   if why == "person_not_started" else "Telegram did not answer; nothing was asked, try again in a minute")
            return 502, {"error": why, "message": msg}
        r["tg_msg"] = (d.get("result") or {}).get("message_id")
        self.store.audit("requested", r, "sent")
        self.store.save()
        return 201, self.view(r)

    def view(self, r):
        return {"id": r["id"], "status": self.store.status(r), "action": r["action"], "person_id": r["person"],
                "summary_sha256": r["summary_sha256"], "expires": int(r["expires"]), "created": int(r["created"]),
                "decided": int(r["decided"]) if r.get("decided") is not None else None}

    def get(self, stack, rid):
        with self.store.lock:
            r = self.store.reqs.get(rid)
            if not r or r["stack"] != stack:
                return 404, {"error": "not_found"}
            return 200, self.view(r)

    def consume(self, stack, rid):
        code, r = self.store.consume(rid, stack)
        if code == 404:
            return 404, {"error": "not_found"}
        if code != 200:
            return 409, dict(self.view(r), error="not_approved")
        return 200, self.view(r)

    # ---- Telegram side
    def on_update(self, u):
        cq = u.get("callback_query")
        if isinstance(cq, dict):
            data, from_id = str(cq.get("data") or ""), (cq.get("from") or {}).get("id")
            m = re.fullmatch(r"([ad]):([A-Za-z0-9_-]{16,32})", data)
            outcome, r = self.store.decide(m.group(2), from_id, m.group(1) == "a") if m else ("gone", None)
            wanted = None
            if r and r["stack"] in self.c["stacks"]:
                wanted = (self.c["stacks"][r["stack"]]["persons"].get(r["person"]) or {}).get("lang")
            lang = L.choose(wanted)
            if outcome in ("approved", "denied"):
                word = L.trc("confirmer", TEXT[outcome], lang)
            else:
                word = L.tr(TEXT[outcome], lang)             # "gone" or "notyou"
            self.tg.call("answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": word}, timeout=10)
            if outcome in ("approved", "denied") and r.get("tg_msg"):
                label = L.tr(ACTIONS[r["action"]], lang)
                self.tg.call("editMessageText", {"chat_id": r["tg"], "message_id": r["tg_msg"],      # the buttons go away with the edit
                                                 "text": f"{word}: {label} ({r['stack']}, {r['id'][:6]})"}, timeout=10)
            return
        msg = u.get("message")
        if isinstance(msg, dict) and (msg.get("chat") or {}).get("type") == "private":
            from_id = (msg.get("from") or {}).get("id")
            for s in self.c["stacks"].values():
                for p in (s.get("persons") or {}).values():
                    if isinstance(p, dict) and p.get("telegram") == from_id:      # only the people it serves get an answer
                        self.tg.call("sendMessage", {"chat_id": from_id, "text": L.tr(TEXT["start"], L.choose(p.get("lang")))}, timeout=10)
                        return

    def poll_once(self, timeout=25):
        d = self.tg.call("getUpdates", {"offset": self.store.offset, "timeout": timeout, "allowed_updates": ["message", "callback_query"]},
                         timeout=timeout + 10)
        if not d.get("ok"):
            return False
        self.last_poll = self.now()
        for u in d.get("result") or []:
            if isinstance(u, dict) and isinstance(u.get("update_id"), int):
                self.store.offset = max(self.store.offset, u["update_id"] + 1)
                try:
                    self.on_update(u)
                except Exception as e:           # one odd update must not stop the loop
                    print(f"confirmer: update skipped ({type(e).__name__})", flush=True)
        self.store.save()
        return True

    def poll_forever(self, stop):
        back = 1
        while not stop.is_set():
            if self.poll_once():
                back = 1
            else:
                stop.wait(back)
                back = min(back * 2, 60)


def make_handler(svc):
    class H(http.server.BaseHTTPRequestHandler):
        server_version, sys_version = "confirmer", ""

        def log_message(self, fmt, *a):          # no access log: the audit log says what matters, without paths full of ids
            pass

        def reply(self, code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def gate(self):
            """The stack's name, or None after an answer was sent. Address first (403), then the throttle (429), then the token (401)."""
            ip = self.client_address[0]
            if not svc.allowed_ip(ip):
                self.reply(403, {"error": "forbidden"})
                return None
            if svc.auth_blocked(ip):
                self.reply(429, {"error": "too_many_failures"})
                return None
            stack = svc.stack_of(self.headers.get("Authorization"))
            if not stack:
                svc.auth_fail(ip)
                svc.store.audit("auth_failed", None, "401", ip=ip)
                self.reply(401, {"error": "unauthorized"})
                return None
            return stack

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            if path == "/health":
                if not svc.allowed_ip(self.client_address[0]):
                    return self.reply(403, {"error": "forbidden"})
                return self.reply(200, {"ok": True, "telegram": int(svc.now() - svc.last_poll) if svc.last_poll else None})
            stack = self.gate()
            if not stack:
                return
            m = re.fullmatch(r"/request/([A-Za-z0-9_-]{16,32})", path)
            if not m:
                return self.reply(404, {"error": "not_found"})
            self.reply(*svc.get(stack, m.group(1)))

        def do_POST(self):
            path = urllib.parse.urlsplit(self.path).path
            stack = self.gate()
            if not stack:
                return
            m = re.fullmatch(r"/request/([A-Za-z0-9_-]{16,32})/consume", path)
            if m:
                return self.reply(*svc.consume(stack, m.group(1)))
            if path != "/request":
                return self.reply(404, {"error": "not_found"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = -1
            if not 0 < n <= BODY_MAX:
                return self.reply(413 if n > BODY_MAX else 400, {"error": "bad_body"})
            try:
                body = json.loads(self.rfile.read(n))
            except ValueError:
                return self.reply(400, {"error": "bad_body"})
            self.reply(*svc.create(stack, body))

    return H


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def read_token(path=None):
    with open(path or TOKEN_FILE) as f:
        t = f.read().strip()
    if not re.fullmatch(r"[0-9]{5,15}:[A-Za-z0-9_-]{30,64}", t):
        raise ValueError("the bot token file does not hold a Bot API token (digits:letters)")
    return t


def serve(conf_path=None, token_path=None):
    c = load_conf(conf_path)
    bad = conf_problems(c)
    if bad:
        print("confirmer: configuration problems:\n  " + "\n  ".join(bad), file=sys.stderr)
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    store = Store(STATE_DIR)
    svc = Service(c, store, Telegram(read_token(token_path)))
    host, port = c["listen"].rsplit(":", 1)
    srv = Server((host, int(port)), make_handler(svc))
    stop = threading.Event()
    threading.Thread(target=svc.poll_forever, args=(stop,), daemon=True).start()
    store.audit("started", None, f"{len(c['stacks'])} stacks")
    try:
        srv.serve_forever()
    finally:
        stop.set()


def cmd_check(a):
    rc = 0
    try:
        c = load_conf(a.conf)
        for p in conf_problems(c):
            print("problem: " + p)
            rc = 1
        print(f"configuration: {len(c['stacks'])} stack(s), listen {c['listen']}, allow {', '.join(map(str, c['_nets'])) or 'nothing'}")
    except (OSError, ValueError) as e:
        print(f"problem: configuration not readable ({type(e).__name__}: {e})")
        rc = 1
    try:
        t = read_token(a.token)
        print(f"bot token: present, sha256 {sha256(t)[:12]}")
    except (OSError, ValueError) as e:
        print(f"problem: bot token ({type(e).__name__}: {e})")
        rc = 1
    return rc


def cmd_getme(a):
    try:
        t = read_token(a.token)
    except (OSError, ValueError) as e:
        print(f"bot token: {type(e).__name__}: {e}")
        return 1
    d = Telegram(t).call("getMe", {}, timeout=15)
    if not d.get("ok"):
        print(f"getMe failed: {d.get('description', '?')}")
        return 1
    r = d.get("result") or {}
    print(f"bot @{r.get('username')} id {r.get('id')}; token sha256 {sha256(t)[:12]} (compare with the hash of the token you were given)")
    return 0


def cmd_add_stack(a):
    path = a.conf or "/etc/bridgeai-confirmer/confirmer.json"
    if not NAME_OK.fullmatch(a.stack) or not NAME_OK.fullmatch(a.person):
        print("bad stack or person name")
        return 2
    if not re.fullmatch(r"[0-9a-f]{64}", a.token_sha256):
        print("--token-sha256 must be 64 hex characters (confirmer.py stack-token on the Docker host prints it)")
        return 2
    lang = L.normalize(a.lang)
    if not lang:
        print(f"--lang {a.lang}: no language pack for it (there are: {', '.join(sorted(L.available()))})")
        return 2
    try:
        with open(path) as f:
            c = json.load(f)
    except FileNotFoundError:
        c = {"listen": "0.0.0.0:8790", "allow": [], "stacks": {}}
    s = c.setdefault("stacks", {}).setdefault(a.stack, {})
    s["token_sha256"] = a.token_sha256
    s.setdefault("persons", {})[a.person] = {"telegram": a.telegram_id, "lang": lang}
    if a.actions is not None:
        wanted = [x for x in a.actions.split(",") if x]
        if not wanted or any(x not in ACTIONS for x in wanted):
            print(f"--actions: a comma-separated list out of {', '.join(sorted(ACTIONS))}")
            return 2
        s["actions"] = wanted
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(c, f, indent=1)
    os.replace(tmp, path)
    print(f"{a.stack}: person {a.person} ({'telegram' if a.telegram_id else 'web only'}, {lang}); restart the service: systemctl restart bridgeai-confirmer")
    return 0


def cmd_stack_token(a):
    """On the Docker host: a fresh token for one stack, into the master list. Only its hash is printed (the VM needs nothing else)."""
    if not NAME_OK.fullmatch(a.stack) or not NAME_OK.fullmatch(a.person):
        print("bad stack or person name")
        return 2
    with open(a.master) as f:
        m = json.load(f)
    if a.stack not in m.get("stacks", {}):
        print(f"{a.stack} is not in {a.master}'s stacks")
        return 1
    tok = secrets.token_urlsafe(32)
    m["stacks"][a.stack]["confirmer"] = dict(m["stacks"][a.stack].get("confirmer") or {}, token=tok, person=a.person)
    st = os.stat(a.master)
    tmp = a.master + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, st.st_mode & 0o777)
    with os.fdopen(fd, "w") as f:
        json.dump(m, f, indent=2, ensure_ascii=False)
    os.replace(tmp, a.master)
    print(f"{a.stack}: new confirmer token written to {a.master}. On the confirmer VM:\n"
          f"  sudo bridgeai-confirmer add-stack {a.stack} --token-sha256 {sha256(tok)} --person {a.person} --telegram-id <their Telegram user id> --lang <{'|'.join(sorted(L.available()))}>\n"
          "then here: python3 ops/gateways_sync.py")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="confirmer.py", description="out-of-band confirmer (SEC-POL-13)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("serve", "check", "getme"):
        p = sub.add_parser(name)
        p.add_argument("--conf")
        p.add_argument("--token")
    p = sub.add_parser("add-stack")
    p.add_argument("stack")
    p.add_argument("--token-sha256", required=True)
    p.add_argument("--person", required=True)
    p.add_argument("--telegram-id", type=int)
    p.add_argument("--lang", default="en", help="the person's language: the tag of a language pack")
    p.add_argument("--actions")
    p.add_argument("--conf")
    p = sub.add_parser("stack-token")
    p.add_argument("stack")
    p.add_argument("person")
    p.add_argument("--master", default=os.path.join("ops", "gateways.json"))
    a = ap.parse_args(argv)
    if a.cmd == "serve":
        serve(a.conf, a.token)
        return 0
    return {"check": cmd_check, "getme": cmd_getme, "add-stack": cmd_add_stack, "stack-token": cmd_stack_token}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
