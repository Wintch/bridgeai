#!/usr/bin/env python3
"""Offline checks: a GPU job wakes a GPU host that suspended itself (gateway.py gpu_wake, called from gate_ready). Run: python3 -I gateway_gpu_wake_selftest.py

A fake wake service (/despertar), a fake gate whose /healthz answers only once the "machine" is awake, and a fake GPU service stand in for the
real ones (127.0.0.1 only, no docker, no GPU, never the real wake service). Covers: asleep -> one wake call with the stack and the kind as the
reason -> the gate answers -> the service is started and the job runs (stt, tts, image); no wake_url -> the old fallback, unchanged (no
wake call, Groq); the wake service failing -> the fallback with a clear note, the marker dropped so the next job tries again; the machine not
waking in time -> the fallback ("box:asleep" in the failure line); once per command; an idle-time unit never wakes; several processes of
one stack at once -> one wake call; the per-machine marker; the voice deadline; one metadata line per wake, no content."""
import contextlib, importlib.util, io, json, os, subprocess, sys, tempfile, threading, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
FAIL = []
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
GT = "gate-token-0123456789abcdef"


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAIL.append(name)


def serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


M = {"awake": False, "svc_up": False, "wakes": [], "wake_code": 200, "wake_after": 0.3, "never": False, "posts": []}
LOCK = threading.Lock()


class Wake(BaseHTTPRequestHandler):
    """The wake service: records each /despertar and, unless told otherwise, wakes the machine a moment later."""
    def log_message(self, *a): pass

    def do_GET(self):
        with LOCK:
            M["wakes"].append(self.path)
        if M["wake_code"] == 200 and not M["never"]:
            threading.Timer(M["wake_after"], lambda: M.update(awake=True)).start()
        data = b'{"ok": true}'
        self.send_response(M["wake_code"]); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


