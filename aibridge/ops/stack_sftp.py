#!/usr/bin/env python3
"""One person's file access over SFTP (for a backup of their website, images and what the bot keeps for them). Run on the Docker host, from ~/aibridge.

  python3 ops/stack_sftp.py passwd STACK            make a new long random password, store only its hash, print the password ONCE
  python3 ops/stack_sftp.py up STACK [--port N] [--deny a,b]   write stacks/STACK/sftp/docker-compose.yml from what the workdir holds now and start it
                                                    (without --port: the port of the compose file already there, else 2230)
  python3 ops/stack_sftp.py follow STACK            only the account (uid, group, umask) follows the stack's unprivileged (nonroot) state, same folders and port, and
                                                    the container is recreated when it changed (ops/stack_nonroot.sh runs it); nothing without SFTP.
                                                    A compose file or a container from before the folder check (below) also gets the workdir mount it needs
  python3 ops/stack_sftp.py down STACK              stop and remove the container (the password and the host key stay)
  python3 ops/stack_sftp.py status STACK            running or not, the folders it shows, and their sizes

Design:
- SFTP only: a chrooted internal-sftp in its own container (sftp/Dockerfile). No shell, no forwarding. ONE account with a random name (`u` + 7 characters), password login: no keys for the
  person to manage. The password is 24 random characters in groups (about 110 bits), only a salted SHA-512 hash is kept (stacks/STACK/sftp/passhash, 0600), and
  OpenSSH slows and blocks a source that fails (3 tries per connection, per-source penalties).
- Read and write on EVERYTHING the person has, except system directories. The chroot shows only the folders this tool mounts: every top-level directory of the
  stack's workdir that does not start with a dot and is not in the deny list (default: jobs, venvs, hub). Dot entries (.gateway-log, key status, preferences,
  packs) are never there: they are the bot's own state, and writing to them is controlling the bot. A directory made later appears after the next `up`.
  A name that ends with a space, and a folder called README.txt (the note's name), are not shown.
- The person's agent can rename and replace anything inside the workdir, at any moment, and docker follows a link in a mount source every time it starts a
  container (`up`, `follow`, its restart policy, a host reboot): a shown folder swapped for a link would hand the account a host folder. So the workdir is
  also mounted whole, read-only, at /srv/workdir, outside the chroot (its own name is the operator's), and before sshd starts, every time, the entrypoint
  requires each folder under /srv/view to be the very directory that has that name in the workdir, not a link. If one is not, NOTHING is served: the
  container restarts until the folder is back or `up` is run again, with the same --deny (`status` shows it, `docker logs stack-STACK-sftp` names the
  folder). `up` and `follow` start nothing on an image without this check. A container made before the check has no such guard: `status` warns, `follow`
  recreates it, and `up` removes it when there is no folder left to show. Links inside a shown folder resolve inside the chroot: they reach nothing but
  the shown folders.
- The account is uid 0 inside the container (the bot is root in its container, so most files are root's); that is why the chroot and the dropped capabilities
  matter: the container has no other capability than the ones sshd needs, no privileged mode, a read-only image.
- Unprivileged (the stack has the marker stacks/STACK/nonroot: its agent runs as uid 10001, ops/stack_nonroot.sh): the account is the agent's uid with the stack's
  shared group (STACK_SHARED_GID in its .env, else the agent's own) and umask 007, so what the person uploads is the agent's to edit and never root's.
  Run `up` again after `ops/stack_nonroot.sh on|off STACK` so the account follows the stack.
- Where it listens: the stack's LAN address (LAN_IP in stacks/STACK/.env) and the port. Reaching it from outside is a port forward only the operator makes.
  The Docker host sleeps by itself: a transfer needs it awake (opening the person's web or Telegram wakes it), and the host must not suspend during one.
- Nothing the person uploads is trusted by the bot: files that arrive this way get the same checks as any other (the file-check skill).
- Beside the folders there is a note, README.txt: `up` writes it to stacks/STACK/sftp/ with the text of every installed language
  (locales/<tag>/sftp_readme.txt, English last) and mounts it over the English one of the image. Without the language packs
  the image's English note stays.
"""
import argparse, importlib.util, json, os, re, secrets, subprocess, sys

