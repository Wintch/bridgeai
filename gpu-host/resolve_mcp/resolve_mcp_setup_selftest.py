#!/usr/bin/env python3
"""Offline test of the service-account scripts: setup_resolve_mcp_user.sh (root steps; only its dry run and its refusals: getent and
id are stubs reading a fake passwd/group, nothing is created) and deploy_resolve_mcp.sh (code: dry run, apply, undo and refusals into a
temp base; community: the dry run and its refusals, no network). Runs as a normal user; no sudo, no ssh, no network."""
import hashlib, os, shutil, stat, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
SETUP = os.path.join(HERE, "setup_resolve_mcp_user.sh")
DEPLOY = os.path.join(HERE, "deploy_resolve_mcp.sh")
TOKEN = "Tok3n-never-printed-0123456789"
FAIL = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAIL.append(name)


T = tempfile.mkdtemp(prefix="rmcp_setup_")
BIN = os.path.join(T, "bin")
os.makedirs(BIN)
open(os.path.join(BIN, "getent"), "w").write("""#!/bin/sh
f="$FAKE_DIR/$1"; [ -f "$f" ] || exit 2
awk -F: -v k="$2" '$1 == k || $3 == k { print; found = 1 } END { exit found ? 0 : 2 }' "$f"
""")
open(os.path.join(BIN, "id"), "w").write("""#!/bin/sh
case "$1" in
  -u) echo 1000 ;; -un) echo adminx ;; -gn) echo "$2" ;;
  -nG) awk -F: -v u="$2" '{ n = split($4, m, ","); for (i = 1; i <= n; i++) if (m[i] == u) printf "%s ", $1 }' "$FAKE_DIR/group"; echo ;;
  *) exit 1 ;;
esac
""")
for f in ("getent", "id"):
    os.chmod(os.path.join(BIN, f), 0o755)
DBIN = os.path.join(T, "dbin")                                 # the deploy tests: a fake getent only (the real id: the base is this user's)
os.makedirs(DBIN)
shutil.copy(os.path.join(BIN, "getent"), DBIN)


def keygen(name, *args):
    p = os.path.join(T, name)
    subprocess.run(["ssh-keygen", "-q", "-N", "", "-C", "c", "-f", p] + list(args), check=True)
    return p + ".pub"


MCP = keygen("k_mcp", "-t", "ed25519")
SH = keygen("k_sh", "-t", "ed25519")
RSA = keygen("k_rsa", "-t", "rsa", "-b", "2048")


def world(passwd="adminx:x:1000:1000::/home/adminx:/bin/bash\n", group="adminx:x:1000:\n"):
    d = tempfile.mkdtemp(dir=T)
    open(os.path.join(d, "passwd"), "w").write(passwd)
    open(os.path.join(d, "group"), "w").write(group)
    return d


def hostenv(text=f"GATE_TOKEN={TOKEN}\nGATE_PORT=8700\nexport GATE_PORT_RESOLVE=\"8695\"\nGPU_BIND_ADDR=192.0.2.10\nHOST_X=1\n"):
    p = tempfile.mktemp(dir=T, suffix=".env")
    open(p, "w").write(text)
    return p


def setup(*args, fake=None, env_file=None, base=None):
    fake = fake or world()
    a = ["bash", SETUP, "--mcp-key", MCP, "--shell-key", SH, "--host-env", env_file or hostenv(), "--admin", "adminx",
         "--base", base or os.path.join(T, "srv", "bridgeai", "resolve-mcp")] + list(args)
    e = {k: v for k, v in os.environ.items() if k != "SUDO_USER"}
    e.update(PATH=BIN + os.pathsep + os.environ["PATH"], FAKE_DIR=fake)
    r = subprocess.run(a, capture_output=True, text=True, env=e)
    return r.returncode, r.stdout, r.stderr


