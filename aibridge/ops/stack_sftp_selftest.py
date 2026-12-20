#!/usr/bin/env python3
"""Offline test of ops/stack_sftp.py: which folders the person sees (never dot entries, links or the system ones), the generated compose file (no secret in it,
dropped capabilities, bound to the stack's LAN address), the password (shape, only a verifiable hash on disk, 0600), and that a link put in a folder's place
serves nothing at any container start (a fake docker resolves mount sources, the real entrypoint checks them). The real container is not part of this
offline run: set SFTP_TEST_DOCKER=1 to also build the image (aibridge/sftp/) and upload over SFTP with the account of a stack that runs unprivileged
(ops/stack_nonroot.sh).

Run from anywhere:  python3 -I ops/stack_sftp_selftest.py
"""
import importlib.util, json, os, re, stat, subprocess, sys, tempfile
import atexit as _a, shutil as _s, signal as _g
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_a.register(_s.rmtree, tempfile.tempdir, True)
_g.signal(_g.SIGTERM, lambda *_: sys.exit(143))
HERE = os.path.dirname(os.path.abspath(__file__))
ok = True
def chk(what, got, want=True):
    global ok; good = got == want; ok &= good
    print(("ok   " if good else "FAIL ") + what + ("" if good else f"  got={got!r} want={want!r}"), flush=True)

root = tempfile.mkdtemp(); os.environ["AIBRIDGE_ROOT"] = root
spec = importlib.util.spec_from_file_location("stack_sftp", os.path.join(HERE, "stack_sftp.py")); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
sd = os.path.join(root, "stacks", "user20"); wd = os.path.join(sd, "workdir")
for d in ("web", "descargas", "jobs", "venvs", "hub", ".hermes", "deliver", "bad'name", "with space"):
    os.makedirs(os.path.join(wd, d))
os.symlink("/etc", os.path.join(wd, "link-to-etc"))
open(os.path.join(wd, ".gateway-log.jsonl"), "w").write("{}"); open(os.path.join(wd, "notes.txt"), "w").write("x")
open(os.path.join(sd, ".env"), "w").write("LAN_IP=192.168.9.9\nOTHER=1\n")

