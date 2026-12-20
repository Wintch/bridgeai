#!/usr/bin/env python3
"""Offline checks of the language the operator scripts write in: web_banner.sh, openwebui_setup.sh, revista_enable.sh, proxmox_add.sh,
image_smoke.sh and the guest battery's words. Each script runs in a temporary copy of the tree with fake curl, docker, ssh and openssl;
the welcome texts are synthetic. Run: python3 -I ops/ops_scripts_lang_selftest.py"""
import importlib.util, json, os, shutil, subprocess, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

OPS = os.path.dirname(os.path.abspath(__file__))
AIB = os.path.dirname(OPS)
for var in ("AIBRIDGE_LOCALES_DIR", "AIBRIDGE_LANGS", "AIBRIDGE_PREFS", "GATEWAYS_CONFIG", "WELCOME_LANG", "REVISTA_LANG", "ENV_FILE"):
    os.environ.pop(var, None)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


L = load("aibridge_lang", os.path.join(AIB, "aibridge_lang.py"))
WANT = {code: L.data("ops.ops_scripts_lang_selftest", code) for code in ("en", "es", "ru")}   # what each language must show
FAIL = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAIL.append(name)


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    if mode:
        os.chmod(path, mode)


def read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


# ------------------------------------------------------------------------------------------------------------------ the fake world
tree = tempfile.mkdtemp(prefix="tree-")
fake = tempfile.mkdtemp(prefix="bin-")
LOG = os.path.join(fake, "calls.jsonl")
FAKE = f"#!{sys.executable}\nimport json, os, sys\nargs = sys.argv[1:]\nLOG = {LOG!r}\n" + r'''
def record(**kw):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(kw) + "\n")
tool = os.path.basename(sys.argv[0])
if tool == "curl":
    url = next(a for a in args if a.startswith("http"))
    body = args[args.index("-d") + 1] if "-d" in args else None
    if "@-" in args:
        sys.stdin.read()
    if body is not None:
        record(url=url, body=body)
    if "-w" in args:
        print("200", end="")
    elif url.endswith("/signin"):
        print('{"token": "t"}')
    elif url.endswith("/banners"):
        print("[]")
    elif url.endswith("/audio/config"):
        print('{"tts": {}, "stt": {}}')
elif tool == "docker":
    record(docker=args)
    if args[:2] == ["inspect", "-f"]:
        print("true")
    elif args[0] == "exec" and args[2:4] == ["sh", "-c"]:
        sys.exit(1)
    elif args[0] == "run":
        sys.stdin.read()
        print("end  smoke checks done")
elif tool == "openssl":
    if args[0] == "x509":
        print("sha256 Fingerprint=AA:BB")
elif tool == "ssh":
    sys.stdin.read()
'''
for tool in ("curl", "docker", "openssl", "ssh"):
    write(os.path.join(fake, tool), FAKE, 0o755)
for name in ("web_banner.sh", "openwebui_setup.sh", "revista_enable.sh", "proxmox_add.sh", "image_smoke.sh"):
    write(os.path.join(tree, "ops", name), read(os.path.join(OPS, name)), 0o755)
shutil.copy(os.path.join(AIB, "aibridge_lang.py"), tree)
shutil.copytree(os.path.join(AIB, "locales"), os.path.join(tree, "locales"))
for code in ("en", "es", "ru"):
    write(os.path.join(tree, "locales", code, "welcome.md"), f"welcome {code}")
    write(os.path.join(tree, "locales", code, "welcome_starter.md"), f"starter {code}")
ENV = "LAN_IP=127.0.0.1\nWEB_PORT=1\nADMIN_EMAIL=a@example.com\nOPENWEBUI_ADMIN_PASSWORD=x\n"
write(os.path.join(tree, "stacks", "ana", ".env"), ENV)
write(os.path.join(tree, "RELEASE_NOTICE.txt"), "# texts: locales/<language>/release_notice.data.json\nid: r1\n")
for code, rid in (("en", "r1"), ("es", "r1"), ("ru", "r0")):     # the Russian text is still the previous release's
    write(os.path.join(tree, "locales", code, "release_notice.data.json"), json.dumps({"id": rid, "web": f"notice {code}"}))


def run(script, *args, env=None, stdin=""):
    """(exit code, stderr, the calls the fake tools saw)"""
    if os.path.exists(LOG):
        os.unlink(LOG)
    full = dict(os.environ, PATH=fake + os.pathsep + os.environ["PATH"], **(env or {}))
    r = subprocess.run(["bash", os.path.join(tree, "ops", script), *args], input=stdin, capture_output=True, text=True, env=full, cwd=tree)
    return r.returncode, r.stderr, [json.loads(l) for l in read(LOG).splitlines()]


def posted(calls, end):
    return [json.loads(c["body"]) for c in calls if c.get("url", "").endswith(end)]


# ------------------------------------------------------------------------------------------------------------------ web_banner.sh
for code in ("es", "ru", "en"):
    rc, err, calls = run("web_banner.sh", "ana", code, "welcome")
    b = (posted(calls, "/banners") or [{"banners": [{}]}])[0]["banners"][-1]
    check(f"web_banner welcome {code}: title and text of that language", (rc, b.get("title"), b.get("content")),
          (0, WANT[code]["title"], f"welcome {code}"))
for code, text in (("es", "notice es"), ("ru", "notice en")):
    rc, err, calls = run("web_banner.sh", "ana", code)
    b = (posted(calls, "/banners") or [{"banners": [{}]}])[0]["banners"][-1]
    check(f"web_banner release {code}: that language's notice, English when it has none for this release",
          (rc, b.get("content"), b.get("id")), (0, text, "actualizacion-r1"))