def raw_setup(args, **env):
    e = {k: v for k, v in os.environ.items() if k != "SUDO_USER"}
    e.update(PATH=BIN + os.pathsep + os.environ["PATH"], FAKE_DIR=world(), **env)
    r = subprocess.run(["bash", SETUP] + args, capture_output=True, text=True, env=e)
    return r.returncode, r.stdout + r.stderr


def key_of(pub):
    return " ".join(open(pub).read().split()[:2])


def setup_scenarios():
    print("-- setup_resolve_mcp_user.sh: a fresh host (dry run)")
    base = os.path.join(T, "srv", "bridgeai", "resolve-mcp")
    rc, out, err = setup("--from", "192.0.2.5")
    check("dry run exits 0", rc, 0)
    check("it says dry run", "dry run (nothing is changed" in out and "action(s) planned; run again with --apply" in out, True)
    check("group and account with the fixed uid, a bash shell, the password locked",
          all(x in out for x in ("groupadd --gid 2901 resolve-mcp", "useradd --uid 2901 --gid 2901 --home-dir /home/resolve-mcp --create-home --shell /bin/bash",
                                 "usermod --lock resolve-mcp")), True)
    check("MCP line: restrict, from, forced dispatcher, the key rebuilt with a fixed comment",
          f'| restrict,from="192.0.2.5",command="{base}/gpu-host/mcp_dispatch.sh" {key_of(MCP)} bridgeai-resolve-mcp' in out, True)
    check("shell line: restrict and from only", f'| restrict,from="192.0.2.5" {key_of(SH)} bridgeai-resolve-shell' in out, True)
    check("authorized_keys and .ssh root-owned, readable by the account's group",
          all(x in out for x in ("install -d -o root -g resolve-mcp -m 750 /home/resolve-mcp/.ssh",
                                 "install -o root -g resolve-mcp -m 640")), True)
    fps = [l.split()[3] for l in out.splitlines() if l.strip().startswith(("MCP key", "shell key"))]
    check("both fingerprints printed", len(fps) == 2 and all(f.startswith("SHA256:") for f in fps), True)
    check("the base is the admin's 755", f"install -d -o adminx -g adminx -m 755 {base}" in out, True)
    check("gate.env 640 root:account, the keys named, GATE_URL for a gate bound to one address",
          "(keys: GATE_TOKEN GATE_PORT GATE_PORT_RESOLVE GATE_URL; values never shown)" in out and f"write {base}/gate.env (root:resolve-mcp 640)" in out, True)
    check("the token is never printed", TOKEN in out + err, False)
    check("the account's writable places", all(f"/home/resolve-mcp/{d} (resolve-mcp:resolve-mcp" in out for d in ("input", "output", "Videos", ".local/state/davinci-resolve-mcp")), True)
    check("host.env is not edited: the GATE_RESOLVE_UID line is printed for the admin",
          "echo 'GATE_RESOLVE_UID=2901' >>" in out and "TODO  as adminx (not root)" in out, True)
    check("nothing was created", os.path.exists(os.path.join(T, "srv")), False)
    check("the account's folders are made as the account, not by root", "runuser -u resolve-mcp -- install -d -m 750 /home/resolve-mcp/input" in out, True)
    check("the home is held as root while the keys are written, then given back",
          out.index("hold /home/resolve-mcp as root") < out.index("authorized_keys (root:resolve-mcp 640)") < out.index("give /home/resolve-mcp back"), True)
    check("verification commands printed", "sudo -l -U resolve-mcp" in out and "ok: base read-only" in out, True)

    rc, out, _ = setup()
    check("no --from: plain restrict and a note", (f'restrict,command="' in out, f"| restrict {key_of(SH)}" in out, "no --from: both keys" in out), (True, True, True))
    rc, out, _ = setup("--uid", "2950", "--user", "mcp-x")
    check("--uid and --user", "useradd --uid 2950 --gid 2950 --home-dir /home/mcp-x" in out, True)
    rc, out, _ = setup(env_file=hostenv(f"GATE_TOKEN={TOKEN}\nGATE_BIND=0.0.0.0\nGATE_RESOLVE_UID=2901\n"))
    check("a gate on every address: no GATE_URL; GATE_RESOLVE_UID already there", ("(keys: GATE_TOKEN; values" in out, "already has GATE_RESOLVE_UID=2901" in out), (True, True))
    rc, out, _ = setup(env_file=hostenv(f"GATE_TOKEN={TOKEN}\nGATE_RESOLVE_UID=3000\n"))
    check("a different GATE_RESOLVE_UID is pointed out", "has GATE_RESOLVE_UID=3000: change it to 2901" in out, True)
    home = os.path.join(T, "adminhome")
    os.makedirs(os.path.join(home, ".local", "share", "DaVinciResolve", "configs"))
    rc, out, _ = setup("--resolve-config-from", home)
    check("Resolve's per-user configs are copied when the account has none",
          f"copy {home}/.local/share/DaVinciResolve/configs to /home/resolve-mcp/.local/share/DaVinciResolve/configs" in out, True)
    rc, out, _ = setup("--resolve-config-from", T)
    check("no configs at the source: a note, nothing copied", "does not exist: nothing to copy" in out, True)

    print("-- setup: links the account planted in its home")
    for planted in ("input", ".ssh", ".ssh/authorized_keys", ".local/share", ".asoundrc"):
        homes = tempfile.mkdtemp(dir=T)
        where = os.path.join(homes, "resolve-mcp", planted)
        os.makedirs(os.path.dirname(where))
        os.symlink("/etc", where)
        rc, out, err = (lambda r: (r.returncode, r.stdout, r.stderr))(subprocess.run(
            ["bash", SETUP, "--mcp-key", MCP, "--shell-key", SH, "--host-env", hostenv(), "--admin", "adminx", "--base", base],
            capture_output=True, text=True, env=dict(os.environ, PATH=BIN + os.pathsep + os.environ["PATH"], FAKE_DIR=world(), RESOLVE_MCP_TEST_HOMES=homes)))
        check(f"refused: {planted} is a link", (rc, f"{where} is a symlink" in err), (2, True))

    print("-- setup: the old authorized_keys")
    def with_keys(make):
        homes = tempfile.mkdtemp(dir=T)
        ak = os.path.join(homes, "resolve-mcp", ".ssh", "authorized_keys")
        os.makedirs(os.path.dirname(ak))
        make(ak)
        r = subprocess.run(["bash", SETUP, "--mcp-key", MCP, "--shell-key", SH, "--host-env", hostenv(), "--admin", "adminx", "--base", base],
                           capture_output=True, text=True, timeout=20,
                           env=dict(os.environ, PATH=BIN + os.pathsep + os.environ["PATH"], FAKE_DIR=world(), RESOLVE_MCP_TEST_HOMES=homes))
        return ak, r
    ak, r = with_keys(lambda p: open(p, "w").write(open(SH).read()))
    check("the old keys are kept and shown by fingerprint",
          (r.returncode, "keep the old authorized_keys beside it" in r.stdout, "old keys: SHA256:" in r.stdout), (0, True, True))
    # the backup for real, with links planted under every name a plain time stamp could give
    src = open(SETUP).read()
    fn = src[src.index("# --- backup_keys"):src.index("# --- end backup_keys")]
    d = tempfile.mkdtemp(dir=T)
    victim, ak, copy = os.path.join(d, "victim"), os.path.join(d, "authorized_keys"), os.path.join(d, "copy")
    open(victim, "w").write("root only\n")
    open(copy, "w").write("old keys\n")
    for i in range(60):
        stamp = time.strftime("%Y%m%d%H%M%S", time.localtime(time.time() + i))
        os.symlink(victim, f"{ak}.bak-{stamp}")
    r = subprocess.run(["bash", "-c", 'set -euo pipefail; say() { printf "%s\\n" "$*"; }\n' + fn + '\nbackup_keys "$1" "$2"', "_", ak, copy],
                       capture_output=True, text=True, timeout=20)
    new = [n for n in os.listdir(d) if n.startswith("authorized_keys.bak-") and not os.path.islink(os.path.join(d, n))]
    check("the backup is a new file no planted link can catch",
          (r.returncode, open(victim).read(), len(new), open(os.path.join(d, new[0])).read() if new else None), (0, "root only\n", 1, "old keys\n"))
    def huge(p):
        with open(p, "w") as f:
            f.truncate(20 * 1024 ** 2)
    for kind, make, why in (("a FIFO", os.mkfifo, "is not a regular file"), ("a directory", os.mkdir, "is not a regular file"),
                            ("a huge file", huge, "is too big")):
        try:
            ak, r = with_keys(make)
            got = (r.returncode, f"{ak} {why}" in r.stderr)
        except subprocess.TimeoutExpired:
            got = "hung"
        check(f"refused: authorized_keys is {kind}", got, (2, True))

    print("-- setup: a sound device for the account")
    rc, out, _ = setup()
    check("a null default device is written, as the account", "write /home/resolve-mcp/.asoundrc: a null default sound device: runuser -u resolve-mcp -- sh -c" in out, True)   # content: see the printf below
    check("with this content", r"pcm.\!default\ \{\ type\ null\ \}" in out, True)
    check("the account is not added to the audio group", "audio" in out.replace("a render with audio", ""), False)
    homes = tempfile.mkdtemp(dir=T)
    os.makedirs(os.path.join(homes, "resolve-mcp"))
    open(os.path.join(homes, "resolve-mcp", ".asoundrc"), "w").write("pcm.!default { type hw card 1 }\n")
    r = subprocess.run(["bash", SETUP, "--mcp-key", MCP, "--shell-key", SH, "--host-env", hostenv(), "--admin", "adminx", "--base", base],
                       capture_output=True, text=True, env=dict(os.environ, PATH=BIN + os.pathsep + os.environ["PATH"], FAKE_DIR=world(), RESOLVE_MCP_TEST_HOMES=homes))
    check("an existing .asoundrc is kept", (r.returncode, ".asoundrc exists: kept" in r.stdout, "write " + homes + "/resolve-mcp/.asoundrc" in r.stdout), (0, True, False))

    print("-- setup: an account that already exists")
    good = "adminx:x:1000:1000::/home/adminx:/bin/bash\nresolve-mcp:x:2901:2901:mcp:/home/resolve-mcp:/bin/bash\n"
    rc, out, _ = setup(fake=world(good, "adminx:x:1000:\nresolve-mcp:x:2901:\n"))
    check("the right account: reported ok, not created again", (rc, "ok    resolve-mcp exists with uid/gid 2901" in out, "useradd" in out), (0, True, False))
    check("its groups are checked", "(none privileged)" in out, True)
    for passwd, group, why, want in (
            ("resolve-mcp:x:3000:3000::/home/resolve-mcp:/bin/bash\n", "", "another uid", "exists with uid 3000"),
            ("other:x:2901:2901::/home/other:/bin/bash\n", "", "the uid taken by another name", "uid 2901 belongs to other"),
            ("", "media:x:2901:\n", "the gid taken by another group", "gid 2901 belongs to group media"),
            ("resolve-mcp:x:2901:2901::/srv/x:/bin/bash\n", "resolve-mcp:x:2901:\n", "another home", "with home /srv/x"),
            ("resolve-mcp:x:2901:2901::/home/resolve-mcp:/usr/sbin/nologin\n", "resolve-mcp:x:2901:\n", "no shell", "with shell /usr/sbin/nologin"),
            (good.split("\n", 1)[1], "resolve-mcp:x:2901:\ndocker:x:990:resolve-mcp\n", "in the docker group", "is in the group docker"),
            (good.split("\n", 1)[1], "resolve-mcp:x:2901:\nsudo:x:27:someone,resolve-mcp\n", "in the sudo group", "is in the group sudo")):
        rc, out, err = setup(fake=world("adminx:x:1000:1000::/home/adminx:/bin/bash\n" + passwd, "adminx:x:1000:\n" + group))
        check(f"refused: {why}", (rc, want in err), (2, True))

    print("-- setup: refusals before anything")
    priv = os.path.join(T, "k_mcp")
    for args, why, want in (
            (["--mcp-key", priv], "a private key", "is a PRIVATE key"),
            (["--shell-key", MCP], "the same key twice", "are the same key"),
            (["--mcp-key", RSA], "a 2048-bit RSA key", "RSA key of 2048 bits"),
            (["--uid", "500"], "a uid below 1000", "--uid must be a number"),
            (["--uid", "29a1"], "a uid that is not a number", "--uid must be a number"),
            (["--from", '1.2.3.4",command="x'], "a from= pattern with quotes", "--from takes ssh from= patterns"),
            (["--admin", "nobody-here"], "an admin that does not exist", "does not exist"),
            (["--admin", "resolve-mcp"], "the admin is the account itself", "must be another account"),
            (["--user", "Bad Name"], "an invalid account name", "is not a valid account name"),
            (["--base", "relative/path"], "a relative base", "--base must be an absolute"),
            (["--resolve-config-from", "/nonexistent-dir"], "a config source that is not a directory", "is not a directory")):
        rc, out, err = setup(*args)
        check(f"refused: {why}", (rc, want in err), (2, True))
    opt = os.path.join(T, "opt.pub")
    open(opt, "w").write('command="x" ' + open(SH).read())
    two = os.path.join(T, "two.pub")
    open(two, "w").write(open(SH).read() + open(MCP).read())
    for f, why, want in ((opt, "a key line that carries options", "does not start with a key type"), (two, "two keys in one file", "exactly one public key line")):
        rc, out, err = setup("--shell-key", f)
        check(f"refused: {why}", (rc, want in err), (2, True))
    for text, why, want in (("GATE_PORT=8700\n", "a host.env without GATE_TOKEN", "has no GATE_TOKEN"),
                            ('GATE_TOKEN="a b"\n', "a token with a space", "has spaces, quotes"),
                            (f"GATE_TOKEN={TOKEN}\nGATE_PORT=87x\n", "a port that is not a number", "is not a number")):
        rc, out, err = setup(env_file=hostenv(text))
        check(f"refused: {why}", (rc, want in err, TOKEN in out + err), (2, True, False))
    rc, out = raw_setup(["--mcp-key", MCP, "--shell-key", SH])
    check("refused: missing --host-env (usage)", (rc, "are required" in out), (2, True))
    rc, out = raw_setup(["--mcp-key", MCP, "--shell-key", SH, "--host-env", hostenv()])
    check("refused: no --admin and no SUDO_USER", (rc, "--admin is required" in out), (2, True))
    rc, out = raw_setup(["--mcp-key", MCP, "--shell-key", SH, "--host-env", hostenv()], SUDO_USER="adminx")
    check("SUDO_USER is the default admin", (rc, "owner adminx" in out), (0, True))
    if os.geteuid() != 0:
        rc, out, err = setup("--apply")
        check("refused: --apply without root", (rc, "--apply needs root" in err), (2, True))
    check("the setup script parses", subprocess.run(["bash", "-n", SETUP]).returncode, 0)