chk("the person sees folders, never dot entries, links, files at the top, the quote-bearing name or the system folders", m.exposed(wd), ["deliver", "descargas", "web", "with space"])
chk("a denied folder can be added to the list", m.exposed(wd, ("jobs", "venvs", "hub", "web")), ["deliver", "descargas", "with space"])
chk("a missing workdir shows nothing", m.exposed(os.path.join(root, "none")), [])
pw = m.new_password()
chk("the password is five groups of four from a no-lookalike alphabet", bool(re.fullmatch(r"([A-HJ-NP-Z2-9]{4}-){4}[A-HJ-NP-Z2-9]{4}", pw)) and len({m.new_password() for _ in range(20)}) == 20)
h = m.hash_password(pw)
salt = h.split("$")[2]
chk("the hash is a salted SHA-512 that verifies, and does not contain the password", h.startswith("$6$") and subprocess.run(["openssl", "passwd", "-6", "-salt", salt, pw], capture_output=True, text=True).stdout.strip() == h and pw not in h)
chk("a wrong password does not verify", subprocess.run(["openssl", "passwd", "-6", "-salt", salt, "wrong"], capture_output=True, text=True).stdout.strip() != h)
text = m.compose("user20", wd, m.exposed(wd), m.lan_ip(os.path.join(sd, ".env")), 2230)
chk("the compose binds to the stack's LAN address and the chosen port", '"192.168.9.9:2230:2222"' in text)
chk("it drops every capability and adds only sshd's, no privileged mode, read-only image, no new privileges", ("cap_drop: [ALL]" in text, "privileged" in text, "read_only: true" in text, "no-new-privileges" in text, "SYS_ADMIN" in text), (True, False, True, True, False))
chk("each exposed folder is mounted read-write under the chroot, the hash and the host key from the stack's sftp folder", all(f"{wd}/{f}:/srv/view/{f}" in text for f in ("web", "deliver", "descargas")) and "/config/passhash:ro" in text and "/config/hostkeys" in text)
chk("nothing from the workdir's dot entries or system folders is mounted", all(x not in text for x in ("/jobs", "/venvs", "/.gateway-log", "/.hermes", "link-to-etc")), True)
chk("no password or hash is in the compose file", pw not in text and "$6$" not in text)
chk("without a LAN_IP the service binds to the loopback only", m.lan_ip(os.path.join(root, "none")), "127.0.0.1")
# passwd end to end: the hash lands in the stack's folder with mode 0600 and the password is printed once
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "stack_sftp.py"), "passwd", "user20"], env=dict(os.environ, AIBRIDGE_ROOT=root), capture_output=True, text=True)
p = os.path.join(sd, "sftp", "passhash"); shown = re.search(r"\n    ([A-Z2-9-]{24})\n", r.stdout); who = re.search(r"User: (u[a-z2-9]{7})\n", r.stdout)
chk("passwd prints the password once and stores a 0600 hash that matches it", bool(shown) and stat.S_IMODE(os.stat(p).st_mode) == 0o600 and subprocess.run(["openssl", "passwd", "-6", "-salt", open(p).read().split("$")[2], shown.group(1)], capture_output=True, text=True).stdout.strip() == open(p).read().strip())
chk("the stored hash is not the printed password", shown.group(1) not in open(p).read())
chk("passwd also gives a random account name, kept in a 0600 file", bool(who) and open(os.path.join(sd, "sftp", "username")).read().strip() == who.group(1) and stat.S_IMODE(os.stat(os.path.join(sd, "sftp", "username")).st_mode) == 0o600 and len({m.new_username() for _ in range(20)}) == 20)
chk("the account name is not in the compose file, only the file that holds it", who.group(1) not in text and "/config/username:ro" in text)
bad = subprocess.run([sys.executable, "-I", os.path.join(HERE, "stack_sftp.py"), "up", "../etc"], env=dict(os.environ, AIBRIDGE_ROOT=root), capture_output=True, text=True)
chk("a path-like stack name is refused", bad.returncode == 2)
noup = subprocess.run([sys.executable, "-I", os.path.join(HERE, "stack_sftp.py"), "up", "user20", "--port", "80"], env=dict(os.environ, AIBRIDGE_ROOT=root), capture_output=True, text=True)
chk("a privileged port is refused", noup.returncode == 2)
# Unprivileged stacks: the account follows the stack (marker stacks/STACK/nonroot + STACK_SHARED_GID), the image's entrypoint takes it, one uid everywhere
chk("a root stack keeps the root account and umask 022", m.identity("user20"), (0, 0, "022"))
open(os.path.join(sd, "nonroot"), "w").close()
chk("an unprivileged stack without a shared group: the agent's uid and group, umask 007", m.identity("user20"), (10001, 10001, "007"))
open(os.path.join(sd, ".env"), "a").write("STACK_SHARED_GID=10002\n")
chk("an unprivileged stack with STACK_SHARED_GID: the agent's uid, that group, umask 007", m.identity("user20"), (10001, 10002, "007"))
t7 = m.compose("user20", wd, m.exposed(wd), "192.168.9.9", 2230, who=m.identity("user20"))
chk("the unprivileged compose file names the account's uid, group and umask (not secret), the rest unchanged",
    ('SFTP_UID: "10001"' in t7, 'SFTP_GID: "10002"' in t7, 'SFTP_UMASK: "007"' in t7, t7.replace("10001", "0").replace("10002", "0").replace('"007"', '"022"') == m.compose("user20", wd, m.exposed(wd), "192.168.9.9", 2230)),
    (True, True, True, True))
chk("the default compose (a root stack) says uid 0, group 0, umask 022", all(x in text for x in ('SFTP_UID: "0"', 'SFTP_GID: "0"', 'SFTP_UMASK: "022"')))
df = open(os.path.join(os.path.dirname(HERE), "Dockerfile.hermes-agent")).read()
chk("the account's agent uid is the image's AGENT_UID", re.search(r"^ARG AGENT_UID=(\d+)$", df, re.M).group(1), str(m.AGENT_UID))
sftp_dir = os.path.join(os.path.dirname(HERE), "sftp")
ep, sc = open(os.path.join(sftp_dir, "entrypoint.sh")).read(), open(os.path.join(sftp_dir, "sshd_config")).read()
chk("sshd's ForceCommand takes the umask from the entrypoint, nothing else is templated but the user", ("internal-sftp -u __UMASK__" in sc, sorted(set(re.findall(r"__[A-Z]+__", sc)))), (True, ["__UMASK__", "__USER__"]))
chk("the entrypoint defaults to the old account (0:0, umask 022) and only takes numbers and a umask from its list",
    all(x in ep for x in ('uid="${SFTP_UID:-0}"', 'gid="${SFTP_GID:-0}"', 'um="${SFTP_UMASK:-022}"', "002|007|022|027|077)")))
