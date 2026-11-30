#!/usr/bin/env python3
"""Offline test of a guest in the waker (a brain-only stack: one Hermes container, Telegram only, no web tier).

Checks: stacks_add.py --guest writes a block with no "web"/"front", named after the container, with the guest's persist folder and its
telegram_env; a second run changes nothing. waker.Stack built from that block: web_up() is False without a docker call, a wake asked
for the web does not want it, the workdir and the Telegram hand-off file come from guests/<name>. gateways_sync.py writes a
"guest:<name>" entry into guests/<name>/gateways/gateways.json, skips "voice" for it, and refuses a guest with no folder.

Run from anywhere:  python3 -I ops/wake/guest_brain_only_selftest.py
"""
import contextlib, importlib.util, io, json, os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
OPS = os.path.dirname(HERE)
ok = True


def chk(cond, what):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + what, flush=True)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


tmp = tempfile.mkdtemp(prefix="guest-brain-only-")
gdir = os.path.join(tmp, "guests", "prueba")
os.makedirs(os.path.join(gdir, "persist"))
os.makedirs(os.path.join(gdir, "workdir"))
with open(os.path.join(gdir, ".env"), "w") as f:
    f.write("GUEST_NAME=prueba\nGUEST_SUBNET=172.28.40.0/24\nTELEGRAM_BOT_TOKEN=123:abc\nTELEGRAM_ALLOWED_USERS=42\n")

# ---- stacks_add.py --guest (CONF pointed at a temp file)
sa = load("stacks_add", os.path.join(HERE, "stacks_add.py"))
sa.CONF = os.path.join(tmp, "stacks.json")
cwd = os.getcwd()
os.chdir(tmp)
try:
    with contextlib.redirect_stdout(io.StringIO()) as out1:
        rc1 = sa.main("prueba", guest=True)
    first = json.load(open(sa.CONF))
    with contextlib.redirect_stdout(io.StringIO()) as out2:
        rc2 = sa.main("prueba", guest=True)
    second = json.load(open(sa.CONF))
finally:
    os.chdir(cwd)
blk = first["stacks"][0] if first["stacks"] else {}
chk(rc1 == 0 and len(first["stacks"]) == 1, "stacks_add --guest adds one block")
chk((blk.get("name"), blk.get("brain")) == ("guest-prueba", "guest-prueba"), "the block is named after the guest's container")
chk("web" not in blk and "front" not in blk and "bind" not in blk, "no web, front or bind: brain only")
chk(blk.get("persist_dir") == os.path.join(gdir, "persist"), "persist_dir is the guest's own folder")
chk(blk.get("telegram_env") == os.path.join(gdir, ".env"), "a guest with a bot gets telegram_env (the waker wakes it on a message)")
chk(rc2 == 0 and second == first and "already listed" in out2.getvalue(), "a second run changes nothing")
chk("brain only" in out1.getvalue(), "the output says it is brain only")

# ---- waker.Stack from that block (docker never called for the web)
w = load("waker", os.path.join(HERE, "waker.py"))
w.STATE_DIR = os.path.join(tmp, "state")
os.makedirs(w.STATE_DIR)
calls = []
real_running = w.running
w.running = lambda name: calls.append(name) or False
s = w.Stack(blk, 0)
chk((s.web, s.front, s.bind) == ([], "", ""), "a brain-only Stack has no web, no front and no bind")
calls.clear()
chk(s.web_up() is False and calls == [], "web_up() is False without asking docker")
chk(s.web_ready() is False, "web_ready() is False (no IndexError on an empty web list)")
chk(s.footprint_mb() == 0 and "" not in calls, "footprint skips the missing front")
chk(s.workdir == os.path.join(gdir, "workdir"), "the workdir comes from the guest's folder")
chk(os.path.join(gdir, "workdir", ".telegram.env") in s.tg_files and os.path.join(gdir, ".env") in s.tg_files,
    "the token is read from the guest's .env and its hand-off file")
chk(s.tg_on and s.tg_allowed in ({42}, {"42"}), "Telegram is on with the allowed id")
w.running = real_running

# a normal stack is unchanged: web, front and bind are kept
full = w.Stack({"name": "x", "bind": "172.28.9.1", "front": "stack-x-web", "web": ["stack-x-open-webui"], "brain": "stack-x-hermes",
                "persist_dir": os.path.join(tmp, "stacks", "x", "persist")}, 1)
chk((full.web, full.front, full.bind, full.port) == (["stack-x-open-webui"], "stack-x-web", "172.28.9.1", 3099), "a stack with a web tier keeps it")
try:
    w.Stack({"name": "y", "front": "f", "web": ["a"], "brain": "b", "persist_dir": tmp}, 2)
    chk(False, "a stack with a web tier still needs its bind")
except KeyError:
    chk(True, "a stack with a web tier still needs its bind")

# ---- gateways_sync.py with a guest:<name> entry
os.makedirs(os.path.join(tmp, "ops"))
master = {"hosts": {"g": {"addr": "10.0.0.9", "stt": 8620, "tts": 8630, "image": 8660, "gate_token": "tg"}},
          "stacks": {"guest:prueba": {"gpu": ["g"], "voice": ["g"]}, "guest:nadie": {"gpu": ["g"]}}}
json.dump(master, open(os.path.join(tmp, "ops", "gateways.json"), "w"))
r = subprocess.run([sys.executable, "-I", os.path.join(OPS, "gateways_sync.py")], cwd=tmp, capture_output=True, text=True)
gw = os.path.join(gdir, "gateways", "gateways.json")
got = json.load(open(gw)) if os.path.isfile(gw) else {}
chk(os.path.isfile(gw), "a guest's file goes to guests/<name>/gateways/gateways.json")
chk([h["name"] for h in got.get("stt", [])] == ["g"] and [h["name"] for h in got.get("image", [])] == ["g"] and "g" in got.get("gates", {}),
    "it carries the gpu host's stt, image and gate")
chk(not os.path.exists(os.path.join(gdir, "voice")) and "a guest has no voice container" in r.stdout, "\"voice\" is skipped for a guest, and said")
chk("GUEST_PINHOLES" in r.stdout, "the pinhole note is printed for a guest with LAN hosts")
chk(r.returncode == 1 and "guest:nadie: FAILED" in r.stderr and not os.path.exists(os.path.join(tmp, "guests", "nadie")),
    "a guest with no folder fails alone and no folder is made for it")

print("ALL OK" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