class Gate(BaseHTTPRequestHandler):
    """A gate that answers only while the machine is awake; /wake starts the service (202, it is up a moment later)."""
    def log_message(self, *a): pass

    def reply(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

    def do_GET(self):
        self.reply(200 if M["awake"] and self.path == "/healthz" else 503, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
        if not M["awake"]:
            return self.reply(503, {})
        if self.path == "/wake":
            threading.Timer(0.1, lambda: M.update(svc_up=True)).start()
            return self.reply(202, {"lease": f"L{body['port']}", "running": False, "eta_s": 5})
        self.reply(200, {})


class Svc(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def reply(self, code, data, **hdr):
        self.send_response(code); self.send_header("Content-Length", str(len(data)))
        for k, v in hdr.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers(); self.wfile.write(data)

    def do_GET(self):
        self.reply(200 if M["awake"] and M["svc_up"] and self.path in ("/healthz", "/health") else 503, b"ok")

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        p = self.path.split("?")[0]
        M["posts"].append(p)
        if p == "/transcribe":
            self.reply(200, json.dumps({"text": "hola", "device": "cuda", "language": "es", "audio_seconds": 1.0}).encode())
        elif p == "/v1/audio/speech":
            self.reply(200, b"AUDIO", X_Voice="default")
        elif p == "/image":
            self.reply(200, PNG, X_Image_Seconds="1.0", X_Image_Seed="7", X_Image_Size="1024x1024")
        else:
            self.reply(404, b"no")


wport, gport, sport = serve(Wake), serve(Gate), serve(Svc)
URL = f"http://127.0.0.1:{sport}"
WAKE = f"http://127.0.0.1:{wport}/despertar?maquina=box"
G = {"url": f"http://127.0.0.1:{gport}", "token": GT, "wake_url": WAKE}
cfgp, logp, wd, wakedir = (os.path.join(tmp, "gateways.json"), os.path.join(tmp, "log.jsonl"), os.path.join(tmp, "wd"), os.path.join(tmp, "wake"))
os.makedirs(wd), os.makedirs(wakedir)
ENV = dict(GATEWAYS_CONFIG=cfgp, GATEWAY_LOG=logp, GATEWAY_GPU_BATCH=os.path.join(tmp, "batch.json"), GATEWAY_GATE_POLL="0.05",
           GATEWAY_GATE_TIMEOUT="3", GATEWAY_WORKDIR=wd, GATEWAY_GPU_WAKE_DIR=wakedir, GATEWAY_GPU_WAKE_POLL="0.05", GROQ_API_KEY="")
os.environ.update(ENV)
spec = importlib.util.spec_from_file_location("gw", os.path.join(HERE, "gateway.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
# On 127.0.0.1 a port never stays silent, so the "machine asleep" test (no answer at all on the gate's port) follows the fake machine instead
REAL_REACH = m.port_reach
m.port_reach = lambda u, timeout=None: ("filtered" if not M["awake"] and u.startswith(f"http://127.0.0.1:{gport}") else REAL_REACH(u, timeout))
groq_calls = []
m.groq_key = lambda: "gsk-test" if M.get("groq", True) else None
m.groq_stt = lambda path, key, *a: groq_calls.append(path) or {"text": "cloud", "language": "es", "wall": 0.1, "audio_seconds": 1, "device": "cloud"}


def setconf(cfg):
    json.dump(cfg, open(cfgp, "w"))


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    old = sys.argv
    sys.argv = ["gateway"] + argv
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = m.main()
        except SystemExit as e:
            code = e.code
    sys.argv = old
    return code, out.getvalue(), err.getvalue()


def logs():
    try:
        return [json.loads(x) for x in open(logp)]
    except OSError:
        return []


def wakelines(n=0):
    return [l for l in logs()[n:] if l.get("gateway") == "gpu_wake"]


def asleep():
    """The machine goes back to sleep; markers from earlier cases are cleared (each case is a new moment)."""
    M.update(awake=False, svc_up=False, wake_code=200, never=False, wakes=[], posts=[])
    groq_calls.clear()
    for f in os.listdir(wakedir):
        os.unlink(os.path.join(wakedir, f))


audio = os.path.join(tmp, "a.ogg"); open(audio, "wb").write(b"OggS" + b"\x00" * 64)
txt = os.path.join(tmp, "t.txt"); open(txt, "w").write("hola mundo")

# 1. stt with no cloud: asleep -> one wake call (stack:kind) -> gate up -> service started -> the job runs on the GPU
asleep()
M["groq"] = False
setconf({"stt": [{"name": "box", "url": URL}], "gates": {"box": G}, "stack": "stk"})
n = len(logs())
t = time.time()
code, out, err = run(["transcribe", audio, "es", "--voice"])
check("stt asleep: woken, then transcribed on the GPU (Groq not called)", (code, out.strip(), groq_calls, M["posts"][-1:]), (0, "hola", [], ["/transcribe"]))
check("stt asleep: ONE wake call, to the host's wake address, reason <stack>:<kind>", M["wakes"], ["/despertar?maquina=box&motivo=stk%3Astt"])
check("stt asleep: the wait is said on stderr only", ("asleep: waking it up" in err, "asleep" in out), (True, False))
wl = wakelines(n)
check("stt asleep: one metadata line (host, kind, ok, seconds), no content", ([(l["host"], l["kind"], l["ok"], l["shared"]) for l in wl], sorted(wl[0]) if wl else None),
      ([("box", "stt", True, False)], ["gateway", "host", "kind", "ok", "seconds", "shared", "ts"]))
check("stt asleep: the stt line has no gate_error (the gate answered after the wake)", [l.get("gate_error") for l in logs()[n:] if l.get("gateway") == "stt"], [None])
check("stt asleep: done well inside the voice limit", time.time() - t < 10, True)
M["groq"] = True

# 1b. a voice note with a cloud behind it does not wait for a sleeping machine: the wake goes out, the note goes to the cloud at once
asleep()
M["never"] = True
n = len(logs())
t = time.time()
code, out, err = run(["transcribe", audio, "es", "--voice"])
check("stt asleep, cloud there: Groq at once, no wait for the gate", (code, out.strip(), time.time() - t < 3), (0, "cloud", True))
check("stt asleep, cloud there: the machine is still woken, once", M["wakes"], ["/despertar?maquina=box&motivo=stk%3Astt"])
check("stt asleep, cloud there: said on stderr, logged as not_waited",
      ("this one goes on without it" in err, [(l["ok"], l.get("error")) for l in wakelines(n)]), (True, [(False, "not_waited")]))

# 2. tts and a heavy job (image) the same way
asleep()
setconf({"tts": [{"name": "box", "url": URL}], "gates": {"box": G}, "stack": "stk"})
code, out, err = run(["speak", txt, os.path.join(tmp, "s.mp3")])
check("tts asleep: woken and spoken on the GPU", (code, M["posts"][-1:], M["wakes"]), (0, ["/v1/audio/speech"], ["/despertar?maquina=box&motivo=stk%3Atts"]))
asleep()
setconf({"image": [{"name": "box", "url": URL}], "gates": {"box": G}, "stack": "stk"})
img = os.path.join(tmp, "o.png")
code, out, err = run(["image", "--", "a red square", img])
check("image asleep: woken, then made", (code, os.path.exists(img), M["wakes"]), (0, True, ["/despertar?maquina=box&motivo=stk%3Aimage"]))

# 3. no wake_url: the old behaviour, unchanged (no wake call, unreachable gate, Groq, the plain host name)
asleep()
setconf({"stt": [{"name": "box", "url": URL}], "gates": {"box": {"url": G["url"], "token": GT}}, "stack": "stk"})
n = len(logs())
code, out, err = run(["transcribe", audio, "es", "--voice"])
lg = [l for l in logs()[n:] if l.get("gateway") == "stt"]
check("no wake_url: no wake call, Groq as before", (code, out.strip(), M["wakes"], len(groq_calls)), (0, "cloud", [], 1))
check("no wake_url: the log line as before (down=[box], gate_error=unreachable), no wake line",
      ([(l.get("down"), l.get("gate_error")) for l in lg], wakelines(n)), ([(["box"], "unreachable")], []))
check("no wake_url: nothing said about waking", "asleep" in err, False)
setconf({"stt": [{"name": "box", "url": URL}], "gates": {"box": dict(G, wake_url="file:///etc/x")}, "stack": "stk"})
code, out, err = run(["transcribe", audio, "es", "--voice"])
check("a wake_url that is not http: ignored, never called", (code, M["wakes"]), (0, []))

# 4. the wake service fails: the fallback, a clear note, the marker dropped (the next job tries again)
asleep()
M["wake_code"] = 500
setconf({"stt": [{"name": "box", "url": URL}], "gates": {"box": G}, "stack": "stk"})
n = len(logs())
code, out, err = run(["transcribe", audio, "es", "--voice"])
check("wake service 500: Groq, and the note says the wake service did not answer", (code, out.strip(), "wake service did not answer" in err), (0, "cloud", True))
check("wake service 500: logged as error=wake_service", [(l["ok"], l.get("error")) for l in wakelines(n)], [(False, "wake_service")])
check("wake service 500: no marker left behind", [f for f in os.listdir(wakedir) if f.endswith(".json")], [])
run(["transcribe", audio, "es", "--voice"])
check("wake service 500: the next job calls it again (no stale marker)", len(M["wakes"]), 2)
M["groq"] = False
code, out, err = run(["transcribe", audio, "es", "--voice"])
check("wake service 500 and no Groq key: exit 3 and the failure line marks the host asleep", (code, "no speech-to-text host answered (box:asleep, groq:no_key)" in err), (3, True))
M["groq"] = True

# 5. the machine does not wake within the wait: the fallback, once per command
asleep()
M["never"], M["groq"] = True, False
m.GPU_WAKE_WAIT["stt"], late_s, m.VOICE_LATE_S = 0.6, m.VOICE_LATE_S, 1.0
n = len(logs())
t = time.time()
code, out, err = run(["transcribe", audio, "es", "--voice"])
check("no wake in time: a clean failure after the bounded wait", (code, time.time() - t < 5), (3, True))
check("no wake in time: said on stderr, logged as error=timeout", ("did not wake up within" in err, [(l["ok"], l.get("error")) for l in wakelines(n)]), (True, [(False, "timeout")]))
M["groq"], m.VOICE_LATE_S = True, late_s
asleep()
M["never"] = True
hh = [{"name": "box", "url": URL} for _ in range(3)]
with contextlib.redirect_stderr(io.StringIO()):
    res = [m.gate_ready(x, "stt") for x in hh]
m.gate_finish()
check("once per command: three tries of a sleeping host, one wake call", (res, len(M["wakes"])), ([False] * 3, 1))
m.GPU_WAKE_WAIT["stt"] = 45

# 5b. the machine answers on the gate's port (gate process down, or up but sick): awake, so no wake and no wait, the old fallback at once
asleep()
for reach in ("refused", "open"):
    m.port_reach = lambda u, timeout=None, r=reach: r
    n = len(logs())
    t = time.time()
    code, out, err = run(["transcribe", audio, "es", "--voice"])
    check(f"gate port {reach}: awake with its gate down, no wake call, Groq at once",
          (code, out.strip(), M["wakes"], time.time() - t < 3, [l.get("error") for l in wakelines(n)]), (0, "cloud", [], True, ["gate_down"]))
m.port_reach = lambda u, timeout=None: ("filtered" if not M["awake"] and u.startswith(f"http://127.0.0.1:{gport}") else REAL_REACH(u, timeout))

# 6. an idle-time unit running on this stack never wakes a host
asleep()
os.makedirs(os.path.join(wd, "ocio"), exist_ok=True)
qp = os.path.join(wd, "ocio", "queue.json")
json.dump({"next": 2, "items": [{"id": 1, "state": "en_curso", "claimed": time.time() - 60}]}, open(qp, "w"))
n = len(logs())
code, out, err = run(["transcribe", audio, "es", "--voice"])
check("idle-time unit running: no wake call, the fallback", (code, M["wakes"], out.strip()), (0, [], "cloud"))
check("idle-time unit running: said, and logged as error=idle_time", ("idle-time work never wakes it" in err, [l.get("error") for l in wakelines(n)]), (True, ["idle_time"]))
json.dump({"next": 2, "items": [{"id": 1, "state": "en_curso", "claimed": time.time() - 4000}, {"id": 2, "state": "hecho", "claimed": time.time()}]}, open(qp, "w"))
check("a unit claimed long ago (lost) or finished: not an idle-time run", m.idle_run_now(), False)
os.unlink(qp)

# 7. several processes of one stack at once: one wake call, every job done
asleep()
M["wake_after"] = 1.0
# each process is a real gateway run; only its port check is pointed at the fake machine (see port_reach above), through the state URL
STATE = f"http://127.0.0.1:{serve(type('St', (BaseHTTPRequestHandler,), {'log_message': lambda *a: None, 'do_GET': lambda self: (self.send_response(200), self.end_headers(), self.wfile.write(b'1' if M['awake'] else b'0'))}))}"
CHILD = ("import importlib.util, sys, urllib.request\n"
         f"spec = importlib.util.spec_from_file_location('gw', {os.path.join(HERE, 'gateway.py')!r}); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
         "real = m.port_reach\n"
         f"m.port_reach = lambda u, timeout=None: ('filtered' if u.startswith('http://127.0.0.1:{gport}') and urllib.request.urlopen({STATE!r}).read() == b'0' else real(u, timeout))\n"
         "sys.argv = ['gateway'] + sys.argv[1:]\nsys.exit(m.main())\n")
procs = [subprocess.Popen([sys.executable, "-I", "-c", CHILD, "transcribe", audio, "es", "--voice"], env=dict(os.environ, **ENV),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(3)]
res = [p.communicate(timeout=60) for p in procs]
check("3 processes at once: every one transcribed on the GPU", [(p.returncode, o.strip()) for p, (o, e) in zip(procs, res)], [(0, "hola")] * 3)
check("3 processes at once: ONE wake call", len(M["wakes"]), 1)
check("3 processes at once: the others only waited", sum("already waking up" in e for o, e in res), 2)
M["wake_after"] = 0.3

# 8. the marker is per machine (its wake address): two host entries of one machine wake it once; another machine has its own
for f in os.listdir(wakedir):
    os.unlink(os.path.join(wakedir, f))
check("marker: first claim wakes, a second within the share time waits, another machine wakes",
      (m._wake_claim(WAKE), m._wake_claim(WAKE), m._wake_claim(WAKE.replace("box", "other"))), (True, False, True))
mk = m._wake_marker(WAKE)
json.dump({"ts": time.time() - m.GPU_WAKE_SHARE_S - 5}, open(mk, "w"))
check("marker: an old one does not stop a new wake", m._wake_claim(WAKE), True)

# 9. the voice deadline: a voice job's own request gets what is left of VOICE_DEADLINE_S, within [15, 120]
now = time.time()
check("voice_left: 120 at the start, less after a wake, never under 15",
      (round(m.voice_left(now)), round(m.voice_left(now - 60)), round(m.voice_left(now - 200))), (120, 80, 15))
check("voice: wake wait + service start + the job stay under the provider's 150 s",
      m.GPU_WAKE_WAIT["stt"] + m.GATE_VOICE_BUDGET <= m.VOICE_DEADLINE_S - 15 and m.VOICE_DEADLINE_S < 150, True)

# 9b. voice, several sleeping hosts: they share ONE wake wait, and a host that wakes later is used when the cloud fails too
g2 = serve(Gate)
G2 = {"url": f"http://127.0.0.1:{g2}", "token": GT, "wake_url": WAKE.replace("box", "box2")}
two = {"stt": [{"name": "box", "url": URL}, {"name": "box2", "url": URL}], "gates": {"box": G, "box2": G2}, "stack": "stk"}
m.port_reach = lambda u, timeout=None: "filtered" if not M["awake"] else REAL_REACH(u, timeout)
m.GPU_WAKE_WAIT["stt"] = 1.0
m.VOICE_LATE_S = 6.0
asleep()
M["never"] = True
setconf(two)
t = time.time()
code, out, err = run(["transcribe", audio, "es", "--voice"])
took = time.time() - t
check("two sleeping hosts: both woken, then the cloud at once",
      (code, out.strip(), len(M["wakes"]), took < 1.8), (0, "cloud", 2, True))
asleep()
M["wake_after"], M["groq"] = 3.0, False      # it wakes after the shared wait (longer than one wait per host, too), and there is no cloud
n = len(logs())
code, out, err = run(["transcribe", audio, "es", "--voice"])
check("no cloud: the host that woke after its turn is used, and the note is transcribed", (code, out.strip(), M["posts"][-1:]), (0, "hola", ["/transcribe"]))
check("late wake: one metadata line says so", [l.get("late") for l in wakelines(n) if l["ok"]], [True])
time.sleep(M["wake_after"])                  # the second wake's own timer fires before the next case starts
asleep()
M["never"] = True
m.VOICE_LATE_S = 2.0
t = time.time()
code, out, err = run(["transcribe", audio, "es", "--voice"])
check("no cloud and it never wakes: a clean failure once the late window ends",
      (code, "no speech-to-text host answered" in err, 1.9 < time.time() - t < 5), (3, True, True))
asleep()
M["never"] = True
t = time.time()
code, out, err = run(["transcribe", audio, "es"])
check("without --voice (the tool): each host keeps its own wait, nothing is looked at again", (code, 1.9 < time.time() - t < 3.5), (3, True))
m.GPU_WAKE_WAIT["stt"], m.VOICE_LATE_S, M["wake_after"], M["groq"] = 45, m.VOICE_DEADLINE_S - m.GATE_VOICE_BUDGET - 15, 0.3, True
check("the late window leaves the service start and the job inside the voice deadline",
      m.GPU_WAKE_WAIT["stt"] < m.VOICE_LATE_S <= m.VOICE_DEADLINE_S - m.GATE_VOICE_BUDGET - 15, True)

# 10. escritorio still wakes through the same helper (reason escritorio-NAME)
asleep()
check("wake_call: answered -> True, the reason in the query", (m.wake_call(WAKE, "escritorio-gamer"), M["wakes"]), (True, ["/despertar?maquina=box&motivo=escritorio-gamer"]))
M["wake_code"] = 503
check("wake_call: an HTTP error or no answer -> False", (m.wake_call(WAKE, "x"), m.wake_call("http://127.0.0.1:9/despertar", "x", timeout=1)), (False, False))

# 11. `gateway gpu wake`: the person asks for the machine to be turned on
M["wake_code"] = 200
asleep()
setconf({"gates": {"box": {"url": G["url"], "token": GT, "wake_url": WAKE}}, "stack": "stk"})
code, out, err = run(["gpu", "wake"])
check("gpu wake: one call with the stack as the reason, and it says awake", (code, M["wakes"], "box is awake now" in out), (0, ["/despertar?maquina=box&motivo=stk%3Awake"], True))
M["wakes"].clear()
code, out, err = run(["gpu", "wake", "box"])
check("gpu wake on an awake machine: no call", (code, M["wakes"], "already awake" in out), (0, [], True))
check("gpu wake of a machine that is not this bot's: refused", run(["gpu", "wake", "other"])[0], 2)
asleep()
setconf({"gates": {"box": {"url": G["url"], "token": GT}}, "stack": "stk"})
code, out, err = run(["gpu", "wake"])
check("gpu wake with no wake_url: says it cannot, no call", (code, M["wakes"], "cannot turn" in out), (3, [], True))

print("gateway_gpu_wake_selftest: " + ("FAILED: " + "; ".join(FAIL) if FAIL else "all ok"))
sys.exit(1 if FAIL else 0)
