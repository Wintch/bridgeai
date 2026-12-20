#!/usr/bin/env python3
"""Offline test of ops/after_batch.py's door check: the installed program and the live page's design mark, both compared with the repo.

Run from anywhere:  python3 -I ops/after_batch_selftest.py
"""
import hashlib, importlib.util, os, sys, types

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("after_batch", os.path.join(HERE, "after_batch.py"))
ab = importlib.util.module_from_spec(spec); spec.loader.exec_module(ab)
fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


class P:
    def __init__(self):
        self.rows = []

    def add(self, name, ok, detail=""):
        self.rows.append((name, bool(ok)))


src = open(ab.DOOR_PY, "rb").read()
mark = ab.re.search(rb"DESIGN_MARK = '(<meta [^']+>)'", src).group(1).decode()
same = lambda cmd, **k: types.SimpleNamespace(stdout=hashlib.sha256(src).hexdigest() + "  /usr/local/sbin/bridgeai-door\n")
old = lambda cmd, **k: types.SimpleNamespace(stdout="0" * 64 + "  /usr/local/sbin/bridgeai-door\n")
gone = lambda cmd, **k: types.SimpleNamespace(stdout="")
conf = {"DOOR_SSH": "door@example.invalid", "DOOR_URL": "https://door.example.invalid"}
for name, run, page, want in [
        ("published and live: both ok", same, "<head>" + mark + "</head>", [("door.code", True), ("door.mark", True)]),
        ("an older program installed", old, "<head>" + mark + "</head>", [("door.code", False), ("door.mark", True)]),
        ("program unreadable", gone, "<head>" + mark + "</head>", [("door.code", False), ("door.mark", True)]),
        ("the live page has an older mark", same, '<meta name="design-guide" content="guia-sitios@0000000">', [("door.code", True), ("door.mark", False)]),
        ("the live page has no mark", same, "<html></html>", [("door.code", True), ("door.mark", False)])]:
    p = P()
    ab.check_door(conf, p, run=run, fetch=lambda url, page=page: page)
    check(name, p.rows, want)
seen = []
p = P()
ab.check_door(conf, p, run=same, fetch=lambda url: seen.append(url) or mark)
check("the live page is asked with a fresh query (no cache)", "nc=" in seen[0] and seen[0].startswith(conf["DOOR_URL"] + "/_door/login"), True)
p = P()
ab.check_door({}, p)
check("no door configured: no check", p.rows, [])
lines = ab.prompt_budget_lines()
check("the prompt budget summary is printed (ops/prompt_budget.py): its last line has the SOUL margin and the tightest model",
      lines[-1].startswith("prompt budget: worst-case SOUL") and "margin" in lines[-1] and "tightest model" in lines[-1], True)

# ---- secrets of the bot's own gateways.json in its history (counts only, never a value)
import json, sqlite3, subprocess, tempfile
tmp = tempfile.mkdtemp()
G, DB = os.path.join(tmp, "gateways.json"), os.path.join(tmp, "state.db")
TOK, KEY = "gate-tok-" + "x7" * 12, "fake-key-" + "q9" * 10
json.dump({"lugar": {"url": "http://172.24.0.9:8095", "token": TOK}, "vidpost": [{"token": KEY}], "web": {"repo": "a-very-long-repository-name"},
           "x": {"api_key": "$FROM_ENV_VARIABLE_NAME"}, "y": {"password": "short"}}, open(G, "w"))
def hist(*rows):
    if os.path.exists(DB):
        os.remove(DB)
    db = sqlite3.connect(DB); db.execute("create table messages (content text, tool_calls text)")
    db.executemany("insert into messages values (?, ?)", rows); db.commit(); db.close()
def run_hs():
    env = dict(os.environ, HS_GATEWAYS=G, HS_DB=DB)
    return subprocess.run([sys.executable, "-I", "-", "user50"], input=ab.HISTORY_SECRETS_PY, capture_output=True, text=True, env=env).stdout.strip()
hist(("hola", None), ("the repo is a-very-long-repository-name", None))
out = run_hs()
check("secrets in history: a clean history is ok; only token/key/password fields count (a repo name, a $VAR reference and a short value do not)",
      out, "CHECK secrets_in_history.user50 ok none of 2 secret(s) from its gateways.json in the history")
hist(("hola", None), ("calling the gate", json.dumps([{"function": {"arguments": json.dumps({"code": f"T='{TOK}'"})}}])), (f"key {KEY} and {TOK}", None))
out = run_hs()
check("secrets in history: a token inside a tool call's code and one in a message are found, counted, never printed",
      (out.startswith("CHECK secrets_in_history.user50 fail 2 of 2 secret(s)") and "in 2 message(s)" in out, TOK in out or KEY in out), (True, False))
os.remove(DB)
check("secrets in history: no history yet is ok", run_hs(), "CHECK secrets_in_history.user50 ok no history yet (2 secret(s) in gateways.json)")
# behind the credential proxy gateways.json holds only the stack's own token: the real ones are looked for from the proxy's env file
REALTOK = "real-gate-" + "z4" * 12
ENVP = os.path.join(tmp, "credproxy.env")
open(ENVP, "w").write(f"STACK_TOKEN=cp-{'s' * 30}\nUP_0123456789_URL=http://172.24.0.9:8700\nUP_0123456789_TOKEN={REALTOK}\n")
json.dump({"gates": {"g": {"url": "http://credproxy:8080/s/0123456789", "token": "cp-" + "s" * 30, "proxied": True}}}, open(G, "w"))
hist(("the gate token was " + REALTOK, None))
def run_hs_proxy():
    env = dict(os.environ, HS_GATEWAYS=G, HS_DB=DB, HS_PROXY_ENV=ENVP)
    return subprocess.run([sys.executable, "-I", "-", "user50"], input=ab.HISTORY_SECRETS_PY, capture_output=True, text=True, env=env).stdout.strip()
out = run_hs_proxy()
check("secrets in history: behind the credential proxy a real token in the history is still found (read from credproxy.env), never printed",
      (out.startswith("CHECK secrets_in_history.user50 fail 1 of 2 secret(s)"), REALTOK in out), (True, False))
os.remove(DB)
check("secrets in history: the loop mounts the proxy's folder read-only, user50's too",
      all(x in ab.DOCKER_HOST_SCRIPT for x in ('g=gateways-user50; c=credproxy;', 'c=stacks/$n/credproxy', '-v "$PWD/$c:/c:ro"')), True)
check("secrets in history: the loop runs it per stack in a throwaway container with read-only mounts and no network",
      all(x in ab.DOCKER_HOST_SCRIPT for x in ("secrets_in_history", "--network none", ":/p:ro", ":/g:ro", "<<'HSPY'")), True)
