#!/usr/bin/env python3
"""Offline checks of the stack side of the confirmer (SEC-POL-13): `gateway web confirmar` and `gateway web produccion` against the REAL confirmer
service (ops/confirmer/confirmer.py) with a fake Telegram Bot API, all on 127.0.0.1. Approved publishes, denied and expired do not, a request
not tapped yet is reused by a rerun (no second message), an approval is spent once, the approval file is ignored when a confirmer is
configured, the weak path is used (and logged) only without one or for a web-only person, and an unreachable confirmer publishes nothing.
Run: python3 -I gateway_confirmer_selftest.py"""
import atexit, contextlib, hashlib, http.server, importlib.util, io, json, os, shutil, socketserver, subprocess, sys, tempfile, threading, time, urllib.parse

tmp = tempfile.mkdtemp(prefix="selftest-gwconfirm-")
atexit.register(shutil.rmtree, tmp, True)
os.environ.update(TMPDIR=tmp, GATEWAYS_CONFIG=f"{tmp}/gw.json", GATEWAY_LOG=f"{tmp}/log.jsonl", AIBRIDGE_PREFS=f"{tmp}/prefs.json",
                  GATEWAY_CONFIRM_STATE=f"{tmp}/confirm-state.json", GATEWAY_PROD_OK=f"{tmp}/.produccion-ok.json", GATEWAY_PROD_LOG=f"{tmp}/.produccion-run.log")
tempfile.tempdir = tmp
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("gw", f"{HERE}/gateway.py")
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
sys.path.insert(0, os.path.join(HERE, "ops", "confirmer"))
import confirmer as cf  # noqa: E402
cf.ECHO = False

fails, n = [], 0


def check(name, got, want):
    global n
    n += 1
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


