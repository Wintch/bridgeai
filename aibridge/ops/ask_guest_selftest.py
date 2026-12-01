#!/usr/bin/env python3
"""Offline test of ops/ask_guest.py (one message and the guest battery) and of after_batch's --battery wiring: a fake guest API on
127.0.0.1 (no network beyond this machine's loopback), a fake clock, fake wake / background / file inspection (no ssh, no ping).
Run: python3 -I ops/ask_guest_selftest.py"""
import contextlib, fcntl, http.server, importlib.util, io, json, os, re, subprocess, sys, tempfile, threading

HERE = os.path.dirname(os.path.abspath(__file__))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


ag = load("ask_guest_t", os.path.join(HERE, "ask_guest.py"))
ab = load("after_batch_t", os.path.join(HERE, "after_batch.py"))
FAIL = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAIL.append(name)


# ------------------------------------------------------------------------------------------------------------- fake guest API
class Clock:
    t = 1_800_000_000.0


S = {"healthy": True, "draining": 0, "reply": None, "seen": [], "key": "testkey"}


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self.send(200 if self.path == "/health" and S["healthy"] else 503, {})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers.get("Authorization") != f"Bearer {S['key']}":
            return self.send(401, {"error": "bad key"})
        if S["draining"]:
            S["draining"] -= 1
            return self.send(503, {"error": {"code": "runtime_draining"}})
        msg = body["messages"][0]["content"]
        sess = self.headers.get("X-Hermes-Session-Id")
        S["seen"].append((sess, msg))
        text, secs = S["reply"](msg, sess)
        Clock.t += secs
        self.send(200, {"choices": [{"message": {"content": text}}]})


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}"
TMP = tempfile.mkdtemp(prefix="ask-guest-test-")


class FakeWorld(ag.World):
    def __init__(self, conf=None, gpu=True, facts=None, snaps=None):
        super().__init__(dict({"GUEST_URL": URL, "ASK_GUEST_LOG": os.path.join(TMP, "log.jsonl"), "GUEST_CONTAINER": "guest-x", "GUEST_STACK": "guest-x",
                               "BATTERY_GPU_HOST": "gpuhost"}, **(conf or {})))
        self.key = "testkey"
        self.gpu, self.facts, self.snaps = gpu, facts or {}, list(snaps or [])
        self.woken, self.slept, self.bg_calls, self.inspected = 0, [], [], []

    def now(self):
        return Clock.t

    def sleep(self, s):
        self.slept.append(s)
        Clock.t += s

    def wake(self):
        self.woken += 1
        S["healthy"] = True
        return True

    def gpu_awake(self):
        return self.gpu

    def background(self, gpu_awake=False):
        self.bg_calls.append(gpu_awake)
        return self.snaps.pop(0) if self.snaps else {"lanes": [], "gpu_running": [] if gpu_awake else None}

    def inspect(self, since, paths):
        self.inspected.append(paths)
        f = self.facts
        return f(paths) if callable(f) else f


def logged():
    return ag.read_log(os.path.join(TMP, "log.jsonl"))


def reset_log():
    try:
        os.remove(os.path.join(TMP, "log.jsonl"))
    except OSError:
        pass


def quiet(fn, *a, **k):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return fn(*a, **k)


# --------------------------------------------------------------------------------------------------------------- settings, key
bd = os.path.join(TMP, "build")
os.makedirs(bd)
open(os.path.join(bd, "pipeline.env"), "w").write("AIBRIDGE_HOST=aibridge@192.0.2.10\nREGISTRY=x\n")
open(os.path.join(bd, "after_batch.env"), "w").write("# c\nGUEST_PORT=8651\nGUEST_CONTAINER=guest-file\n")
c = ag.settings({"GUEST_CONTAINER": "guest-env"}, bd)
check("settings: pipeline.env + after_batch.env, the environment wins; the URL from the stacks host's address",
      (c["GUEST_URL"], c["GUEST_CONTAINER"], c["GUEST_STACK"], c["GUEST_KEY_FILE"]), ("http://192.0.2.10:8651", "guest-env", "guest-env", "~/.config/bridgeai/guest-api.key"))
