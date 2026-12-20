#!/usr/bin/env python3
"""Offline checks for gpu_host_sleep.sh: fake commands in a temp dir, one reason at a time, the idle count, trial and active mode,
the gate's sleep_ok, the maintenance mark and the resume hook. Run: python3 -I gpu_host_sleep_selftest.py"""
import json, os, stat, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "gpu_host_sleep.sh")
FAIL = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        FAIL.append(name)


tmp = tempfile.mkdtemp(prefix="gpusleep-")
fake, state = os.path.join(tmp, "bin"), os.path.join(tmp, "state")
os.makedirs(fake)
net = os.path.join(tmp, "net"); os.makedirs(net)
open(os.path.join(net, "rx_bytes"), "w").write("0"); open(os.path.join(net, "tx_bytes"), "w").write("0")
load = os.path.join(tmp, "loadavg"); open(load, "w").write("0.10 0.10 0.10 1/100 1\n")
suspend_log = os.path.join(tmp, "suspended")


def script(name, body):
    p = os.path.join(fake, name)
    open(p, "w").write("#!/bin/sh\n" + body + "\n")
    os.chmod(p, 0o755)
    return p


# knobs the fakes read from files, so each case changes one thing
def knob(name, value):
    open(os.path.join(tmp, name), "w").write(value)


for k, v in (("who", ""), ("gpu", "0, 0"), ("apps", ""), ("pgrep", "none"), ("docker", ""), ("gate", '{"sleep_ok": true, "sleep_why": []}')):
    knob(k, v)
script("who", f'cat {tmp}/who')
script("nvidia-smi", f'case "$*" in *compute-apps*) cat {tmp}/apps;; *) cat {tmp}/gpu;; esac')
script("pgrep", f'a="$*"; case "$a" in *apt*) [ "$(cat {tmp}/pgrep)" = apt ] && exit 0;; *) [ "$(cat {tmp}/pgrep)" = proc ] && exit 0;; esac; exit 1')
script("docker", f'cat {tmp}/docker')
curl_args, curl_stdin = os.path.join(tmp, "curl.args"), os.path.join(tmp, "curl.stdin")
script("curl", f'echo "$@" >> {curl_args}; case "$*" in *"-K -"*) cat >> {curl_stdin};; esac; cat {tmp}/gate')
script("suspend", f'echo suspended >> {suspend_log}')
# The script runs `sync` before it suspends. The real one flushes every dirty page of the whole machine and waits for the disk: with a
# build or an image export writing at the same time it took seconds per call, ~12 calls here (a run once took 116 s
# instead of ~10). A fake in the same PATH records the call, so the order sync-then-suspend is still checked.
sync_log = os.path.join(tmp, "synced")
script("sync", f'[ -f {suspend_log} ] && echo "sync after suspend" >> {sync_log} || echo sync >> {sync_log}')
script("logger", "exit 0")
host_env = os.path.join(tmp, "host.env"); open(host_env, "w").write("GATE_TOKEN=tok\n")
conf = os.path.join(tmp, "conf")
now = [1_000_000]


before_d = os.path.join(tmp, "before.d"); before_log = os.path.join(tmp, "before.log")


def write_conf(mode="active", idle=3, extra=""):
    open(conf, "w").write(f"MODE={mode}\nIDLE_MIN={idle}\nHOST_ENV={host_env}\nGATE_URL=http://x/state\nNET_KBS_MAX=200\n"
                          f"BEFORE_SLEEP_DIR={before_d}\n{extra}\n")


def run():
    env = {"PATH": fake + ":/usr/bin:/bin", "GPU_SLEEP_CONF": conf, "STATE_DIR": state, "NET_STATS": net, "NET_IFACE": "x", "LOADAVG": load,
           "SUSPEND": os.path.join(fake, "suspend"), "NOW_EPOCH": str(now[0]), "WHO": "who", "NVSMI": "nvidia-smi", "DOCKER": "docker",
           "PGREP": "pgrep", "CURL": "curl"}
    now[0] += 60
    r = subprocess.run(["bash", SCRIPT], capture_output=True, text=True, env=env, timeout=30)
    last = {}
    try:
        last = json.loads(open(os.path.join(state, "observation.jsonl")).read().strip().splitlines()[-1])
    except Exception:
        pass
    if r.returncode != 0:
        print("   script stderr:", r.stderr[:300])
    return last


