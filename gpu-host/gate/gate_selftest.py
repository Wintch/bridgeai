#!/usr/bin/env python3
"""Offline test of gpu-host/gate/gate.py and install_gate.sh: fake `docker`, `nvidia-smi`, `sudo`, `systemctl` and `crontab`
executables first in PATH (they keep their state in one JSON file and record every call), fake service HTTP servers, a fake
/proc. Nothing real is touched: no Docker, no GPU, no sudo, no network beyond loopback."""
import fcntl, importlib.util, json, os, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
_GATES = []                                                  # every gate.py this test started: killed at exit, BEFORE the rmtree above
_st_atexit.register(lambda: [g.p.kill() for g in _GATES if g.p.poll() is None])   # (atexit runs last-registered first)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
GATE_PY = os.path.join(HERE, "gate.py")
FAIL = []
TOKEN = "t0ken-for-tests"
BENCH_TOKEN = "b3nch-token-for-tests"                         # /bench/* takes only this one
DEFAULT = object()
NAMES = ["upscaler", "transcoder", "stt", "llm", "tts", "tts-hq", "imggen", "vidgen", "vidpost", "mosher"]
EXT = ["resolve"]                                            # external services: no container, /proc is the truth


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAIL.append(name)


_HELD = {}                                                   # port -> a bound, NOT listening socket: the port stays ours until its server takes it


def free_port(hold=False):
    # A port for a server another process opens later. Not bind(0): that hands out a port of the kernel's ephemeral range
    # (32768-60999 here), which the many client connections of the tests running in parallel also draw from, so another test's
    # connection could take it before the server bound it (gate, vidgen, vidpost failed now and then in a full parallel run).
    # hold=True keeps the probe socket bound (no SO_REUSEADDR, no listen) until FakeService adopts it or Gate.stop() lets it go:
    # the battery's other tests probe ports in this same range by binding, and one of them took a fake service's port in the seconds
    # between this probe and the FakeService bind ("Address already in use" in main_scenario, evict_scenario, ext_evict_scenario).
    # A held port refuses connections like a closed one (nothing listens), so the gate sees no difference. A port is never handed
    # out twice by this process either (the 11 ports of one gate are drawn one after the other).
    import random
    for _ in range(200):
        p = random.randint(20000, 32000)
        if p in _HELD:
            continue
        s = socket.socket()
        try:
            s.bind(("127.0.0.1", p))
        except OSError:
            s.close()
            continue
        if hold:
            _HELD[p] = s
        else:
            s.close()
        return p
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def release_port(p):
    s = _HELD.pop(p, None)
    if s is not None:
        s.close()


def _scale():
    """Deadlines of waits that pass at once when all is well are multiplied by this (as in gate_integration_selftest.py): 2, up to 5
    when the 1-minute load per core is high. GATE_SELFTEST_TIME_SCALE overrides it (minimum 1)."""
    try:
        return max(1.0, float(os.environ["GATE_SELFTEST_TIME_SCALE"]))
    except (KeyError, ValueError):
        pass
    try:
        load = os.getloadavg()[0] / (os.cpu_count() or 1)
    except OSError:
        load = 1.0
    return min(5.0, max(2.0, 1.0 + load))


SCALE = _scale()


def wait_until(fn, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.1)
    return False


STUB_COMMON = '''#!/usr/bin/env python3
import fcntl, json, os, sys
SP = os.environ["STUB_STATE"]
def update(fn):
    with open(SP + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        st = json.load(open(SP)); r = fn(st)
        json.dump(st, open(SP + ".tmp", "w")); os.replace(SP + ".tmp", SP); return r
'''
STUBS = {
    "docker": '''
import time
_a = sys.argv[1:]
if _a[:1] in (["stop"], ["start"]):
    time.sleep(float(os.environ.get("STUB_" + _a[0].upper() + "_DELAY", "0")))
def run(st):
    a = sys.argv[1:]
    if a[:2] == ["ps", "-a"]:
        st["ps"] = st.get("ps", 0) + 1                      # Gate.advance() counts the ticks by these
        print("\\n".join(n + "\\t" + s for n, s in st["containers"].items()) + "\\n" + "other\\trunning"); return 0
    if len(a) == 2 and a[0] in ("start", "stop"):
        st["calls"].append("docker " + a[0] + " " + a[1])
        if a[1] not in st["containers"] or (a[0] == "start" and a[1] in st["start_fail"]): return 1
        st["containers"][a[1]] = "running" if a[0] == "start" else "exited"; return 0
    if a == ["ps", "-aq", "--no-trunc"]:                    # the overview's inventory (inventory.py), from st["inv"]
        st["calls"].append("docker ps -aq"); print("\\n".join(st.get("inv", {}).get("ids", []))); return 0
    if a[:2] == ["inspect", "-f"] and a[2].startswith("{{.Name}}\\t"):
        st["calls"].append("docker inspect inventory"); print(st.get("inv", {}).get("inspect", ""), end=""); return 0
    if a[:3] == ["image", "inspect", "-f"]:
        st["calls"].append("docker image inspect"); print(st.get("inv", {}).get("image", ""), end=""); return 0
    if a[:3] == ["inspect", "--type", "container"]:          # Gate._gpuless_container, from st["ctr"]
        st["calls"].append("docker inspect container")
        if a[3] not in st.get("ctr", {}): return 1
        print(st["ctr"][a[3]]); return 0
    if a and a[0] in ("create", "run", "rm", "inspect"):
        name = a[a.index("--name") + 1] if "--name" in a else a[-1]
        st["calls"].append("docker " + a[0] + " " + name)
        if os.environ.get("STUB_DOCKER_ARGS") and a[0] in ("create", "run"):
            open(os.environ["STUB_DOCKER_ARGS"], "a").write(json.dumps(a) + "\\n")
        if a[0] == "inspect": print("false")
        return 0
    st["calls"].append("UNEXPECTED docker " + " ".join(a)); return 2
sys.exit(update(run))
''',
    "sudo": '''
def run(st):
    a = sys.argv[1:]
    if len(a) == 4 and a[:3] == ["-n", "/usr/bin/nvidia-smi", "-pl"] and a[3].isdigit():
        st["calls"].append("sudo " + " ".join(a))
        w = int(a[3])
        if st["sudo_fail"] or not st["min"] <= w <= st["max"]: return 1
        st["limit"] = w; return 0
    if a in (["-n", "/usr/bin/systemctl", "suspend"], ["-n", "/usr/bin/systemctl", "poweroff"]):
        st["calls"].append("sudo " + " ".join(a)); return 0
    st["calls"].append("UNEXPECTED sudo " + " ".join(a)); return 2
sys.exit(update(run))
''',
    "nvidia-smi": '''
st = update(lambda s: s)
if not any(x.startswith("--query-gpu=") for x in sys.argv):
    update(lambda s: s["calls"].append("UNEXPECTED nvidia-smi " + " ".join(sys.argv[1:]))); sys.exit(2)
if st.get("smi_fail"): sys.exit(1)
free = st["free"] - sum(st.get("use", {}).get(n, 0) for n, c in st["containers"].items() if c == "running")
print(", ".join(str(x) for x in (st["gpu"], "%.2f" % st["limit"], "%.2f" % st["default"], "%.2f" % st["min"], "%.2f" % st["max"], free, "%.2f" % st["draw"])))
''',
    "systemctl": '''
update(lambda s: s["calls"].append("systemctl " + " ".join(sys.argv[1:])))
''',
    "crontab": '''
def run(st):
    if sys.argv[1:] == ["-l"]:
        print(st["cron"], end=""); return 0
    if sys.argv[1:] == ["-"]:
        st["cron"] = sys.stdin.read(); return 0
    return 2
sys.exit(update(run))
''',
}


class Env:
    """A temp world: stubs, state file, fake /proc, profile file."""

    def __init__(self):
        self.d = tempfile.mkdtemp(prefix="gate-test-")
        self.bin = os.path.join(self.d, "bin"); os.makedirs(self.bin)
        for n, body in STUBS.items():
            p = os.path.join(self.bin, n)
            open(p, "w").write(STUB_COMMON + body); os.chmod(p, 0o755)
        self.sp = os.path.join(self.d, "stub.json")
        self.proc = os.path.join(self.d, "proc"); os.makedirs(self.proc)
        self.state_dir = os.path.join(self.d, "gate-state")
        self.profiles = os.path.join(self.d, "profiles.conf")
        open(self.profiles, "w").write("[RTX 3060 Ti]\nllm = 130\ntranscoder = 100\nupscaler = 100  # comment\nimggen = 130\nvidpost = 100\nresolve = 120\n"
                                       "[GTX 1070 Ti]\nllm = 100\n")
        self.reset()

    def reset(self, **over):
        st = {"containers": {n: "exited" for n in NAMES if n != "mosher"}, "calls": [], "limit": 200, "default": 200, "min": 100,
              "max": 200, "free": 7000, "draw": 120.0, "gpu": "NVIDIA GeForce RTX 3060 Ti", "sudo_fail": False, "start_fail": [], "cron": ""}
        st.update(over)
        json.dump(st, open(self.sp, "w"))

    def st(self):
        with open(self.sp + ".lock", "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_SH)
            return json.load(open(self.sp))

    def mod(self, **kw):
        with open(self.sp + ".lock", "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            st = json.load(open(self.sp)); st.update(kw); json.dump(st, open(self.sp, "w"))

    def mod_container(self, name, state):
        with open(self.sp + ".lock", "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            st = json.load(open(self.sp)); st["containers"][name] = state; json.dump(st, open(self.sp, "w"))

    def running(self, name):
        return self.st()["containers"].get(name) == "running"

    def fake_proc(self, pid, argv0, display=None):
        """A fake /proc/<pid> with cmdline and (when display is given) an environ holding DISPLAY."""
        d = os.path.join(self.proc, str(pid)); os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "cmdline"), "wb").write(argv0.encode() + b"\0")
        if display is not None:
            open(os.path.join(d, "environ"), "wb").write(b"HOME=/x\0DISPLAY=" + display.encode() + b"\0LANG=C\0")

    def fake_proc_other_user(self, pid, argv0, uid):
        """A fake /proc/<pid> of another account: cmdline and status (real uid first) readable, environ NOT readable (a directory:
        open() fails like a real EACCES, also when the test runs as root)."""
        d = os.path.join(self.proc, str(pid)); os.makedirs(os.path.join(d, "environ"), exist_ok=True)
        open(os.path.join(d, "cmdline"), "wb").write(argv0.encode() + b"\0-nogui\0")
        open(os.path.join(d, "status"), "w").write(f"Name:\tresolve\nUmask:\t0022\nState:\tS (sleeping)\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nGid:\t{uid}\t{uid}\t{uid}\t{uid}\n")

    def drop_proc(self, pid):
        shutil.rmtree(os.path.join(self.proc, str(pid)), ignore_errors=True)

    def calls(self, prefix=""):
        return [c for c in self.st()["calls"] if c.startswith(prefix)]

    def ledger(self):
        p = os.path.join(self.state_dir, "usage.jsonl")
        return [json.loads(l) for l in open(p)] if os.path.exists(p) else []


class Gate:
    def __init__(self, env, token=TOKEN, extra=None, wait=True):
        self.env = env
        self.ports = {n: free_port(hold=True) for n in NAMES + EXT}   # held until a FakeService takes one or stop() (see free_port)
        e = {k: v for k, v in os.environ.items() if not k.startswith("GATE_") and k != "GPU_BIND_ADDR"}
        e.update(PATH=env.bin + os.pathsep + os.environ.get("PATH", ""), STUB_STATE=env.sp, HOME=env.d, GATE_ENV_FILE=os.path.join(env.d, "none.env"),
                 GATE_BIND="127.0.0.1", GATE_STATE_DIR=env.state_dir, GATE_POWER_PROFILES=env.profiles,
                 GATE_BENCH_TOKEN=BENCH_TOKEN, GATE_PROC_DIR=env.proc, GATE_TICK_S="0.25", GATE_IDLE_S="1.5", GATE_BATCH_TTL_S="7200", GATE_IDLE_VIDPOST="60",
                 GATE_INVENTORY_S="0")                        # the inventory loop is off here; inventory_scenario turns it on
        if token:
            e["GATE_TOKEN"] = token
        for n, p in self.ports.items():
            e["GATE_PORT_" + n.upper().replace("-", "_")] = str(p)
        e.update(extra or {})
        self.clock, self.shift = os.path.join(env.d, f"clock-{len(_GATES)}"), 0.0   # one per gate (env.d may serve several)
        open(self.clock, "w").write("0")
        e["GATE_TEST_CLOCK"] = self.clock                    # advance() moves the gate's clock instead of sleeping
        e["GATE_TEST_PARENT"] = str(os.getpid())             # the gate exits if this test dies first (no orphan left to reach the real docker)
        e["GATE_TEST_SENTINEL"] = env.bin                    # ...or if its stub folder is gone; with it set the gate runs only these stubs
        # The gate binds its own port, so that one is let go just before the start; another test can still take it while python starts
        # (seconds on a loaded machine). Then the gate exits on "Address already in use", and /healthz may even answer from that other
        # process: wait for this gate's own "gate listening on" line, and start again on a new port if it lost its port.
        for _ in range(3):
            self.port = free_port(hold=True)
            e["GATE_PORT"] = str(self.port)
            self.e = e
            self.log = tempfile.NamedTemporaryFile("w+", delete=False)
            release_port(self.port)
            self.p = subprocess.Popen([sys.executable, "-I", GATE_PY], env=e, stdout=self.log, stderr=subprocess.STDOUT)
            if self not in _GATES:
                _GATES.append(self)
            if not wait:
                return
            mine = f"gate listening on 127.0.0.1:{self.port}"   # a loaded machine (the battery runs many tests at once) can take seconds to start python
            end = time.time() + 30
            while time.time() < end and self.p.poll() is None and mine not in self.logtext():
                time.sleep(0.05)
            if self.p.poll() is None or "Address already in use" not in self.logtext():
                break
        if self.p.poll() is None:
            wait_until(lambda: self._healthz(), 30)

    def _healthz(self):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{self.port}/healthz", timeout=2)
            return True
        except Exception:
            return False

    def req(self, path, body=None, token=DEFAULT, raw=None, method=None):
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        if token is DEFAULT:                                # the default token of a bench call is the bench token
            token = BENCH_TOKEN if path.startswith("/bench/") else TOKEN
        h = {"Content-Type": "application/json"}
        if token:
            h["Authorization"] = f"Bearer {token}"
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=h, method=method or ("POST" if data is not None else "GET"))
        try:
            with urllib.request.urlopen(r, timeout=30) as x:
                return x.status, x.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    def j(self, path, body=None, **kw):
        code, text = self.req(path, body, **kw)
        try:
            return code, json.loads(text)
        except ValueError:
            return code, text

    def wake(self, name, stack="stackA", mode="interactive", batch=None, jobs=None, bench=None):
        b = {"port": self.ports[name], "stack": stack, "mode": mode}
        if mode == "batch":
            b.update(batch=batch, jobs=jobs)
        if bench is not None:
            b["bench"] = bench
        return self.j("/wake", b)

    def state(self):
        return self.j("/state")[1]

    def advance(self, s, ticks=1):
        """The gate's clock jumps `s` seconds forward (GATE_TEST_CLOCK) instead of a real sleep through an idle time or an expiry.
        Ticks are counted by their `docker ps` calls (two per tick; the test sends no request meanwhile). The jump waits for the tick
        in progress to end: it may have read a service's /status before the test changed it, and must not judge that with the new
        time. Then `ticks` whole ticks run on the new time. ticks=0: only the jump, no waiting."""
        ps = lambda: self.env.st().get("ps", 0)
        n = ps()
        if ticks:
            wait_until(lambda: ps() >= n + 2, 10)
        self.shift += s
        open(self.clock + ".tmp", "w").write(repr(self.shift)); os.replace(self.clock + ".tmp", self.clock)
        if ticks:
            n = ps(); wait_until(lambda: ps() >= n + 2 * ticks + 2, 10)

    def logtext(self):
        self.log.flush(); return open(self.log.name).read()

    def stop(self):
        self.p.terminate()
        try:
            self.p.wait(5)
        except subprocess.TimeoutExpired:
            self.p.kill()
        for p in self.ports.values():                        # the service ports no FakeService took
            release_port(p)


class FakeService:
    """A service's /status (the gate reads it to see that a job is running) and /healthz (ready when `healthy`)."""

    def __init__(self, port):
        self.state = "idle"
        self.healthy = True
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = json.dumps({"state": me.state, "queued": 0}).encode()
                self.send_response(503 if self.path == "/healthz" and not me.healthy else 200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        held = _HELD.pop(port, None)
        if held is None:
            self.srv = ThreadingHTTPServer(("127.0.0.1", port), H)
        else:                                                # the port free_port held for it: no moment where another process can take it
            self.srv = ThreadingHTTPServer(("127.0.0.1", port), H, bind_and_activate=False)
            self.srv.socket.close()
            self.srv.socket = held
            self.srv.server_name, self.srv.server_port = "127.0.0.1", port
            self.srv.server_activate()
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()   # shutdown() waits one poll


def port_hold_unit():
    """free_port(hold=True): the port stays bound by this test until its FakeService takes it, so another process cannot bind it
    meanwhile, and the gate still finds nothing listening there."""
    p = free_port(hold=True)
    other = socket.socket()
    other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)       # what an HTTP server of another test sets
    try:
        other.bind(("127.0.0.1", p)); taken = True
    except OSError:
        taken = False
    finally:
        other.close()
    check("port hold: another bind of a held port fails", taken, False)
    try:
        socket.create_connection(("127.0.0.1", p), timeout=2).close(); refused = False
    except OSError:
        refused = True
    check("port hold: nothing listens on it (refused, like a closed port)", refused, True)
    check("port hold: never handed out twice by this process", p in {free_port() for _ in range(300)}, False)
    fk = FakeService(p)
    try:
        code = urllib.request.urlopen(f"http://127.0.0.1:{p}/healthz", timeout=5).status
    finally:
        fk.srv.shutdown(); fk.srv.server_close()
    check("port hold: the FakeService takes the held socket and answers", (code, p in _HELD), (200, False))


def need_override_scenario():
    """GATE_NEED_<SERVICE>: the VRAM need of a service on this card (a 6 GB card with a smaller LLM)."""
    sys.path.insert(0, HERE)
    import gate
    c = gate.Config({"GATE_ENV_FILE": "/nonexistent", "GATE_TOKEN": "t", "GATE_NEED_LLM": "5000"})
    check("need override: GATE_NEED_LLM replaces the measured default", c.service_need("llm"), 5000)
    check("need override: other services keep their default", c.service_need("imggen"), gate.SERVICES["imggen"][1])
    c2 = gate.Config({"GATE_ENV_FILE": "/nonexistent", "GATE_TOKEN": "t", "GATE_NEED_TTS_HQ": "4000"})
    check("need override: dashes in the name become underscores", c2.service_need("tts-hq"), 4000)
    ef = os.path.join(tempfile.mkdtemp(), "host.env")
    open(ef, "w").write("GATE_TOKEN=t\nHOST_SUNSHINE_PORT=48989\nHOST_OTHER=from-file\nNOT_HOST=x\n")
    code = "import sys, os; sys.path.insert(0, %r); import gate; gate.Config(); print(os.environ.get('HOST_SUNSHINE_PORT'), os.environ.get('HOST_OTHER'), os.environ.get('NOT_HOST'))" % HERE
    out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, env={"GATE_ENV_FILE": ef, "HOST_OTHER": "from-process", "PATH": os.environ["PATH"]}).stdout.strip()
    check("a real start exports the file's HOST_* settings to the process (the process's own value wins, other names stay out)", out, "48989 from-process None")
    check("host_control reads the host's Sunshine base port from HOST_SUNSHINE_PORT, 47989 when unset or odd", [__import__("host_control").sunshine_port(e) for e in ({}, {"HOST_SUNSHINE_PORT": "48989"}, {"HOST_SUNSHINE_PORT": "x"})], [47989, 48989, 47989])


