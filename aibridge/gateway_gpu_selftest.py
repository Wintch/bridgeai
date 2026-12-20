#!/usr/bin/env python3
"""Offline checks for the GPU gate side of gateway.py (`gateway gpu`, the wake/done calls around every GPU verb). Run: python3 -I gateway_gpu_selftest.py

A fake gate and fake GPU services stand in for a host (no network beyond 127.0.0.1, no docker, no GPU). Covers: wake 200 then the job and
/done; wake 202 then the wait for /healthz (and giving up at the ready budget); every 409 reason -> its fixed sentence and exit 5 (host text is
never shown); a gate that does not answer -> the old behaviour (used if up, "off" if not, exit 3); a stopped gated host woken instead of
reporting "off" and the next host tried after a refusal; a small clip never wakes a stopped GPU for the local CPU's job; batch start / count /
automatic close / end (a failed release keeps the lease for a retry); `gpu off` (all services, or one kind); `gpu status` without tokens; stt and tts waking
the gate before Groq / Edge; a 200 for a service still loading; a slow /wake; a dead gate asked once; the eta cap; 401 / 403 notes and gate_error; the exclusive retry
after this stack's own idle lease; SIGTERM and gate_finish never changing the exit code."""
import contextlib, importlib.util, io, json, os, socket, sys, tempfile, threading, time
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
    return srv, srv.server_address[1]


def fake_service():
    """A GPU service: /healthz and /health answer 200 only while st["up"]; every job POST answers a small fixed body."""
    st = {"up": True, "posts": [], "status": None}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def reply(self, code, data, **hdr):
            self.send_response(code); self.send_header("Content-Length", str(len(data)))
            for k, v in hdr.items():
                self.send_header(k.replace("_", "-"), v)
            self.end_headers(); self.wfile.write(data)

        def do_GET(self):
            if self.path == "/status" and st["status"] is not None and st["up"]:
                return self.reply(200, json.dumps(st["status"]).encode())
            self.reply(200 if st["up"] and self.path in ("/healthz", "/health") else 503, b"ok")

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            st["posts"].append(self.path.split("?")[0])
            p = self.path.split("?")[0]
            if p == "/image":
                self.reply(200, PNG, X_Image_Seconds="1.0", X_Image_Seed="7", X_Image_Size="1024x1024")
            elif p == "/upscale":
                self.reply(200, b"UPSCALED")
            elif p == "/transcribe":
                self.reply(200, json.dumps({"text": "hola", "device": "cuda", "language": "es", "audio_seconds": 1.0}).encode())
            elif p == "/v1/audio/speech":
                self.reply(200, b"AUDIO", X_Voice="default")
            else:
                self.reply(404, b"no")

    srv, port = serve(H)
    return st, port


def fake_gate():
    """A gate: records every call; /wake answers what st["wake"][port] says (default 200 with lease L<port>; a list is a script, one answer per wake)."""
    st = {"calls": [], "wake": {}, "on_wake": None, "on_off": None, "release": 200, "stopped": ["imggen"], "state": {}}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def reply(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

        def do_GET(self):
            if self.path == "/healthz":
                return self.reply(200, {})
            st["calls"].append(("GET", self.path, self.headers.get("Authorization"), None))
            self.reply(200 if self.path == "/state" else 404, st["state"])

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
            st["calls"].append(("POST", self.path, self.headers.get("Authorization"), body))
            if self.path == "/wake":
                if st["on_wake"]:
                    st["on_wake"](body)
                ans = st["wake"].get(body["port"], (200, {"lease": f"L{body['port']}", "running": True, "eta_s": 0}))
                if isinstance(ans, list):                    # a script of answers, one per /wake; the last one repeats
                    ans = ans.pop(0) if len(ans) > 1 else ans[0]
                if ans is None:                              # no answer at all: the connection is closed (a gate restarting)
                    self.close_connection = True
                    return
                code, obj = ans
                return self.reply(code, obj)
            if self.path == "/off" and st["on_off"]:
                st["on_off"](body)
            if self.path == "/release":
                r = st["release"]
                return self.reply(*r) if isinstance(r, tuple) else self.reply(r, {})
            self.reply(200, {"stopped": st["stopped"]} if self.path == "/off" else {})

    srv, port = serve(H)
    return st, port


def posts(gate, path):
    return [c[3] for c in gate["calls"] if c[0] == "POST" and c[1] == path]


def plain(bodies):
    """The bodies without the shared line's job id (a picture, a video and enhance send one; its own checks are in section 24)."""
    return [{k: v for k, v in b.items() if k != "job"} for b in bodies]


cfgp, logp, batchp = os.path.join(tmp, "gateways.json"), os.path.join(tmp, "log.jsonl"), os.path.join(tmp, "batch.json")
os.environ.update(GATEWAYS_CONFIG=cfgp, GATEWAY_LOG=logp, GATEWAY_GPU_BATCH=batchp, GATEWAY_GATE_POLL="0.05", GATEWAY_GATE_TIMEOUT="3")
spec = importlib.util.spec_from_file_location("gw", os.path.join(HERE, "gateway.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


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


svc, sport = fake_service()
gate, gport = fake_gate()
url = f"http://127.0.0.1:{sport}"
G = {"url": f"http://127.0.0.1:{gport}", "token": GT}
IMG = os.path.join(tmp, "o.png")


def image(out=IMG):
    return run(["image", "--", "a red square", out])


# 1. wake 200: the job runs, the gate got the wake with the stack name, then /done
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
code, out, _ = image()
check("200: the image is made", (code, os.path.exists(IMG)), (0, True))
check("200: wake body has the port, the stack, interactive mode (and the shared line's fields)", plain(posts(gate, "/wake")),
      [{"port": sport, "stack": "stk", "mode": "interactive", "batch": None, "jobs": None, "queue": True, "units": 1}])
check("200: /done for the lease after the job, with the job id of its wake", (plain(posts(gate, "/done")), posts(gate, "/done")[0]["job"] == posts(gate, "/wake")[0]["job"]),
      ([{"lease": f"L{sport}"}], True))
check("every gate call carries the Bearer token", {c[2] for c in gate["calls"]}, {f"Bearer {GT}"})
check("a host with no stack name in the config sends 'stack'", (setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}}), image()[0], posts(gate, "/wake")[-1]["stack"])[1:], (0, "stack"))
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})

# 2. wake 202: the job waits for /healthz, which turns on a moment later
gate["calls"].clear()
svc["up"] = False
gate["wake"][sport] = (202, {"lease": "Lslow", "running": False, "eta_s": 5})
gate["on_wake"] = lambda b: threading.Timer(0.3, lambda: svc.update(up=True)).start()
t = time.time()
code, out, err = image()
check("202: waited for the service then made the image", (code, svc["posts"][-1], 0.25 < time.time() - t < 4), (0, "/image", True))
check("202: /done sent for that lease", plain(posts(gate, "/done")), [{"lease": "Lslow"}])
check("202: the wait is announced on stderr only", ("starting" in err, "starting" in out), (True, False))

