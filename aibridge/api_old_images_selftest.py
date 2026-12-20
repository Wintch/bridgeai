#!/usr/bin/env python3
"""patches/api_old_images.py: applied to stand-ins of Hermes's api_server.py and api_server_openai_routes.py (loud failures, no-op on
a second run), then its helpers run on a synthetic web chat of 12 photos: only the last user message keeps its image, the earlier
ones become a line naming their file under the uploads folder, the size that is left fits the cap, the first message's fingerprint
is kept. No Hermes, no network: python3 -I api_old_images_selftest.py
(The same patch was also run against the pinned Hermes's real modules with aiohttp and 12 x 10 MB photos: see the commit message.)"""
import base64, hashlib, importlib.util, json, os, subprocess, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

here = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
fails = []
def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

spec = importlib.util.spec_from_file_location("p", os.path.join(here, "patches", "api_old_images.py"))
P = importlib.util.module_from_spec(spec); spec.loader.exec_module(P)
patch = os.path.join(here, "patches", "api_old_images.py")

SERVER = ("import os, json, hashlib\nfrom contextlib import suppress\n"
          "def _aibridge_max_request_bytes():\n    return int(float(os.environ.get('AIBRIDGE_API_MAX_REQUEST_MB', '32')) * 1_000_000)\n" + P.ANCHOR + "CHAT = 1\n"
          "def _normalize_multimodal_content(c):\n    return list(c) if isinstance(c, list) else c\n"
          "def mw(request, handler):\n" + P.OLD_MW + "                        return 413\n                except ValueError:\n                    return 400\n"
          "class A:\n    def start(self, mws, web):\n        " + P.OLD_APP + "\n")
ROUTES = ("async def h(request):\n" + P.OLD_BODY + "        if True:\n" + P.OLD_FP)
srv, rts = os.path.join(tmp, "api_server.py"), os.path.join(tmp, "routes.py")
open(srv, "w").write(SERVER); open(rts, "w").write(ROUTES)

run = lambda *a: subprocess.run([sys.executable, "-I", patch, *a], capture_output=True, text=True)
r = run(srv, rts)
check("the patch applies to both files", r.returncode == 0 and r.stdout.count("patched:") == 2)
r2 = run(srv, rts)
check("a second run is a no-op", r2.returncode == 0 and r2.stdout.count("already patched") == 2 and open(srv).read().count("def _aibridge_drop_old_images") == 1)
check("both files still compile", subprocess.run([sys.executable, "-m", "py_compile", srv, rts]).returncode == 0)
s, t = open(srv).read(), open(rts).read()
check("the app reads up to the transport cap; the middleware checks the per-route cap", "client_max_size=_AIBRIDGE_TRANSPORT_BYTES" in s and "int(cl) > _cap" in s and "MAX_REQUEST_BYTES:" not in s.split("def mw")[1])
check("the handler drops old images before the size check, and the fingerprint uses the first message as sent",
      t.index("_aibridge_drop_old_images(body)") < t.index("_aibridge_size > MAX_REQUEST_BYTES") < t.index("_request_relay_metadata")
      and "first_user = _aibridge_first_user if _aibridge_first_user is not None else next(" in t)
for name, text in (("no api_max_request patch first", SERVER.replace(P.ANCHOR, "MAX_REQUEST_BYTES = 10_000_000\n")),
                   ("middleware changed", SERVER.replace("int(cl) > MAX_REQUEST_BYTES", "int(cl) >= MAX_REQUEST_BYTES")),
                   ("two app constructors", SERVER + "        " + P.OLD_APP + "\n")):
    bad = os.path.join(tmp, "bad.py"); open(bad, "w").write(text)
    rb = run(bad, os.path.join(tmp, "unused.py"))
    check(f"a changed Hermes fails the build loudly ({name})", rb.returncode != 0 and "patch failed" in (rb.stderr + rb.stdout))
badr = os.path.join(tmp, "badr.py"); open(badr, "w").write(ROUTES.replace("first_user = next(", "first = next("))
s2 = os.path.join(tmp, "s2.py"); open(s2, "w").write(SERVER)
rb = run(s2, badr)
check("a changed handler fails the build loudly", rb.returncode != 0 and "conversation fingerprint" in (rb.stderr + rb.stdout))

# --- the helpers, on a synthetic chat ------------------------------------------------------------------------------------------
up = os.path.join(tmp, "uploads"); os.makedirs(up)
def load(env):
    os.environ.update(env)
    sp = importlib.util.spec_from_file_location("srv", srv); m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m)
    return m
os.environ["AIBRIDGE_API_MAX_REQUEST_MB"] = "4"
m = load({"AIBRIDGE_OWUI_UPLOADS": up})

files = []
for i in range(12):
    data = bytes([i]) * 64 + os.urandom(256) + bytes([i]) * (1_000_000 - 320)
    p = os.path.join(up, f"id{i:02d}_photo{i}.png"); open(p, "wb").write(data); files.append((p, data))
open(os.path.join(up, "same-size-other.png"), "wb").write(os.urandom(1_000_000))     # same size, other bytes: never named
durl = lambda d: "data:image/png;base64," + base64.b64encode(d).decode()