def llm_slots_unit():
    """GATE_LLM_SLOTS_DIR: the llm prompt cache is saved before the stop, restored after the start, shown in /state, expired after its TTL."""
    sys.path.insert(0, HERE)
    import gate as G
    import tempfile
    stubs = Env()                                            # state() runs docker ps and nvidia-smi: the stubs, never the host's
    keep = {k: os.environ.get(k) for k in ("PATH", "STUB_STATE")}
    os.environ.update(PATH=stubs.bin + os.pathsep + os.environ.get("PATH", ""), STUB_STATE=stubs.sp)
    d = tempfile.mkdtemp()
    slots, state = os.path.join(d, "slots"), os.path.join(d, "state")
    os.makedirs(slots)
    cfg = G.Config({"GATE_TOKEN": "x", "GATE_ENV_FILE": os.path.join(d, "none.env"), "GATE_STATE_DIR": state,
                    "GATE_LLM_SLOTS_DIR": slots, "GATE_LLM_SLOTS": "2", "GATE_POWER_PROFILES": os.path.join(d, "none.conf")})
    g = G.Gate(cfg)
    kv = {0: 0, 1: 26000}                                    # what the fake server holds per slot
    calls = []

    def fake_call(path, body, timeout):
        calls.append(path)
        i = int(path.split("/")[2].split("?")[0])
        if "save" in path:
            if kv[i]:
                open(os.path.join(slots, body["filename"]), "w").write("x")
            return {"id_slot": i, "n_saved": kv[i]}
        return {"id_slot": i, "n_restored": kv[i]}
    g._llm_call = fake_call
    g._service_get = lambda svc, path: (200, b"ok")
    g.last_stack["llm"] = "stack-a"
    g.llm_save()
    meta = g.llm_saved()
    check("llm slots: the save keeps who and how many tokens", (meta["stack"], meta["tokens"], meta["slots"]), ("stack-a", 26000, {"1": 26000}))
    check("llm slots: an empty slot leaves no file", sorted(os.listdir(slots)), ["slot1.bin"])
    calls.clear()
    check("llm slots: the restore puts back the saved slots only", (g.llm_restore(), calls), ({"stack": "stack-a", "tokens": 26000}, ["/slots/1?action=restore"]))
    g.running.add("llm")
    check("llm slots: /state shows the saved cache, and the tokens of each slot", {k: v for k, v in (g.state()["services"]["llm"]["saved"] or {}).items() if k != "at"},
          {"stack": "stack-a", "tokens": 26000, "slots": {"1": 26000}})
    check("llm slots: past the TTL it is gone, files too", (g.llm_saved(now=time.time() + 25 * 3600), os.listdir(slots)), (None, []))
    g2 = G.Gate(G.Config({"GATE_TOKEN": "x", "GATE_ENV_FILE": os.path.join(d, "none.env"), "GATE_STATE_DIR": state,
                          "GATE_POWER_PROFILES": os.path.join(d, "none.conf")}))
    check("llm slots: off without GATE_LLM_SLOTS_DIR (no 'saved' in /state)", "saved" in g2.state()["services"]["llm"], False)
    for k, v in keep.items():                                 # a crash above leaves the stubs first in PATH: the safe side
        os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def main_scenario():
    env = Env()
    g = Gate(env)
    fakes = {n: FakeService(g.ports[n]) for n in NAMES}
    svc = fakes["imggen"]
    P = g.ports

    # --- basics, auth, validation
    check("healthz needs no token", g.req("/healthz", token=None), (200, "ok gate"))
    check("state without token", g.req("/state", token=None)[0], 401)
    check("state wrong token", g.req("/state", token="nope")[0], 401)
    check("wake wrong token", g.req("/wake", {"port": P["llm"], "stack": "a"}, token="nope")[0], 401)
    s = g.state()
    check("state gpu", s["gpu"], {"name": "NVIDIA GeForce RTX 3060 Ti", "limit_w": 200, "default_w": 200, "min_w": 100, "max_w": 200, "free_mb": 7000, "draw_w": 120.0})   # draw_w: the card's real draw, read by the power budget
    check("state blocked none", s["blocked"], None)
    check("state services", sorted(s["services"]), sorted(NAMES + EXT))
    check("state bench none", s["bench"], None)
    check("sleep_ok: nothing up, no lease, no bench: the host may suspend", (s["sleep_ok"], s["sleep_why"]), (True, []))
    check("state external service shape", s["services"]["resolve"],
          {"port": P["resolve"], "running": False, "leases": 0, "mode": None, "idle_left_s": None, "last_ready_s": None, "close": None})
    check("state service shape", s["services"]["llm"], {"port": P["llm"], "running": False, "leases": 0, "mode": None, "idle_left_s": None, "last_ready_s": None})
    check("wake unknown port", g.j("/wake", {"port": 9, "stack": "a"}), (404, {"why": "unknown"}))
    check("wake container missing", g.wake("mosher"), (503, {"why": "not_installed"}))
    check("wake bad json", g.req("/wake", raw=b"{nope")[0], 400)
    check("wake empty body", g.req("/wake", raw=b"")[0], 400)
    check("wake bad mode", g.j("/wake", {"port": P["llm"], "stack": "a", "mode": "x"})[0], 400)
    check("wake batch without id", g.j("/wake", {"port": P["llm"], "stack": "a", "mode": "batch"})[0], 400)
    check("wake bad jobs", g.j("/wake", {"port": P["llm"], "stack": "a", "mode": "batch", "batch": "b", "jobs": -1})[0], 400)
    check("wake bad port type", g.j("/wake", {"port": "8630", "stack": "a"})[0], 400)
    check("wake bad stack", g.j("/wake", {"port": P["llm"], "stack": "a b/../"})[0], 400)
    check("done bad body", g.j("/done", {"lease": 5})[0], 400)
    check("body over 4 KB", g.req("/wake", raw=b'{"stack": "' + b"a" * 5000 + b'"}')[0], 413)
    check("unknown path", g.req("/nope", {"a": 1})[0], 404)
    check("nothing started so far", env.calls("docker start"), [])

    # --- wake, power apply, refresh
    code, w = g.wake("llm")
    check("wake llm 202", (code, w["running"], w["eta_s"]), (202, False, 60))
    lease_llm = w["lease"]
    check("docker start llm", env.calls("docker start"), ["docker start llm"])
    check("power 130 with the fixed argv", env.calls("sudo"), ["sudo -n /usr/bin/nvidia-smi -pl 130"])
    check("limit applied", env.st()["limit"], 130)
    check("done 200", g.j("/done", {"lease": lease_llm}), (200, {"done": 1, "closed": False}))
    code, w2 = g.wake("llm")
    check("wake again 200 same lease", (code, w2), (200, {"lease": lease_llm, "running": True, "eta_s": 0}))
    s = g.state()["services"]["llm"]
    check("state running llm", (s["running"], s["leases"], s["mode"]), (True, 1, "interactive"))
    st_all = g.state()
    check("sleep_ok: a running service with a lease keeps the host awake", (st_all["sleep_ok"], "running:llm" in st_all["sleep_why"], "lease:llm" in st_all["sleep_why"]),
          (False, True, True))
    check("idle_left_s counts down", 0 <= s["idle_left_s"] <= 1, True)
    code, w = g.wake("transcoder")
    check("wake transcoder 202", (code, w["eta_s"]), (202, 30))
    lease_tr = w["lease"]
    check("lower profile keeps the higher limit", (env.st()["limit"], len(env.calls("sudo"))), (130, 1))

    # --- refusals
    check("vidgen exclusive while llm runs", g.wake("vidgen"), (409, {"why": "exclusive"}))
    env.mod(free=1000)
    check("stt refused for vram", g.wake("stt"), (409, {"why": "vram"}))
    _ref = [x for x in g.logtext().splitlines() if "refuse stt" in x]
    check("a refusal for room is logged with the need, the free memory and who holds what (llm: held by stackA, in use)",
          (len(_ref) == 1, "vram (needs " in _ref[0], "free 1000 MB" in _ref[0], "llm " in _ref[0], "/interactive" in _ref[0]), (True,) * 5)
    check("upscaler fits in 1000 MB", g.wake("upscaler")[0], 202)
    g.j("/off", {"stack": "stackA", "port": P["upscaler"]})
    env.mod(free=7000)
    open(os.path.join(env.state_dir, "busy"), "w").close()
    check("busy refuses a new wake", g.wake("stt"), (409, {"why": "busy"}))
    check("busy shows in state", g.state()["blocked"], "busy")
    check("busy keeps a running service", g.wake("llm")[0], 200)
    os.unlink(os.path.join(env.state_dir, "busy"))
    # maintenance with an end time refuses new wakes with the end, shows in state, keeps what runs, and ends by itself
    import importlib.util as _ilu
    _ms = _ilu.spec_from_file_location("maintenance", os.path.join(HERE, "maintenance.py")); mt = _ilu.module_from_spec(_ms); _ms.loader.exec_module(mt)
    m_end = int(time.time()) + 600
    mt.turn_on(10, "cleaning", sdir=env.state_dir)
    check("maintenance refuses a new wake and says until when", (g.wake("stt")[0], g.wake("stt")[1]["why"], abs(g.wake("stt")[1]["until"] - m_end) <= 2),
          (409, "maintenance", True))
    check("maintenance shows in state with its note", (g.state()["blocked"], g.state()["maintenance"]["why"]), ("maintenance", "cleaning"))
    check("maintenance keeps a running service", g.wake("llm")[0], 200)
    mt.turn_on(10, sdir=env.state_dir, now=time.time() - 3600)          # an end time already past: off, and the file is gone
    check("maintenance past its end turns itself off", (g.state()["blocked"], os.path.exists(os.path.join(env.state_dir, "maintenance"))), (None, False))
    open(os.path.join(env.state_dir, "maintenance"), "w").write("{not json")
    check("an unreadable maintenance file counts as on with no end (fail closed)", g.wake("stt")[1], {"why": "maintenance", "until": None, "owner": "operator"})
    os.unlink(os.path.join(env.state_dir, "maintenance"))
    os.makedirs(os.path.join(env.proc, "4242"))
    open(os.path.join(env.proc, "4242", "cmdline"), "wb").write(b"/usr/bin/vrserver\0--secret-arg\0")
    code, text = g.req("/wake", raw=json.dumps({"port": P["stt"], "stack": "stackA"}).encode())
    check("VR refuses", (code, json.loads(text)), (409, {"why": "vr"}))
    check("VR answer hides the process", "vrserver" in text or "secret" in text, False)
    check("VR shows in state", g.state()["blocked"], "vr")
    shutil.rmtree(os.path.join(env.proc, "4242"))
    os.makedirs(os.path.join(env.proc, "4243"))
    open(os.path.join(env.proc, "4243", "cmdline"), "wb").write(b"/opt/resolve/bin/resolve\0")
    check("Resolve refuses", g.wake("stt"), (409, {"why": "vr"}))
    shutil.rmtree(os.path.join(env.proc, "4243"))
    check("free again", g.state()["blocked"], None)
    check("refusals started nothing but llm, transcoder, upscaler", env.calls("docker start"), ["docker start llm", "docker start transcoder", "docker start upscaler"])

    # --- off: another stack's lease keeps the service
    code, wb = g.wake("llm", stack="stackB")
    check("second stack lease", (code, wb["lease"] != lease_llm), (200, True))
    check("off one port, other stack holds it", g.j("/off", {"stack": "stackA", "port": P["llm"]}), (200, {"stopped": []}))
    check("llm still up", env.running("llm"), True)
    check("off all of stack B", g.j("/off", {"stack": "stackB", "port": None}), (200, {"stopped": ["llm"]}))
    check("llm stopped", env.running("llm"), False)
    check("limit follows the remaining service", wait_until(lambda: env.st()["limit"] == 100), True)
    check("off unknown port", g.j("/off", {"stack": "stackB", "port": 9})[0], 404)

    # --- idle: a wake without done is a job in flight
    g.advance(3.2)
    check("in-flight job is never idle-stopped", env.running("transcoder"), True)
    g.j("/done", {"lease": lease_tr})
    g.advance(2)
    check("idle stop after done", wait_until(lambda: not env.running("transcoder"), 6), True)
    check("limit restored to what was found", wait_until(lambda: env.st()["limit"] == 200), True)
    led = env.ledger()
    by = {r["service"]: r for r in led}
    check("ledger services", sorted(by), ["llm", "transcoder", "upscaler"])
    check("ledger llm reason and stacks", (by["llm"]["stop_reason"], by["llm"]["stacks"]["stackA"], sorted(by["llm"]["stacks"])),
          ("off", {"jobs": 1, "mode": "interactive", "batches": []}, ["stackA", "stackB"]))
    check("ledger transcoder", (by["transcoder"]["stop_reason"], by["transcoder"]["stacks"]["stackA"]["jobs"]), ("idle", 1))
    check("ledger fields", sorted(set(by["llm"]) - {"ready_s"}), ["end", "limit_w", "seconds", "service", "stacks", "start", "stop_reason", "wh"])
    check("ledger: the llm start was timed (its fake /healthz answers at once)", isinstance(by["llm"].get("ready_s"), (int, float)), True)
    check("ledger energy counted", by["transcoder"]["wh"] > 0, True)
    check("ledger has no tokens", TOKEN in open(os.path.join(env.state_dir, "usage.jsonl")).read(), False)

    # --- the service's own /status keeps it alive
    code, w = g.wake("imggen")
    check("wake imggen 202", (code, w["eta_s"]), (202, 150))
    g.j("/done", {"lease": w["lease"]})
    svc.state = "running"
    g.advance(3.2)
    check("running job keeps the service", env.running("imggen"), True)
    svc.state = "idle"
    g.advance(2)
    check("idle then stops", wait_until(lambda: not env.running("imggen"), 6), True)
    check("limit restored again", wait_until(lambda: env.st()["limit"] == 200), True)

    # --- batch: counts dones, holds the service, closes after N
    code, w = g.wake("transcoder", mode="batch", batch="b1", jobs=2)
    lease_b = w["lease"]
    check("batch wake 202", code, 202)
    check("batch done 1", g.j("/done", {"lease": lease_b}), (200, {"done": 1, "closed": False}))
    g.advance(3.2)
    check("batch lease holds past idle", env.running("transcoder"), True)
    check("batch mode in state", g.state()["services"]["transcoder"]["mode"], "batch")
    check("batch idle_left unknown", g.state()["services"]["transcoder"]["idle_left_s"], None)
    check("batch done 2 closes", g.j("/done", {"lease": lease_b}), (200, {"done": 2, "closed": True}))
    check("service stopped at once", env.running("transcoder"), False)
    r = [x for x in env.ledger() if x["service"] == "transcoder"][-1]
    check("ledger batch", (r["stop_reason"], r["stacks"]["stackA"]), ("batch_done", {"jobs": 2, "mode": "batch", "batches": ["b1"]}))
    check("done on a closed lease", g.j("/done", {"lease": lease_b})[0], 404)

    # --- batch done does not stop a service another lease holds
    code, wi = g.wake("transcoder", stack="stackB")
    g.j("/done", {"lease": wi["lease"]})
    code, wb = g.wake("transcoder", mode="batch", batch="b2", jobs=1)
    check("batch joins running service", (code, wb["running"]), (200, True))
    check("batch closes, interactive holder keeps it", (g.j("/done", {"lease": wb["lease"]})[1]["closed"], env.running("transcoder")), (True, True))
    check("off stops it", g.j("/off", {"stack": "stackB"}), (200, {"stopped": ["transcoder"]}))

    # --- release
    code, wb = g.wake("upscaler", mode="batch", batch="b3", jobs=None)
    check("until-end batch wake", code, 202)
    check("release close=true", g.j("/release", {"lease": wb["lease"], "close": True}), (200, {"stopped": ["upscaler"]}))
    check("upscaler stopped", env.running("upscaler"), False)
    check("ledger released", [x for x in env.ledger() if x["service"] == "upscaler"][-1]["stop_reason"], "released")
    check("release unknown lease", g.j("/release", {"lease": wb["lease"], "close": True})[0], 404)
    check("release needs a bool", g.j("/release", {"lease": "abc", "close": "yes"})[0], 400)
    code, wi = g.wake("upscaler")
    g.j("/done", {"lease": wi["lease"]})
    check("release close=false", g.j("/release", {"lease": wi["lease"], "close": False}), (200, {"stopped": []}))
    check("still up after close=false", env.running("upscaler"), True)
    g.advance(2)
    check("then the idle rule stops it", wait_until(lambda: not env.running("upscaler"), 6), True)

    # --- a service started by hand follows the idle rule
    env.mod_container("tts-hq", "running")
    wait_until(lambda: "found tts-hq running without a lease" in g.logtext())   # adopted: its idle clock starts now
    g.advance(2)
    check("hand-started service is stopped when idle", wait_until(lambda: not env.running("tts-hq"), 6), True)
    wait_until(lambda: [x for x in env.ledger() if x["service"] == "tts-hq"], 3)
    check("hand-started run in ledger", [x["stop_reason"] for x in env.ledger() if x["service"] == "tts-hq"], ["idle"])

    # --- per-service idle override
    code, w = g.wake("vidpost")
    g.j("/done", {"lease": w["lease"]})
    check("idle override shows", g.state()["services"]["vidpost"]["idle_left_s"] > 30, True)
    g.j("/off", {"stack": "stackA"})

    # --- power: clamp, failure, someone else, start failure
    env.mod(limit=110, max=120)
    code, w = g.wake("llm")
    check("clamped to the card's maximum", env.st()["limit"], 120)
    g.j("/off", {"stack": "stackA"})
    check("restored to found after clamp", wait_until(lambda: env.st()["limit"] == 110), True)
    env.mod(limit=200, max=200, sudo_fail=True)
    code, w = g.wake("llm")
    check("wake works when power fails", code, 202)
    check("failure is logged", "FAILED" in g.logtext(), True)
    g.j("/off", {"stack": "stackA"})
    env.mod(sudo_fail=False)
    check("failed power leaves limit alone", env.st()["limit"], 200)
    code, w = g.wake("llm")
    env.mod(limit=150)
    g.j("/off", {"stack": "stackA"})
    check("someone else's change is left", env.st()["limit"], 150)
    check("and logged", "changed by someone else" in g.logtext(), True)
    env.mod(limit=200, start_fail=["stt"])
    check("docker start failure", g.wake("stt"), (503, {"why": "start_failed"}))
    check("no power change for a failed start", env.st()["limit"], 200)
    check("no unexpected tool calls", env.calls("UNEXPECTED"), [])
    check("token never in the log", TOKEN in g.logtext(), False)
    for f in fakes.values():
        f.srv.shutdown()
    g.stop()


def orphan_scenario():
    """A gate whose test is gone exits by itself (its temp folder with the docker/sudo stubs may be gone too, and then its PATH
    reaches the real ones). A short-lived parent starts a gate with GATE_TEST_PARENT = its own pid and exits at once."""
    env = Env()
    g = Gate(env)
    try:
        e = dict(g.e, GATE_PORT=str(free_port()))
        code = ("import subprocess, sys, os, json; e = json.loads(sys.argv[1]); e['GATE_TEST_PARENT'] = str(os.getpid()); "
                "p = subprocess.Popen([sys.executable, '-I', sys.argv[2]], env=e, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, "
                "start_new_session=True); print(p.pid)")
        child = int(subprocess.run([sys.executable, "-c", code, json.dumps(e), GATE_PY], capture_output=True, text=True, timeout=20).stdout.strip())
        def gone():
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return True
            return open(f"/proc/{child}/stat").read().split()[2] == "Z" if os.path.exists(f"/proc/{child}/stat") else True
        check("orphan: a gate whose test died exits by itself within seconds", wait_until(gone, 8.0), True)
        if not gone():
            os.kill(child, 9)
        check("orphan: a gate whose test is alive keeps running", g.p.poll(), None)
    finally:
        g.p.terminate(); g.p.wait(10)


def sentinel_unit():
    """The test-only guards of gate.py. test_gone_reason / start_test_watch answer for a gone stub folder or test, and do nothing at
    all without the test variables (production); guard_test_commands refuses every program when the stub folder is gone and any
    docker/sudo/nvidia-smi that is not the stub inside it (run in a child process: it patches subprocess)."""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location("gate_sentinel", GATE_PY); gm = _ilu.module_from_spec(spec); spec.loader.exec_module(gm)
    d = tempfile.mkdtemp(prefix="sentinel-")
    sent = os.path.join(d, "bin"); os.makedirs(sent)
    gone = os.path.join(d, "no-such-folder")
    check("sentinel: the folder is there, the test is alive -> keep running", gm.test_gone_reason({"GATE_TEST_SENTINEL": sent, "GATE_TEST_PARENT": str(os.getpid())}), None)
    check("sentinel: the folder is gone -> exit", "stub folder" in (gm.test_gone_reason({"GATE_TEST_SENTINEL": gone}) or ""), True)
    dead = subprocess.Popen([sys.executable, "-c", "pass"]); dead.wait()
    check("sentinel: the test's pid is dead -> exit", "is gone" in (gm.test_gone_reason({"GATE_TEST_PARENT": str(dead.pid)}) or ""), True)
    check("production: no test variable -> never a reason to exit, whatever else is missing",
          (gm.test_gone_reason({}), gm.test_gone_reason({"GATE_STATE_DIR": gone, "HOME": gone, "PATH": gone})), (None, None))
    check("production: no test variable -> no watch thread at all", (gm.start_test_watch({}, exit_fn=lambda: 1 / 0), gm.start_test_watch({"GATE_TEST_PARENT": "x"}, exit_fn=lambda: 1 / 0)), (None, None))
    # the watch: a fake sleep that removes the folder on its 3rd turn; the exit hook records instead of exiting
    box = {"n": 0, "exits": 0, "log": []}
    def fake_sleep(_s):
        box["n"] += 1
        if box["n"] == 3:
            shutil.rmtree(sent)
        if box["exits"]:
            time.sleep(60)                                   # the thread must have ended: never reached
    def fake_exit():
        box["exits"] += 1
    t = gm.start_test_watch({"GATE_TEST_SENTINEL": sent}, log=box["log"].append, exit_fn=fake_exit, interval=0.01, sleep=fake_sleep)
    t.join(5)
    check("sentinel: the watch exits the gate on the turn after the folder disappears, once, and says why", (box["n"], box["exits"], t.is_alive(), len(box["log"]), "stub folder" in box["log"][0]), (3, 1, False, 1, True))
    # the command guard, in a child
    os.makedirs(sent); other = os.path.join(d, "elsewhere"); os.makedirs(other)
    marks = {}
    for where, name in ((sent, "stub"), (other, "other")):
        marks[name] = os.path.join(d, name + ".mark")
        for prog in ("docker", "sudo", "nvidia-smi"):
            open(os.path.join(where, prog), "w").write(f"#!/bin/sh\necho {name} >> {marks[name]}\necho out\n"); os.chmod(os.path.join(where, prog), 0o755)
    code = ("import importlib.util, json, sys; spec = importlib.util.spec_from_file_location('g', sys.argv[1]); g = importlib.util.module_from_spec(spec); spec.loader.exec_module(g); "
            "print(json.dumps([g.run_cmd(['docker', 'ps']), g.run_cmd(['sudo', '-n', 'x']), g.run_cmd(['nvidia-smi']), g.run_cmd(['echo', 'plain'])]))")
    def child(path, with_sentinel, sentinel=sent):
        e = {"PATH": path, "HOME": d}
        if with_sentinel:
            e["GATE_TEST_SENTINEL"] = sentinel
        r = subprocess.run([sys.executable, "-I", "-c", code, GATE_PY], env=e, capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout) if r.stdout.strip() else r.stderr[-300:]
    def marked(name):
        return os.path.exists(marks[name]) and len(open(marks[name]).read().split())
    ok = child(sent + os.pathsep + "/usr/bin:/bin", True)
    check("guard: with the stubs first in PATH docker, sudo and nvidia-smi run (the stubs)", (ok[:3], marked("stub")), ([[0, "out\n"]] * 3, 3))
    os.unlink(marks["stub"])
    ref = child(other + os.pathsep + "/usr/bin:/bin", True)
    check("guard: a docker/sudo/nvidia-smi found outside the stub folder is refused (127) and never run", (ref[:3], marked("other"), ref[3]), ([[127, ""]] * 3, False, [0, "plain\n"]))
    shutil.rmtree(sent)
    nof = child(other + os.pathsep + "/usr/bin:/bin", True)
    check("guard: the stub folder gone -> every program refused, even a harmless one, and the real PATH is never reached",
          (nof, marked("other")), ([[127, ""]] * 4, False))
    prod = child(other + os.pathsep + "/usr/bin:/bin", False)
    check("production: without GATE_TEST_SENTINEL the guard is off (the program on PATH runs)", (prod[:3], marked("other"), prod[3]), ([[0, "out\n"]] * 3, 3, [0, "plain\n"]))
    shutil.rmtree(d, True)


def sentinel_scenario():
    """Real processes: a gate whose stub folder disappears exits by itself (its test is still alive), and a gate without any test
    variable never exits for that reason. The second one has an empty PATH: it cannot reach any real docker, sudo or nvidia-smi."""
    env = Env()
    g = Gate(env, extra={"GATE_TEST_WATCH_S": "0.2"})
    time.sleep(1.0)
    check("sentinel: the gate under test runs while its stub folder exists", g.p.poll(), None)
    base = dict(g.e)
    shutil.rmtree(env.bin)
    check("sentinel: the stub folder removed (test still alive) -> the gate exits within seconds", wait_until(lambda: g.p.poll() is not None, 6.0), True)
    if g.p.poll() is None:
        g.p.kill()
    check("sentinel: and it said why", "stub folder is gone: exiting" in g.logtext(), True)
    nobin = tempfile.mkdtemp(prefix="nobin-")
    e = {k: v for k, v in base.items() if k not in ("GATE_TEST_PARENT", "GATE_TEST_SENTINEL")}
    e.update(PATH=nobin, GATE_PORT=str(free_port()))
    log = tempfile.NamedTemporaryFile("w+", delete=False)
    p = subprocess.Popen([sys.executable, "-I", GATE_PY], env=e, stdout=log, stderr=subprocess.STDOUT)
    try:
        shutil.rmtree(env.d, True)                           # every folder a test could name is gone, and no test variable is set
        time.sleep(2.0)
        check("production: no test variable -> the gate keeps running with those folders gone", p.poll(), None)
    finally:
        p.kill(); p.wait(10); shutil.rmtree(nobin, True)


def watch_state_scenario():
    """GET /state carries the last selfcheck and driver-watch results as fixed words and numbers (gpu-host/GPU_WATCH.md)."""
    env = Env()
    g = Gate(env)
    st = g.state()
    check("watch: nothing run yet -> both null", (st["selfcheck"], st["driver_watch"]), (None, None))
    check("watch: /state carries the host uptime (the gate's own age when /proc/uptime is not there)", isinstance(st["up_s"], int) and 0 <= st["up_s"] < 60, True)
    open(os.path.join(env.proc, "uptime"), "w").write("93784.12 351234.55\n")
    check("watch: up_s is the host uptime when /proc/uptime is readable", g.state()["up_s"], 93784)
    open(os.path.join(env.proc, "uptime"), "w").write("garbage")
    check("watch: an unreadable /proc/uptime falls back to the gate's own age", 0 <= g.state()["up_s"] < 60, True)
    os.unlink(os.path.join(env.proc, "uptime"))
    os.makedirs(env.state_dir, exist_ok=True)
    now = int(time.time())
    open(os.path.join(env.state_dir, "selfcheck.json"), "w").write(json.dumps(
        {"at": now - 120, "verdict": "degraded", "reasons": ["ratio_low", "evil /home/x", 7, "no_reference", "cap_mismatch", "no_gate_token", "no_bench_token", "bench_ttl_short"], "driver": "595.71.05", "extra_cost_pct": 35,
         "ratio": 0.5, "gpu": {"name": "secret"}, "fingerprint": {"kernel": "k"}}))
    open(os.path.join(env.state_dir, "driver_watch.json"), "w").write(json.dumps(
        {"at": now - 3600, "updates": "same_branch", "newest": "595.80.01", "kernel_pending": True, "dkms_gap": False, "boot_low": 1,
         "advice": ["sudo apt install /secret/path"], "installed": "595.71.05"}))
    st = g.state()
    sc, dw = st["selfcheck"], st["driver_watch"]
    check("watch: selfcheck shows only verdict, known reasons, age, driver, cost, unlock drift", (sorted(sc), sc["verdict"], sc["reasons"], sc["driver"], sc["extra_cost_pct"], 118 <= sc["age_s"] <= 130),
          (["age_s", "driver", "extra_cost_pct", "reasons", "unlock_drift", "verdict"], "degraded", ["ratio_low", "no_reference", "cap_mismatch", "no_gate_token", "no_bench_token", "bench_ttl_short"], "595.71.05", 35, True))
    check("watch: driver_watch shows fixed words, booleans only where true", (sorted(dw), dw["updates"], dw["newest"], dw["kernel_pending"], dw["boot_low"], dw["dkms_gap"], 3590 <= dw["age_s"] <= 3640),
          (["age_s", "apt_stale", "boot_low", "dkms_gap", "kernel_pending", "newest", "security", "security_fix", "unlock_mismatch", "unlock_upstream", "update_class", "updates"],
           "same_branch", "595.80.01", True, False, False, True))
    check("watch: a result from before the security fields: those are null", (dw["security"], dw["update_class"], dw["unlock_upstream"], dw["security_fix"]), (None, None, None, None))
    check("watch: no path, advice text or gpu detail leaks into /state", any(x in json.dumps(st) for x in ("/secret", "/home", "secret", "advice", "kernel\"")), False)
    open(os.path.join(env.state_dir, "driver_watch.json"), "w").write(json.dumps(
        {"at": now - 60, "updates": "same_branch", "newest": "595.91.07", "security": "fix_available", "update_class": "security", "unlock_upstream": "stable_newer",
         "security_detail": {"fixed_in": "595.91.07", "bulletin": "5861", "state": "vulnerable_fix_in_repo", "why": "/home/x"}}))
    dw = g.state()["driver_watch"]
    check("watch: security words and the fixed version pass through, nothing else of the detail", (dw["security"], dw["update_class"], dw["unlock_upstream"], dw["security_fix"], "5861" in json.dumps(dw), "/home" in json.dumps(dw)),
          ("fix_available", "security", "stable_newer", "595.91.07", False, False))
    open(os.path.join(env.state_dir, "driver_watch.json"), "w").write(json.dumps(
        {"at": now - 60, "updates": "none", "security": "<script>", "update_class": "urgent", "unlock_upstream": 3, "security_detail": {"fixed_in": "../../etc"}}))
    dw = g.state()["driver_watch"]
    check("watch: a word outside the lists or a bad version string is dropped to null", (dw["security"], dw["update_class"], dw["unlock_upstream"], dw["security_fix"]), (None, None, None, None))
    open(os.path.join(env.state_dir, "selfcheck.json"), "w").write(json.dumps({"at": now, "verdict": "great", "reasons": []}))
    open(os.path.join(env.state_dir, "driver_watch.json"), "w").write("not json{")
    st = g.state()
    check("watch: an unknown verdict or an unreadable file is null, the gate keeps answering", (st["selfcheck"], st["driver_watch"], st["gpu"]["name"] is not None), (None, None, True))
    open(os.path.join(env.state_dir, "selfcheck.json"), "w").write(json.dumps({"verdict": "ok", "driver": "../../etc", "extra_cost_pct": "9", "reasons": "x"}))
    check("watch: a bad driver string, text cost and a missing time are dropped", (g.state()["selfcheck"]), {"verdict": "ok", "reasons": [], "age_s": None, "driver": None, "extra_cost_pct": None, "unlock_drift": None})
    g.stop()


def ttl_scenario():
    env = Env()
    g = Gate(env, extra={"GATE_BATCH_TTL_S": "1", "GATE_IDLE_S": "1"})
    code, w = g.wake("transcoder", mode="batch", batch="b", jobs=None)
    check("ttl: batch started", code, 202)
    g.advance(2.5)
    check("ttl: a silent batch lease is dropped and the service idles out", wait_until(lambda: not env.running("transcoder"), 8), True)
    wait_until(lambda: env.ledger(), 3)
    check("ttl: ledger idle", [x["stop_reason"] for x in env.ledger()], ["idle"])
    g.stop()


def startup_scenarios():
    env = Env()
    g = Gate(env, token="", wait=False)
    code = g.p.wait(10)
    check("no token: the gate refuses to start", code != 0, True)
    check("no token: says why", "GATE_TOKEN" in g.logtext(), True)
    # a gate that died with a limit set: the next one restores it when nothing runs
    env = Env()
    env.mod(limit=130)
    os.makedirs(env.state_dir)
    json.dump({"found": 200, "set": 130}, open(os.path.join(env.state_dir, "power.json"), "w"))
    g = Gate(env)
    check("restart restores the found limit", wait_until(lambda: env.st()["limit"] == 200), True)
    g.stop()
    # services keep running when the gate exits, and the run is closed in the ledger
    env = Env()
    g = Gate(env)
    g.wake("llm")
    g.stop()
    check("service survives a gate stop", env.running("llm"), True)
    check("run closed with gate_stop", [x["stop_reason"] for x in env.ledger()], ["gate_stop"])
    # unknown GPU: no power changes
    env = Env()
    env.mod(gpu="Some Other Card")
    g = Gate(env)
    check("unknown GPU still starts", g.wake("llm")[0], 202)
    check("unknown GPU: no sudo call", env.calls("sudo"), [])
    g.stop()
    # block patterns from the config
    env = Env()
    g = Gate(env, extra={"GATE_BLOCK_PROCS": "mygame, other-thing"})
    os.makedirs(os.path.join(env.proc, "77"))
    open(os.path.join(env.proc, "77", "cmdline"), "wb").write(b"/games/mygame\0")
    check("GATE_BLOCK_PROCS replaces the defaults", g.wake("llm"), (409, {"why": "vr"}))
    g.stop()


def ready_scenario():
    """A second wake right after a start is not "running" until the service's own /healthz answers."""
    env = Env()
    g = Gate(env)
    fk = FakeService(g.ports["llm"]); fk.healthy = False
    code, w = g.wake("llm", stack="stackA")
    check("ready: first wake 202", (code, w["running"], w["eta_s"]), (202, False, 60))
    code, w2 = g.wake("llm", stack="stackB")
    check("ready: second wake while booting is 202 with the time left", (code, w2["running"], 1 <= w2["eta_s"] <= 60), (202, False, True))
    code, w3 = g.wake("llm", stack="stackA")
    check("ready: same stack keeps its lease", (code, w3["lease"]), (202, w["lease"]))
    fk.healthy = True
    check("ready: healthy now, 200", g.wake("llm", stack="stackB"), (200, {"lease": w2["lease"], "running": True, "eta_s": 0}))
    fk.healthy = False
    check("ready: once ready it stays ready", g.wake("llm", stack="stackA")[0], 200)
    check("ready: no unexpected calls", env.calls("UNEXPECTED"), [])
    fk.srv.shutdown(); g.stop()
    # a service that never answers: after its budget the gate stops holding callers back
    env = Env()
    g = Gate(env)
    g.wake("tts")
    time.sleep(0.2)
    code, w = g.wake("tts", stack="stackB")
    check("ready: no healthz at all, still within budget -> 202", code, 202)
    g.stop()