def suspended():
    return os.path.exists(suspend_log)


def reset():
    for f in (suspend_log, sync_log):
        if os.path.exists(f):
            os.remove(f)
    for f in os.listdir(state) if os.path.isdir(state) else []:
        os.remove(os.path.join(state, f))
    for k, v in (("who", ""), ("gpu", "0, 0"), ("apps", ""), ("pgrep", "none"), ("docker", ""), ("gate", '{"sleep_ok": true, "sleep_why": []}')):
        knob(k, v)
    open(load, "w").write("0.10 0.10 0.10 1/100 1\n")


write_conf()
reset()
# an idle host counts minutes and sleeps on the third
a, b, c = run(), run(), run()
check("idle: the count goes 1, 2, 3 and the host suspends on the third minute", (a["idle"], b["idle"], c["idle"]) == (1, 2, 3) and suspended() and c["reasons"] == [], (a, b, c))
check("after suspending the count restarts from zero", open(os.path.join(state, "idle_minutes")).read().strip() == "0")
check("the disks are synced once, before the suspend (the fake sync from PATH, not the machine's)",
      os.path.exists(sync_log) and open(sync_log).read().split("\n")[:-1] == ["sync"], open(sync_log).read() if os.path.exists(sync_log) else "no sync")

check("the gate's token is not on a command line (visible to every local user), it goes on stdin",
      "Bearer" not in open(curl_args).read() and "tok" not in open(curl_args).read().split()
      and 'header = "Authorization: Bearer tok"' in open(curl_stdin).read(), open(curl_args).read())

# a token set by hand may hold a backslash or a quote: inside a quoted curl config value both are escapes, and the gate keeps them literally
open(host_env, "w").write('GATE_TOKEN=a\\b"c\n')
reset()
os.remove(curl_stdin)
run()
check("a token with a backslash and a quote reaches curl escaped, so curl sends it as written",
      open(curl_stdin).read() == 'header = "Authorization: Bearer a\\\\b\\"c"\n', open(curl_stdin).read())
open(host_env, "w").write("GATE_TOKEN=tok\n")
reset()

# the process list as pgrep sees it: -x matches the 15-character process name, -f the whole command line
PROCS = os.path.join(tmp, "procs.json")
real_pgrep = open(os.path.join(fake, "pgrep")).read()
script("pgrep", f"""exec python3 -c 'import json, re, sys
flag, pat = sys.argv[1], sys.argv[2]
for comm, cmd in json.load(open("{PROCS}")):
    if (re.fullmatch(pat, comm[:15]) if flag == "-x" else re.search(pat, cmd)):
        sys.exit(0)
sys.exit(1)' "$1" "$2" """)
HELPER = ["unattended-upgrade-shutdown", "/usr/bin/python3 /usr/share/unattended-upgrades/unattended-upgrade-shutdown --wait-for-signal"]
for label, procs, busy in (("the shutdown helper Debian keeps running is not apt at work", [HELPER], False),
                           ("a running unattended-upgrade is", [HELPER, ["unattended-upgr", "/usr/bin/python3 /usr/bin/unattended-upgrade"]], True),
                           ("apt-get is", [["apt-get", "apt-get update"]], True), ("dpkg is", [["dpkg", "/usr/bin/dpkg --configure -a"]], True)):
    reset()
    json.dump(procs, open(PROCS, "w"))
    check(label, ("apt" in run()["reasons"]) == busy)
script("pgrep", real_pgrep.split("\n", 1)[1].rstrip("\n"))

cases = (
    ("an SSH session", "who", "accel1 pts/0 2026-11-23 05:00 (10.0.0.1)\n", "session"),
    ("an SSH session as Debian 13's who prints it (systemd login records)", "who", "accel1   sshd pts/1   2026-11-29 14:27 (10.0.0.1)\n", "session"),
    ("the desktop's own session does not count", None, None, None),
    ("GPU utilisation", "gpu", "40, 0", "gpu"),
    ("a video encoder session (a stream)", "gpu", "0, 1", "gpu"),
    ("a compute process", "apps", "/usr/bin/python3\n", "gpu"),
    ("Sunshine's idle GPU context alone is not work", "apps", "/usr/bin/sunshine\n", None),
    ("Sunshine plus another compute process is work", "apps", "/usr/bin/sunshine\n/usr/bin/blender\n", "gpu"),
    ("apt running", "pgrep", "apt", "apt"),
    ("a game or an editor", "pgrep", "proc", "process"),
    ("a container running", "docker", "imggen\n", "docker"),
    ("the gate says it is busy", "gate", '{"sleep_ok": false, "sleep_why": ["lease:imggen", "running:imggen"]}', "gate"),
)
for name, knobname, val, reason in cases:
    reset()
    write_conf(idle=1)
    if knobname:
        knob(knobname, val)
    else:
        knob("who", "accel1 :0 2026-11-23 04:00 (:0)\n")
    r = run()
    if reason:
        check(f"reason: {name} keeps it awake", not suspended() and any(x.startswith(reason) for x in r.get("reasons", [])), r)
    else:
        check(f"no reason: {name}", suspended() and r.get("reasons") == [], r)