# ---- GPU requests that found no machine (telemetry gw, error no_host), last 24 h
import shutil, time
nh = tempfile.mkdtemp()
def nh_view(path, d):
    os.makedirs(os.path.dirname(f"{nh}/{path}"), exist_ok=True); json.dump(d, open(f"{nh}/{path}", "w"))
def nh_run(*rows):
    db = f"{nh}/t.db"
    if os.path.exists(db):
        os.remove(db)
    c = sqlite3.connect(db); c.execute("create table gw (stack text, ts real, gateway text, error text, down text)")
    c.executemany("insert into gw values (?,?,?,?,?)", rows); c.commit(); c.close()
    return subprocess.run([sys.executable, "-I", "-", db, nh], input=ab.NO_HOST_PY, capture_output=True, text=True).stdout.strip()
now = time.time()
nh_view("gateways-user50/gateways.json", {"image": [{"name": "a", "url": "u"}], "stt": [{"name": "v", "url": "u"}]})
nh_view("stacks/user80/gateways/gateways.json", {"image": [{"name": "a", "url": "u"}]})
nh_view("guests/prueba/gateways/gateways.json", {"stt": [{"name": "v", "url": "u"}]})
check("no_host: nothing in 24 h is ok (an older one does not count)", nh_run(("user50", now - 90000, "makevideo", "no_host", "")),
      "CHECK gpu_no_host ok no GPU request without a machine in 24 h")
check("no_host: a service no bot has any more fails (video gone for every bot)",
      nh_run(("user50", now - 60, "makevideo", "no_host", ""), ("user50", now - 30, "makevideo", "no_host", "")),
      "CHECK gpu_no_host fail makevideo: 2 request(s) of user50, and no bot has a video machine any more")
check("no_host: a service other bots have is 'not set up for this bot', ok", nh_run(("guest-prueba", now - 60, "image", "no_host", "")),
      "CHECK gpu_no_host ok image: 1 of guest-prueba (not set up for this bot)")
check("no_host: set up since is ok", nh_run(("user50", now - 60, "image", "no_host", "")),
      "CHECK gpu_no_host ok image: 1 of user50 before it was set up (set up since)")
check("no_host: machines tried and none answered fails; a cloud step (groq:no_key) is not a machine",
      (nh_run(("guest-prueba", now - 60, "stt", "no_host", "accel1-voz,groq:no_key")), nh_run(("guest-prueba", now - 60, "stt", "no_host", "groq:no_key"))),
      ("CHECK gpu_no_host fail stt: 1 request(s) of guest-prueba found no machine answering",
       "CHECK gpu_no_host ok stt: 1 of guest-prueba before it was set up (set up since)"))
check("no_host: an unreadable telemetry fails", subprocess.run([sys.executable, "-I", "-", f"{nh}/missing/x.db", nh], input=ab.NO_HOST_PY,
      capture_output=True, text=True).stdout.strip(), "CHECK gpu_no_host fail telemetry unreadable (OperationalError)")
check("no_host: the host script runs it", "<<'NHPY'" in ab.DOCKER_HOST_SCRIPT and "telemetry.db" in ab.DOCKER_HOST_SCRIPT, True)
shutil.rmtree(nh)
# ---- the firewall barrier (docker-user-fw active, DOCKER-USER drops guests to the private ranges and ends in drop)
import shutil as _sh, stat as _stt
_sc = ab.DOCKER_HOST_SCRIPT
FW_SH = _sc[_sc.index("# The barrier between the bots and the LAN"):_sc.index("fi\n", _sc.index("CHECK fw_barrier fail docker-user-fw")) + 3]
GOOD = """table ip filter {
	chain DOCKER-USER {
		ip saddr 172.28.3.0/24 ip daddr 192.0.2.10 tcp dport 8700 counter packets 0 bytes 0 return
		ip saddr 172.28.0.0/16 ip daddr 10.0.0.0/8 counter packets 0 bytes 0 drop
		ip saddr 172.28.0.0/16 ip daddr 172.16.0.0/12 counter packets 0 bytes 0 drop
		ip saddr 172.28.0.0/16 ip daddr 192.168.0.0/16 counter packets 0 bytes 0 drop
		counter packets 0 bytes 0 drop
	}
}
"""
def fw_run(unit, ruleset):
    d = tempfile.mkdtemp()
    stubs = {"systemctl": "#!/bin/sh\necho " + unit + "\n", "sudo": ('#!/bin/sh\ncat "$RULES"\n' if ruleset is not None else "#!/bin/sh\nexit 1\n")}
    for name, body in stubs.items():
        open(os.path.join(d, name), "w").write(body); os.chmod(os.path.join(d, name), 0o755)
    rf = os.path.join(d, "rules"); open(rf, "w").write(ruleset or "")
    out = subprocess.run(["bash", "-c", FW_SH], capture_output=True, text=True, env=dict(os.environ, PATH=d + ":/usr/bin:/bin", RULES=rf)).stdout.strip()
    _sh.rmtree(d)
    return out
check("fw_barrier: active, the three private-range drops and a final drop is ok", fw_run("active", GOOD).startswith("CHECK fw_barrier ok"), True)
check("fw_barrier: a failed unit fails even with the rules loaded", fw_run("failed", GOOD).startswith("CHECK fw_barrier fail docker-user-fw: failed"), True)
check("fw_barrier: a chain that ends in accept fails", fw_run("active", GOOD.replace("\t\tcounter packets 0 bytes 0 drop\n", "\t\tcounter packets 0 bytes 0 accept\n")).startswith("CHECK fw_barrier fail"), True)
check("fw_barrier: rules it cannot read fail (no silent ok)", fw_run("active", None).startswith("CHECK fw_barrier fail cannot read"), True)
# ---- offered but not served: a gated host needs the container, a host without a gate needs the port; asleep never fails
M = {"hosts": {"g": {"addr": "a", "gated": True, "svc": {"image": 1, "upscale": 2, "llm": 3}},
               "pc": {"addr": "b", "gated": False, "svc": {"upscale": 4, "transcode": 5}},
               "zz": {"addr": "c", "gated": True, "svc": {"video": 6}}},
     "stacks": {"one": {"gpu": ["g", "pc"], "voice": [], "gpu_only": {}}, "two": {"gpu": ["pc"], "voice": [], "gpu_only": {}},
                "lim": {"gpu": ["g"], "voice": [], "gpu_only": {"g": ["image"]}}, "far": {"gpu": ["zz"], "voice": [], "gpu_only": {}}}}
gaps = ab.offered_gaps(M, {"g": {"imggen", "llm"}, "pc": {"upscale": False, "transcode": True}, "zz": None})
st = {(h, s): (b, x) for h, s, b, x in gaps}
check("offered: a gated host's service is there when its container exists, missing when not",
      (st[("g", "image")][1], st[("g", "upscale")][1]), ("ok", "missing"))