def slow_docker_scenario():
    """A slow docker stop or start must not stall other requests (the gateway waits 5 s)."""
    env = Env()
    g = Gate(env, extra={"STUB_STOP_DELAY": "2", "STUB_START_DELAY": "0", "GATE_IDLE_S": "600"})
    fakes = {n: FakeService(g.ports[n]) for n in ("llm", "upscaler")}
    code, w = g.wake("llm")
    g.j("/done", {"lease": w["lease"]})
    box = {}
    t = threading.Thread(target=lambda: box.update(off=g.j("/off", {"stack": "stackA"})))
    t0 = time.time(); t.start(); time.sleep(0.4)
    code, wu = g.wake("upscaler", stack="stackB")
    check("slow stop: another service wakes at once", (code, time.time() - t0 < 1.8), (202, True))
    t1 = time.time(); g.state()
    check("slow stop: /state answers at once", time.time() - t1 < 1.0, True)
    t1 = time.time()
    code, wl = g.wake("llm", stack="stackB")
    check("slow stop: a wake on the stopping service waits for the stop, then starts it", (code, wl["running"], time.time() - t0 >= 1.9), (202, False, True))
    t.join()
    check("slow stop: off answered", box["off"], (200, {"stopped": ["llm"]}))
    check("slow stop: llm is up again", env.running("llm"), True)
    check("slow stop: ledger kept the stop", [x["stop_reason"] for x in env.ledger() if x["service"] == "llm"], ["off"])
    for f in fakes.values():
        f.srv.shutdown()
    g.stop()
    # a slow start: a second wake joins it instead of queueing behind it
    env = Env()
    g = Gate(env, extra={"STUB_START_DELAY": "2"})
    box = {}
    t = threading.Thread(target=lambda: box.update(w=g.wake("imggen", stack="stackA")))
    t.start(); time.sleep(0.6)
    t1 = time.time()
    code, w2 = g.wake("imggen", stack="stackB")
    check("slow start: second wake answers at once with 202", (code, w2["running"], time.time() - t1 < 1.0, 1 <= w2["eta_s"] <= 150), (202, False, True, True))
    check("slow start: state answers", g.state()["services"]["imggen"]["running"] in (True, False), True)
    t.join()
    check("slow start: one docker start only", env.calls("docker start"), ["docker start imggen"])
    check("slow start: both stacks hold the service", g.state()["services"]["imggen"]["leases"], 2)
    check("slow start: leases are different", box["w"][1]["lease"] != w2["lease"], True)
    g.stop()
    # a failed start drops the leases that joined meanwhile
    env = Env(); env.mod(start_fail=["stt"])
    g = Gate(env, extra={"STUB_START_DELAY": "1"})
    t = threading.Thread(target=lambda: box.update(w=g.wake("stt", stack="stackA")))
    t.start(); time.sleep(0.4)
    code, w2 = g.wake("stt", stack="stackB")
    t.join()
    check("failed start: first caller gets 503", box["w"], (503, {"why": "start_failed"}))
    check("failed start: no lease left", g.state()["services"]["stt"]["leases"], 0)
    g.stop()


def inflight_scenario():
    """Overlapping jobs of one stack: the first done must not make the service idle while the second runs."""
    env = Env()
    g = Gate(env, extra={"GATE_IDLE_S": "1.5"})
    code, w = g.wake("llm")
    code, w2 = g.wake("llm")
    check("inflight: same lease", w2["lease"], w["lease"])
    g.j("/done", {"lease": w["lease"]})
    g.advance(3.5)
    check("inflight: one job still running keeps the service", env.running("llm"), True)
    g.j("/done", {"lease": w["lease"]})
    g.j("/done", {"lease": w["lease"]})                      # an extra done never goes below zero
    code, w3 = g.wake("llm")
    g.j("/done", {"lease": w3["lease"]})
    g.advance(2)
    check("inflight: all done, idle stop", wait_until(lambda: not env.running("llm"), 6), True)
    g.stop()


def busy_stop_scenario():
    """Immediate stops (batch done, release, off) leave a service alone when its own /status says it works."""
    env = Env()
    g = Gate(env, extra={"GATE_IDLE_S": "1.5"})
    fk = FakeService(g.ports["imggen"])
    code, w = g.wake("imggen", mode="batch", batch="b", jobs=1)
    fk.state = "running"
    check("busy stop: batch closes", g.j("/done", {"lease": w["lease"]}), (200, {"done": 1, "closed": True}))
    check("busy stop: service left running", env.running("imggen"), True)
    g.advance(2.5)
    check("busy stop: idle rule keeps a working service", env.running("imggen"), True)
    fk.state = "idle"
    g.advance(2)
    check("busy stop: then the idle rule stops it", wait_until(lambda: not env.running("imggen"), 6), True)
    wait_until(lambda: env.ledger(), 3)                     # the ledger line is written just after the stop returns
    check("busy stop: ledger idle", [x["stop_reason"] for x in env.ledger()], ["idle"])
    code, w = g.wake("imggen")
    fk.state = "running"
    check("busy stop: off leaves a working service", g.j("/off", {"stack": "stackA"}), (200, {"stopped": []}))
    code, w = g.wake("imggen", mode="batch", batch="c", jobs=None)
    check("busy stop: release close leaves it too", g.j("/release", {"lease": w["lease"], "close": True}), (200, {"stopped": []}))
    fk.state = "idle"
    g.advance(2)
    check("busy stop: idle again, stops", wait_until(lambda: not env.running("imggen"), 6), True)
    fk.srv.shutdown(); g.stop()


def evict_scenario():
    """exclusive / vram refusals do not count idle services under interactive leases: they are stopped first."""
    env = Env(); env.mod(free=8000, use={"llm": 5200, "imggen": 6500})
    g = Gate(env, extra={"GATE_IDLE_S": "600"})
    fakes = {n: FakeService(g.ports[n]) for n in ("llm", "imggen", "vidgen")}
    code, w = g.wake("imggen")
    g.j("/done", {"lease": w["lease"]})
    check("evict: idle imggen makes room for vidgen", g.wake("vidgen", stack="stackB")[0], 202)
    check("evict: imggen stopped, vidgen up", (env.running("imggen"), env.running("vidgen")), (False, True))
    check("evict: ledger reason", [x["stop_reason"] for x in env.ledger() if x["service"] == "imggen"], ["evicted"])
    check("evict: imggen lease gone", g.state()["services"]["imggen"]["leases"], 0)
    g.j("/off", {"stack": "stackB"})
    # vram: llm idle, imggen needs more than what is free
    code, w = g.wake("llm")
    g.j("/done", {"lease": w["lease"]})
    check("evict: vram, idle llm is stopped for imggen", g.wake("imggen", stack="stackB")[0], 202)
    check("evict: llm stopped for vram", (env.running("llm"), env.running("imggen")), (False, True))
    g.j("/off", {"stack": "stackB"})
    # never evicted: job in flight, busy by its own status, batch lease, no lease at all
    code, w = g.wake("imggen")                               # no done: in flight
    check("evict: in-flight job is not evicted", g.wake("vidgen", stack="stackB"), (409, {"why": "exclusive"}))
    g.j("/done", {"lease": w["lease"]})
    fakes["imggen"].state = "running"
    check("evict: working service is not evicted", g.wake("vidgen", stack="stackB"), (409, {"why": "exclusive"}))
    check("evict: a refusal because the one in the way says it is busy leaves a line too",
          sum("refuse vidgen" in x and "says busy: imggen" in x for x in g.logtext().splitlines()), 1)
    fakes["imggen"].state = "idle"
    g.j("/off", {"stack": "stackA"})
    code, wb = g.wake("imggen", mode="batch", batch="b", jobs=None)
    g.j("/done", {"lease": wb["lease"]})
    check("evict: batch-held service is not evicted", g.wake("vidgen", stack="stackB"), (409, {"why": "exclusive"}))
    g.j("/release", {"lease": wb["lease"], "close": True})
    env.mod_container("imggen", "running")                   # started by hand, nobody holds it
    check("evict: unleased service is left to the idle rule", g.wake("vidgen", stack="stackB"), (409, {"why": "exclusive"}))
    env.mod_container("imggen", "exited")
    # evicting is not enough: the others stay (not stopped for nothing)
    env.mod(use={"llm": 5200, "imggen": 6500, "stt": 4000})
    code, w = g.wake("llm"); g.j("/done", {"lease": w["lease"]})
    env.mod(free=3000)
    check("evict: vram that eviction cannot fix is refused", g.wake("imggen", stack="stackB"), (409, {"why": "vram"}))
    check("evict: llm untouched then", env.running("llm"), True)
    check("evict: no unexpected calls", env.calls("UNEXPECTED"), [])
    for f in fakes.values():
        f.srv.shutdown()
    g.stop()


def power_retry_scenario():
    """The saved limit survives a failed read or a failed restore at the last stop and is restored on a later tick."""
    env = Env()
    g = Gate(env)
    code, w = g.wake("transcoder")                           # profile 100 W
    check("power retry: lowered to 100", env.st()["limit"], 100)
    env.mod(smi_fail=True)
    g.j("/done", {"lease": w["lease"]})
    g.j("/off", {"stack": "stackA"})
    check("power retry: service stopped", wait_until(lambda: not env.running("transcoder")), True)
    check("power retry: unreadable limit does not restore or forget", env.st()["limit"], 100)
    check("power retry: state kept", json.load(open(os.path.join(env.state_dir, "power.json"))), {"found": 200, "set": 100})
    env.mod(smi_fail=False)
    check("power retry: restored on a later tick", wait_until(lambda: env.st()["limit"] == 200, 4), True)
    check("power retry: state dropped after the restore", wait_until(lambda: not os.path.exists(os.path.join(env.state_dir, "power.json"))), True)
    # sudo fails at the restore
    code, w = g.wake("transcoder")
    check("power retry: lowered again", env.st()["limit"], 100)
    env.mod(sudo_fail=True)
    g.j("/done", {"lease": w["lease"]})
    g.j("/off", {"stack": "stackA"})
    time.sleep(1.0)
    check("power retry: failed restore leaves the limit and keeps the state", (env.st()["limit"], os.path.exists(os.path.join(env.state_dir, "power.json"))), (100, True))
    check("power retry: the failure is logged once", g.logtext().count("restore failed, will retry"), 1)
    env.mod(sudo_fail=False)
    check("power retry: restored once sudo works", wait_until(lambda: env.st()["limit"] == 200, 4), True)
    g.stop()
    check("power retry: no unexpected calls", env.calls("UNEXPECTED"), [])


def block_match_scenario():
    """Only the program (argv[0]) counts, not a file or argument that happens to contain a name."""
    env = Env()
    g = Gate(env)

    def proc(pid, *args):
        d = os.path.join(env.proc, str(pid)); os.makedirs(d, exist_ok=True)
        open(os.path.join(d, "cmdline"), "wb").write(b"\0".join(a.encode() for a in args) + b"\0")

    def clear():
        shutil.rmtree(env.proc); os.makedirs(env.proc)

    for i, cmd in enumerate([("tail", "-f", "/home/u/.steam/logs/vrserver.txt"), ("less", "vrserver.txt"), ("sh", "-c", "pgrep -f vrserver"),
                             ("pgrep", "-f", "vrserver"), ("vi", "/opt/resolve/bin/resolve"), ("less", "SteamLaunch.log"),
                             ("grep", "monado-service", "notes.txt"), ("vi", "/x/proton", "run")]):
        proc(100 + i, *cmd)
    check("block: names in arguments do not block", g.state()["blocked"], None)
    clear()
    for name, cmd in [("vrserver", ("/home/u/.steam/steam/steamapps/common/SteamVR/bin/linux64/vrserver",)),
                      ("vrcompositor", ("/x/vrcompositor", "--arg")), ("monado", ("/usr/bin/monado-service",)), ("monado bare", ("monado-service",)),
                      ("resolve", ("/opt/resolve/bin/resolve", "-nogui")),
                      ("steam game", ("/home/u/.steam/ubuntu12_32/reaper", "SteamLaunch", "AppId=620", "--", "/x/game")),
                      ("proton", ("python3", "/x/proton", "waitforexitandrun", "/g/game.exe")),
                      ("proton run", ("/usr/bin/python3.11", "/x/proton", "run", "/g/game.exe"))]:
        proc(200, *cmd)
        check("block: " + name + " blocks", g.state()["blocked"], "vr")
        clear()
    check("block: clear again", g.state()["blocked"], None)
    g.stop()
    # the config: a plain pattern matches the program, a cmd: pattern the whole line
    env = Env()
    g = Gate(env, extra={"GATE_BLOCK_PROCS": "mygame, cmd:--fullscreen"})
    proc2 = os.path.join(env.proc, "5"); os.makedirs(proc2)
    open(os.path.join(proc2, "cmdline"), "wb").write(b"/usr/bin/other\0--fullscreen\0")
    check("block: cmd: pattern matches arguments", g.state()["blocked"], "vr")
    open(os.path.join(proc2, "cmdline"), "wb").write(b"/usr/bin/tail\0/x/mygame.log\0")
    check("block: plain pattern ignores arguments", g.state()["blocked"], None)
    g.stop()


def block_container_scenario():
    """A match inside a docker container with no way to the GPU does not block; anything unsure still does."""
    env = Env()

    def settings(env_vars=(), mounts=(), **host):
        base = {"Privileged": False, "Runtime": "runc", "Devices": [], "DeviceRequests": None, "DeviceCgroupRules": None, "CapAdd": None}
        return json.dumps([{"HostConfig": {**base, **host}, "Config": {"Env": list(env_vars)}, "Mounts": [{"Source": s} for s in mounts]}])

    cases = [("no GPU", settings(env_vars=["PATH=/bin"], mounts=["/srv/data"]), None),
             ("NVIDIA_VISIBLE_DEVICES=void", settings(env_vars=["NVIDIA_VISIBLE_DEVICES=void"]), None),
             ("--gpus", settings(DeviceRequests=[{"Driver": "", "Count": -1}]), "vr"),
             ("a device", settings(Devices=[{"PathOnHost": "/dev/dri"}]), "vr"),
             ("a device cgroup rule", settings(DeviceCgroupRules=["c 195:* rmw"]), "vr"),
             ("privileged", settings(Privileged=True), "vr"),
             ("an added capability", settings(CapAdd=["SYS_ADMIN"]), "vr"),
             ("the nvidia runtime", settings(Runtime="nvidia"), "vr"),
             ("NVIDIA_VISIBLE_DEVICES=all", settings(env_vars=["NVIDIA_VISIBLE_DEVICES=all"]), "vr"),
             ("/dev bind-mounted", settings(mounts=["/dev"]), "vr"),
             ("a node bind-mounted", settings(mounts=["/dev/nvidia0"]), "vr"),
             ("an answer that is not JSON", "false", "vr"),
             ("a container docker does not know", None, "vr")]
    ids = [f"{i:x}" * 64 for i in range(1, len(cases) + 1)]
    with open(env.sp) as f:
        st = json.load(f)
    st["ctr"] = {cid: text for cid, (_, text, _) in zip(ids, cases) if text is not None}
    with open(env.sp, "w") as f:
        json.dump(st, f)
    g = Gate(env)

    def proc(pid, cgroup, argv0="/usr/bin/monado-service"):
        env.fake_proc(pid, argv0)
        if cgroup is not None:
            with open(os.path.join(env.proc, str(pid), "cgroup"), "w") as f:
                f.write(cgroup)

    scope = "0::/system.slice/docker-{}.scope\n"
    for n, ((name, _, want), cid) in enumerate(zip(cases, ids)):
        proc(300 + n, scope.format(cid))
        check("block in a container: " + name, g.state()["blocked"], want)
        env.drop_proc(300 + n)
    proc(400, "0::/docker/" + ids[0] + "\n")
    check("block in a container: the cgroupfs path is read too", g.state()["blocked"], None)
    proc(401, "0::/user.slice/user-1000.slice/session-2.scope\n")
    check("block in a container: a host process still blocks next to it", g.state()["blocked"], "vr")
    env.drop_proc(401)
    proc(402, None)
    check("block in a container: an unreadable cgroup blocks", g.state()["blocked"], "vr")
    env.drop_proc(402)
    before = len(env.calls("docker inspect container"))
    g.state()
    g.state()
    check("block in a container: docker is asked once per container", len(env.calls("docker inspect container")), before)
    g.stop()


def socket_scenario():
    """Idle or half-sent connections are dropped, and a flood is capped, so the gate keeps answering."""
    env = Env()
    g = Gate(env, extra={"GATE_SOCKET_TIMEOUT_S": "1", "GATE_MAX_CONNS": "4"})

    def healthy():
        try:
            return g.req("/healthz", token=None) == (200, "ok gate")
        except OSError:                                       # a slot not freed yet: the connection is dropped
            return False
    socks = [socket.create_connection(("127.0.0.1", g.port)) for _ in range(3)]
    # retried for less than the 1 s socket timeout (so it is still with the idle peers): the thread of the start probe's connection may
    # hold its slot for a moment (3 idle + it = the cap of 4); under load this dropped the first try now and then
    check("socket: healthz answers with idle peers connected", wait_until(healthy, 0.8), True)
    half = socket.create_connection(("127.0.0.1", g.port))
    half.sendall(b"POST /wake HTTP/1.0\r\nAuthorization: Bearer " + TOKEN.encode() + b"\r\nContent-Length: 100\r\n\r\n{\"port\"")
    for sk in socks + [half]:                                # recv waits for the gate's 1 s timeout to close each one
        sk.settimeout(3)
        try:
            data = sk.recv(100)
        except OSError:
            data = b"error"
        check("socket: idle connection closed by the gate", data in (b"", ), True)
        sk.close()
    check("socket: still answers after the timeout", g.req("/healthz", token=None), (200, "ok gate"))
    flood = [socket.create_connection(("127.0.0.1", g.port)) for _ in range(12)]
    time.sleep(0.3)
    dead = 0
    for sk in flood:
        sk.settimeout(0.3)
        try:
            if sk.recv(1) == b"":
                dead += 1
        except OSError:
            pass
    check("socket: connections over the cap are closed at once", dead >= 8, True)
    for sk in flood:
        sk.close()
    check("socket: healthy again after the flood", wait_until(healthy, 5), True)
    g.stop()

RESOLVE = "/opt/resolve/bin/resolve"


def ext_scenario():
    """resolve is external: the gate grants, /proc tells the truth, close is only requested, never done by the gate."""
    env = Env()
    g = Gate(env, extra={"GATE_IDLE_RESOLVE": "1.5", "GATE_EXT_CLOSE_WAIT_S": "5", "GATE_IDLE_S": "600"})
    P = g.ports
    code, w = g.wake("resolve")
    check("ext: grant 202 with go", (code, w["running"], w["eta_s"], w["go"]), (202, False, 120, True))
    la = w["lease"]
    check("ext: grant starts no container", env.calls("docker"), [])
    check("ext: profile applied at the grant, before the process exists", (env.st()["limit"], env.calls("sudo")), (120, ["sudo -n /usr/bin/nvidia-smi -pl 120"]))
    check("ext: not running before /proc shows it", g.state()["services"]["resolve"]["running"], False)
    code, w2 = g.wake("resolve", stack="stackB")
    check("ext: second wake while starting joins without go", (code, w2["running"], "go" in w2, 1 <= w2["eta_s"] <= 120), (202, False, False, True))
    env.fake_proc(5001, RESOLVE, ":99")
    check("ext: /proc promotes starting to running", wait_until(lambda: g.state()["services"]["resolve"]["running"]), True)
    check("ext: wake on the running process is 200", g.wake("resolve"), (200, {"lease": la, "running": True, "eta_s": 0}))
    check("ext: Resolve on :99 does not block", g.state()["blocked"], None)
    env.fake_proc(5002, RESOLVE, ":0")
    check("ext: a person's Resolve on another display blocks", g.state()["blocked"], "vr")
    check("ext: and refuses a wake with vr", g.wake("stt"), (409, {"why": "vr"}))
    env.drop_proc(5002)
    env.fake_proc(5003, RESOLVE)                              # no environ: cannot be shown to be ours
    check("ext: a Resolve of unknown display blocks", g.state()["blocked"], "vr")
    env.drop_proc(5003)
    check("ext: clear again", g.state()["blocked"], None)
    # calls in flight (lease A has 2 wakes, lease B 1): the idle clock does not run, a beat keeps them
    g.advance(3.0)
    check("ext: in-flight calls are not idle", (g.j("/beat", {"lease": la}), g.j("/beat", {"lease": w2["lease"]})), ((200, {"close": None}), (200, {"close": None})))
    check("ext: still running, nothing closed", (g.state()["services"]["resolve"]["running"], g.state()["services"]["resolve"]["close"]), (True, None))
    check("ext: beat unknown lease", g.j("/beat", {"lease": "nope"}), (404, {"why": "unknown_lease"}))
    check("ext: beat bad body", g.j("/beat", {"lease": 3})[0], 400)
    for lid in (la, la, w2["lease"]):
        g.j("/done", {"lease": lid})
    # idle: a close request, seen by /beat and /state; the process stays until the client closes it
    g.advance(2)
    seen = wait_until(lambda: g.state()["services"]["resolve"]["close"] == "idle", 8)
    check("ext: idle close request appears", seen, True)
    check("ext: idle close request seen by /beat", g.j("/beat", {"lease": la}), (200, {"close": "idle"}))
    check("ext: idle close request in /state", g.state()["services"]["resolve"]["close"], "idle")
    time.sleep(0.8)
    check("ext: the gate does not close it itself", (g.state()["services"]["resolve"]["running"], [r for r in env.ledger() if r["service"] == "resolve"]), (True, []))
    env.drop_proc(5001)                                       # the client closed Resolve
    check("ext: run ends when the process is gone", wait_until(lambda: [r for r in env.ledger() if r["service"] == "resolve"]), True)
    r = [x for x in env.ledger() if x["service"] == "resolve"][0]
    check("ext: ledger reason idle", (r["stop_reason"], "bench" in r, sorted(r["stacks"])), ("idle", False, ["stackA", "stackB"]))
    check("ext: state after the close (an external service is never timed)", g.state()["services"]["resolve"], {"port": P["resolve"], "running": False, "leases": 0, "mode": None, "idle_left_s": None, "last_ready_s": None, "close": None})
    check("ext: limit restored after the close", wait_until(lambda: env.st()["limit"] == 200), True)
    check("ext: lease gone after the close", g.j("/beat", {"lease": la}), (404, {"why": "unknown_lease"}))
    check("ext: grant after a close works again", g.wake("resolve")[1].get("go"), True)
    g.j("/off", {"stack": "stackA"})
    # off: close requested at once, no waiting for the process
    env.fake_proc(5004, RESOLVE, ":99")
    wait_until(lambda: g.state()["services"]["resolve"]["running"])
    code, wn = g.wake("resolve", stack="stackA")
    g.j("/done", {"lease": wn["lease"]})
    t0 = time.time()
    check("ext: off answers at once with the close requested", (g.j("/off", {"stack": "stackA"}), time.time() - t0 < 2.0), ((200, {"stopped": ["resolve"]}), True))
    check("ext: off close request in /state", g.state()["services"]["resolve"]["close"], "off")
    env.drop_proc(5004)
    wait_until(lambda: [r for r in env.ledger() if r["service"] == "resolve" and r["stop_reason"] == "off"])
    check("ext: ledger reason off", [r["stop_reason"] for r in env.ledger() if r["service"] == "resolve"][-1], "off")
    check("ext: no unexpected calls, nothing stopped by docker", (env.calls("UNEXPECTED"), env.calls("docker")), ([], []))
    g.stop()


def ext_uid_scenario():
    """GATE_RESOLVE_UID: the MCP session runs Resolve as its own account (resolve-mcp), whose environ the gate cannot read. A Resolve of that real
    uid is the session's (running, never "vr"); another account's unreadable Resolve still blocks; unset keeps the old rule (unreadable blocks)."""
    env = Env()
    g = Gate(env, extra={"GATE_RESOLVE_UID": "2901"})
    code, w = g.wake("resolve")
    check("ext-uid: grant", (code, w.get("go")), (202, True))
    env.fake_proc_other_user(6001, RESOLVE, 2901)
    check("ext-uid: the service account's Resolve (environ unreadable) is the running session", wait_until(lambda: g.state()["services"]["resolve"]["running"]), True)
    check("ext-uid: and it does not block", g.state()["blocked"], None)
    env.fake_proc_other_user(6002, RESOLVE, 1000)
    check("ext-uid: another account's unreadable Resolve blocks", g.state()["blocked"], "vr")
    check("ext-uid: and refuses a wake with vr", g.wake("stt"), (409, {"why": "vr"}))
    env.drop_proc(6002)
    env.fake_proc(6003, RESOLVE, ":0")
    check("ext-uid: a readable Resolve on a person's display still blocks", g.state()["blocked"], "vr")
    env.drop_proc(6003)
    d = os.path.join(env.proc, "6004"); os.makedirs(os.path.join(d, "environ"))
    open(os.path.join(d, "cmdline"), "wb").write(RESOLVE.encode() + b"\0")
    check("ext-uid: unreadable environ AND no status (uid unknown) blocks", g.state()["blocked"], "vr")
    env.drop_proc(6004)
    env.fake_proc_other_user(6005, "/usr/bin/vrserver", 2901)
    check("ext-uid: the uid rule is only for Resolve: VR of that account still blocks", g.state()["blocked"], "vr")
    env.drop_proc(6005)
    check("ext-uid: clear again", g.state()["blocked"], None)
    g.j("/done", {"lease": w["lease"]})
    env.drop_proc(6001)
    check("ext-uid: run ends when the session's Resolve is gone", wait_until(lambda: [r for r in env.ledger() if r["service"] == "resolve"]), True)
    g.stop()
    for val, label in (("", "unset"), ("0", "0 (root never counts)"), ("resolve-mcp", "not a number")):
        env = Env()
        g = Gate(env, extra={"GATE_RESOLVE_UID": val} if val else {})
        env.fake_proc_other_user(6101, RESOLVE, int(val) if val.isdigit() else 2901)
        check(f"ext-uid: GATE_RESOLVE_UID {label}: an unreadable Resolve blocks as before", (g.state()["blocked"], g.state()["services"]["resolve"]["running"]), ("vr", False))
        if val == "resolve-mcp":
            check("ext-uid: a bad value is logged as ignored", "is not a uid above 0: ignored" in g.logtext(), True)
        g.stop()


