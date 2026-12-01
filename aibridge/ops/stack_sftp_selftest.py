#!/usr/bin/env python3
"""Offline test of ops/stack_sftp.py: which folders the person sees (never dot entries, links or the system ones), the generated compose file (no secret in it,
dropped capabilities, bound to the stack's LAN address), the password (shape, only a verifiable hash on disk, 0600). The container itself is tried by hand
(sftp/README in the tool's docstring); set SFTP_TEST_DOCKER=1 to build the image and upload over SFTP as an S7 account too.

Run from anywhere:  python3 -I ops/stack_sftp_selftest.py
"""
import importlib.util, os, re, stat, subprocess, sys, tempfile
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
sd = os.path.join(root, "stacks", "hereug"); wd = os.path.join(sd, "workdir")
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
text = m.compose("hereug", wd, m.exposed(wd), m.lan_ip(os.path.join(sd, ".env")), 2230)
chk("the compose binds to the stack's LAN address and the chosen port", '"192.168.9.9:2230:2222"' in text)
chk("it drops every capability and adds only sshd's, no privileged mode, read-only image, no new privileges", ("cap_drop: [ALL]" in text, "privileged" in text, "read_only: true" in text, "no-new-privileges" in text, "SYS_ADMIN" in text), (True, False, True, True, False))
chk("each exposed folder is mounted read-write under the chroot, the hash and the host key from the stack's sftp folder", all(f"{wd}/{f}:/srv/view/{f}" in text for f in ("web", "deliver", "descargas")) and "/config/passhash:ro" in text and "/config/hostkeys" in text)
chk("nothing from the workdir's dot entries or system folders is mounted", all(x not in text for x in ("/jobs", "/venvs", "/.gateway-log", "/.hermes", "link-to-etc")), True)
chk("no password or hash is in the compose file", pw not in text and "$6$" not in text)
chk("without a LAN_IP the service binds to the loopback only", m.lan_ip(os.path.join(root, "none")), "127.0.0.1")
# passwd end to end: the hash lands in the stack's folder with mode 0600 and the password is printed once
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "stack_sftp.py"), "passwd", "hereug"], env=dict(os.environ, AIBRIDGE_ROOT=root), capture_output=True, text=True)
p = os.path.join(sd, "sftp", "passhash"); shown = re.search(r"\n    ([A-Z2-9-]{24})\n", r.stdout); who = re.search(r"User: (u[a-z2-9]{7})\n", r.stdout)
chk("passwd prints the password once and stores a 0600 hash that matches it", bool(shown) and stat.S_IMODE(os.stat(p).st_mode) == 0o600 and subprocess.run(["openssl", "passwd", "-6", "-salt", open(p).read().split("$")[2], shown.group(1)], capture_output=True, text=True).stdout.strip() == open(p).read().strip())
chk("the stored hash is not the printed password", shown.group(1) not in open(p).read())
chk("passwd also gives a random account name, kept in a 0600 file", bool(who) and open(os.path.join(sd, "sftp", "username")).read().strip() == who.group(1) and stat.S_IMODE(os.stat(os.path.join(sd, "sftp", "username")).st_mode) == 0o600 and len({m.new_username() for _ in range(20)}) == 20)
chk("the account name is not in the compose file, only the file that holds it", who.group(1) not in text and "/config/username:ro" in text)
bad = subprocess.run([sys.executable, "-I", os.path.join(HERE, "stack_sftp.py"), "up", "../etc"], env=dict(os.environ, AIBRIDGE_ROOT=root), capture_output=True, text=True)
chk("a path-like stack name is refused", bad.returncode == 2)
noup = subprocess.run([sys.executable, "-I", os.path.join(HERE, "stack_sftp.py"), "up", "hereug", "--port", "80"], env=dict(os.environ, AIBRIDGE_ROOT=root), capture_output=True, text=True)
chk("a privileged port is refused", noup.returncode == 2)
# S7: the account follows the stack (marker stacks/STACK/nonroot + STACK_SHARED_GID), the image's entrypoint takes it, one uid everywhere
chk("a root stack keeps the root account and umask 022", m.identity("hereug"), (0, 0, "022"))
open(os.path.join(sd, "nonroot"), "w").close()
chk("an S7 stack without a shared group: the agent's uid and group, umask 007", m.identity("hereug"), (10001, 10001, "007"))
open(os.path.join(sd, ".env"), "a").write("STACK_SHARED_GID=10002\n")
chk("an S7 stack with STACK_SHARED_GID: the agent's uid, that group, umask 007", m.identity("hereug"), (10001, 10002, "007"))
t7 = m.compose("hereug", wd, m.exposed(wd), "192.168.9.9", 2230, who=m.identity("hereug"))
chk("the S7 compose file names the account's uid, group and umask (not secret), the rest unchanged",
    ('SFTP_UID: "10001"' in t7, 'SFTP_GID: "10002"' in t7, 'SFTP_UMASK: "007"' in t7, t7.replace("10001", "0").replace("10002", "0").replace('"007"', '"022"') == m.compose("hereug", wd, m.exposed(wd), "192.168.9.9", 2230)),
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
chk("no compose file yet: no current port", m.current_port("hereug"), None)
open(os.path.join(sd, "sftp", "docker-compose.yml"), "w").write(m.compose("hereug", wd, ["web"], "192.168.9.9", 51711))
chk("`up` without --port keeps the port the stack's SFTP has now", m.current_port("hereug"), 51711)

old_style = "\n".join(l for l in m.compose("hereug", wd, ["jobfinder", "web"], "192.168.9.9", 51711).split("\n") if "SFTP_" not in l and l != "    environment:")
ft = m.follow_text(old_style, (10001, 10002, "007"))
chk("follow: a compose file from before S7 support gets the account block, nothing else changes",
    ft == m.compose("hereug", wd, ["jobfinder", "web"], "192.168.9.9", 51711, who=(10001, 10002, "007")))
chk("follow: back to root, and following twice changes nothing", (m.follow_text(ft, (0, 0, "022")) == m.compose("hereug", wd, ["jobfinder", "web"], "192.168.9.9", 51711), m.follow_text(ft, (10001, 10002, "007")) == ft), (True, True))
chk("follow refuses a compose file this tool did not write", m.follow_text("services: {}\n", (0, 0, "022")), None)

if os.environ.get("SFTP_TEST_DOCKER") == "1":
    # The real image: build it, start it as an S7 stack's account on a setgid folder, upload a file and make a folder over SFTP (password through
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
                         "-v", f"{web}:/srv/view/web", img], capture_output=True, text=True, timeout=120)
    try:
        time.sleep(3)
        ask = os.path.join(root, "ask.sh"); open(ask, "w").write(f"#!/bin/sh\necho '{pw}'\n"); os.chmod(ask, 0o700)
        src = os.path.join(root, "up.txt"); open(src, "w").write("hola\n"); os.chmod(src, 0o644)
        batch = os.path.join(root, "batch"); open(batch, "w").write(f"put {src} web/up.txt\nmkdir web/nueva\n")
        # commands on stdin, not -b: -b turns on BatchMode, which allows no password
        sf = subprocess.run(["sftp", "-P", str(port), "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
                             "-o", "PubkeyAuthentication=no", "us7test1@127.0.0.1"],
                            env=dict(os.environ, SSH_ASKPASS=ask, SSH_ASKPASS_REQUIRE="force", DISPLAY=":0"), stdin=open(batch),
                            capture_output=True, text=True, timeout=60)
        chk(f"an S7 account logs in and uploads ({sf.stderr.strip()[-200:]})", sf.returncode == 0 and os.path.exists(os.path.join(web, "up.txt")))
        f, d = os.stat(os.path.join(web, "up.txt")), os.stat(os.path.join(web, "nueva"))
        chk("the upload is the agent's (10001), in the stack's group, nothing for others",
            (f.st_uid, f.st_gid, f.st_mode & 0o007, d.st_uid, d.st_gid, d.st_mode & 0o007, bool(d.st_mode & stat.S_ISGID)), (10001, gid, 0, 10001, gid, 0, True))
    finally:   # what the container made is 10001's or root's: removed from a throwaway container
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=60)
        subprocess.run(["docker", "run", "--rm", "-v", f"{dsd}:/d", "--entrypoint", "sh", img, "-c", "rm -rf /d/web /d/hostkeys"], capture_output=True, timeout=60)
else:
    print("skip  the real image (SFTP_TEST_DOCKER=1 builds it and uploads over SFTP)")
print("ALL OK" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
