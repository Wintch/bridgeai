#!/usr/bin/env python3
"""Offline test of the test wake (waker.py "Test wake", ops/wake/test_wake.py) and of the sentinel's error line (no docker, no Telegram).

Checks: the opt-in ("test_wake": true only), the first allowed id as the chat, a request handled like a Telegram message (nap notice
to that chat, wake("test"), the "waking (test)" and "ready after N s (test)" lines, the ✅, hooks with reason test, a result file with
took_s) without marking a person (no human_ts/last_human, no warm, an always stack's suspension kept); an awake stack answers
already_up and is not touched; refusals (no opt-in, another test running, no bot), stale/malformed/symlinked requests dropped and
removed; a failed boot reported as failed; the CLI's refusals and its wait for the outcome; tg_error_text() gives the HTTP status and
Telegram's description and never the token, and the sentinel logs it.

Run from anywhere:  python3 -I ops/wake/test_wake_selftest.py
"""
import importlib.util, io, json, os, subprocess, sys, tempfile, threading, time, urllib.error
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("waker", os.path.join(HERE, "waker.py"))
w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)
ok = True


def chk(cond, what):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + what, flush=True)


LOG = []
w.log = lambda msg: LOG.append(msg)
w.ops = lambda *a, **k: None
w.mem_available_mb = lambda: 9999
w.CFG = {}
tmp = tempfile.mkdtemp()
w.STATE_DIR = os.path.join(tmp, "state"); os.makedirs(w.STATE_DIR)
TOKEN = "123456789:AAtesttokenvalue_abcdefghijklmnop"
envf = os.path.join(tmp, "bot.env")
open(envf, "w").write(f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_ALLOWED_USERS=42, 7\n")
os.makedirs(os.path.join(tmp, "g", "workdir"))
CONF = {"stacks": [
    {"name": "guest-t", "brain": "guest-t", "persist_dir": os.path.join(tmp, "g", "persist"), "telegram_env": envf, "lang": "es", "test_wake": True},
    {"name": "person", "brain": "person", "persist_dir": os.path.join(tmp, "p", "persist"), "telegram_env": envf, "lang": "es"},
    {"name": "strtrue", "brain": "strtrue", "persist_dir": os.path.join(tmp, "q", "persist"), "telegram_env": envf, "lang": "es", "test_wake": "true"},
]}
UP = {"guest-t": False, "person": False}
w.running = lambda name: UP.get(name, False)


def make(i, fail_start=False):
    s = w.Stack(CONF["stacks"][i], i)
    s.said, s.hooks, s.cleared, s.starts = [], [], [], []
    s.say = lambda chat, text, silent=True: s.said.append((chat, text)) or 1
    s.brain_ready = lambda need_tg=True: UP.get(s.brain, False)
    s.warm = lambda: True
    s.first_on_image = lambda: False
    s.footprint_mb = lambda: 0
    s.quiet = lambda: False
    s.clear_sleep_notes = lambda: s.cleared.append(1)
    s.run_hooks = lambda reason, chat: s.hooks.append((reason, chat))
    s.admit = lambda *a, **k: True
    def start(name):
        s.starts.append(name)
        if fail_start:
            return f"docker start {name} failed: test"
        UP[name] = True
        return ""
    s.start_container = start
    return s


def put(name, req=None, raw=None):
    path = os.path.join(w.STATE_DIR, name + w.TEST_WAKE_SUFFIX)
    with open(path, "w") as f:
        f.write(raw if raw is not None else json.dumps(req))
    return path


def result(name):
    try:
        return json.load(open(os.path.join(w.STATE_DIR, name + w.TEST_WAKE_RESULT_SUFFIX)))
    except (OSError, ValueError):
        return None


def done(timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if w.TEST_WAKE_LOCK.acquire(blocking=False):
            w.TEST_WAKE_LOCK.release()
            return True
        time.sleep(0.05)
    return False


# ---- pure check
NOW = 1_000_000.0
chk(w.test_wake_check({"id": "abcdef0123456789", "ts": NOW - 1}, NOW) == "", "a fresh, well-formed request is accepted")
chk("older" in w.test_wake_check({"id": "abcdef01", "ts": NOW - 301}, NOW), "a request older than 5 min is dropped")
chk("future" in w.test_wake_check({"id": "abcdef01", "ts": NOW + 120}, NOW), "a request from the future is dropped")
chk(all(w.test_wake_check(r, NOW) == "malformed request" for r in
        ({"id": "XYZ", "ts": NOW}, {"id": "abcdef01"}, {"id": "abcdef01", "ts": True}, {"id": "abcdef01", "ts": float("nan")}, [1], None)),
    "malformed requests (bad id, no ts, bool, NaN, not a dict) are dropped")

# ---- opt-in and the chat
g, p, q = make(0), make(1), make(2)
chk(g.test_wake is True and p.test_wake is False and q.test_wake is False, "only \"test_wake\": true opts in (missing or the string \"true\" do not)")
chk(g.tg_first == "42", "the chat is the first allowed id as listed")

# ---- a stack without the opt-in: refused, nothing woken, request removed
path = put("person", {"id": "aaaa0000bbbb1111", "ts": time.time()})
chk(p.test_wake_tick() is False and not os.path.exists(path), "no opt-in: the request is removed")
r = result("person")
chk(r and r["outcome"] == "refused" and r["id"] == "aaaa0000bbbb1111" and p.starts == [] and p.said == [], "...refused in the result, nothing started, nobody told")

# ---- the guest asleep: the Telegram path with reason test
w.TEST_WAKE_LOCK = threading.Lock()
g.always_suspended = True   # a person's /dormir on an always stack: a test must not undo it
LOG.clear()
path = put("guest-t", {"id": "1111222233334444", "ts": time.time()})
chk(g.test_wake_tick() is True and not os.path.exists(path), "opted-in guest asleep: the request is taken and removed")
chk(done(), "the test wake finished")
r = result("guest-t")
chk(r and r["outcome"] == "ready" and isinstance(r.get("took_s"), (int, float)) and r.get("nap_sent") is True, "result: ready with took_s, nap sent")
chk(g.starts == ["guest-t"], "the brain was started through wake()")
chk(g.said and g.said[0][0] == 42 and isinstance(g.said[0][0], int) and g.said[0][1].startswith(w.L.tr(w.NAP_TEXT, "es").split("{")[0]),
    "the nap notice went to the first allowed id (an int, like the sentinel's chat) with NAP_TEXT")
chk([t for c, t in g.said].count("✅ Listo para trabajar.") == 1, "one ✅ after ready")
chk(any("waking (test)" in l for l in LOG) and any(l.startswith("[guest-t] ready after") and l.endswith("(test)") for l in LOG),
    "logged as \"waking (test)\" and \"ready after N s (test)\" (telemetry reads the reason)")
chk(any("TEST wake 1111222233334444" in l for l in LOG), "a TEST wake line with the request id")
chk(g.hooks == [("test", 42)], "hooks run with reason test and the chat")
chk(g.human_ts == 0.0 and g.last_human() is None and "human_ts" not in g.load_state(), "not a person's use: no human_ts, no last_human")
chk(g.always_suspended is True, "an always stack's suspension is not ended by a test")
chk(getattr(g, "wake_why", None) is None and g.cleared == [1], "the 💤 goes like after a message (not a background wake)")

# ---- the guest awake: already up, nothing done
g.said.clear(); g.starts.clear(); g.hooks.clear()
put("guest-t", {"id": "5555666677778888", "ts": time.time()})
g.test_wake_tick(); done()
r = result("guest-t")
chk(r and r["outcome"] == "already_up" and r["id"] == "5555666677778888", "awake: already_up")
chk(g.said == [] and g.starts == [] and g.hooks == [], "...no nap notice, no start, no hooks")

# ---- refusals and drops
UP["guest-t"] = False
w.TEST_WAKE_LOCK.acquire()
put("guest-t", {"id": "9999aaaa9999aaaa", "ts": time.time()})
chk(g.test_wake_tick() is False and result("guest-t")["outcome"] == "refused" and "another" in result("guest-t")["detail"],
    "another test wake running: refused")
w.TEST_WAKE_LOCK.release()
put("guest-t", {"id": "abcdabcdabcdabcd", "ts": time.time() - 600})
chk(g.test_wake_tick() is False and result("guest-t")["outcome"] == "dropped", "a stale request: dropped")
put("guest-t", raw="not json")
chk(g.test_wake_tick() is False and result("guest-t")["outcome"] == "dropped" and not os.path.exists(path), "an unreadable request: dropped and removed")
put("guest-t", raw=" " * (w.TEST_WAKE_MAX_BYTES + 5))
chk(g.test_wake_tick() is False and not os.path.exists(path), "an oversized request: dropped, not read whole")
real = os.path.join(tmp, "real.json"); json.dump({"id": "abcdabcdabcdabcd", "ts": time.time()}, open(real, "w"))
os.symlink(real, path)
chk(g.test_wake_tick() is False and not os.path.lexists(path) and os.path.exists(real), "a symlink is not followed (removed, target kept)")
g.tg_on = False
put("guest-t", {"id": "abcdabcdabcdabce", "ts": time.time()})
chk(g.test_wake_tick() is False and "no Telegram" in result("guest-t")["detail"], "no bot: refused (the path it tests is a Telegram message)")
g.tg_on = True
chk(g.starts == [] and g.said == [], "no refusal or drop started or told anything")

# ---- a failed boot
f = make(0, fail_start=True)
put("guest-t", {"id": "ffff0000ffff0000", "ts": time.time()})
f.test_wake_tick(); chk(done(), "a failing test wake releases the lock")
r = result("guest-t")
chk(r and r["outcome"] == "failed" and r.get("nap_sent") is True, "a failed start: result failed")
chk(any("⚠️" in t for c, t in f.said), "...and the chat gets the usual warning")

# ---- the CLI
cfgp = os.path.join(tmp, "stacks.json"); json.dump(CONF, open(cfgp, "w"))
env = dict(os.environ, WAKE_CONFIG=cfgp, WAKE_STATE_DIR=w.STATE_DIR)
cli = [sys.executable, "-I", os.path.join(HERE, "test_wake.py")]
def run(*args, **kw):
    return subprocess.run(cli + list(args), env=env, capture_output=True, text=True, timeout=60, **kw)
r1 = run("person", "--no-wait")
chk(r1.returncode == 2 and "refused" in r1.stdout and not os.path.exists(os.path.join(w.STATE_DIR, "person.test_wake")), "CLI: a stack without the opt-in is refused, nothing written")
chk(run("nobody").returncode == 2, "CLI: an unknown stack is refused")
r2 = run("guest-t", "--no-wait")
chk(r2.returncode == 0 and os.path.exists(os.path.join(w.STATE_DIR, "guest-t.test_wake")), "CLI --no-wait: the request is written")
chk(run("guest-t", "--no-wait").returncode == 3, "CLI: a second request while one is pending is refused")
os.unlink(os.path.join(w.STATE_DIR, "guest-t.test_wake"))
UP["guest-t"] = False
g2 = make(0)
proc = subprocess.Popen(cli + ["guest-t", "--timeout", "30"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
t0 = time.time()
while time.time() - t0 < 10 and not g2.test_wake_tick():
    time.sleep(0.1)
out, _ = proc.communicate(timeout=40)
chk(proc.returncode == 0 and "ready after" in out and "nap notice sent" in out, "CLI waits and prints the outcome (ready after N s)")
chk(not os.path.exists(os.path.join(w.STATE_DIR, "guest-t.test_wake")), "...and no request is left behind")

# ---- the sentinel's error line (Task: an HTTPError said only its class)
def http_error(code, body):
    return urllib.error.HTTPError(f"https://api.telegram.org/bot{TOKEN}/getUpdates", code, "x", {}, io.BytesIO(body))
e409 = http_error(409, b'{"ok":false,"error_code":409,"description":"Conflict: terminated by other getUpdates request; make sure that only one bot instance is running"}')
txt = w.tg_error_text(e409)
chk(txt.startswith("HTTPError 409: Conflict: terminated by other getUpdates") and TOKEN not in txt and "api.telegram.org" not in txt,
    "tg_error_text: status and Telegram's description, never the URL or token")
chk(w.tg_error_text(http_error(502, b"<html>Bad Gateway</html>")) == "HTTPError 502", "a non-JSON body: the status alone")
chk(w.tg_error_text(http_error(400, json.dumps({"description": f"bad {TOKEN}"}).encode())).count(TOKEN) == 0, "a token echoed in a description is masked")
chk(w.tg_error_text(TimeoutError()) == "TimeoutError", "a timeout stays its class")
chk(w.tg_error_text(urllib.error.URLError(ConnectionRefusedError())) == "URLError (ConnectionRefusedError)", "a URLError names its cause's class")
class Broken(urllib.error.HTTPError):
    def read(self, *a):
        raise OSError("gone")
chk(w.tg_error_text(Broken("u", 500, "x", {}, None)) == "Broken 500", "an unreadable body does not raise")


class Stop(Exception):
    pass


s = make(0)
UP["guest-t"] = False
s.tg = lambda *a, **k: (_ for _ in ()).throw(http_error(409, b'{"description":"Conflict: terminated by other getUpdates request"}'))
real_sleep = w.time.sleep
def fake_sleep(sec):
    if sec == 5:
        raise Stop()
w.time.sleep = fake_sleep
LOG.clear()
try:
    s.sentinel_loop()
except Stop:
    pass
finally:
    w.time.sleep = real_sleep
chk(any(l == "[guest-t] sentinel error: HTTPError 409: Conflict: terminated by other getUpdates request" for l in LOG),
    "the sentinel logs the HTTP status and description")

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