reset(); write_conf(idle=1); open(load, "w").write("3.50 3.00 2.00 1/100 1\n")
r = run(); check("reason: load above LOAD_MAX", not suspended() and any(x.startswith("load") for x in r["reasons"]), r)

reset(); write_conf(idle=1)
run()                                                                    # first sample: no rate yet, and it suspends: undo that for the next step
if os.path.exists(suspend_log): os.remove(suspend_log)
open(os.path.join(net, "rx_bytes"), "w").write(str(60 * 1024 * 500))      # 500 KB/s for the next minute
r = run(); check("reason: network traffic above NET_KBS_MAX", not suspended() and any(x.startswith("net") for x in r["reasons"]), r)
open(os.path.join(net, "rx_bytes"), "w").write("0")

reset(); write_conf(mode="trial", idle=2)
run(); r = run()
check("trial mode: it decides it would sleep and does not suspend", not suspended() and r["idle"] == 2 and r["mode"] == "trial", r)

reset(); write_conf(idle=1)
os.makedirs(state, exist_ok=True)
open(os.path.join(state, "maintenance"), "w").write(f"{now[0] + 3600} fixing\n")
r = run(); check("maintenance mark keeps it awake and names the reason", not suspended() and "maintenance:fixing" in r["reasons"], r)
open(os.path.join(state, "maintenance"), "w").write(f"{now[0] - 10} old\n")
r = run(); check("an expired maintenance mark is removed and the host may sleep", suspended() and not os.path.exists(os.path.join(state, "maintenance")), r)

reset(); write_conf(idle=1); knob("gate", "not json")
r = run(); check("a gate that answers garbage does not block sleep (the other checks decide)", suspended(), r)

reset(); write_conf(idle=3)
a = run(); st = os.path.join(state, "idle_minutes"); os.utime(st, (now[0] - 1000, now[0] - 1000))   # a stale counter = the host was asleep
b = run(); check("a stale idle counter starts again at 1 (the host slept or the timer stopped)", b["idle"] == 1, (a, b))

# the "before sleep" window: tasks run only when the host is about to suspend; a long one makes it check again first
os.makedirs(before_d, exist_ok=True)
def task(name, body):
    p = os.path.join(before_d, name); open(p, "w").write("#!/bin/sh\n" + body + "\n"); os.chmod(p, 0o755)
task("10-quick", f'echo quick >> {before_log}; echo "nothing new"')
reset(); write_conf(idle=2)
a = run()
check("before-sleep tasks do not run while the host is not going to sleep", not os.path.exists(before_log), a)
b = run()
check("they run when it is about to suspend, and a quick one lets it suspend at once", open(before_log).read().split() == ["quick"] and suspended(), b)
os.remove(before_log)
task("20-slow", f'echo slow >> {before_log}; [ -f {tmp}/slow.done ] && exit 0; touch {tmp}/slow.done; sleep 2')   # work once, then nothing to do
reset(); write_conf(idle=2, extra="BEFORE_SLEEP_GRACE_S=1")
run(); b = run()
check("tasks that took longer than the grace: no suspend now, the count goes back one step", not suspended() and open(os.path.join(state, "idle_minutes")).read().strip() == "1"
      and open(before_log).read().split() == ["quick", "slow"], b)
