#!/usr/bin/env python3
"""Offline checks of the confirmer (SEC-POL-13): request lifecycle, single use, wrong person, expiry, replay, bearer and source address,
rate limits, web-only people, a person who never started the bot, the audit log (no summary, no token). A fake Telegram Bot API on 127.0.0.1
stands in for Telegram. Run: python3 -I confirmer_selftest.py"""
import hashlib, http.server, json, os, shutil, socketserver, subprocess, sys, tempfile, threading, urllib.error, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import confirmer as cf  # noqa: E402
cf.ECHO = False
EN, ES = (cf.L.data("ops.confirmer.confirmer_selftest", code) for code in ("en", "es"))   # what the person reads, per language

tmp = tempfile.mkdtemp(prefix="selftest-confirmer-")
fails, n = [], 0


def check(name, got, want):
    global n
    n += 1
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


# ---- a fake Bot API: records every call, answers getUpdates from a queue
class FakeTG:
    def __init__(self):
        self.calls, self.updates, self.fail_send = [], [], None
        self.lock = threading.Lock()

    def handler(self):
        fake = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                _, token, method = self.path.split("/", 2)
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                with fake.lock:
                    fake.calls.append((token, method, body))
                    if method == "sendMessage" and fake.fail_send:
                        code, d = fake.fail_send, {"ok": False, "error_code": fake.fail_send, "description": "Forbidden: bot can't initiate conversation"}
                    elif method == "sendMessage":
                        code, d = 200, {"ok": True, "result": {"message_id": 100 + len(fake.calls)}}
                    elif method == "getUpdates":
                        code, d = 200, {"ok": True, "result": fake.updates}
                        fake.updates = []
                    else:
                        code, d = 200, {"ok": True, "result": True}
                raw = json.dumps(d).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
        return H


class TS(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


fake = FakeTG()
tgsrv = TS(("127.0.0.1", 0), fake.handler())
threading.Thread(target=tgsrv.serve_forever, daemon=True).start()
BOT = "123456:" + "A" * 35
api = f"http://127.0.0.1:{tgsrv.server_address[1]}"

TOK_A, TOK_B = "tok-a-" + "x" * 30, "tok-b-" + "y" * 30
PERSON_TG, OTHER_TG = 111111, 222222
conf_obj = {"listen": "127.0.0.1:0", "allow": ["127.0.0.1/32"], "per_hour": 6, "pending_max": 3,
            "stacks": {"stack-a": {"token_sha256": hashlib.sha256(TOK_A.encode()).hexdigest(),
                                   "persons": {"owner": {"telegram": PERSON_TG, "lang": "es"}, "webby": {"telegram": None, "lang": "en"}}},
                       "stack-b": {"token_sha256": hashlib.sha256(TOK_B.encode()).hexdigest(), "persons": {"bee": {"telegram": OTHER_TG, "lang": "ru"}},
                                   "actions": ["prueba"]}}}
cpath = os.path.join(tmp, "confirmer.json")
json.dump(conf_obj, open(cpath, "w"))
c = cf.load_conf(cpath)
check("the example-like configuration has no problems", cf.conf_problems(c), [])

clock = [1_000_000.0]
now = lambda: clock[0]
os.makedirs(os.path.join(tmp, "state"))
store = cf.Store(os.path.join(tmp, "state"), now=now)
svc = cf.Service(c, store, cf.Telegram(BOT, api=api), now=now)
srv = cf.Server(("127.0.0.1", 0), cf.make_handler(svc))
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_address[1]}"