check("offered: gpu_only limits who is offered what", st[("g", "image")][0], ["lim", "one"])
check("offered: a host without a gate is judged by its port", (st[("pc", "upscale")][1], st[("pc", "transcode")][1]), ("missing", "ok"))
check("offered: a host not looked at (asleep) is unknown", st[("zz", "video")][1], "unknown")
check("offered: uncovered = bots with no host serving it; a sleeping host never makes a failure",
      ab.uncovered(gaps), {"upscale": ["one", "two"]})
# ---- the guest chat check waits for /health even when the guest looks running (a boot the waker is putting to sleep), restarts it if it stops
import inspect
src = inspect.getsource(ab.run_pass)
gs = src[src.index("guest-prueba.recreate.lock"):src.index("parse_lines(out, p, \"guest\")")]
check("guest chat: /health is always waited for, and a stopped guest is started again inside the wait loop",
      ("for i in $(seq 1 60); do [ \"$(docker inspect" in gs and "|| docker start guest-prueba" in gs and "{ up=1; break; }" in gs), True)
check("guest chat: a guest that never answers /health and a busy lock are named, not reported as 'no answer in N ms'",
      ("did not answer /health" in gs and "lock stayed busy" in gs), True)
# ---- a Docker host asleep by design is "not checked", never a failure; anything else (awake, no answer, no WAKE_URL) is checked
est = lambda body, code=200: (lambda url: (code, body.encode()))
cw = {"WAKE_URL": "http://w:8090"}
check("asleep per the wake service: not checked", ab.docker_host_asleep(cw, est('{"hv4": {"despierta": false}}')), True)
check("awake: checked", ab.docker_host_asleep(cw, est('{"hv4": {"despierta": true}}')), False)
check("wake service down or odd answer: checked (a real failure stays a failure)",
      (ab.docker_host_asleep(cw, est("", 0)), ab.docker_host_asleep(cw, est("not json"))), (False, False))
check("no WAKE_URL: checked", ab.docker_host_asleep({}, est('{"hv4": {"despierta": false}}')), False)
check("DOCKER_HOST_MACHINE from the settings (after_batch.env) names the host asked about",
      ab.docker_host_asleep(dict(cw, DOCKER_HOST_MACHINE="box"), est('{"box": {"despierta": false}}')), True)
check("the saved baseline keeps the results of checks not run this time", '"res": {**prev, **{n: list(v)' in open(ab.__file__).read(), True)
# ---- pipeline phase times (deploys.log) against ops/stage_expect.json: slow only when each of the last 2 deploys was over the threshold
row = ab.pipeline_stage()
check("stage_expect.json has the pipeline row with documented phases", (row or {}).get("e_by", {}).get("smoke"), 40)
def dep(n, smoke, build=24, recreate=(70, 80), total=300, failed_recreate=None):
    lines = [f"2026-11-0{n}T10:00:00+00:00 deploy-start id=d{n} build=r{n} delivery=registry",
             f"2026-11-0{n}T10:00:00+00:00 phase id=d{n} build=r{n} name=build secs={build}",
             f"2026-11-0{n}T10:01:00+00:00 phase id=d{n} build=r{n} name=smoke secs={smoke}"]
    lines += [f"2026-11-0{n}T10:02:00+00:00 phase id=d{n} build=r{n} name=recreate stack=s{i} secs={v} result=ok" for i, v in enumerate(recreate)]
    if failed_recreate:
        lines.append(f"2026-11-0{n}T10:02:00+00:00 phase id=d{n} build=r{n} name=recreate stack=sx secs={failed_recreate} result=awake")
    lines.append(f"2026-11-0{n}T10:03:00+00:00 phase id=d{n} build=r{n} name=total secs={total}")
    lines.append(f"2026-11-0{n}T10:03:00+00:00 rev=r{n} prev=x image=i host=h rc=0 id=d{n} total_s={total} pending=none")
    return lines
def phases(*deps_lines):
    f = os.path.join(tempfile.mkdtemp(), "deploys.log")
    open(f, "w").write("\n".join(l for d in deps_lines for l in d) + "\n")
    p = P()
    p.detail = {}
    p.add = lambda name, ok, detail="": (p.rows.append((name, bool(ok))), p.detail.__setitem__(name, detail))
    ab.check_pipeline_phases(p, path=f, row=row)
    return dict(p.rows), p.detail
res, det = phases(dep(1, 40), dep(2, 45))
check("two normal deploys: smoke and build ok; recreate still learning (no check)", res, {"slow.pipeline.build": True, "slow.pipeline.smoke": True})
res, _ = phases(dep(1, 40), dep(2, 400), dep(3, 41))
check("one slow smoke then a normal one: ok (needs 2 in a row)", res["slow.pipeline.smoke"], True)
res, det = phases(dep(1, 40), dep(2, 400), dep(3, 410))
check("two slow smokes in a row: FAIL with both times and the expected", (res["slow.pipeline.smoke"], "400 s, 410 s" in det["slow.pipeline.smoke"]
      and "expected 40 s (documented)" in det["slow.pipeline.smoke"]), (False, True))
res, _ = phases(dep(1, 40, build=400), dep(2, 40, build=420))
check("an uncached build is judged against its own E (not as a slow cached build)", (res.get("slow.pipeline.build_uncached"), "slow.pipeline.build" in res), (True, False))
res, det = phases(*[dep(i, 40) for i in range(1, 4)], dep(4, 40, total=900, recreate=(300, 310)), dep(5, 40, total=950, recreate=(320, 330, 700)))
check("learned phases: after 3 earlier deploys, a per-stack recreate twice over the learned median fails",
      (res.get("slow.pipeline.recreate"), "learned" in det.get("slow.pipeline.recreate", "")), (False, True))
check("total grows with how many stacks were recreated: not judged", "slow.pipeline.total" in res, False)
res, _ = phases(*[dep(i, 40) for i in range(1, 4)], dep(4, 40, failed_recreate=999), dep(5, 40, failed_recreate=999))
check("a recreate that was not done (awake) is not a time", res.get("slow.pipeline.recreate"), True)
p0 = P(); ab.check_pipeline_phases(p0, path="/nonexistent/deploys.log", row=row)
check("no deploys.log: no check, no crash", p0.rows, [])
check("no stage table: no checks", ab.pipeline_phase_checks([{"phases": [{"name": "smoke", "secs": "999"}]}] * 3, None), [])

# ---- unlocks (gpu-host/unlocks.py): this PC, the Docker host's lines, the GPU host's command
u = ab.load_unlocks()
p0 = P(); ab.check_unlocks_local(p0, {}, u, gather=lambda unit: {"unit_found": False})
check("unlocks here: a machine without the home model's unit says nothing", p0.rows, [])
pc = {"unit_found": True, "exec": "/x/llama-server -fa on -ub 1024 -b 2048 -c 81920 -np 2 -kvu", "llm_active": True,
      "gpu": {"name": "NVIDIA GeForce GTX 1070 Ti", "limit_w": 100.0, "driver": "550.163.01", "persistence": "Disabled", "pcie_gen": "3", "pcie_width": "16"},
      "cap_holders": 1, "cpu": {"governor": "schedutil", "boost": "1"}, "hw": None}