c = run()
check("the next minute checks again and suspends (the tasks run again and decide themselves there is nothing to do)", suspended(), c)
reset(); write_conf(idle=2, extra="BEFORE_SLEEP_GRACE_S=1"); os.remove(before_log); os.remove(os.path.join(tmp, "slow.done"))
run(); b = run(); knob("docker", "user50doc\n"); c = run()
check("if someone starts a place while the tasks run, the next minute sees it and does not sleep", not suspended() and c["reasons"], c)
os.symlink("/bin/false", os.path.join(before_d, "30-link"))
os.remove(os.path.join(before_d, "20-slow")); reset(); write_conf(idle=1)
if os.path.exists(before_log): os.remove(before_log)
run(); check("a link in before.d is never run", suspended() and open(before_log).read().split() == ["quick"], "")
os.remove(os.path.join(before_d, "30-link"))

# the resume hook and the mark tool, with a temp state dir
hook = os.path.join(HERE, "gpu-host-sleep-resume")
env = {"PATH": fake + ":/usr/bin:/bin", "STATE_DIR": state}
os.makedirs(state, exist_ok=True); open(os.path.join(state, "idle_minutes"), "w").write("7")
subprocess.run(["sh", hook, "pre"], env=env); subprocess.run(["sh", hook, "post"], env=env)
check("the resume hook restarts the idle count", not os.path.exists(os.path.join(state, "idle_minutes")))
mark = os.path.join(HERE, "gpu-host-sleep-mark")
menv = {"PATH": "/usr/bin:/bin", "STATE_DIR": state}
r = subprocess.run(["bash", mark, "99", "testing", "now"], capture_output=True, text=True, env=menv)
f = open(os.path.join(state, "maintenance")).read().split(None, 1)
import time
check("the mark tool caps a mark at 24 hours and keeps the reason", r.returncode == 0 and 23 * 3600 < int(f[0]) - time.time() <= 24 * 3600 + 5 and f[1].strip() == "testing now", (r.stdout, f))
subprocess.run(["bash", mark, "off"], env=menv)
check("the mark tool 'off' removes it", not os.path.exists(os.path.join(state, "maintenance")))
r = subprocess.run(["bash", mark, "abc"], capture_output=True, text=True, env=menv)
check("the mark tool refuses a non-number of hours", r.returncode == 2)
ro = tempfile.mkdtemp(); os.chmod(ro, 0o500)                  # a folder it cannot write (the real one is root's): fail, never "awake until"
r = subprocess.run(["bash", mark, "2", "x"], capture_output=True, text=True, env=dict(menv, STATE_DIR=os.path.join(ro, "sub")))
check("the mark tool fails loudly when it cannot write the mark (it said 'awake until' before)",
      (r.returncode, "awake until" in r.stdout, "sudo" in r.stderr), (1, False, True))
os.chmod(ro, 0o700)

# --- --now answers at once and writes nothing; --why sums up the observation
def run_now(extra_env=None):
    env = {"PATH": fake + ":/usr/bin:/bin", "GPU_SLEEP_CONF": conf, "STATE_DIR": state, "NET_STATS": net, "NET_IFACE": "x", "LOADAVG": load,
           "SUSPEND": os.path.join(fake, "suspend"), "NOW_EPOCH": str(now[0]), "WHO": "who", "NVSMI": "nvidia-smi", "DOCKER": "docker",
           "PGREP": "pgrep", "CURL": "curl", "NOW_NET_S": "1", "MY_TTYS": "pts/7 pts/3", **(extra_env or {})}
    return subprocess.run(["bash", SCRIPT, "--now"], capture_output=True, text=True, env=env, timeout=30)


def snapshot():
    return {f: open(os.path.join(state, f)).read() for f in sorted(os.listdir(state))} if os.path.isdir(state) else {}


reset(); write_conf(idle=1); run()
if os.path.exists(suspend_log): os.remove(suspend_log)
open(os.path.join(state, "maintenance"), "w").write(f"{now[0] - 10} old mark\n")       # expired: the timer would remove it, --now must not
before = snapshot()
r = run_now()
check("--now: an idle host says 'would sleep' and exits 0", r.returncode == 0 and r.stdout.startswith("would sleep"), (r.returncode, r.stdout, r.stderr))
check("--now: writes nothing (observation, idle count, net sample, expired mark all as they were) and never suspends",
      snapshot() == before and not suspended(), (before.keys(), snapshot().keys()))
