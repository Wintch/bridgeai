#!/usr/bin/env python3
"""Offline test of the credential proxy on user50, the main stack: ~/aibridge itself is its folder.

ops/gateways_sync.py runs in a temp ~/aibridge on a synthetic master: it refuses what would leave the bot without its services (agent
running as root, a firewall script that does not know the proxy's network, a service reached by container name), then writes the bot's
copy without tokens, the proxy's env and template, and a 0600 real copy for this host's tools (ops/opschat.py reads that one).
ops/recreate_hermes.sh user50 names the proxy's compose file (with docker-compose.override.yml, which -f would drop) while the env file
exists, starts the proxy before the agent, and removes the container once the flag is gone. docker-user-fw.sh lets the proxy's network
out. `docker`, `iptables` and `iptables-restore` are fakes first in PATH: nothing real is touched.
Run: python3 -I ops/credproxy_main_selftest.py"""
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
TMP = tempfile.mkdtemp(prefix="credproxy-main-")
FAILS = []


def ok(cond, what, detail=""):
    print(("ok   " if cond else "FAIL ") + what + ("" if cond else f"  {detail}"))
    if not cond:
        FAILS.append(what)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def put(path, text, mode=None):
    with open(path, "w") as f:
        f.write(text)
    if mode is not None:
        os.chmod(path, mode)


def read(path):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return ""


# ---- fakes first in PATH ----
FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(a) + "\n")
files = {"config.yaml": "model:\n  default: m\n", ".env": "", "auth.json": "{}"}
if a[:1] == ["inspect"]:
    fmt = a[a.index("-f") + 1] if "-f" in a else ""
    if a[-1] == "aibridge-credproxy" and not os.path.exists(os.environ["FAKE_PROXY"]):
        sys.exit(1)
    if "Networks" in fmt:
        print(os.environ.get("FAKE_AGENT", "false aibridge_default"))
    else:
        print("false" if "State.Running" in fmt else "sha256:0123456789abcdef")
elif a[:1] == ["compose"] and a[-1] == "credproxy" and os.environ.get("FAKE_PROXY_FAILS"):
    sys.exit(1)
elif a[:2] == ["image", "inspect"]:
    print("sha256:0123456789abcdef")
elif a[:1] == ["exec"]:
    sys.exit(1)
elif a[:1] == ["cp"]:
    open(a[2], "w").write(files[a[1].rsplit("/", 1)[1]])
elif a[:1] == ["run"]:
    print("{}" if "d[k.strip()]" in a[-1] else json.dumps(files))