def beat_idle_scenario():
    """Every beat is activity (the proxy beats only while a call or a render runs); a wake withdraws a pending idle close."""
    env = Env()
    g = Gate(env, extra={"GATE_IDLE_RESOLVE": "1.5", "GATE_EXT_CLOSE_WAIT_S": "5", "GATE_IDLE_S": "600"})
    code, w = g.wake("resolve")
    la = w["lease"]
    env.fake_proc(5101, RESOLVE, ":99")
    wait_until(lambda: g.state()["services"]["resolve"]["running"])
    g.j("/done", {"lease": la})                               # inflight 0: nothing is "in flight", only beats show life
    ok = True
    for _ in range(6):                                        # 4.2 s of the gate's time in 2.4 s: a beat every 0.4 s + 0.3 s jumped (idle 1.5)
        g.advance(0.3, ticks=0)
        time.sleep(0.4)
        ok = ok and g.j("/beat", {"lease": la}) == (200, {"close": None})
    st = g.state()["services"]["resolve"]
    check("beat: beats with inflight 0 prevent the idle close", (ok, st["running"], st["close"]), (True, True, None))
    check("beat: idle clock was refreshed", st["idle_left_s"] > 0, True)
    g.advance(2)
    check("beat: idle close comes once the beats stop", wait_until(lambda: g.state()["services"]["resolve"]["close"] == "idle", 8), True)
    # a wake while the idle close is pending withdraws it and attaches (200), nothing is waited for
    t0 = time.time()
    code, w2 = g.wake("resolve", stack="stackB")
    check("beat: wake on a pending idle close is 200 at once", (code, w2["running"], w2["eta_s"], "go" in w2, time.time() - t0 < 2.0), (200, True, 0, False, True))
    s2 = g.state()["services"]["resolve"]
    check("beat: idle close withdrawn, still running, new lease attached", (s2["running"], s2["close"], s2["leases"]), (True, None, 2))
    check("beat: the old lease sees no close", g.j("/beat", {"lease": la}), (200, {"close": None}))
    check("beat: no ledger line, process untouched", ([r for r in env.ledger() if r["service"] == "resolve"], os.path.exists(os.path.join(env.proc, "5101"))), ([], True))
    check("beat: withdrawal logged", "idle close withdrawn" in g.logtext(), True)
    g.j("/done", {"lease": w2["lease"]})
    time.sleep(0.6)
    check("beat: idle clock restarted by the wake", g.state()["services"]["resolve"]["close"], None)
    # eviction requests are still waited for (not withdrawn by a wake); `off` too
    g.j("/off", {"stack": "stackA"}); g.j("/off", {"stack": "stackB"})
    check("beat: off sets its close request", g.state()["services"]["resolve"]["close"], "off")
    box = {}
    t = threading.Thread(target=lambda: box.update(v=g.wake("resolve", stack="stackC")))
    t.start()
    time.sleep(0.8)
    check("beat: a wake on an off request keeps waiting", (t.is_alive(), g.state()["services"]["resolve"]["close"]), (True, "off"))
    env.drop_proc(5101)
    t.join(10)
    check("beat: after the process leaves the wake is granted", (box["v"][0], box["v"][1].get("go")), (202, True))
    check("beat: no unexpected calls", env.calls("UNEXPECTED"), [])
    g.stop()


def bench_guard_scenario():
    """A person's session ends a running bench; an unleased service refuses a bench."""
    env = Env(); env.mod(limit=170)
    g = Gate(env, extra={"GATE_IDLE_S": "600", "GATE_IDLE_RESOLVE": "600"})
    code, b = g.j("/bench/start", {"stack": "bench", "watts": 110})
    check("guard: bench started", (code, env.st()["limit"]), (200, 110))
    env.fake_proc(8101, "/usr/bin/vrserver")
    check("guard: a VR session ends the bench and the limit comes back", wait_until(lambda: g.state()["bench"] is None and env.st()["limit"] == 170, 8), True)
    check("guard: logged", "bench ended: a person's session" in g.logtext(), True)
    check("guard: the id is no longer accepted", g.wake("llm", stack="bench", mode="batch", batch="m", jobs=1, bench=b["bench"]), (409, {"why": "bench"}))
    env.drop_proc(8101)
    # a person's Resolve on another display too
    code, b = g.j("/bench/start", {"stack": "bench", "watts": 110})
    check("guard: bench 2 started", code, 200)
    env.fake_proc(8102, RESOLVE, ":0")
    check("guard: a person's Resolve ends the bench", wait_until(lambda: g.state()["bench"] is None and env.st()["limit"] == 170, 8), True)
    env.drop_proc(8102)
    # the bench's own Resolve on :99 does not end it
    code, b = g.j("/bench/start", {"stack": "bench", "watts": 110})
    code, wr = g.wake("resolve", stack="bench", bench=b["bench"])
    env.fake_proc(8103, RESOLVE, ":99")
    time.sleep(1.0)
    check("guard: the bench's own Resolve keeps it", (g.state()["bench"] is not None, env.st()["limit"]), (True, 110))
    g.j("/bench/end", {"bench": b["bench"]})
    g.j("/off", {"stack": "bench"})
    env.drop_proc(8103)
    wait_until(lambda: not g.state()["services"]["resolve"]["running"])
    # a service nobody holds (adopted) refuses the bench
    env.mod_container("llm", "running")
    wait_until(lambda: g.state()["services"]["llm"]["running"])
    check("guard: an unleased container refuses the bench", g.j("/bench/start", {"stack": "bench", "watts": 110}), (409, {"why": "busy_jobs"}))
    env.mod_container("llm", "exited")
    wait_until(lambda: not g.state()["services"]["llm"]["running"])
    check("guard: free again", wait_until(lambda: g.j("/bench/start", {"stack": "bench", "watts": 110})[0] == 200, 5), True)
    g.j("/bench/end", {"bench": g.state()["bench"]["id"]})   # the one "free again" started
    env.fake_proc(8104, RESOLVE, ":99")                       # left over after a gate restart
    wait_until(lambda: g.state()["services"]["resolve"]["running"])
    check("guard: an unleased Resolve on :99 refuses the bench", g.j("/bench/start", {"stack": "bench", "watts": 110}), (409, {"why": "busy_jobs"}))
    env.drop_proc(8104)
    check("guard: no unexpected calls", env.calls("UNEXPECTED"), [])
    g.stop()


def bench_race_unit():
    """In-process: the bench id is re-checked under the lock inside the wake step, a wake in progress refuses a
    bench, and the bench ends on a person's session even when docker is down."""
    sys.path.insert(0, HERE)
    import gate as G
    env = Env(); env.mod(limit=170)
    keep = {k: os.environ.get(k) for k in ("PATH", "STUB_STATE", "HOME")}
    os.environ.update(PATH=env.bin + os.pathsep + os.environ.get("PATH", ""), STUB_STATE=env.sp, HOME=env.d)
    try:
        cfg = G.Config({"GATE_TOKEN": "x", "GATE_ENV_FILE": os.path.join(env.d, "none.env"), "GATE_STATE_DIR": env.state_dir,
                        "GATE_POWER_PROFILES": env.profiles, "GATE_PROC_DIR": env.proc})
        gate = G.Gate(cfg)
        port = cfg.service_port("llm")
        body = {"port": port, "stack": "a", "mode": "interactive", "batch": None, "jobs": None, "bench": None}
        # the race: wake() passed its first check (no bench), then the bench started before the step took the lock
        with gate.lock:
            check("race: no bench, the step goes on", gate._wake_step("llm", body, {})[0], "env")
        code, b = gate.bench_start("bench", 110)
        check("race: bench started", code, 200)
        with gate.lock:
            step = gate._wake_step("llm", body, {"blocked": None, "info": {"free_mb": 9000}})
            check("race: the step refuses (409 bench) and starts nothing", (step, gate.starting, gate.leases), (("reply", 409, {"why": "bench"}), {}, {}))
            ok = gate._wake_step("llm", dict(body, bench=b["bench"]), {})[0]
        check("race: the bench's own wake passes the step", ok, "env")
        # a wake in progress refuses a bench
        gate.bench_end(b["bench"])
        gate.waking = 1
        check("race: a wake in progress refuses the bench", gate.bench_start("bench", 110), (409, {"why": "busy_jobs"}))
        gate.waking = 0
        # waking is counted around a real wake and is back to 0
        check("race: wake counter is balanced", (gate.wake(dict(body, port=1))[0], gate.waking), (404, 0))
        check("race: a refused bench wake does not count", (gate.wake(dict(body, bench="x"))[0], gate.waking), (409, 0))
        # docker down, a person's session starts: the bench still ends
        code, b = gate.bench_start("bench", 110)
        gate.docker_ps = lambda: None
        env.fake_proc(8201, "/usr/bin/vrserver")
        gate.tick()
        check("tick: bench ended by a person's session with docker down", (gate.bench, env.st()["limit"]), (None, 170))
        env.drop_proc(8201)
        gate.bench_start = G.Gate.bench_start.__get__(gate)
        gate.docker_ps = G.Gate.docker_ps.__get__(gate)
        code, b = gate.bench_start("bench", 110)
        gate.docker_ps = lambda: None
        gate.bench["t0"] -= cfg.bench_ttl_s + 1
        gate.tick()
        check("tick: bench TTL expires with docker down", (gate.bench, env.st()["limit"]), (None, 170))
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def task_unit():
    """The gate's own task (the places' night prep): held like a lease (sleep_ok false, its power profile), refused while the stacks have work."""
    sys.path.insert(0, HERE)
    import gate as G
    env = Env(); env.mod(limit=170)
    prof = open(env.profiles).read()
    open(env.profiles, "w").write(prof.replace("[RTX 3060 Ti]\n", "[RTX 3060 Ti]\nnightprep = 110\n", 1))
    keep = {k: os.environ.get(k) for k in ("PATH", "STUB_STATE", "HOME")}
    os.environ.update(PATH=env.bin + os.pathsep + os.environ.get("PATH", ""), STUB_STATE=env.sp, HOME=env.d)
    try:
        cfg = G.Config({"GATE_TOKEN": "x", "GATE_ENV_FILE": os.path.join(env.d, "none.env"), "GATE_STATE_DIR": env.state_dir,
                        "GATE_POWER_PROFILES": env.profiles, "GATE_PROC_DIR": env.proc})
        gate = G.Gate(cfg)
        check("task: the card is free", gate.task_busy(), None)
        check("task: held", gate.task_hold("nightprep"), None)
        st = gate.state()
        check("task: while held the host may not sleep and /state says why", (st["sleep_ok"], st["sleep_why"], st["tasks"]), (False, ["task:nightprep"], ["nightprep"]))
        check("task: its measured power profile applies", env.st()["limit"], 110)
        check("task: no bench while a task holds the card", gate.bench_start("bench", 120), (409, {"why": "busy_jobs"}))
        gate.task_release("nightprep")
        st = gate.state()
        check("task: released: sleep allowed again, the limit it found is back", (st["sleep_ok"], st["tasks"], env.st()["limit"]), (True, [], 170))
        with gate.lock:
            gate.running.add("llm")
        check("task: a service up (the stacks' work comes first): refused with the reason", (gate.task_busy(), gate.task_hold("nightprep"), gate.tasks), ("services", "services", {}))
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


HOST_TOKEN = "h0st-token-for-tests"                         # /host/* takes only this one


