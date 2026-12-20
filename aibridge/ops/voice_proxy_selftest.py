#!/usr/bin/env python3
"""Offline check of the web chat voice with a GPU host behind a gate: stt/proxy.py and voice_build in gateways_sync.py.
Run: python3 -I voice_proxy_selftest.py

A fake gate and a fake speech service on 127.0.0.1 (a "stopped" service is a bound port that does not listen), then the real
gpu-host/gate/gate.py with the stubs of its own selftest (no Docker, no GPU, no sudo)."""
import contextlib, importlib.util, io, json, os, shutil, socket, stat, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TOKEN = "gate-token-must-stay-private"
FAIL = []


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gs = load("gs", os.path.join(HERE, "gateways_sync.py"))
px = load("px", os.path.join(REPO, "stt", "proxy.py"))
DEF_WAKE_S, DEF_WAKE_MIN_S = getattr(px, "WAKE_S", 0), getattr(px, "WAKE_MIN_S", 0)   # the shipped times, before the tests shorten them


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAIL.append(name)


def quiet(fn, *a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = fn(*a)
    return out, buf.getvalue()


# ---------- which entries carry a gate (gateways_sync) ----------
def sync_scenario(tmp):
    master = {"hosts": {"a": {"addr": "192.0.2.1", "stt": 8620, "tts": 8640, "gate_token": TOKEN},
                        "b": {"addr": "192.0.2.2", "stt": 8620, "gate_token": TOKEN + "-b", "gate_port": 9000},
                        "n": {"addr": "192.0.2.3", "stt": 8620}},
              "stacks": {"both": {"gpu": ["a", "n"], "voice": ["a", "b", "n"]}, "speech": {"voice": ["a", "b"]}, "gpuonly": {"gpu": ["a"]}}}
    both, speech = (quiet(gs.voice_build, master, n)[0] for n in ("both", "speech"))
    gate_a = {"url": "http://192.0.2.1:8700", "token": TOKEN}
    check("a host in both voice and gpu carries its gate and the stack name, stt and tts",
          [(e.get("gate"), e.get("stack")) for e in (both["stt"][0], both["tts"][0])], [(gate_a, "both")] * 2)
    check("a voice host outside the gpu list, or without a gate token, stays a bare entry", both["stt"][1:],
          [{"name": "b", "url": "http://192.0.2.2:8620"}, {"name": "n", "url": "http://192.0.2.3:8620"}])
    check("a stack with its hosts only in voice is written exactly as before", speech,
          {"stt": [{"name": "a", "url": "http://192.0.2.1:8620"}, {"name": "b", "url": "http://192.0.2.2:8620"}],
           "tts": [{"name": "a", "url": "http://192.0.2.1:8640"}]})

    # main(): the files on disk
    os.makedirs(os.path.join(tmp, "ops"))

    def run(m, *args):
        with open(os.path.join(tmp, gs.MASTER), "w") as f:
            json.dump(m, f)
        cwd, argv = os.getcwd(), sys.argv
        os.chdir(tmp)
        sys.argv = ["gateways_sync.py", *args]
        try:
            return quiet(gs.main)
        finally:
            os.chdir(cwd)
            sys.argv = argv

    def voice(name):
        p = os.path.join(tmp, "stacks", name, "voice", "gateways.json")
        with open(p) as f:
            return stat.S_IMODE(os.stat(p).st_mode), f.read()

    rc, out = run(master)
    check("main() ran", rc, 0)
    check("a voice file with a gate token is not readable by others", (voice("both")[0], TOKEN in voice("both")[1]), (0o600, True))
    check("a voice file without one keeps 0644", (voice("speech")[0], TOKEN in voice("speech")[1]), (0o644, False))
    _, out2 = run(master, "--check")
    check("no token in what main() prints", (TOKEN in out, TOKEN in out2), (False, False))
    master["stacks"]["both"] = {"gpu": ["a"]}                                   # the operator takes "voice" away
    run(master)
    mode, text = voice("both")
    check("a stack that lost its voice list loses the gate token and keeps its hosts",
          (TOKEN in text, mode, [e["name"] for e in json.loads(text)["stt"]]), (False, 0o644, ["a", "b", "n"]))
    master["stacks"]["both"] = {"gpu": ["a"], "voice": ["a"]}
    run(master)
    del master["stacks"]["both"]
    run(master)
    check("a stack gone from the master keeps its files without --prune", TOKEN in voice("both")[1], True)
    run(master, "--prune")
    check("--prune takes the gate token out of a removed stack's voice file", TOKEN in voice("both")[1], False)


# ---------- fakes for the proxy ----------
def held_socket():
    """A bound port that does not listen: connections are refused, as for a stopped container."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    return s


def serve(handler, sock=None):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler, bind_and_activate=sock is None)
    if sock is not None:
        srv.socket.close()
        srv.socket = sock
        srv.server_name, srv.server_port = sock.getsockname()
        srv.server_activate()
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return srv


class Speech:
    """A speech service (stt and tts answers). Stopped until start(); /healthz says 503 until `ready_at`."""

    def __init__(self, sock=None, up=False, post_code=200, drop=False, delay=0.0):
        self.sock = sock or held_socket()
        self.port = self.sock.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.post_code, self.drop, self.delay = post_code, drop, delay
        self.posts, self.early, self.ready_at, self.srv = 0, 0, 0.0, None
        self.lock = threading.Lock()
        if up:
            self.start()

    def start(self):
        me = self
        with self.lock:
            if self.srv:
                return
            self.ready_at = time.time() + self.delay

            class H(BaseHTTPRequestHandler):
                def log_message(self, *a):
                    pass

                def reply(self, code, body, ctype="application/json"):
                    self.send_response(code)
                    self.send_header("Content-Type", ctype)
                    self.send_header("X-Voice", "test-voice")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def do_GET(self):
                    ok = time.time() >= me.ready_at
                    self.reply(200 if ok and self.path == "/healthz" else 503, b'{"state": "idle"}')

                def do_POST(self):
                    self.rfile.read(int(self.headers.get("Content-Length", 0)))
                    me.posts += 1
                    me.early += time.time() < me.ready_at
                    if me.drop:
                        self.close_connection = True
                        return
                    if self.path.startswith("/v1/audio/speech"):
                        return self.reply(me.post_code, b"AUDIO", "audio/mpeg")
                    self.reply(me.post_code, b'{"text": "hello"}')

            self.srv = serve(H, self.sock)


class Gate:
    """The part of gpu-host/gate the proxy talks to. mode: "grant" | "refuse" | "hang" | "cut" (closes without an answer).
    `wake_s`: seconds a granted or refused /wake takes to answer."""

    def __init__(self, *services, mode="grant"):
        self.services = {s.port: s for s in services}
        self.mode, self.wakes, self.dones, self.auth, self.wake_s = mode, [], [], set(), 0.0
        self.release = threading.Event()
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                me.auth.add(self.headers.get("Authorization"))
                if me.mode == "hang":
                    me.release.wait(10)
                    return
                if me.mode == "cut":
                    self.close_connection = True
                    return
                if self.path == "/done":
                    me.dones.append(d["lease"])
                    code, out = 200, {"done": len(me.dones)}
                elif me.mode == "refuse":
                    me.wakes.append(d)
                    code, out = 409, {"why": "busy"}
                else:
                    me.wakes.append(d)
                    s = me.services.get(d["port"])
                    if s is None:
                        code, out = 404, {"why": "unknown"}
                    else:
                        running = s.srv is not None
                        s.start()
                        code, out = 200 if running else 202, {"lease": "lease-1", "running": running, "eta_s": 0 if running else 40}
                if self.path == "/wake":
                    time.sleep(me.wake_s)
                body = json.dumps(out).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = serve(H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"


def entry(name, svc, gate=None, token=TOKEN):
    e = {"name": name, "url": svc.url}
    if gate is not None:
        e.update(gate={"url": gate if isinstance(gate, str) else gate.url, "token": token}, stack="stack-a")
    return e


LOG, BODIES = [], []


class Proxy:
    def __init__(self, tmp):
        self.conf = os.path.join(tmp, "voice.json")
        px.CONF, px.CONNECT_S, px.DOWN_FOR_S, px.WAKE_S, px.WAKE_MIN_S, px.POLL_S = self.conf, 0.5, 30, 2.0, 0.3, 0.05
        px.GATE_S = 4.0
        px.print = lambda *a, **k: LOG.append(" ".join(str(x) for x in a))     # the module's log lines
        self.srv = serve(px.Handler)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"

    def use(self, stt=(), tts=(), **more):
        px._down.clear()
        getattr(px, "_unready", {}).clear()
        with open(self.conf, "w") as f:
            json.dump({"stt": list(stt), "tts": list(tts), **more}, f)

    def call(self, path, data=None, ctype="application/json"):
        req = urllib.request.Request(self.url + path, data=data, headers={"Content-Type": ctype})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                code, raw = r.status, r.read()
        except urllib.error.HTTPError as e:
            code, raw = e.code, e.read()
        BODIES.append(raw.decode("utf-8", "replace"))
        return code, raw

    def transcribe(self):
        body = (b'--X\r\nContent-Disposition: form-data; name="file"; filename="a.ogg"\r\n\r\nsound\r\n--X--\r\n')
        code, raw = self.call("/v1/audio/transcriptions", body, "multipart/form-data; boundary=X")
        return code, json.loads(raw).get("text") if code == 200 else None

    def speak(self):
        return self.call("/v1/audio/speech", b'{"input": "hola"}')


def timed(fn):
    t = time.time()
    return fn(), time.time() - t


def proxy_scenario(tmp):
    p = Proxy(tmp)

    s = Speech(delay=0.3)                                     # stopped, and takes a moment to load
    g = Gate(s)
    p.use(stt=[entry("a", s, g)])
    check("a stopped speech service is woken and transcribes", p.transcribe(), (200, "hello"))
    check("the wake asks for the entry's own port, the stack, interactive", g.wakes, [{"port": s.port, "stack": "stack-a", "mode": "interactive"}])
    check("the job waited for /healthz", (s.posts, s.early), (1, 0))
    check("one done for one wake, with the gate token", (g.dones, g.auth), (["lease-1"], {"Bearer " + TOKEN}))
    check("a running service (200) works the same", (p.transcribe(), len(g.wakes), len(g.dones)), ((200, "hello"), 2, 2))

    s = Speech()
    g = Gate(s)
    p.use(tts=[entry("a", s, g)])
    check("speech wakes its host too", (p.speak(), [w["port"] for w in g.wakes], len(g.dones)), ((200, b"AUDIO"), [s.port], 1))

    s = Speech(up=True)
    g = Gate(s, mode="refuse")
    p.use(stt=[entry("a", s, g)])
    check("a refused wake still tries the service", (p.transcribe(), len(g.wakes), g.dones), ((200, "hello"), 1, []))

    s = Speech()                                             # stopped: refused first, granted the next time
    g = Gate(s, mode="refuse")
    p.use(stt=[entry("a", s, g)])
    code, raw = p.call("/v1/audio/transcriptions", b'--X\r\nContent-Disposition: form-data; name="file"\r\n\r\nx\r\n--X--\r\n',
                       "multipart/form-data; boundary=X")
    check("refused and stopped: a clear 502 that names the refusal", (code, b"gate HTTP 409 busy" in raw), (502, True))
    g.mode = "grant"
    check("being marked down does not stop the next request from waking it", p.transcribe(), (200, "hello"))

    s = Speech(up=True)
    dead = held_socket()
    nowhere = f"http://127.0.0.1:{dead.getsockname()[1]}"
    p.use(stt=[entry("a", s, nowhere)])
    check("a gate that is not there changes nothing", p.transcribe(), (200, "hello"))
    stopped, other = Speech(), Speech(up=True)
    p.use(stt=[entry("a", stopped, nowhere), entry("b", other)])
    check("no gate and stopped: the next host answers", (p.transcribe(), other.posts), ((200, "hello"), 1))

    s = Speech()
    g = Gate(s, mode="cut")
    p.use(stt=[entry("a", s, g)])
    first = p.transcribe()[0]
    g.mode = "grant"
    check("a gate that drops one call is asked again at once", (first, p.transcribe()), (502, (200, "hello")))

    s = Speech(up=True)
    g = Gate(s, mode="hang")
    p.use(stt=[entry("a", s, g)])
    got, took = timed(p.transcribe)
    g.release.set()
    check("a gate that never answers is given up within the budget", (got, took < 6), ((200, "hello"), True))

    s = Speech(post_code=500)
    g = Gate(s)
    p.use(stt=[entry("a", s, g)])
    check("a failed job is closed too", (p.transcribe()[0], len(g.wakes), len(g.dones)), (502, 1, 1))
    s = Speech(drop=True)
    g = Gate(s)
    p.use(stt=[entry("a", s, g)])
    check("a service that drops the connection: closed too", (p.transcribe()[0], len(g.wakes), len(g.dones)), (502, 1, 1))

    slow, other = Speech(delay=60), Speech(up=True)
    g = Gate(slow)
    p.use(stt=[entry("a", slow, g), entry("b", other)])
    got, took = timed(p.transcribe)
    check("a service that is never ready: bounded wait, closed, next host", (got, took < 6, slow.posts, len(g.wakes), len(g.dones)),
          ((200, "hello"), True, 0, 1, 1))

    slow, other = Speech(delay=60), Speech(up=True)
    g = Gate(slow)
    p.use(stt=[entry("a", slow, g), entry("b", other)])
    p.transcribe()
    got, took = timed(p.transcribe)
    check("and is not waited for again while another host is left: woken, asked once, closed",
          (got, took < 1, other.posts, len(g.wakes), len(g.dones)), ((200, "hello"), True, 2, 2, 2))
    slow.ready_at = 0
    check("it is used as soon as it answers", (p.transcribe(), slow.posts, other.posts), ((200, "hello"), 1, 2))

    s = Speech(delay=2.5)                                     # one request's WAKE_S (2 s) is not enough, two are
    g = Gate(s)
    p.use(stt=[entry("a", s, g)])
    check("the only host keeps its full wait after failing once", (p.transcribe()[0], p.transcribe()), (502, (200, "hello")))

    never, cold = Speech(delay=60), Speech(delay=13 / 20)     # the shipped times and a 13 s cold stt, all 20 times shorter
    ga, gb = Gate(never), Gate(cold)
    p.use(stt=[entry("a", never, ga), entry("b", cold, gb)])
    px.WAKE_S, px.WAKE_MIN_S = DEF_WAKE_S / 20, DEF_WAKE_MIN_S / 20
    check("after a host that used up the budget, the next one still gets time for a cold start",
          (p.transcribe(), len(gb.wakes), len(gb.dones)), ((200, "hello"), 1, 1))
    px.WAKE_S, px.WAKE_MIN_S = 2.0, 0.3

    s = Speech()
    g = Gate(s)
    g.wake_s = 2.5                                            # longer than WAKE_S
    p.use(stt=[entry("a", s, g)])
    check("a wake that answers after the budget is not lost: the job runs and the lease is closed",
          (p.transcribe(), len(g.wakes), len(g.dones)), ((200, "hello"), 1, 1))

    # the main stack's voice-proxy reads the file its bot reads (build), with the gates apart from the entries
    s = Speech()
    g = Gate(s)
    main_cfg, _ = quiet(gs.build, {"hosts": {"a": {"addr": "127.0.0.1", "stt": s.port, "gate_port": g.srv.server_port,
                                                   "gate_token": TOKEN}}, "stacks": {"main": {"gpu": ["a"]}}}, "main")
    p.use(stt=main_cfg["stt"], gates=main_cfg["gates"], stack=main_cfg["stack"])
    check("the gates of the main stack's file wake a stopped service too",
          (p.transcribe(), g.wakes, len(g.dones)), ((200, "hello"), [{"port": s.port, "stack": "main", "mode": "interactive"}], 1))

    s = Speech(delay=0.3)
    g = Gate(s)
    p.use(stt=[entry("a", s, g)])
    got = []
    threads = [threading.Thread(target=lambda: got.append(p.transcribe())) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check("five at once: all answered, five wakes and five dones", (got, len(g.wakes), len(g.dones)), ([(200, "hello")] * 5, 5, 5))

    s = Speech()
    g = Gate(s)
    p.use(stt=[entry("a", s)])
    check("an entry without a gate is used as it is", (p.transcribe()[0], g.wakes), (502, []))

    s = Speech()
    g = Gate(s, mode="refuse")
    p.use(stt=[entry("a", s, g)], tts=[entry("a", s, g, token=TOKEN + "\nX")])   # a token http.client rejects, quoting it
    p.transcribe()
    p.speak()
    p.call("/healthz")
    check("the token is in no log line, /healthz or error body", [x for x in LOG + BODIES if TOKEN in x], [])
    check("and the log did say why", any("gate HTTP 409 busy" in x for x in BODIES) and any("gate ValueError" in x for x in BODIES), True)


# ---------- against the real gate.py ----------
def real_gate_scenario(tmp):
    path = os.path.join(REPO, "gpu-host", "gate", "gate_selftest.py")
    if not os.path.isfile(path):
        print("note: no gpu-host/gate here, the real-gate check is skipped")
        return
    gt = load("gate_selftest", path)                          # its Env and Gate: gate.py with stub docker, nvidia-smi and sudo
    env = gt.Env()
    g = gt.Gate(env, extra={"GATE_IDLE_S": "600"})
    try:
        stt = Speech(sock=gt._HELD.pop(g.ports["stt"]))       # nothing listens until the stub docker has the container running
        threading.Thread(target=lambda: gt.wait_until(lambda: env.running("stt"), 30) and stt.start(), daemon=True).start()
        p = Proxy(tmp)
        px.WAKE_S = 30.0
        p.use(stt=[entry("a", stt, f"http://127.0.0.1:{g.port}", token=gt.TOKEN)])
        g.state()   # loads gate.py's lazy modules first: two first wakes at once can meet a half-loaded one (gate.py _maintenance)
        got = []
        threads = [threading.Thread(target=lambda: got.append(p.transcribe())) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        check("real gate: a stopped stt is started once and three jobs answer", (got, env.calls("docker start")),
              ([(200, "hello")] * 3, ["docker start stt"]))
        g.advance(700)
        check("real gate: no wake is left open, so the idle time stops the service", (env.running("stt"), env.calls("docker stop")),
              (False, ["docker stop stt"]))
        check("real gate: no unexpected host calls", env.calls("UNEXPECTED"), [])
    finally:
        g.stop()


if __name__ == "__main__":
    work = tempfile.mkdtemp(prefix="selftest-voice-")
    try:
        for fn in (sync_scenario, proxy_scenario, real_gate_scenario):
            d = os.path.join(work, fn.__name__)
            os.makedirs(d)
            try:
                fn(d)
            except Exception as e:
                import traceback
                traceback.print_exc()
                check(fn.__name__ + " crashed", type(e).__name__, None)
    finally:
        shutil.rmtree(work, True)
    print("FAILED: " + ", ".join(FAIL) if FAIL else "all voice proxy tests passed")
    sys.exit(1 if FAIL else 0)