def chat(last_imgs=1, n=12):
    msgs = [{"role": "system", "content": "sys"}]
    for i in range(n - last_imgs):
        msgs += [{"role": "user", "content": [{"type": "text", "text": f"photo {i}"}, {"type": "image_url", "image_url": {"url": durl(files[i][1])}}]},
                 {"role": "assistant", "content": f"seen {i}"}]
    msgs.append({"role": "user", "content": [{"type": "text", "text": "and this?"}] +
                 [{"type": "image_url", "image_url": {"url": durl(files[n - last_imgs + j][1])}} for j in range(last_imgs)]})
    return {"model": "hermes", "messages": msgs}

body = chat()
raw = len(json.dumps(body))
first_as_sent = json.dumps(body["messages"][1]["content"])
dropped, n, first = m._aibridge_drop_old_images(body)
msgs = body["messages"]
check(f"the 12-photo chat ({raw / 1e6:.1f} MB) is above the 4 MB cap before", raw > m.MAX_REQUEST_BYTES)
check("after: under the cap, the message goes through", raw - dropped <= m.MAX_REQUEST_BYTES and abs(len(json.dumps(body)) - (raw - dropped)) < 2000)
check("11 images dropped, the last message's image kept intact", n == 11 and msgs[-1]["content"][1]["image_url"]["url"] == durl(files[11][1]))
ph = [p["text"] for mm in msgs[:-1] if isinstance(mm.get("content"), list) for p in mm["content"] if p.get("type") == "text" and p["text"].startswith("[image")]
check("each placeholder names its own file by content", len(ph) == 11 and all(ph[i].endswith(files[i][0] + "]") for i in range(11)))
check("the texts around the images stay", msgs[1]["content"][0]["text"] == "photo 0" and msgs[2]["content"] == "seen 0")
check("the first message's fingerprint is the one it had as sent", json.dumps(first) == first_as_sent)

body = chat(); dropped2, n2, _ = m._aibridge_drop_old_images(body)
check("the hash cache gives the same answer the second time", n2 == 11 and dropped2 == dropped)

os.rename(files[3][0], os.path.join(tmp, "gone"))
body = chat(); m._aibridge_drop_old_images(body)
check("an image whose file is gone: the plain placeholder", body["messages"][7]["content"][1]["text"] == "[image sent earlier in this chat, not repeated here]")
os.rename(os.path.join(tmp, "gone"), files[3][0])

body = chat(last_imgs=6)
d6, n6, _ = m._aibridge_drop_old_images(body)
check("6 photos in the current message are all kept (and still too big: the 413 is then right)", n6 == 6 and len(json.dumps(body)) > m.MAX_REQUEST_BYTES
      and sum(1 for p in body["messages"][-1]["content"] if p.get("type") == "image_url") == 6)

one = chat(n=1)
check("a chat's first request (one message) changes nothing", m._aibridge_drop_old_images(one) == (0, 0, None))
check("odd bodies change nothing", m._aibridge_drop_old_images({}) == (0, 0, None) and m._aibridge_drop_old_images({"messages": "x"}) == (0, 0, None)
      and m._aibridge_drop_old_images([1]) == (0, 0, None) and m._aibridge_drop_old_images({"messages": [{"role": "assistant", "content": []}]}) == (0, 0, None))
link = {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.org/a.png"}}, {"type": "input_image", "image_url": durl(files[0][1])}]},
                     {"role": "assistant", "content": [{"type": "image_url", "image_url": {"url": durl(files[1][1])}}]}, {"role": "user", "content": "next"}]}
_, nl, fl = m._aibridge_drop_old_images(link)
c0 = link["messages"][0]["content"]
check("an http(s) link stays; a Responses-style input_image string and an assistant's inline image go", nl == 2 and c0[0]["image_url"]["url"].startswith("https://")
      and c0[1]["text"].endswith(files[0][0] + "]") and link["messages"][1]["content"][0]["text"].endswith(files[1][0] + "]") and fl is not None)

class Req:
    def __init__(self, method, path): self.method, self.path = method, path
check("chat completions (also under /p/<profile>/) get the transport cap, every other route the request cap",
      m._aibridge_body_cap(Req("POST", "/v1/chat/completions")) == m._AIBRIDGE_TRANSPORT_BYTES == 256_000_000
      and m._aibridge_body_cap(Req("POST", "/p/work/v1/chat/completions")) == m._AIBRIDGE_TRANSPORT_BYTES
      and m._aibridge_body_cap(Req("POST", "/v1/responses")) == m.MAX_REQUEST_BYTES and m._aibridge_body_cap(Req("GET", "/v1/chat/completions")) == m.MAX_REQUEST_BYTES)
os.environ["AIBRIDGE_API_MAX_TRANSPORT_MB"] = "1"
check("the transport cap is never below the request cap", load({})._AIBRIDGE_TRANSPORT_BYTES >= 4_000_000)
os.environ["AIBRIDGE_API_MAX_TRANSPORT_MB"] = "lots"
check("not a number: 256 MB", load({})._AIBRIDGE_TRANSPORT_BYTES == 256_000_000)

print("\n".join(fails) or "api_old_images_selftest: all ok")
sys.exit(1 if fails else 0)