def host_scenario():
    """/host/*: games, launch and power of the machine, with its own token; off while GATE_HOST_TOKEN is unset or equals GATE_TOKEN."""
    env = Env()
    root = os.path.join(env.d, "steam"); lib2 = os.path.join(env.d, "lib2")
    for r in (os.path.join(root, "steamapps"), os.path.join(lib2, "steamapps")):
        os.makedirs(r, exist_ok=True)
    open(os.path.join(root, "steamapps", "libraryfolders.vdf"), "w").write('"libraryfolders" { "0" { "path" "%s" } "1" { "path" "%s" } }' % (root, lib2))
    for lib, appid, name in ((root, 12210, "Grand Theft Auto IV: The Complete Edition"), (lib2, 12100, "Grand Theft Auto III"), (root, 1493710, "Proton Experimental"),
                             (root, 1391110, "Steam Linux Runtime 2.0 (soldier)")):
        open(os.path.join(lib, "steamapps", f"appmanifest_{appid}.acf"), "w").write('"AppState" { "appid" "%d" "name" "%s" }' % (appid, name))
    out = os.path.join(env.d, "steam-calls.txt")
    fake = os.path.join(env.d, "fake-steam"); open(fake, "w").write("#!/bin/sh\necho \"$@\" >> %s\n" % out); os.chmod(fake, 0o755)
    g = Gate(env, extra={"GATE_HOST_TOKEN": HOST_TOKEN, "GATE_POWER_TOKEN": "powertok-" + "p" * 20, "HOST_STEAM_ROOT": root, "HOST_STEAM_BIN": fake, "HOST_SHADER_GRACE_S": "1.2", "HOST_LAUNCH_WRAP": "none"})
    check("host: the stacks' token cannot read games, state, launch or power",
          [g.req("/host/games", token=TOKEN)[0], g.req("/host/state", token=TOKEN)[0], g.req("/host/launch", {"appid": 12210}, token=TOKEN)[0],
           g.req("/host/power", {"action": "suspend"}, token=TOKEN)[0]], [401, 401, 401, 401])
    check("host: no token and a wrong one", [g.req("/host/games", token=None)[0], g.req("/host/games", token="nope")[0]], [401, 401])
    code, d = g.j("/host/games", token=HOST_TOKEN)
    check("host: the games of every library, runtimes and Proton left out", (code, [x["name"] for x in d["games"]]),
          (200, ["Grand Theft Auto III", "Grand Theft Auto IV: The Complete Edition"]))
    check("host: the host token opens nothing else (state of the gate, wake, bench)",
          [g.req("/state", token=HOST_TOKEN)[0], g.req("/wake", {"port": g.ports["llm"], "stack": "a"}, token=HOST_TOKEN)[0],
           g.req("/bench/start", {"stack": "b", "watts": 110}, token=HOST_TOKEN)[0]], [401, 401, 401])
    check("host: a game that is not in the inventory, or a non-integer appid, is refused and nothing starts",
          [g.req("/host/launch", {"appid": a}, token=HOST_TOKEN)[0] for a in (999, "12210", 12210.5, True, None)] + [os.path.exists(out)], [404] * 5 + [False])
    code, d = g.j("/host/launch", {"appid": 12210}, token=HOST_TOKEN)
    time.sleep(0.5)
    check("host: launch starts Steam with the rungameid URL", (code, d["started"], d["already_running"], open(out).read().split()),
          (200, True, False, ["steam://rungameid/12210"]))
    env.fake_proc(4242, "reaper SteamLaunch AppId=12210 --")
    code, d = g.j("/host/launch", {"appid": 12210}, token=HOST_TOKEN)
    time.sleep(0.5)
    check("host: a game that already runs is not started twice", (code, d["started"], d["already_running"], open(out).read().count("rungameid")), (200, False, True, 1))
    # Power budget: it has its own token: /power/state and maintenance of owner "power", always with an end; never
    # over the operator's own; the host token's /host/maintenance is the operator's
    PT = "powertok-" + "p" * 20
    check("power: the stacks' and the host token are refused on /power/*", (g.req("/power/maintenance", {"on": True}, token=TOKEN)[0],
          g.req("/power/maintenance", {"on": True}, token=HOST_TOKEN)[0]), (401, 401))
    check("power: the power token is refused on /host/* and on /wake", (g.req("/host/state", token=PT)[0], g.req("/wake", {"service": "stt"}, token=PT)[0]),
          (401, 401))
    check("power: state with the card's draw", "draw_w" in (g.j("/power/state", token=PT)[1].get("gpu") or {}), True)
    check("power: no end time or one over 60 min is a 400", (g.j("/power/maintenance", {"on": True, "minutes": 0}, token=PT)[0],
          g.j("/power/maintenance", {"on": True, "minutes": 61}, token=PT)[0], g.j("/power/maintenance", {"on": "yes"}, token=PT)[0]), (400, 400, 400))
    c1, d1 = g.j("/power/maintenance", {"on": True, "minutes": 10, "why": "power: 640/612 W"}, token=PT)
    check("power: maintenance of owner power with an end; a wake is refused saying so", (c1, d1["mine"], d1["maintenance"]["owner"],
          isinstance(d1["maintenance"]["until"], int), g.wake("stt")[1].get("owner")), (200, True, "power", True, "power"))
    c2, d2 = g.j("/power/maintenance", {"on": False}, token=PT)
    check("power: lifts its own", (c2, d2["lifted"], d2["maintenance"]), (200, True, None))
    c5, d5 = g.j("/host/maintenance", {"on": True, "minutes": 30, "why": "cleaning"}, token=HOST_TOKEN)
    c3, d3 = g.j("/power/maintenance", {"on": True, "minutes": 10, "why": "power"}, token=PT)
    c4, d4 = g.j("/power/maintenance", {"on": False}, token=PT)
    check("power: neither replaces nor lifts the operator's (host token)", (c5, d3["mine"], d3["maintenance"]["owner"], d4["lifted"],
          d4["maintenance"]["why"]), (200, False, "operator", False, "cleaning"))
    check("host token: the operator lifts it", g.j("/host/maintenance", {"on": False}, token=HOST_TOKEN)[1]["lifted"], True)
    st = g.j("/host/state", token=HOST_TOKEN)[1]
    check("host: state lists what runs; nothing compiling yet", ([x["appid"] for x in st["running"]], st["shaders"]["compiling"]), ([12210], False))
    os.makedirs(os.path.join(root, "logs"), exist_ok=True)
    open(os.path.join(root, "logs", "shader_log.txt"), "w").write("[2026-11-24 07:40:15] Still replaying 12210 (22%, 54022/80569).\n[2026-11-24 07:42:16] Still replaying 999 (80%, 1/2).\n[2026-11-24 07:42:26] Still replaying 12210 (33%, 69844/70763).\n")
    env.fake_proc(4300, "/x/ubuntu12_64/fossilize_replay /x/steamapps/shadercache/12210/fozpipelinesv6/steamapprun_pipeline_cache.foz")
    st = g.j("/host/state", token=HOST_TOKEN)[1]
    check("host: shader compilation shows with its game and the game is not ready to enter", (st["shaders"]["compiling"], st["shaders"]["appids"], st["shaders"]["workers"], st["ready"]),
          (True, [12210], 1, False))
    check("host: the shader percentage is Steam's last line for THAT game", st["shaders"].get("percent"), 33)
    env.drop_proc(4300)
    # a shader cache kept in the place's hostcache folder: the path is .../SteamLibrary_steamapps_shadercache-<hash>/<appid>/
    env.fake_proc(4301, "/x/ubuntu12_64/fossilize_replay /hostcache/SteamLibrary_steamapps_shadercache-a5258156/12210/fozpipelinesv6/steam_pipeline_cache.foz")
    st = g.j("/host/state", token=HOST_TOKEN)[1]
    check("host: a shader cache in the hostcache folder is still seen with its game", (st["shaders"]["compiling"], st["shaders"]["appids"]), (True, [12210]))
    env.drop_proc(4301)
    check("host: a gap between shader batches still counts as compiling", g.j("/host/state", token=HOST_TOKEN)[1]["shaders"]["compiling"], True)
    time.sleep(1.6)
    st = g.j("/host/state", token=HOST_TOKEN)[1]
    check("host: after the grace the game is ready (running, nothing compiling)", (st["shaders"]["compiling"], st["shaders"]["appids"], st["ready"] is (st["stream_up"] and True)), (False, [], True))
    check("host: a bad power action is refused and nothing ran", (g.req("/host/power", {"action": "reboot"}, token=HOST_TOKEN)[0], g.req("/host/power", {}, token=HOST_TOKEN)[0],
                                                                  env.calls("sudo")), (400, 400, []))
    code, d = g.j("/host/power", {"action": "suspend"}, token=HOST_TOKEN)
    check("host: suspend answers at once and runs three seconds later", (code, d["ok"], env.calls("sudo")), (200, True, []))
    check("host: then the fixed command ran, nothing else", (wait_until(lambda: env.calls("sudo"), 6), env.calls("sudo")), (True, ["sudo -n /usr/bin/systemctl suspend"]))
    st = g.j("/host/state", token=HOST_TOKEN)[1]
    check("host: the state carries a thermal block with a level", st["thermal"]["level"] in ("ok", "warm", "hot", "unknown"), True)
    code, hist = g.j("/host/thermal?minutes=30", token=HOST_TOKEN)
    check("host: /host/screenshot is for the host token only (the stacks' token gets 401)", g.req("/host/screenshot", token=TOKEN)[0], 401)
    check("host: /host/clip is for the host token only (the stacks' token gets 401)", g.req("/host/clip?s=1", token=TOKEN)[0], 401)
    try:
        shot_code = g.req("/host/screenshot", token=HOST_TOKEN)[0]
    except UnicodeDecodeError:                       # a real JPEG came back: this machine has an X display and ffmpeg
        shot_code = 200
    check("host: /host/screenshot with the host token answers a JPEG or a plain error, never a crash", shot_code in (200, 503, 504), True)
    check("host: /host/thermal answers with samples and peaks (host token only)", (code, sorted(hist), g.req("/host/thermal", token=TOKEN)[0]), (200, ["minutes", "peaks", "rows", "samples"], 401))
    g.stop()
    sys.path.insert(0, HERE)
    import host_control as hc
    import tempfile as _tf
    smi = lambda c: "71, 156.40, 200.00, 1950, 0x0000000000000024\n"
    r = hc.gpu_reading(smi)
    check("host: heat reading parses temperature, watts, limit, clock and names the throttle reasons", (r["gpu_c"], r["gpu_w"], r["limit_w"], r["throttle"]), (71.0, 156.4, 200.0, ["power cap", "thermal slowdown"]))
    hw = _tf.mkdtemp(); os.makedirs(os.path.join(hw, "hwmon3")); open(os.path.join(hw, "hwmon3", "name"), "w").write("k10temp\n"); open(os.path.join(hw, "hwmon3", "temp1_input"), "w").write("86250\n")
    check("host: the AMD CPU temperature comes from k10temp", hc.cpu_temp_c(hw), 86.2)
    check("host: heat levels (ok, warm, hot) from the GPU or the CPU, whichever is worse",
          [hc.heat_level(60, 70), hc.heat_level(79, 70), hc.heat_level(60, 86), hc.heat_level(83, 70), hc.heat_level(60, 90), hc.heat_level(None, None)], ["ok", "warm", "warm", "hot", "hot", "unknown"])
    lg = os.path.join(_tf.mkdtemp(), "thermal.csv")
    hc.log_thermal(lg, run=smi, hwmon=hw, now=1_800_000_000); hc.log_thermal(lg, run=smi, hwmon=hw, now=1_800_000_060)
    h = hc.thermal_history(lg, 10, now=1_800_000_100)
    check("host: the heat log keeps one line per call and the history reports peaks", (h["samples"], h["peaks"]["gpu_c"], h["peaks"]["cpu_c"], h["rows"][-1]["level"]), (2, 71.0, 86.2, "warm"))
    check("host: a failing nvidia-smi gives an empty reading, never a crash", hc.gpu_reading(lambda c: (_ for _ in ()).throw(OSError("no smi"))), {})
    # Heat to Zabbix: the trapper packet, the values, and a Zabbix that is down or refuses never stops the gate.
    import json as _j, socket as _so, struct as _stc, threading as _th
    got = []
    srv = _so.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(2)
    def _zbx():
        for reply in (b"processed: 5; failed: 0", b"nope"):
            c, _ = srv.accept()
            hdr = b""
            while len(hdr) < 13: hdr += c.recv(13 - len(hdr))
            n = _stc.unpack("<Q", hdr[5:])[0]; body = b""
            while len(body) < n: body += c.recv(n - len(body))
            got.append(_j.loads(body))
            ans = _j.dumps({"response": "success", "info": reply.decode()} if reply.startswith(b"proc") else {"response": "failed"}).encode()
            c.sendall(b"ZBXD\x01" + _stc.pack("<Q", len(ans)) + ans); c.close()
    th = _th.Thread(target=_zbx, daemon=True); th.start()
    hot = {"level": "hot", "gpu_c": 84.0, "gpu_w": 190.5, "cpu_c": 86.2, "throttle": ["power cap", "thermal slowdown"]}
    zenv = {"HOST_ZBX_SERVER": "127.0.0.1", "HOST_ZBX_PORT": str(srv.getsockname()[1]), "HOST_ZBX_HOST": "gpu-host-example"}
    check("heat to zabbix: five values go in one trapper packet and Zabbix counts them", hc.push_heat(hot, zenv), (5, 0))
    check("heat to zabbix: level 2 for hot, slowdown 1, temperatures as numbers, all for the configured host",
          sorted((d["host"], d["key"], d["value"]) for d in got[0]["data"]),
          [("gpu-host-example", k, v) for k, v in sorted([("heat.level", "2"), ("heat.slowdown", "1"), ("heat.gpu_c", "84.0"), ("heat.gpu_w", "190.5"), ("heat.cpu_c", "86.2")])])
    check("heat to zabbix: a refusal is None, not an exception", hc.push_heat(hot, zenv), None)
    srv.close()
    check("heat to zabbix: a server that is down is None, not an exception", hc.push_heat(hot, zenv), None)
    check("heat to zabbix: off while HOST_ZBX_SERVER or HOST_ZBX_HOST is unset", (hc.push_heat(hot, {}), hc.push_heat(hot, {"HOST_ZBX_SERVER": "127.0.0.1"})), (None, None))
    check("heat to zabbix: a missing CPU reading is left out, never sent as zero",
          [k for _, k, _ in hc.zbx_items("h", {"level": "ok", "gpu_c": 50.0, "gpu_w": 20.0, "cpu_c": None, "throttle": []})], ["heat.level", "heat.slowdown", "heat.gpu_c", "heat.gpu_w"])
    # Screenshot: one ffmpeg grab of the X screen; JPEG or a plain error, never a crash
    class _R:  # noqa: N801
        def __init__(self, out, rc=0): self.stdout, self.returncode = out, rc
    got = {}
    def _fake(argv, **kw):
        got["argv"], got["env"] = argv, kw.get("env", {})
        return _R(b"\xff\xd8\xff" + b"0" * 100)
    code, img = hc.screenshot(run=_fake, env={"DISPLAY": ":7", "XAUTHORITY": "/home/u/.Xauthority"})
    check("screenshot: a JPEG comes back as 200", (code, img[:2]), (200, b"\xff\xd8"))
    check("screenshot: ffmpeg grabs one frame of the session's X display, scaled to at most 1280 wide, as mjpeg on stdout",
          (got["argv"][0], "x11grab" in got["argv"], got["argv"][got["argv"].index("-i") + 1], "-frames:v" in got["argv"], "min(1280,iw)" in " ".join(got["argv"]), got["argv"][-1]),
          ("ffmpeg", True, ":7", True, True, "-"))
    check("screenshot: the session's DISPLAY and XAUTHORITY reach ffmpeg", (got["env"].get("DISPLAY"), got["env"].get("XAUTHORITY")), (":7", "/home/u/.Xauthority"))
    check("screenshot: ffmpeg failing or printing something that is not a JPEG is a 503 no_display",
          (hc.screenshot(run=lambda a, **k: _R(b"", 1))[0], hc.screenshot(run=lambda a, **k: _R(b"junk"))[1]), (503, {"why": "no_display"}))
    def _missing(a, **k): raise FileNotFoundError()
    def _slow(a, **k): raise __import__("subprocess").TimeoutExpired(a, 20)
    check("screenshot: no ffmpeg is 503, a stuck grab is 504", (hc.screenshot(run=_missing)[0], hc.screenshot(run=_slow)[0]), (503, 504))
    check("screenshot: a picture over 8 MB is refused", hc.screenshot(run=lambda a, **k: _R(b"\xff\xd8" + b"0" * (8 * 1024 * 1024 + 1)))[0], 503)
    # Clip: H.265 on the GPU + AAC, the sound of the default sink's monitor, one at a time, clamped length
    class _P:  # noqa: N801
        def __init__(self, out="", rc=0): self.stdout, self.returncode = out, rc
    calls = []
    def _clip_run(argv, **kw):
        calls.append(argv)
        if argv[0] == "pactl":
            return _P("sunshine-stereo\n")
        open(argv[-1], "wb").write(b"\x00\x00\x00\x20ftypisom" + b"0" * 5000)
        return _P()
    code, out = hc.clip(7, run=_clip_run, env={"DISPLAY": ":3"})
    ff = [c for c in calls if c[0] == "ffmpeg"][0]
    check("clip: a recording comes back as an mp4 with its length and whether it has sound", (code, out["secs"], out["audio"], out["mp4"][4:8]), (200, 7, True, b"ftyp"))
    check("clip: H.265 on NVENC tagged hvc1, AAC, yuv420p, faststart, x11grab of the session's display, 60 fps (the `full` profile)",
          ("hevc_nvenc" in ff, ff[ff.index("-tag:v") + 1], ff[ff.index("-c:a") + 1], "format=yuv420p" in " ".join(ff), "+faststart" in ff, ff[ff.index("-i") + 1], ff[ff.index("-framerate") + 1]),
          (True, "hvc1", "aac", True, True, ":3", "60"))
    check("clip: the sound is the monitor of the default sink (never a microphone)", ff[ff.index("pulse") + 2], "sunshine-stereo.monitor")
    check("clip: the length is clamped to 1..30 s", [hc.clip(x, run=_clip_run)[1]["secs"] for x in (0, 999, "x", 12)], [1, 30, 10, 12])
    code, out = hc.clip(5, run=_clip_run, env={"HOST_CLIP_AUDIO": "none"})
    ffn = [c for c in calls if c[0] == "ffmpeg"][-1]
    check("clip: HOST_CLIP_AUDIO=none records a silent clip (-an, no pulse input)", (out["audio"], "-an" in ffn, "pulse" in ffn), (False, True, False))
    check("clip: no pactl answer means a silent clip, not a failure", hc.clip(5, run=lambda a, **k: (_ for _ in ()).throw(FileNotFoundError()) if a[0] == "pactl" else _clip_run(a, **k))[1]["audio"], False)
    check("clip: a bad source name from pactl is never put in the command", hc.clip_audio_source(lambda a, **k: _P("bad name; rm -rf /\n"), {}), None)
    def _bad(argv, **kw):
        return _P("", 1) if argv[0] != "pactl" else _P("s\n")
    check("clip: ffmpeg failing, or an output that is not an mp4, is a 503 no_clip", (hc.clip(5, run=_bad)[0], hc.clip(5, run=lambda a, **k: (open(a[-1], "wb").write(b"x" * 3000) and _P()) if a[0] != "pactl" else _P("s\n"))[0]), (503, 503))
    hc._clip_lock.acquire()
    try:
        check("clip: a second recording while one runs is a 429 busy, at once", hc.clip(5, run=_clip_run), (429, {"why": "busy"}))
    finally:
        hc._clip_lock.release()
    check("clip: no ffmpeg is 503, a stuck recording 504", (hc.clip(5, run=lambda a, **k: (_ for _ in ()).throw(FileNotFoundError()) if a[0] != "pactl" else _P("s\n"))[0],
          hc.clip(5, run=lambda a, **k: (_ for _ in ()).throw(__import__("subprocess").TimeoutExpired(a, 1)) if a[0] != "pactl" else _P("s\n"))[0]), (503, 504))
    # Profiles, the switch, the recording status
    code, out = hc.clip(3, profile="ligero", run=_clip_run, env={})
    fl = [c for c in calls if c[0] == "ffmpeg"][-1]
    check("clip profile ligero: 480p wide cap, 30 fps, 1 Mbit video, mono 22 kHz audio at 48k", (out["profile"], "min(854,iw)" in " ".join(fl), fl[fl.index("-framerate") + 1], fl[fl.index("-b:v") + 1],
          fl[fl.index("-ac") + 1], fl[fl.index("-ar") + 1], fl[fl.index("-b:a") + 1]), ("ligero", True, "30", "1M", "1", "22050", "48k"))
    check("clip profile medio: 720p30 at 3M", (lambda f: ("min(1280,iw)" in " ".join(f), f[f.index("-framerate") + 1], f[f.index("-b:v") + 1]))(
          (hc.clip(3, profile="medio", run=_clip_run, env={}), [c for c in calls if c[0] == "ffmpeg"][-1])[1]), (True, "30", "3M"))
    check("clip: an unknown profile is a 400 that lists the real ones and records nothing", hc.clip(3, profile="ultra", run=_clip_run, env={}), (400, {"why": "bad_profile", "profiles": ["calidad", "full", "ligero", "medio"]}))
    import tempfile as _tf2, os as _os2
    cp = _os2.path.join(_tf2.mkdtemp(), "capture.json")
    check("capture switch: off and `full` until somebody turns it on", hc.capture_conf(cp), {"enabled": False, "profile": "full"})
    n0 = len(calls)
    check("clip with the switch off: 403 capture_off and ffmpeg never runs", (hc.clip(3, run=_clip_run, env={}, conf_path=cp), len(calls) == n0), ((403, {"why": "capture_off"}), True))
    code, st = hc.set_capture(cp, True, "ligero")
    check("capture switch on with a profile: saved, listed with the profiles on offer", (code, st["enabled"], st["profile"], sorted(st["profiles"]), st["recording"]), (200, True, "ligero", ["calidad", "full", "ligero", "medio"], {"active": False}))
    code, out = hc.clip(3, run=_clip_run, env={}, conf_path=cp)
    check("clip with the switch on and no profile named: the configured profile is used", (code, out["profile"]), (200, "ligero"))
    check("capture switch: a bad profile or a non-boolean is a 400 and nothing changes", (hc.set_capture(cp, None, "x")[0], hc.set_capture(cp, "yes")[0], hc.capture_conf(cp)["profile"]), (400, 400, "ligero"))
    check("capture switch: turning it off keeps the profile", (hc.set_capture(cp, False)[1]["enabled"], hc.capture_conf(cp)["profile"]), (False, "ligero"))
    seen = {}
    def _during(argv, **kw):
        if argv[0] == "ffmpeg":
            seen.update(hc.capture_status(cp)["recording"])
        return _clip_run(argv, **kw)
    hc.set_capture(cp, True, "full"); hc.clip(5, run=_during, env={}, conf_path=cp)
    check("recording status: active with the profile and length while ffmpeg runs, not active afterwards", (seen.get("active"), seen.get("profile"), seen.get("secs"), hc.capture_status(cp)["recording"]), (True, "full", 5, {"active": False}))
    # Stats: refresh, encoder, Sunshine's log, the verdict
    XR = "Screen 0: minimum 8 x 8, current 1920 x 1080, maximum 32767 x 32767\nHDMI-0 connected 1920x1080+0+0 (normal) 480mm x 270mm\n   1920x1080     60.00 +  59.96\n   1920x1080_144 144.00* \nDP-0 disconnected (normal)\n"
    check("display: the mode and refresh marked current", hc.display_mode(run=lambda c: XR), {"output": "HDMI-0", "mode": "1920x1080_144", "hz": 144.0})
    check("display: no X display is empty, not a crash", hc.display_mode(run=lambda c: (_ for _ in ()).throw(OSError("no"))), {})
    check("encoder: sessions, average fps and latency in ms", hc.encoder_stats(run=lambda c: "1, 143, 4200\n"), {"sessions": 1, "fps": 143.0, "latency_ms": 4.2})
    check("encoder: nvidia-smi saying N/A is an empty reading", hc.encoder_stats(run=lambda c: "0, [N/A], [N/A]\n"), {})
    import time as _tm
    now0 = _tm.mktime(_tm.strptime("2026-11-24 22:10:00", "%Y-%m-%d %H:%M:%S"))
    LOG = "\n".join(["[2026-11-24 22:00:00.100]: Error: Couldn't release NvFBC context from current thread: ",
        "[2026-11-24 22:00:00.200]: Error: Could not open codec [av1_nvenc]: Function not implemented",
        "[2026-11-24 22:03:43.100]: Error: Failed to create client: Daemon not running",
        "[2026-11-24 22:05:00.000]: Info: CLIENT CONNECTED",
        "[2026-11-24 22:05:01.000]: Info: Virtual Desktop: 1920x1080",
        "[2026-11-24 22:05:01.100]: Info: Creating encoder [hevc_nvenc]",
        "[2026-11-24 22:05:01.200]: Info: Streaming bitrate is 39388000",
        "[2026-11-24 22:05:02.000]: Error: Failed to start capture session: Cannot create capture session: the display server is in modeset",
        "[2026-11-24 22:09:00.000]: Warning: Dropped 12 frames"])
    sun = hc.parse_sunshine(LOG, now0)
    check("sunshine log: connected, codec, bitrate, resolution", (sun["client"], sun.get("codec"), sun.get("bitrate_mbps"), sun.get("resolution")), (True, "hevc_nvenc", 39.4, "1920x1080"))
    check("sunshine log: startup noise is not a problem, the capture failure and the dropped frames are",
          (sun["problem_count"], [("modeset" in x, "Dropped" in x) for x in sun["problems"]]), (2, [(True, False), (False, True)]))
    check("sunshine log: a problem older than the window is left out", hc.parse_sunshine(LOG, now0 + 3600)["problem_count"], 0)
    check("sunshine log: a disconnect ends the session", hc.parse_sunshine(LOG + "\n[2026-11-24 22:09:30.000]: Info: CLIENT DISCONNECTED", now0)["client"], False)
    D144, D60 = {"output": "HDMI-0", "mode": "1920x1080_144", "hz": 144.0}, {"output": "HDMI-0", "mode": "1920x1080", "hz": 60.0}
    check("verdict: 144 Hz and 143 fps is ok", hc.stream_verdict(D144, {"sessions": 1, "fps": 143.0}, {"client": True}), {"hz_ok": True, "frames": "ok", "fps": 143.0, "of": 144.0})
    check("verdict: 144 Hz screen but 90 fps out of the encoder is loss", hc.stream_verdict(D144, {"sessions": 1, "fps": 90.0}, {"client": True})["frames"], "loss")
    check("verdict: a 60 Hz screen is not the 144 target; 59 fps on it is fine for 60", (lambda v: (v["hz_ok"], v["frames"]))(hc.stream_verdict(D60, {"sessions": 1, "fps": 59.0}, {"client": True})), (False, "ok"))
    check("verdict: nobody streaming is idle, no reading is unknown", (hc.stream_verdict(D144, {"sessions": 0, "fps": 0.0}, {"client": False})["frames"], hc.stream_verdict({}, {}, {})["frames"], hc.stream_verdict({}, {}, {})["hz_ok"]), ("idle", "unknown", None))
    # Long recording: segments on this host, a cap on what is kept, a clean stop, delivery in parts, delete after delivery
    class _FP:  # a fake ffmpeg process
        def __init__(self): self.rc, self.sent, self.stdin = None, b"", self
        def poll(self): return self.rc
        def write(self, b): self.sent += b; self.rc = 0
        def flush(self): pass
        def wait(self, timeout=None): return self.rc
        def terminate(self): self.rc = -15
        def kill(self): self.rc = -9
        @property
        def returncode(self): return self.rc
    def _lr_reset():
        hc._lr.update(proc=None, name=None, dir=None, profile=None, since=0, stopped=None, thread=None)
    check("profile calidad: 720p30 at 1 Mbit/s", hc.PROFILES["calidad"]["about"], "720p30, 1 Mbit/s, stereo 64k")
    rroot = _tf2.mkdtemp()
    _lr_reset()
    check("rec start with the switch off: 403 capture_off, no process", hc.rec_start(cp2 := _os2.path.join(_tf2.mkdtemp(), "c.json"), popen=lambda *a, **k: 1 / 0, root=rroot, run=_clip_run), (403, {"why": "capture_off"}))
    hc.set_capture(cp2, True, "calidad")
    spawned = {}
    def _popen(argv, **kw):
        spawned["argv"], spawned["kw"] = argv, kw
        spawned["proc"] = _FP()
        return spawned["proc"]
    code, st = hc.rec_start(cp2, popen=_popen, root=rroot, run=_clip_run, env={"DISPLAY": ":5"}, cap=10_000_000_000, watcher=False)
    ra = spawned["argv"]
    check("rec start: 200 with a name like rec-YYYYMMDD-HHMMSS, the configured profile, the cap", (code, bool(hc._rec_name_ok(st["name"])), st["profile"], st["cap_bytes"], st["audio"]), (200, True, "calidad", 10_000_000_000, True))
    check("rec ffmpeg: x11grab of the display at 30 fps, 720p cap, 1M, H.265 NVENC, AAC 64k, Matroska segments of 600 s with keyframes at the cuts",
          (ra[ra.index("-framerate") + 1], "min(1280,iw)" in " ".join(ra), ra[ra.index("-b:v") + 1], "hevc_nvenc" in ra, ra[ra.index("-b:a") + 1], ra[ra.index("-segment_time") + 1], ra[ra.index("-segment_format") + 1],
           "n_forced*600" in " ".join(ra), ra[-1].endswith("seg_%03d.mkv")), ("30", True, "1M", True, "64k", "600", "matroska", True, True))
    check("segment length: 10 minutes at every profile today (their ceilings put 10 minutes well under 1 GB)", [hc.rec_segment_seconds(x) for x in ("full", "medio", "calidad", "ligero")], [600, 600, 600, 600])
    _o = hc.REC_SEG_BYTES
    try:
        hc.REC_SEG_BYTES = 100_000_000
        check("segment length: a size limit that 10 minutes would pass shortens it (100 MB at the `full` ceiling of 10 Mbit/s + 128k audio is 78 s, rounded down)", (hc.rec_segment_seconds("full"), hc.rec_segment_seconds("full", audio=False)), (78, 80))
        check("segment length: the cut keyframes follow the shortened length", "n_forced*78" in " ".join(hc.rec_argv({}, "/x/seg_%03d.mkv", "src.monitor", "full")), True)
    finally:
        hc.REC_SEG_BYTES = _o
    check("bitrate spelling: 10M, 1300k, a plain number, junk", (hc._bits("10M"), hc._bits("1300k"), hc._bits("500"), hc._bits("x")), (10_000_000.0, 1_300_000.0, 500.0, 0.0))
    check("rec process: its own session, stdin is a pipe so a clean `q` can stop it", (spawned["kw"].get("start_new_session"), spawned["kw"].get("stdin") == __import__("subprocess").PIPE), (True, True))
    check("rec start while recording: 409 with the running name", hc.rec_start(cp2, popen=_popen, root=rroot, run=_clip_run, watcher=False)[0:2], (409, {"why": "already_recording", "name": st["name"]}))
    code, stat = (lambda c: (c, hc.capture_status(cp2)))(200)
    check("status while recording: long kind, name, profile, cap", (stat["recording"]["active"], stat["recording"]["kind"], stat["recording"]["name"], stat["recording"]["profile"], stat["recording"]["cap_bytes"]), (True, "long", st["name"], "calidad", hc.REC_CAP_BYTES))
    for i, n in enumerate((900_000_000, 800_000_000, 700_000_000)):       # three finished segments of the running recording
        open(_os2.path.join(rroot, st["name"], f"seg_{i:03d}.mkv"), "wb").write(b"0" * 10)
    code, sm = hc.rec_stop(root=rroot)
    check("rec stop: asks ffmpeg to quit with `q`, reports name, why, segments and the largest segment", (code, spawned["proc"].sent, sm["name"], sm["why"], sm["segments"], sm["largest_segment_bytes"]), (200, b"q", st["name"], "requested", 3, 10))
    # cap and disk watch
    _lr_reset()
    wp, ev = _FP(), []
    wp.write = lambda b: (ev.append(b), setattr(wp, "rc", 0))[0]
    hc._lr.update(proc=wp, name="rec-20260101-000000", stopped=None)
    hc._rec_watch(wp, "rec-20260101-000000", rroot, 100, 0, tick=0, sleep=lambda s: None, size=lambda: 150, free=lambda: 1 << 60)
    check("watch: at the cap it stops ffmpeg with `q` and notes why", (ev, hc._lr["stopped"]), ([b"q"], "cap"))
    _lr_reset(); wp2 = _FP(); wp2.write = lambda b: setattr(wp2, "rc", 0)
    hc._lr.update(proc=wp2, name="rec-20260101-000001", stopped=None)
    hc._rec_watch(wp2, "rec-20260101-000001", rroot, 10**12, 5, tick=0, sleep=lambda s: None, size=lambda: 1, free=lambda: 1)
    check("watch: with the disk nearly full it stops too", hc._lr["stopped"], "disk")
    _lr_reset(); wp3 = _FP(); wp3.rc = 1
    hc._lr.update(proc=wp3, name="rec-20260101-000002", stopped=None)
    hc._rec_watch(wp3, "rec-20260101-000002", rroot, 10**12, 0, tick=0, sleep=lambda s: None)
    check("watch: ffmpeg dying by itself is recorded as failed", hc._lr["stopped"], "failed")
    # store full, parts, delete
    sroot = _tf2.mkdtemp()
    _lr_reset()
    os.makedirs(_os2.path.join(sroot, "rec-20260101-000000")); open(_os2.path.join(sroot, "rec-20260101-000000", "seg_000.mkv"), "wb").write(b"0" * 50)
    check("rec start with the store at the cap: 507 store_full", hc.rec_start(cp2, popen=_popen, root=sroot, run=_clip_run, cap=40, watcher=False)[0:2], (507, {"why": "store_full", "bytes": 50, "cap": 40}))
    old = hc.REC_PART_BYTES
    hc.REC_PART_BYTES = 100
    try:
        d3 = _os2.path.join(sroot, "rec-20260102-000000"); os.makedirs(d3)
        for i, n in enumerate((60, 60, 30, 200)):
            open(_os2.path.join(d3, f"seg_{i:03d}.mkv"), "wb").write(b"0" * n)
        check("parts: segments are grouped in order up to the part size; a bigger one is its own part", [[os.path.basename(x) for x in g] for g in hc.rec_parts("rec-20260102-000000", sroot)],
              [["seg_000.mkv"], ["seg_001.mkv", "seg_002.mkv"], ["seg_003.mkv"]])
        check("list: names, bytes, segments, parts", [(x["name"], x["bytes"], x["segments"], x["parts"]) for x in hc.rec_list(sroot)], [("rec-20260101-000000", 50, 1, 1), ("rec-20260102-000000", 350, 4, 3)])
    finally:
        hc.REC_PART_BYTES = old
    def _concat(argv, **kw):
        open(argv[-1], "wb").write(b"\x00\x00\x00\x20ftypisom" + b"0" * 2000)
        _concat.argv = argv
        return _P()
    code, f = hc.rec_part_file("rec-20260101-000000", 1, run=_concat, root=sroot)
    check("part file: joined with -c copy, hvc1, faststart, from a concat list", (code, "-c" in _concat.argv and _concat.argv[_concat.argv.index("-c") + 1] == "copy", "hvc1" in _concat.argv, "+faststart" in _concat.argv, f.endswith("-p1.mp4")), (200, True, True, True, True))
    __import__("shutil").rmtree(_os2.path.dirname(f), ignore_errors=True)
    check("part file: an unknown part or a name that is not ours is refused", (hc.rec_part_file("rec-20260101-000000", 9, run=_concat, root=sroot)[0], hc.rec_part_file("../etc", 1, root=sroot)[0]), (404, 400))
    check("delete: a name that does not look like ours or points elsewhere is refused", (hc.rec_delete("../x", sroot)[0], hc.rec_delete("rec-20260101-999999", sroot)[0]), (400, 404))
    code, out = hc.rec_delete("rec-20260101-000000", sroot)
    check("delete: removes the recording and says how much it freed; it is gone from the list", (code, out["freed_bytes"], [x["name"] for x in hc.rec_list(sroot)]), (200, 50, ["rec-20260102-000000"]))
    argv = hc.launch_argv(12210, {"DISPLAY": ":0", "XAUTHORITY": "/home/u/.Xauthority"})
    check("host: the game starts in its own transient user unit, so restarting the gate cannot kill it",
          (argv[:4], "KillMode=process" in argv, argv[-2:]), (["systemd-run", "--user", "--quiet", "--collect"], True, ["/usr/games/steam", "steam://rungameid/12210"]))
    check("host: the transient unit carries DISPLAY and XAUTHORITY", ("--setenv=DISPLAY=:0" in argv, "--setenv=XAUTHORITY=/home/u/.Xauthority" in argv), (True, True))
    check("host: HOST_LAUNCH_WRAP=none starts it directly", hc.launch_argv(12210, {"HOST_LAUNCH_WRAP": "none", "HOST_STEAM_BIN": "/s"}), ["/s", "steam://rungameid/12210"])
    for extra, label in (({"GATE_HOST_TOKEN": ""}, "unset"), ({"GATE_HOST_TOKEN": TOKEN}, "equal to the stacks' token")):
        env = Env()
        g = Gate(env, extra=extra)
        check(f"host token {label}: /host/* is off for either token",
              [g.req("/host/games", token=t) for t in (TOKEN, HOST_TOKEN)], [(403, '{"why": "host_disabled"}')] * 2)
        g.stop()


def bench_token_scenario():
    """/bench/* takes only GATE_BENCH_TOKEN; unset (or equal to GATE_TOKEN) it is refused, never a fallback to the stacks' token."""
    env = Env(); env.mod(limit=170)
    g = Gate(env)
    body = {"stack": "bench", "watts": 110}
    check("bench token: the stacks' token cannot start a bench", (g.req("/bench/start", body, token=TOKEN)[0], g.state()["bench"], env.st()["limit"]), (401, None, 170))
    check("bench token: no token at all", g.req("/bench/start", body, token=None)[0], 401)
    check("bench token: a wrong token", g.req("/bench/start", body, token="nope")[0], 401)
    check("bench token: the stacks' token cannot end or move one either",
          [g.req(p, b, token=TOKEN)[0] for p, b in (("/bench/watts", {"bench": "x", "watts": 100}), ("/bench/end", {"bench": "x"}))], [401, 401])
    code, b = g.j("/bench/start", body)
    check("bench token: the bench token starts one", (code, env.st()["limit"]), (200, 110))
    check("bench token: it opens nothing else (state, wake, done, off)",
          [g.req("/state", token=BENCH_TOKEN)[0], g.req("/wake", {"port": g.ports["llm"], "stack": "a"}, token=BENCH_TOKEN)[0],
           g.req("/done", {"lease": "x"}, token=BENCH_TOKEN)[0], g.req("/off", {"stack": "a"}, token=BENCH_TOKEN)[0]], [401, 401, 401, 401])
    check("bench token: the stacks' token still reads /state and sees the bench", g.state()["bench"]["id"], b["bench"])
    check("bench token: end with the bench token", (g.j("/bench/end", {"bench": b["bench"]})[0], env.st()["limit"]), (200, 170))
    g.stop()
    # unset: bench mode is off, whatever token comes
    env = Env()
    g = Gate(env, extra={"GATE_BENCH_TOKEN": ""})
    check("bench token unset: /bench/start is refused with either token",
          [g.req("/bench/start", body, token=t) for t in (TOKEN, BENCH_TOKEN, None)], [(403, '{"why": "bench_disabled"}')] * 3)
    check("bench token unset: nothing was changed, the other calls work", (g.state()["bench"], env.calls("sudo"), g.wake("llm")[0]), (None, [], 202))
    g.stop()
    # equal to the stacks' token: treated as unset
    env = Env()
    g = Gate(env, extra={"GATE_BENCH_TOKEN": TOKEN})
    check("bench token equal to GATE_TOKEN: refused, bench mode stays off", (g.req("/bench/start", body, token=TOKEN)[0], g.state()["bench"]), (403, None))
    check("bench token equal to GATE_TOKEN: logged", "equals GATE_TOKEN" in g.logtext(), True)
    g.stop()
    env = Env()
    g = Gate(env)
    check("bench token: the start log line names no token", (BENCH_TOKEN in g.logtext(), TOKEN in g.logtext()), (False, False))
    g.stop()
    # in-process: defaults
    sys.path.insert(0, HERE)
    import gate as G
    base = {"GATE_TOKEN": "x", "GATE_ENV_FILE": os.path.join(env.d, "none.env")}
    check("bench ttl default is 3600 s", G.Config(base).bench_ttl_s, 3600.0)
    check("bench ttl: GATE_BENCH_TTL_S overrides it", G.Config(dict(base, GATE_BENCH_TTL_S="7200")).bench_ttl_s, 7200.0)
    check("bench token: read from the environment, empty by default", (G.Config(base).bench_token, G.Config(dict(base, GATE_BENCH_TOKEN="y")).bench_token), ("", "y"))


def unlock_drift_unit():
    """selfcheck.unlock_drift in /state: the names of gpu-host/unlocks.py items in drift, from a fixed list, never their detail."""
    sys.path.insert(0, HERE)
    import gate as G
    d = tempfile.mkdtemp()
    def sc(unlocks):
        rec = {"at": time.time(), "verdict": "ok", "reasons": []}
        if unlocks is not ...:
            rec["unlocks"] = unlocks
        open(os.path.join(d, "selfcheck.json"), "w").write(json.dumps(rec))
        return G.load_watch(d)[0]["unlock_drift"]
    check("unlocks: no section (an older selfcheck) -> null", sc(...), None)
    check("unlocks: a section that failed (error text) -> null", sc({"error": "OSError: /home/x"}), None)
    check("unlocks: nothing in drift -> []", sc({"items": [{"item": "epp", "state": "ok", "detail": "EPP performance"}], "drift": []}), [])
    got = sc({"items": [{"item": "rest_cap", "state": "drift", "detail": "power limit at rest (W) 240, expected 200 /home/x"}],
              "drift": ["epp", "evil /home/x", 7, "rest_cap", "unlock_dkms", "pcie"], "facts": {"kernel": "secret"}})
    check("unlocks: known names only, in the fixed order", got, ["unlock_dkms", "rest_cap", "epp"])
    check("unlocks: the fixed list holds the 16 gpu_host items of unlocks.py", len(G.UNLOCK_ITEMS), 16)
    check("unlocks: a drift that is not a list -> null", sc({"drift": "epp"}), None)
    shutil.rmtree(d, ignore_errors=True)


VIEW_TOKEN = "v1ew-token-for-tests-0123456789"                # the overview page's read-only token (place tokens are 20-200 chars)


def view_token_unit():
    """GATE_VIEW_TOKEN is off while unset or equal to any other token."""
    sys.path.insert(0, HERE)
    import gate as G
    base = {"GATE_TOKEN": TOKEN, "GATE_ENV_FILE": "/nonexistent", "GATE_HOST_TOKEN": HOST_TOKEN, "GATE_BENCH_TOKEN": BENCH_TOKEN, "GATE_POWER_TOKEN": "powertok-" + "p" * 20}
    c = G.Config(dict(base, GATE_VIEW_TOKEN=VIEW_TOKEN))
    check("view token: read from the environment", (c.view_token, c.view_clash), (VIEW_TOKEN, False))
    check("view token: empty by default", (G.Config(base).view_token, G.Config(base).view_clash), ("", False))
    for k in ("GATE_TOKEN", "GATE_HOST_TOKEN", "GATE_BENCH_TOKEN", "GATE_POWER_TOKEN"):
        c = G.Config(dict(base, GATE_VIEW_TOKEN=base[k]))
        check(f"view token equal to {k}: off", (c.view_token, c.view_clash), ("", True))
    c = G.Config(dict(base, GATE_HOST_TOKEN=TOKEN, GATE_VIEW_TOKEN=TOKEN))
    check("view token equal to a host token that is itself off (= GATE_TOKEN): off too", c.view_token, "")
    check("ready poll: 0 or a negative value is raised to 0.1 s (no spin, no dead timing thread)",
          [G.Config(dict(base, GATE_READY_POLL_S=v)).ready_poll_s for v in ("0", "-1", "2")], [0.1, 0.1, 2.0])