write(os.path.join(tree, "RELEASE_NOTICE.txt"), "id: r2\nweb_es: line es\n")
rc, err, calls = run("web_banner.sh", "ana", "es")
check("web_banner release: a web_<language> line is still read", (rc, (posted(calls, "/banners") or [{"banners": [{}]}])[0]["banners"][-1].get("content")), (0, "line es"))
rc, err, calls = run("web_banner.sh", "ana", "xx", "welcome")
check("web_banner: an unknown language stops before anything is asked", (rc, calls, "no language pack for xx" in err), (2, [], True))

# ------------------------------------------------------------------------------------------------------------------ openwebui_setup.sh


def preset(env):
    rc, err, calls = run("openwebui_setup.sh", env=dict({"OWUI_URL": "http://127.0.0.1:1", "LAN_IP": "127.0.0.1", "ENV_FILE": "stacks/ana/.env", "WELCOME": "1"}, **env))
    model = (posted(calls, "/models/create") or [{}])[0]
    banner = (posted(calls, "/banners") or [{"banners": [{}]}])[0]["banners"][-1]
    return rc, model.get("meta", {}).get("description"), banner.get("title"), banner.get("content")


def shown(code):
    return (0, WANT[code]["description"], WANT[code]["title"], f"welcome {code}")


for code in ("es", "ru"):
    check(f"openwebui_setup: WELCOME_LANG={code}", preset({"WELCOME_LANG": code}), shown(code))
check("openwebui_setup: no language anywhere: English", preset({}), shown("en"))
write(os.path.join(tree, "stacks", "ana", "gateways", "gateways.json"), '{"lang": "ru"}')
check("openwebui_setup: without WELCOME_LANG, the stack's own language", preset({}), shown("ru"))
write(os.path.join(tree, "stacks", "ana", "workdir", ".prefs.json"), '{"lang": "es"}')
check("openwebui_setup: the person's preference wins over the stack's", preset({}), shown("es"))
write(os.path.join(tree, "stacks", "ana", "workdir", ".starter-key"), "2026-01-01")
check("openwebui_setup: the trial-key text follows in the same language", preset({})[3], "welcome es\n\nstarter es")
# The main stack (the repo's own .env) keeps its workdir and its gateways in other folders (docker-compose.yml).
write(os.path.join(tree, ".env"), ENV)
write(os.path.join(tree, "gateways-user50", "gateways.json"), '{"lang": "ru"}')
MAIN = {"ENV_FILE": ".env", "WELCOME": "0"}
check("openwebui_setup: the main stack's own language (gateways-user50)", preset(MAIN)[1], WANT["ru"]["description"])
write(os.path.join(tree, "user1-workdir", ".prefs.json"), '{"lang": "es"}')
check("openwebui_setup: the main stack's person's preference (user1-workdir)", preset(MAIN)[1], WANT["es"]["description"])

# ------------------------------------------------------------------------------------------------------------------ revista_enable.sh
write(os.path.join(tree, "hub", "SKILL_revista.md"), "x")
write(os.path.join(tree, "hub", "hub_client.py"), "x")
write(os.path.join(tree, "hubdata", "people", "ana", ".attached"), "x")
rc, err, calls = run("revista_enable.sh", "ana")
prompt = next((c["docker"][-1] for c in calls if "create" in c.get("docker", [])), "")
check("revista: the Attention heading of each installed language",
      (rc, f"headed {WANT['es']['heading']}, {WANT['ru']['heading']}, Attention in English" in prompt, "(English if you do not know)" in prompt),
      (0, True, True))

# ------------------------------------------------------------------------------------------------------------------ proxmox_add.sh
for answer, code in (("y", 0), (WANT["es"]["yes"], 0), ("n", 1), ("", 1)):
    rc, err, calls = run("proxmox_add.sh", env={"AIBRIDGE_HOST": "u@h"}, stdin=f"hv1\nhttps://10.0.0.1:8006\na@pve!b\nsecret\n{answer}\n")
    check(f"proxmox_add: answer {answer!r}", rc, code)

# ------------------------------------------------------------------------------------------------------------------ image_smoke.sh
rc, err, calls = run("image_smoke.sh", "img")
args = next((c["docker"] for c in calls if c.get("docker", [""])[0] == "run"), [])
check("image_smoke: the drawn sample has the Spanish and the Russian word",
      (rc, f"SAMPLE_DRAW={WANT['es']['greeting']} {WANT['ru']['greeting']}" in args), (0, True))

# ------------------------------------------------------------------------------------------------------------------ the guest battery
ag = load("ask_guest", os.path.join(OPS, "ask_guest.py"))
tasks = {t["id"]: t for t in ag.load_battery()["tasks"]}
check("battery: the Spanish and the Russian task send their language's words", (tasks["chat"]["message"], tasks["ru"]["message"]),
      (WANT["es"]["battery_chat"], WANT["ru"]["battery_ru"]))
with open(ag.BATTERY, encoding="utf-8") as f:
    plain = json.load(f)["tasks"]
english, drift = L.data("ops.guest_battery", "en"), []
for t in plain:
    for key, value in english.get(t["id"], {}).items():
        if (t.get(key) if not isinstance(value, dict) else {k: t.get(key, {}).get(k) for k in value}) != value:
            drift.append(f"{t['id']}.{key}")
check("battery: the en pack holds the English written in the battery, for every task", (drift, sorted(english)), ([], sorted(t["id"] for t in plain)))
ag.HERE = os.path.join(tempfile.mkdtemp(), "ops")          # no language packs beside it
check("battery: without the packs the English words stay", ag.load_battery()["tasks"][1]["message"], WANT["en"]["battery_ru"])

print("ops_scripts_lang_selftest: " + ("all ok" if not FAIL else "FAILED: " + "; ".join(FAIL)))
sys.exit(1 if FAIL else 0)