seen_unit = []
p0 = P(); ab.check_unlocks_local(p0, {"pc": {"llm_unit": "other.service"}}, u, gather=lambda unit: seen_unit.append(unit) or pc)
rows = dict(p0.rows)
check("unlocks here: unlock.pc.<item> checks, the unit name from the expected values; the cap from power_profiles.conf (GTX 1070 Ti llm 100 W)",
      (seen_unit, rows.get("unlock.pc.llm_cap"), rows.get("unlock.pc.llm_flags"), rows.get("unlock.pc.ram")), (["other.service"], True, False, True))
check("unlock names: an address is never a machine name", (ab.machine_name("192.0.2.7", "gpu"), ab.machine_name("box", "gpu"), ab.machine_name("", "hv4")),
      ("gpu", "box", "hv4"))
p0 = P(); ab.parse_lines("CHECK x ok y\nUNLOCK zram fail drift: off\nUNLOCK governor ok record: x\n", p0, "unlock.hv4", "UNLOCK")
check("UNLOCK lines parse into unlock.<machine>.<item>; CHECK lines are left to their own prefix", p0.rows, [("unlock.hv4.zram", False), ("unlock.hv4.governor", True)])
check("the Docker host's pass carries unlocks.py on stdin with the expected values", ("docker_host --expect-json \"$UNLOCKS_EXPECT\"" in ab.DOCKER_HOST_SCRIPT,
      "def judge_docker_host" in ab.DOCKER_HOST_SCRIPT), (True, True))
remote, stdin = ab.gpu_unlocks_cmd({"GPU_REPO": "/srv/the repo"}, {})
check("GPU host with GPU_REPO: its own checkout and host.env", (remote, stdin), ("cd '/srv/the repo' && python3 -I gpu-host/unlocks.py gpu_host", None))
remote, stdin = ab.gpu_unlocks_cmd({}, {"gpu_host": {"epp": "balance_performance"}})
given = ab.json.loads(ab.shlex.split(remote)[-1])
check("GPU host without GPU_REPO: unlocks.py on stdin, this repo's profiles, the expected values; service flags unknown (no host.env here)",
      (remote.startswith("python3 -I - gpu_host --expect-json "), "def judge_gpu_host" in stdin, given["services"],
       "[RTX 3060 Ti]" in given["profiles"], given["expect"]), (True, True, None, True, {"epp": "balance_performance"}))
check("expected values: the shipped example when BUILD_DIR has none", sorted(ab.unlock_expect(ab.UNLOCKS_EXAMPLE)), ["docker_host", "gpu_host", "pc"])
check("expected values: an unreadable file gives none, not a crash", ab.unlock_expect("/nonexistent/unlocks.json"), {})
check("the battery is not run while the Docker host sleeps (its guest lives there: no false FAIL)",
      ("dh_asleep = bool(conf.get(\"AIBRIDGE_HOST\")) and docker_host_asleep(conf)" in src, "if a.battery and LINK.gone(conf.get(\"AIBRIDGE_HOST\")):" in src), (True, True))