ROOT = os.environ.get("AIBRIDGE_ROOT", os.path.expanduser("~/aibridge"))
IMAGE = os.environ.get("SFTP_IMAGE", "aibridge-sftp:latest")
DEFAULT_DENY = ("jobs", "venvs", "hub")
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"           # no 0/O/1/I: it is typed by hand
NAME = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
AGENT_UID = 10001                                          # Dockerfile.hermes-agent AGENT_UID (the selftest keeps them equal)
CHECK_MOUNT = "/srv/workdir"                               # where sftp/entrypoint.sh sees the whole workdir to check the mounts against


def _lang_module():
    """aibridge_lang.py with locales/ beside it: aibridge/ (the repository and the Docker host); None where it is not there."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "aibridge_lang.py")
    if not os.path.isfile(path):
        return None
    try:
        spec = importlib.util.spec_from_file_location("aibridge_lang", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception as exc:      # a broken copy must not stop the SFTP tool
        print(f"stack_sftp: cannot load {path} ({type(exc).__name__}): the note is in English", file=sys.stderr)
        return None


L = _lang_module()


def readme_text():
    """The note the person finds beside their folders: every installed language that has its own, English last. It was
    never chosen by person, so nobody's language has to be guessed. "" when there are no packs."""
    if L is None:
        return ""
    english = L.pack_file("en", "sftp_readme.txt")
    own = [L.pack_file(code, "sftp_readme.txt") for code in sorted(L.available()) if code != "en"]
    texts = []
    for path in dict.fromkeys([p for p in own if p != english] + [english]):
        if path:
            with open(path, encoding="utf-8") as f:
                texts.append(f.read())
    return "\n".join(texts)


def write_readme(name):
    """stacks/NAME/sftp/README.txt, readable by the SFTP account whatever its uid; None when there is nothing to write."""
    text = readme_text()
    if not text:
        return None
    path = os.path.join(stack_dir(name), "sftp", "README.txt")
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    os.chmod(path, 0o644)
    return path


def stack_dir(name):
    return os.path.join(ROOT, "stacks", name)


def exposed(workdir, deny=DEFAULT_DENY):
    """The folders the person sees: top-level directories of the workdir that are not dot entries, not links and not denied. A look at this
    moment only (the agent can change the workdir right after): what the container serves is checked at every start (sftp/entrypoint.sh)."""
    try:
        names = sorted(os.listdir(workdir))
    except OSError:
        return []
    return [n for n in names if not n.startswith(".") and n not in deny and os.path.isdir(os.path.join(workdir, n)) and not os.path.islink(os.path.join(workdir, n))
            and re.fullmatch(r"[A-Za-z0-9._ -]{1,60}", n) and not n.endswith(" ")   # YAML would cut it off the mount's target
            and n != "README.txt"]                                               # the note's name: the one entry that is not checked


def new_username():
    """A random account name: an unguessable login is one more thing an attacker has to find (the person does not have to remember it: it comes with the password)."""
    return "u" + "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(7))


def new_password():
    chars = "".join(secrets.choice(ALPHABET) for _ in range(20))
    return "-".join(chars[i:i + 4] for i in range(0, 20, 4))


def hash_password(pw):
    r = subprocess.run(["openssl", "passwd", "-6", "-stdin"], input=pw + "\n", capture_output=True, text=True, check=True)
    return r.stdout.strip()


def lan_ip(env_path):
    return env_value(env_path, "LAN_IP") or "127.0.0.1"


def env_value(env_path, key):
    try:
        for line in open(env_path):
            k, _, v = line.strip().partition("=")
            if k == key:
                return v.strip().strip('"')
    except OSError:
        pass
    return ""


def identity(name):
    """(uid, gid, umask) of the SFTP account: the stack's agent with its shared group when the stack is unprivileged (nonroot marker), else root as before."""
    if not os.path.exists(os.path.join(stack_dir(name), "nonroot")):
        return 0, 0, "022"
    g = env_value(os.path.join(stack_dir(name), ".env"), "STACK_SHARED_GID")
    return AGENT_UID, int(g) if g.isdigit() and int(g) > 0 else AGENT_UID, "007"