def view_token_scenario():
    """The view token reads GET /state, /host/overview, /host/thermal and /host/maintenance and nothing else; it never writes."""
    env = Env()
    root = os.path.join(env.d, "places"); os.makedirs(root)
    PT = "powertok-" + "p" * 20
    extra = {"GATE_HOST_TOKEN": HOST_TOKEN, "GATE_POWER_TOKEN": PT, "GATE_VIEW_TOKEN": VIEW_TOKEN, "PLACES_ROOT": root,
             "PLACE_TICK_S": "3600", "PLACE_INCIDENT_S": "3600", "HOST_THERMAL_S": "3600"}
    g = Gate(env, extra=extra)
    code, st = g.j("/state", token=VIEW_TOKEN)
    check("view: reads /state", (code, "services" in st, "llm" in st.get("services", {})), (200, True, True))
    check("view: reads /host/overview like the host token", (g.req("/host/overview", token=VIEW_TOKEN)[0], g.req("/host/overview", token=HOST_TOKEN)[0]), (200, 200))
    code, th = g.j("/host/thermal?minutes=5", token=VIEW_TOKEN)
    check("view: reads /host/thermal (with its query)", (code, "rows" in th), (200, True))
    check("view: reads /host/maintenance", g.j("/host/maintenance", token=VIEW_TOKEN), (200, {"maintenance": None}))
    vo = (403, '{"why": "view_only"}')
    check("view: no other GET (games, host state, screenshot, capture, clip, recordings, night prep, power state, odd paths)",
          [g.req(p, token=VIEW_TOKEN) for p in ("/host/games", "/host/state", "/host/screenshot", "/host/capture", "/host/clip?s=5", "/host/rec/file?name=x",
                                                 "/host/nightprep", "/power/state", "/power/maintenance", "/state/x", "/host/overview/x",
                                                 "/state/", "/host/thermal/", "/host/maintenance/", "//host/games", "//power/state", "/host/inventory/")],
          [vo] * 17)
    check("view: an allowed path with an odd query reads nothing", g.req("/host/maintenance?x=1", token=VIEW_TOKEN)[0], 404)
    posts = (("/wake", {"port": g.ports["llm"], "stack": "a", "mode": "interactive"}), ("/off", {"stack": "a"}), ("/bench/start", {"stack": "b", "watts": 110}),
             ("/host/power", {"action": "suspend"}), ("/host/launch", {"appid": 1}), ("/host/maintenance", {"on": True, "minutes": 30, "why": "x"}),
             ("/host/rec", {"action": "start"}), ("/host/nightprep", {}), ("/power/maintenance", {"on": True, "minutes": 5}), ("/release", {"lease": "x", "close": True}))
    check("view: every POST is refused (wake, off, bench, power, launch, maintenance, recording, night prep, power budget, release)",
          [g.req(p, b, token=VIEW_TOKEN) for p, b in posts], [vo] * len(posts))
    st = g.state()
    check("view: nothing changed (no service, no maintenance, no bench, no suspend, no docker start)",
          (any(v["running"] for v in st["services"].values()), st["maintenance"], st["bench"], env.calls("sudo -n systemctl"), env.calls("docker start")),
          (False, None, None, [], []))
    check("view: it is no place token", g.req("/place/state", token=VIEW_TOKEN)[0], 401)
    check("view: the other tokens keep their own doors", (g.req("/state", token=TOKEN)[0], g.req("/host/maintenance", token=HOST_TOKEN)[0],
                                                          g.req("/host/overview", token=TOKEN)[0], g.req("/state", token=HOST_TOKEN)[0]), (200, 200, 401, 401))
    check("view: a wrong token is still 401", g.req("/host/overview", token="v1ew-token-for-tests-wrong-xxxx")[0], 401)
    check("view: the log names no token", VIEW_TOKEN in g.logtext(), False)
    g.stop()
    # equal to the stacks' token: off; that token keeps exactly its old doors
    env = Env()
    g = Gate(env, extra=dict(extra, GATE_VIEW_TOKEN=TOKEN, PLACES_ROOT=os.path.join(env.d, "absent")))
    check("view token = GATE_TOKEN: off, the stacks' token reads /state but not /host/*", (g.req("/state")[0], g.req("/host/overview", token=TOKEN)[0]), (200, 401))
    check("view token = GATE_TOKEN: logged", "GATE_VIEW_TOKEN equals another token" in g.logtext(), True)
    g.stop()
    # equal to a place token: off
    env = Env()
    root = os.path.join(env.d, "places"); os.makedirs(os.path.join(root, "p1"))
    import hashlib
    open(os.path.join(root, "p1", ".gate.hash"), "w").write(hashlib.sha256(VIEW_TOKEN.encode()).hexdigest())
    g = Gate(env, extra=dict(extra, PLACES_ROOT=root))
    check("view token = a place token: off", (g.req("/state", token=VIEW_TOKEN)[0], g.req("/host/overview", token=VIEW_TOKEN)[0]), (401, 401))
    check("view token = a place token: logged", "GATE_VIEW_TOKEN equals a place token" in g.logtext(), True)
    g.stop()
    # unset: the host's doors are as before
    env = Env()
    g = Gate(env, extra=dict(extra, GATE_VIEW_TOKEN=""))
    check("view token unset: that value opens nothing", (g.req("/state", token=VIEW_TOKEN)[0], g.req("/host/overview", token=VIEW_TOKEN)[0]), (401, 401))
    g.stop()


def ready_s_scenario():
    """ready_s: seconds from the gate's start of a service to its first /healthz 200, in usage.jsonl and /state last_ready_s."""
    env = Env()
    env.mod_container("upscaler", "running")                 # already up when the gate starts: adopted, no start to time
    # The adopted upscaler has no lease: with the tests' GATE_IDLE_S of 1.5 s the gate stopped it as idle whenever the steps before its
    # check took longer than that in real time (a loaded machine), and the wake below then started it fresh (202, not the adopted 200).
    # Its own idle time is long here: it stays adopted until the gate stops, and that shutdown writes its one ledger line.
    ready_extra = {"GATE_READY_POLL_S": "0.1", "GATE_IDLE_UPSCALER": "3600"}
    g = Gate(env, extra=ready_extra)
    fk = FakeService(g.ports["llm"]); fk.healthy = False
    check("ready_s: nothing timed yet -> null", g.state()["services"]["llm"]["last_ready_s"], None)
    t_asked = time.time()
    code, w = g.wake("llm")
    check("ready_s: started, 202", code, 202)
    time.sleep(0.6)
    check("ready_s: not ready yet -> still null", g.state()["services"]["llm"]["last_ready_s"], None)
    fk.healthy = True
    # Every /state runs the docker and nvidia-smi stubs (a python start each, behind one file lock shared with the gate's ticks): on a
    # loaded machine a few of them took the whole 5 s this check had. The deadline is a bound that costs nothing when it is met early.
    check("ready_s: timed by the gate's own probe, no second wake needed", wait_until(lambda: g.state()["services"]["llm"]["last_ready_s"] is not None, 5 * SCALE), True)
    r = g.state()["services"]["llm"]["last_ready_s"]
    took = time.time() - t_asked                             # this test's own clock: the docker start stub is slow under load too
    check("ready_s: about the time it took (0.6 s here, at most what the test itself saw)", r is not None and 0.4 <= r <= took + 0.1, True)
    check("ready_s: the log says it", "llm ready after" in g.logtext(), True)
    check("ready_s: an adopted service has none", (g.wake("upscaler")[0], g.state()["services"]["upscaler"]["last_ready_s"]), (200, None))
    g.j("/done", {"lease": w["lease"]})
    g.advance(5)
    check("ready_s: the run idles out", wait_until(lambda: any(x["service"] == "llm" for x in env.ledger()), 8), True)
    rec = [x for x in env.ledger() if x["service"] == "llm"][-1]
    check("ready_s: written to the ledger, equal to /state", (rec.get("ready_s"), "ready_miss" in rec), (r, False))
    g.stop()
    up = [x for x in env.ledger() if x["service"] == "upscaler"]
    check("ready_s: the adopted run's line has none", [("ready_s" in x, "ready_miss" in x) for x in up], [(False, False)])
    # a fresh gate on the same state dir shows the last ready_s of the ledger
    g = Gate(env, extra=ready_extra)
    st = g.state()["services"]
    check("ready_s: a new gate seeds last_ready_s from the ledger", (st["llm"]["last_ready_s"], st["tts"]["last_ready_s"]), (r, None))
    # a service whose /healthz never answers: ready_miss after 3x its budget, no ready_s
    code, w = g.wake("tts", mode="batch", batch="b1", jobs=5)
    check("ready_s: a batch start, 202", code, 202)
    g.advance(3 * 20 + 5)
    time.sleep(0.5)
    check("ready_s: release closes the run", g.j("/release", {"lease": w["lease"], "close": True})[0], 200)
    check("ready_s: its line is written", wait_until(lambda: any(x["service"] == "tts" for x in env.ledger()), 8), True)
    rec = [x for x in env.ledger() if x["service"] == "tts"][-1]
    check("ready_s: never ready -> ready_miss, no ready_s, /state stays null", ("ready_s" in rec, rec.get("ready_miss"), g.state()["services"]["tts"]["last_ready_s"]), (False, True, None))
    check("ready_s: no unexpected calls", env.calls("UNEXPECTED"), [])
    fk.srv.shutdown(); g.stop()


class FakeTime:
    """A stand-in for the time module inside gate.py: time() is the fake clock, the rest is the real module."""

    def __init__(self, real, t0=1_000_000.0):
        self.real, self.t = real, t0

    def time(self):
        return self.t

    def __getattr__(self, k):
        return getattr(self.real, k)


def inflight_chain_unit():
    """A chained video wakes once per segment, and one /done can cover them all (`wakes`). Wakes left over after a single plain /done
    (an older client) must not keep the lease "in flight" for ever, nor come back with the next job. Fake clock, in-process."""
    sys.path.insert(0, HERE)
    import gate as G
    env = Env()
    keep = {k: os.environ.get(k) for k in ("PATH", "STUB_STATE", "HOME")}
    os.environ.update(PATH=env.bin + os.pathsep + os.environ.get("PATH", ""), STUB_STATE=env.sp, HOME=env.d)
    real_time = G.time
    clock = G.time = FakeTime(real_time)
    try:
        cfg = G.Config({"GATE_TOKEN": "x", "GATE_ENV_FILE": os.path.join(env.d, "none.env"), "GATE_STATE_DIR": env.state_dir,
                        "GATE_POWER_PROFILES": env.profiles, "GATE_PROC_DIR": env.proc, "GATE_IDLE_S": "600", "GATE_IDLE_VIDGEN": "120"})
        gate = G.Gate(cfg)
        gate.service_busy = lambda s: False                  # the service's own /status says idle
        port = cfg.service_port("vidgen")
        body = {"port": port, "stack": "a", "mode": "interactive", "batch": None, "jobs": None, "bench": None}

        def lease_inflight():
            return next(iter(gate.leases.values())).inflight

        def stopped():
            gate.tick()
            return "vidgen" not in gate.running

        # the old behaviour, reproduced: three segments, three wakes, one done
        for _ in range(3):
            gate.wake(body)
        gate.done(next(iter(gate.leases)))
        check("chain, old client: 3 wakes and one plain done leave 2 in flight", lease_inflight(), 2)
        clock.t += 600
        check("chain, old client: 10 minutes later the video model is still held (idle is 120 s)", stopped(), False)
        clock.t += G.INFLIGHT_MAX_S
        check("chain, old client: past the 30 minute ceiling the service is released", stopped(), True)
        check("chain ledger: the run ended idle", [r["stop_reason"] for r in env.ledger()], ["idle"])
        # the stale count must not come back with the next job
        for _ in range(3):
            gate.wake(body)
        gate.done(next(iter(gate.leases)))
        clock.t += G.INFLIGHT_MAX_S + 5
        l = next(iter(gate.leases.values()))
        gate.wake(body)                                     # a new job, 30 minutes on: the 2 leftover wakes must not be added to it
        check("chain: an expired count does not come back with the next wake", l.inflight, 1)
        gate.done(l.id)
        check("chain: that one job's done brings it to zero", l.inflight, 0)
        gate.leases.clear()
        # the fix: the client says how many wakes its one done covers
        gate.stop_service("vidgen", "test")
        for _ in range(3):
            gate.wake(body)
        lid = next(iter(gate.leases))
        check("chain, new client: three wakes in flight", lease_inflight(), 3)
        check("chain, new client: one done covering 3 wakes", gate.done(lid, 3), (200, {"done": 1, "closed": False}))
        check("chain, new client: nothing in flight", lease_inflight(), 0)
        clock.t += 130
        check("chain, new client: the service goes idle after its own 120 s, not after the 30 minute ceiling", stopped(), True)
        # two overlapping commands of one stack: one done must not end the other's in-flight job
        for _ in range(2):
            gate.wake(body)
        lid = next(iter(gate.leases))
        gate.done(lid)
        check("chain: overlapping jobs, one plain done leaves the other in flight", lease_inflight(), 1)
        gate.done(lid, 5)
        check("chain: a done never takes the count below zero", lease_inflight(), 0)
        # a batch lease counts a job once, however many wakes it made
        gate.stop_service("vidgen", "test"); gate.leases.clear()
        bb = dict(body, mode="batch", batch="bb", jobs=2)
        for _ in range(3):
            gate.wake(bb)
        lid = next(iter(gate.leases))
        check("chain batch: a job of 3 wakes counts as one job (the batch of 2 stays open)", (gate.done(lid, 3), gate.leases[lid].inflight), ((200, {"done": 1, "closed": False}), 0))
    finally:
        G.time = real_time
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    # over HTTP: the field is validated
    env = Env()
    g = Gate(env)
    code, w = g.wake("llm")
    check("done wakes over HTTP: 3 is accepted", g.j("/done", {"lease": w["lease"], "wakes": 3}), (200, {"done": 1, "closed": False}))
    check("done wakes over HTTP: 0, a string, a float and 1001 are 400", [g.j("/done", {"lease": w["lease"], "wakes": v})[0] for v in (0, "2", 1.5, 1001)], [400] * 4)
    check("done: an old client (no wakes) still works", g.j("/done", {"lease": w["lease"]}), (200, {"done": 2, "closed": False}))
    g.stop()


def bench_restore_read_unit():
    """The limit cannot be read when the bench ends. The write may still work: try the restore before the saved value is given up;
    keep it (and retry on the tick) only when the restore cannot be confirmed either."""
    sys.path.insert(0, HERE)
    import gate as G
    env = Env(); env.mod(limit=170)
    keep = {k: os.environ.get(k) for k in ("PATH", "STUB_STATE", "HOME")}
    os.environ.update(PATH=env.bin + os.pathsep + os.environ.get("PATH", ""), STUB_STATE=env.sp, HOME=env.d)
    try:
        cfg = G.Config({"GATE_TOKEN": "x", "GATE_ENV_FILE": os.path.join(env.d, "none.env"), "GATE_STATE_DIR": env.state_dir,
                        "GATE_POWER_PROFILES": env.profiles, "GATE_PROC_DIR": env.proc})
        gate = G.Gate(cfg)
        real_info = gate.gpu.info
        code, b = gate.bench_start("bench", 110)
        check("restore read: bench at 110 W, found 170 saved", (code, env.st()["limit"], gate.pw), (200, 110, {"found": 170, "set": 110}))
        unreadable = {"name": None, "limit_w": None, "default_w": None, "min_w": None, "max_w": None, "free_mb": None, "draw_w": None}
        calls = {"n": 0}

        def flaky():                                         # the first read (the one bench_end makes) fails, the read-back works
            calls["n"] += 1
            return dict(unreadable) if calls["n"] == 1 else real_info()
        gate.gpu.info = flaky
        gate.bench_end(b["bench"])
        check("restore read: the restore was tried and confirmed, found is cleared",
              (env.st()["limit"], gate.pw, gate.restore_failed, gate.bench), (170, {"found": None, "set": None}, False, None))
        # both fail: found stays for the tick
        gate.gpu.info = real_info
        code, b = gate.bench_start("bench", 110)
        gate.gpu.info = lambda: dict(unreadable)
        gate.bench_end(b["bench"])
        check("restore read: nothing can be confirmed, found is kept and the tick retries", (gate.pw["found"], gate.restore_failed, gate.bench), (170, True, None))
        gate.gpu.info = real_info
        gate.tick()
        check("restore read: the tick restores once the card answers", (env.st()["limit"], gate.pw, gate.restore_failed), (170, {"found": None, "set": None}, False))
        check("restore read: only fixed sudo argv", all(c.startswith("sudo -n /usr/bin/nvidia-smi -pl ") for c in env.calls("sudo")), True)
    finally:
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def ext_evict_scenario():
    """vidgen needs the card: an idle Resolve is asked to close and waited for; a client that never closes is never killed."""
    env = Env(); env.mod(free=8000)
    g = Gate(env, extra={"GATE_IDLE_RESOLVE": "600", "GATE_EXT_CLOSE_WAIT_S": "5", "GATE_IDLE_S": "600"})
    fk = FakeService(g.ports["vidgen"])
    code, w = g.wake("resolve")
    env.fake_proc(6001, RESOLVE, ":99")
    wait_until(lambda: g.state()["services"]["resolve"]["running"])
    g.j("/done", {"lease": w["lease"]})
    box = {}
    t = threading.Thread(target=lambda: box.update(v=g.wake("vidgen", stack="stackB")))
    t.start()
    check("evict: the idle Resolve is asked to close", wait_until(lambda: g.j("/beat", {"lease": w["lease"]}) == (200, {"close": "evicted"}), 5), True)
    time.sleep(0.6)
    check("evict: the waker is still waiting for the process", (t.is_alive(), env.calls("docker start")), (True, []))
    env.drop_proc(6001)
    t.join(10)
    check("evict: vidgen starts once the process is gone", (box["v"][0], env.running("vidgen")), (202, True))
    wait_until(lambda: [r for r in env.ledger() if r["service"] == "resolve"])
    check("evict: ledger reason evicted", [r["stop_reason"] for r in env.ledger() if r["service"] == "resolve"], ["evicted"])
    # exclusive the other way: Resolve cannot start next to a working vidgen
    fk.state = "running"
    check("evict: resolve refused while vidgen works", g.wake("resolve", stack="stackC"), (409, {"why": "exclusive"}))
    fk.state = "idle"
    g.j("/off", {"stack": "stackB"})
    wait_until(lambda: not env.running("vidgen"))
    fk.srv.shutdown(); g.stop()
    # a client that never closes: the waker is refused with the original why, nothing is killed
    env = Env(); env.mod(free=8000)
    g = Gate(env, extra={"GATE_IDLE_RESOLVE": "600", "GATE_EXT_CLOSE_WAIT_S": "1.5", "GATE_IDLE_S": "600"})
    fk = FakeService(g.ports["vidgen"])
    code, w = g.wake("resolve")
    env.fake_proc(6002, RESOLVE, ":99")
    wait_until(lambda: g.state()["services"]["resolve"]["running"])
    g.j("/done", {"lease": w["lease"]})
    box = {}
    t = threading.Thread(target=lambda: box.update(v=g.wake("vidgen", stack="stackB")))
    t0 = time.time(); t.start()
    check("evict: refused case, the request is visible while waiting", wait_until(lambda: g.state()["services"]["resolve"]["close"] == "evicted", 3), True)
    t.join(10)
    check("evict: the waker is refused with the original why after the wait", (box["v"], time.time() - t0 >= 1.4), ((409, {"why": "exclusive"}), True))
    st = g.state()["services"]["resolve"]
    check("evict: the close request is withdrawn, Resolve keeps running", (st["running"], st["close"], os.path.exists(os.path.join(env.proc, "6002"))), (True, None, True))
    check("evict: nothing was started or stopped", (env.calls("docker start"), env.calls("docker stop"), env.calls("UNEXPECTED")), ([], [], []))
    check("evict: no ledger line for the live Resolve", [r for r in env.ledger() if r["service"] == "resolve"], [])
    check("evict: its lease is still valid", g.j("/beat", {"lease": w["lease"]}), (200, {"close": None}))
    fk.srv.shutdown(); g.stop()


def ext_down_scenario():
    """/down: the client reports the close; a start that never came up is dropped. A long tick, so only /down acts."""
    env = Env()
    g = Gate(env, extra={"GATE_TICK_S": "300", "GATE_IDLE_RESOLVE": "600"})
    code, w = g.wake("resolve")
    check("down: granted", (code, w["go"], env.st()["limit"]), (202, True, 120))
    check("down: start abandoned", g.j("/down", {"lease": w["lease"]}), (200, {"ok": True}))
    s = g.state()["services"]["resolve"]
    check("down: grant dropped, no lease left", (s["running"], s["leases"]), (False, 0))
    check("down: limit restored after an abandoned start", env.st()["limit"], 200)
    check("down: unknown lease", g.j("/down", {"lease": w["lease"]}), (404, {"why": "unknown_lease"}))
    check("down: bad body", g.j("/down", {})[0], 400)
    code, w = g.wake("resolve")
    env.fake_proc(7001, RESOLVE, ":99")
    check("down: running by /proc", g.wake("resolve")[0], 200)
    g.j("/done", {"lease": w["lease"]}); g.j("/done", {"lease": w["lease"]})
    check("down: process still there, nothing ends", (g.j("/down", {"lease": w["lease"]})[0], g.state()["services"]["resolve"]["running"]), (200, True))
    env.drop_proc(7001)
    check("down: process gone, /down ends the run", g.j("/down", {"lease": w["lease"]}), (200, {"ok": True}))
    check("down: ledger reason released", [r["stop_reason"] for r in env.ledger() if r["service"] == "resolve"], ["released"])
    check("down: limit restored", env.st()["limit"], 200)
    check("down: no unexpected calls", env.calls("UNEXPECTED"), [])
    g.stop()


def ext_timeout_unit():
    """A grant whose process never shows up is dropped after twice its ready budget (in-process, with a 1 s budget)."""
    sys.path.insert(0, HERE)
    import gate as G
    env = Env()
    keep = {k: os.environ.get(k) for k in ("PATH", "STUB_STATE", "HOME")}
    os.environ.update(PATH=env.bin + os.pathsep + os.environ.get("PATH", ""), STUB_STATE=env.sp, HOME=env.d)
    saved, real_time = G.SERVICES["resolve"], G.time
    try:
        clock = G.time = FakeTime(real_time, real_time.time())     # the fake clock moves instead of a sleep
        G.SERVICES["resolve"] = (saved[0], saved[1], 1)
        cfg = G.Config({"GATE_TOKEN": "x", "GATE_ENV_FILE": os.path.join(env.d, "none.env"), "GATE_STATE_DIR": env.state_dir,
                        "GATE_POWER_PROFILES": env.profiles, "GATE_PROC_DIR": env.proc})
        gate = G.Gate(cfg)
        body = {"port": saved[0], "stack": "a", "mode": "interactive", "batch": None, "jobs": None, "bench": None}
        code, out = gate.wake(body)
        check("timeout: granted", (code, out["go"], env.st()["limit"]), (202, True, 120))
        gate.tick()
        check("timeout: still waiting within twice the budget", "resolve" in gate.starting, True)
        clock.t += 2.2
        gate.tick()
        check("timeout: grant dropped, no lease left", (gate.starting, gate.leases), ({}, {}))
        check("timeout: limit restored", env.st()["limit"], 200)
    finally:
        G.SERVICES["resolve"], G.time = saved, real_time
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def bench_scenario():
    """Bench mode: a measured cap with nothing else on the card; wakes without the bench id wait; the old limit comes back."""
    env = Env(); env.mod(limit=170)
    g = Gate(env, extra={"GATE_IDLE_S": "600"})
    # refused while a job runs or another stack holds a running service
    code, w = g.wake("llm", stack="stackA")
    check("bench: busy_jobs with a job in flight", g.j("/bench/start", {"stack": "bench", "watts": 110}), (409, {"why": "busy_jobs"}))
    g.j("/done", {"lease": w["lease"]})
    check("bench: busy_jobs while another stack holds a service", g.j("/bench/start", {"stack": "bench", "watts": 110}), (409, {"why": "busy_jobs"}))
    g.j("/off", {"stack": "stackA"})
    wait_until(lambda: not env.running("llm"))
    wait_until(lambda: env.st()["limit"] == 170)
    check("bench: bad bodies", [g.j("/bench/start", b)[0] for b in ({"stack": "bench"}, {"stack": "bench", "watts": 0}, {"stack": "a b", "watts": 100}, {"stack": "bench", "watts": "9"})], [400] * 4)
    env.fake_proc(8001, "/usr/bin/vrserver")
    check("bench: refused while a VR session runs", g.j("/bench/start", {"stack": "bench", "watts": 110}), (409, {"why": "vr"}))
    env.drop_proc(8001)
    env.mod(sudo_fail=True)
    check("bench: power failure", g.j("/bench/start", {"stack": "bench", "watts": 110}), (503, {"why": "power_failed"}))
    check("bench: a failed start leaves no bench", g.state()["bench"], None)
    env.mod(sudo_fail=False)
    # start
    code, b = g.j("/bench/start", {"stack": "bench", "watts": 110})
    bid = b["bench"] if code == 200 else None
    check("bench: start", (code, sorted(b), env.st()["limit"]), (200, ["bench"], 110))
    st = g.state()["bench"]
    check("bench: /state shows it", (sorted(st), st["id"], st["watts"], type(st["started"]).__name__), (["id", "started", "watts"], bid, 110, "int"))
    check("bench: second bench refused", g.j("/bench/start", {"stack": "bench", "watts": 120}), (409, {"why": "bench"}))
    check("bench: wake without the id refused", g.wake("llm"), (409, {"why": "bench"}))
    check("bench: wake with a wrong id refused", g.wake("llm", bench="other"), (409, {"why": "bench"}))
    check("bench: unknown port still 404", g.j("/wake", {"port": 9, "stack": "a"}), (404, {"why": "unknown"}))
    code, wb = g.wake("llm", stack="bench", mode="batch", batch="m1", jobs=1, bench=bid)
    check("bench: wake with the id works (batch)", code, 202)
    time.sleep(0.7)
    check("bench: profiles are not applied during a bench", env.st()["limit"], 110)
    check("bench: watts change", g.j("/bench/watts", {"bench": bid, "watts": 150}), (200, {"bench": bid, "watts": 150}))
    check("bench: cap follows", (env.st()["limit"], g.state()["bench"]["watts"]), (150, 150))
    check("bench: watts clamped to the card range", g.j("/bench/watts", {"bench": bid, "watts": 500}), (200, {"bench": bid, "watts": 200}))
    check("bench: watts unknown bench", g.j("/bench/watts", {"bench": "nope", "watts": 120}), (404, {"why": "unknown_bench"}))
    g.j("/bench/watts", {"bench": bid, "watts": 125})
    check("bench: batch done ends the run", g.j("/done", {"lease": wb["lease"]})[1]["closed"], True)
    wait_until(lambda: [r for r in env.ledger() if r["service"] == "llm"])
    check("bench: ledger carries the bench id", [r.get("bench") for r in env.ledger() if r["service"] == "llm"], [None, bid])
    code, wb = g.wake("llm", stack="bench", mode="batch", batch="m2", jobs=None, bench=bid)
    check("bench: end refuses a wrong id", g.j("/bench/end", {"bench": "nope"}), (404, {"why": "unknown_bench"}))
    check("bench: end", g.j("/bench/end", {"bench": bid}), (200, {"ok": True}))
    check("bench: /state bench null again", g.state()["bench"], None)
    check("bench: normal power logic resumes with a running profiled service", wait_until(lambda: env.st()["limit"] == 130), True)
    check("bench: the id is no longer accepted", g.wake("llm", stack="bench", mode="batch", batch="m3", jobs=None, bench=bid), (409, {"why": "bench"}))
    check("bench: wakes work again", g.wake("llm", stack="stackA")[0] in (200, 202), True)
    g.j("/release", {"lease": wb["lease"], "close": False})
    g.j("/off", {"stack": "stackA"})
    check("bench: end twice", g.j("/bench/end", {"bench": bid}), (404, {"why": "unknown_bench"}))
    check("bench: idle again, the limit found before the bench comes back", wait_until(lambda: env.st()["limit"] == 170, 15), True)
    # nothing else running: end restores at once
    code, b = g.j("/bench/start", {"stack": "bench", "watts": 100})
    check("bench: start 2", (code, env.st()["limit"]), (200, 100))
    check("bench: end restores the found limit", (g.j("/bench/end", {"bench": b["bench"]})[0], env.st()["limit"]), (200, 170))
    check("bench: only fixed sudo argv", all(c.startswith("sudo -n /usr/bin/nvidia-smi -pl ") for c in env.calls("sudo")), True)
    check("bench: no unexpected calls", env.calls("UNEXPECTED"), [])
    g.stop()
    # a bench that expires restores the limit by itself
    env = Env(); env.mod(limit=160)
    g = Gate(env, extra={"GATE_BENCH_TTL_S": "1"})
    code, b = g.j("/bench/start", {"stack": "bench", "watts": 105})
    check("bench ttl: started", (code, env.st()["limit"]), (200, 105))
    g.advance(1.5)
    check("bench ttl: expires and restores", wait_until(lambda: g.state()["bench"] is None and env.st()["limit"] == 160, 8), True)
    check("bench ttl: logged", "bench expired" in g.logtext(), True)
    g.stop()


