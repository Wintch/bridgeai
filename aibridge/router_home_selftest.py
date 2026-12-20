#!/usr/bin/env python3
"""Self-test for router.py's /home/<name>/v1 path: a home model reached by name, with the GPU gate's lease around each call.
A fake gate and a fake llama.cpp on 127.0.0.1, the real router Handler on a free port. Stdlib only.
Run: python3 -I router_home_selftest.py
"""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

work = tempfile.mkdtemp()
for var, name in (("GATEWAY_LOG", "log.jsonl"), ("ROUTER_CONSENT_FILE", "consent.json"), ("AIBRIDGE_PREFS", "prefs.json"),
                  ("GATEWAYS_CONFIG", "gateways.json"), ("ROUTER_LAST_MODEL_CALL", "last_model_call"), ("ROUTER_LAST_HUMAN", "last_human")):
    os.environ[var] = os.path.join(work, name)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import router as r  # noqa: E402

fails = []


def check(name, got, want, detail=None):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got {got!r}, want {want!r} " + str(detail or "")[:400]))
    if not ok:
        fails.append(name)


st = {"up": False, "gate": [], "llm": [], "mode": "ok"}


class Gate(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        st["gate"].append((self.path, self.headers.get("Authorization"), body))
        if st["mode"] == "refuse":
            out, code = {"why": "vram"}, 409
        elif self.path == "/wake":
            code = 200 if st["up"] else 202
            st["up"] = True                       # the gate starts the model
            out = {"lease": "L1"}
        else:
            out, code = {"done": 1}, 200
        data = json.dumps(out).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Llm(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, data, ctype="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        st["llm"].append(("GET", self.path, None))
        if not st["up"]:
            return self.send(503, b"{}")
        if self.path == "/health":
            return self.send(200, b'{"status":"ok"}')
        if self.path == "/v1/models":
            return self.send(200, json.dumps({"data": [{"id": "from-llm", "meta": {"n_ctx_train": 131072}}]}).encode())
        self.send(404, b"{}")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        st["llm"].append(("POST", self.path, body))
        if not st["up"]:
            return self.send(503, b'{"error":{"message":"Loading model"}}')
        if body.get("too_long"):
            return self.send(400, json.dumps({"error": {"message": "the request exceeds the available context size"}}).encode())
        if body.get("stream"):
            chunk = {"choices": [{"index": 0, "delta": {"content": "hello"}, "finish_reason": None}]}
            data = b"data: " + json.dumps(chunk).encode() + b"\n\ndata: [DONE]\n\n"
            return self.send(200, data, "text/event-stream")
        self.send(200, json.dumps({"choices": [{"index": 0, "message": {"role": "assistant", "content": "hello"}, "finish_reason": "stop"}],
                                   "timings": {"prompt_n": 12, "prompt_per_second": 400.0, "predicted_per_second": 30.0}}).encode())


servers = [ThreadingHTTPServer(("127.0.0.1", 0), h) for h in (Gate, Llm, r.Handler)]
for s in servers:
    threading.Thread(target=s.serve_forever, daemon=True).start()
gate_url, llm_url, router_url = (f"http://127.0.0.1:{s.server_address[1]}" for s in servers)
json.dump({"stack": "guest", "llm": [{"name": "gpubox", "url": llm_url, "model": "gemma"}],
           "gates": {"gpubox": {"url": gate_url, "token": "tok"}}}, open(os.environ["GATEWAYS_CONFIG"], "w"))


def call(method, path, body=None):
    """(status, parsed JSON or raw text) of one request to the router."""
    req = urllib.request.Request(router_url + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            code, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read()
    try:
        return code, json.loads(raw)
    except ValueError:
        return code, raw.decode()


def settle(n):
    """The lease goes back after the answer is sent: wait (2 s at most) until the gate saw N calls."""
    t0 = r.time.time()
    while len(st["gate"]) < n and r.time.time() - t0 < 2:
        r.time.sleep(0.02)


CHAT = {"model": "gemma", "messages": [{"role": "user", "content": "hello"}], "tools": [{"type": "function", "function": {"name": "terminal"}}]}

check("home_named: the gateways llm host by its name", r.home_named("gpubox"), (llm_url, "gemma"))
check("home_named: an unknown name", r.home_named("other"), (None, None))

# a stopped model: the GET for the model list is answered without waking it
code, d = call("GET", "/home/gpubox/v1/models")
check("GET models on a stopped model: answered here, with the host's model and the home window",
      (code, d["data"][0]["id"], d["data"][0]["context_length"]), (200, "gemma", r.LOCAL_WINDOW), d)
check("GET never asks the gate", st["gate"], [], st["gate"])
code, d = call("GET", "/home/gpubox/props")
check("GET of anything else on a stopped model: 404, nothing woken", (code, st["gate"], st["up"]), (404, [], False))

# the model stopped by the gate: the call wakes it first, then gives the lease back
code, d = call("POST", "/home/gpubox/v1/chat/completions", CHAT)
check("POST on a stopped model: started through the gate, answered", (code, d["choices"][0]["message"]["content"]), (200, "hello"), d)
settle(2)
check("the gate saw /wake (port, stack) then /done for that lease",
      [(c[0], c[2]) for c in st["gate"]],
      [("/wake", {"port": servers[1].server_address[1], "stack": "guest"}), ("/done", {"lease": "L1", "wakes": 1})], st["gate"])
check("a call with tools marks the brain as working (.last_model_call, the early alert's clock)",
      os.path.exists(os.environ["ROUTER_LAST_MODEL_CALL"]), True)
rows = [json.loads(x) for x in open(os.environ["GATEWAY_LOG"])]
home_rows = [x for x in rows if x.get("route") == "home"]
check("the call is logged as route home, ok, with the home model's own timings",
      [(x["host"], x["ok"], x.get("llm"), x.get("pp_tps")) for x in home_rows][-1:], [("gpubox", True, "gpubox", 400.0)], home_rows)
posted = [c for c in st["llm"] if c[0] == "POST"]
check("the body reaches the model as Hermes wrote it, plus the conversation slot",
      posted[-1][1:], ("/v1/chat/completions", dict(CHAT, id_slot=0)))

# an image job made the gate stop the model between two calls of the same turn: the next call starts it again
st.update(up=False, gate=[], llm=[])
code, raw = call("POST", "/home/gpubox/v1/chat/completions", dict(CHAT, stream=True))
check("evicted mid-turn: the next streamed call wakes it again and streams the answer",
      (code, '"hello"' in raw, raw.rstrip().endswith("data: [DONE]")), (200, True, True), raw)
settle(2)
check("evicted mid-turn: one /wake and one /done", [c[0] for c in st["gate"]], ["/wake", "/done"], st["gate"])

# a running model: GETs pass through
code, d = call("GET", "/home/gpubox/v1/models")
check("GET models on a running model: the model's own answer", (code, d["data"][0]["id"]), (200, "from-llm"), d)

# a call without tools (Hermes's own small calls) takes the auxiliary slot
st["llm"].clear()
call("POST", "/home/gpubox/v1/chat/completions", {"model": "gemma", "messages": [{"role": "user", "content": "title"}]})
check("a call without tools goes to the last slot", [c[2].get("id_slot") for c in st["llm"] if c[0] == "POST"], [1], st["llm"])

# a refusal of the model keeps its code and its reason (Hermes compacts on a context error)
code, d = call("POST", "/home/gpubox/v1/chat/completions", dict(CHAT, too_long=True))
check("a 400 of the model keeps its code and message", (code, "exceeds the available context" in d["error"]["message"]), (400, True), d)

# the gate refuses and the model is down: a 503 at once, not a hang
t0 = r.time.time()                                 # the earlier calls' leases are all back first
while sum(c[0] == "/wake" for c in st["gate"]) > sum(c[0] == "/done" for c in st["gate"]) and r.time.time() - t0 < 2:
    r.time.sleep(0.02)
st.update(up=False, gate=[], llm=[], mode="refuse")
r.GATE_BUSY_WAIT_S = 0.2
_sleep = r.time.sleep
r.time.sleep = lambda s: _sleep(min(s, 0.05))
code, d = call("POST", "/home/gpubox/v1/chat/completions", CHAT)
r.time.sleep = _sleep
check("gate refused and the model down: 503 naming the home host", (code, "home model gpubox unavailable" in d["error"]["message"]), (503, True), d)
check("after a refusal nothing is given back (there was no lease)", "/done" in [c[0] for c in st["gate"]], False, st["gate"])
check("after a refusal with the model down, no connection to the model is tried", [c for c in st["llm"] if c[0] == "POST"], [])
r._gate_failed.clear()
st.update(mode="ok")

# the gate host is off (its port does not answer) and the model is down: a 503 at once, no wake, no connection attempt
import socket  # noqa: E402
_dead = socket.socket()
_dead.bind(("127.0.0.1", 0))
dead_port = _dead.getsockname()[1]
_dead.close()
json.dump({"stack": "guest", "llm": [{"name": "gpubox", "url": llm_url, "model": "gemma"}],
           "gates": {"gpubox": {"url": f"http://127.0.0.1:{dead_port}", "token": "tok"}}}, open(os.environ["GATEWAYS_CONFIG"], "w"))
st.update(up=False, gate=[], llm=[])
r._gate_probe.clear()
t0 = r.time.time()
code, d = call("POST", "/home/gpubox/v1/chat/completions", CHAT)
check("gate host off and the model down: 503 within 5 s, the model never called",
      (code, r.time.time() - t0 < 5, [c for c in st["llm"] if c[0] == "POST"]), (503, True, []), d)
r._gate_failed.clear()
r._gate_probe.clear()
json.dump({"stack": "guest", "llm": [{"name": "gpubox", "url": llm_url, "model": "gemma"}],
           "gates": {"gpubox": {"url": gate_url, "token": "tok"}}}, open(os.environ["GATEWAYS_CONFIG"], "w"))

# a 404 on a keep-alive connection: the body is read, so the next request on the same connection is understood
import http.client  # noqa: E402
hc = http.client.HTTPConnection("127.0.0.1", servers[2].server_address[1], timeout=10)
hc.request("POST", "/home/other/v1/chat/completions", json.dumps(CHAT), {"Content-Type": "application/json"})
first = hc.getresponse()
first.read()
hc.request("GET", "/health")
second = hc.getresponse()
check("an unknown home on a keep-alive connection: 404, then the next request on it answers",
      (first.status, second.status, second.read()), (404, 200, b'{"status": "ok"}'))
hc.close()
check("a body that is JSON but not an object: 400", call("POST", "/home/gpubox/v1/chat/completions", [1, 2])[0], 400)

# names and paths that are not a home model
check("POST to an unknown home: 404", call("POST", "/home/other/v1/chat/completions", CHAT)[0], 404)
check("GET of an unknown home: 404", call("GET", "/home/other/v1/models")[0], 404)
check("POST to a home path that is not a chat call: 404", call("POST", "/home/gpubox/v1/embeddings", CHAT)[0], 404)
check("a name with a dot path is not a home: 404", call("POST", "/home/../v1/chat/completions", CHAT)[0], 404)
code, d = call("POST", "/home/gpubox/v1/chat/completions", None)
check("an empty body is still a call (llama.cpp judges it)", code in (200, 400, 503), True, code)

# the router's own paths are unchanged
check("GET /health still answers", call("GET", "/health"), (200, {"status": "ok"}))
check("GET /v1/models is still the router's own list", call("GET", "/v1/models")[1]["data"][0]["id"], "local-first")

# without a gate (a home host the stack reaches directly): the call goes straight on
json.dump({"stack": "guest", "llm": [{"name": "gpubox", "url": llm_url, "model": "gemma"}]}, open(os.environ["GATEWAYS_CONFIG"], "w"))
st.update(up=True, gate=[])
code, d = call("POST", "/home/gpubox/v1/chat/completions", CHAT)
check("a host without a gate: answered, no gate call", (code, st["gate"]), (200, []), d)

for s in servers:
    s.shutdown()
print(("FAIL: " + ", ".join(fails)) if fails else "all ok")
sys.exit(1 if fails else 0)