def check_volume(workdir):
    """The compose line that shows the container the whole workdir, outside the chroot: its source is a name the agent cannot change."""
    return f"      - {workdir}:{CHECK_MOUNT}:ro"


def compose(name, workdir, folders, ip, port, image=IMAGE, who=(0, 0, "022"), readme=None):
    """The compose file text. Secrets are never in it: the hash is a mounted file. who: identity(). readme: write_readme()."""
    sd = os.path.join(stack_dir(name), "sftp")
    vols = [f"      - {sd}/passhash:/config/passhash:ro", f"      - {sd}/username:/config/username:ro", f"      - {sd}/hostkeys:/config/hostkeys"]
    vols += [check_volume(workdir)]
    vols += [f"      - {workdir}/{f}:/srv/view/{f}" for f in folders]
    vols += [f"      - {readme}:/srv/view/README.txt:ro"] if readme else []
    return "\n".join([
        f"# written by ops/stack_sftp.py: do not edit (it is rewritten by `up`)",
        "services:",
        "  sftp:",
        f"    image: {image}",
        f"    container_name: stack-{name}-sftp",
        "    restart: unless-stopped",
        "    read_only: true",
        "    tmpfs: [\"/run\", \"/tmp\"]",
        "    cap_drop: [ALL]",
        "    cap_add: [SYS_CHROOT, SETUID, SETGID, CHOWN, DAC_OVERRIDE, FOWNER, AUDIT_WRITE]",
        "    security_opt: [\"no-new-privileges:true\"]",
        "    mem_limit: 256m",
        "    pids_limit: 64",
        "    environment:",
        f"      SFTP_UID: \"{who[0]}\"",
        f"      SFTP_GID: \"{who[1]}\"",
        f"      SFTP_UMASK: \"{who[2]}\"",
        "    ports:",
        f"      - \"{ip}:{port}:2222\"",
        "    volumes:",
        *vols, ""])


def image_checks_mounts(image):
    """True when the image's entrypoint checks the mounted folders (an older image would serve whatever docker mounted). When not, says so."""
    r = subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "grep", image, "-q", CHECK_MOUNT, "/entrypoint.sh"],
                       capture_output=True, text=True)
    if r.returncode == 0:
        return True
    why = (r.stderr or "").strip().splitlines()[-1:]
    print(f"{image} is older than this tool (its entrypoint does not check the mounted folders)" + (f", or docker could not run it ({why[0]})" if why else "")
          + f": {rebuild(image)}. Nothing was changed; `down` stops a container that is still running without the check.", file=sys.stderr)
    return False


def rebuild(image):
    """What to do about an old image. No deploy script sends sftp/, so building what the Docker host has would give the same image."""
    return f"copy the repository's sftp/ to this host, then rebuild it (docker build -t {image} sftp)"


def compose_image(text):
    """The image a compose file of this tool runs (`up` may have had another SFTP_IMAGE than this run has)."""
    m = re.search(r"^    image: (\S+)$", text, re.M)
    return m.group(1) if m else None


def unchecked_container(name):
    """True when the stack's SFTP container exists and was made without the workdir mount. The compose file cannot tell: a
    `docker compose up` that failed leaves the container from before under a new file."""
    r = subprocess.run(["docker", "inspect", "-f", "{{range .Mounts}}{{println .Destination}}{{end}}", f"stack-{name}-sftp"], capture_output=True, text=True)
    mounts = r.stdout.splitlines()
    return r.returncode == 0 and "/config/passhash" in mounts and CHECK_MOUNT not in mounts


def recreate(name, path):
    r = subprocess.run(["docker", "compose", "-p", f"stack-{name}-sftp", "-f", path, "up", "-d", "--force-recreate"])
    if r.returncode != 0:
        print(f"docker compose failed: the container may still be the one from before (`status {name}`); run this again", file=sys.stderr)
    return r.returncode


