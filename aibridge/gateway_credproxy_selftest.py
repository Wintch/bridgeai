#!/usr/bin/env python3
"""Offline checks of the gateway's side of the credential proxy: the real service port, and port_reach reading the proxy's
502/504 instead of a TCP connect, every caller that branches on "no answer" reading them as that; and ops/gateways_sync.py writing the
bot's copy, the env file and the template.
Run: python3 -I gateway_credproxy_selftest.py"""
import contextlib, glob, http.server, importlib.util, io, json, os, socket, stat, subprocess, sys, tempfile, threading

HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        fails.append(name)


tmp = tempfile.mkdtemp(prefix="credproxy-gw-")
os.environ.setdefault("AIBRIDGE_GATEWAYS", os.path.join(tmp, "none.json"))
for v in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):   # the fakes are reached directly
    os.environ.pop(v, None)
spec = importlib.util.spec_from_file_location("gateway", os.path.join(HERE, "gateway.py"))
gw = importlib.util.module_from_spec(spec); spec.loader.exec_module(gw)

check("service_port: the entry's port when the proxy rewrote the url", gw.service_port({"url": "http://credproxy:8080/s/abc", "port": 8660}) == 8660)
check("service_port: the url's port otherwise; a bad port field is ignored",
      (gw.service_port({"url": "http://172.24.0.9:8660"}), gw.service_port({"url": "http://172.24.0.9:8660", "port": "x"})) == (8660, 8660))

codes = {"/s/up/healthz": 404, "/s/refused/healthz": 502, "/s/dark/healthz": 504, "/s/ok/healthz": 200}
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        c = codes.get(self.path, 404); self.send_response(c); self.send_header("Content-Length", "0"); self.end_headers()
    def log_message(self, *a): pass
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]
real_urlopen = gw.urllib.request.urlopen
def via_fake(url, *a, **k):   # "credproxy" resolves only inside a stack: point it at the fake here
    if isinstance(url, str):
        url = url.replace("http://credproxy:8080", f"http://127.0.0.1:{port}")
    return real_urlopen(url, *a, **k)
gw.urllib.request.urlopen = via_fake
got = {k: gw.port_reach(f"http://credproxy:8080/s/{k}") for k in ("ok", "up", "refused", "dark")}
check("port_reach through the proxy: 502 unknown (refused and 'No route to host' look alike), 504 filtered, any other answer open",
      got == {"ok": "open", "up": "open", "refused": "unknown", "dark": "filtered"}, got)
# gpu_wake must still wake a sleeping host whose gate the proxy answers with 502 (stopping at "gate_down" leaves the host asleep)
calls = []
saved = (gw.port_reach, gw.wake_call, gw.idle_run_now)
gw.port_reach = lambda url, timeout=None: "unknown"
gw.idle_run_now = lambda: False
def fake_wake(url, why, timeout=None):
    calls.append(url); return False
gw.wake_call = fake_wake
gw.gpu_wake({"url": "http://credproxy:8080/s/gate1", "wake_url": "http://wake.example/despertar?maquina=x"}, "x", "image")
check("gpu_wake asks the wake service when the proxied gate answers 502", calls == ["http://wake.example/despertar?maquina=x"], calls)
gw.port_reach, gw.wake_call, gw.idle_run_now = saved
gw.urllib.request.urlopen = real_urlopen
srv.shutdown()

# Through the proxy a service that does not answer comes back as nginx's own 502/504 (text/html). Without the proxy the same call gets no
# answer at all, and callers branch on that (a sleeping host is woken, the periodic "aviso" stays silent, the queue backs off).
PAGE = b"<html><head><title>502 Bad Gateway</title></head><body><center><h1>502 Bad Gateway</h1></center></body></html>"
posted = []
class P(http.server.BaseHTTPRequestHandler):
    def answer(self):
        posted.append(self.path)
        kind = self.path.split("/")[2]
        code, ctype, body = {"down": (502, "text/html", PAGE), "dark": (504, "text/html", PAGE),
                             "says504": (504, "application/json", b'{"why": "timeout"}'),
                             "says502": (502, "application/json", b'{"why": "start_failed"}')}[kind]
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)
    do_GET = do_POST = answer
    def log_message(self, *a): pass