check("settings: an explicit GUEST_URL is kept", ag.settings({"GUEST_URL": "http://192.0.2.20:9000"}, bd)["GUEST_URL"], "http://192.0.2.20:9000")

kdir = tempfile.mkdtemp(prefix="ask-guest-key-")
kf = os.path.join(kdir, "k")
open(kf, "w").write("secret-key\n")
os.chmod(kf, 0o644)
for name, path, repo, want in (("a key file inside the repository is refused", kf, kdir, "inside the repository"),
                               ("a key file others can read is refused", kf, TMP, "chmod 600"),
                               ("a missing key file says where it looked", kf + "x", TMP, "no key file")):
    try:
        ag.read_key(path, repo)
        got = "read"
    except ValueError as e:
        got = want if want in str(e) else str(e)
    check(name, got, want)
os.chmod(kf, 0o600)
check("a 0600 key file outside the repo is read", ag.read_key(kf, TMP), "secret-key")

# ------------------------------------------------------------------------------------------------------------------ one message
S["reply"] = lambda m, s: ("ok", 2.5)
w = FakeWorld()
out = io.StringIO()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
    rc = ag.main(["hola"], w)
last = logged()[-1]
check("one message: printed, logged with its time, session claude-pruebas, exit 0",
      (rc, out.getvalue().startswith("ok"), last["secs"], last["session"], S["seen"][-1][0], last["woke"]), (0, True, 2.5, "claude-pruebas", "claude-pruebas", False))
S["reply"] = lambda m, s: ("ok", 30)
check("one message slower than --expect-s: exit 3", quiet(ag.main, ["--expect-s", "10", "hola"], w), 3)
S["healthy"], S["draining"] = False, 2
S["reply"] = lambda m, s: ("ok", 1)
w = FakeWorld()
rc = quiet(ag.main, ["--new", "hola"], w)
check("asleep: woken first; 503 runtime_draining retried every 3 s; a --new session", (rc, w.woken, w.slept, logged()[-1]["woke"],
      S["seen"][-1][0].startswith("claude-")), (0, 1, [3, 3], True, True))
S["key"] = "other"
check("a wrong key: status 401, exit 2", quiet(ag.main, ["hola"], FakeWorld()), 2)
S["key"] = "testkey"
check("no URL at all: exit 2 with a line", quiet(ag.main, ["hola"], FakeWorld({"GUEST_URL": ""})), 2)

# ------------------------------------------------------------------------------------------------------------------ the battery
bat = ag.load_battery()
ids = [t["id"] for t in bat["tasks"]]
check("battery file: 9 tasks G1..G9, unique ids", ([t["g"] for t in bat["tasks"]], len(set(ids))), ([f"G{i}" for i in range(1, 10)], 9))
check("battery file: the sets name known tasks; full is all of them; chat is the two plain chats",
      (all(i in ids for v in bat["sets"].values() for i in v), bat["sets"]["full"] == ids, bat["sets"]["chat"]), (True, True, ["chat", "ru"]))