def power_profile_unit():
    sys.path.insert(0, HERE)
    import gate as G
    prof = G.load_profiles(os.path.join(os.path.dirname(HERE), "power_profiles.conf"))
    check("repo profile: 3060 Ti", G.profile_for(prof, "NVIDIA GeForce RTX 3060 Ti")["vidgen"], 130)
    check("repo profile: 1070 Ti", G.profile_for(prof, "NVIDIA GeForce GTX 1070 Ti"), {"llm": 100})
    check("repo profile: unknown card", G.profile_for(prof, "NVIDIA GeForce GTX 1060"), {})
    check("env file parser", G.parse_env_file(os.path.join(tempfile.mkdtemp(), "none")), {})


def install_scenario():
    env = Env()
    script = os.path.join(HERE, "install_gate.sh")
    host_env = os.path.join(env.d, "host.env")
    base = {k: v for k, v in os.environ.items() if not k.startswith("GATE_")}
    base.update(PATH=env.bin + os.pathsep + os.environ.get("PATH", ""), STUB_STATE=env.sp, HOME=env.d, GATE_ENV_FILE=host_env)
    open(host_env, "w").write("LLM_POWER_W=130\n")
    r = subprocess.run(["bash", script], env=base, capture_output=True, text=True)
    check("install without GATE_TOKEN fails", r.returncode != 0 and "GATE_TOKEN" in (r.stdout + r.stderr), True)
    check("install without token wrote nothing", os.path.exists(os.path.join(env.d, ".config/systemd/user/bridgeai-gate.service")), False)
    open(host_env, "w").write(f"GATE_TOKEN='{TOKEN}'\nGATE_PORT=8711\n")
    env.mod(cron="* * * * * flock -n /tmp/x '/r/gpu-host/gpu_power.sh'\n0 3 * * * /usr/bin/other-job\n")
    r = subprocess.run(["bash", script], env=base, capture_output=True, text=True)
    check("install ok", r.returncode, 0)
    unit = os.path.join(env.d, ".config/systemd/user/bridgeai-gate.service")
    text = open(unit).read() if os.path.exists(unit) else ""
    check("unit ExecStart", f"ExecStart=/usr/bin/env python3 -I {HERE}/gate.py" in text, True)
    check("unit restarts on failure", "Restart=on-failure" in text, True)
    check("unit has no token", TOKEN in text, False)
    check("systemctl calls", env.calls("systemctl"), ["systemctl --user daemon-reload", "systemctl --user enable bridgeai-gate.service", "systemctl --user restart bridgeai-gate.service"])
    check("install says the restart drops leases", "restart" in r.stdout and "adopts" in r.stdout, True)
    check("gpu_power cron line removed, others kept", env.st()["cron"], "0 3 * * * /usr/bin/other-job\n")
    check("firewall reminder with the port", "8711" in r.stdout, True)
    check("token not printed", TOKEN in r.stdout + r.stderr, False)
    packs = os.path.join(env.d, ".local/share/bridgeai-gate")
    check("install keeps a copy of the language packs for the desktop notices",
          [os.path.isfile(os.path.join(packs, f)) for f in ("aibridge_lang.py", "locales/es/gpu-host.gate.place_control.json")], [True, True])
    # a copy that fails halfway (a full disk) leaves the packs that were installed
    broken = os.path.join(env.d, "broken-cp")
    os.makedirs(broken)
    with open(os.path.join(broken, "cp"), "w") as f:
        f.write('#!/bin/sh\ncase "$*" in */locales*) echo "cp: no space left on device" >&2; exit 1 ;; esac\nexec %s "$@"\n' % shutil.which("cp"))
    os.chmod(os.path.join(broken, "cp"), 0o755)
    r = subprocess.run(["bash", script], env=dict(base, PATH=broken + os.pathsep + base["PATH"]), capture_output=True, text=True)
    check("a failed copy of the packs stops the install and leaves the installed ones",
          [r.returncode != 0] + [os.path.isfile(os.path.join(packs, f)) for f in ("aibridge_lang.py", "locales/es/gpu-host.gate.place_control.json")], [True, True, True])
    # gpu_power.sh steps aside once the gate is installed
    gp = os.path.join(os.path.dirname(HERE), "gpu_power.sh")
    env2 = dict(base, XDG_CONFIG_HOME=os.path.join(env.d, ".config"))
    env.mod(calls=[])
    r = subprocess.run(["bash", gp], env=env2, capture_output=True, text=True, timeout=20)
    check("gpu_power.sh exits at once with the gate installed", (r.returncode, env.st()["calls"]), (0, []))


def gate_mod_maint(env=None):
    """maintenance.py loaded by path (the battery runs python3 -I)."""
    import importlib.util as _ilu
    _ms = _ilu.spec_from_file_location("maintenance", os.path.join(HERE, "maintenance.py")); m = _ilu.module_from_spec(_ms); _ms.loader.exec_module(m)
    return m


def run_services_scenario():
    """run_services.sh in a copy of the layout (no host.env: nothing real is read), against the stub docker."""
    env = Env()
    root = os.path.join(env.d, "repo"); os.makedirs(os.path.join(root, "gpu-host"))
    for f in ("run_services.sh", "gpu_power.sh"):
        shutil.copy(os.path.join(os.path.dirname(HERE), f), os.path.join(root, "gpu-host", f))
    os.makedirs(os.path.join(root, "gpu-host", "gate"))
    shutil.copy(os.path.join(HERE, "maintenance.py"), os.path.join(root, "gpu-host", "gate", "maintenance.py"))   # run_services.sh maint
    rs = os.path.join(root, "gpu-host", "run_services.sh")
    base = {k: v for k, v in os.environ.items() if not k.startswith(("GATE_", "GPU_", "LLM"))}
    base.update(PATH=env.bin + os.pathsep + os.environ.get("PATH", ""), STUB_STATE=env.sp, HOME=env.d,
                XDG_CONFIG_HOME=os.path.join(env.d, "cfg"), GATE_STATE_DIR=env.state_dir, RUN_SERVICES_SETTLE_S="0")

    def run(*args):
        env.mod(calls=[])
        r = subprocess.run(["bash", rs, *args], env=base, capture_output=True, text=True, timeout=60)
        return r.returncode, env.calls("docker")

    check("create makes the container, starts nothing", run("create", "stt"),
          (0, ["docker inspect stt", "docker rm stt", "docker create stt"]))
    check("busy on", (run("busy", "on")[0], os.path.exists(os.path.join(env.state_dir, "busy"))), (0, True))
    check("busy status", subprocess.run(["bash", rs, "busy", "status"], env=base, capture_output=True, text=True).stdout.strip(), "busy: on")
    check("busy off", (run("busy", "off")[0], os.path.exists(os.path.join(env.state_dir, "busy"))), (0, False))
    check("busy bad word", run("busy", "maybe")[0], 2)
    r = subprocess.run(["bash", rs, "maint", "on", "15", "cleaning"], env=base, capture_output=True, text=True)
    check("maint on: the file with an end time and the note", (r.returncode, json.load(open(os.path.join(env.state_dir, "maintenance")))["why"]), (0, "cleaning"))
    check("maint status says until when", subprocess.run(["bash", rs, "maint", "status"], env=base, capture_output=True, text=True).stdout.startswith("maintenance: on until "), True)
    check("maint off", (subprocess.run(["bash", rs, "maint", "off"], env=base, capture_output=True, text=True).returncode,
                        os.path.exists(os.path.join(env.state_dir, "maintenance"))), (0, False))
    check("maint bad minutes", subprocess.run(["bash", rs, "maint", "on", "x"], env=base, capture_output=True, text=True).returncode, 2)
    os.makedirs(os.path.join(env.d, "cfg/systemd/user"))
    open(os.path.join(env.d, "cfg/systemd/user/bridgeai-gate.service"), "w").write("[Service]\n")
    check("gate installed: no blind start", run("stt"), (0, ["docker inspect stt", "docker rm stt", "docker create stt"]))
    check("gate installed: start is explicit", run("start", "stt")[1], ["docker rm stt", "docker run stt"])
    os.unlink(os.path.join(env.d, "cfg/systemd/user/bridgeai-gate.service"))
    check("no gate: default still starts", run("stt")[1], ["docker rm stt", "docker run stt"])

    # every service without capabilities or privilege escalation; the ones that run as a user use GPU_SVC_UID, not 1000
    log = os.path.join(env.d, "docker-args.jsonl")
    def args_of(*names, **extra):
        if os.path.exists(log):
            os.unlink(log)
        r = subprocess.run(["bash", rs, "create", *names], env={**base, "STUB_DOCKER_ARGS": log, **extra}, capture_output=True, text=True, timeout=60)
        got = {}
        for line in open(log) if os.path.exists(log) else []:
            a = json.loads(line); got[a[a.index("--name") + 1]] = a
        return r, got
    def opt(a, flag):
        return [a[i + 1] for i, x in enumerate(a[:-1]) if x == flag]
    r, got = args_of("stt", "tts", "imggen", "mosher", IMAGE_TOKEN="t", MOSH_TOKEN="t")
    check("hardened: stt, tts, imggen, mosher drop every capability and cannot escalate",
          {n: ("ALL" in opt(a, "--cap-drop"), "no-new-privileges" in opt(a, "--security-opt"), bool(opt(a, "--pids-limit"))) for n, a in got.items()},
          {n: (True, True, True) for n in ("stt", "tts", "imggen", "mosher")})
    check("without GPU_SVC_UID: the user services keep 1000 and the operator is told", ({n: opt(a, "--user") for n, a in got.items()},
          "GPU_SVC_UID is not set" in r.stderr or os.getuid() != 1000), ({"stt": [], "tts": [], "imggen": ["1000:1000"], "mosher": ["1000:1000"]}, True))
    r, got = args_of("imggen", "vidgen", "vidpost", "mosher", IMAGE_TOKEN="t", VIDEO_TOKEN="t", VIDPOST_TOKEN="t", MOSH_TOKEN="t", GPU_SVC_UID="2900")
    check("GPU_SVC_UID: the user services and their /work tmpfs use it", {n: (opt(a, "--user"), all("uid=2900,gid=2900" in t for t in opt(a, "--tmpfs")))
          for n, a in got.items()}, {n: (["2900:2900"], True) for n in ("imggen", "vidgen", "vidpost", "mosher")})
    r, got = args_of("tts", AIBRIDGE_LANGS="es,ru")
    check("the TTS container gets the installation's languages", "AIBRIDGE_LANGS=es,ru" in opt(got["tts"], "-e"), True)
    check("GPU_SVC_UID 0 or a word is refused", [args_of("mosher", MOSH_TOKEN="t", GPU_SVC_UID=v)[0].returncode for v in ("0", "root")], [2, 2])
    mdir = os.path.join(env.d, "models"); os.makedirs(mdir); open(os.path.join(mdir, "m.gguf"), "w").close()
    slots = os.path.join(env.d, "slots")
    llm_env = dict(MODELS_DIR=mdir, LLM_MODEL="m.gguf", LLM_MMPROJ="", LLM_SLOTS_DIR=slots)
    r, got = args_of("llm", **llm_env)
    check("llm hardened; without GPU_SVC_UID its slots stay 0700 and it runs as the caller", (r.returncode, "ALL" in opt(got["llm"], "--cap-drop"),
          opt(got["llm"], "--user"), oct(os.stat(slots).st_mode & 0o7777)), (0, True, [f"{os.getuid()}:{os.getgid()}"], "0o700"))
    r, got = args_of("llm", GPU_SVC_UID="2900", GPU_SVC_GID="2901", **llm_env)
    check("llm with GPU_SVC_UID: runs as it, slots 1733 (the service writes, the gate owns and deletes)",
          (r.returncode, opt(got["llm"], "--user"), oct(os.stat(slots).st_mode & 0o7777)), (0, ["2900:2901"], "0o1733"))
    check("no unexpected calls", env.calls("UNEXPECTED"), [])


class QWorld:
    """queue_unit: one in-process gate on the stubs, a fake clock, and each service's /status set by the test (IDLE unless told)."""
    IDLE = {"busy": False, "eta_s": None, "avg_s": None}

    def __init__(self, G, clock, **cfg_extra):
        self.G, self.clock, self.env = G, clock, Env()
        os.environ.update(PATH=self.env.bin + os.pathsep + self.path0, STUB_STATE=self.env.sp, HOME=self.env.d)
        c = {"GATE_TOKEN": "x", "GATE_ENV_FILE": os.path.join(self.env.d, "none.env"), "GATE_STATE_DIR": self.env.state_dir,
             "GATE_POWER_PROFILES": self.env.profiles, "GATE_PROC_DIR": self.env.proc, "GATE_IDLE_S": "600"}
        c.update(cfg_extra)
        self.cfg = G.Config(c)
        self.status = {}
        self.new_gate()

    def new_gate(self):
        self.gate = self.G.Gate(self.cfg)
        self.gate.service_status = lambda s: dict(self.status.get(s, self.IDLE))
        self.gate.service_healthy = lambda s: True
        return self.gate

    def body(self, svc, stack, job=None, ticket=None, units=1):
        b = {"port": self.cfg.service_port(svc), "stack": stack, "mode": "interactive", "batch": None, "jobs": None, "bench": None}
        if job:
            b.update(queue=True, job=job, units=units, ticket=ticket)
        return b

    def wake(self, svc, stack, job=None, ticket=None, units=1):
        return self.gate.wake(self.body(svc, stack, job, ticket, units))

    def seen(self):
        """What a tick does for the line: read every running service's /status (svc_seen)."""
        for s in sorted(self.gate.running):
            self.gate.service_busy(s)

    def occ(self, svc):
        with self.gate.lock:
            return self.gate._occupied(svc, self.G.time.time())

    def lease(self, stack, svc):
        return next(l for l in self.gate.leases.values() if l.stack == stack and svc in l.svcs)

    def ready(self, svc, stack="warm"):
        """svc up and ready, with no job in flight."""
        code, w = self.wake(svc, stack)
        self.gate.wake(self.body(svc, stack))                # the probe answers (service_healthy is True): ready
        self.gate.done(w["lease"], 2)
        return code