# 3. wake 202 but the service never answers within the ready budget: treated as off
gate["calls"].clear()
svc["up"] = False
gate["wake"][sport] = (202, {"lease": "Lnever", "running": False, "eta_s": 0.2})
gate["on_wake"] = None
code, out, _ = image()
check("202 that never turns up: off, exit 3, fixed sentence", (code, out.startswith("GPU: off.")), (3, True))
check("202 that never turns up: /done is still sent", plain(posts(gate, "/done")), [{"lease": "Lnever"}])

# 4. every refusal reason has its fixed sentence and exit 5; host text is never shown
svc["up"] = True
for why, want in (("vr", "in use right now (VR, a game or video editing)"), ("busy", "operator marked the GPU machine busy"),
                  ("vram", "The card has no room for this job right now"), ("exclusive", "still making a video or a picture"),
                  ("<script>alert(1)</script>", "The card has no room for this job right now")):
    gate["calls"].clear()
    gate["wake"][sport] = (409, {"why": why, "detail": "SECRET-HOST-TEXT"})
    code, out, _ = image()
    check(f"409 {why[:10]}: exit 5 with the fixed sentence, nothing from the host", (code, want in out, "SECRET" in out, "<script>" in out), (5, True, False, False))
check("409: no lease, so no /done", posts(gate, "/done"), [])
check("409: the metadata line names the reason", [l.get("gate_refused") for l in logs() if l.get("error") == "gate_vr"], ["vr"])
gate["wake"][sport] = (409, {"why": "vr"})
up_path = os.path.join(tmp, "up.png")
fake_in = os.path.join(tmp, "in.png"); open(fake_in, "wb").write(PNG)
setconf({"upscale": [{"name": "box", "url": url}], "gates": {"box": G}})
code, out, _ = run(["upscale", fake_in, up_path])
check("409 on upscale: exit 5, sentence, nothing written", (code, "in use right now" in out, os.path.exists(up_path)), (5, True, False))
setconf({"video": [{"name": "box", "url": url}], "gates": {"box": G}})
gate["wake"][sport] = (409, {"why": "busy"})
code, out, _ = run(["makevideo", "--secs", "2", "--", "a slow tide", os.path.join(tmp, "v.mp4")])
check("409 on makevideo: exit 5 and the busy sentence, no video queue wait", (code, "operator marked" in out, "/video" in svc["posts"]), (5, True, False))
setconf({"mosh": [{"name": "box", "url": url}], "gates": {"box": G}})
mot = os.path.join(tmp, "motion.mp4"); open(mot, "wb").write(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 64)
code, out, _ = run(["mosh", mot, os.path.join(tmp, "mo.mp4")])
check("409 on mosh: exit 5", (code, "operator marked" in out), (5, True))
setconf({"vidpost": [{"name": "box", "url": url}], "gates": {"box": G}})
code, out, _ = run(["enhance", mot, os.path.join(tmp, "en.mp4")])
check("409 on enhance: exit 5", (code, "operator marked" in out), (5, True))

# 5. gate down: the host is used if it answers, "off" (exit 3) if not: the old behaviour
dead = {"url": "http://127.0.0.1:1", "token": GT}
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": dead}})
svc["up"] = True
check("gate down, service up: the job still runs", image()[0], 0)
svc["up"] = False
code, out, _ = image()
check("gate down, service down: off, exit 3", (code, out.startswith("GPU: off.")), (3, True))
svc["up"] = True

# 6. several hosts: a refusal moves on to the next host (an ungated one), a stopped gated host is woken before "off"
other, oport = fake_service()
gate["calls"].clear()
gate["wake"][sport] = (409, {"why": "vr"})
setconf({"image": [{"name": "box", "url": url}, {"name": "plain", "url": f"http://127.0.0.1:{oport}"}], "gates": {"box": G}})
n = len(other["posts"])
code, out, _ = image()
check("refused host skipped, the ungated one makes the picture", (code, len(other["posts"]) - n, len(posts(gate, "/done"))), (0, 1, 0))
svc["up"] = False
gate["wake"][sport] = (202, {"lease": "Lw", "running": False, "eta_s": 5})
gate["on_wake"] = lambda b: svc.update(up=True)
other["up"] = False
setconf({"image": [{"name": "plain", "url": f"http://127.0.0.1:{oport}"}, {"name": "box", "url": url}], "gates": {"box": G}})
code, out, _ = image()
check("nothing up: the stopped gated host is woken instead of reporting off", (code, svc["posts"][-1]), (0, "/image"))
gate["on_wake"] = None
gate["wake"].clear()
other["up"] = True

# 7. a small clip is not worth waking a stopped GPU: the local CPU does it (stubbed), the gate is not asked
m.vprobe = lambda p: None
ran = []


def fake_run(args, **kw):
    ran.append(args[0])
    open(args[-1], "wb").write(b"x")
    return m.subprocess.CompletedProcess(args, 0)
real_run = m.subprocess.run
m.subprocess.run = fake_run
svc["up"] = False
gate["calls"].clear()
setconf({"transcode": [{"name": "box", "url": url}], "gates": {"box": G}})
clip = os.path.join(tmp, "clip.mp4"); open(clip, "wb").write(b"\x00" * 2048)
code, out, _ = run(["transcode", clip, os.path.join(tmp, "clip2.mp4")])
check("small clip, stopped gated host: done on this container, no wake", (code, ran[:1], posts(gate, "/wake")), (0, ["ffmpeg"], []))
m.LOCAL_MAX_S = 0
ran.clear()
gate["wake"][sport] = (409, {"why": "vr"})
code, out, _ = run(["transcode", clip, os.path.join(tmp, "clip3.mp4")])
check("no local fallback and the gate refused: exit 5 with the sentence, nothing run here", (code, "in use right now" in out, ran), (5, True, []))
m.LOCAL_MAX_S = 900
m.subprocess.run = real_run
gate["wake"].clear()
svc["up"] = True

# 8. batch: start, count, automatic close at the last job, end, refusals
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
gate["calls"].clear()
code, out, _ = run(["gpu", "batch", "start", "--jobs", "2", "--name", "night run"])
b = json.load(open(batchp))
check("batch start --jobs 2: file written", (code, b["jobs"], b["done"], b["name"], len(b["id"])), (0, 2, 0, "night run", 8))
check("a second batch start is refused", run(["gpu", "batch", "start", "--until-end"])[0], 2)
image()
w = posts(gate, "/wake")[-1]
check("job 1 wakes in batch mode with the batch id and jobs", (w["mode"], w["batch"], w["jobs"]), ("batch", b["id"], 2))
b = json.load(open(batchp))
check("job 1 counted, lease kept in the file, no release yet", (b["done"], b["leases"], posts(gate, "/release")), (1, {"box": f"L{sport}"}, []))
image()
check("job 2 closes the batch: release close=true and the file is gone", (posts(gate, "/release"), os.path.exists(batchp)), ([{"lease": f"L{sport}", "close": True}], False))
check("after the batch a wake is interactive again", (image()[0], posts(gate, "/wake")[-1]["mode"]), (0, "interactive"))
gate["calls"].clear()
run(["gpu", "batch", "start", "--until-end"])
b = json.load(open(batchp))
image(); image(); image()
check("--until-end: jobs null, three jobs counted, nothing released", (b["jobs"], json.load(open(batchp))["done"], posts(gate, "/release")), (None, 3, []))
code, out, _ = run(["gpu", "batch", "end"])
check("batch end: release close=true on the gate, file deleted", (code, posts(gate, "/release"), os.path.exists(batchp), "3 job" in out), (0, [{"lease": f"L{sport}", "close": True}], False, True))
check("batch end with none open is harmless", (run(["gpu", "batch", "end"])[0], "no batch" in run(["gpu", "batch", "end"])[1]), (0, True))
for argv in (["start"], ["start", "--jobs", "0"], ["start", "--jobs", "x"], ["start", "--jobs", "2", "--until-end"], ["start", "--jobs", "2", "--name", "bad;name"], ["bogus"]):
    check(f"batch {' '.join(argv)}: refused (exit 2), no file", (run(["gpu", "batch"] + argv)[0], os.path.exists(batchp)), (2, False))