check("battery file: every `after` is an earlier task", all(ids.index(t["after"]) < ids.index(t["id"]) for t in bat["tasks"] if t.get("after")), True)
check("battery file: every task has an expectation and pass criteria", all(("e" in t or "e_by_route" in t) and t.get("pass") for t in bat["tasks"]), True)
raw = open(ag.BATTERY, encoding="utf-8").read()
check("battery file: no address in it", re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", raw), None)
stages = {s["id"] for s in json.load(open(os.path.join(HERE, "stage_expect.json")))["stages"]}
check("battery file: the stage of a task is a stage of stage_expect.json", [t["stage"] for t in bat["tasks"] if t.get("stage") and t["stage"] not in stages], [])


def chat_reply(m, s):
    return ("Ok." if m.startswith("Respondé") else "Столица Франции — Париж.", 2)


S["reply"] = chat_reply
reset_log()
w = FakeWorld()
res = quiet(ag.run_battery, w, bat, "chat")
check("chat set: both pass, each in its own session, background read without the GPU", ([r["status"] for r in res], len({s for s, _ in S["seen"][-2:]}),
      w.bg_calls), (["pass", "pass"], 2, [False, False]))
L = logged()
check("chat set: one log line per attempt with the run, times, E and the verdict",
      ([x["task"] for x in L], {x["run"] for x in L} == {L[0]["run"]}, L[0]["secs"], L[0]["e"], L[0]["limit"], L[0]["pass"], L[0]["slow"]),
      (["chat", "ru"], True, 2, 3, 15, True, False))

times = iter([20, 2])
S["reply"] = lambda m, s: ("ok", next(times))
res = quiet(ag.run_battery, w, bat, "chat", only=["chat"])
check("slow once (20 s > 15), fast on the re-run: pass after 2 attempts, the same session", (res[0]["status"], res[0]["attempts"], res[0]["secs"],
      S["seen"][-1][0] == S["seen"][-2][0]), ("pass", 2, 2, True))
S["reply"] = lambda m, s: ("ok", 20)
res = quiet(ag.run_battery, w, bat, "chat", only=["chat"])
check("slow twice: slow", (res[0]["status"], res[0]["attempts"]), ("slow", 2))
S["reply"] = lambda m, s: ("hola, ¿cómo estás?", 20)
res = quiet(ag.run_battery, w, bat, "chat", only=["chat"])
check("a wrong reply fails at once (no re-run for a failure)", (res[0]["status"], res[0]["attempts"], res[0]["why"]), ("fail", 1, ["reply is not 'ok'"]))
S["reply"] = lambda m, s: ("The capital is Paris.", 2)
res = quiet(ag.run_battery, w, bat, "chat", only=["ru"])
check("ru: a Latin answer fails on both criteria", res[0]["why"], ["reply lacks 'Париж'", "reply is not in Cyrillic"])


def sleepy_reply(m, s):   # the guest goes to sleep after every answer (its idle time ran out during a long wait)
    S["healthy"] = False
    return chat_reply(m, s)


S["reply"] = sleepy_reply
reset_log()
w = FakeWorld()
res = quiet(ag.run_battery, w, bat, "chat")
check("the guest is checked before every ask: asleep again after the first task, woken again, both pass (not a connection error)",
      ([r["status"] for r in res], w.woken, [x["woke"] for x in logged()]), (["pass", "pass"], 1, [False, True]))
S["healthy"] = True
w = FakeWorld()
w.wake = lambda: False
S["reply"] = sleepy_reply
res = quiet(ag.run_battery, w, bat, "chat")
check("a guest that does not wake: the task fails with why, no crash", ([r["status"] for r in res], res[1]["why"]),
      (["pass", "fail"], ["the guest did not wake"]))
S["healthy"] = True

# background
S["reply"] = chat_reply
w = FakeWorld(snaps=[{"lanes": ["selftests"]}] * 20)
res = quiet(ag.run_battery, w, bat, "chat", only=["chat"])
check("background busy for 2 min: skipped:background, waited in 15 s steps, nothing asked", (res[0]["status"], res[0]["why"], len(w.bg_calls),
      logged()[-1]["skipped"]), ("skipped", ["background:lane:selftests"], 9, "background"))
w = FakeWorld(snaps=[{"lanes": [], "mem_avail_mb": 120}, {"lanes": []}])
res = quiet(ag.run_battery, w, bat, "chat", only=["chat"])
check("background busy for a moment: waits, then runs", (res[0]["status"], w.slept), ("pass", [15]))
check("busy words", ag.busy_reasons({"lanes": ["guest"], "mem_avail_mb": 100, "swap_used_mb": 2500, "load1": 5.0, "gpu_util": 60, "slots_busy": 1}),
      ["lane:guest", "host_memory", "host_swap", "host_load", "gpu_busy", "home_model_busy"])
check("busy words: a quiet snapshot is go", ag.busy_reasons({"lanes": [], "mem_avail_mb": 900, "load1": 0.4, "gpu_util": 0}), [])

ld = tempfile.mkdtemp(prefix="lanes-")
lf = os.path.join(ld, "bridgeai-lane-guest.lock")
holder = subprocess.Popen([sys.executable, "-I", "-c", "import fcntl, sys, time; f = open(sys.argv[1], 'w'); fcntl.flock(f, fcntl.LOCK_EX); "
                           "print('held', flush=True); time.sleep(60)", lf], stdout=subprocess.PIPE, text=True)
holder.stdout.readline()
check("a lane lock another process holds is seen (and never waited for)", ag.held_lanes(["guest", "deploy"], ld), ["guest"])
holder.kill(); holder.wait()
check("a free lane lock is not", ag.held_lanes(["guest"], ld), [])
fh = open(lf, "w")
fcntl.flock(fh, fcntl.LOCK_EX)   # as lane_lock.sh's fd 197 inherited from the deploy that started this battery
check("a lane this process runs inside (its lock inherited) is not busy", ag.held_lanes(["guest"], ld), [])
fcntl.flock(fh, fcntl.LOCK_UN); fh.close()
check("host and GPU reads", (ag.parse_host("0.52 0.40 0.30 1/200 99\nMemAvailable: 2048000 kB\nSwapTotal: 4000000 kB\nSwapFree: 3000000 kB\n"),
      ag.parse_gpu("3, 130.00\nimggen\nplace-x\n")),
      ({"load1": 0.52, "mem_avail_mb": 2000, "swap_used_mb": 977}, {"gpu_running": ["imggen"], "gpu_util": 3.0, "gpu_limit_w": 130.0}))

# the full set
VID = "/workdir/out/v.mp4"


def full_reply(m, s):
    if m.startswith("Respondé"):
        return "ok", 2
    if m.startswith("Ответь"):
        return "Париж.", 3
    if "código de control" in m:
        return "4719", 25
    if m.startswith("Escribí"):
        return "Listo.\nMEDIA:/workdir/out/reciclaje.md", 20
    if m.startswith("Hacé una imagen"):
        return "MEDIA:/workdir/out/taza.png", 40
    if m.startswith("Ampliá"):
        return "MEDIA:/workdir/out/taza_x4.png", 9
    if m.startswith("Hacé un video"):
        return "Acá está.\nMEDIA:" + VID, 110
    if m.startswith("Mejorá"):
        return "MEDIA:/workdir/out/v48.mp4", 30
    if m.startswith("Pasá"):
        return "MEDIA:/workdir/out/v.webm", 8
    return "?", 1


FILES = {"/workdir/out/reciclaje.md": {"bytes": 900, "headings": 4}, "/workdir/out/taza.png": {"bytes": 1, "width": 1024, "height": 1024},
         "/workdir/out/taza_x4.png": {"bytes": 1, "width": 4096, "height": 4096}, VID: {"bytes": 1, "duration": 2.04, "fps": 24.0},
         "/workdir/out/v48.mp4": {"bytes": 1, "duration": 2.0, "fps": 48.0}, "/workdir/out/v.webm": {"bytes": 1, "duration": 2.0, "fps": 48.0}}
GW = [{"gateway": "image", "host": "gpuhost", "ok": True}, {"gateway": "transcode", "host": "gpuhost", "ok": True, "fallback": False}]
S["reply"] = full_reply
reset_log()
w = FakeWorld(gpu=False, facts=lambda paths: {"files": {p: FILES[p] for p in paths if p in FILES}, "gw": GW})
n0 = len(S["seen"])
res = quiet(ag.run_battery, w, bat, "full")
st = {r["id"]: r["status"] for r in res}
check("full set, GPU asleep at the start: all pass", st, {i: "pass" for i in ids})
check("cold: the first GPU task after the host slept (E 12 + 45 s: 40 s is not slow), and a task whose service was not running before it",
      ({r["id"]: r["cold"] for r in res if r["id"] in ("image_fast", "upscale")}, [r["e"] for r in res if r["id"] == "image_fast"]),
      ({"image_fast": True, "upscale": True}, [57]))
sess = {m.split(":")[0][:12]: s for s, m in S["seen"][n0:]}
check("a task with `after` continues that task's session (upscale after image, enhance and transcode after video)",
      (sess["Ampliá x4 es"] == sess["Hacé una ima"], sess["Mejorá ese v"] == sess["Hacé un vide"], sess["Pasá ese vid"] == sess["Hacé un vide"],
       sess["Hacé una ima"] != sess["Hacé un vide"]), (True, True, True, True))
long_msg = next(m for _, m in S["seen"][n0:] if "código de control" in m)
check("long context: about 20k tokens of synthetic text with the planted line", (len(long_msg) >= 80000, "código de control: 4719." in long_msg), (True, True))
check("long context: E still learning, so never slow; the GPU background was read only for GPU tasks",
      ([r["e"] for r in res if r["id"] == "long_ctx"], w.bg_calls[:4]), ([None], [False, False, False, False]))

S["reply"] = lambda m, s: full_reply(m, s) if not m.startswith("Ampliá") else ("MEDIA:/workdir/out/taza_x4.png", 60)
n0 = len(S["seen"])
res = {r["id"]: r for r in quiet(ag.run_battery, FakeWorld(gpu=True, facts=lambda paths: {"files": {p: FILES[p] for p in paths if p in FILES}, "gw": GW}),
                                 bat, "full", only=["image_fast", "upscale"])}
check("a slow task that continues another's session is not re-run (its second ask would upscale its own result): slow at once",
      (res["upscale"]["status"], res["upscale"]["attempts"], sum(1 for _, m in S["seen"][n0:] if m.startswith("Ampliá"))), ("slow", 1, 1))
S["reply"] = full_reply

hist = [{"task": "long_ctx", "pass": True, "secs": s} for s in (10, 12, 14)] + [{"task": "long_ctx", "pass": True, "secs": 99, "cold": True}]
check("learned E: the median of the last passing warm runs, once there are 3", (ag.learned_e(hist, "long_ctx"), ag.learned_e(hist[:2], "long_ctx")), (12, None))
check("E per route when the reply's route is known (the router logs the home model as `local`, also in submarine mode)",
      ag.expected_s(bat["tasks"][2], "local", False, [], 3), (55, "documented for local"))

FILES2 = dict(FILES, **{"/workdir/out/taza_x4.png": {"bytes": 1, "width": 2048, "height": 2048}, VID: {"bytes": 1, "duration": 4.0, "fps": 24.0}})
GW2 = [{"gateway": "image", "host": "local-cpu", "ok": True}, {"gateway": "transcode", "host": "gpuhost", "ok": True, "fallback": True}]
w = FakeWorld(gpu=True, facts=lambda paths: {"files": {p: FILES2[p] for p in paths if p in FILES2}, "gw": GW2})
res = {r["id"]: r for r in quiet(ag.run_battery, w, bat, "full", only=["image_fast", "upscale", "video2", "vidpost", "transcode"])}
check("criteria that fail: CPU image, 2x instead of 4x, a 4 s clip; the tasks after a failed one are skipped",
      ({k: v["status"] for k, v in res.items()}, res["image_fast"]["why"], res["upscale"]["why"], res["video2"]["why"], res["vidpost"]["why"]),
      ({"image_fast": "fail", "upscale": "skipped", "video2": "fail", "vidpost": "skipped", "transcode": "skipped"}, ["image ran on local-cpu"],
       ["dependency"], ["duration 4.0 (expected 2 ±0.3)"], ["dependency"]))
check("GPU awake and its service already running: not cold", quiet(ag.run_battery, FakeWorld(gpu=True, facts={"files": {}, "gw": GW},
      snaps=[{"lanes": [], "gpu_running": ["imggen"]}]), bat, "full", only=["image_fast"])[0]["cold"], False)
t9 = next(t for t in bat["tasks"] if t["id"] == "transcode")
check("transcode on the CPU fallback fails", ag.evaluate(t9, "MEDIA:/a.webm", {"files": {}, "gw": GW2}, {})[0], ["transcode fallback=True (expected False)"])
w = FakeWorld(gpu=True)
w.facts = None
r = quiet(ag.run_battery, w, bat, "full", only=["document"])[0]
check("files not readable (no ssh): pass on what was seen, the rest noted unknown", (r["status"], r["unknown"]), ("pass", ["file_min_bytes", "headings_min"]))
w = FakeWorld(gpu=False)
res = quiet(ag.run_battery, w, bat, "full", only=["chat", "image_fast", "upscale"], if_gpu_awake=True)
check("--if-gpu-awake with the GPU host asleep: the GPU tasks are skipped, never woken", [(r["id"], r["status"], r["why"]) for r in res],
      [("chat", "pass", []), ("image_fast", "skipped", ["gpu_asleep"]), ("upscale", "skipped", ["gpu_asleep"])])
check("auto set: full for media, gateway, gate or router; chat for the rest",
      (ag.battery_set_for(["aibridge/gateway.py"]), ag.battery_set_for(["gpu-host/gate/gate.py"]), ag.battery_set_for(["aibridge/ops/closing.py", "README.md"])),
      ("full", "full", "chat"))
check("auto set: docs, examples and selftests under the media paths do not wake the GPU host",
      ag.battery_set_for(["gpu-host/MODELS_TUNING.md", "gpu-host/unlocks_selftest.py", "gpu-host/gate/README.md", "gpu-host/fixtures/x.json"]), "chat")
out = io.StringIO()
with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
    rc = ag.main(["--battery", "chat", "--json"], FakeWorld())
check("--battery --json: the results as JSON, exit 0", (rc, [r["status"] for r in json.loads(out.getvalue())]), (0, ["pass", "pass"]))

# --------------------------------------------------------------------------------------------------------- after_batch --battery
p = ab.Pass()
S["reply"] = lambda m, s: ("ok", 2) if m.startswith("Respondé") else ("no sé", 2)
with contextlib.redirect_stdout(io.StringIO()):
    ab.battery_checks({}, p, "chat", ag=ag, world=FakeWorld())
check("after_batch --battery: one check per task run (guest.battery.<id>) plus the run itself",
      {k: v[0] for k, v in p.res.items()}, {"guest.battery.run": True, "guest.battery.chat": True, "guest.battery.ru": False})
p = ab.Pass()
with contextlib.redirect_stdout(io.StringIO()):
    ab.battery_checks({}, p, "chat", ag=ag, world=FakeWorld(snaps=[{"lanes": ["deploy"]}] * 40))
check("after_batch --battery: a skipped task adds no check (its last result stays)", sorted(p.res), ["guest.battery.run"])
picked = []


class AgSpy:
    def __getattr__(self, k):
        return getattr(ag, k)

    @staticmethod
    def run_battery(world, battery, which, **kw):
        picked.append(which)
        return []


with contextlib.redirect_stdout(io.StringIO()):
    ab.battery_checks({}, ab.Pass(), "auto", "abc123", ag=AgSpy(), world=FakeWorld(), files=["aibridge/router.py"])
    ab.battery_checks({}, ab.Pass(), "auto", "abc123", ag=AgSpy(), world=FakeWorld(), files=["aibridge/ops/closing.py"])
    ab.battery_checks({}, ab.Pass(), "auto", None, ag=AgSpy(), world=FakeWorld())
check("after_batch --battery auto: full when the router changed, chat otherwise or without --battery-since", picked, ["full", "chat", "chat"])
p = ab.Pass()
w = FakeWorld({"GUEST_KEY_FILE": os.path.join(TMP, "nokey")})
w.key = None
with contextlib.redirect_stdout(io.StringIO()):
    ab.battery_checks({}, p, "chat", ag=ag, world=w)
check("after_batch --battery without a key: one failing guest.battery.run, no task run", (p.res["guest.battery.run"][0], len(p.res)), (False, 1))
srv.shutdown()
print("\nall ok" if not FAIL else f"\n{len(FAIL)} FAILED: {FAIL}")
sys.exit(1 if FAIL else 0)
