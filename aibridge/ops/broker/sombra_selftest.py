#!/usr/bin/env python3
"""Offline test of ops/broker/sombra.py: recording (bounded lines for any payload, hostile JSON never raises, rotation) and the optional TLS
switch ("ca" in the credentials: upgrade right after INFO and say so in CONNECT; no "ca": plain, as before).
Run from anywhere:  python3 -I ops/broker/sombra_selftest.py
"""
import importlib.util, json, os, socket, sys, tempfile, threading
import atexit as _st_atexit, shutil as _st_shutil
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
os.environ["STATE_DIRECTORY"] = tempfile.tempdir
HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("sombra", os.path.join(HERE, "sombra.py"))
sb = importlib.util.module_from_spec(spec); spec.loader.exec_module(sb)
sb.log = lambda m: logs.append(m); logs = []
ok = True
def chk(cond, what):
    global ok; ok &= bool(cond); print(("ok   " if cond else "FAIL ") + what, flush=True)
def lines():
    return [json.loads(l) for l in open(sb.OUT)] if os.path.exists(sb.OUT) else []

sb.record("ev.wake.pve4.telegram", "NATS/1.0\r\nNats-Msg-Id: tg.x.5\r\n\r\n", b'{"bot": "x", "n": 1}')
l = lines()[-1]
chk(l["subject"] == "ev.wake.pve4.telegram" and l["msg_id"] == "tg.x.5" and l["data"] == {"bot": "x", "n": 1}, "a normal event: subject, msg id and payload recorded")
for p in (b'{"a":"\\ud800"}', b"[" * 200000, json.dumps("y" * 900000).encode(), json.dumps(list(range(200000))).encode(), b"\xff\xfe not json"):
    sb.record("ev.x", "", p)
ls = lines()
chk(len(ls) == 6 and all(len(json.dumps(x)) < 1200 for x in ls), f"hostile payloads (lone surrogate, deep nesting, huge string, huge list, bad bytes): recorded, every line bounded ({len(ls)} lines)")
chk(not any("skipped" in m for m in logs), "none of them needed the skip path")
sb.ROTATE_BYTES = 200
for i in range(10):
    sb.record("ev.y", "", b'{"i": %d}' % i)
chk(os.path.exists(sb.OUT + ".1") and not os.path.exists(sb.OUT + ".4"), "rotation: old files kept, at most KEEP of them")

# --- the optional TLS switch, against a fake server that speaks only the handshake (the TLS wrap itself is stubbed: no certificates here)
cfg = os.path.join(tempfile.tempdir, "bus.json")
os.environ["BUS_CONFIG"] = cfg
json.dump({"url": "nats://h.example:4222", "user": "u", "pass": "p", "ca": "/etc/x/ca.crt"}, open(cfg, "w"))
chk(sb.config() == ("h.example", 4222, "u", "p", "/etc/x/ca.crt"), "config() hands on the CA path from the credentials")
json.dump({"url": "nats://h.example:4222", "user": "u", "pass": "p"}, open(cfg, "w"))
chk(sb.config()[4] is None, "config() without a CA: None, so the connection stays plain")

def handshake(ca):
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(1); got = []
    def serve():
        c, _ = srv.accept(); c.sendall(b'INFO {"tls_available":true}\r\n'); data = b""
        while not data.endswith(b"PING\r\n"):
            chunk = c.recv(4096)
            if not chunk: break
            data += chunk
        got.append(data); c.close()
    t = threading.Thread(target=serve, daemon=True); t.start()
    wrapped = []
    class Ctx:
        def wrap_socket(self, sock, server_hostname=None): wrapped.append(server_hostname); return sock
    real = sb.ssl.create_default_context
    sb.ssl.create_default_context = lambda cafile=None: (wrapped.append(("cafile", cafile)), Ctx())[1]
    try:
        sb.session("127.0.0.1", srv.getsockname()[1], "u", "p", ca)
    except ConnectionError:
        pass    # the fake server hangs up after the handshake: that ends the session
    finally:
        sb.ssl.create_default_context = real; t.join(5); srv.close()
    connect = json.loads(got[0].split(b"\r\n")[0][len(b"CONNECT "):])
    return wrapped, connect
w, c = handshake("/etc/x/ca.crt")
chk(w == [("cafile", "/etc/x/ca.crt"), "127.0.0.1"] and c.get("tls_required") is True, "with a CA: the context is built from it, the socket is wrapped for the host, and CONNECT says tls_required")
w, c = handshake(None)
chk(w == [] and "tls_required" not in c, "without a CA: nothing is wrapped and CONNECT does not claim TLS")

print("ALL OK" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