open(batchp, "w").write(json.dumps({"id": "abcdef01", "name": None, "jobs": 5, "done": 0, "started": time.time() - 7 * 3600, "leases": {}}))
gate["calls"].clear()
image()
check("a batch file older than 6 h is ignored: the wake is interactive", posts(gate, "/wake")[-1]["mode"], "interactive")
check("...and batch start replaces it", (run(["gpu", "batch", "start", "--jobs", "1"])[0], json.load(open(batchp))["id"] != "abcdef01"), (0, True))
run(["gpu", "batch", "end"])
setconf({"image": [{"name": "box", "url": url}]})
check("batch start without any gate changes nothing", (run(["gpu", "batch", "start", "--until-end"])[0], os.path.exists(batchp)), (0, False))
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})

# 9. gpu off: the whole stack, or one kind
gate["calls"].clear()
code, out, _ = run(["gpu", "off"])
check("gpu off: POST /off for this stack, every service", (code, posts(gate, "/off"), "stopped imggen on box" in out), (0, [{"stack": "stk", "port": None}], True))
gate["calls"].clear()
code, out, _ = run(["gpu", "off", "image"])
check("gpu off image: only the port of the image entry", (code, posts(gate, "/off")), (0, [{"stack": "stk", "port": sport}]))
gate["calls"].clear()
check("gpu off with a kind this host does not have: no call", (run(["gpu", "off", "stt"])[0] in (0, 3), posts(gate, "/off")), (True, []))
check("gpu off with an unknown kind is refused", run(["gpu", "off", "toaster"])[0], 2)
gate["stopped"] = ["vidgen; rm -rf /", "tts-hq"]
out = run(["gpu", "off"])[1]
check("gpu off prints only service names that look like names", ("tts-hq" in out, "rm -rf" in out), (True, False))
gate["stopped"] = []
check("gpu off with nothing held says so", "nothing of this stack was holding" in run(["gpu", "off"])[1], True)
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": dead}})
check("gpu off with the gate unreachable: exit 3", run(["gpu", "off"])[0], 3)
setconf({"image": [{"name": "box", "url": url}]})
check("gpu off with no gate configured: exit 0, says so", (run(["gpu", "off"])[0], "no GPU gate" in run(["gpu", "off"])[1]), (0, True))

# 10. gpu status: no tokens, only fixed words and numbers
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G, "gone": dead}, "stack": "stk"})
gate["state"] = {"gpu": {"name": "SECRET GPU", "limit_w": 130, "default_w": 200, "min_w": 100, "max_w": 200, "free_mb": 4000}, "blocked": "vr",
                 "services": {"imggen": {"port": sport, "running": True, "leases": 2, "mode": "batch", "idle_left_s": 12},
                              "llm": {"port": 2, "running": True, "leases": ["x"], "mode": "interactive", "idle_left_s": 5},
                              "vidgen": {"port": 1, "running": False}, "bad name!": {"running": True}}}
run(["gpu", "batch", "start", "--jobs", "4", "--name", "x"])
code, out, _ = run(["gpu", "status"])
check("status: blocked state, power, running service, no tokens, no host text", (code, "(VR, a game or video editing)" in out, "130 W" in out, "imggen: running, batch, 2 lease" in out,
      GT in out, "SECRET" in out, "vidgen" in out, "bad name" in out), (0, True, True, True, False, False, False, False))
check("status: the lease count is read as an integer (the gate's shape) or as a list", ("imggen: running, batch, 2 lease" in out, "llm: running, interactive, 1 lease(s), stops after 5 s idle" in out), (True, True))
check("status: an unreachable gate is said, and the open batch is shown", ("GPU machine gone: does not answer" in out, "0 of 4 jobs done" in out), (True, True))
check("status: a healthy gate (no selfcheck fields) prints no warning or note", ("warning:" in out, "note:" in out), (False, False))
gate["state"]["selfcheck"] = {"verdict": "degraded", "reasons": ["ratio_low"], "age_s": 60, "driver": "595.71.05", "extra_cost_pct": 35}
gate["state"]["driver_watch"] = {"updates": "same_branch", "newest": "595.80.01", "kernel_pending": False, "dkms_gap": True, "boot_low": False}
code, out, _ = run(["gpu", "status"])
check("status: a degraded card is said with the extra time and energy; the driver update and the maintenance (operator work items) are NOT relayed to the person",
      ("warning: this GPU machine is slower than it should be" in out, "about 35% longer and cost more energy" in out, "newer GPU driver" in out,
       "maintenance" in out, "nothing for you to do" in out), (True, True, False, False, True))
gate["state"]["selfcheck"] = {"verdict": "ok", "reasons": []}
gate["state"]["driver_watch"] = {"updates": "newer_branch", "newest": "600.12.01", "kernel_pending": True, "dkms_gap": True, "boot_low": True, "unlock_mismatch": True}
code, out, _ = run(["gpu", "status"])
check("status: with an ok card, a pending driver, DKMS gap, /boot and mismatch print nothing at all", ("warning:" in out, "note:" in out, "driver" in out.lower().replace("driver_watch", ""), "maintenance" in out), (False, False, False, False))
gate["state"]["selfcheck"] = {"verdict": "degraded", "reasons": ["ratio_low"], "age_s": 60, "driver": "595.71.05", "extra_cost_pct": 35}
gate["state"]["selfcheck"] = {"verdict": "degraded", "extra_cost_pct": "<script>", "reasons": ["/etc/passwd"], "driver": "x" * 500}
gate["state"]["driver_watch"] = {"updates": "evil text", "dkms_gap": "yes"}
code, out, _ = run(["gpu", "status"])
check("status: degraded without a usable number says only 'longer'; host text never printed; unknown update words ignored",
      ("slower than it should be" in out, "Image and video jobs take longer and cost" in out, "script" in out, "passwd" in out, "xxxx" in out, "newer GPU driver" in out, "maintenance" in out),
      (True, True, False, False, False, False, False))
gate["state"]["selfcheck"] = {"verdict": "ok", "extra_cost_pct": 35}
gate["state"]["driver_watch"] = {"updates": "none"}
check("status: an ok card prints nothing extra", ("warning:" in run(["gpu", "status"])[1], "note:" in run(["gpu", "status"])[1]), (False, False))
run(["gpu", "batch", "end"])
check("`gateway status` lists the gate", "gate      box" in run(["status"])[1], True)
check("gpu with a bad subcommand: usage, exit 2", (run(["gpu", "x"])[0], "usage: gateway gpu" in run(["gpu", "x"])[1]), (2, True))