'''
shims = os.path.join(TMP, "shims")
os.makedirs(shims)
put(os.path.join(shims, "docker"), FAKE_DOCKER, 0o755)
dlog, proxy_exists = os.path.join(TMP, "docker.log"), os.path.join(TMP, "proxy-container")
ENV = dict(os.environ, PATH=shims + os.pathsep + os.environ["PATH"], FAKE_LOG=dlog, FAKE_PROXY=proxy_exists,
           AIBRIDGE_FW_SCRIPT=os.path.join(TMP, "no-firewall-script"))


def calls():
    return [json.loads(x) for x in read(dlog).splitlines()]


def compose_calls():
    return [x for x in calls() if x[:1] == ["compose"]]


# ---- 1. gateways_sync on the main stack ----
root = os.path.join(TMP, "aibridge")
for d in ("ops/wake", "stacks", "hermes-config"):
    os.makedirs(os.path.join(root, d))
REAL = ["realtoken-" + c * 20 for c in "abc"]
MASTER = {"hosts": {"g": {"addr": "172.24.0.9", "image": 8660, "image_token": REAL[0], "stt": 8620, "tts": 8621,
                          "gate_token": REAL[1], "wake_url": "http://172.24.0.5:8090/despertar?maquina=g"},
                    "d": {"addr": "gpu-desktop", "upscale": 8640, "upscale_token": REAL[2]}},
          "stacks": {"user50": {"gpu": ["g", "d"], "credproxy": True}}}
master = os.path.join(root, "ops", "gateways.json")
put(master, json.dumps(MASTER))
botf = os.path.join(root, "gateways-user50", "gateways.json")
cpd = os.path.join(root, "credproxy")
envf, hostf = os.path.join(cpd, "credproxy.env"), os.path.join(cpd, "host.gateways.json")


def sync(**env):
    return subprocess.run([sys.executable, "-I", os.path.join(HERE, "gateways_sync.py")], cwd=root, capture_output=True, text=True,
                          env=dict(ENV, **env), timeout=60)


def nothing_written():
    return not os.path.exists(botf) and not os.path.exists(envf) and not os.path.exists(hostf)


r = sync()
ok(r.returncode != 0 and "unprivileged" in r.stderr and nothing_written(), "main stack without the unprivileged-agent marker ./nonroot: refused", r.stderr)
put(os.path.join(root, "nonroot"), "")
oldfw = os.path.join(TMP, "old-fw.sh")
put(oldfw, "#!/bin/bash\n# no proxy network here\n")
r = sync(AIBRIDGE_FW_SCRIPT=oldfw)
ok(r.returncode != 0 and "docker-user-fw.sh" in r.stderr and nothing_written(),
   "an installed firewall script that does not know the proxy's network: refused (it would drop all the bot's calls)", r.stdout + r.stderr)
bad = json.loads(json.dumps(MASTER))
bad["hosts"]["m"] = {"addr": "172.24.0.9", "mosh_url": "http://mosher:8690", "mosh_token": REAL[0]}
bad["stacks"]["user50"]["gpu"].append("m")
put(master, json.dumps(bad))
r = sync()
ok(r.returncode != 0 and "container name" in r.stderr and nothing_written(),
   "a service reached by container name: refused (the proxy has its own network, nginx would not start)", r.stdout + r.stderr)
put(master, json.dumps(MASTER))
r = sync(FAKE_AGENT="true aibridge_default")
ok(r.returncode != 0 and "outside the proxy's network" in r.stderr and nothing_written(),
   "the agent running without the proxy's network: refused (it would be handed addresses it cannot reach)", r.stdout + r.stderr)
# files of the folder the agent mounts that still hold a token: one --prune kept, a copy by hand with a token of a host it may not use
os.makedirs(os.path.join(root, "gateways-user50", "old"))
left = {os.path.join(root, "gateways-user50", "gateways.json.removed"): REAL[0],
        os.path.join(root, "gateways-user50", "old", ".copy"): "othertoken-" + "z" * 20}
for p, t in left.items():
    put(p, json.dumps({"token": t}))
put(os.path.join(root, "gateways-user50", "feature-status.json"), "{}")
other = json.loads(json.dumps(MASTER))
other["hosts"]["x"] = {"addr": "172.24.0.10", "image": 8660, "image_token": "othertoken-" + "z" * 20}
put(master, json.dumps(other))
r = sync()
ok(r.returncode != 0 and nothing_written() and "gateways.json.removed" in r.stderr and os.path.join("old", ".copy") in r.stderr
   and "feature-status" not in r.stderr and all(os.path.exists(p) for p in left),
   "a file the agent reads that still holds a token: refused and named, nothing deleted", r.stdout + r.stderr)
for p in left:
    os.remove(p)
os.makedirs(os.path.join(root, "hermes-ssh-keys"))
put(os.path.join(root, "hermes-ssh-keys", "id_ed25519"), "synthetic\n")
put(master, json.dumps(MASTER))
r = sync(AIBRIDGE_FW_SCRIPT=os.path.join(REPO, "docker-user-fw.sh"))
bot = read(botf)
ok("resolve-host shell key" in r.stdout and "GATE_TOKEN" in r.stdout,
   "with the resolve-host shell key: the sync says the proxy does not cover the gate token that account can read", r.stdout)
ok(r.returncode == 0 and "credproxy:" in r.stdout and "recreate_hermes.sh user50" in r.stdout, "sync: runs and says to recreate user50",
   r.stdout + r.stderr)
ok("cannot start a stopped speech service" in r.stdout, "speech behind a gate: the sync says web voice will not wake it", r.stdout)
ok(bot and not any(t in bot for t in REAL) and "credproxy:8080" in bot, "the bot's copy holds no real token", bot[:300])
b = json.loads(bot or "{}")
ok([x.get("url") for k in ("stt", "tts") for x in b.get(k, [])] == ["http://172.24.0.9:8620", "http://172.24.0.9:8621"],
   "speech (no token) keeps its real addresses: the voice proxy reads the same file and cannot reach the credential proxy", b.get("stt"))
ok(all(t in read(envf) and t in read(hostf) for t in REAL) and not any(t in read(os.path.join(cpd, "templates", "default.conf.template"))
                                                                     for t in REAL), "the env file and the host's copy hold the real tokens")
ok(all(os.path.exists(p) and stat.S_IMODE(os.stat(p).st_mode) == 0o600 for p in (envf, hostf)), "both are 0600")
h = json.loads(read(hostf) or "{}")
ok(h.get("gates", {}).get("g", {}).get("url") == "http://172.24.0.9:8700", "the host's copy has the real addresses", h.get("gates"))

# ops/opschat.py runs the gateway on this host: it must get the real addresses, and the bot's known-problems file
os.makedirs(os.path.join(root, "ops", "lib"))
shutil.copy(os.path.join(HERE, "opschat.py"), os.path.join(root, "ops"))
shutil.copy(os.path.join(HERE, "lib", "notify.py"), os.path.join(root, "ops", "lib"))
oc = load("opschat_under_test", os.path.join(root, "ops", "opschat.py"))
env = oc.gateway_env()
ok(os.path.samefile(env["GATEWAYS_CONFIG"], hostf) and env["FEATURE_STATUS"].endswith(os.path.join("gateways-user50", "feature-status.json")),
   "opschat: the gateway on this host reads the real entries while the proxy is on", env.get("GATEWAYS_CONFIG"))

# a changed route recreates the proxy through user50's own compose files
put(proxy_exists, "")
put(os.path.join(root, "docker-compose.override.yml"), "services: {}\n")
open(dlog, "w").close()
changed = json.loads(json.dumps(MASTER))
changed["hosts"]["g"]["image"] = 8661
put(master, json.dumps(changed))
r = sync(FAKE_AGENT="true aibridge_default aibridge_credproxy")
FILES = ["compose", "-f", "docker-compose.yml", "-f", "docker-compose.override.yml", "-f", "stacks/nonroot.user50.override.yml",
         "-f", "stacks/credproxy.user50.override.yml"]
ok(r.returncode == 0 and ["inspect", "-f", "{{.Id}}", "aibridge-credproxy"] in calls()
   and compose_calls() == [FILES + ["up", "-d", "--no-deps", "--force-recreate", "credproxy"]],
   "new routes: the container aibridge-credproxy is recreated with user50's compose files", (compose_calls(), r.stdout, r.stderr))

# ---- 2. ops/recreate_hermes.sh user50 ----
shutil.copy(os.path.join(HERE, "recreate_hermes.sh"), os.path.join(root, "ops"))
shutil.copy(os.path.join(HERE, "env_verdict.py"), os.path.join(root, "ops"))
recreate = os.path.join(root, "ops", "recreate_hermes.sh")


def run_recreate(*args):
    open(dlog, "w").close()
    return subprocess.run(["bash", recreate, "user50", *args], capture_output=True, text=True, timeout=120, env=ENV, cwd=TMP)


shutil.copy(os.path.join(REPO, "stacks", "nonroot.user50.override.yml"), os.path.join(root, "stacks"))
r = run_recreate()
ok(r.returncode == 2 and "credproxy.user50.override.yml" in r.stderr and not compose_calls(),
   "proxy on but its compose file not deployed: refused, nothing recreated", r.stderr)
shutil.copy(os.path.join(REPO, "stacks", "credproxy.user50.override.yml"), os.path.join(root, "stacks"))
r = run_recreate()
ok(compose_calls() == [FILES + ["up", "-d", "--no-deps", "credproxy"], FILES + ["up", "-d", "--no-deps", "--force-recreate", "hermes-agent"]],
   "recreate user50: the proxy first, then the agent, both with the override", (compose_calls(), r.stdout[-300:], r.stderr[-300:]))
ok(not any(x[:2] == ["rm", "-f"] for x in calls()), "the proxy container is not removed while the flag is set")
r = run_recreate("--web")
ok(compose_calls() == [FILES + ["up", "-d", "--no-deps", "--force-recreate", "web"]], "--web: the same compose files", compose_calls())
os.remove(os.path.join(root, "nonroot"))
r = run_recreate("--web")
ok(compose_calls() == [FILES[:5] + FILES[7:] + ["up", "-d", "--no-deps", "--force-recreate", "web"]],
   "without the marker ./nonroot the proxy's file (and this host's override) are still named", compose_calls())
open(dlog, "w").close()
r = run_recreate()
ok(r.returncode == 2 and "./nonroot" in r.stderr and not compose_calls(),
   "proxy on and no marker ./nonroot: the agent is not recreated as root next to the proxy", (r.returncode, r.stderr, compose_calls()))
put(os.path.join(root, "nonroot"), "")
ENV["FAKE_PROXY_FAILS"] = "1"
r = run_recreate()
del ENV["FAKE_PROXY_FAILS"]
ok(r.returncode == 1 and len(compose_calls()) == 1 and "remove \"credproxy\"" in r.stderr,
   "the proxy does not start: the agent is left alone and the way back is said", r.stderr)

# ops/stack_nonroot.sh off would make that root agent: refused before anything is stopped or changed
for f in ("stack_nonroot.sh", "nonroot_owners.py"):
    shutil.copy(os.path.join(HERE, f), os.path.join(root, "ops"))
put(os.path.join(root, ".env"), "")
open(dlog, "w").close()
r = subprocess.run(["bash", os.path.join(root, "ops", "stack_nonroot.sh"), "off", "user50"], capture_output=True, text=True,
                   timeout=60, env=ENV, cwd=TMP)
ok(r.returncode == 2 and "credential proxy" in r.stderr and os.path.exists(os.path.join(root, "nonroot"))
   and not any(x[:1] in (["stop"], ["run"], ["compose"]) for x in calls()),
   "stack_nonroot.sh off user50 with the proxy on: refused, marker and container untouched", (r.returncode, r.stderr))

# ---- 3. switching off ----
off = json.loads(json.dumps(MASTER))
del off["stacks"]["user50"]["credproxy"]
put(master, json.dumps(off))
r = sync()
aside = [d for d in os.listdir(root) if d.startswith("credproxy.off-")]
ok(r.returncode == 0 and not os.path.exists(envf) and len(aside) == 1 and REAL[0] in read(botf),
   "flag removed: the bot's copy is the real one again and the proxy's folder is moved aside", r.stdout + r.stderr)
ok(oc.gateway_env()["GATEWAYS_CONFIG"].endswith(os.path.join("gateways-user50", "gateways.json")), "opschat: back to the bot's file")
r = run_recreate()
FILES_OFF = FILES[:7]
ok(compose_calls() == [FILES_OFF + ["up", "-d", "--no-deps", "--force-recreate", "hermes-agent"]]
   and ["rm", "-f", "aibridge-credproxy"] in calls(),
   "recreate user50: without the proxy's file, and the container left behind (real tokens in its env) is removed",
   (compose_calls(), r.stdout[-300:], r.stderr[-300:]))

# ---- 4. the compose override: the proxy on a network of its own ----
over = read(os.path.join(REPO, "stacks", "credproxy.user50.override.yml"))
shared = read(os.path.join(REPO, "stacks", "credproxy.override.yml"))
svc = over.split("\n  credproxy:\n", 1)[-1].split("\nnetworks:\n", 1)[0]
ok("\n    networks:\n      - credproxy\n" in svc and "default" not in re.sub(r"#.*", "", svc), "the proxy is on its own network only", svc[-200:])
agent = over.split("\n  hermes-agent:\n", 1)[-1].split("\n  credproxy:\n", 1)[0]
ok(re.search(r"default: \{\}\n\s+credproxy:\n\s+gw_priority: -1", agent), "the agent stays on the default network, its way out", agent)
image = re.search(r"image: (\S+)", shared).group(1)
ok(f"image: {image}\n" in over and all(x in over for x in ("read_only: true", "cap_drop: [ALL]", "no-new-privileges:true")),
   "the same pinned, hardened nginx as the other stacks")

# ---- 5. docker-user-fw.sh lets that network out ----
fwlog = os.path.join(TMP, "restore.log")
put(os.path.join(shims, "iptables-restore"), f"#!/bin/sh\ncat > '{fwlog}'\n", 0o755)
put(os.path.join(shims, "iptables"), '#!/bin/sh\n[ "$1" = -D ] && exit 1\nexit 0\n', 0o755)
conf = os.path.join(TMP, "aibridge-fw")
script = os.path.join(TMP, "fw.sh")
put(script, read(os.path.join(REPO, "docker-user-fw.sh")).replace("CONF=/etc/default/aibridge-fw", f"CONF={conf}"))


def firewall(extra=""):
    put(conf, "LAN_CIDR=192.0.2.0/24\nEDGE_IP=192.0.2.7\n" + extra)
    put(fwlog, "")
    p = subprocess.run(["bash", script], capture_output=True, text=True, timeout=30, env=ENV)
    return p, read(fwlog).splitlines()


default = re.search(r"\$\{CREDPROXY_SUBNET:-([0-9./]+)\}", over).group(1)
p, rules = firewall()
rule = f"-A DOCKER-USER -s {default} -j RETURN"
ok(p.returncode == 0 and rule in rules and rules.index(rule) < rules.index("-A DOCKER-USER -j DROP"),
   "the firewall returns the override's default subnet before its final drop", (p.stderr, rules[-4:]))
p, rules = firewall("CREDPROXY_SUBNET=172.29.99.0/28\n")
ok("-A DOCKER-USER -s 172.29.99.0/28 -j RETURN" in rules, "CREDPROXY_SUBNET in the firewall's config replaces it", rules[-4:])
p, rules = firewall("CREDPROXY_SUBNET=0.0.0.0\n")
ok(p.returncode != 0 and not rules, "a CREDPROXY_SUBNET that is not a subnet: the firewall is left untouched", p.stderr)

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'credproxy_main_selftest: all ok'}")
sys.exit(1 if FAILS else 0)