# ---- a fake Bot API and the real confirmer
class TS(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


sent = []


class TG(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        method = self.path.rsplit("/", 1)[1]
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if method == "sendMessage":
            sent.append(body)
        d = {"ok": True, "result": {"message_id": len(sent)} if method == "sendMessage" else ([] if method == "getUpdates" else True)}
        raw = json.dumps(d).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


tgsrv = TS(("127.0.0.1", 0), TG)
threading.Thread(target=tgsrv.serve_forever, daemon=True).start()
TOKEN = "stack-token-" + "q" * 30
PERSON = 4242
cconf = {"listen": "127.0.0.1:0", "allow": ["127.0.0.1/32"], "per_hour": 50, "pending_max": 5,
         "stacks": {"stack-a": {"token_sha256": hashlib.sha256(TOKEN.encode()).hexdigest(),
                                "persons": {"owner": {"telegram": PERSON, "lang": "es"}, "webby": {"telegram": None, "lang": "es"}}}}}
json.dump(cconf, open(f"{tmp}/confirmer.json", "w"))
os.makedirs(f"{tmp}/cstate")
store = cf.Store(f"{tmp}/cstate")
svc = cf.Service(cf.load_conf(f"{tmp}/confirmer.json"), store, cf.Telegram("123456:" + "B" * 35, api=f"http://127.0.0.1:{tgsrv.server_address[1]}"))
csrv = cf.Server(("127.0.0.1", 0), cf.make_handler(svc))
threading.Thread(target=csrv.serve_forever, daemon=True).start()
CURL = f"http://127.0.0.1:{csrv.server_address[1]}"


def tap(yes=True, who=PERSON):
    """The person's tap on the newest message's button, through the confirmer's own Telegram handling."""
    rid = sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":", 1)[1]
    svc.on_update({"update_id": 1, "callback_query": {"id": "q", "from": {"id": who}, "data": ("a:" if yes else "d:") + rid}})
    return rid


def tap_soon(yes=True, delay=0.3):
    """Tap from another thread while the gateway is polling (the real order of events)."""
    def go():
        time.sleep(delay)
        tap(yes)
    threading.Thread(target=go, daemon=True).start()


gw.CONFIRM_POLL = 0.05

# ---- a site with a preview: bare origin with main (production) and dev (preview)
BASE_ENV = dict(os.environ, GIT_AUTHOR_NAME="E", GIT_AUTHOR_EMAIL="e@x", GIT_COMMITTER_NAME="E", GIT_COMMITTER_EMAIL="e@x")


def G(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, env=BASE_ENV)


origin, seed, W = f"{tmp}/origin.git", f"{tmp}/seed", f"{tmp}/work/site"
G("init", "-q", "--bare", "-b", "main", origin)
G("clone", "-q", origin, seed)
open(f"{seed}/index.html", "w").write("<p>old</p>\n")
G("add", "-A", cwd=seed); G("commit", "-q", "-m", "seed", cwd=seed); G("push", "-q", "origin", "main", cwd=seed); G("push", "-q", "origin", "main:dev", cwd=seed)
rev = lambda b: G(f"--git-dir={origin}", "rev-parse", b).stdout.strip()


def pget(url, timeout=25):
    host = url.split("//", 1)[1].split("/", 1)[0]
    br = "dev" if host.startswith("dev.") else "main"
    path = urllib.parse.unquote(url.split(host + "/", 1)[1].split("?", 1)[0])
    for cand in ([path + "index.html"] if path == "" or path.endswith("/") else [path, path + ".html"]):
        r = subprocess.run(["git", f"--git-dir={origin}", "show", f"{br}:{cand}"], capture_output=True)
        if r.returncode == 0:
            return 200, r.stdout
    return 404, b""


gw.web_get, gw.WEB_POLL, gw.WEB_WAIT = pget, 0.05, 20
WEB = {"repo": origin, "url": "https://dev.site.test/", "branch": "dev", "prod_branch": "main", "prod_url": "https://site.test/", "dir": W}


def setconf(confirmer=True, person="owner", url=None):
    c = {"web": WEB}
    if confirmer:
        c["confirmer"] = {"url": url or CURL, "token": TOKEN, "person": person}
    json.dump(c, open(gw.CONF, "w"))


def run(*a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = getattr(gw, "cmd_" + a[0])(list(a[1:]))
    return rc, buf.getvalue()


def change(text):
    open(f"{W}/index.html", "w").write(f"<p>{text}</p>\n")
    return run("web", "publicar", text)


def logs():
    return [json.loads(l) for l in open(os.environ["GATEWAY_LOG"])] if os.path.exists(os.environ["GATEWAY_LOG"]) else []


setconf()
run("web")                                        # clones
rc, out = change("new one")
check("publicar goes to the preview and, with a confirmer, says the ✅ comes from the CONFIRMER bot", (rc, "CONFIRMER bot" in out), (0, True))
main0 = rev("main")

# ---- approved: the person's ✅ publishes exactly the version in the message
tap_soon(True)
rc, out = run("web", "produccion")
check("approved: production moves to the preview commit and the public site is verified", (rc, rev("main") == rev("dev"), "Published and verified live" in out), (0, True, True))
check("approved: the message names the site and the exact version", ("https://site.test/" in sent[-1]["text"], rev("dev")[:7] in sent[-1]["text"]), (True, True))
check("approved: the gateway says the confirmation went to the person through the other bot", "ANOTHER bot" in out, True)
check("approved: logged as the strong path", any(l.get("action") == "produccion" and l.get("confirm") == "confirmer" for l in logs()), True)
st = [r for r in store.reqs.values()]
check("approved: the confirmer's request is consumed (spent once)", st[-1]["status"], "consumed")

# ---- the approval file is no yes when a confirmer is configured
change("new two")
main1 = rev("main")
json.dump({"at": int(time.time())}, open(gw.PROD_OK, "w"))   # what a bot could forge in its own folder
nsent = len(sent)
gw.CONFIRM_WAIT = 0.3
rc, out = run("web", "produccion")
check("forged file: ignored with a confirmer, nothing published, the person is asked instead", (rc, rev("main") == main1, len(sent) == nsent + 1), (1, True, True))
check("waiting: says the person has not tapped yet and to run it again (no new message)", ("has not tapped" in out, "they get no other message" in out), (True, True))

# ---- rerun reuses the same request (one message), then the tap publishes
tap_soon(True, 0.2)
gw.CONFIRM_WAIT = 10
rc, out = run("web", "produccion")
check("rerun: the same request is reused (no second message) and the tap publishes", (rc, len(sent) == nsent + 1, rev("main") == rev("dev"), "still waiting for that same request" in out), (0, True, True, True))

# ---- denied
change("new three")
main2 = rev("main")
tap_soon(False)
rc, out = run("web", "produccion")
check("denied: ❌ publishes nothing and says so", (rc, rev("main") == main2, "tapped ❌" in out), (1, True, True))

# ---- the version changed after the request: a new request, the old approval does not carry over
gw.CONFIRM_WAIT = 0.2
rc, out = run("web", "produccion")                # asks for the current dev commit, nobody taps
first = sent[-1]
change("new four")
nsent = len(sent)
tap_soon(True, 0.2)
gw.CONFIRM_WAIT = 10
rc, out = run("web", "produccion")
check("a new version needs a new request: a second message, bound to the new commit", (len(sent), rev("dev")[:7] in sent[-1]["text"], rev("dev")[:7] in first["text"]), (nsent + 1, True, False))
check("…and that approval publishes it", (rc, rev("main") == rev("dev")), (0, True))

# ---- expired
change("new five")
main3 = rev("main")
gw.CONFIRM_WAIT = 0.2
run("web", "produccion")
rid = sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":", 1)[1]
store.reqs[rid]["expires"] = time.time() - 1       # ten minutes later
rc, out = run("web", "produccion")
check("expired: an old request is not reused, a new one is asked; nothing published", (rc, rev("main") == main3, sent[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].endswith(rid)), (1, True, False))
tap(True, who=PERSON + 1)                          # another Telegram user taps
gw.CONFIRM_WAIT = 0.2
rc, out = run("web", "produccion")
check("wrong person: a tap from someone else approves nothing", (rc, rev("main") == main3), (1, True))

# ---- replay: an approved request that was consumed cannot be used again through the state file
gw.CONFIRM_WAIT = 10
tap_soon(True, 0.1)
rc, out = run("web", "produccion")
check("published after the right person's tap", (rc, rev("main") == rev("dev")), (0, True))
consumed = [r for r in store.reqs.values() if r["status"] == "consumed"][-1]
change("new six")
main4 = rev("main")
json.dump({"web_produccion": {"id": consumed["id"], "digest": consumed["summary_sha256"]}}, open(os.environ["GATEWAY_CONFIRM_STATE"], "w"))
gw.CONFIRM_WAIT = 0.2
rc, out = run("web", "produccion")
check("replay: pointing the state file at a spent approval publishes nothing", (rc, rev("main") == main4), (1, True))
code, d = gw.gate_call({"url": CURL, "token": TOKEN}, "POST", f"/request/{consumed['id']}/consume")
check("replay: the confirmer refuses to consume a spent approval again", (code, d.get("status")), (409, "consumed"))

# ---- gateway web confirmar (the circuit test, action "prueba")
nsent = len(sent)
tap_soon(True, 0.2)
gw.CONFIRM_WAIT = 10
rc, out = run("web", "confirmar", "test the circuit")
check("web confirmar: ✅ is exit 0 and APPROVED", (rc, out.startswith("I asked") and "APPROVED: " in out and "NOT APPROVED" not in out, len(sent)), (0, True, nsent + 1))
tap_soon(False, 0.2)
rc, out = run("web", "confirmar", "another test")
check("web confirmar: ❌ is exit 1", (rc, "NOT APPROVED" in out), (1, True))
rc, out = run("web", "confirmar", "no answer", "--espera", "0")
check("web confirmar: no tap within --espera is exit 1 and says to run it again", (rc, "run the same again" in out), (1, True))
nlong = len(sent)
outcome, msg = gw.confirm_ask("prueba", "z" * 500, wait=0)
check("confirm_ask: a text the person could not read whole is not asked", (outcome, "too long" in msg, len(sent)), ("error", True, nlong))
outcome, msg = gw.confirm_ask("rm_rf", "delete everything", wait=0)
check("an action outside the confirmer's catalogue is refused by the confirmer", (outcome, "did not accept" in msg), ("error", True))
rc, out = run("web", "confirmar", "a", "b")
check("web confirmar: two texts is a usage line", rc, 2)
setconf(confirmer=True)
json.dump({"confirmer": json.load(open(gw.CONF))["confirmer"]}, open(gw.CONF, "w"))   # a stack with no site at all
tap_soon(True, 0.2)
rc, out = run("web", "confirmar")
check("web confirmar works on a stack without a website", (rc, "APPROVED: " in out and "NOT APPROVED" not in out), (0, True))
setconf()

# ---- web-only person: confirmer refuses, the weak path stays for them (logged)
setconf(person="webby")
change("new seven")
main5 = rev("main")
if os.path.exists(gw.PROD_OK):
    os.unlink(gw.PROD_OK)
rc, out = run("web", "produccion")
check("web-only without /produccion: refused with the old explanation, nothing published", (rc, "/produccion" in out, rev("main") == main5), (1, True, True))
json.dump({"at": int(time.time())}, open(gw.PROD_OK, "w"))
rc, out = run("web", "produccion")
check("web-only with /produccion: published through the weak path, said and logged", (rc, rev("main") == rev("dev"), "passkey" in out,
      any(l.get("confirm") == "weak-file" and l.get("why") == "web_only" for l in logs())), (0, True, True, True))

# ---- no confirmer configured: the old file path, logged as weak
setconf(confirmer=False)
change("new eight")
main6 = rev("main")
rc, out = run("web", "produccion")
check("no confirmer, no file: refused as before", (rc, "/produccion" in out, rev("main") == main6), (1, True, True))
json.dump({"at": int(time.time())}, open(gw.PROD_OK, "w"))
rc, out = run("web", "produccion")
check("no confirmer, with the file: published, the file spent, logged as the weak path",
      (rc, rev("main") == rev("dev"), os.path.exists(gw.PROD_OK), any(l.get("confirm") == "weak-file" and l.get("why") == "no confirmer configured" for l in logs())),
      (0, True, False, True))
rc, out = run("web", "confirmar", "x")
check("web confirmar without a confirmer: says so, exit 2", (rc, "has no confirmer" in out), (2, True))

# ---- a stack token the confirmer no longer accepts: said at once, nothing published
json.dump({"web": WEB, "confirmer": {"url": CURL, "token": "revoked-" + "r" * 30, "person": "owner"}}, open(gw.CONF, "w"))
gw.CONFIRM_WAIT = 10
t0 = time.time()
rc, out = run("web", "confirmar", "x")
check("a refused token: exit 1 at once, says the confirmer refused this bot", (rc, "did not accept" in out and "401" in out, time.time() - t0 < 5), (1, True, True))
svc.fails.clear()

# ---- an unreachable confirmer publishes nothing (no fallback to the file)
setconf(url="http://127.0.0.1:9")
change("new nine")
main7 = rev("main")
json.dump({"at": int(time.time())}, open(gw.PROD_OK, "w"))
rc, out = run("web", "produccion")
check("confirmer down: nothing published, even with the file; says the confirmer does not answer", (rc, rev("main") == main7, "does not answer" in out), (1, True, True))
check("a bad confirmer entry (short token) counts as none", (json.dump({"confirmer": {"url": CURL, "token": "short", "person": "owner"}}, open(gw.CONF, "w")), gw.confirmer_conf())[1], None)

# ---- nothing secret in the gateway log
raw = open(os.environ["GATEWAY_LOG"]).read()
check("the gateway log never holds the stack token", TOKEN in raw, False)

csrv.shutdown(); tgsrv.shutdown()
print(f"gateway_confirmer selftest: {n - len(fails)}/{n} passed")
for f in fails:
    print("FAIL " + f)
sys.exit(1 if fails else 0)