# 11. voice: the gate is asked for a stopped stt/tts host BEFORE Groq / Edge
audio = os.path.join(tmp, "a.ogg"); open(audio, "wb").write(b"OggS" + b"\x00" * 64)
groq_calls = []
m.groq_key = lambda: "gsk-test"
m.groq_stt = lambda path, key, *a: groq_calls.append(path) or {"text": "cloud", "language": "es", "wall": 0.1, "audio_seconds": 1, "device": "cloud"}
svc["up"] = False
gate["calls"].clear()
gate["wake"][sport] = (202, {"lease": "Lstt", "running": False, "eta_s": 5})
gate["on_wake"] = lambda b: svc.update(up=True)
setconf({"stt": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
code, out, _ = run(["transcribe", audio, "es", "--voice"])
check("transcribe --voice: a stopped GPU host is woken and used, Groq is not called", (code, out.strip(), groq_calls, svc["posts"][-1]), (0, "hola", [], "/transcribe"))
check("transcribe --voice: /done after the job", posts(gate, "/done"), [{"lease": "Lstt"}])
svc["up"] = False
gate["on_wake"] = None
gate["wake"][sport] = (202, {"lease": "Lslow", "running": False, "eta_s": 40})
m.GATE_VOICE_BUDGET = 0.3
t = time.time()
code, out, _ = run(["transcribe", audio, "es", "--voice"])
check("transcribe --voice: a host that does not come up within the voice budget goes to Groq", (code, out.strip(), len(groq_calls), time.time() - t < 5), (0, "cloud", 1, True))
gate["wake"][sport] = (409, {"why": "vr"})
groq_calls.clear()
code, out, _ = run(["transcribe", audio, "es", "--voice"])
check("transcribe --voice: a refusal goes to Groq (VR keeps the GPU)", (code, groq_calls != []), (0, True))
m.GATE_VOICE_BUDGET = 20
svc["up"] = False
gate["calls"].clear()
gate["wake"][sport] = (202, {"lease": "Ltts", "running": False, "eta_s": 5})
gate["on_wake"] = lambda b: svc.update(up=True)
setconf({"tts": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
txt = os.path.join(tmp, "t.txt"); open(txt, "w").write("hola mundo")
code, out, _ = run(["speak", txt, os.path.join(tmp, "s.mp3")])
check("speak: a stopped GPU voice host is woken and used", (code, svc["posts"][-1], open(os.path.join(tmp, "s.mp3"), "rb").read()), (0, "/v1/audio/speech", b"AUDIO"))
svc["up"] = False
gate["on_wake"] = None
gate["wake"][sport] = (409, {"why": "busy"})
gate["calls"].clear()
real_which = m.shutil.which
m.shutil.which = lambda x: None
code, out, err = run(["speak", txt, os.path.join(tmp, "s2.mp3")])
m.shutil.which = real_which
check("speak: the gate was asked first; refused, it goes on to Edge (none installed here: exit 3)", (len(posts(gate, "/wake")), code, "no edge-tts" in err), (1, 3, True))

# 12. llm (llama.cpp answers /health): the wait uses that path
svc["up"] = False
gate["wake"][sport] = (202, {"lease": "Lllm", "running": False, "eta_s": 5})
gate["on_wake"] = lambda b: threading.Timer(0.2, lambda: svc.update(up=True)).start()
h = {"name": "box", "url": url, "model": "m"}
check("gate_ready for llm waits on /health", (m.gate_ready(h, "llm"), h["_up"]), (True, True))
gate["on_wake"] = None
m.GATE["leases"].clear()            # the direct call above is not a command: nothing to tell the gate

# 12b. a chained video wakes the gate once per segment: the one /done at the end covers every wake (J1: the in-flight count came back
# to zero only after 30 minutes, and kept the video model leased)
gate["calls"].clear()
svc["up"] = True
gate["wake"][sport] = (200, {"lease": "Lchain", "running": True, "eta_s": 0})
hh = {"name": "box", "url": url, "model": "m"}
for _ in range(3):
    hh.pop("_up", None)
    m.gate_ready(hh, "image")
check("chain: three wakes of one lease, one entry kept with the count", [(x["lease"], x["wakes"]) for x in m.GATE["leases"]], [("Lchain", 3)])
m.gate_finish()
check("chain: one /done says how many wakes it covers", plain(posts(gate, "/done")), [{"lease": "Lchain", "wakes": 3}])
check("chain: the three wakes and the /done carry one job id", len({b["job"] for b in posts(gate, "/wake") + posts(gate, "/done")}), 1)
gate["calls"].clear()
m.gate_ready(dict(hh), "image")
m.gate_finish()
check("one wake: the plain /done, as before", plain(posts(gate, "/done")), [{"lease": "Lchain"}])
gate["wake"].pop(sport, None)

# 13. garbage from a gate is never trusted
svc["up"] = True
gate["calls"].clear()
gate["wake"][sport] = (200, {"lease": {"x": 1}, "running": True, "eta_s": "soon"})
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}})
check("a wake answer with a bad lease still lets the job run, and no /done is sent for it", (image()[0], posts(gate, "/done")), (0, []))
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": {"url": G["url"]}}})
gate["calls"].clear()
check("a gate entry without a token is not used", (image()[0], gate["calls"]), (0, []))

# 14. a 200 only means "started": a service that is not healthy yet is waited for, like after a 202
svc["up"] = False
gate["calls"].clear()
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
gate["wake"][sport] = (200, {"lease": "Lrun", "running": True, "eta_s": 0})
gate["on_wake"] = None
threading.Timer(0.4, lambda: svc.update(up=True)).start()
code, out, err = image()
check("200 on a service still loading: waits for /healthz, then the job runs", (code, svc["posts"][-1], "starting" in err), (0, "/image", True))
svc["up"] = False
setconf({"stt": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
groq_calls.clear()
threading.Timer(0.4, lambda: svc.update(up=True)).start()
code, out, _ = run(["transcribe", audio, "es", "--voice"])
check("200 on a loading stt host (voice, no ranking): waited for, Groq not called", (code, out.strip(), groq_calls), (0, "hola", []))
svc["up"] = False
m.GATE_READY_S["image"] = 0.2
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
t = time.time()
code, out, _ = image()
m.GATE_READY_S["image"] = 150
check("200 on a service that never comes up: off after the default budget, exit 3", (code, out.startswith("GPU: off."), time.time() - t < 4), (3, True, True))
svc["up"] = True

# 15. the wait is the gate's budget plus 10 %, and never more than the cap, whatever the host says
svc["up"] = False
gate["wake"][sport] = (202, {"lease": "Lm", "running": False, "eta_s": 2})
gate["on_wake"] = lambda b: threading.Timer(2.1, lambda: svc.update(up=True)).start()
check("202: the margin over eta_s is kept (a service ready at 105 % of eta is still waited for)", image()[0], 0)
svc["up"] = False
gate["on_wake"] = None
gate["wake"][sport] = (202, {"lease": "Lbig", "running": False, "eta_s": 100000000})
m.GATE_WAIT_MAX = 0.4
t = time.time()
code, out, _ = image()
m.GATE_WAIT_MAX = 600
check("202 with a huge eta_s: the wait is capped, then off (exit 3)", (code, time.time() - t < 3), (3, True))
svc["up"] = True
gate["wake"].clear()

# 16. a slow /wake (the gate starts the container under its lock) is not "gate unreachable"; a gate that does not answer is asked once
m.GATE_TIMEOUT, m.GATE_WAKE_TIMEOUT = 0.3, 5
svc["up"] = False
gate["calls"].clear()
gate["wake"][sport] = (202, {"lease": "Lsl", "running": False, "eta_s": 5})
gate["on_wake"] = lambda b: (time.sleep(0.8), svc.update(up=True))
code, out, _ = image()
check("slow /wake (longer than the short timeout): the job still runs", (code, svc["posts"][-1]), (0, "/image"))
gate["on_wake"] = None
gate["wake"].clear()
m.GATE_TIMEOUT, m.GATE_WAKE_TIMEOUT = 3, 60
svc["up"] = True
probes = []
real_healthy = m.healthy
m.healthy = lambda u, *a, **k: probes.append(u) or real_healthy(u, *a, **k)
m.GATE["alive"], m.GATE["dead"] = set(), set()
hh = [{"name": "box", "url": url, "_up": False} for _ in range(3)]
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": dead}})
res = [m.gate_ready(x) for x in hh]
m.healthy = real_healthy
check("a gate that does not answer is probed once for the whole command, the host's own health decides", (res, [u for u in probes if u == dead["url"]]), ([False] * 3, [dead["url"]]))
m.GATE["alive"], m.GATE["dead"], m.GATE["error"] = set(), set(), None
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})

# 17. a refused token is said on stderr and in the log; other odd answers are logged by code
for c in (401, 403, 503):
    gate["wake"][sport] = (c, {"why": "SECRET-HOST-TEXT"})
    n = len(logs())
    code, out, err = image()
    lg = logs()[n:]
    check(f"gate answers {c}: the service that is up is still used, nothing from the host shown", (code, "SECRET" in out + err), (0, False))
    check(f"gate answers {c}: gate_error in the log", [l.get("gate_error") for l in lg], [f"http_{c}"])
    if c != 503:
        check(f"gate answers {c}: the operator is told about the token on stderr", "refused this stack's token" in err, True)
    else:
        check("gate answers 503: no token note", "token" in err, False)
gate["wake"][sport] = (401, {})
svc["up"] = False
code, out, err = image()
check("401 and the service stopped: off (exit 3) and the token note is there", (code, "refused this stack's token" in err), (3, True))
svc["up"] = True
gate["wake"].clear()
n = len(logs())
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": dead}})
image()
check("gate down: gate_error=unreachable in the log", [l.get("gate_error") for l in logs()[n:]], ["unreachable"])
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})