for bad_env, why in (({"SFTP_UID": "0; rm -rf /"}, "uid"), ({"SFTP_GID": "-1"}, "gid"), ({"SFTP_UMASK": "000"}, "umask")):
    cfgd = tempfile.mkdtemp(); open(os.path.join(cfgd, "username"), "w").write("uabcdefg"); open(os.path.join(cfgd, "passhash"), "w").write("$6$x$y")
    run = tempfile.mkdtemp()
    probe = ep.replace("/config/", cfgd + "/").replace("/run/", run + "/").replace("/etc/passwd.template", "/etc/passwd")
    probe = probe.split("{ cat /etc/passwd;")[0]   # stop before anything is written
    rr = subprocess.run(["sh", "-c", probe], env=dict(os.environ, **bad_env), capture_output=True, text=True)
    chk(f"the entrypoint refuses a bad {why}", rr.returncode == 1 and "bad SFTP" in rr.stderr)

os.makedirs(os.path.join(sd, "sftp"), exist_ok=True)
chk("no compose file yet: no current port", m.current_port("user20"), None)
open(os.path.join(sd, "sftp", "docker-compose.yml"), "w").write(m.compose("user20", wd, ["web"], "192.168.9.9", 51711))
chk("`up` without --port keeps the port the stack's SFTP has now", m.current_port("user20"), 51711)

old_style = "\n".join(l for l in m.compose("user20", wd, ["jobfinder", "web"], "192.168.9.9", 51711).split("\n") if "SFTP_" not in l and l != "    environment:")
ft = m.follow_text(old_style, (10001, 10002, "007"))
chk("follow: a compose file from before unprivileged-stack support gets the account block, nothing else changes",
    ft == m.compose("user20", wd, ["jobfinder", "web"], "192.168.9.9", 51711, who=(10001, 10002, "007")))
chk("follow: back to root, and following twice changes nothing", (m.follow_text(ft, (0, 0, "022")) == m.compose("user20", wd, ["jobfinder", "web"], "192.168.9.9", 51711), m.follow_text(ft, (10001, 10002, "007")) == ft), (True, True))
chk("follow refuses a compose file this tool did not write", m.follow_text("services: {}\n", (0, 0, "022")), None)

# the note beside the folders (README.txt): every installed language's, English last, mounted over the image's English one
packs = tempfile.mkdtemp()
for code, note in (("aa", "note aa\n"), ("de", None), ("en", "note en\n"), ("fr", "note fr\n")):
    os.makedirs(os.path.join(packs, code))
    open(os.path.join(packs, code, "pack.json"), "w").write('{"code": "%s"}' % code)
    if note:
        open(os.path.join(packs, code, "sftp_readme.txt"), "w").write(note)
os.environ["AIBRIDGE_LOCALES_DIR"] = packs
chk("the note holds each installed language's text once, English last; a language without one adds nothing", m.readme_text(), "note aa\n\nnote fr\n\nnote en\n")
note = m.write_readme("user20")
chk("it is written in the stack's sftp folder, readable by any account", (note, open(note).read() == m.readme_text(), stat.S_IMODE(os.stat(note).st_mode)), (os.path.join(sd, "sftp", "README.txt"), True, 0o644))
tn = m.compose("user20", wd, ["web"], "192.168.9.9", 2230, readme=note)
chk("the compose file mounts it read-only over the image's", f"      - {note}:/srv/view/README.txt:ro\n" in tn)
chk("follow keeps that mount", f"{note}:/srv/view/README.txt:ro" in m.follow_text(tn, (10001, 10002, "007")))
os.environ["AIBRIDGE_LOCALES_DIR"] = os.path.join(packs, "none")
chk("with no language packs nothing is written or mounted: the image's English note stays", (m.write_readme("user20"), "README.txt" in m.compose("user20", wd, ["web"], "192.168.9.9", 2230)), (None, False))
os.environ.pop("AIBRIDGE_LOCALES_DIR")
image_note = open(os.path.join(sftp_dir, "README.txt"), encoding="utf-8").read()
chk("the image's note is the English pack's", image_note, open(os.path.join(os.path.dirname(HERE), "locales", "en", "sftp_readme.txt"), encoding="utf-8").read())
chk("the image copies it beside the person's folders", "COPY README.txt /srv/view/README.txt" in open(os.path.join(sftp_dir, "Dockerfile")).read())
chk("with the repository's packs the note ends with the English one and has more than it", m.readme_text().endswith("\n" + image_note) and m.readme_text() != image_note)