knob("who", "accel1 pts/3 2026-11-29 06:00 (10.0.0.1)\n")
r = run_now()
check("--now: the caller's own SSH session is not a reason", r.returncode == 0, r.stdout)
knob("who", "accel1 pts/3 2026-11-29 06:00 (10.0.0.1)\naccel1   sshd pts/5   2026-11-29 06:00 (10.0.0.2)\n"); knob("docker", "imggen\n")
r = run_now()
check("--now: another session and a container: 'stays up' with both, exit 1", r.returncode == 1 and r.stdout.startswith("stays up:")
      and "session:1" in r.stdout and "docker:imggen" in r.stdout, r.stdout)
open(os.path.join(state, "maintenance"), "w").write(f"{now[0] + 3600} k14 test\n")
r = run_now()
check("--now: a live maintenance mark is a reason", r.returncode == 1 and "maintenance:k14 test" in r.stdout, r.stdout)

reset()
os.makedirs(state, exist_ok=True)
t0 = 2_000_000_000
obs = [{"t": t0 + 60 * i, "idle": 0, "reasons": ["docker:imggen", "net:900KB/s"], "mode": "active"} for i in range(5)]
obs += [{"t": t0 + 60 * (5 + i), "idle": i + 1, "reasons": [], "mode": "active"} for i in range(4)]
obs += [{"t": t0 + 60 * 9, "idle": 0, "reasons": ["session:1"], "mode": "active"}]
open(os.path.join(state, "observation.jsonl"), "w").write("\n".join(json.dumps(x) for x in obs) + "\n")
r = subprocess.run(["bash", SCRIPT, "--why", "6"], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "STATE_DIR": state})
out = r.stdout
check("--why: per reason minutes and longest run, the quiet run and the idle peaks",
      r.returncode == 0 and "10 minutes observed" in out and "no reason 4 min" in out and "docker          5 min" in out
      and "longest run 5 min" in out and "most seen: NKB/s" in out and "longest run with no reason: 4 min" in out
      and "idle count peaks: 1, highest 4 min" in out, out + r.stderr)

for f in ("gpu_host_sleep.sh", "install_sleep.sh", "gpu-host-sleep-mark"):
    r = subprocess.run(["bash", "-n", os.path.join(HERE, f)], capture_output=True, text=True)
    check(f"{f}: bash syntax", r.returncode == 0, r.stderr)

# --- wake sources: only the enabled ones named in WAKE_OFF are toggled
wk = os.path.join(tmp, "wakeup"); wlog = os.path.join(tmp, "wake_writes")
open(wk, "w").write("Device\tS-state\t  Status   Sysfs node\nGPP0\t  S4\t*enabled   pci:0000:00:01.1\nGPP8\t  S4\t*disabled  pci:0000:00:03.1\nPT23\t  S4\t*enabled   pci:0000:03:03.0\n")
wconf = os.path.join(tmp, "wconf"); open(wconf, "w").write('WAKE_OFF="GPP0 GPP8 NOPE PT23x ; rm"\n')
wenv = dict(os.environ, GPU_SLEEP_CONF=wconf, ACPI_WAKEUP=wk, WAKE_WRITE=wlog)
r = subprocess.run(["bash", os.path.join(HERE, "gpu-host-wake-sources")], capture_output=True, text=True, env=wenv)
check("wake sources: an enabled one named in WAKE_OFF is turned off (its name written once)", open(wlog).read().split() == ["GPP0"], (open(wlog).read(), r.stdout))
check("wake sources: one already off is not toggled back on, an unknown name is skipped, the NIC's port is left alone", "GPP8: already off" in r.stdout and "NOPE: not on this board" in r.stdout and "PT23" not in open(wlog).read(), r.stdout)
check("wake sources: an odd name is refused and never reaches the file", "refused the name ';'" in r.stderr and ";" not in open(wlog).read(), r.stderr)
open(wlog, "w").close(); open(wconf, "w").write("")
subprocess.run(["bash", os.path.join(HERE, "gpu-host-wake-sources")], capture_output=True, text=True, env=wenv)
check("wake sources: with WAKE_OFF empty nothing is written", open(wlog).read() == "", open(wlog).read())
check("wake sources: a missing /proc/acpi/wakeup is not an error", subprocess.run(["bash", os.path.join(HERE, "gpu-host-wake-sources")], capture_output=True, text=True, env=dict(wenv, ACPI_WAKEUP=os.path.join(tmp, "nope"))).returncode == 0, "")

print("\n".join(FAIL) or "gpu_host_sleep_selftest: all ok")
sys.exit(1 if FAIL else 0)