# 18. exclusive: this stack's own idle lease is ended and the wake retried once; a busy or unknown service keeps the refusal
def exclusive_case(status, label, want_off):
    svc["status"] = status
    gate["calls"].clear()
    gate["wake"][sport] = (409, {"why": "exclusive"})
    gate["on_off"] = lambda b: gate["wake"].pop(sport, None)       # the lease is gone: the next wake is 200
    code, out, _ = image()
    check(f"exclusive, {label}: /off sent {want_off} time(s)", (len(posts(gate, "/off")), len(posts(gate, "/wake"))), (want_off, 2 if want_off else 1))
    return code, out
code, out = exclusive_case({"state": "idle", "busy": 0, "queued": 0}, "own service idle", 1)
check("exclusive, own service idle: /off for this stack (all services, its other jobs kept in the line) then the picture is made", (code, posts(gate, "/off")), (0, [{"stack": "stk", "port": None, "keep_queue": True}]))
code, out = exclusive_case({"state": "running", "busy": 1, "queued": 0}, "own service working", 0)
check("exclusive, own service working: refused, exit 5", code, 5)
code, out = exclusive_case(None, "no status (older image)", 0)
check("exclusive, no status: refused, exit 5, the sentence names `gateway gpu off`", (code, "gateway gpu off" in out), (5, True))
gate["calls"].clear()
gate["wake"][sport] = (409, {"why": "vr"})
svc["status"] = {"state": "idle", "busy": 0, "queued": 0}
image()
check("vr is never answered with /off", posts(gate, "/off"), [])
gate["on_off"] = None
gate["wake"].clear()
svc["status"] = None

# 19. a command killed by SIGTERM still tells the gate (handler -> SystemExit -> main()'s finally); gate_finish never changes the exit code
import signal
old_term = signal.getsignal(signal.SIGTERM)
signal.signal(signal.SIGTERM, signal.SIG_DFL)
m.GATE["term"] = False
image()
h_term = signal.getsignal(signal.SIGTERM)
try:
    h_term(signal.SIGTERM, None)
    raised = None
except SystemExit as e:
    raised = e.code
check("after a lease, SIGTERM raises SystemExit(143) so the finally block runs", (callable(h_term), raised), (True, 143))
signal.signal(signal.SIGTERM, old_term)
m.GATE["term"] = False
run(["gpu", "batch", "start", "--jobs", "1"])
real_save = m.batch_save
m.batch_save = lambda b: (_ for _ in ()).throw(OSError("disk full"))
code, out, _ = image()
m.batch_save = real_save
check("an OSError inside gate_finish does not replace the command's exit code", code, 0)
run(["gpu", "batch", "end"])

# 20. a release the gate did not answer keeps the lease in the batch file, so `batch end` can retry; no false "stop by idle" claim
run(["gpu", "batch", "start", "--until-end"])
image()
gate["release"] = 500
gate["calls"].clear()
code, out, _ = run(["gpu", "batch", "end"])
kept = json.load(open(batchp)) if os.path.exists(batchp) else None
check("batch end with the gate failing: file kept with the lease, message says run it again, no 'idle' claim", (code, kept and kept["leases"], "again" in out, "idle time" in out), (0, {"box": f"L{sport}"}, True, False))
gate["release"] = 200
code, out, _ = run(["gpu", "batch", "end"])
check("batch end retried: released and the file is gone", (code, os.path.exists(batchp), "released on 1" in out), (0, False, True))
run(["gpu", "batch", "start", "--until-end"])
image()
gate["release"] = (404, {"why": "unknown_lease"})                 # the gate dropped the lease with the batch's last job
code, out, _ = run(["gpu", "batch", "end"])
check("batch end when the gate already dropped the lease: ended, no 'did not answer'", (code, os.path.exists(batchp), "did not answer" in out), (0, False, False))
run(["gpu", "batch", "start", "--until-end"])
image()
gate["release"] = (404, {"why": "not_found"})                     # any other 404 is still not a release
code, out, _ = run(["gpu", "batch", "end"])
check("batch end with another 404: the lease is kept", (os.path.exists(batchp), "did not answer" in out), (True, True))
gate["release"] = 200
run(["gpu", "batch", "end"])
run(["gpu", "batch", "start", "--jobs", "1"])
gate["release"] = 500
image()
check("auto-close with the gate failing: the file stays, with the lease", (os.path.exists(batchp), json.load(open(batchp))["leases"]), (True, {"box": f"L{sport}"}))
gate["release"] = 200
run(["gpu", "batch", "end"])
check("batch with no lease at all: ended, says it held no GPU service", (run(["gpu", "batch", "start", "--until-end"])[0], "held no GPU service" in run(["gpu", "batch", "end"])[1]), (0, True))