# The agent owns the workdir: it can put a link where a shown folder was, at any moment, and docker follows a link in a mount source every time it
# starts a container (`up`, `follow`, its own restart policy, a host reboot). A fake docker models that (a mount is a link to what the source
# resolves to at the start) and runs the real entrypoint up to the point where it writes the account: what it lets through is what sshd would serve.
FAKE_DOCKER = r"""
import json, os, re, shutil, subprocess, sys
S = os.environ["FAKE_STATE"]; a = sys.argv[1:]; root = os.path.join(S, "root")
open(os.path.join(S, "calls"), "a").write(json.dumps(a) + "\n")
def swap(var):                       # the agent acting in a window: "name=target", once
    name, _, target = os.environ.get(var, "").partition("=")
    if name and not os.path.exists(os.path.join(S, var)):
        open(os.path.join(S, var), "w").close()
        os.rename(name, name + ".aside"); os.symlink(target, name)
made = os.path.join(S, "container")   # what the container was made from: a restart does not read the compose file again
def start():
    compose = open(made).read()
    shutil.rmtree(root, True); os.makedirs(root + "/srv/view"); os.makedirs(root + "/run")
    open(root + "/srv/view/README.txt", "w").write("the image's note\n")
    result = {"serving": False, "err": ""}
    swap("FAKE_SWAP_BEFORE_MOUNT")
    for line in compose.split("\n"):
        v = re.fullmatch(r"      - (/[^:]+):(/[^:]+?)(:ro)?", line.rstrip())
        if not v:
            continue
        src, dst = v.group(1), root + v.group(2)
        if not os.path.exists(src):
            if os.path.islink(src):
                result["err"] = "mount source: a dangling link"; break
            os.makedirs(src)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.isfile(dst):
            os.remove(dst)
        os.symlink(os.path.realpath(src), dst)
    else:
        swap("FAKE_SWAP_AFTER_MOUNT")
        ep = open(os.environ["FAKE_ENTRYPOINT"]).read().split("{ cat /etc/passwd.template;")[0]
        ep = re.sub("/config/|/run/|/srv/view|/srv/workdir", lambda m: root + m.group(0), ep)   # one pass: root may hold "/run/"
        env = dict(os.environ, **dict(re.findall(r'^      (SFTP_[A-Z]+): "([0-9]+)"$', compose, re.M)))
        r = subprocess.run(["sh", "-c", ep], env=env, capture_output=True, text=True, timeout=30)
        result = {"serving": r.returncode == 0, "err": r.stderr}
    json.dump(result, open(os.path.join(S, "state"), "w"))
if a[:1] == ["run"]:                 # the question put to the image: does its entrypoint mention this?
    if os.environ.get("FAKE_RUN_ERROR"):
        print(os.environ["FAKE_RUN_ERROR"], file=sys.stderr); sys.exit(125)
    image = a[a.index("-q") - 1]
    ep = os.environ["FAKE_OLD_ENTRYPOINT" if image == os.environ.get("FAKE_OLD_IMAGE") else "FAKE_ENTRYPOINT"]
    sys.exit(0 if a[a.index("-q") + 1] in open(ep).read() else 1)
if a[:1] == ["compose"] and "up" in a:
    if os.environ.get("FAKE_COMPOSE_FAILS"):
        sys.exit(1)
    shutil.copy(a[a.index("-f") + 1], made); start()
elif a[:1] == ["compose"] and "down" in a:
    if os.environ.get("FAKE_COMPOSE_FAILS"):
        sys.exit(1)
    if os.path.exists(made):
        os.remove(made)
elif a[:1] == ["restart"]:
    start()
elif a[:1] == ["inspect"]:
    if not os.path.exists(made):
        sys.exit(1)
    if ".Mounts" in a[a.index("-f") + 1]:
        print("\n".join(re.findall(r"^      - /[^:]+:(/[^:\n]+?)(?::ro)? *$", open(made).read(), re.M)))
    else:
        print("running" if json.load(open(os.path.join(S, "state")))["serving"] else "restarting")
"""
box = tempfile.mkdtemp(); shims = os.path.join(box, "shims"); state = os.path.join(box, "docker"); os.makedirs(shims); os.makedirs(state)
open(os.path.join(shims, "docker"), "w").write(f"#!{sys.executable} -IB\n{FAKE_DOCKER}"); os.chmod(os.path.join(shims, "docker"), 0o755)
entry = os.path.join(sftp_dir, "entrypoint.sh")
old_entry = os.path.join(box, "old-entrypoint.sh"); open(old_entry, "w").write('#!/bin/sh\nuid="${SFTP_UID:-0}"\n')
ENV = dict(os.environ, AIBRIDGE_ROOT=root, PATH=shims + os.pathsep + os.environ["PATH"], FAKE_STATE=state, FAKE_ENTRYPOINT=entry,
           FAKE_OLD_ENTRYPOINT=old_entry, DOCKER_HOST="unix:///nonexistent")