def queue_unit():
    """The shared line inside the gate (opt-in by "queue" in /wake), in process: fake clock, docker and nvidia-smi stubs, /status set by the test."""
    sys.path.insert(0, HERE)
    import gate as G
    keep = {k: os.environ.get(k) for k in ("PATH", "STUB_STATE", "HOME")}
    QWorld.path0 = os.environ.get("PATH", "")
    real_time = G.time
    clock = G.time = FakeTime(real_time)
    try:
        # 1-3, 5: one slot, a second stack waits with a ticket, an older client is not queued, the head is granted when the slot frees
        w = QWorld(G, clock)
        w.ready("imggen")
        code, a = w.wake("imggen", "stackA", "jobA-0001")
        check("line: queue + free slot + empty line: today's 200 at once", (code, sorted(a)), (200, ["eta_s", "lease", "running"]))
        check("line: the job holds the slot (/state services.imggen.jobs 1 of 1)", (w.gate.state()["services"]["imggen"]["jobs"], w.gate.state()["services"]["imggen"]["slots"]), (1, 1))
        ps0 = w.env.st().get("ps", 0)
        code, b = w.wake("imggen", "stackB", "jobB-0001")
        check("line: a second stack is queued: 202, position 1, ticket, eta, poll_s 3, no lease",
              (code, b.get("queued"), b.get("position"), len(b.get("ticket", "")), b.get("poll_s"), isinstance(b.get("eta_s"), int), "lease" in b),
              (202, True, 1, 16, 3, True, False))
        check("line: queuing makes no docker call", w.env.st().get("ps", 0), ps0)
        code, c = w.wake("imggen", "stackC")
        check("line: an older client (no queue) on the running service gets today's 200, unchanged", (code, sorted(c), c["running"], c["eta_s"]),
              (200, ["eta_s", "lease", "running"], True, 0))
        w.gate.done(c["lease"])
        code, b2 = w.wake("imggen", "stackB", "jobB-0002")
        check("line: the same stack's next job goes behind it; the second polls as often as the head", (code, b2["position"], b2["poll_s"]), (202, 2, 3))
        w.gate.done(a["lease"], 1, "jobA-0001")
        check("line: the done frees the slot", w.occ("imggen"), 0)
        check("line: a poll that is not the head stays queued when the slot frees", w.wake("imggen", "stackB", "jobB-0002", b2["ticket"])[1].get("position"), 2)
        code, d = w.wake("imggen", "stackD", "jobD-0001")
        check("line: a new arrival never goes ahead of the head", (code, d["position"] > 1), (202, True))
        code, g = w.wake("imggen", "stackB", "jobB-0001", b["ticket"])
        check("line: the head's poll gets today's 200 with a lease", (code, g.get("running"), "lease" in g, "queued" in g), (200, True, True, False))
        check("line: the granted ticket left the line, the others moved up (B's next job first: both are first of their stack now, B's is older)",
              (w.wake("imggen", "stackB", "jobB-0002", b2["ticket"])[1]["position"], w.wake("imggen", "stackD", "jobD-0001", d["ticket"])[1]["position"]), (1, 2))

        # 4. round-robin: A1 A2 B1 is ordered A1, B1, A2
        w = QWorld(G, clock)
        w.ready("imggen")
        w.wake("imggen", "stackX", "jobX-0001")              # holds the slot
        pos = {n: w.wake("imggen", st, j)[1]["position"] for n, st, j in (("A1", "stackA", "jobA-0001"), ("A2", "stackA", "jobA-0002"), ("B1", "stackB", "jobB-0001"))}
        with w.gate.lock:
            order = [(t["stack"], t["job"]) for t in w.gate._q_order()]
        check("line: round-robin between bots, first come first served within a bot (A1, B1, A2)",
              order, [("stackA", "jobA-0001"), ("stackB", "jobB-0001"), ("stackA", "jobA-0002")])

        # 6. exclusive: a video while a picture is in flight is queued, not refused; after the done it is granted and the picture model evicted
        w = QWorld(G, clock)
        w.ready("imggen")
        code, a = w.wake("imggen", "stackA", "jobA-0001")
        code, v = w.wake("vidgen", "stackB", "jobB-0001")
        check("line: exclusive becomes a ticket at position 1, not a 409", (code, v.get("queued"), v.get("position")), (202, True, 1))
        check("line: no docker start for a refused head", w.env.calls("docker start"), ["docker start imggen"])
        clock.t += 1
        smi, info0 = [0], w.gate.gpu.info
        w.gate.gpu.info = lambda: (smi.__setitem__(0, smi[0] + 1), info0())[1]
        ps0 = w.env.st().get("ps", 0)
        check("line: the head refused for room is not tried again before GATE_HEAD_EVAL_S (queued, and no docker ps or nvidia-smi call)",
              (w.wake("vidgen", "stackB", "jobB-0001", v["ticket"])[1].get("queued"), w.env.st().get("ps", 0) - ps0, smi[0]), (True, 0, 0))
        w.gate.done(a["lease"], 1, "jobA-0001")
        code, g = w.wake("vidgen", "stackB", "jobB-0001", v["ticket"])
        check("line: after the done the video is granted (started: 202 with a lease)", (code, "lease" in g, g.get("running")), (202, True, False))
        check("line: the idle picture model was evicted for it", ([x["stop_reason"] for x in w.env.ledger() if x["service"] == "imggen"], w.env.running("vidgen")), (["evicted"], True))
        # vram: an older client's llm call holds memory; its service gives no status, so the line waits, then the done frees it
        w = QWorld(G, clock)
        w.env.mod(free=8000, use={"llm": 5200, "imggen": 6500})
        w.status["llm"] = {"busy": None, "eta_s": None, "avg_s": None}
        code, l = w.wake("llm", "router")                    # in flight, no done
        code, q = w.wake("imggen", "stackB", "jobB-0001")
        check("line: no room (vram) becomes a ticket at position 1", (code, q.get("queued"), q.get("position")), (202, True, 1))
        check("line: refused for room by work with no estimate: the eta holds a fixed 60 s plus the model load", q["eta_s"], 60 + G.COLD_COST["imggen"])
        w.gate.done(l["lease"])
        code, g = w.wake("imggen", "stackB", "jobB-0001", q["ticket"])
        check("line: after that done the head gets the card (llm evicted, imggen started)", (code, w.env.running("llm"), w.env.running("imggen")), (202, False, True))

        # 7. never queued: vr, busy, maintenance, bench
        w = QWorld(G, clock)
        w.ready("imggen")
        w.wake("imggen", "stackX", "jobX-0001")
        w.env.fake_proc(9301, "/usr/bin/vrserver")
        check("line: vr is an immediate 409, no ticket", (w.wake("imggen", "stackB", "jobB-0001"), len(w.gate.queue)), ((409, {"why": "vr"}), 0))
        w.env.drop_proc(9301)
        clock.t += 3
        code, b = w.wake("imggen", "stackB", "jobB-0001")
        open(os.path.join(w.env.state_dir, "busy"), "w").close()
        clock.t += 3
        check("line: a waiting ticket gets busy on its next poll and leaves the line", (w.wake("imggen", "stackB", "jobB-0001", b["ticket"]), len(w.gate.queue)), ((409, {"why": "busy"}), 0))
        os.unlink(os.path.join(w.env.state_dir, "busy"))
        open(os.path.join(w.env.state_dir, "maintenance"), "w").write("{not json")
        check("line: maintenance is an immediate 409 with its fields", w.wake("imggen", "stackB", "jobB-0002"), (409, {"why": "maintenance", "until": None, "owner": "operator"}))
        os.unlink(os.path.join(w.env.state_dir, "maintenance"))
        clock.t += 3
        code, b = w.wake("imggen", "stackB", "jobB-0003")
        check("line: no bench while a ticket waits", w.gate.bench_start("bench", 110), (409, {"why": "busy_jobs"}))
        w.gate.cancel(b["ticket"])
        w.gate.stop_service("imggen", "test")
        code, bb = w.gate.bench_start("bench", 110)
        check("line: during a bench a queued wake is the bench's 409", (w.wake("imggen", "stackB", "jobB-0004"), len(w.gate.queue)), ((409, {"why": "bench"}), 0))
        w.gate.bench_end(bb["bench"])

        # 8. TTL and cancel
        w = QWorld(G, clock)
        w.ready("imggen")
        w.wake("imggen", "stackX", "jobX-0001")
        code, b = w.wake("imggen", "stackB", "jobB-0001")
        code, c = w.wake("imggen", "stackC", "jobC-0001")
        clock.t += 30
        w.wake("imggen", "stackC", "jobC-0001", c["ticket"])
        clock.t += 20                                        # B: 50 s without a poll; C polled 20 s ago
        check("line: a ticket not polled for GATE_TICKET_TTL_S is gone: its poll is 404 unknown_ticket",
              w.wake("imggen", "stackB", "jobB-0001", b["ticket"]), (404, {"why": "unknown_ticket"}))
        check("line: the next ticket became the head", w.wake("imggen", "stackC", "jobC-0001", c["ticket"])[1]["position"], 1)
        check("line: /cancel removes it, a second /cancel is fine too", (w.gate.cancel(c["ticket"]), w.gate.cancel(c["ticket"]), len(w.gate.queue)),
              ((200, {"ok": True}), (200, {"ok": True}), 0))
        check("line: a ticket of another stack is not found", w.wake("imggen", "stackB", "jobB-0009", w.wake("imggen", "stackD", "jobD-0001")[1]["ticket"])[0], 404)

        # 9. a chained job: three wakes with one job id are one job; a poll after a lost grant answer is not queued twice
        w = QWorld(G, clock)
        w.ready("vidgen")
        for _ in range(3):
            code, a = w.wake("vidgen", "stackA", "jobA-0001", units=3)
        la = w.lease("stackA", "vidgen")
        check("line: 3 wakes of one job id are one hold of 3 wakes", (code, len(la.holds), la.holds["jobA-0001"]["wakes"], w.occ("vidgen")), (200, 1, 3, 1))
        check("line: its /done with the job id frees the slot", (w.gate.done(a["lease"], 3, "jobA-0001")[0], w.occ("vidgen"), la.inflight), (200, 0, 0))
        w.wake("vidgen", "stackA", "jobA-0002")
        code, b = w.wake("vidgen", "stackB", "jobB-0001")
        w.gate.done(a["lease"], 1, "jobA-0002")
        code, g = w.wake("vidgen", "stackB", "jobB-0001", b["ticket"])
        code2, g2 = w.wake("vidgen", "stackB", "jobB-0001", b["ticket"])      # the grant answer was lost: the client polls again
        check("line: a poll after a lost grant gets the same lease, not a new ticket", (code, code2, g2.get("lease") == g.get("lease"), len(w.gate.queue)), (200, 200, True, 0))
        check("line: and still one job", w.lease("stackB", "vidgen").holds["jobB-0001"]["wakes"], 2)

        # 10. a killed client: its hold keeps the slot while /status says busy, and frees it about GATE_HOLD_GRACE_S after the service is idle
        w = QWorld(G, clock)
        w.ready("imggen")
        w.wake("imggen", "stackA", "jobA-0001")              # never says done
        w.status["imggen"] = {"busy": True, "eta_s": 20.0, "avg_s": 30.0}
        clock.t += 200
        w.seen()
        code, b = w.wake("imggen", "stackB", "jobB-0001")
        check("line: a silent job whose service says busy still holds the slot", (code, b.get("position")), (202, 1))
        check("line: the eta uses the service's own eta_s (20 s, rounded up to 10)", b["eta_s"], 20)
        w.status["imggen"] = QWorld.IDLE
        w.seen()
        check("line: just after the service went idle the silent job still holds it (the grace counts from the last busy /status, not the last wake)",
              w.wake("imggen", "stackB", "jobB-0001", b["ticket"])[1].get("queued"), True)
        for _ in range(3):
            clock.t += 31
            w.seen()
            last = w.wake("imggen", "stackB", "jobB-0001", b["ticket"])
        check("line: past the grace with the service idle, the slot is free: the head is granted", last[0], 200)
        w = QWorld(G, clock)
        w.ready("imggen")
        w.wake("imggen", "stackX")                           # an older client, no job id, no done yet
        check("line: an older client's job in flight occupies the slot for the line", w.wake("imggen", "stackB", "jobB-0001")[1].get("position"), 1)
        clock.t += 100
        w.seen()
        check("line: and is free once it is past the grace and the service is idle", w.occ("imggen"), 0)

        # 11. caps and the age limit
        w = QWorld(G, clock, GATE_QUEUE_MAX="3", GATE_QUEUE_PER_STACK="2", GATE_TICKET_MAX_S="100", GATE_TICKET_TTL_S="100000")
        w.ready("imggen")
        w.wake("imggen", "stackX", "jobX-0001")
        got = [w.wake("imggen", st, j)[0] for st, j in (("stackA", "jobA-0001"), ("stackA", "jobA-0002"), ("stackA", "jobA-0003"), ("stackB", "jobB-0001"), ("stackC", "jobC-0001"))]
        check("line: queue_full per stack (3rd of A) and in total (C is the 4th)", got, [202, 202, 409, 202, 409])
        check("line: queue_full is a fixed word", w.wake("imggen", "stackC", "jobC-0001"), (409, {"why": "queue_full"}))
        t1 = next(t for t in w.gate.queue if t["job"] == "jobB-0001")["id"]
        clock.t += 101
        check("line: a ticket past GATE_TICKET_MAX_S gets queue_timeout", w.wake("imggen", "stackB", "jobB-0001", t1), (409, {"why": "queue_timeout"}))

        # 12. ETA: in-flight remainder + est x units of the tickets ahead + the model load; ledger seed and job_s
        w = QWorld(G, clock)
        w.ready("imggen")
        w.wake("imggen", "stackX", "jobX-0001")
        w.status["imggen"] = {"busy": True, "eta_s": 25.0, "avg_s": 30.0}
        w.seen()
        _, b1 = w.wake("imggen", "stackB", "jobB-0001", units=3)
        _, c1 = w.wake("imggen", "stackC", "jobC-0001")
        _, v1 = w.wake("vidgen", "stackD", "jobD-0001")
        check("line: eta of the head = the service's own eta_s, rounded up to 10", b1["eta_s"], 30)
        check("line: eta of the second = that + 30 s x 3 units", c1["eta_s"], 120)
        check("line: eta of a video behind them = 25 + 30 x 3 + 30 + its model load (120), rounded up", v1["eta_s"], 270)
        with open(os.path.join(w.env.state_dir, "usage.jsonl"), "a") as f:
            f.write(json.dumps({"service": "vidgen", "job_s": 500, "job_n": 2}) + "\n" + "garbage\n")
        check("line: a new gate takes job_s of the ledger as its estimate", w.new_gate().est_seed.get("vidgen"), 500)
        w = QWorld(G, clock)
        w.ready("imggen")
        code, a = w.wake("imggen", "stackA", "jobA-0001")
        clock.t += 40
        w.gate.done(a["lease"], 1, "jobA-0001")
        w.gate.stop_service("imggen", "test")
        rec = [x for x in w.env.ledger() if x["service"] == "imggen"][-1]
        check("line: the ledger line of the run has job_s and job_n", (rec.get("job_s"), rec.get("job_n")), (40, 1))

        # 13-14. /state in counts only; sleep, task and bench see the line; /off drops a stack's tickets
        w = QWorld(G, clock)
        w.ready("imggen")
        w.wake("imggen", "stackX", "jobX-0001")
        _, q = w.wake("imggen", "stackB", "jobB-0001")
        st = w.gate.state()
        check("line: /state queue counts", (st["queue"]["waiting"], st["queue"]["services"]["imggen"], isinstance(st["queue"]["oldest_s"], int)), (1, 1, True))
        check("line: no stack, ticket or job id in /state or a queued answer",
              any(x in json.dumps(st) + json.dumps(q) for x in ("stackB", "stackX", "jobB", "jobX")), False)
        check("line: the host may not sleep while a ticket waits", (st["sleep_ok"], "queue" in st["sleep_why"]), (False, True))
        check("line: the gate's own task waits too", w.gate.task_busy(), "services")
        check("line: /off of a stack drops its tickets", (w.gate.off("stackB", None)[0], len(w.gate.queue)), (200, 0))
        check("line: an empty line: /state oldest_s null", w.gate.state()["queue"], {"waiting": 0, "services": {"imggen": 0, "vidgen": 0, "vidpost": 0}, "oldest_s": None})
        # a service outside the line ignores "queue": today's path, no hold
        code, l = w.wake("llm", "stackB", "jobB-0002")
        check("line: llm ignores queue (no ticket, no hold)", (code in (200, 202), len(w.gate.queue), w.lease("stackB", "llm").holds), (True, 0, {}))

        # 16. a batch lease holds the picture model: a video is refused at once (the line cannot free it), the batch's next picture goes on
        w = QWorld(G, clock)
        w.ready("imggen")
        bb = lambda job, ticket=None: dict(w.body("imggen", "stackA", job, ticket), mode="batch", batch="batchAAA1", jobs=5)
        code, a1 = w.gate.wake(bb("jobA-0001"))
        w.gate.done(a1["lease"], 1, "jobA-0001")
        check("line: a video while a batch lease holds the picture model: today's 409 exclusive, no ticket",
              (w.wake("vidgen", "stackB", "jobB-0001"), len(w.gate.queue)), ((409, {"why": "exclusive"}), 0))
        code, a2 = w.gate.wake(bb("jobA-0002"))
        check("line: and the batch's next picture is granted at once", (code, "lease" in a2), (200, True))
        # the same when the memory missing is not the gate's (a process outside it)
        w = QWorld(G, clock)
        w.env.mod(free=3000)
        check("line: no room and nothing of the gate's to free (memory used outside it): today's 409 vram, no ticket",
              (w.wake("imggen", "stackB", "jobB-0001"), len(w.gate.queue)), ((409, {"why": "vram"}), 0))

        # 17. a chain segment runs past the grace: one idle /status in the gap between two segments does not free its slot
        w = QWorld(G, clock)
        w.ready("vidgen")
        w.wake("vidgen", "stackA", "jobA-0001", units=2)
        w.status["vidgen"] = {"busy": True, "eta_s": 300.0, "avg_s": 420.0}
        clock.t += 400
        w.seen()
        w.status["vidgen"] = QWorld.IDLE
        w.seen()
        code, b = w.wake("vidgen", "stackB", "jobB-0001")
        check("line: another bot's video in the gap between two segments is queued (the grace counts from the last busy /status)",
              (code, b.get("queued"), w.occ("vidgen")), (202, True, 1))
        code, a = w.wake("vidgen", "stackA", "jobA-0001", units=2)
        check("line: the chain's next segment goes on and the slot stays one job", (code, w.occ("vidgen")), (200, 1))

        # 18. the eviction asked by a wake of the line keeps the strict in-flight test outside QUEUED (a transcode mid-upload says idle)
        w = QWorld(G, clock)
        w.ready("transcoder")
        w.wake("transcoder", "stackA")                        # in flight, no done; its /status says idle meanwhile
        clock.t += 100
        w.seen()
        code, v = w.wake("vidgen", "stackB", "jobB-0001")
        check("line: a queued video does not evict a transcoder with a call in flight", (code, v.get("queued"), w.env.running("transcoder"),
              [x["stop_reason"] for x in w.env.ledger() if x["service"] == "transcoder"]), (202, True, True, []))

        # 19. try (a host that is not the client's last): a slot only when the line is empty, never a ticket
        w = QWorld(G, clock)
        w.ready("imggen")
        tb = lambda stack, job: dict(w.body("imggen", stack, job), **{"try": True})
        code, a = w.gate.wake(tb("stackA", "jobA-0001"))
        check("line: try + an empty line + a free slot: today's 200", (code, "lease" in a), (200, True))
        check("line: try + the slot taken: 409 queue_busy, no ticket", (w.gate.wake(tb("stackB", "jobB-0001")), len(w.gate.queue)),
              ((409, {"why": "queue_busy"}), 0))
        code, c = w.wake("imggen", "stackC", "jobC-0001")
        w.gate.done(a["lease"], 1, "jobA-0001")
        check("line: try with a ticket waiting: 409 queue_busy even with the slot free (it never goes ahead of the line)",
              (w.gate.wake(tb("stackB", "jobB-0001")), len(w.gate.queue)), ((409, {"why": "queue_busy"}), 1))
        w = QWorld(G, clock)
        w.ready("imggen")
        code, a = w.wake("imggen", "stackA", "jobA-0001")
        check("line: try + exclusive: today's 409, no ticket", (w.gate.wake(dict(w.body("vidgen", "stackB", "jobB-0001"), **{"try": True})), len(w.gate.queue)),
              ((409, {"why": "exclusive"}), 0))

        # nit: a resend of the first wake of a job reuses its ticket; /off makes the next poll say queue_off
        w = QWorld(G, clock)
        w.ready("imggen")
        w.wake("imggen", "stackX", "jobX-0001")
        code, b1 = w.wake("imggen", "stackB", "jobB-0001")
        code, b2 = w.wake("imggen", "stackB", "jobB-0001")
        check("line: a resent first wake of the same job gets the same ticket, not a second one", (b1["ticket"] == b2["ticket"], len(w.gate.queue)), (True, 1))
        w.gate.off("stackB", None)
        check("line: after /off of the stack its ticket's poll says queue_off", w.wake("imggen", "stackB", "jobB-0001", b1["ticket"]), (409, {"why": "queue_off"}))
        code, b3 = w.wake("imggen", "stackB", "jobB-0002")
        w.gate.off("stackB", None, keep_queue=True)
        check("line: /off with keep_queue leaves the stack's tickets waiting", (len(w.gate.queue), w.wake("imggen", "stackB", "jobB-0002", b3["ticket"])[0]), (1, 202))

        # nit: a head whose client stopped polling is passed over (it keeps its place) instead of stalling the line until its TTL
        w = QWorld(G, clock)
        w.ready("imggen")
        code, a = w.wake("imggen", "stackA", "jobA-0001")
        code, b = w.wake("imggen", "stackB", "jobB-0001")     # head, then its client dies
        code, c = w.wake("imggen", "stackC", "jobC-0001")
        w.gate.done(a["lease"], 1, "jobA-0001")
        clock.t += 4
        check("line: the second does not overtake a head that still polls", w.wake("imggen", "stackC", "jobC-0001", c["ticket"])[1].get("position"), 2)
        clock.t += 6
        code, g = w.wake("imggen", "stackC", "jobC-0001", c["ticket"])
        check("line: a head not polled for more than 2 x its poll_s is passed over", (code, "lease" in g), (200, True))

        # nit: the job time ends at the service's last busy /status, not at the /done after the client's own work
        w = QWorld(G, clock)
        w.ready("imggen")
        code, a = w.wake("imggen", "stackA", "jobA-0001")
        w.status["imggen"] = {"busy": True, "eta_s": 10.0, "avg_s": None}
        clock.t += 25
        w.seen()
        w.status["imggen"] = QWorld.IDLE
        clock.t += 60                                         # the client converts and sends the picture, then says done
        w.gate.done(a["lease"], 1, "jobA-0001")
        check("line: the measured job time is the last busy read + one tick (35 s), not the 85 s to the /done", round(w.gate.est_ewma["imggen"]), 25 + int(w.cfg.tick_s))
        w.gate.stop_service("imggen", "test")
        w.ready("imggen", "warm2")
        w.status["imggen"] = {"busy": False, "eta_s": None, "avg_s": None, "asleep": True}
        w.seen()
        code, a = w.wake("imggen", "stackA", "jobA-0002")
        check("line: a job granted while the container is up but its model asleep is marked cold", w.lease("stackA", "imggen").holds["jobA-0002"]["cold"], True)
    finally:
        G.time = real_time
        for k, v in keep.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    # 15. validate
    good = {"port": 8660, "stack": "s", "mode": "interactive"}
    check("validate: an old body is unchanged (no queue keys)", "queue" in G.validate("/wake", good), False)
    check("validate: queue with a job, units and ticket", G.validate("/wake", dict(good, queue=True, job="abcdef0123", units=3, ticket="00ff"))["units"], 3)
    check("validate: queue without a job, units 0 or 11, a short job, a bad ticket, a non-bool queue: rejected",
          [G.validate("/wake", dict(good, **kw)) for kw in ({"queue": True}, {"queue": True, "job": "abcdef0123", "units": 0},
                                                          {"queue": True, "job": "abcdef0123", "units": 11}, {"queue": True, "job": "abc"},
                                                          {"queue": True, "job": "abcdef0123", "ticket": "../x"}, {"queue": "yes"})], [None] * 6)
    check("validate: /done with a job; /cancel needs a ticket", (G.validate("/done", {"lease": "L1", "job": "abcdef0123"})["job"], G.validate("/cancel", {}),
                                                                 G.validate("/cancel", {"ticket": "00ff"})), ("abcdef0123", None, {"ticket": "00ff"}))


def inventory_unit():
    """inventory.py's pure parts: Docker times, the llm arguments, the folder listing's limits."""
    spec = importlib.util.spec_from_file_location("inventory_t", os.path.join(HERE, "inventory.py"))
    I = importlib.util.module_from_spec(spec); spec.loader.exec_module(I)
    check("inventory unit: Docker times (Z, an offset, nanoseconds) and its zero time",
          [I.docker_time(x) for x in ("2026-12-01T00:00:00Z", "2026-11-30T21:00:00.123456789-03:00", "0001-01-01T00:00:00Z", "junk", None)],
          [1796083200, 1796083200, None, None, None])
    check("inventory unit: llm arguments: base names only; a path with odd characters, a missing value, bad JSON give nothing",
          [I.llm_files(json.dumps(["-m", "/m/a b.gguf"])), I.llm_files(json.dumps(["-m"])), I.llm_files("not json"),
           I.llm_files(json.dumps(["--model", "/x/y/Q.gguf", "--mmproj", "../../etc/passwd"]))],
          [{}, {}, {}, {"model": "Q.gguf", "mmproj": "passwd"}])
    d = tempfile.mkdtemp(prefix="inv-unit-")
    os.makedirs(os.path.join(d, "m", "sub", "deeper")); os.makedirs(os.path.join(d, "outside"))
    open(os.path.join(d, "outside", "secret.gguf"), "w").write("x")
    os.symlink(os.path.join(d, "outside"), os.path.join(d, "m", "linkdir"))
    for n in ("ok.gguf", "with space.gguf", "sub/two.safetensors", "sub/deeper/three.gguf", "readme.md"):
        open(os.path.join(d, "m", n), "w").write("xx")
    r = I.scan_models([("llm", os.path.realpath(os.path.join(d, "m")))])
    check("inventory unit: two levels, no link to a folder, no odd names, only model files",
          ([m["name"] for m in r["models"]], r["skipped"]), (["ok.gguf", "sub/two.safetensors"], 1))
    I.MAX_FILES = 1
    check("inventory unit: at most MAX_FILES files, the rest counted as skipped",
          (len(I.scan_models([("llm", os.path.realpath(os.path.join(d, "m")))])["models"]), I.scan_models([("llm", os.path.realpath(os.path.join(d, "m")))])["skipped"] >= 2), (1, True))
    roots = I.model_roots(lambda k, dflt="": {"MODELS_DIR": os.path.join(d, "m"), "STT_MODELS_DIR": os.path.join(d, "absent")}.get(k, dflt))
    check("inventory unit: folders from host.env, a missing one left out, defaults relative to MODELS_DIR", [s for s, _ in roots], ["llm"])
    shutil.rmtree(d, ignore_errors=True)


def inventory_states_unit():
    """service_states from the gate's memory: stopped, starting, ready, busy, stopping, evicted (fake state, no docker, no HTTP)."""
    sys.path.insert(0, HERE)
    import gate as G
    d = tempfile.mkdtemp(prefix="gate-inv-")
    g = G.Gate(G.Config({"GATE_TOKEN": TOKEN, "GATE_ENV_FILE": "/nonexistent", "GATE_STATE_DIR": d}))
    now = time.time()
    g.running = {"llm", "imggen", "stt", "tts"}
    g.runs = {"llm": {"start": now - 50, "ready": True}, "imggen": {"start": now - 20, "ready": True}, "stt": {"start": now - 5, "ready": False},
              "tts": {"start": now - 9, "ready": True}}
    g.svc_seen = {"imggen": {"busy": True, "asleep": False, "t": now}, "tts": {"busy": False, "t": now}}
    g.starting = {"vidgen": now}
    g.stopping = {"tts": threading.Event()}
    g.last_stop = {"upscaler": {"reason": "evicted", "t": int(now - 30)}, "transcoder": {"reason": "idle", "t": int(now - 60)}}
    st = g.service_states(now)
    check("inventory states: ready, busy, starting (no /healthz yet), starting (docker), stopping, evicted, stopped",
          [st[n]["state"] for n in ("llm", "imggen", "stt", "vidgen", "tts", "upscaler", "transcoder", "mosher")],
          ["ready", "busy", "starting", "starting", "stopping", "evicted", "stopped", "stopped"])
    check("inventory states: since = the run's start, or the last stop; ComfyUI loaded only while the wrapper is not asleep",
          (st["llm"]["since"], st["upscaler"]["since"], st["upscaler"]["last_stop"]["reason"], st["imggen"]["comfy"], st["llm"]["comfy"]),
          (int(now - 50), int(now - 30), "evicted", True, None))
    g.start_run("llm"); g.end_run("llm", "something odd")
    check("inventory states: an unknown stop reason is kept as 'other'", g.last_stop["llm"]["reason"], "other")
    calls = []
    real = G.run_cmd
    G.run_cmd = lambda argv, timeout=60: (calls.append(argv), (1, ""))[1]
    try:
        g.bench = {"id": "b1", "watts": 200, "t0": now, "stack": "x"}
        g.inventory_refresh(now)
        check("inventory: nothing runs on top of a power bench (no docker, no disk scan; the last read stays)",
              (calls, g.inv["at"], g.inv["models_at"]), ([], None, None))
        g.bench = None
        g.inventory_refresh(now)
        check("inventory: without a bench the loop reads again", bool(calls), True)
    finally:
        G.run_cmd = real
    shutil.rmtree(d, ignore_errors=True)


def inventory_scenario():
    """GET /host/inventory with the view token: the background loop's read of the containers and the model folders, served from memory."""
    env = Env()
    md = os.path.join(env.d, "models")
    for rel, size in (("llm/main.gguf", 300), ("llm/vision-mmproj.gguf", 40), ("llm/notes.txt", 5), ("llm/.hidden.gguf", 9),
                      ("video/vae/v.safetensors", 70), ("stt/hub/models--org--whisper-turbo/blobs/abc", 120)):
        os.makedirs(os.path.dirname(os.path.join(md, rel)), exist_ok=True)
        open(os.path.join(md, rel), "wb").write(b"x" * size)
    envf = os.path.join(env.d, "host.env")
    open(envf, "w").write(f"MODELS_DIR={md}/llm\nVIDGEN_MODELS={md}/video\nVIDPOST_MODELS={md}/video\nSTT_MODELS_DIR={md}/stt\n"
                          f"IMGGEN_CKPT_BASE={md}/absent\nGATE_TOKEN=not-from-here\n")
    ids = ["a" * 64, "b" * 64, "c" * 64]
    llm_args = json.dumps(["--host", "0.0.0.0", "-m", "/m/main.gguf", "--mmproj", "/m/vision-mmproj.gguf", "--alias", "x"])
    env.mod(inv={"ids": ids, "inspect": "\n".join([
        "/llm\tsha256:" + "1" * 64 + "\tllm:cuda\trunning\t2026-12-01T05:34:49.07Z\t0001-01-01T00:00:00Z\t0\tfalse\t" + llm_args,
        "/demogamesdoc\tsha256:" + "2" * 64 + "\tbridgeai-place-steam:latest\tpaused\t2026-12-01T05:00:00Z\t0001-01-01T00:00:00Z\t0\tfalse\t\tdemo",
        "/<b>bad</b>\tsha256:" + "3" * 64 + "\tx\trunning\t\t\t0\tfalse\t"]) + "\n",
        "image": "sha256:" + "1" * 64 + "\t2026-11-19T15:21:41.13-03:00\t[\"llm:cuda\"]\n"
                 "sha256:" + "2" * 64 + "\t2026-11-29T22:19:07Z\t[]\n" "sha256:" + "4" * 64 + "\t2026-11-30T10:00:00Z\t[\"bridgeai-place-steam:latest\"]\n"})
    env.mod_container("llm", "running")
    g = Gate(env, extra={"GATE_HOST_TOKEN": HOST_TOKEN, "GATE_VIEW_TOKEN": VIEW_TOKEN, "GATE_INVENTORY_S": "3600", "GATE_ENV_FILE": envf,
                         "HOST_THERMAL_S": "3600"})
    wait_until(lambda: (g.j("/host/inventory", token=VIEW_TOKEN)[1] or {}).get("at") is not None)
    code, inv = g.j("/host/inventory", token=VIEW_TOKEN)
    check("inventory: the view token reads it, the host token too, the stacks' token not",
          (code, g.req("/host/inventory", token=HOST_TOKEN)[0], g.req("/host/inventory", token=TOKEN)[0]), (200, 200, 401))
    cs = {c["name"]: c for c in inv.get("containers", [])}
    check("inventory: every container with a safe name (a name with markup is left out)", sorted(cs), ["demogamesdoc", "llm"])
    check("inventory: the llm container, its image, build time, the tag still names it, the files it loads (base names only)",
          (cs["llm"]["kind"], cs["llm"]["state"], cs["llm"]["image"], cs["llm"]["created"] is not None, cs["llm"]["current"], cs["llm"]["llm"]),
          ("service", "running", "1" * 12, True, True, {"model": "main.gguf", "mmproj": "vision-mmproj.gguf"}))
    p = cs["demogamesdoc"]
    check("inventory: a place: paused (frozen), its account from its label (never guessed from the name), its type from the tag, a newer build waits (current false)",
          (p["kind"], p["state"], p["place"], p["account"], p["type"], p["current"]), ("place", "paused", "demogames", "demo", "steam", False))
    ms = {m["name"]: m for m in inv.get("models", [])}
    check("inventory: models by name and size only, hidden and non-model files left out, a shared folder lists both services",
          (sorted(ms), ms["main.gguf"]["bytes"], ms["vae/v.safetensors"]["services"], ms["org/whisper-turbo"]["bytes"]),
          (["main.gguf", "org/whisper-turbo", "vae/v.safetensors", "vision-mmproj.gguf"], 300, ["vidgen", "vidpost"], 120))
    check("inventory: the llm model it loads is in VRAM (llm adopted as running), the video model on disk only",
          (ms["main.gguf"]["loaded"], ms["main.gguf"]["llm_pick"], ms["vae/v.safetensors"]["loaded"], inv["services"]["llm"]["state"]),
          (True, True, False, "ready"))
    check("inventory: no folder path in the answer", md in json.dumps(inv), False)
    n = len(env.calls("docker ps -aq"))
    for _ in range(5):
        g.req("/host/inventory", token=VIEW_TOKEN)
    check("inventory: a request never runs docker (served from the loop's memory)", len(env.calls("docker ps -aq")), n)
    check("inventory: no unexpected calls", env.calls("UNEXPECTED"), [])
    g.stop()


def queue_scenario():
    """The shared line over HTTP on a real gate process: a slow docker start of the head never stalls the polls of the others; /cancel and the
    new fields are checked at the door."""
    env = Env()
    g = Gate(env, extra={"STUB_START_DELAY": "2"})
    fk = FakeService(g.ports["imggen"])
    qb = lambda stack, job, ticket=None: dict({"port": g.ports["imggen"], "stack": stack, "mode": "interactive", "queue": True, "job": job},
                                             **({"ticket": ticket} if ticket else {}))
    box = {}
    t = threading.Thread(target=lambda: box.update(a=g.j("/wake", qb("stackA", "jobA-0001"))))
    t.start(); time.sleep(0.5)
    t1 = time.time()
    code, b = g.j("/wake", qb("stackB", "jobB-0001"))
    check("http line: while the head's docker start runs, another wake is queued at once", (code, b.get("position"), time.time() - t1 < 1.0), (202, 2, True))
    t1 = time.time()
    code, b2 = g.j("/wake", qb("stackB", "jobB-0001", b["ticket"]))
    check("http line: and its poll answers within a second", (code, time.time() - t1 < 1.0), (202, True))
    t.join()
    check("http line: the head got today's 202 with a lease", (box["a"][0], "lease" in box["a"][1]), (202, True))
    check("http line: one docker start only", env.calls("docker start"), ["docker start imggen"])
    check("http line: /state shows one job of one slot and one waiting", (g.state()["services"]["imggen"]["jobs"], g.state()["queue"]["waiting"]), (1, 1))
    check("http line: /done with the job frees the slot", (g.j("/done", {"lease": box["a"][1]["lease"], "job": "jobA-0001"})[0], g.state()["services"]["imggen"]["jobs"]), (200, 0))
    code, gb = g.j("/wake", qb("stackB", "jobB-0001", b["ticket"]))
    check("http line: the head's next poll is granted", (code in (200, 202), "lease" in gb), (True, True))
    code, c = g.j("/wake", qb("stackC", "jobC-0001"))
    check("http line: /cancel 200, twice", (g.j("/cancel", {"ticket": c["ticket"]}), g.j("/cancel", {"ticket": c["ticket"]})), ((200, {"ok": True}),) * 2)
    check("http line: bad fields are 400", [g.j("/wake", dict(qb("stackC", "jobC-0001"), **kw))[0] for kw in ({"job": None}, {"units": 11}, {"ticket": "a b"})]
          + [g.j("/cancel", {"ticket": 5})[0], g.j("/done", {"lease": "x", "job": "short"})[0]], [400] * 5)
    check("http line: an old body still gets today's answer on the running service", sorted(g.wake("imggen", stack="stackD")[1]), ["eta_s", "lease", "running"])
    check("http line: no unexpected calls", env.calls("UNEXPECTED"), [])
    fk.srv.shutdown(); g.stop()


if __name__ == "__main__":
    for fn in (port_hold_unit, unlock_drift_unit, view_token_unit, view_token_scenario, inventory_unit, inventory_states_unit, inventory_scenario, ready_s_scenario, queue_unit, queue_scenario, power_profile_unit, host_scenario, need_override_scenario, llm_slots_unit, bench_token_scenario, inflight_chain_unit, bench_restore_read_unit, main_scenario, ext_scenario, ext_uid_scenario, ext_evict_scenario, ext_down_scenario, ext_timeout_unit, beat_idle_scenario, bench_guard_scenario, bench_race_unit, task_unit, bench_scenario, orphan_scenario, sentinel_unit, sentinel_scenario, watch_state_scenario, ttl_scenario, startup_scenarios, ready_scenario, slow_docker_scenario, inflight_scenario,
               busy_stop_scenario, evict_scenario, power_retry_scenario, block_match_scenario, block_container_scenario, socket_scenario, install_scenario,
               run_services_scenario):
        try:
            fn()
        except Exception as e:
            import traceback; traceback.print_exc()
            check(fn.__name__ + " crashed", type(e).__name__, None)
    print("FAILED: " + ", ".join(FAIL) if FAIL else "all gate tests passed")
    sys.exit(1 if FAIL else 0)