# 21. the port check before a wake. No answer from the port is only a hint (a stopped service behind a host firewall that drops is as
# silent as a guest firewall): the gate is asked anyway and the port is checked again once the service is started.
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
real_reach = m.port_reach
m.port_reach = lambda u, timeout=None: "filtered"
svc["up"] = False
gate["calls"].clear()
code, out, err = image()
check("silent before and after the start: the lease is given back, exit 3, 'not reachable from this bot' with the hand-off offer, a note",
      (code, len(posts(gate, "/wake")), plain(posts(gate, "/done")), "not reachable from this bot" in out, "ask the operator" in out, "cannot be reached" in err),
      (3, 1, [{"lease": f"L{sport}"}], True, True, True))
check("no task board in the config: the hand-off through gateway tasks is not offered", "gateway tasks" in out, False)
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk", "tasks": {"url": "http://x", "repo": "o/t", "me": "b"}})
code, out, _ = image()
check("with a task board the hand-off is offered", "gateway tasks" in out, True)
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
# a host firewall that drops while the service is stopped: silent before the wake, open after it -> the job runs
seen = []
m.port_reach = lambda u, timeout=None: "filtered" if not seen else "open"
gate["on_wake"] = lambda b: (seen.append(1), svc.update(up=True))
gate["calls"].clear()
code, out, _ = image()
gate["on_wake"] = None
check("silent only while the service was stopped: it was woken and the job ran", (code, len(posts(gate, "/wake")), svc["posts"][-1]), (0, 1, "/image"))
m.port_reach = lambda u, timeout=None: "refused"
svc["up"] = True
gate["calls"].clear()
code, out, _ = image()
check("a refused port (a stopped service the gate can start): one wake and the job runs", (code, len(posts(gate, "/wake"))), (0, 1))
# two hosts: the first one's port is silent in both probes, the second answers
svc2, sport2 = fake_service()
url2 = f"http://127.0.0.1:{sport2}"
setconf({"image": [{"name": "box", "url": url}, {"name": "box2", "url": url2}], "gates": {"box": G, "box2": G}, "stack": "stk"})
m.port_reach = lambda u, timeout=None: "filtered" if u == url else "open"
svc["up"] = False
gate["calls"].clear()
svc["posts"].clear(); svc2["posts"].clear()
code, out, _ = image()
check("one silent host and one reachable host: the second makes the picture, no 'not reachable' sentence",
      (code, svc["posts"], svc2["posts"], "not reachable" in out), (0, [], ["/image"], False))