ad = os.path.join(root, "stacks", "att"); aw = os.path.join(ad, "workdir"); asd = os.path.join(ad, "sftp"); cf = os.path.join(asd, "docker-compose.yml")
os.makedirs(asd); os.makedirs(os.path.join(aw, "web")); os.makedirs(os.path.join(aw, "descargas")); os.makedirs(os.path.join(aw, ".hermes"))
open(os.path.join(aw, "web", "index.html"), "w").write("mine"); open(os.path.join(aw, ".hermes", "state"), "w").write("bot")
open(os.path.join(asd, "username"), "w").write("uabcdefg\n"); open(os.path.join(asd, "passhash"), "w").write("$6$x$y\n")
outside = os.path.join(box, "host-only"); os.makedirs(outside); open(os.path.join(outside, "secret.env"), "w").write("x")

def tool(*args, **env):
    return subprocess.run([sys.executable, "-I", "-B", os.path.join(HERE, "stack_sftp.py"), *args], env=dict(ENV, **env), capture_output=True, text=True, timeout=60)
def docker_restart(**env):
    subprocess.run(["docker", "restart", "stack-att-sftp"], env=dict(ENV, **env), check=True, timeout=60)
def served():
    """What the SFTP account can read: every file of every folder, or nothing when the container refused to start."""
    p = os.path.join(state, "state")
    if not os.path.exists(p) or not json.load(open(p))["serving"]:
        return []
    view = os.path.join(state, "root", "srv", "view")
    return sorted(f"{d}/{f}" for d in os.listdir(view) if os.path.isdir(os.path.join(view, d)) for f in os.listdir(os.path.join(view, d)))
def replace(name, target):
    os.rename(os.path.join(aw, name), os.path.join(box, "aside")); os.symlink(target, os.path.join(aw, name))
def put_back(name):
    os.remove(os.path.join(aw, name)); os.rename(os.path.join(box, "aside"), os.path.join(aw, name))
def forget_swaps():
    for f in ("FAKE_SWAP_BEFORE_MOUNT", "FAKE_SWAP_AFTER_MOUNT"):
        if os.path.exists(os.path.join(state, f)):
            os.remove(os.path.join(state, f))

r = tool("up", "att")
chk(f"with real folders `up` starts a container that serves them ({r.stderr.strip()[-200:]})", (r.returncode, served()), (0, ["web/index.html"]))
if not os.path.exists(cf):     # everything below starts from this compose file
    print("SOME FAILED"); sys.exit(1)
chk("the whole workdir is mounted read-only for the check, outside the chroot",
    (f"      - {aw}:/srv/workdir:ro\n" in open(cf).read(), "ChrootDirectory /srv/view\n" in sc), (True, True))
replace("web", outside); docker_restart()
chk("a shown folder swapped for a link to a host folder: a restart serves nothing", served(), [])
chk("and says which one", "'web'" in json.load(open(os.path.join(state, "state")))["err"])
chk("`status` shows that the container does not run", "restarting" in tool("status", "att").stdout)
put_back("web"); docker_restart()
chk("the folder put back: it serves again", served(), ["web/index.html"])
replace("web", ".hermes"); docker_restart()
chk("a link to a dot folder of the workdir (the bot's own state) is not served either", served(), [])
put_back("web")
def undo_window(name):
    """After a swap the fake made in a window: the link away, what it moved aside back."""
    os.remove(os.path.join(aw, name)); os.rename(os.path.join(aw, name + ".aside"), os.path.join(aw, name)); forget_swaps()
