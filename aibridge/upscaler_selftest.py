#!/usr/bin/env python3
"""Offline selftest of the token handling of upscaler/server.py: without UPSCALE_TOKEN it still serves and says so at start, with it a
request needs the bearer token. The image and model libraries are stand-ins: no GPU, no model files, only a server on 127.0.0.1."""
import contextlib
import http.client
import http.server
import io
import os
import runpy
import sys
import threading
import types

SERVER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "upscaler", "server.py")
FAILS = []


def check(cond, msg):
    print(("ok " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def stub(name, **attrs):
    mod = sys.modules[name] = types.ModuleType(name)
    mod.__dict__.update(attrs)


class Anything:
    def __init__(self, *a, **k):
        pass


stub("cv2", IMREAD_COLOR=1, imdecode=lambda *a: None)   # no body is a picture: an authorised request ends in 400
stub("numpy", uint8=None, frombuffer=lambda *a: None)
stub("torch", cuda=types.SimpleNamespace(is_available=lambda: False))
for pkg in ("basicsr", "basicsr.archs", "realesrgan.archs"):
    stub(pkg)
stub("basicsr.archs.rrdbnet_arch", RRDBNet=Anything)
stub("realesrgan", RealESRGANer=Anything)
stub("realesrgan.archs.srvgg_arch", SRVGGNetCompact=Anything)


class NoServe:
    """Stands for the service's own server at start: nothing is bound."""
    def __init__(self, *a):
        pass

    def serve_forever(self):
        pass


def start(token):
    """Runs server.py as the container does; -> (its globals, what it wrote to stderr)."""
    os.environ.pop("UPSCALE_MODEL", None)
    os.environ["UPSCALE_TOKEN"] = token
    real, http.server.ThreadingHTTPServer = http.server.ThreadingHTTPServer, NoServe
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            return runpy.run_path(SERVER, run_name="__main__"), err.getvalue()
    finally:
        http.server.ThreadingHTTPServer = real


def post(handler, headers):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
            c.request("POST", "/upscale", body=b"x", headers=headers)
            return c.getresponse().status
    finally:
        srv.shutdown()
        srv.server_close()


mod, err = start("")
check("WARNING" in err and "UPSCALE_TOKEN" in err and "WITHOUT a token" in err, "no token: the start prints a clear warning on stderr")
check(post(mod["Handler"], {}) == 400, "no token: a request is still accepted (it reaches the picture check)")
mod, err = start("selftest-token-not-real")
check("WARNING" not in err and "selftest-token-not-real" not in err, "with a token: no warning, and the token is not printed")
check(post(mod["Handler"], {}) == 401, "with a token: a request without it is refused")
check(post(mod["Handler"], {"Authorization": "Bearer wrong"}) == 401, "with a token: a wrong one is refused")
check(post(mod["Handler"], {"Authorization": "Bearer selftest-token-not-real"}) == 400, "with a token: the right one is accepted")

print("\n" + ("all upscaler checks passed" if not FAILS else f"{len(FAILS)} FAILED"))
sys.exit(1 if FAILS else 0)