# ---- build age: BUILD lines in, checks and ops-bot alerts out
NOWB = 1_800_000_000
iso = lambda t: ab.datetime.datetime.fromtimestamp(t, ab.datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
H, D = 3600, 86400
out = "\n".join([
    "CHECK x ok y", "BUILDLATEST " + json.dumps({"img": "aaaaaaaaaaaa", "rev": "new1234"}),
    "BUILD " + json.dumps({"kind": "stack", "n": "fresh", "img": "aaaaaaaaaaaa", "latest": "aaaaaaaaaaaa", "rev": "new1234", "built": iso(NOWB - 2 * D),
                           "since": iso(NOWB - D), "running": False, "started": "0001-01-01T00:00:00Z", "pending_s": None, "canary": False}),
    "BUILD " + json.dumps({"kind": "stack", "n": "busy", "img": "bbbbbbbbbbbb", "latest": "aaaaaaaaaaaa", "rev": "old5678", "built": iso(NOWB - 9 * D),
                           "since": iso(NOWB - 9 * D), "running": True, "started": iso(NOWB - 3 * D), "pending_s": 30 * H, "canary": False}),
    "BUILD " + json.dumps({"kind": "stack", "n": "late", "img": "bbbbbbbbbbbb", "latest": "aaaaaaaaaaaa", "rev": "old5678", "built": iso(NOWB - 3 * D),
                           "since": iso(NOWB - 3 * D), "running": True, "started": iso(NOWB - H), "pending_s": 8 * H, "canary": False}),
    "BUILD " + json.dumps({"kind": "stack", "n": "pinned", "img": "cccccccccccc", "latest": "aaaaaaaaaaaa", "rev": "test999", "built": iso(NOWB - D),
                           "since": iso(NOWB - D), "running": True, "started": iso(NOWB - H), "pending_s": None, "canary": True}),
    "BUILD " + json.dumps({"kind": "place", "n": "busy", "img": "dddddddddddd", "tag": "bridgeai-place-steam:latest", "current": False, "built": iso(NOWB - 3 * D),
                           "since": iso(NOWB - 3 * D), "running": True, "started": iso(NOWB - 2 * D), "tag_built": iso(NOWB - 40 * H)}),
    "BUILD " + json.dumps({"kind": "place", "n": "closed", "img": "eeeeeeeeeeee", "tag": "bridgeai-place:latest", "current": False, "built": iso(NOWB - 3 * D),
                           "since": iso(NOWB - 3 * D), "running": False, "started": "0001-01-01T00:00:00Z", "tag_built": iso(NOWB - 10 * H)}),
    "BUILD not json"])
rows, latest = ab.build_rows(out)
check("build lines: parsed with epochs, docker's zero time is None, junk skipped", (len(rows), latest, rows[0]["started"], int(rows[0]["built"])),
      (6, ("aaaaaaaaaaaa", "new1234"), None, NOWB - 2 * D))
checks, alerts = ab.judge_builds(rows, NOWB, deployed="new1234", deployed_at=NOWB - 32 * H, commit_time=lambda rev: {"old5678": NOWB - 10 * D}.get(rev))
res = {n: ok for n, ok, _ in checks}
check("build checks: stacks under docker_host, places under gpu; old builds and reviews fail, a stack merely behind does not (stack.<n> says it)",
      res, {"docker_host.build.fresh": True, "docker_host.build.busy": False, "docker_host.build.late": False, "docker_host.build.pinned": True,
            "gpu.build.busy": False, "gpu.build.closed": False})
keys = sorted(k for k, _, _ in alerts)
check("build alerts: age by commit date (git) over 7 d, ONE age alert for all old stacks, a review for what is always in use, behind for the rest; "
      "canary never behind", keys, ["build-age:stacks", "build-behind:late", "build-behind:place-closed", "build-review:busy", "build-review:place-busy"])
txt = dict((k, t) for k, t, _ in alerts)
check("the one age alert names every old stack", ("2 stacks run a build older than 7 days" in txt["build-age:stacks"], "busy: build-old5678" in txt["build-age:stacks"],
      "late: build-old5678" in txt["build-age:stacks"]), (True, True, True))
check("the review proposes: tell the person, a window, recreate when idle; nothing on its own",
      all(x in txt["build-review:busy"] for x in ("1. tell the person", "2. a scheduled window", "ops/recreate_hermes.sh busy", "Nothing is done on its own")), True)
check("a place's review and behind name the recreate on the GPU host", ("bridgeai-place recreate busy" in txt["build-review:place-busy"],
      "bridgeai-place recreate closed" in txt["build-behind:place-closed"]), (True, True))
check("quiet times: age a day, behind 6 h, review a week", sorted({k.split(":")[0]: q for k, _, q in alerts}.items()),
      [("build-age", 86400), ("build-behind", 21600), ("build-review", 604800)])
c2, a2 = ab.judge_builds([dict(rows[2], pending_s=2 * H)], NOWB, deployed="new1234", deployed_at=NOWB - 2 * H)
check("behind for less than BEHIND_H: no alert yet", [k for k, _, _ in a2 if k.startswith("build-behind")], [])
c3, a3 = ab.judge_builds([dict(rows[1], rev=None)], NOWB, deployed="new1234", deployed_at=NOWB - 32 * H)
check("no build tag: behind by image id against latest, age by build time", sorted(k for k, _, _ in a3), ["build-age:stacks", "build-review:busy"])
c4, a4 = ab.judge_builds([dict(rows[1], update_failed=True)], NOWB, deployed="new1234", deployed_at=NOWB - 32 * H)
check("an update the waker tried and failed is not 'in use the whole time': behind, no review (the waker alerted the failure)",
      sorted(k for k, _, _ in a4 if not k.startswith("build-age")), ["build-behind:busy"])
ct = {"old5678": NOWB - 10 * D, "new1234": NOWB - 2 * D, "next999": NOWB - H}.get
c5, a5 = ab.judge_builds([dict(rows[2], n="guest-prueba", rev="next999", pending_s=None)], NOWB, deployed="new1234", deployed_at=NOWB - 32 * H, commit_time=ct)
check("a stack on a NEWER build than DEPLOYED (a guest after a failed deploy) is not behind", ([k for k, _, _ in a5], c5[0][1], "behind" in c5[0][2]),
      ([], True, False))
c6, a6 = ab.judge_builds([dict(rows[2], rev="old5678", pending_s=None)], NOWB, deployed="new1234", deployed_at=NOWB - 32 * H, commit_time=ct)
check("an older rev than DEPLOYED is still behind", [k for k, _, _ in a6], ["build-behind:late", "build-age:stacks"])
sent = []
def fake_ssh(target, script, alias=None, timeout=60, stdin=None):
    sent.append((target, script, json.loads(stdin))); return 0, "", ""
check("alerts go through notify on the Docker host, with the units checked (for the resolves)",
      (ab.send_build_alerts({"AIBRIDGE_HOST": "u@h"}, alerts, {"busy", "place-busy"}, run=fake_ssh), sent[0][0], sent[0][1].startswith("python3 -I -c "),
       sent[0][2]["checked"], len(sent[0][2]["alerts"])), (True, "u@h", True, ["busy", "place-busy"], 5))
check("no Docker host configured or nothing checked: nothing sent", (ab.send_build_alerts({}, alerts, {"x"}, run=fake_ssh),
      ab.send_build_alerts({"AIBRIDGE_HOST": "u@h"}, [], set(), run=fake_ssh), len(sent)), (False, False, 1))
# the remote resolve step: a fake notify module, run the same code
nd = tempfile.mkdtemp(); os.makedirs(os.path.join(nd, "aibridge", "ops", "lib"))
open(os.path.join(nd, "aibridge", "ops", "lib", "notify.py"), "w").write(
    "import json\nLOG=[]\ndef alert(k,t,quiet=0): LOG.append(('alert',k))\ndef resolve(k,t=None): LOG.append(('resolve',k))\n"
    "def active(p=''): return [k for k in ('build-age:busy','build-age:fixed','build-behind:place-gone','other:x') if k.startswith(p)]\n"
    "import atexit\natexit.register(lambda: print(json.dumps(LOG)))\n")
r = subprocess.run([sys.executable, "-I", "-c", ab.NOTIFY_PY], input=json.dumps({"alerts": [["build-age:busy", "t", 60]], "checked": ["busy", "fixed"]}),
                   capture_output=True, text=True, env={**os.environ, "HOME": nd})
check("remote step: alerts sent; a unit checked and fine is resolved; one not checked this pass keeps its alert",
      json.loads(r.stdout.strip().splitlines()[-1]), [["alert", "build-age:busy"], ["resolve", "build-age:fixed"]])
check("the Docker host pass reads the waker's failed-update mark", '"update_failed": failed' in ab.DOCKER_HOST_SCRIPT and "update_alerted" in ab.DOCKER_HOST_SCRIPT, True)
check("the GPU host pass takes a place's tag from .Config.Image (docker ps shows a bare id once the tag moved)",
      ("{{.Config.Image}}" in ab.GPU_SCRIPT, '"{{.Names}}|{{.Image}}"' in ab.GPU_SCRIPT), (True, False))
check("main resolves the per-kind age alert only for a kind checked this pass", "checked |= {AGE_UNIT[" in src, True)
check("the Docker host and GPU host passes print the BUILD lines", ("BUILDLATEST" in ab.DOCKER_HOST_SCRIPT, '"kind": "place"' in ab.GPU_SCRIPT), (True, True))

# ---- Bot API folder readable by the agent's uid/gids (a throwaway container, never the stack's own; the folder's name is the bot token)
import stat
check("mask_token: anything shaped digits:characters goes, other text stays",
      (ab.mask_token("bot 123456789:AAH-secret_Tok3n and 7:x y"), ab.mask_token("no token here, 12 stacks"), ab.mask_token(None)),
      ("bot <masked> and <masked> y", "no token here, 12 stacks", "None"))
tg = tempfile.mkdtemp()
TGTOK = "123456789:AAH-secretTOKEN_value9"
bindir = os.path.join(tg, "bin"); os.makedirs(bindir)
open(os.path.join(bindir, "docker"), "w").write(
    "#!/usr/bin/env python3\nimport os, sys\n"
    "open(os.environ['FAKE_DOCKER_LOG'], 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
    "if sys.argv[1] != 'run':\n    sys.exit(97)\n"
    "d = [a.split(':/var/lib')[0] for a in sys.argv if ':/var/lib/telegram-bot-api:ro' in a][0]\n"
    "if os.path.exists(os.path.join(d, '.broken-docker')):\n    sys.exit(125)\n"
    "subs = [x for x in os.listdir(d) if os.path.isdir(os.path.join(d, x))]\n"
    "bad = len(subs) if os.path.exists(os.path.join(d, '.unreadable')) else 0\n"
    "print('%d %d' % (len(subs), bad))\n")
os.chmod(os.path.join(bindir, "docker"), 0o755)
def stack(name, root=None, api=True, marker=True, gid=None, folders=(TGTOK,), unreadable=False):
    root = root or os.path.join(tg, "stacks", name)
    os.makedirs(root, exist_ok=True)
    if marker:
        open(os.path.join(root, "nonroot"), "w").close()
    if gid:
        open(os.path.join(root, ".env"), "w").write(f"LAN_IP=1\nSTACK_SHARED_GID={gid}\n")
    if folders is not None:
        data = os.path.join(root, "telegram-bot-api-data"); os.makedirs(data)
        for f in folders:
            os.makedirs(os.path.join(data, f))
        if unreadable:
            open(os.path.join(data, ".unreadable"), "w").close()
    return {"name": name, **({"telegram_api": f"stack-{name}-telegram-bot-api", "telegram_api_port": 8081} if api else {})}
os.makedirs(os.path.join(tg, "ops", "wake"))
reg = [stack("user50", root=tg, api=False, gid="10002"),            # the main stack: no registry entry, but its folder is in ~/aibridge
       stack("user20", gid="10002", unreadable=True),               # unprivileged agent, folder not listable
       stack("user10", marker=False),                               # still root
       stack("user70", api=False, folders=None),                    # no local Bot API
       stack("user40", gid="10002", folders=(TGTOK, "9" * 9 + ":" + "b" * 20, "temp"))]
json.dump({"stacks": reg}, open(os.path.join(tg, "ops", "wake", "stacks.json"), "w"))
tglog = os.path.join(tg, "docker.log")
r = subprocess.run([sys.executable, "-I", "-"], input=ab.TGAPI_READ_PY, capture_output=True, text=True, cwd=tg,
                   env={**os.environ, "PATH": bindir + os.pathsep + os.environ["PATH"], "FAKE_DOCKER_LOG": tglog})
lines = {l.split()[1]: l for l in r.stdout.splitlines() if l.startswith("CHECK ")}
check("Bot API read: one line per stack that has a local Bot API (the main stack by its folder); a stack without one is skipped",
      sorted(lines), ["tgapi_read.user10", "tgapi_read.user20", "tgapi_read.user40", "tgapi_read.user50"])
check("Bot API read: a readable folder passes", (" ok " in lines["tgapi_read.user40"], "lists all 3 folder(s)" in lines["tgapi_read.user40"],
      " ok " in lines["tgapi_read.user50"]), (True, True, True))
check("Bot API read: an unreadable folder fails, with the uid, the groups and the count, no name",
      (" fail " in lines["tgapi_read.user20"], "uid 10001 (groups 10001 and 10002) cannot list 1 of 1 folder(s)" in lines["tgapi_read.user20"]), (True, True))
check("Bot API read: an agent still running as root passes as root, not as a failure",
      (" ok " in lines["tgapi_read.user10"], "runs as root" in lines["tgapi_read.user10"]), (True, True))
check("Bot API read: the bot token (the folder's name) is in no line", (TGTOK in r.stdout, "9" * 9 + ":" in r.stdout, TGTOK in r.stderr, "<masked>" in r.stdout), (False, False, False, False))
calls = open(tglog).read().splitlines()
check("Bot API read: only throwaway `docker run` containers, one per stack that is not root; agent uid:gid, group 10002, no network, no caps, data read-only; no start or exec",
      (len(calls), all(c.startswith("run --rm --network none --cap-drop ALL ") for c in calls), all("--user 10001:10001" in c for c in calls),
       sum("--group-add 10002" in c for c in calls), all(":/var/lib/telegram-bot-api:ro" in c and "--entrypoint sh aibridge-hermes-agent:latest" in c for c in calls),
       any(w in c.split() for c in calls for w in ("exec", "start"))), (3, True, True, 3, True, False))
check("Bot API read: the script run in the container lists the folder as the agent does (readable, searchable, listed)",
      all(x in ab.TGAPI_READ_PY for x in ('test -r "$f"', 'test -x "$f"', 'ls "$f" >/dev/null')), True)
# a stack whose folder lists but docker cannot run: a failure that says so (the check could not look), never a pass
open(os.path.join(tg, "stacks", "user20", "telegram-bot-api-data", ".broken-docker"), "w").close()
r2 = subprocess.run([sys.executable, "-I", "-"], input=ab.TGAPI_READ_PY, capture_output=True, text=True, cwd=tg,
                    env={**os.environ, "PATH": bindir + os.pathsep + os.environ["PATH"], "FAKE_DOCKER_LOG": tglog})
check("Bot API read: a container that did not run is a failure that says the check could not look",
      next(l for l in r2.stdout.splitlines() if "user20" in l).count("could not look"), 1)
# the host side: runs the script through ssh, masks again, one table row per line
asked = []
def tg_ssh(target, script, alias=None, timeout=60, stdin=None):
    asked.append((target, script)); return 0, f"CHECK tgapi_read.x fail folder {TGTOK} cannot be listed\nCHECK tgapi_read.y ok uid 10001 lists 2\nnoise\n", ""
pt = ab.Pass()
import io, contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    ab.check_tgapi_read({"AIBRIDGE_HOST": "u@h"}, pt, run=tg_ssh)
check("Bot API read: host side adds one check per line, masked in the table and in the printed output",
      (sorted(pt.res), pt.res["tgapi_read.x"], TGTOK in buf.getvalue(), TGTOK in repr(pt.res), asked[0][0], "python3 -I -" in asked[0][1]),
      (["tgapi_read.x", "tgapi_read.y"], (False, "folder <masked> cannot be listed"), False, False, "u@h", True))
pt = ab.Pass()
with contextlib.redirect_stdout(io.StringIO()):
    ab.check_tgapi_read({"AIBRIDGE_HOST": "u@h"}, pt, run=lambda *a, **k: (255, "", "ssh: no route"))
check("Bot API read: a host that cannot run it is one failing check, not a silent pass", pt.res, {"tgapi_read.run": (False, "the check did not run on the Docker host (rc 255)")})
key, words = ab.FEATURE_OF["tgapi_read"]
check("Bot API read: a failure means the person-facing feature 'voice', in plain words, with its Spanish draft",
      (key, "Telegram" in words and words.startswith(ab.L.data("ops.after_batch_selftest", "en")["voice_draft_start"]),
       ab.L.tr(words, "es").startswith(ab.L.data("ops.after_batch_selftest", "es")["voice_draft_start"])), ("voice", True, True))
check("main runs the Bot API check against the Docker host on every pass (not only after a deploy)",
      "check_tgapi_read(conf, p)" in src and src.index("check_tgapi_read(conf, p)") < src.index("dep = last_deploy()", src.index("check_tgapi_read(conf, p)") - 400), True)

# ---- an incomplete pass (a host asleep at the start or gone partway) is never evidence and never replaces the baseline
import contextlib, io, json, tempfile
check("link_lost: ssh's exit 255 and our timeout (124) are a host that did not answer; a remote command's own codes are not",
      [ab.link_lost(rc) for rc in (0, 1, 2, 124, 255)], [False, False, False, True, True])
lk = ab.HostLink()
lk.note("h", 255, "")
check("HostLink: a first failure with no sign of sleep is not 'gone' (a genuine failure, as today)", lk.gone("h"), False)
lk.note("h", 0, "ok"); lk.note("h", 255, "")
check("HostLink: a failure after it answered is gone", (lk.gone("h"), lk.gone("other")), (True, False))
lk = ab.HostLink(); lk.note("h", 255, "CHECK a ok\n")
check("HostLink: a connection that spoke and then died is gone", lk.gone("h"), True)
lk = ab.HostLink(); lk.probe = lambda t: True; lk.note("h", 255, "")
check("HostLink: a first failure while the wake service says asleep is gone", lk.gone("h"), True)

PASS_MAIN = "CHECK waker ok active\nCHECK disk ok 90 GB free\n"
PASS_BASE = {"at": 1, "res": {"docker_host.ssh": [True, ""], "docker_host.waker": [True, "active"], "docker_host.disk": [True, "x"],
                              "tgapi_read.x": [True, "fine"], "wake_service": [True, ""], "gpu.gate": [False, "old failure"]}}


def pass_run(ssh_for, wake_for, args=()):
    """Runs ab.main() offline: fake ssh transport (ssh_for(n, target, script, stdin) -> (rc, out, err), n = calls so far), fake wake
    service (wake_for(n) -> JSON text of /estado), every other check stubbed. Returns (rc, output, baseline bytes before, after, ssh calls)."""
    d = tempfile.mkdtemp()
    state = os.path.join(d, "out", "after-batch.json")
    os.makedirs(os.path.dirname(state))
    open(state, "w").write(json.dumps(PASS_BASE, indent=1))
    before = open(state, "rb").read()
    calls, hits = [], [0]
    def raw(target, script, alias=None, timeout=60, stdin=None):
        calls.append((target, script if stdin is None else stdin))
        return ssh_for(len(calls), target, script, stdin)
    def fake_http(url, timeout=5, ctx=None):
        hits[0] += 1
        return 200, wake_for(hits[0]).encode()
    saved = {k: getattr(ab, k) for k in ("STATE", "BUILD_DIR", "settings", "ssh_raw", "http", "check_unlocks_local", "check_pipeline_phases",
                                          "check_design", "check_door", "prompt_budget_lines", "last_deploy", "unlock_expect")}
    ab.STATE, ab.BUILD_DIR = state, d
    ab.settings = lambda: {"AIBRIDGE_HOST": "u@h", "WAKE_URL": "http://wake.invalid/despertar"}
    ab.ssh_raw, ab.http = raw, fake_http
    ab.check_unlocks_local = ab.check_pipeline_phases = ab.check_design = ab.check_door = lambda *a, **k: None
    ab.prompt_budget_lines, ab.last_deploy, ab.unlock_expect = (lambda: []), (lambda *a, **k: None), (lambda *a, **k: {})
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            rc = ab.main(list(args))
    finally:
        for k, v in saved.items():
            setattr(ab, k, v)
    return rc, buf.getvalue(), before, open(state, "rb").read(), calls


def pass_ssh(lose_from=None):
    """Answers every call like the Docker host does until call number `lose_from`, then like a host that fell asleep."""
    def f(n, target, script, stdin):
        if lose_from is not None and n >= lose_from:
            return 255, "", "ssh: connect to host h port 22: No route to host"
        if stdin == ab.OFFERED_PY:
            return 0, json.dumps({"hosts": {}, "stacks": {}}), ""
        if "TGPY" in script:
            return 0, "CHECK tgapi_read.x ok uid 10001 lists all 1 folder(s)\n", ""
        if stdin and stdin == open(ab.INGRESS_PY).read():
            return 0, "CHECK ingress.declared ok 1 entries\nCHECK ingress.listen ok 2 open, all declared\n", ""
        return 0, PASS_MAIN, ""
    return f


awake = lambda n: '{"hv4": {"despierta": true}}'
rc, out, before, after, calls = pass_run(pass_ssh(), awake)
check("complete pass: exit 0, baseline written as before (new results in, the old ones kept)",
      (rc, after != before, json.loads(after)["res"]["docker_host.waker"], "gpu.gate" in json.loads(after)["res"], "INCOMPLETE" in out, len(calls)),
      (0, True, [True, "active"], True, False, 4))

rc, out, before, after, calls = pass_run(pass_ssh(lose_from=2), awake)
check("incomplete pass: host gone after the first check: INCOMPLETE, exit 3, baseline byte-identical",
      (rc, after == before, "INCOMPLETE: hv4 went away during the pass" in out), (3, True, True))
check("incomplete pass: host gone: no NEW, no STILL, no summary of a compared pass; the failed tgapi/offered runs are 'not run', not failures",
      ("NEW (probably" in out, "STILL failing" in out, " checks in " in out, "FAIL  tgapi_read.run" in out), (False, False, False, True))
ran = next(l for l in out.splitlines() if l.startswith("  checks that ran")); notrun = next(l for l in out.splitlines() if l.startswith("  checks that did not run"))
check("incomplete pass: host gone: the checks that did run are listed, and those that could not (incl. the baseline's of that host) are not run",
      ("docker_host.waker" in ran and "docker_host.disk" in ran, "docker_host.ssh" in ran, "tgapi_read.run" in notrun, "tgapi_read.x" in notrun,
       "offered.read" in notrun, "tgapi_read" in ran, "wake_service" in ran),
      (True, True, True, True, True, False, True))
check("incomplete pass: host gone: the calls after the loss were not tried (one real attempt after the answered one for tgapi, none for offered)",
      len(calls), 2)

rc, out, before, after, calls = pass_run(pass_ssh(), lambda n: '{"hv4": {"despierta": false}}')
check("incomplete pass: host asleep from the start: INCOMPLETE, exit 3, nothing ran on it, baseline byte-identical",
      (rc, after == before, calls, "INCOMPLETE: hv4 went away during the pass (asleep at the start)" in out, "NEW (probably" in out),
      (3, True, [], True, False))
notrun = next(l for l in out.splitlines() if l.startswith("  checks that did not run"))
check("incomplete pass: host asleep from the start: its baseline checks are listed as not run (docker_host.ssh is not a failure)",
      ("docker_host.waker" in notrun, "tgapi_read.x" in notrun, "docker_host.ssh" in notrun, "FAIL  docker_host" in out), (True, True, True, False))

# the wake service is asked again on a first failure: the host fell asleep during the very first call
asked = []
def sleepy(n):
    asked.append(n)
    return '{"hv4": {"despierta": true}}' if n == 1 else '{"hv4": {"despierta": false}}'
rc, out, before, after, calls = pass_run(pass_ssh(lose_from=1), sleepy)
check("incomplete pass: the first ssh fails and the wake service now says asleep: INCOMPLETE, docker_host.ssh is 'not run' (not a failure), baseline untouched",
      (rc, after == before, "NOT RUN  docker_host.ssh" in out, "NEW (probably" in out), (3, True, True, False))

# a host that is awake per the wake service and fails its very first ssh is a genuine failure, exactly as before
rc, out, before, after, calls = pass_run(pass_ssh(lose_from=1), awake)
check("incomplete pass: a first ssh failure while the wake service says awake stays a real failure (NEW, exit 1, baseline written)",
      (rc, after != before, "NEW (probably this batch): docker_host.ssh" in out, "INCOMPLETE" in out), (1, True, True, False))

# ---- telemetry: a run in progress has no exit time; it is judged by its start, not by "today 00:00"
import datetime as _dt
TEL_SH = _sc[_sc.index("# telemetry (and its Zabbix push)"):_sc.index("# the keys page of every awake stack")]
def tel_run(state, exit_ago, start_ago, journal=""):   # minutes ago, None = systemd prints an empty value
    d = tempfile.mkdtemp()
    at = lambda m: "" if m is None else (_dt.datetime.now() - _dt.timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S")
    fake = ('#!/bin/sh\ncase "$*" in\n  *Result*) echo success ;;\n  *ActiveState*) echo "$ST" ;;\n'
            '  *ExecMainExitTimestamp*) echo "$EX" ;;\n  *ExecMainStartTimestamp*) echo "$BEG" ;;\nesac\n')
    for name, body in (("systemctl", fake), ("journalctl", '#!/bin/sh\nprintf "%s\\n" "$JOURNAL"\n')):
        open(os.path.join(d, name), "w").write(body); os.chmod(os.path.join(d, name), 0o755)
    out = subprocess.run(["bash", "-c", TEL_SH], capture_output=True, text=True,
                         env=dict(os.environ, PATH=d + ":/usr/bin:/bin", ST=state, EX=at(exit_ago), BEG=at(start_ago), JOURNAL=journal)).stdout.strip()
    _sh.rmtree(d)
    return out.split(" last run")[0]
FAILED_RUN = "telemetry.service: Failed with result 'exit-code'."
DONE_RUN = "Finished telemetry.service - telemetry."
check("telemetry: finished 3 min ago", tel_run("inactive", 3, 4), "CHECK telemetry ok")
check("telemetry: running right now (no exit time)", tel_run("activating", None, 1, DONE_RUN), "CHECK telemetry ok")
check("telemetry: running, but the run before it failed", tel_run("activating", None, 1, DONE_RUN + "\n" + FAILED_RUN).split(" result")[0],
      "CHECK telemetry fail")
check("telemetry: running, an old failure followed by a good run", tel_run("activating", None, 1, FAILED_RUN + "\n" + DONE_RUN), "CHECK telemetry ok")
check("telemetry: a run stuck for 40 min fails", tel_run("activating", None, 40), "CHECK telemetry fail result=success")
check("telemetry: never ran", tel_run("inactive", None, None), "CHECK telemetry fail result=success")

# ---- each bot's skills are compared with the list of the image its own container runs; the detector stays the newest image's
INV_SH = _sc[_sc.index("if [ -f ops/bot_inventory.py ]; then"):_sc.index("fi\n", _sc.index("--aggregate \"$invd\"")) + 3]
def inv_runs():
    d = tempfile.mkdtemp()
    for sub_dir in ("bin", "ops/wake", "stacks/old/persist", "stacks/gone/persist"):
        os.makedirs(os.path.join(d, sub_dir))
    open(os.path.join(d, "ops/bot_inventory.py"), "w").write("")
    open(os.path.join(d, "ops/wake/stacks.json"), "w").write(json.dumps({"stacks": [{"name": "old"}, {"name": "gone", "brain": "stack-gone-hermes"}]}))
    fake = ('#!/bin/sh\nif [ "$1" = inspect ]; then case "$*" in *stack-old-hermes) echo sha256:previous ;; *) echo; exit 1 ;; esac; exit 0; fi\n'
            'cat >/dev/null\n'                                    # like a docker that eats stdin: the loop must keep its own input
            'case "$*" in *"--entrypoint cat"*) echo "{}"; exit 0 ;; esac\n'
            'img=; for a in "$@"; do case "$a" in sha256:*|aibridge-hermes-agent:*) img=$a ;; esac; done\n'
            'case "$*" in *INV_IMAGE_SKILLS*) echo "$img own-list" ;; *) echo "$img default-list" ;; esac >> "$RUNS"\n')
    open(os.path.join(d, "bin/docker"), "w").write(fake); os.chmod(os.path.join(d, "bin/docker"), 0o755)
    runs = os.path.join(d, "runs")
    subprocess.run(["bash", "-c", INV_SH], capture_output=True, text=True, cwd=d,
                   env=dict(os.environ, PATH=os.path.join(d, "bin") + ":/usr/bin:/bin", RUNS=runs))
    out = open(runs).read().splitlines() if os.path.exists(runs) else []
    _sh.rmtree(d)
    return out
check("inventory: the newest detector, with the container's own skill list", inv_runs(),
      ["aibridge-hermes-agent:latest own-list", "aibridge-hermes-agent:latest default-list"])

# the keys page asks the web UI who is calling before it answers: the probe must wait longer than that question may take
import re as _re
_root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
_probe = _re.search(r"curl -s -m(\d+) [^\n]*:8700/keys/", open(os.path.join(_root, "ops", "after_batch.py"), encoding="utf-8").read())
_ask = _re.search(r"/api/v1/auths/.*?urlopen\(req, timeout=(\d+)\)", open(os.path.join(_root, "keys_server.py"), encoding="utf-8").read(), _re.S)
check("keys page: the probe waits longer than the server's question to the web UI", int(_probe[1]) > int(_ask[1]), True)

if fails:
    print("after_batch_selftest: FAIL\n  " + "\n  ".join(fails))
    sys.exit(1)
print("after_batch_selftest: all ok")