tool("up", "att", FAKE_SWAP_BEFORE_MOUNT=f"{aw}/web={outside}")
chk("swapped between `up` looking at the folders and docker mounting them: nothing is served", served(), [])
undo_window("web")
# mounted through a link to the host, then before the check a link that the container resolves to that very mount: the name itself is looked at
replace("web", outside)
docker_restart(FAKE_SWAP_AFTER_MOUNT=f"{aw}/web={state}/root/srv/view/web")
chk("a link back to the mounted folder, put just before the check, does not pass it", served(), [])
undo_window("web"); put_back("web")
tool("up", "att")
replace("web", outside)
open(os.path.join(ad, "nonroot"), "w").close()
r = tool("follow", "att")
chk("`follow` recreating over a swapped folder serves nothing", (r.returncode, served()), (0, []))
put_back("web"); os.remove(os.path.join(ad, "nonroot"))
tool("follow", "att")
chk("`follow` with the real folder serves it", served(), ["web/index.html"])
os.makedirs(os.path.join(aw, "README.txt")); os.makedirs(os.path.join(aw, "end "))
chk("a folder named like the note, or with a space at an end, is not shown", m.exposed(aw), ["descargas", "web"])
os.rmdir(os.path.join(aw, "README.txt")); os.rmdir(os.path.join(aw, "end "))
# an installation from before the check: the image without it, the compose file without the workdir mount
now_text = open(cf).read(); before_text = now_text.replace(f"      - {aw}:/srv/workdir:ro\n", "")
os.remove(os.path.join(state, "calls"))
r = tool("up", "att", FAKE_ENTRYPOINT=old_entry)
calls = [json.loads(x)[0] for x in open(os.path.join(state, "calls"))]
chk("`up` with an image that has no folder check starts nothing and says to rebuild it",
    (r.returncode, "compose" in calls, "docker build" in r.stderr, open(cf).read() == now_text), (1, False, True, True))
open(cf, "w").write(before_text)
chk("`status` warns about a compose file from before the check", "before the folder check" in tool("status", "att").stdout)
r = tool("follow", "att", FAKE_ENTRYPOINT=old_entry)
chk("`follow` does not recreate it on an image without the check", (r.returncode, open(cf).read() == before_text), (1, True))
r = tool("follow", "att")
chk("`follow` adds the workdir mount to it, the same folders", (r.returncode, open(cf).read() == now_text, served()), (0, True, ["web/index.html"]))
chk("`status` no longer warns", "before the folder check" in tool("status", "att").stdout, False)

def calls_made():
    p = os.path.join(state, "calls")
    return [json.loads(x) for x in open(p)] if os.path.exists(p) else []
def container_from(text):
    """A container made from this compose text (by the tool of its time, or by hand), then started by docker itself."""
    open(os.path.join(state, "container"), "w").write(text); docker_restart()
def refusal():
    return json.load(open(os.path.join(state, "state")))["err"]
def folder_line(name):
    return f"      - {aw}/{name}:/srv/view/{name}\n"

# a compose file from before the check holds no folder the check would refuse for good
os.makedirs(os.path.join(aw, "README.txt")); os.makedirs(os.path.join(aw, "end "))
open(cf, "w").write(before_text + folder_line("README.txt") + folder_line("end "))
r = tool("follow", "att")
chk(f"`follow` on it drops a folder named like the note, or ending in a space, which `up` showed then ({r.stderr.strip()[-200:]})",
    (r.returncode, open(cf).read() == now_text, served()), (0, True, ["web/index.html"]))
os.rmdir(os.path.join(aw, "README.txt")); os.rmdir(os.path.join(aw, "end "))
# the same root under another spelling (a linked ~/aibridge): the paths come from the compose file itself
alias = os.path.join(box, "alias"); os.symlink(root, alias)
open(cf, "w").write(before_text.replace(root + "/", alias + "/"))
r = tool("follow", "att")
chk(f"`follow` takes a compose file that spells the root another way ({r.stderr.strip()[-200:]})",
    (r.returncode, open(cf).read() == now_text.replace(root + "/", alias + "/"), served()), (0, True, ["web/index.html"]))
# the image asked about is the one the compose file runs, not the one this run would default to
mine = before_text.replace("    image: aibridge-sftp:latest\n", "    image: my-sftp:old\n")
open(cf, "w").write(mine)
r = tool("follow", "att", FAKE_OLD_IMAGE="my-sftp:old")
chk("`follow` asks the compose file's own image and leaves an old one alone",
    (mine != before_text, r.returncode, open(cf).read() == mine, "docker build -t my-sftp:old" in r.stderr), (True, 1, True, True))