m.port_reach = lambda u, timeout=None: "filtered"
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
code, out, _ = image()
check("every host silent: 'not reachable from this bot'", (code, "not reachable from this bot" in out), (3, True))
# the same sentence for the other commands that use a GPU service
vid_in = os.path.join(tmp, "in.mp4"); open(vid_in, "wb").write(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40)
for kind, argv, want in (("video", ["makevideo", "--", "a cat", os.path.join(tmp, "v.mp4")], "video machine"),
                         ("vidpost", ["enhance", vid_in, os.path.join(tmp, "e.mp4")], "video finishing (enhance) machine"),
                         ("mosh", ["mosh", vid_in, os.path.join(tmp, "m.mp4")], "mosh machine")):
    setconf({kind: [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
    code, out, _ = run(argv)
    check(f"{kind}: every host silent -> 'not reachable from this bot'", ("not reachable from this bot" in out, want in out), (True, True))
    setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
    code, out, _ = run(argv)
    check(f"{kind}: no host of that kind -> 'not on this bot'", (code, "not on this bot" in out, want in out, "switched off" in out), (3, True, True, False))
setconf({"upscale": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
code, out, _ = run(["upscale", fake_in, os.path.join(tmp, "u2.png")])
check("upscale: silent host -> 'not reachable from this bot'", (code, "not reachable from this bot" in out), (3, True))
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
code, out, _ = run(["upscale", fake_in, os.path.join(tmp, "u3.png")])
check("upscale: no host -> 'not on this bot'", (code, "not on this bot" in out), (3, True))
m.port_reach = real_reach
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
svc["up"] = True
check("port_reach: a listening port is open", m.port_reach(url), "open")
_s = socket.socket(); _s.bind(("127.0.0.1", 0)); _free = _s.getsockname()[1]; _s.close()
check("port_reach: a closed local port is refused (a stopped service the gate can start)", m.port_reach(f"http://127.0.0.1:{_free}"), "refused")
gate["calls"].clear()
code, out, _ = image()
check("an open port wakes through the gate as before", (code, len(posts(gate, "/wake"))), (0, 1))

# 22. no image machine set up for this bot at all: says so and offers the hand-off, not "switched off"
setconf({"video": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk", "tareas": {"url": "http://x", "repo": "o/t", "me": "b"}})
code, out, _ = image()
check("no image host for this bot: exit 3, 'not on this bot' with the hand-off offer", (code, "not on this bot" in out, "gateway tasks" in out, "switched off" in out), (3, True, True, False))
code, out, _ = run(["gpu", "status"])
check("gpu status names the commands this bot can use and what is not set up", ("this bot can use: makevideo" in out, "NOT set up for this bot: image, enhance, mosh, upscale" in out, "vidpost" in out), (True, True, False))
check("gpu status: transcode is not listed as missing (small clips run on the CPU)", ("transcode (a small clip runs on this server's CPU" in out, "NOT set up for this bot: image, enhance, mosh, upscale, transcode" in out), (True, False))
check("gpu status: the hand-off is offered with a task board (the older block name \"tareas\")", "gateway tasks" in out, True)
setconf({"video": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
code, out, _ = run(["gpu", "status"])
check("gpu status without a task board offers only the operator", ("gateway tasks" in out, "no task board" in out), (False, True))

# per capability: set up is not working. One machine answers and only speaks; the pictures' and videos' machine does not answer
def can_use(text):
    return next((ln for ln in text.splitlines() if ln.startswith("this bot can use:")), "")


gone = "http://127.0.0.1:9"
gate_state = gate["state"]
gate["state"] = {"blocked": None, "gpu": {}, "services": {}}
speech_url = f"http://127.0.0.1:{fake_service()[1]}"
split = {"image": [{"name": "big", "url": gone}], "video": [{"name": "big", "url": gone}], "stt": [{"name": "small", "url": speech_url}],
         "gates": {"big": {"url": gone, "token": GT}, "small": G}, "stack": "stk"}
setconf(split)
code, out, _ = run(["gpu", "status"])
line = can_use(out)
check("gpu status: a capability whose machine does not answer is not said to be served",
      ("image (NOT served now: big does not answer)" in line, "makevideo (NOT served now: big does not answer)" in line, "served now by" in line),
      (True, True, False))
check("gpu status: the reachable machine says what it serves for this bot, and the rest is not to be claimed",
      ("for this bot it serves only: transcribe" in out, "never tell the person that something marked NOT served now works" in out), (True, True))
split["gates"]["big"] = {"url": gone, "token": GT, "wake_url": "http://127.0.0.1:9/wake"}
setconf(split)
out = run(["gpu", "status"])[1]
check("gpu status: a machine a job can wake is offered on demand, never as not served (the bot would refuse the job)",
      ("image (on demand: big is asleep and a job wakes it, which takes longer and may fail)" in can_use(out), "NOT served now" in out,
       "accept an 'on demand' job" in out), (True, False, True))
setconf({"image": [{"name": "small", "url": speech_url}], "gates": {"small": G}, "stack": "stk"})
code, out, _ = run(["gpu", "status"])
check("gpu status: a capability a reachable, free machine serves says so", ("image (served now by small)" in can_use(out), "NOT served now" in out), (True, False))
gate["state"] = {"blocked": "maintenance", "gpu": {}, "services": {}}
code, out, _ = run(["gpu", "status"])
check("gpu status: a machine under maintenance is not called available",
      ("image (NOT served now: small in use or held)" in can_use(out), "GPU machine small: available" in out, "GPU machine small: under maintenance" in out),
      (True, False, True))
gate["state"] = gate_state
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})

# 23. a missing output folder inside the work dir is created; outside it, through a symlink or with '..' it is not
wd = os.path.join(tmp, "wd"); os.makedirs(wd)
m.WORKDIR = wd
m.ensure_out_dir(os.path.join(wd, "descargas", "x.png"), m.IMAGE_OUT)
check("ensure_out_dir: creates /workdir/descargas", os.path.isdir(os.path.join(wd, "descargas")), True)
m.ensure_out_dir(os.path.join(tmp, "elsewhere", "x.png"), m.IMAGE_OUT)
check("ensure_out_dir: nothing outside the work dir", os.path.exists(os.path.join(tmp, "elsewhere")), False)
os.symlink(tmp, os.path.join(wd, "ln"))
m.ensure_out_dir(os.path.join(wd, "ln", "new", "x.png"), m.IMAGE_OUT)
check("ensure_out_dir: nothing through a symlink", os.path.exists(os.path.join(tmp, "new")), False)
m.ensure_out_dir(os.path.join(wd, "a", "..", "b", "x.png"), m.IMAGE_OUT)
check("ensure_out_dir: nothing for a path with '..'", (os.path.exists(os.path.join(wd, "a")), os.path.exists(os.path.join(wd, "b"))), (False, False))
code, out, _ = run(["image", "--", "a red square", os.path.join(wd, "imagenes", "y.png")])
check("image into a missing folder of the work dir: made", (code, os.path.exists(os.path.join(wd, "imagenes", "y.png"))), (0, True))

# 24. the gate's shared line: a picture, a video and enhance ask for it; a queued answer is waited out with the ticket, polls follow poll_s
# (clamped), the place is said once and then on a change (numbers only), the budget ends in /cancel and the queue_timeout sentence
def Q(pos, eta=30, poll=3, ticket="T1"):
    return (202, {"queued": True, "ticket": ticket, "position": pos, "eta_s": eta, "poll_s": poll})


OK200 = (200, {"lease": "Lq", "running": True, "eta_s": 0})
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
svc["up"], svc["status"], gate["on_wake"], gate["on_off"] = True, None, None, None
real_sleep, slept = time.sleep, []


def fake_sleep(x):
    slept.append(x)
    real_sleep(0.01)


time.sleep = fake_sleep
try:
    gate["calls"].clear(); slept.clear()
    gate["wake"][sport] = [Q(2, 90, 10), Q(2, 80, 99), Q(1, 30, 0), OK200]
    m.GATE_QUEUE_SAY_S = 0
    code, out, err = image()
    w = posts(gate, "/wake")
    check("line: queued, then its turn: the picture is made", (code, os.path.exists(IMG), svc["posts"][-1]), (0, True, "/image"))
    check("line: the first wake asks for the line with a job id; the polls carry the ticket and the same job",
          (w[0].get("queue"), len(w[0].get("job", "")), "ticket" in w[0], [x.get("ticket") for x in w[1:]], len({x["job"] for x in w})), (True, 16, False, ["T1"] * 3, 1))
    check("line: the polls follow poll_s, clamped to 2-15 s", [x for x in slept if x >= 1], [10, 15, 2])
    check("line: the place is said on a change only (number 2 once, then number 1 in the shorter note that does not ask to tell the person again)",
          (err.count("this job is number 2 in line"), err.count("now number 1 in the GPU machine's line"), err.count("tell the person once")), (1, 1, 1))
    check("line: the turn is said, the note asks not to retry", ("its turn came after" in err, "do not retry" in err, "in line" in out), (True, True, False))
    check("line: /done carries the job, no /cancel", (posts(gate, "/done")[0].get("job") == w[0]["job"], posts(gate, "/cancel")), (True, []))
    # host junk in the numbers is never printed; a first estimate over 2 minutes adds the background hint once
    gate["calls"].clear()
    gate["wake"][sport] = [(202, {"queued": True, "ticket": "T1", "position": "<b>SECRET</b>", "eta_s": "SECRET2", "poll_s": "x"}), Q(3, 400), Q(2, 300), OK200]
    code, out, err = image()
    check("line: junk position and eta are printed as ? and an unknown time, never the host text", ("SECRET" in err + out, "number ? in line" in err, "an unknown time" in err), (False, True, True))
    check("line: a first estimate over 2 minutes does not add the hint later (only on the first note)", err.count("background=true"), 0)
    gate["calls"].clear()
    gate["wake"][sport] = [Q(1, 400), OK200]
    code, out, err = image()
    check("line: a first estimate over 2 minutes adds the background hint once", (code, err.count("background=true"), "about 7 minutes" in err), (0, 1, True))
    m.GATE_QUEUE_SAY_S = 60
    # the budget runs out: /cancel with the ticket, exit 5, the fixed sentence, logged as gate_queue_timeout
    gate["calls"].clear()
    gate["wake"][sport] = [Q(1, 30, 0, "Tbud")]
    m.GATE_QUEUE_WAIT["image"] = 0.3
    t = time.time()
    code, out, err = image()
    m.GATE_QUEUE_WAIT["image"] = 600
    check("line: out of its budget: /cancel with the ticket, exit 5, the queue_timeout sentence",
          (code, posts(gate, "/cancel"), "did not get its turn" in out, "SECRET" in out, posts(gate, "/done")), (5, [{"ticket": "Tbud"}], True, False, []))
    check("line: logged as gate_queue_timeout", logs()[-1].get("error"), "gate_queue_timeout")
    # refusals: queue_full at once, vr while waiting
    gate["calls"].clear()
    gate["wake"][sport] = (409, {"why": "queue_full"})
    code, out, _ = image()
    check("line: queue_full: exit 5 and its sentence", (code, "waiting line is full" in out), (5, True))
    gate["wake"][sport] = [Q(1), (409, {"why": "vr"})]
    code, out, _ = image()
    check("line: vr while waiting: exit 5 and the vr sentence, no /cancel needed", (code, "in use right now (VR, a game or video editing)" in out, posts(gate, "/cancel")), (5, True, []))
    # the gate lost the ticket (a restart): back in line once, then the turn
    gate["calls"].clear()
    gate["wake"][sport] = [Q(1, ticket="Told"), (404, {"why": "unknown_ticket"}), Q(1, ticket="Tnew"), OK200]
    code, out, _ = image()
    w = posts(gate, "/wake")
    check("line: unknown_ticket: one new wake without a ticket, then polls with the new one, and the picture is made",
          (code, [x.get("ticket") for x in w]), (0, [None, "Told", None, "Tnew"]))
    # a poll with no answer (the gate restarting, a slow grant) is sent again with the same ticket: the job never skips the line
    gate["calls"].clear()
    n_img = len(svc["posts"])
    gate["wake"][sport] = [Q(1, ticket="Tn"), None, None, Q(1, ticket="Tn"), OK200]
    code, out, _ = image()
    check("line: polls with no answer are sent again with the same ticket, then the turn comes and the picture is made",
          (code, [x.get("ticket") for x in posts(gate, "/wake")], len(svc["posts"]) - n_img), (0, [None, "Tn", "Tn", "Tn", "Tn"], 1))
    check("line: and it backed off between the polls with no answer", [x for x in slept[-4:]], [3, 2, 4, 3])
    # dropped twice by the gate: the second unknown_ticket ends the wait, never a job straight into the service
    gate["calls"].clear()
    n_img = len(svc["posts"])
    gate["wake"][sport] = [Q(1, ticket="Ta"), (404, {"why": "unknown_ticket"}), Q(1, ticket="Tb"), (404, {"why": "unknown_ticket"})]
    code, out, _ = image()
    check("line: a second unknown_ticket: exit 5 with the queue_timeout sentence, the service never asked",
          (code, "did not get its turn" in out, [x.get("ticket") for x in posts(gate, "/wake")], len(svc["posts"]) - n_img), (5, True, [None, "Ta", None, "Tb"], 0))
    # a gate that stays silent for GATE_QUEUE_DEAD_S: polled with the same ticket until then, then the command goes on as with no answer
    gate["calls"].clear()
    m.GATE_QUEUE_DEAD_S = 0.2
    gate["wake"][sport] = [Q(1, ticket="Td"), None]
    code, out, _ = image()
    m.GATE_QUEUE_DEAD_S = 120
    w = posts(gate, "/wake")
    check("line: a gate gone for GATE_QUEUE_DEAD_S: every poll kept the ticket, then the dead-gate fallback (the host was up)",
          (len(w) >= 3, {x.get("ticket") for x in w[1:]}, code), (True, {"Td"}, 0))
    # the person turned the GPU off while it waited: queue_off, its own sentence
    gate["wake"][sport] = [Q(1, eta=0), (409, {"why": "queue_off"})]
    code, out, err = image()
    check("line: queue_off: exit 5 and its sentence; an eta of 0 is 'a few seconds', never 'about 0 s'",
          (code, "turned off for this bot" in out, "about a few seconds" in err, "about 0 s" in err), (5, True, True, False))
    check("line: queue_full does not blame other bots (it can be this bot's own cap)", "other bots" in m.GATE_SAYS["queue_full"], False)
    # killed while it waits: main()'s finally sends /cancel
    gate["calls"].clear()
    gate["wake"][sport] = [Q(1, ticket="Tkill"), Q(1, ticket="Tkill")]
    n_wake = []
    gate["on_wake"] = lambda b: n_wake.append(1) or (len(n_wake) == 2 and os.kill(os.getpid(), signal.SIGTERM))
    code, out, _ = image()
    gate["on_wake"] = None
    check("line: SIGTERM while waiting: /cancel with its ticket, no /done", (code, posts(gate, "/cancel"), posts(gate, "/done")), (143, [{"ticket": "Tkill"}], []))
    m.GATE["ticket"] = {"gate": G, "ticket": "Tfin"}
    gate["calls"].clear()
    m.gate_finish()
    check("line: gate_finish with a ticket left sends /cancel and forgets it", (posts(gate, "/cancel"), m.GATE["ticket"]), ([{"ticket": "Tfin"}], None))
finally:
    time.sleep = real_sleep
    gate["wake"].pop(sport, None)
# only image, video and vidpost ask for the line; a host that is not the last of the list adds "try" (never waits, never goes ahead)
gate["calls"].clear()
for kind in ("stt", "tts", "llm", "transcode", "upscale", "mosh"):
    m.gate_ready({"name": "box", "url": url, "_up": True, "_kind": kind}, kind)
m.gate_ready({"name": "box", "url": url, "_up": True, "_kind": "image", "_last": False}, "image")
m.gate_ready({"name": "box", "url": url, "_up": True, "_kind": "video", "_last": True}, "video")
check("line: stt, tts, llm, transcode, upscale and mosh never send queue; an image host that is not the last sends queue + try; the last video host queue only",
      [(b.get("queue"), b.get("try")) for b in posts(gate, "/wake")], [(None, None)] * 6 + [(True, True), (True, None)])
m.GATE["leases"].clear()
m.gate_finish()
# two image hosts: the first answers queue_busy to its "try", the picture is made at the second
setconf({"image": [{"name": "a", "url": url}, {"name": "b", "url": url}], "gates": {"a": G, "b": G}, "stack": "stk"})
gate["calls"].clear()
gate["wake"][sport] = [(409, {"why": "queue_busy"}), (200, {"lease": "Lb", "running": True, "eta_s": 0})]
code, out, _ = image()
gate["wake"].pop(sport, None)
check("line: queue_busy at a host that is not the last moves on to the next one, which is asked without try",
      (code, [b.get("try") for b in posts(gate, "/wake")]), (0, [True, None]))
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
m.GATE["leases"].clear()
m.gate_finish()
check("line: ranked marks only its last entry", [h.get("_last") for h in (setconf({"image": [{"name": "a", "url": url}, {"name": "b", "url": url}], "gates": {"box": G}}), m.ranked("image"))[1]], [False, True])
setconf({"image": [{"name": "box", "url": url}], "gates": {"box": G}, "stack": "stk"})
# gpu status shows the line in counts only
gate["state"] = {"blocked": None, "gpu": {}, "services": {}, "queue": {"waiting": 2, "services": {"imggen": 2}, "oldest_s": 40}}
code, out, _ = run(["gpu", "status"])
check("line: gpu status says how many jobs wait in the shared line", "shared line: 2 job(s) waiting" in out, True)
gate["state"] = {"blocked": None, "gpu": {}, "services": {}, "queue": {"waiting": "<script>", "services": {}}}
code, out, _ = run(["gpu", "status"])
check("line: a junk count is not shown", ("shared line" in out, "<script>" in out), (False, False))
gate["state"] = {}

print("gateway_gpu_selftest: " + ("FAILED: " + "; ".join(FAIL) if FAIL else "all ok"))
sys.exit(1 if FAIL else 0)