def call(method, path, body=None, token=TOK_A, url=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = "Bearer " + token
    req = urllib.request.Request((url or base) + path, data=json.dumps(body).encode() if body is not None else None, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def tap(rid, yes=True, who=PERSON_TG):
    fake.updates = [{"update_id": len(fake.calls) + 1000, "callback_query": {"id": "cq1", "from": {"id": who}, "data": ("a:" if yes else "d:") + rid}}]
    svc.poll_once(timeout=0)


SUM = "Site: https://site.test/\nCommit: abc1234 (2 change(s)): new photo"
digest = hashlib.sha256(SUM.encode()).hexdigest()

# ---- lifecycle: create -> message with buttons -> approve -> consume once
code, r = call("POST", "/request", {"action": "web_produccion", "stack": "stack-a", "person_id": "owner", "summary": SUM})
check("create: 201 pending with the summary's hash", (code, r.get("status"), r.get("summary_sha256")), (201, "pending", digest))
rid = r["id"]
sent = [b for t, m, b in fake.calls if m == "sendMessage"]
check("create: one message to the bound person's Telegram id", (len(sent), sent[-1]["chat_id"]), (1, PERSON_TG))
kb = sent[-1]["reply_markup"]["inline_keyboard"][0]
check("create: ✅ and ❌ buttons carry the request id, under 64 bytes", ([b["callback_data"] for b in kb], all(len(b["callback_data"].encode()) <= 64 for b in kb)),
      (["a:" + rid, "d:" + rid], True))
check("create: the action label is the service's own words, the summary is shown as the assistant's detail",
      (ES["action_words"] in sent[-1]["text"], ES["detail"] in sent[-1]["text"], "abc1234" in sent[-1]["text"]), (True, True, True))
check("create: the bot token is used only in the Bot API path", all(t == "bot" + BOT for t, _, _ in fake.calls), True)
code, r = call("GET", f"/request/{rid}")
check("status: pending before any tap", (code, r.get("status")), (200, "pending"))
code, r = call("POST", f"/request/{rid}/consume")
check("consume: refused while pending", (code, r.get("error")), (409, "not_approved"))

tap(rid, yes=True, who=OTHER_TG)
check("wrong person: a tap from another Telegram user changes nothing", call("GET", f"/request/{rid}")[1]["status"], "pending")
answers = [b for t, m, b in fake.calls if m == "answerCallbackQuery"]
check("wrong person: told the button is not for them", answers[-1]["text"], ES["notyou"])

tap(rid, yes=True)
check("approve: the bound person's tap approves", call("GET", f"/request/{rid}")[1]["status"], "approved")
edits = [b for t, m, b in fake.calls if m == "editMessageText"]
check("approve: the message is edited (buttons gone) and says approved", (len(edits), edits[-1]["text"].startswith("✅")), (1, True))
tap(rid, yes=False)
check("single use: a second tap (even ❌) after the decision changes nothing", call("GET", f"/request/{rid}")[1]["status"], "approved")
code, r = call("GET", f"/request/{rid}", token=TOK_B)
check("isolation: another stack's token cannot see the request", code, 404)
code, r = call("POST", f"/request/{rid}/consume", token=TOK_B)
check("isolation: another stack cannot consume it", code, 404)
code, r = call("POST", f"/request/{rid}/consume")
check("consume: the approved request is consumed once", (code, r.get("status")), (200, "consumed"))
code, r = call("POST", f"/request/{rid}/consume")
check("replay: consuming the same approval again is refused", (code, r.get("status")), (409, "consumed"))

# ---- deny
code, r = call("POST", "/request", {"action": "web_produccion", "summary": "x"})
check("create: person_id may be left out only on a one-person stack (this one has two)", (code, r.get("error")), (400, "unknown_person"))
code, r = call("POST", "/request", {"action": "web_produccion", "person_id": "owner", "summary": "another"})
rid2 = r["id"]
tap(rid2, yes=False)
check("deny: ❌ makes it denied", call("GET", f"/request/{rid2}")[1]["status"], "denied")
check("deny: a denied request cannot be consumed", call("POST", f"/request/{rid2}/consume")[0], 409)

# ---- expiry
code, r = call("POST", "/request", {"action": "prueba", "person_id": "owner", "summary": "expires", "ttl_s": 60})
rid3 = r["id"]
check("expiry: the request carries its own end", r["expires"], int(clock[0] + 60))
clock[0] += 61
check("expiry: past its end it is expired", call("GET", f"/request/{rid3}")[1]["status"], "expired")
tap(rid3, yes=True)
check("expiry: a tap after the end does not approve", call("GET", f"/request/{rid3}")[1]["status"], "expired")
code, r = call("POST", "/request", {"action": "prueba", "person_id": "owner", "summary": "approved late", "ttl_s": 60})
rid4 = r["id"]
tap(rid4)
clock[0] += 61
code, r = call("POST", f"/request/{rid4}/consume")
check("expiry: an approval not consumed before the end is dead", (code, r.get("status")), (409, "expired"))
check("expiry: default ttl is 10 minutes", (lambda r: r[1]["expires"] - int(clock[0]))(call("POST", "/request", {"action": "prueba", "person_id": "owner", "summary": "def"})), 600)
check("ttl: above ttl_max refused", call("POST", "/request", {"action": "prueba", "person_id": "owner", "summary": "x", "ttl_s": 5000})[0], 400)

# ---- validation
check("unknown action refused", call("POST", "/request", {"action": "rm_rf", "person_id": "owner", "summary": "x"})[1].get("error"), "unknown_action")
check("an action outside the stack's own list refused", call("POST", "/request", {"action": "web_produccion", "summary": "x"}, token=TOK_B)[1].get("error"), "unknown_action")
check("a body naming another stack is refused", call("POST", "/request", {"action": "prueba", "stack": "stack-b", "person_id": "owner", "summary": "x"})[0], 403)
check("a person who is not the stack's is refused", call("POST", "/request", {"action": "prueba", "person_id": "bee", "summary": "x"})[1].get("error"), "unknown_person")
check("empty summary refused", call("POST", "/request", {"action": "prueba", "person_id": "owner", "summary": "\x00 \x01"})[1].get("error"), "bad_summary")
code, r = call("POST", "/request", {"action": "prueba", "person_id": "webby", "summary": "x"})
check("web-only person: 409 web_only with a clear message, nothing sent", (code, r.get("error"), "passkey" in r.get("message", "")), (409, "web_only", True))
check("clean_summary: control and bidi characters go, nothing is cut", (cf.clean_summary("a\x1b[31m‮b\nc"), len(cf.clean_summary("z" * 999))), ("a [31m b\nc", 999))


# ---- a person who never pressed Start on the confirmer bot
fake.fail_send = 403
code, r = call("POST", "/request", {"action": "prueba", "person_id": "owner", "summary": "no start yet"})
check("never started: 502 person_not_started, says to press Start, keeps no request", (code, r.get("error"), "Start" in r.get("message", "")), (502, "person_not_started", True))
fake.fail_send = None

# ---- rate limits per stack
clock[0] += 4000
for i in range(3):
    call("POST", "/request", {"action": "prueba", "person_id": "owner", "summary": f"r{i}"})
check("rate: a 4th open request of the same stack is refused", call("POST", "/request", {"action": "prueba", "person_id": "owner", "summary": "r3"})[0], 429)
check("rate: another stack is not affected", call("POST", "/request", {"action": "prueba", "summary": "alone"}, token=TOK_B)[0], 201)
clock[0] += 700                                      # the three expire: no longer open, but still in the hour
for i in range(3):
    call("POST", "/request", {"action": "prueba", "person_id": "owner", "summary": f"s{i}"})
check("rate: per_hour caps the stack (6 in the hour)", call("POST", "/request", {"action": "prueba", "person_id": "owner", "summary": "s3"})[0], 429)

# ---- bearer and source address
check("bearer: no token is 401", call("GET", f"/request/{rid}", token=None)[0], 401)
check("bearer: a wrong token is 401", call("GET", f"/request/{rid}", token="nope-" + "z" * 30)[0], 401)
for _ in range(cf.AUTH_FAILS):
    call("GET", f"/request/{rid}", token="nope-" + "z" * 30)
check("bearer: after many failures the address is throttled, even with a good token", call("GET", f"/request/{rid}")[0], 429)
svc.fails.clear()
import ipaddress  # noqa: E402
c2 = dict(c, _nets=[ipaddress.ip_network("10.0.0.0/8")])
svc2 = cf.Service(c2, store, cf.Telegram(BOT, api=api), now=now)
srv2 = cf.Server(("127.0.0.1", 0), cf.make_handler(svc2))
threading.Thread(target=srv2.serve_forever, daemon=True).start()
url2 = f"http://127.0.0.1:{srv2.server_address[1]}"
check("subnet: a source outside 'allow' is 403 even with a good token", call("GET", f"/request/{rid}", url=url2)[0], 403)
check("subnet: health is 403 too from outside", call("GET", "/health", url=url2, token=None)[0], 403)
check("subnet: allowed_ip knows v4, v4-mapped v6, and refuses garbage",
      (svc2.allowed_ip("10.1.2.3"), svc2.allowed_ip("::ffff:10.1.2.3"), svc2.allowed_ip("198.51.100.7"), svc2.allowed_ip("x")), (True, True, False, False))
check("health: answers from an allowed address without a token", call("GET", "/health", token=None)[0], 200)

# ---- /start from a known person gets the short explanation; from a stranger, nothing
before = len([1 for t, m, b in fake.calls if m == "sendMessage"])
fake.updates = [{"update_id": 9001, "message": {"chat": {"type": "private", "id": PERSON_TG}, "from": {"id": PERSON_TG}, "text": "/start"}},
                {"update_id": 9002, "message": {"chat": {"type": "private", "id": 333}, "from": {"id": 333}, "text": "/start"}}]
svc.poll_once(timeout=0)
after = [b for t, m, b in fake.calls if m == "sendMessage"][before:]
check("start: only the known person gets an answer", [b["chat_id"] for b in after], [PERSON_TG])
check("offset: getUpdates moves past what it read", store.offset, 9003)

# ---- persistence and audit
store.save()
st2 = cf.Store(os.path.join(tmp, "state"), now=now)
check("persistence: requests and offset survive a restart", (rid in st2.reqs, st2.reqs[rid]["status"], st2.offset), (True, "consumed", 9003))
raw_state = open(os.path.join(tmp, "state", "state.json")).read()
check("state: no summary text is stored", ("abc1234" in raw_state, "new photo" in raw_state), (False, False))
check("state: the file is 0600", oct(os.stat(os.path.join(tmp, "state", "state.json")).st_mode & 0o777), "0o600")
audit = open(os.path.join(tmp, "state", "audit.log")).read()
events = [json.loads(l)["event"] for l in audit.splitlines()]
check("audit: requested, decided, consumed, refusals and failures are logged",
      all(e in events for e in ("requested", "decided", "consumed", "consume_refused", "callback_wrong_person", "refused", "send_failed", "auth_failed", "expired")), True)
check("audit: never the summary, a token or a Telegram id", any(s in audit for s in ("abc1234", "new photo", TOK_A, BOT, str(PERSON_TG), str(OTHER_TG))), False)

# ---- configuration checks and the operator commands
bad = cf.load_conf(cpath)
bad["_nets"] = []
bad["stacks"]["stack-b"]["token_sha256"] = bad["stacks"]["stack-a"]["token_sha256"]
probs = cf.conf_problems(bad)
check("check: empty allow and a shared token are reported", (any("allow" in p for p in probs), any("share one token" in p for p in probs)), (True, True))
open(os.path.join(tmp, "bot.token"), "w").write(BOT + "\n")
check("read_token: a Bot API token is accepted", cf.read_token(os.path.join(tmp, "bot.token")), BOT)
open(os.path.join(tmp, "bad.token"), "w").write("hello")
try:
    cf.read_token(os.path.join(tmp, "bad.token"))
    check("read_token: garbage refused", "accepted", "refused")
except ValueError:
    pass
clock[0] += 3601      # past the hourly limit the checks above used up
# ---- the person sees all they approve: a longer text is refused, never cut
before_long = len([1 for t, m, b in fake.calls if m == "sendMessage"])
code, r = call("POST", "/request", {"action": "prueba", "person_id": "owner", "summary": "z" * cf.SUMMARY_MAX + " and delete everything"})
check("too long: refused with the limit in the message, nothing sent to the person",
      (code, r.get("error"), str(cf.SUMMARY_MAX) in r.get("message", ""), len([1 for t, m, b in fake.calls if m == "sendMessage"])), (400, "summary_too_long", True, before_long))

# ---- releasing held work is opt-in per stack
for act in ("release_delete", "release_restart", "release_data_out"):
    check(f"{act}: known to the catalogue in every language",
          (act in cf.ACTIONS, [lg for lg in ("es", "ru") if cf.ACTIONS.get(act) not in cf.L.catalog(lg)]), (True, []))
    check(f"{act}: refused for a stack that does not list it", call("POST", "/request", {"action": act, "person_id": "owner", "summary": "x"})[1].get("error"), "unknown_action")
svc.c["stacks"]["stack-a"]["actions"] = ["release_delete"]
code, r = call("POST", "/request", {"action": "release_delete", "person_id": "owner", "summary": "delete the test folder"})
check("release_delete: accepted for a stack that lists it", (code, r.get("status")), (201, "pending"))
rid5 = r["id"]
g = call("GET", f"/request/{rid5}")[1]
check("times: when it was asked, and no decision yet", (g.get("created"), g.get("decided", "missing")), (int(clock[0]), None))
asked_at = int(clock[0])
clock[0] += 30
tap(rid5)
g = call("GET", f"/request/{rid5}")[1]
check("times: when the person answered", (g.get("created"), g.get("decided")), (asked_at, asked_at + 30))
call("POST", f"/request/{rid5}/consume")
del svc.c["stacks"]["stack-a"]["actions"]

master = os.path.join(tmp, "gateways.json")
json.dump({"hosts": {}, "stacks": {"stack-a": {"gpu": []}}}, open(master, "w"))
os.chmod(master, 0o600)
import contextlib, io  # noqa: E402
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = cf.main(["stack-token", "stack-a", "owner", "--master", master])
m = json.load(open(master))
tok = m["stacks"]["stack-a"]["confirmer"]["token"]
check("stack-token: writes {token, person} into the master and prints only the hash",
      (rc, m["stacks"]["stack-a"]["confirmer"]["person"], tok in buf.getvalue(), hashlib.sha256(tok.encode()).hexdigest() in buf.getvalue()), (0, "owner", False, True))
check("stack-token: the master keeps its 0600 mode", oct(os.stat(master).st_mode & 0o777), "0o600")
vm_conf = os.path.join(tmp, "vm.json")
with contextlib.redirect_stdout(io.StringIO()):
    rc = cf.main(["add-stack", "stack-a", "--token-sha256", hashlib.sha256(tok.encode()).hexdigest(), "--person", "owner", "--telegram-id", "555", "--conf", vm_conf])
v = json.load(open(vm_conf))
check("add-stack: a fresh VM configuration gets the stack and the person, 0600", (rc, v["stacks"]["stack-a"]["persons"]["owner"]["telegram"], oct(os.stat(vm_conf).st_mode & 0o777)), (0, 555, "0o600"))
v["allow"] = ["198.51.100.10/32"]
json.dump(v, open(vm_conf, "w"))
check("add-stack + allow: the result passes the check", cf.conf_problems(cf.load_conf(vm_conf)), [])
base = ["add-stack", "stack-a", "--token-sha256", hashlib.sha256(tok.encode()).hexdigest(), "--person", "owner", "--telegram-id", "555", "--conf", vm_conf]
with contextlib.redirect_stdout(io.StringIO()):
    rc = cf.main(base + ["--actions", "prueba,release_delete"])
check("add-stack --actions: the stack gets exactly that list", (rc, json.load(open(vm_conf))["stacks"]["stack-a"].get("actions")), (0, ["prueba", "release_delete"]))
with contextlib.redirect_stdout(io.StringIO()):
    rc = cf.main(base + ["--actions", "rm_rf"])
check("add-stack --actions: an unknown action is refused and the list stays", (rc, json.load(open(vm_conf))["stacks"]["stack-a"].get("actions")), (2, ["prueba", "release_delete"]))

# ---- a person with no language set, or one no pack exists for, reads English
fake_r = {"id": "abcdefgh12345678", "stack": "stack-a", "person": "owner", "action": "web_produccion", "created": 0.0, "expires": 600.0}
for setting in ({}, {"lang": "xx"}):
    text = cf.render({"stacks": {"stack-a": {"persons": {"owner": dict(setting, telegram=PERSON_TG)}}}}, fake_r, "x")[0]
    check(f"no usable language ({setting}): the request is in English", (EN["action_words"] in text, EN["detail"] in text), (True, True))
v = json.load(open(vm_conf))      # as it is now, the stack's "actions" list included
with contextlib.redirect_stdout(io.StringIO()) as buf:
    rc = cf.main(["add-stack", "stack-a", "--token-sha256", "0" * 64, "--person", "owner", "--lang", "not a tag", "--conf", vm_conf])
check("add-stack: a language there is no pack for is refused, nothing written", (rc, json.load(open(vm_conf))), (2, v))
with contextlib.redirect_stdout(io.StringIO()):
    rc = cf.main(["add-stack", "stack-a", "--token-sha256", "0" * 64, "--person", "second", "--conf", vm_conf])
check("add-stack: English when --lang is left out", (rc, json.load(open(vm_conf))["stacks"]["stack-a"]["persons"]["second"]["lang"]), (0, "en"))

# ---- install-confirmer.sh --apply under a scratch root with fake system commands: a copy of the packs that fails keeps the installed ones.
# python3 is faked too, so the installer's own run of this selftest does nothing here.
src, site, fakes = (os.path.join(tmp, x) for x in ("src", "site", "fakes"))
shutil.copytree(HERE, src, ignore=shutil.ignore_patterns("__pycache__"))
aib = HERE if os.path.isfile(os.path.join(HERE, "aibridge_lang.py")) else os.path.dirname(os.path.dirname(HERE))
shutil.copy(os.path.join(aib, "aibridge_lang.py"), src)
shutil.copytree(os.path.join(aib, "locales"), os.path.join(src, "locales"), dirs_exist_ok=True)
with open(os.path.join(src, "install-confirmer.sh"), encoding="utf-8") as f:
    script = f.read()
for d in ("/etc/", "/usr/local/"):
    script = script.replace("=" + d, "=" + site + d).replace(" " + d, " " + site + d)
with open(os.path.join(src, "install-confirmer.sh"), "w", encoding="utf-8") as f:
    f.write(script)
for d in ("etc/systemd/system", "usr/local/sbin"):
    os.makedirs(os.path.join(site, d))
os.makedirs(fakes)
FAKES = {"id": "echo 0", "python3": "exit 0", "systemctl": "exit 0",
         "cp": '[ -z "${FAIL_CP:-}" ] || { echo "cp: no space left on device" >&2; exit 1; }\nexec %s "$@"' % shutil.which("cp"),
         "install": 'n=$#; while [ $n -gt 0 ]; do a=$1; shift; n=$((n - 1)); case "$a" in -o|-g) shift; n=$((n - 1)) ;; *) set -- "$@" "$a" ;; esac; done\n'
                    'exec %s "$@"' % shutil.which("install")}
for name, body in FAKES.items():
    with open(os.path.join(fakes, name), "w") as f:
        f.write("#!/bin/sh\n" + body + "\n")
    os.chmod(os.path.join(fakes, name), 0o755)
installed = os.path.join(site, "usr/local/share/bridgeai-confirmer")


def apply(**extra):
    return subprocess.run(["sh", os.path.join(src, "install-confirmer.sh"), "--apply"], capture_output=True, text=True, timeout=60,
                          env=dict({"PATH": fakes + os.pathsep + os.environ["PATH"], "HOME": tmp}, **extra))


packs = [os.path.join(installed, f) for f in ("aibridge_lang.py", "locales/es/pack.json")]
r = apply()
check("install-confirmer.sh installs the module and the packs", (r.returncode, [os.path.isfile(p) for p in packs]), (0, [True, True]))
os.makedirs(os.path.join(installed, "locales", "xx"), exist_ok=True)
r = apply(FAIL_CP="1")
check("install-confirmer.sh: a failed copy of the packs leaves the installed ones", (r.returncode != 0, [os.path.isfile(p) for p in packs]), (True, [True, True]))
r = apply()
check("install-confirmer.sh: an update replaces the packs whole",
      (r.returncode, os.path.isdir(os.path.join(installed, "locales", "xx")), [os.path.isfile(p) for p in packs]), (0, False, [True, True]))

srv.shutdown(); srv2.shutdown(); tgsrv.shutdown()
shutil.rmtree(tmp, True)
print(f"confirmer selftest: {n - len(fails)}/{n} passed")
for f in fails:
    print("FAIL " + f)
sys.exit(1 if fails else 0)