psrv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), P); threading.Thread(target=psrv.serve_forever, daemon=True).start()
pport = psrv.server_address[1]
real_connect = socket.create_connection
socket.create_connection = lambda addr, *a, **k: real_connect(("127.0.0.1", pport) if addr[0] == "credproxy" else addr, *a, **k)

def entry(kind):
    return {"url": f"http://credproxy:8080/s/{kind}", "token": "stacktoken"}

def outcome(fn):
    try:
        return "answer", fn()
    except gw.LgError:
        return "unreachable", None
    except gw.urllib.error.HTTPError as e:
        return "http", e.code
    except gw.urllib.error.URLError as e:
        return "no answer", getattr(e, "code", None)

got = [outcome(lambda k=k: gw.lg_req(entry(k), "GET", "/place/state"))[0] for k in ("down", "dark")]
got += [outcome(lambda: gw.lg_raw(entry("down"), "/place/shot"))[0],
        outcome(lambda: gw.lg_download(entry("down"), "/f", os.path.join(tmp, "dl", "f")))[0]]
check("desktop calls: the proxy's 502/504 are an unreachable host (LgError)", got == ["unreachable"] * 4, got)
got = [gw.gate_call(entry(k), "GET", "/status") for k in ("down", "dark")]
check("gate_call: the proxy's 502/504 are no answer (None)", got == [(None, {}), (None, {})], got)
got = [gw.gate_call(entry("says504"), "GET", "/status"), outcome(lambda: gw.lg_req(entry("says502"), "GET", "/x"))]
check("a 502/504 the service itself sent through the proxy stays its answer",
      got == [(504, {"why": "timeout"}), ("answer", (502, {"why": "start_failed"}))], got)
got = gw.gate_call({"url": f"http://127.0.0.1:{pport}/s/down", "token": "t"}, "GET", "/status")
check("the same page from a url that is not the proxy's stays an HTTP answer", got == (502, {}), got)
got = [outcome(lambda o=o: o.open("http://credproxy:8080/s/down/api", timeout=5).read()) for o in (gw.ZBX_OPENER, gw._mq_opener)]
check("the openers that refuse redirects (Zabbix, machines) read it the same way", got == [("no answer", 502)] * 2, got)
got = {k: gw.port_reach(f"http://credproxy:8080/s/{k}") for k in ("down", "dark", "says502")}
check("port_reach: the same through the real opener", got == {"down": "unknown", "dark": "filtered", "says502": "unknown"}, got)

# the desktop: a sleeping host is woken, and the periodic "aviso" run says nothing
desk = os.path.join(tmp, "desk.json")
json.dump({"escritorios": [dict(entry("down"), name="desk", wake_url="http://wake.example/despertar?maquina=x")]}, open(desk, "w"))
woke = []
saved = (gw.CONF, gw.wake_call)
gw.CONF = desk
def no_wake_service(url, why, timeout=None):
    woke.append(url); return False
gw.wake_call = no_wake_service
for verb, want_wake, silent in (("aviso", 0, True), ("abrir", 1, False)):
    woke.clear(); buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = gw.cmd_escritorio([verb])
    check(f"desktop {verb} on a sleeping host behind the proxy: " + ("silent, tried again next run" if silent else "the wake service is asked"),
          rc == 1 and len(woke) == want_wake and (buf.getvalue() == "") == silent, (rc, woke, buf.getvalue()))
gw.CONF, gw.wake_call = saved
socket.create_connection = real_connect
psrv.shutdown()

# gateways_sync writes the bot's copy without tokens, the env file 0600, the template 0644, and keeps the stack token across runs
work = os.path.join(tmp, "aibridge"); os.makedirs(os.path.join(work, "ops")); os.makedirs(os.path.join(work, "stacks", "t1"))
REAL = "realtoken-" + "q" * 20
json.dump({"hosts": {"g": {"addr": "172.24.0.9", "image": 8660, "image_token": REAL}},
           "stacks": {"t1": {"gpu": ["g"], "credproxy": True}}}, open(os.path.join(work, "ops", "gateways.json"), "w"))