def with_check(text, name):
    """A compose file from before the folder check gets the workdir mount the check needs and keeps its folders, except those no longer shown
    (named like the note, or ending in a space). Its paths come from the file itself: the same root may be spelled another way today (a linked
    ~/aibridge). None when it has no such stack folder to take them from."""
    if f":{CHECK_MOUNT}:ro\n" in text:
        return text
    m = re.search(rf"^      - (/.*/stacks/{re.escape(name)})/sftp/hostkeys:/config/hostkeys\n", text, re.M)
    if not m:
        return None
    workdir = m.group(1) + "/workdir"
    dropped = rf"^      - {re.escape(workdir)}/(README\.txt:/srv/view/README\.txt|[^/:\n]* :/srv/view/[^/:\n]* )\n"
    return text[:m.end()] + check_volume(workdir) + "\n" + re.sub(dropped, "", text[m.end():], flags=re.M)


def cmd_passwd(name):
    d = os.path.join(stack_dir(name), "sftp")
    os.makedirs(d, mode=0o700, exist_ok=True)
    pw, user = new_password(), new_username()
    for fname, text in (("username", user), ("passhash", hash_password(pw))):
        tmp = os.path.join(d, fname + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(text + "\n")
        os.replace(tmp, os.path.join(d, fname))
    print(f"User: {user}\nPassword (shown once, only its hash is kept):\n\n    " + pw + "\n\nGive both to the person through a private channel. "
          "Run `up` (or `docker restart stack-%s-sftp`) so a running container takes the new ones." % name)
    return 0


def current_port(name):
    """The port the stack's SFTP listens on now (its compose file), or None."""
    try:
        m = re.search(r'^\s*- "[^"]*:([0-9]{4,5}):2222"$', open(os.path.join(stack_dir(name), "sftp", "docker-compose.yml")).read(), re.M)
    except OSError:
        return None
    return int(m.group(1)) if m else None


def cmd_up(name, port, deny):
    sd = os.path.join(stack_dir(name), "sftp")
    port = port or current_port(name) or 2230
    if not (os.path.exists(os.path.join(sd, "passhash")) and os.path.exists(os.path.join(sd, "username"))):
        print("no password yet: run `passwd` first", file=sys.stderr)
        return 1
    workdir = os.path.join(stack_dir(name), "workdir")
    folders = exposed(workdir, tuple(deny))
    if not folders:
        print("nothing to show: the workdir has no folders", file=sys.stderr)
        if unchecked_container(name):   # left running it would serve, at its next start, whatever the folders' names point to by then
            print("the container was made before the folder check: removing it (`up` again once there is a folder to show)", file=sys.stderr)
            if cmd_down(name) != 0:
                print(f"could NOT remove it: docker rm -f stack-{name}-sftp", file=sys.stderr)
        return 1
    if not image_checks_mounts(IMAGE):
        return 1
    os.makedirs(os.path.join(sd, "hostkeys"), mode=0o700, exist_ok=True)
    path = os.path.join(sd, "docker-compose.yml")
    with open(path, "w") as f:
        f.write(compose(name, workdir, folders, lan_ip(os.path.join(stack_dir(name), ".env")), port, who=identity(name), readme=write_readme(name)))
    rc = recreate(name, path)
    uid, gid, um = identity(name)
    print("shows: " + ", ".join(folders) + f"\naccount: uid {uid}, group {gid}, umask {um}" + (" (S7: the stack's agent)" if uid else " (root: the stack's bot is root)"))
    return rc


ENV_BLOCK = re.compile(r'    environment:\n(      SFTP_[A-Z]+: "[0-9]+"\n)+')


def follow_text(text, who):
    """The compose text with its account block set to `who` (identity()); everything else as it was. None when the file is not one of ours."""
    block = f'    environment:\n      SFTP_UID: "{who[0]}"\n      SFTP_GID: "{who[1]}"\n      SFTP_UMASK: "{who[2]}"\n'
    text = ENV_BLOCK.sub("", text)
    anchor = "    pids_limit: 64\n"
    if not text.startswith("# written by ops/stack_sftp.py") or text.count(anchor) != 1:
        return None
    return text.replace(anchor, anchor + block)


def cmd_follow(name):
    path = os.path.join(stack_dir(name), "sftp", "docker-compose.yml")
    if not os.path.exists(path):
        print("no SFTP for this stack: nothing to do")
        return 0
    old = open(path).read()
    who = identity(name)
    new = follow_text(old, who)
    new = None if new is None else with_check(new, name)
    if new is None:
        print(f"{path} is not one this tool wrote: run `up` instead", file=sys.stderr)
        return 1
    image = compose_image(new)
    if image is None:
        print(f"{path} is not one this tool wrote: run `up` instead", file=sys.stderr)
        return 1
    if new == old and not unchecked_container(name):
        print(f"account already uid {who[0]}, group {who[1]}, umask {who[2]}: nothing to do")
        return 0
    if not image_checks_mounts(image):   # an image with the check also takes the account (SFTP_UID)
        return 1
    with open(path + ".tmp", "w") as f:
        f.write(new)
    os.replace(path + ".tmp", path)
    rc = recreate(name, path)
    if rc == 0:
        print(f"account now uid {who[0]}, group {who[1]}, umask {who[2]} (same folders and port)")
    return rc


def cmd_down(name):
    path = os.path.join(stack_dir(name), "sftp", "docker-compose.yml")
    return subprocess.run(["docker", "compose", "-p", f"stack-{name}-sftp", "-f", path, "down"]).returncode


def cmd_status(name):
    workdir = os.path.join(stack_dir(name), "workdir")
    r = subprocess.run(["docker", "inspect", "-f", "{{.State.Status}}", f"stack-{name}-sftp"], capture_output=True, text=True)
    state = r.stdout.strip()
    print("container:", state or "not created", *([f"  (why: docker logs stack-{name}-sftp)"] if state in ("restarting", "exited") else []))
    try:   # what the running compose file says, against what the stack is now (nonroot marker): a mismatch needs `up` again
        text = open(os.path.join(stack_dir(name), "sftp", "docker-compose.yml")).read()
    except OSError:
        text = ""
    written = re.findall(r'SFTP_(UID|GID|UMASK): "([0-9]+)"', text)
    if unchecked_container(name) or (text and f":{CHECK_MOUNT}:ro\n" not in text):
        print("WARNING: the container or its compose file is from before the folder check: a link in a folder's place is served. To fix: "
              f"{rebuild(compose_image(text) or IMAGE)} and run `follow` (keeps these folders) or `up` with the same --deny.")
    now = identity(name)
    have = dict(written)
    if have:
        same = (int(have.get("UID", -1)), int(have.get("GID", -1)), have.get("UMASK")) == now
        print(f"account: uid {have.get('UID')}, group {have.get('GID')}, umask {have.get('UMASK')}" + ("" if same else f"  (the stack now wants {now[0]}:{now[1]} umask {now[2]}: run `up`)"))
    else:
        print(f"account: uid 0 (a compose file from before S7 support){'' if now[0] == 0 else ': the stack is S7 now, run `up`'}")
    for f in exposed(workdir):
        du = subprocess.run(["du", "-sh", os.path.join(workdir, f)], capture_output=True, text=True).stdout.split("\t")[0]
        print(f"  {f}  {du}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("cmd", choices=["passwd", "up", "follow", "down", "status"])
    ap.add_argument("stack")
    ap.add_argument("--port", type=int, default=None, help="default: the port it has now, else 2230")
    ap.add_argument("--deny", default=",".join(DEFAULT_DENY))
    a = ap.parse_args(argv)
    if not NAME.match(a.stack) or not os.path.isdir(stack_dir(a.stack)):
        print("unknown stack", file=sys.stderr)
        return 2
    if a.port is not None and not 1024 <= a.port <= 65535:
        print("bad port", file=sys.stderr)
        return 2
    deny = [x for x in a.deny.split(",") if x]
    return {"passwd": lambda: cmd_passwd(a.stack), "up": lambda: cmd_up(a.stack, a.port, deny), "follow": lambda: cmd_follow(a.stack), "down": lambda: cmd_down(a.stack), "status": lambda: cmd_status(a.stack)}[a.cmd]()


if __name__ == "__main__":
    sys.exit(main())
