#!/usr/bin/env python3
"""Offline test of the faster path from a commit to the stacks (ops/pipeline.sh, PIPELINE.md "Prepare: the battery beside the build"):

  * `prepare` runs build, smoke and guest WHILE the test battery of the same tree runs; smoke is told to leave the selftests to it; a failed
    battery discards the build (its files in BUILD_DIR/out, guest prueba back on latest) and nothing is deployed;
  * the deploy stage refuses to start before the battery passed for this tree (before deploy_ops.sh, before any deploys.log line);
  * the deploy does not recreate guest prueba a second time when the guest stage already booted this build on it;
  * the recreate limits (DEPLOY_MAX_INFLIGHT, DEPLOY_LOAD_PER_CPU) are on the deploy's lines in deploys.log;
  * a deploy (image and hosts-only) refuses when HEAD does not contain the commit of the build production runs (BUILD_DIR/out/DEPLOYED),
    unless ALLOW_OLDER_THAN_DEPLOYED=1 says the rollback is on purpose;
  * ops/lib/ssh_mux.sh: one shared ssh connection, private, closed at the end, never required.
No Docker, no network, no ssh: a fake `ssh` runs the commands on a fake home, a fake `docker` keeps tags and containers in a JSON file, and the
stages `prepare` runs are a stub (PIPELINE_SELF). Run from anywhere: python3 -I ops/pipeline_overlap_selftest.py
"""
import json, os, shutil, stat, subprocess, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
OPS = os.path.dirname(os.path.abspath(__file__))
ok = True
def chk(cond, what, extra=""):
    global ok; ok &= bool(cond); print(("ok   " if cond else "FAIL ") + what + ("" if cond else "\n     " + str(extra)[-1500:]), flush=True)

tmp = tempfile.mkdtemp()
HOME, BIN, STATE, LOG = (os.path.join(tmp, n) for n in ("home", "bin", "docker.json", "calls.log"))
AB = os.path.join(HOME, "aibridge"); BUILD = os.path.join(tmp, "build"); OUT = os.path.join(BUILD, "out")
for d in (BIN, OUT, os.path.join(AB, "ops", "wake"), os.path.join(AB, "guests", "prueba")):
    os.makedirs(d, exist_ok=True)
OLD, NEW = "sha256:" + "1" * 64, "sha256:" + "2" * 64

FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_LOG"], "a").write("docker " + " ".join(a) + "\n")
st = json.load(open(os.environ["FAKE_STATE"]))
if a[:2] == ["image", "inspect"]:
    ids = [st["tags"].get(r) for r in a[4:]]
    if None in ids: sys.exit(1)
    print("\n".join(ids)); sys.exit(0)
if a[0] == "inspect":
    c = st["containers"].get(a[-1])
    if not c: sys.exit(1)
    print(c); sys.exit(0)
sys.exit(0)   # compose and the rest: logged only
'''
FAKE_SSH = r'''#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
while a and a[0].startswith("-"):
    if a.pop(0) in ("-o", "-p", "-i", "-l", "-F", "-S", "-O"):
        a.pop(0)
rest = a[1:]
down = os.environ.get("FAKE_SSH_DOWN")   # a file with how many ssh calls still fail like a sleeping host (-1: all of them)
if down and os.path.exists(down):
    n = int(open(down).read() or 0)
    if n != 0:
        if n > 0: open(down, "w").write(str(n - 1))
        open(os.environ["FAKE_LOG"], "a").write("ssh-down " + " ".join(rest)[:200].replace("\n", " ") + "\n")
        sys.stderr.write("ssh: connect to host: No route to host\n"); sys.exit(255)