sync = os.path.join(HERE, "ops", "gateways_sync.py")
r0 = subprocess.run([sys.executable, "-I", sync], cwd=work, capture_output=True, text=True)
check("refused while the stack's agent runs as root (no S7 marker): nothing written",
      r0.returncode != 0 and "unprivileged" in r0.stderr and not os.path.exists(os.path.join(work, "stacks", "t1", "credproxy", "credproxy.env"))
      and not os.path.exists(os.path.join(work, "stacks", "t1", "gateways", "gateways.json")), r0.stdout + r0.stderr)
open(os.path.join(work, "stacks", "t1", "nonroot"), "w").close()
r1 = subprocess.run([sys.executable, "-I", sync], cwd=work, capture_output=True, text=True)
gj = open(os.path.join(work, "stacks", "t1", "gateways", "gateways.json")).read()
cpd = os.path.join(work, "stacks", "t1", "credproxy")
mode = lambda p: oct(stat.S_IMODE(os.stat(p).st_mode))
check("sync with credproxy: runs and says so", r1.returncode == 0 and "credproxy:" in r1.stdout, r1.stdout + r1.stderr)
check("the bot's gateways.json holds no real token", REAL not in gj and "credproxy:8080" in gj, gj[:300])
check("the env file is 0600 and has it; the template is 0644 and has not", mode(os.path.join(cpd, "credproxy.env")) == "0o600"
      and REAL in open(os.path.join(cpd, "credproxy.env")).read() and mode(os.path.join(cpd, "templates", "default.conf.template")) == "0o644"
      and REAL not in open(os.path.join(cpd, "templates", "default.conf.template")).read())
tok1 = open(os.path.join(cpd, "stack.token")).read()
subprocess.run([sys.executable, "-I", sync], cwd=work, capture_output=True, text=True)
check("the stack's proxy token survives a second sync (the bot's copy stays valid)", open(os.path.join(cpd, "stack.token")).read() == tok1
      and mode(os.path.join(cpd, "stack.token")) == "0o600")
check("no proxy container yet: the sync says to recreate the stack", "recreate the stack now" in r1.stdout, r1.stdout)
m = json.load(open(os.path.join(work, "ops", "gateways.json")))
del m["stacks"]["t1"]["credproxy"]
json.dump(m, open(os.path.join(work, "ops", "gateways.json"), "w"))
r2 = subprocess.run([sys.executable, "-I", sync], cwd=work, capture_output=True, text=True)
offs = glob.glob(os.path.join(work, "stacks", "t1", "credproxy.off-*"))
check("credproxy turned off: the folder with the real tokens is moved aside, so no recreate adds the proxy again",
      not os.path.exists(os.path.join(cpd, "credproxy.env")) and len(offs) == 1 and "credproxy off" in r2.stdout, r2.stdout + r2.stderr)
spec2 = importlib.util.spec_from_file_location("gsync", os.path.join(HERE, "ops", "gateways_sync.py"))
gs = importlib.util.module_from_spec(spec2); spec2.loader.exec_module(gs)
cwd0 = os.getcwd(); os.chdir(work)
os.makedirs("guests/p", exist_ok=True); open("guests/p/nonroot", "w").close()
a1, a2 = gs.credproxy_compose("guest:p"), gs.credproxy_compose("t1")
os.chdir(cwd0)
check("the proxy is recreated through its compose project (a docker restart keeps the old env): guest and stack argv",
      a1[:4] == ["docker", "compose", "-p", "guest-p"] and "guests/nonroot.override.yml" in a1 and a1[-1] == "guests/credproxy.override.yml"
      and a2[:4] == ["docker", "compose", "-p", "stack-t1"] and "stacks/hardening.override.yml" in a2 and "stacks/nonroot.override.yml" in a2, (a1, a2))
print("\n".join(fails) or "gateway_credproxy_selftest: all ok")
sys.exit(1 if fails else 0)