chk("the message says to bring sftp/ to the host before building", "copy the repository's sftp/" in r.stderr)
chk("`status` says the same, about that image", all(x in tool("status", "att").stdout for x in ("copy the repository's sftp/", "docker build -t my-sftp:old")))
r = tool("follow", "att", FAKE_RUN_ERROR="Cannot connect to the Docker daemon")
chk("when docker cannot run the image, the message says what docker said", (r.returncode, "Cannot connect to the Docker daemon" in r.stderr), (1, True))
# `docker compose up` fails: the new compose file is there, the container from before is still the one running
open(cf, "w").write(before_text); container_from(before_text)
r = tool("follow", "att", FAKE_COMPOSE_FAILS="1")
chk("a failed recreate is reported, not announced as done", (r.returncode != 0, "docker compose failed" in r.stderr, "account now" in r.stdout), (True, True, False))
chk("`status` looks at the container: it still warns", (open(cf).read() == now_text, "before the folder check" in tool("status", "att").stdout), (True, True))
r = tool("follow", "att")
chk("`follow` again recreates that container although the compose file has not changed",
    (r.returncode, "nothing to do" in r.stdout, served()), (0, False, ["web/index.html"]))
out = tool("status", "att").stdout
chk("and `status` is quiet", ("before the folder check" in out, out.split("\n")[0]), (False, "container: running"))
os.remove(os.path.join(state, "calls"))
r = tool("follow", "att")
chk("with a checked container `follow` has nothing to do", ("nothing to do" in r.stdout, any(c[:1] == ["compose"] for c in calls_made())), (True, False))
# `up` with every folder turned into a link has nothing to show: a container from before the check must not stay behind
for d in ("web", "descargas"):
    os.rename(os.path.join(aw, d), os.path.join(box, d + ".kept")); os.symlink(outside, os.path.join(aw, d))
open(cf, "w").write(before_text); container_from(before_text)
r = tool("up", "att", FAKE_COMPOSE_FAILS="1")
chk("when it cannot be removed, `up` says so and how to do it", "docker rm -f stack-att-sftp" in r.stderr)
r = tool("up", "att")
chk("`up` with nothing to show removes a container made before the check",
    (r.returncode, os.path.exists(os.path.join(state, "container")), "removing it" in r.stderr), (1, False, True))
open(cf, "w").write(now_text); container_from(now_text)
r = tool("up", "att")
chk("and leaves a checked one, which refuses by itself", (r.returncode, os.path.exists(os.path.join(state, "container")), served()), (1, True, []))
for d in ("web", "descargas"):
    os.remove(os.path.join(aw, d)); os.rename(os.path.join(box, d + ".kept"), os.path.join(aw, d))
# a space at the start of a name survives the compose file: still shown
os.makedirs(os.path.join(aw, " lead")); open(os.path.join(aw, " lead", "a"), "w").write("a")
r = tool("up", "att")
chk("a folder whose name starts with a space is shown and served", served(), [" lead/a", "web/index.html"])
os.remove(os.path.join(aw, " lead", "a")); os.rmdir(os.path.join(aw, " lead"))
tool("up", "att")
replace("web", outside); docker_restart()
chk("the refusal says how to get back without showing denied folders", "--deny" in refusal())
put_back("web")
# the entrypoint alone, on compose files the tool would not write today
bare = "".join(l for l in before_text.splitlines(True) if "/srv/view/" not in l)
container_from(bare)
chk("without the workdir mount nothing starts, even with no folder to compare, and it says to run `follow`",
    (json.load(open(os.path.join(state, "state")))["serving"], "stack_sftp.py follow" in refusal()), (False, True))
for odd in ("README.txt", ".x", "..y"):
    os.symlink(outside, os.path.join(aw, odd))
    container_from(now_text + folder_line(odd))
    chk(f"a mount named {odd} that is not that folder of the workdir is not served", (served(), f"'{odd}'" in refusal()), ([], True))
    os.remove(os.path.join(aw, odd))
container_from(now_text)
chk("the unchanged compose file serves again", served(), ["web/index.html"])