open(os.environ["FAKE_LOG"], "a").write("ssh " + " ".join(rest)[:200].replace("\n", " ") + "\n")
if not rest: sys.exit(0)
os.chdir(os.environ["HOME"])
os.execvp("bash", ["bash"] + rest[1:] if rest[0] == "bash" else ["bash", "-c", " ".join(rest)])
'''
# the wake service: logs the URL asked, answers FAKE_CURL_BODY (exit FAKE_CURL_RC); FAKE_CURL_UP_AFTER=N makes the host answer after N more ssh calls
FAKE_CURL = r'''#!/usr/bin/env python3
import os, sys
open(os.environ["FAKE_LOG"], "a").write("curl " + sys.argv[-1] + "\n")
if os.environ.get("FAKE_CURL_UP_AFTER") and os.environ.get("FAKE_SSH_DOWN"): open(os.environ["FAKE_SSH_DOWN"], "w").write(os.environ["FAKE_CURL_UP_AFTER"])
sys.stdout.write(os.environ.get("FAKE_CURL_BODY", "{}")); sys.exit(int(os.environ.get("FAKE_CURL_RC", "0")))
'''
for name, body in (("docker", FAKE_DOCKER), ("ssh", FAKE_SSH), ("curl", FAKE_CURL)):
    p = os.path.join(BIN, name); open(p, "w").write(body); os.chmod(p, 0o755)
# the Docker host's recreate script: only says it ran (exit FAKE_RECREATE_RC)
open(os.path.join(AB, "ops", "recreate_hermes.sh"), "w").write('#!/bin/bash\necho "recreate $1" >> "$FAKE_LOG"; exit "${FAKE_RECREATE_RC:-0}"\n')
os.chmod(os.path.join(AB, "ops", "recreate_hermes.sh"), 0o755)

# ---- the sandbox repo: the real pipeline and its helpers, stubs for what it runs
sb = os.path.join(tmp, "sandbox"); os.makedirs(os.path.join(sb, "ops", "lib"))
for f in ("pipeline.sh", "deploy_log.py", "deploy_sched.py", "lib/pipeline_env.sh", "lib/lane_lock.sh", "lib/ssh_mux.sh"):
    shutil.copy(os.path.join(OPS, f), os.path.join(sb, "ops", f))
def script(path, body):
    open(path, "w").write("#!/bin/bash\n" + body); os.chmod(path, 0o755)
script(os.path.join(sb, "ops", "run_selftests.sh"),   # the battery: STUB_BATTERY_SECS long, exit STUB_BATTERY_RC
       'echo "battery start $(date +%s.%N) jobs=${SELFTEST_JOBS:-}" >> "$STAGE_LOG"; sleep "${STUB_BATTERY_SECS:-0}"\n'
       'echo "battery end $(date +%s.%N)" >> "$STAGE_LOG"; echo "all 3 selftests passed"; exit "${STUB_BATTERY_RC:-0}"\n')
script(os.path.join(sb, "ops", "deploy_ops.sh"), 'echo "deploy_ops.sh $*" >> "$FAKE_STUBLOG"\n')
script(os.path.join(sb, "ops", "redeploy_router.sh"),   # the image moves to latest (FAKE_NEW_LATEST), the stack list is logged
       'echo "redeploy_router.sh $*" >> "$FAKE_STUBLOG"\n[ -z "${FAKE_NEW_LATEST:-}" ] || python3 -c "import json,os; p=os.environ[\'FAKE_STATE\']; '
       's=json.load(open(p)); s[\'tags\'][\'aibridge-hermes-agent:latest\']=os.environ[\'FAKE_NEW_LATEST\']; json.dump(s,open(p,\'w\'))"\n')
STAGE = os.path.join(tmp, "stage_stub.sh")   # PIPELINE_SELF: a stage that takes STUB_STAGE_SECS; build writes this revision's files
script(STAGE, 'echo "$1 start $(date +%s.%N) smoke_selftests=${SMOKE_SELFTESTS:-} art=${2:-}" >> "$STAGE_LOG"; sleep "${STUB_STAGE_SECS:-0}"\n'
              'if [ "$1" = build ]; then r=$(git rev-parse --short HEAD); for f in digest phases; do echo x > "$BUILD_DIR/out/aibridge-hermes-agent-$r.$f"; done; fi\n'
              'echo "$1 end $(date +%s.%N)" >> "$STAGE_LOG"\n')
open(os.path.join(sb, ".gitignore"), "w").write("__pycache__/\n")
g = lambda *a: subprocess.run(["git", "-C", sb, "-c", "user.name=t", "-c", "user.email=t@t", *a], capture_output=True, text=True, check=True).stdout.strip()
origin = os.path.join(tmp, "origin.git"); subprocess.run(["git", "init", "-q", "--bare", origin], check=True)
g("init", "-q", "-b", "main"); g("add", "-A"); g("commit", "-q", "-m", "sandbox"); g("remote", "add", "origin", origin); g("push", "-q", "origin", "main")
REV = g("rev-parse", "--short", "HEAD")
STAGE_LOG, STUBLOG = os.path.join(tmp, "stages.log"), os.path.join(tmp, "stubs.log")

def world(guest_img=NEW, override=True, managed=True, latest=OLD, stage_ok=True):
    """The fake Docker host: guest prueba (waker-managed) on build-<REV> = NEW after a guest stage, latest still the old image.
    stage_ok: the guest stage saw it answer /health on that build (its note ops/wake/guest-prueba.guest_stage_ok)."""
    json.dump({"tags": {"aibridge-hermes-agent:latest": latest, f"aibridge-hermes-agent:build-{REV}": NEW},
               "containers": {"guest-prueba": guest_img}}, open(STATE, "w"))
    stacks = [{"name": "demo"}, {"name": "other"}] + ([{"name": "guest-prueba"}] if managed else [])
    json.dump({"stacks": stacks}, open(os.path.join(AB, "ops", "wake", "stacks.json"), "w"))
    ovr = os.path.join(AB, "guests", "prueba", "image.override.yml")
    if override: open(ovr, "w").write(f"services:\n  hermes:\n    image: aibridge-hermes-agent:build-{REV}\n")
    elif os.path.exists(ovr): os.unlink(ovr)
    okf = os.path.join(AB, "ops", "wake", "guest-prueba.guest_stage_ok")
    if override and stage_ok: open(okf, "w").write(f"build-{REV} {NEW}\n")
    elif os.path.exists(okf): os.unlink(okf)
    for f in ("guest-prueba.booted_image", "guest-prueba.update_pending"):
        if os.path.exists(os.path.join(AB, "ops", "wake", f)): os.unlink(os.path.join(AB, "ops", "wake", f))
    for f in (LOG, STAGE_LOG, STUBLOG):
        open(f, "w").close()

def run(args, extra=None, timeout=120):
    env = {**os.environ, "HOME": HOME, "PATH": BIN + ":" + os.environ["PATH"], "FAKE_STATE": STATE, "FAKE_LOG": LOG, "STAGE_LOG": STAGE_LOG,
           "FAKE_STUBLOG": STUBLOG, "AIBRIDGE_HOST": "fake@host", "BUILD_DIR": BUILD, "CLOSE": "0", "LANE_LOCK_DIR": tmp, "SSH_MUX": "0",
           "PIPELINE_SELF": STAGE, **(extra or {})}
    for k in ("REGISTRY", "DEPLOY_MAX_INFLIGHT", "DEPLOY_LOAD_PER_CPU", "SSH_MUX_DIR"):
        if k not in (extra or {}): env.pop(k, None)
    return subprocess.run([os.path.join(sb, "ops", "pipeline.sh"), *args], cwd=sb, env=env, capture_output=True, text=True, timeout=timeout)
def events():
    ev = {}
    for l in open(STAGE_LOG).read().splitlines():
        w = l.split()
        ev[(w[0], w[1])] = {"t": float(w[2]), "line": l}
    return ev
def lines(p): return [l.strip() for l in open(p).read().splitlines()] if os.path.exists(p) else []
def out_files(): return sorted(f for f in os.listdir(OUT) if f.startswith(f"aibridge-hermes-agent-{REV}."))
def clear_out():
    for f in os.listdir(OUT): os.unlink(os.path.join(OUT, f))

# ---- 1: prepare, battery passes: build, smoke and guest run while the battery runs
world(); clear_out()
r = run(["prepare"], {"STUB_BATTERY_SECS": "2.5", "STUB_STAGE_SECS": "0.4", "PREPARE_SELFTEST_JOBS": "5"})
o = r.stdout + r.stderr; ev = events()
chk(r.returncode == 0 and "prepare: PASS" in o, "prepare: passes when the stages and the battery pass", o)
chk(all(("%s" % s, "end") in ev for s in ("build", "smoke", "guest")) and ev[("build", "start")]["t"] < ev[("battery", "end")]["t"]
    and ev[("guest", "start")]["t"] < ev[("battery", "end")]["t"], "prepare: build, smoke and guest start while the battery still runs (overlap)", ev)
chk("jobs=5" in ev[("battery", "start")]["line"], "prepare: the battery runs PREPARE_SELFTEST_JOBS at a time", ev[("battery", "start")]["line"])
chk(all("smoke_selftests=0" in ev[(s, "start")]["line"] for s in ("smoke", "guest")),
    "prepare: the stages are told to leave the selftests to the battery (SMOKE_SELFTESTS=0)", ev)
art = os.path.join(OUT, f"aibridge-hermes-agent-{REV}.digest")
chk(ev[("smoke", "start")]["line"].endswith("art=" + art) and ev[("guest", "start")]["line"].endswith("art=" + art),
    "prepare: smoke and guest get this revision's build, not just the newest file", ev)
chk(o.index("waiting for the battery") < o.index("prepare: PASS"), "prepare: it waits for the battery before saying PASS", o)
chk(out_files() == [f"aibridge-hermes-agent-{REV}.digest", f"aibridge-hermes-agent-{REV}.phases"] and not any(l.startswith("recreate") for l in lines(LOG)),
    "prepare: a pass keeps the build and touches no guest", out_files())

# ---- 2: the battery fails after the guest stage: the build is discarded and the guest goes back on latest
world(); clear_out()
r = run(["prepare"], {"STUB_BATTERY_SECS": "2", "STUB_BATTERY_RC": "1", "STUB_STAGE_SECS": "0.2"})
o = r.stdout + r.stderr
chk(r.returncode == 1 and "the battery FAILED" in o and "DISCARDED, nothing was deployed" in o, "prepare: a failed battery fails it and says the build is discarded", o)
chk(out_files() == [], "prepare: the discarded build's files are removed from BUILD_DIR/out (no later deploy can pick them)", out_files())
chk("recreate guest-prueba" in lines(LOG) and not os.path.exists(os.path.join(AB, "guests", "prueba", "image.override.yml")),
    "prepare: guest prueba's override is removed and it is recreated on latest", lines(LOG))
world(); clear_out()
r = run(["prepare"], {"STUB_BATTERY_SECS": "2", "STUB_BATTERY_RC": "1", "STUB_STAGE_SECS": "0.2", "FAKE_RECREATE_RC": "3"})
pend = os.path.join(AB, "ops", "wake", "guest-prueba.update_pending")
chk(r.returncode == 1 and os.path.exists(pend) and json.load(open(pend))["image"] == "sha256:" + OLD[7:19],
    "prepare: an awake guest is not recreated live: it gets the waker's update note for latest", r.stdout + r.stderr)

# ---- 3: the battery fails early: the guest stage never runs
world(); clear_out()
r = run(["prepare"], {"STUB_BATTERY_SECS": "0", "STUB_BATTERY_RC": "1", "STUB_STAGE_SECS": "0.6"})
ev = events()
chk(r.returncode == 1 and ("guest", "start") not in ev and not any(l.startswith("recreate") for l in lines(LOG)) and out_files() == [],
    "prepare: a battery that failed before the guest stage stops it there (the guest is never touched)", (r.stdout + r.stderr, ev))

# ---- 4: a stage that fails stops prepare; a dirty tree is refused
world(); clear_out()
script(STAGE + ".fail", 'echo "$1 start 0" >> "$STAGE_LOG"; [ "$1" = smoke ] && exit 1\n'
                        '[ "$1" = build ] && echo x > "$BUILD_DIR/out/aibridge-hermes-agent-$(git rev-parse --short HEAD).digest"; exit 0\n')
r = run(["prepare"], {"PIPELINE_SELF": STAGE + ".fail", "STUB_BATTERY_SECS": "0"})
chk(r.returncode == 1 and "the smoke stage FAILED" in r.stderr and ("guest", "start") not in events(), "prepare: a failed stage stops it", r.stdout + r.stderr)
open(os.path.join(sb, "scratch.txt"), "w").write("x"); open(STAGE_LOG, "w").close()
r = run(["prepare"])
chk(r.returncode == 1 and "commit first" in r.stderr and not lines(STAGE_LOG), "prepare: a dirty tree is refused before anything runs", r.stderr)
os.unlink(os.path.join(sb, "scratch.txt"))

# ---- 5: the deploy waits for the battery's pass of this tree
tar = os.path.join(OUT, f"aibridge-hermes-agent-{REV}.tar"); dlog = os.path.join(OUT, "deploys.log")
def deploy(*a, extra=None):
    clear_out(); open(tar, "w").write("fake"); open(dlog, "w").close()
    return run(["deploy", tar, *a], extra)
world()
r = deploy(extra={"STUB_BATTERY_RC": "1"})
chk(r.returncode == 1 and "the test battery did not pass for this tree" in r.stderr and lines(STUBLOG) == [] and lines(dlog) == [],
    "deploy: no battery pass for this tree -> refused before deploy_ops.sh and before any deploys.log line", r.stdout + r.stderr)
src = open(os.path.join(OPS, "pipeline.sh")).read()
body = src[src.index("stage_deploy() {"):src.index("# ---- canary: one stack")]
chk(body.index("battery_gate") < body.index("deploy_log.py start") < body.index("ops/deploy_ops.sh --apply"),
    "deploy: the battery gate comes before the log start and deploy_ops.sh")
hb = src[src.index("stage_deploy_hosts() {"):src.index("stage_deploy() {")]
chk(hb.index("battery_gate") < hb.index("deploy_ops.sh --apply"), "deploy (hosts only): the battery gate comes before deploy_ops.sh")

# ---- 6: guest prueba is not recreated twice; the recreate limits are logged
world()
r = deploy(extra={"FAKE_NEW_LATEST": NEW, "DEPLOY_MAX_INFLIGHT": "3"})
o = r.stdout + r.stderr; st = lines(STUBLOG)
chk(r.returncode == 0 and st == ["deploy_ops.sh --apply", "redeploy_router.sh demo other"] and "not recreated a second time" in o,
    "deploy: the guest the guest stage booted on this build is left out of the recreates", (o, st))
booted = os.path.join(AB, "ops", "wake", "guest-prueba.booted_image")
chk(os.path.exists(booted) and open(booted).read().strip() == NEW and not any(l.startswith("recreate") for l in lines(LOG))
    and not os.path.exists(os.path.join(AB, "guests", "prueba", "image.override.yml")),
    "deploy: it is only recorded as booted on the new latest (booted_image) and its override removed", lines(LOG))
dl = lines(dlog)
chk(any(" deploy-start " in l and "max_inflight=3" in l and "load_per_cpu=0.75" in l for l in dl)
    and any(" rev=" in l and "max_inflight=3" in l and "load_per_cpu=0.75" in l for l in dl) and "recreate limits max_inflight=3 load_per_cpu=0.75" in o,
    "deploy: DEPLOY_MAX_INFLIGHT and DEPLOY_LOAD_PER_CPU are on the console and on the start and end lines of deploys.log", dl)
world()
r = deploy(extra={"DEPLOY_LOAD_PER_CPU": "0.6"})   # latest did not become the guest's image (a tar of another id, a failed pull)
chk(r.returncode == 0 and "recreate guest-prueba" in lines(LOG) and not os.path.exists(booted) and any("load_per_cpu=0.6" in l for l in lines(dlog)),
    "deploy: when latest is not the image the guest stage booted, the guest is recreated after all", r.stdout + r.stderr)
chk(not os.path.exists(os.path.join(AB, "ops", "wake", "guest-prueba.guest_stage_ok")), "deploy: the guest stage's note goes with its override")
world(stage_ok=False)   # the guest stage put it on this build but it never answered /health (the stage FAILED, the override stayed)
r = deploy(extra={"FAKE_NEW_LATEST": NEW})
chk(r.returncode == 0 and lines(STUBLOG)[-1] == "redeploy_router.sh" and "not recreated a second time" not in r.stdout + r.stderr
    and not os.path.exists(booted), "deploy: a guest the guest stage never saw answer /health is recreated and checked as before, not vouched for",
    (r.stdout + r.stderr, lines(STUBLOG)))
gs = src[src.index("stage_guest() {"):src.index("guest_booted() {")]
chk(gs.index("rm -f ops/wake/guest-prueba.guest_stage_ok") < gs.index("docker compose -p guest-prueba") < gs.index("[ \\$ok = 1 ]")
    < gs.index("> ops/wake/guest-prueba.guest_stage_ok"), "guest stage: its note is cleared first and written only after /health answered", gs)
world(guest_img=OLD)
r = deploy(extra={"FAKE_NEW_LATEST": NEW})
chk(r.returncode == 0 and lines(STUBLOG)[-1] == "redeploy_router.sh" and not any(l.startswith("recreate") for l in lines(LOG)),
    "deploy: a guest not on this build goes through redeploy_router.sh as before (all stacks, no list)", (r.stdout + r.stderr, lines(STUBLOG)))
world(override=False)
r = deploy(extra={"FAKE_NEW_LATEST": NEW})
chk(r.returncode == 0 and lines(STUBLOG)[-1] == "redeploy_router.sh", "deploy: no guest stage override -> nothing skipped", lines(STUBLOG))
world()
r = deploy("guest-prueba", extra={"FAKE_NEW_LATEST": NEW})
chk(r.returncode == 0 and lines(STUBLOG)[-1] == "redeploy_router.sh guest-prueba", "deploy: the guest asked for alone is recreated as asked", lines(STUBLOG))

# ---- 6b: the Docker host asleep: the hosts-only deploy asks the wake service first, once, and only when the host does not answer
for f in ("change_kind.py",):
    shutil.copy(os.path.join(OPS, f), os.path.join(sb, "ops", f))
os.makedirs(os.path.join(sb, "locales", "es"), exist_ok=True)     # the words of a wake service from before its "power_wait" code
shutil.copy(os.path.join(OPS, "..", "locales", "es", "ops.pipeline.data.json"), os.path.join(sb, "locales", "es"))
g("add", "-A"); g("commit", "-q", "-m", "kind"); g("push", "-q", "origin", "main"); REV = g("rev-parse", "--short", "HEAD")
DOWN = os.path.join(tmp, "ssh_down")
def hosts_only(down, extra=None):
    """The hosts-only deploy (no tar, DEPLOYED = HEAD) with the fake host failing its next `down` ssh calls (-1: always, None: never)."""
    world(); clear_out(); open(os.path.join(OUT, "DEPLOYED"), "w").write(REV + "\n"); open(dlog, "w").close()
    if os.path.exists(DOWN): os.unlink(DOWN)
    if down is not None: open(DOWN, "w").write(str(down))
    e = {"FAKE_SSH_DOWN": DOWN, "HOST_WAKE_WAIT": "3", "HOST_WAKE_POLL": "1", "WAKE_URL": "http://wake.test:8090/", **(extra or {})}
    return run(["deploy"], e)
def curls(): return [l for l in lines(LOG) if l.startswith("curl ")]
r = hosts_only(None)
chk(r.returncode == 0 and "hosts-only deploy of" in r.stdout and curls() == [] and lines(STUBLOG) == ["deploy_ops.sh --apply"],
    "hosts-only deploy, host awake: the wake service is not called and the ops files go out", (r.stdout + r.stderr, lines(LOG)))
r = hosts_only(2)   # the probe and the first try fail, the next answers
o = r.stdout + r.stderr
chk(r.returncode == 0 and curls() == ["curl http://wake.test:8090/despertar?maquina=hv4&motivo=pipeline-deploy"] and lines(STUBLOG) == ["deploy_ops.sh --apply"]
    and "the Docker host is up" in o and "hosts-only deploy of" in o,
    "hosts-only deploy, host asleep: the wake service is asked once (maquina, motivo), the wait ends when ssh answers and the deploy goes on", (o, lines(LOG)))
chk([l.split()[0] for l in lines(LOG)][:4] == ["ssh-down", "curl", "ssh-down", "ssh"],
    "hosts-only deploy, host asleep: probe fails, one wake call, a try fails, the next answers (in that order)", lines(LOG))
r = hosts_only(2, {"FAKE_CURL_BODY": '{"estado": "en espera por consumo", "posicion": 1}', "DOCKER_HOST_MACHINE": "hv9"})
o = r.stdout + r.stderr
chk(r.returncode == 0 and len(curls()) == 1 and "maquina=hv9" in curls()[0] and "waiting for the power budget" in o and "still waiting" in o and lines(STUBLOG) == ["deploy_ops.sh --apply"],
    "hosts-only deploy, queued for the power budget: it says so, keeps waiting, and deploys once the host is up (DOCKER_HOST_MACHINE names it)", (o, lines(LOG)))
r = hosts_only(2, {"FAKE_CURL_BODY": '{"code": "power_wait", "posicion": 1}'})
o = r.stdout + r.stderr
chk(r.returncode == 0 and "waiting for the power budget" in o and lines(STUBLOG) == ["deploy_ops.sh --apply"],
    "hosts-only deploy: the wake service's code says it is queued for the power budget, in any language", (o, lines(LOG)))
r = hosts_only(-1)
o = r.stdout + r.stderr
chk(r.returncode == 1 and len(curls()) == 1 and "the Docker host is asleep" in o and "nothing was changed" in o and lines(STUBLOG) == [] and lines(dlog) == []
    and not any(l.startswith("ssh ") for l in lines(LOG)),
    "hosts-only deploy, never up: non-zero, the message names the cause (asleep), no deploy step ran, no deploys.log line", (o, lines(LOG), lines(STUBLOG)))
r = hosts_only(-1, {"FAKE_CURL_BODY": '{"estado": "en espera por consumo", "posicion": 2}'})
o = r.stdout + r.stderr
chk(r.returncode == 1 and len(curls()) == 1 and "still queued for the power budget" in o and lines(STUBLOG) == [],
    "hosts-only deploy, queued and never up: non-zero, the message names the cause (still queued)", (o, lines(LOG)))
r = hosts_only(-1, {"FAKE_CURL_RC": "7"})
o = r.stdout + r.stderr
chk(r.returncode == 1 and len(curls()) == 1 and "wake service" in o and "did not answer" in o and "nothing was changed" in o and lines(STUBLOG) == [],
    "hosts-only deploy, wake service unreachable: non-zero at once, the message names the cause, nothing applied", (o, lines(LOG)))
r = hosts_only(-1, {"WAKE_URL": ""})
o = r.stdout + r.stderr
chk(r.returncode == 1 and curls() == [] and "no WAKE_URL is set" in o and lines(STUBLOG) == [] and len(o.strip().splitlines()) == 1,
    "hosts-only deploy, no WAKE_URL: no wake call, one line says so, nothing applied (as before)", (o, lines(LOG)))
open(os.path.join(BUILD, "after_batch.env"), "w").write("WAKE_URL=http://conf.test:8090\n")
r = hosts_only(1, {"WAKE_URL": ""})
chk(r.returncode == 0 and curls() == ["curl http://conf.test:8090/despertar?maquina=hv4&motivo=pipeline-deploy"],
    "hosts-only deploy: without WAKE_URL in the environment the wake service comes from BUILD_DIR/after_batch.env", (r.stdout + r.stderr, lines(LOG)))
open(os.path.join(BUILD, "after_batch.env"), "w").write('DOCKER_HOST_MACHINE="box"\n')
r = hosts_only(1)
chk(r.returncode == 0 and len(curls()) == 1 and "maquina=box&" in curls()[0],
    "hosts-only deploy: without DOCKER_HOST_MACHINE in the environment the host's name comes from BUILD_DIR/after_batch.env", (r.stdout + r.stderr, lines(LOG)))
os.unlink(os.path.join(BUILD, "after_batch.env"))
hs = src[src.index("host_up() {"):src.index("# Then one ssh connection")]
chk(hs.count("/despertar?") == 1 and "HOST_WAKE_WAIT" in hs and "case \"${1:-}\" in guest|canary|canary-undo|deploy) host_up" in src,
    "pipeline: one wake call in host_up, bounded by HOST_WAKE_WAIT, run by the guest, canary and deploy stages before their first ssh")

# ---- 7: ops/lib/ssh_mux.sh
MUXLOG = os.path.join(tmp, "mux.log"); mb = os.path.join(tmp, "muxbin"); os.makedirs(mb)
script(os.path.join(mb, "ssh"), 'printf "ssh fd197=%s %s\\n" "$([ -e /proc/self/fd/197 ] && echo open || echo closed)" "$*" >> "$MUXLOG"\n'
                                'case " $* " in *" -fN "*) exit "${FAKE_MASTER_RC:-0}";; esac; exit 0\n')
script(os.path.join(mb, "scp"), 'echo "scp $*" >> "$MUXLOG"\n')
rt = os.path.join(tmp, "rt"); os.makedirs(rt, mode=0o700)
def mux(body, extra=None):
    open(MUXLOG, "w").close()
    env = {**os.environ, "PATH": mb + ":" + os.environ["PATH"], "MUXLOG": MUXLOG, "XDG_RUNTIME_DIR": rt, **(extra or {})}
    for k in ("SSH_MUX", "SSH_MUX_DIR"):
        if k not in (extra or {}): env.pop(k, None)
    r = subprocess.run(["bash", "-c", f"exec 197>{tmp}/lane.lock; . {os.path.join(OPS, 'lib', 'ssh_mux.sh')}; {body}"], env=env, capture_output=True, text=True, timeout=30)
    return r, lines(MUXLOG)
r, ml = mux('ssh_mux_start u@h; echo "dir=$SSH_MUX_DIR mode=$(stat -c %a "$SSH_MUX_DIR")"; ssh u@h true; ssh -n -o ControlPath=none u@h long; scp a u@h:b; '
            'd=$SSH_MUX_DIR; ssh_mux_stop; [ -e "$d" ] && echo left || echo gone')
d = r.stdout.split("dir=")[1].split()[0] if "dir=" in r.stdout else ""
chk(d.startswith(rt + "/bridgeai-ssh.") and "mode=700" in r.stdout and r.stdout.strip().endswith("gone"),
    "ssh_mux: a private folder (700) under XDG_RUNTIME_DIR, removed at the end", r.stdout + r.stderr)
chk(len(ml) == 5 and "ControlMaster=yes" in ml[0] and "-fN u@h" in ml[0] and ml[0].startswith("ssh fd197=closed"),
    "ssh_mux: the master is started once, in the background, without the lane lock's descriptor", ml)
chk(len(ml) == 5 and "ServerAliveInterval=" in ml[0] and "ServerAliveCountMax=" in ml[0],
    "ssh_mux: a master whose host stopped answering (a link cut, a host gone to sleep) ends itself, so the sessions on it fail instead of hanging", ml)
chk(f"-o ControlPath={d}/%C -o ControlMaster=no u@h true" in ml[1], "ssh_mux: a later ssh rides on the shared connection (and never becomes a master)", ml)
chk(ml[2].endswith("ssh fd197=open -n -o ControlPath=none u@h long") or ml[2] == "ssh fd197=open -n -o ControlPath=none u@h long",
    "ssh_mux: a caller that names its own ControlPath (deploy_sched.py's recreates) is passed through untouched", ml)
chk(f"scp -o ControlPath={d}/%C -o ControlMaster=no a u@h:b" == ml[3], "ssh_mux: scp rides on it too", ml)
chk(f"-O exit u@h" in ml[4] and f"ControlPath={d}/%C" in ml[4], "ssh_mux: the master is told to exit at the end", ml)
# The socket must be the Docker host's only: an ssh to another host through the wrappers (git fetch/push to an ssh remote, another
# machine) must not ride on the Docker host's master (a mux client sends its command to whatever host the master is connected to).
# Checked with the real ssh client's own expansion (`ssh -G`, no connection, no config file).
real = shutil.which("ssh", path="/usr/local/bin:/usr/bin:/bin")
if real and len(ml) == 5:
    def cpath(opts, dest):
        o = subprocess.run([real, "-F", "/dev/null", "-G", *opts, dest], capture_output=True, text=True).stdout
        return next((l.split(" ", 1)[1] for l in o.splitlines() if l.startswith("controlpath ")), "?")
    def opts_of(line):
        w = line.split(); return [x for i, x in enumerate(w) if i > 0 and w[i - 1] == "-o" and x.startswith("ControlPath=")][:1]
    cm, cc = opts_of(ml[0]), opts_of(ml[1])
    chk(cm and cc and cpath(["-o"] + cm, "u@h") == cpath(["-o"] + cc, "u@h") != cpath(["-o"] + cc, "git@github.com")
        and cpath(["-o"] + cc, "u@h") != cpath(["-o"] + cc, "other@h") and cpath(["-o"] + cc, "u@h").startswith(d + "/"),
        "ssh_mux: only an ssh to the same host and user finds the shared socket; any other destination connects on its own",
        (cm, cc, cpath(["-o"] + cc, "u@h"), cpath(["-o"] + cc, "git@github.com")))
else:
    print("note: no ssh client here: the shared socket's per-destination name is not checked")
r, ml = mux('ssh_mux_start u@h; echo "dir=${SSH_MUX_DIR:-none}"; ssh u@h true', {"FAKE_MASTER_RC": "255"})
chk("dir=none" in r.stdout and ml[-1] == "ssh fd197=open u@h true" and os.listdir(rt) == [],
    "ssh_mux: no master (the host asleep) -> nothing changes, every ssh connects on its own, nothing left behind", (r.stdout, ml))
r, ml = mux('ssh_mux_start u@h; echo "dir=${SSH_MUX_DIR:-none}"', {"SSH_MUX": "0"})
chk("dir=none" in r.stdout and ml == [], "ssh_mux: SSH_MUX=0 turns it off", ml)
r, ml = mux('unset XDG_RUNTIME_DIR; ssh_mux_start u@h; echo "dir=${SSH_MUX_DIR:-none}"')
chk("dir=none" in r.stdout and ml == [], "ssh_mux: without XDG_RUNTIME_DIR it is off (the socket never goes to /tmp)", ml)
r, ml = mux('ssh_mux_start u@h; d=$SSH_MUX_DIR; ( SSH_MUX_REAL=; ssh_mux_start u@h; ssh_mux_stop ); [ -d "$d" ] && echo still; ssh_mux_stop')
chk("still" in r.stdout and sum("ControlMaster=yes" in l for l in ml) == 1, "ssh_mux: a child stage reuses its parent's connection and does not close it", ml)
src = open(os.path.join(OPS, "pipeline.sh")).read()
chk("trap ssh_mux_stop EXIT; ssh_mux_start \"$AIBRIDGE_HOST\"" in src, "pipeline: the stages that reach the Docker host share one connection, closed on exit")

# ---- 7: a deploy never goes back to older code than the build production runs (an old checkout is in origin/main too)
open(os.path.join(sb, "NOTE.txt"), "w").write("newer\n"); g("add", "-A"); g("commit", "-q", "-m", "newer"); g("push", "-q", "origin", "main")
NEWER = g("rev-parse", "--short", "HEAD"); g("checkout", "-q", "--detach", "HEAD~1"); REV = g("rev-parse", "--short", "HEAD")
tar = os.path.join(OUT, f"aibridge-hermes-agent-{REV}.tar")
def deploy_dep(dep, extra=None, *a, args=("deploy",)):
    """An image deploy of HEAD (a tar of this commit) while production runs `dep` (None: no DEPLOYED yet)."""
    world(); clear_out(); open(dlog, "w").close()
    if args == ("deploy",): open(tar, "w").write("fake")
    if dep: open(os.path.join(OUT, "DEPLOYED"), "w").write(dep + "\n")
    return run(list(args) + ([tar] if args == ("deploy",) else []) + list(a), {"FAKE_NEW_LATEST": NEW, **(extra or {})})
r = deploy_dep(NEWER)
chk(r.returncode == 1 and "deploy refused" in r.stderr and f"does not contain {NEWER}" in r.stderr and "ALLOW_OLDER_THAN_DEPLOYED=1" in r.stderr
    and lines(STUBLOG) == [] and lines(dlog) == [],
    "deploy: HEAD older than the build production runs -> refused before deploy_ops.sh and before any deploys.log line", (r.stdout + r.stderr, lines(STUBLOG)))
r = deploy_dep(NEWER, {"ALLOW_OLDER_THAN_DEPLOYED": "1"})
chk(r.returncode == 0 and "ALLOW_OLDER_THAN_DEPLOYED is set" in r.stderr and lines(STUBLOG)[:1] == ["deploy_ops.sh --apply"],
    "deploy: ALLOW_OLDER_THAN_DEPLOYED=1 lets a rollback on purpose through, and says so", (r.stdout + r.stderr, lines(STUBLOG)))
r = deploy_dep(REV)
chk(r.returncode == 0 and "deploy refused" not in r.stderr, "deploy: HEAD is the build production runs -> goes on", r.stdout + r.stderr)
r = deploy_dep("0123abc")
chk(r.returncode == 1 and "deploy refused" in r.stderr and lines(STUBLOG) == [],
    "deploy: a DEPLOYED commit this repository does not know cannot be compared -> refused", (r.stdout + r.stderr, lines(STUBLOG)))
r = deploy_dep(None)
chk(r.returncode == 0 and "deploy refused" not in r.stderr, "deploy: no DEPLOYED yet (a first deploy) is not blocked", r.stdout + r.stderr)
world(); clear_out(); open(dlog, "w").close(); open(os.path.join(OUT, "DEPLOYED"), "w").write(NEWER + "\n")
r = run(["deploy"], {"FAKE_NEW_LATEST": NEW})   # no tar given and nothing of the image changed: the hosts-only path
chk(r.returncode == 1 and "deploy refused" in r.stderr and lines(STUBLOG) == [],
    "deploy (hosts only): HEAD older than the build production runs -> refused too", (r.stdout + r.stderr, lines(STUBLOG)))
src = open(os.path.join(OPS, "pipeline.sh")).read()
chk(src.count("not_older_than_deployed \"$rev\" || exit 1") == 2
    and src.index("not_older_than_deployed \"$rev\"") < src.index("battery_gate\n  echo \"deploy: nothing that goes into the image changed"),
    "pipeline: both deploy paths call the check, before the battery gate")
# the checkout that deploys can name another remote than origin (a public origin is an export with its own history)
dev = os.path.join(tmp, "dev.git"); subprocess.run(["git", "init", "-q", "--bare", dev], check=True)
g("remote", "add", "dev", dev)
g("checkout", "-q", "main"); open(os.path.join(sb, "DEV.txt"), "w").write("only on dev\n"); g("add", "-A"); g("commit", "-q", "-m", "dev only"); g("push", "-q", "dev", "main")
REV = g("rev-parse", "--short", "HEAD"); tar = os.path.join(OUT, f"aibridge-hermes-agent-{REV}.tar")
r = deploy_dep(None)
chk(r.returncode == 1 and "origin/main does not have" in r.stderr, "deploy: without bridgeai.deployRemote, origin/main is the reference", r.stdout + r.stderr)
g("config", "bridgeai.deployRemote", "dev")
r = deploy_dep(None)
chk(r.returncode == 0 and "does not have" not in r.stderr, "deploy: bridgeai.deployRemote says which remote's main the commit must be in", r.stdout + r.stderr)
g("config", "--unset", "bridgeai.deployRemote"); g("push", "-q", "origin", "main"); REV = g("rev-parse", "--short", "HEAD")

# ---- 8: the recreate path's small cuts (source checks; the behaviour runs in ops/canary_selftest.py)
rh = open(os.path.join(OPS, "recreate_hermes.sh")).read()
loop = rh[rh.index("waiting for the persisted copy and the container to agree"):rh.index("T_VERIFY=$((")]
chk("sleep 5" not in loop and '[ "$i" = 1 ] || sleep 1' in loop and "-ge 120" in loop,
    "recreate_hermes.sh: the persisted copy is compared at once, then every second, still bounded by 120 s", loop)
rr = open(os.path.join(OPS, "redeploy_router.sh")).read()
chk(rr.index("ops/deploy_sched.py --host") < rr.index('ssh "$HOST" "$PRUNE_REMOTE; df -h'), "redeploy_router.sh: the image prune runs after the recreates")

for f in ("pipeline.sh", "lib/ssh_mux.sh", "recreate_hermes.sh", "redeploy_router.sh", "run_selftests.sh"):
    chk(subprocess.run(["bash", "-n", os.path.join(OPS, f)]).returncode == 0, f"{f}: valid shell")
shutil.rmtree(tmp, ignore_errors=True)
print("ALL OK" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