def md5(p):
    return hashlib.md5(open(p, "rb").read()).hexdigest()


def deploy(*args, fake=None):
    e = dict(os.environ, PATH=DBIN + os.pathsep + os.environ["PATH"], FAKE_DIR=fake or world(
        "adminx:x:1000:1000::/home/adminx:/bin/bash\nresolve-mcp:x:2901:2901::/home/resolve-mcp:/bin/bash\n"))
    e.pop("UPKEEP_TEST", None)
    r = subprocess.run(["bash", DEPLOY] + list(args), capture_output=True, text=True, env=e)
    return r.returncode, r.stdout, r.stderr


def deploy_scenarios():
    files = ["mcp_dispatch.sh", "resolve_mcp/resolve_mcp_wrapper.sh", "resolve_mcp/resolve_session.py", "resolve_mcp/mcp_filter.py"]
    src_root = os.path.dirname(HERE)
    print("-- deploy_resolve_mcp.sh code")
    base = os.path.join(T, "base")
    rc, out, err = deploy("code", "--base", base)
    check("refused: no base yet (setup first)", (rc, "does not exist" in err), (2, True))
    os.makedirs(base)
    rc, out, _ = deploy("code", "--base", base)
    check("dry run lists the 4 runtime files as added and writes nothing",
          (rc, sum(f"added   {f}" in out for f in files), os.path.exists(os.path.join(base, "gpu-host"))), (0, 4, False))
    rc, out, _ = deploy("code", "--base", base, "--apply")
    dest = os.path.join(base, "gpu-host")
    check("apply writes them, md5 equal to the source", (rc, [md5(os.path.join(dest, f)) == md5(os.path.join(src_root, f)) for f in files]), (0, [True] * 4))
    check("modes: scripts 755, python 644", [stat.S_IMODE(os.stat(os.path.join(dest, f)).st_mode) for f in files], [0o755, 0o755, 0o644, 0o644])
    check("no selftest or setup script in the account's copy", sorted(os.listdir(os.path.join(dest, "resolve_mcp"))),
          ["mcp_filter.py", "resolve_mcp_wrapper.sh", "resolve_session.py"])
    check("DEPLOYED records the source", "source: dir " in open(os.path.join(dest, "DEPLOYED")).read(), True)
    rc, out, _ = deploy("code", "--base", base)
    check("the same version again: nothing to do", "all 4 files are already this version" in out, True)
    open(os.path.join(dest, "resolve_mcp", "mcp_filter.py"), "a").write("# hand edit\n")
    edited = md5(os.path.join(dest, "resolve_mcp", "mcp_filter.py"))
    rc, out, _ = deploy("code", "--base", base, "--apply")
    bk = os.path.join(base, "backups", sorted(os.listdir(os.path.join(base, "backups")))[-1])
    check("a changed file is replaced and the old set is backed up first",
          (rc, "changed   resolve_mcp/mcp_filter.py" in out, md5(os.path.join(bk, "resolve_mcp", "mcp_filter.py")) == edited), (0, True, True))
    rc, out, _ = deploy("code", "--base", base, "--from-dir", bk, "--apply")
    check("undo = code --from-dir <backup> --apply", (rc, md5(os.path.join(dest, "resolve_mcp", "mcp_filter.py")) == edited), (0, True))
    if subprocess.run(["git", "-C", HERE, "rev-parse", "--git-dir"], capture_output=True).returncode == 0:
        rc, out, _ = deploy("code", "--base", base, "--from-ref", "HEAD")
        check("--from-ref reads a commit with git archive", (rc, "code: ref HEAD (" in out), (0, True))
        rc, out, err = deploy("code", "--base", base, "--from-ref", "no-such-ref-xyz")
        check("refused: an unknown ref", (rc, "unknown ref" in err), (2, True))
    bad = os.path.join(T, "badsrc")
    os.makedirs(os.path.join(bad, "resolve_mcp"))
    for f in files:
        shutil.copy(os.path.join(src_root, f), os.path.join(bad, f))
    open(os.path.join(bad, "mcp_dispatch.sh"), "a").write("\nif then fi (\n")
    rc, out, err = deploy("code", "--base", base, "--from-dir", bad)
    check("refused: a script that does not parse", (rc, "does not parse" in err), (2, True))
    os.unlink(os.path.join(bad, "resolve_mcp", "mcp_filter.py"))
    shutil.copy(os.path.join(src_root, "mcp_dispatch.sh"), os.path.join(bad, "mcp_dispatch.sh"))
    rc, out, err = deploy("code", "--base", base, "--from-dir", bad)
    check("refused: a source without one of the files", (rc, "has no regular file resolve_mcp/mcp_filter.py" in err), (2, True))
    os.unlink(os.path.join(dest, "mcp_dispatch.sh"))
    os.symlink("/etc/passwd", os.path.join(dest, "mcp_dispatch.sh"))
    rc, out, err = deploy("code", "--base", base)
    check("refused: a deployed file that is a symlink", (rc, "is a symlink" in err), (2, True))
    rc, out, err = deploy("code", "--base", base, "--user", subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip())
    check("refused: run as the service account itself", (rc, "not as" in err), (2, True))
    rc, out, _ = deploy("status", "--base", base)
    check("status names each file", (rc, sum(f in out for f in files)), (0, 4))

    print("-- deploy_resolve_mcp.sh community (dry run only: no network)")
    base2 = os.path.join(T, "base2")
    os.makedirs(base2)
    rc, out, err = deploy("community", "--base", base2)
    check("dry run: clone of the pinned tag, checked against its commit, venv, logs link, compile, link switch",
          (rc, all(x in out for x in ("git -c core.fsmonitor=false -c advice.detachedHead=false clone -q --depth 1 --branch v5.14.38 https://github.com/samuelgursky/davinci-resolve-mcp.git",
                                      "check the clone is exactly e49b535827eeaf60b5866f2916106b7ed594ec25", "apply app_control-headless-restart.patch", "link logs/ to the account's /home/resolve-mcp/.local/state/davinci-resolve-mcp",
                                      "-m venv", "install -q --disable-pip-version-check --no-input -r", "byte-compile src/ and scripts/", "point " + base2 + "/davinci-resolve-mcp at davinci-resolve-mcp-v5.14.38"))),
          (0, True))
    check("dry run creates nothing", os.listdir(base2), [])
    for args, why, want in ((["--tag", "v9.9.9"], "a tag with no known commit", "no known commit for v9.9.9"),
                            (["--tag", "v9.9.9", "--commit", "abc"], "a short commit", "full 40-hex sha"),
                            (["--tag", "latest"], "a tag that is not a version", "must look like"),
                            (["--tag", "v5.2.11", "--commit", "a" * 40], "a release with published advisories", "published security advisories"),
                            (["--user", "nosuchuser"], "no service account", "no account nosuchuser")):
        rc, out, err = deploy("community", "--base", base2, *args)
        check(f"community refused: {why}", (rc, want in err), (2, True))
    rc, out, _ = deploy("community", "--base", base2, "--tag", "v9.9.9", "--commit", "a" * 40)
    check("a new tag with an explicit commit is accepted", (rc, "check the clone is exactly " + "a" * 40 in out), (0, True))
    os.makedirs(os.path.join(base2, "davinci-resolve-mcp-v5.14.38.partial"))
    rc, out, err = deploy("community", "--base", base2)
    check("community refused: a half clone left by an earlier run", (rc, ".partial is left from an earlier run" in err), (2, True))
    os.rmdir(os.path.join(base2, "davinci-resolve-mcp-v5.14.38.partial"))
    os.makedirs(os.path.join(base2, "davinci-resolve-mcp"))
    rc, out, err = deploy("community", "--base", base2)
    check("community refused: an old real folder where the link goes", (rc, "is not a link" in err), (2, True))
    check("the deploy script parses", subprocess.run(["bash", "-n", DEPLOY]).returncode, 0)


if __name__ == "__main__":
    try:
        setup_scenarios()
        deploy_scenarios()
    finally:
        shutil.rmtree(T, ignore_errors=True)
    print()
    if FAIL:
        print(f"{len(FAIL)} FAILED: {FAIL}")
        sys.exit(1)
    print("all resolve-mcp setup/deploy checks passed")