if os.environ.get("SFTP_TEST_DOCKER") == "1":
    # The real image: build it, start it as an unprivileged stack's account on a setgid folder, upload a file and make a folder over SFTP (password through
    # SSH_ASKPASS), and look at what landed: the agent's uid, the stack's group, nothing for others.
    import socket, time
    img = "aibridge-sftp:selftest"
    b = subprocess.run(["docker", "build", "-q", "-t", img, sftp_dir], capture_output=True, text=True, timeout=900)
    chk("the sftp image builds", b.returncode == 0)
    gid = os.getgid()
    dsd = os.path.join(root, "dock"); os.makedirs(os.path.join(dsd, "hostkeys")); web = os.path.join(dsd, "web"); os.makedirs(web); os.chmod(web, 0o2777)
    pw = m.new_password(); open(os.path.join(dsd, "passhash"), "w").write(m.hash_password(pw) + "\n"); open(os.path.join(dsd, "username"), "w").write("us7test1\n")
    with socket.socket() as so:
        so.bind(("127.0.0.1", 0)); port = so.getsockname()[1]
    name = f"sftp-selftest-{os.getpid()}"
    rr = subprocess.run(["docker", "run", "-d", "--name", name, "--read-only", "--tmpfs", "/run", "--tmpfs", "/tmp", "--cap-drop", "ALL",
                         *sum((["--cap-add", c] for c in ("SYS_CHROOT", "SETUID", "SETGID", "CHOWN", "DAC_OVERRIDE", "FOWNER", "AUDIT_WRITE")), []),
                         "--security-opt", "no-new-privileges:true", "-p", f"127.0.0.1:{port}:2222",
                         "-e", "SFTP_UID=10001", "-e", f"SFTP_GID={gid}", "-e", "SFTP_UMASK=007",
                         "-v", f"{dsd}/passhash:/config/passhash:ro", "-v", f"{dsd}/username:/config/username:ro", "-v", f"{dsd}/hostkeys:/config/hostkeys",
                         "-v", f"{dsd}:/srv/workdir:ro", "-v", f"{web}:/srv/view/web", img], capture_output=True, text=True, timeout=120)
    try:
        other = subprocess.run(["docker", "run", "--name", name + "-swapped", "--network", "none", "--read-only", "--tmpfs", "/run", "--tmpfs", "/tmp",
                                "-v", f"{dsd}/passhash:/config/passhash:ro", "-v", f"{dsd}/username:/config/username:ro",
                                "-v", f"{dsd}:/srv/workdir:ro", "-v", f"{dsd}/hostkeys:/srv/view/web", img], capture_output=True, text=True, timeout=60)
        chk("a mount that is not the workdir's folder of that name stops the real container", (other.returncode, "nothing is served" in other.stderr), (1, True))
        time.sleep(3)
        ask = os.path.join(root, "ask.sh"); open(ask, "w").write(f"#!/bin/sh\necho '{pw}'\n"); os.chmod(ask, 0o700)
        src = os.path.join(root, "up.txt"); open(src, "w").write("hola\n"); os.chmod(src, 0o644)
        batch = os.path.join(root, "batch"); open(batch, "w").write(f"put {src} web/up.txt\nmkdir web/nueva\n")
        # commands on stdin, not -b: -b turns on BatchMode, which allows no password
        sf = subprocess.run(["sftp", "-P", str(port), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                             "-o", "PubkeyAuthentication=no", "us7test1@127.0.0.1"],
                            env=dict(os.environ, SSH_ASKPASS=ask, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0"), stdin=open(batch),
                            capture_output=True, text=True, timeout=60)
        chk(f"an unprivileged account logs in and uploads ({sf.stderr.strip()[-200:]})", sf.returncode == 0 and os.path.exists(os.path.join(web, "up.txt")))
        f, d = os.stat(os.path.join(web, "up.txt")), os.stat(os.path.join(web, "nueva"))
        chk("the upload is the agent's (10001), in the stack's group, nothing for others",
            (f.st_uid, f.st_gid, f.st_mode & 0o007, d.st_uid, d.st_gid, d.st_mode & 0o007, bool(d.st_mode & stat.S_ISGID)), (10001, gid, 0, 10001, gid, 0, True))
    finally:   # what the container made is 10001's or root's: removed from a throwaway container
        subprocess.run(["docker", "rm", "-f", name, name + "-swapped"], capture_output=True, timeout=60)
        subprocess.run(["docker", "run", "--rm", "-v", f"{dsd}:/d", "--entrypoint", "sh", img, "-c", "rm -rf /d/web /d/hostkeys"], capture_output=True, timeout=60)
else:
    print("skip  the real image (SFTP_TEST_DOCKER=1 builds it and uploads over SFTP)")
print("ALL OK" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
