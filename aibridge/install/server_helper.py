#!/usr/bin/env python3
"""Python side of the server role (aibridge/install/role_server.sh): the parts that are awkward or unsafe in bash.

  net-plan PROFILE LAN_IP LAN_CIDR EDGE_IP        the network values of this machine, from `ip` (empty argument = detect)
  ssh-peers                                       addresses people reach this machine from over SSH
  docker-plan PEERS LAN_CIDR                      the address ranges Docker may use without covering any of those
  docker-clash PEERS                              refuse a Docker network that covers one of them, a route or a name server
  peers-ok PEERS                                  refuse if the way back to one of those addresses goes into Docker
  shapes PROVIDER MODEL VERIFY                    token, Telegram id and key on stdin (3 lines): refuse a wrong shape
  code-diff SRC DEST [LIST] / code-copy SRC DEST UID GID [LIST]
                                                  the repository files the server needs (aibridge/, stt/); LIST records
                                                  the language files a copy put there, so a later one can remove the gone ones
  inputs SRC DOCKERFILE                           hash of everything a Dockerfile under SRC/aibridge copies
  env-get FILE KEY                                one value of a KEY=VALUE file
  env-set FILE KEY VALUE                          set it, keeping the other lines (not for secrets: argv)
  telegram NAME UID VERIFY                        token on stdin; ops/stack_telegram.py (run in ~/aibridge)
  telegram-state NAME UID                         token on stdin; exit 0 = the stack, its waker entry and container have it
  telegram-owner NAME UID VERIFY                  token on stdin; a report, exit 0: does Telegram know a chat with UID
                                                  (asked when VERIFY is yes), which other ids the bot ignored
  llm-key NAME PROVIDER MODEL VERIFY              key on stdin; ops/stack_keys.py (run in ~/aibridge)
  llm-state NAME PROVIDER MODEL                   key on stdin; exit 0 = the stack's saved files hold it with that model
  llm-stored DIR                                  the providers the stack in DIR has a key for (names only), or nothing
  lang-register NAME LANG                         the stack's text language in ops/gateways.json and ops/wake/stacks.json
  lang-state NAME LANG                            exit 0 = those two files and the bot's copy are in that language
  telegram-verify                                 token on stdin; ask Telegram: 0 accepted, 3 rejected, 1 no answer
  credentials-fix DIR PUBLIC_HOST                 make DIR/credentials.txt say what the stack has now
  gpu-register NAME ADDR [PROXY]                  gate token on stdin; the GPU host into ops/gateways.json for stack NAME
  gpu-state NAME ADDR [PROXY]                     gate token on stdin; exit 0 = registered, and the stack's files say so.
                                                  PROXY: "new" = "credproxy": true with the first registration of the host
                                                  for the stack, "always" = also when it was registered already
Secrets arrive on stdin only and are never printed. Test: python3 -I install/install_server_selftest.py
"""
import contextlib
import copy
import fnmatch
import hashlib
import io
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time

PARTS = ("aibridge", "stt")   # what the server needs of the repository (compose builds ../stt)
GUEST_NET = ipaddress.ip_network("172.28.0.0/16")
RFC1918 = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
INSIDE_PRIVATE = RFC1918 + [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "100.64.0.0/10")]


def die(msg):
    print(msg, file=sys.stderr)
    raise SystemExit(1)


# ---------- network ----------
def private(ip):
    return any(ipaddress.ip_address(ip) in n for n in RFC1918)


def net_plan(profile, lan_ip, lan_cidr, edge_ip, primary, ifaces):
    """primary: the address of the default route. ifaces: [(device, address, prefix)] of the machine's own interfaces
    (Docker's bridges left out). Returns {profile, lan_ip, lan_cidr, edge_ip}; ValueError says why it cannot."""
    if profile not in ("", "auto", "home", "vps"):
        raise ValueError("PROFILE must be auto, home or vps")
    for dev, addr, plen in ifaces:
        if ipaddress.ip_network(f"{addr}/{plen}", strict=False).overlaps(GUEST_NET):
            raise ValueError(f"interface {dev} uses an address inside {GUEST_NET}, which the stacks need: the firewall would "
                             "cut it off (that could include your SSH session)")
    for label, value in (("LAN_IP", lan_ip), ("EDGE_IP", edge_ip)):
        if value:
            try:
                ipaddress.IPv4Address(value)
            except ValueError:
                raise ValueError(f"{label} is not an IPv4 address") from None
    if lan_cidr:
        try:
            net = ipaddress.IPv4Network(lan_cidr)
        except ValueError:
            raise ValueError("LAN_CIDR is not a network (like 192.0.2.0/24, host bits zero)") from None
        if net.prefixlen < 8:
            raise ValueError("LAN_CIDR is wider than /8: that would let outside addresses reach the published ports")
    if profile in ("", "auto"):
        profile = "home" if primary and private(primary) else "vps"
    have = {a for _, a, _ in ifaces}
    if profile == "vps":
        ip = lan_ip or "127.0.0.1"
        if not any(ipaddress.ip_address(ip) in n for n in INSIDE_PRIVATE):
            raise ValueError("LAN_IP is a public address: nothing is published on a public address")
        if not ip.startswith("127.") and ip not in have:
            raise ValueError("LAN_IP is not an address of this machine")
        return {"profile": "vps", "lan_ip": ip, "lan_cidr": lan_cidr or "127.0.0.0/8", "edge_ip": edge_ip or "127.0.0.1"}
    ip = lan_ip or primary
    if not ip or not private(ip):
        raise ValueError("PROFILE=home needs a private LAN address (LAN_IP); on a rented server use PROFILE=vps")
    if ip not in have:
        raise ValueError("LAN_IP is not an address of this machine")
    plen = next(p for _, a, p in ifaces if a == ip)
    return {"profile": "home", "lan_ip": ip,
            "lan_cidr": lan_cidr or str(ipaddress.ip_network(f"{ip}/{plen}", strict=False)), "edge_ip": edge_ip or "127.0.0.1"}


def read_net():
    def ip_json(*args):
        return json.loads(subprocess.run(["ip", "-j", "-4", *args], capture_output=True, text=True, check=True).stdout or "[]")
    route = ip_json("route", "get", "1.1.1.1") if subprocess.run(["ip", "-4", "route", "get", "1.1.1.1"],
                                                                  capture_output=True).returncode == 0 else []
    primary = route[0].get("prefsrc", "") if route else ""
    ifaces = []
    for link in ip_json("addr", "show"):
        dev = link.get("ifname", "")
        if dev == "lo" or dev.startswith(("docker", "br-", "veth")):
            continue
        ifaces += [(dev, a["local"], a["prefixlen"]) for a in link.get("addr_info", [])]
    return primary, ifaces


# ---------- Docker must not take an address the machine already talks to ----------
# A Docker network is a route: if it covers the address an SSH session comes from (a VPN or an office network inside 172.17/16
# is enough), the replies go into the bridge and the machine is unreachable the moment the daemon starts.
DOCKER_DEVICES = ("docker", "br-", "veth")


def docker_plan(avoid):
    """avoid: addresses or networks in use. Docker gets /16 ranges of 172.17-172.21 (what the firewall lets out) that
    cover none of them: the first for its own bridge, the rest for new networks. ValueError when fewer than two are free."""
    taken = [ipaddress.ip_network(a, strict=False) for a in avoid if a]
    free = [f"172.{n}.0.0/16" for n in range(17, 22) if not any(ipaddress.ip_network(f"172.{n}.0.0/16").overlaps(t) for t in taken)]
    if len(free) < 2:
        raise ValueError("172.17-172.21 are (almost) all in use on this network: Docker has no safe address range")
    return {"bip": free[0].replace(".0.0/16", ".0.1/16"), "pools": free[1:]}


def parse_accepted(text):
    """IPv4 sources of accepted SSH logins in sshd's journal lines."""
    return set(re.findall(r"Accepted \S+ for \S+ from (\d+\.\d+\.\d+\.\d+) port", text))


def ssh_peers():
    peers = set()
    r = subprocess.run(["ss", "-Htnp", "state", "established"], capture_output=True, text=True)
    for line in r.stdout.splitlines():
        words = line.split()
        if len(words) >= 4 and "sshd" in line:
            peers.add(words[3].rsplit(":", 1)[0].strip("[]").removeprefix("::ffff:"))
    pid = os.getpid()
    while pid > 1:   # sudo drops SSH_CONNECTION from our environment; the shell above still has it
        try:
            for item in open(f"/proc/{pid}/environ", "rb").read().split(b"\0"):
                if item.startswith(b"SSH_CONNECTION="):
                    peers.add(item.split(b"=", 1)[1].split()[0].decode().removeprefix("::ffff:"))
            pid = int(open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    r = subprocess.run(["journalctl", "-q", "--no-pager", "--since", "-30 days", "-t", "sshd", "-t", "sshd-session"],
                       capture_output=True, text=True, errors="replace")
    peers |= parse_accepted(r.stdout)
    # a login from one of this machine's own addresses (a script that uses SSH to itself) is not a way that can be lost
    peers -= {a for _, a, _ in read_net()[1]}
    return sorted(p for p in peers if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", p) and not p.startswith("127."))


def in_use():
    """Addresses and networks of this machine that are not Docker's: interfaces, routes, gateways, name servers."""
    def ip_json(*args):
        return json.loads(subprocess.run(["ip", "-j", "-4", *args], capture_output=True, text=True, check=True).stdout or "[]")
    out = set()
    for r in ip_json("route", "show"):
        if r.get("dev", "").startswith(DOCKER_DEVICES):
            continue
        out.update(x for x in (r.get("dst"), r.get("gateway"), r.get("prefsrc")) if x and x != "default")
    for path in ("/etc/resolv.conf", "/run/systemd/resolve/resolv.conf"):
        try:
            out.update(w[1] for w in (ln.split() for ln in open(path)) if len(w) > 1 and w[0] == "nameserver"
                       and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", w[1]) and not w[1].startswith("127."))
        except OSError:
            pass
    return sorted(out)


def clash(subnets, avoid):
    """The first (Docker network, address in use) pair that overlap, or None. The stacks' own range is left out."""
    for s in subnets:
        net = ipaddress.ip_network(s, strict=False)
        if net.version != 4 or net.subnet_of(GUEST_NET):
            continue
        for a in avoid:
            if a and net.overlaps(ipaddress.ip_network(a, strict=False)):
                return str(net), a
    return None


def docker_subnets():
    ids = subprocess.run(["docker", "network", "ls", "-q"], capture_output=True, text=True, check=True).stdout.split()
    r = subprocess.run(["docker", "network", "inspect", *ids], capture_output=True, text=True, check=True)
    return [c["Subnet"] for n in json.loads(r.stdout) for c in (n.get("IPAM", {}).get("Config") or []) if c.get("Subnet")]


def lost_peers(peers, route_get):
    """Peers whose way back leads into Docker. route_get(ip) -> the first line of `ip -4 route get ip`."""
    lost = []
    for p in peers:
        words = route_get(p).split()
        dev = words[words.index("dev") + 1] if "dev" in words else ""
        if not words or dev.startswith(DOCKER_DEVICES) or words[0] == "local":
            lost.append(p)
    return lost


# ---------- code ----------
def ignore_rules(src):
    rules = []
    try:
        for line in open(os.path.join(src, ".gitignore"), encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith(("#", "!")):
                rules.append((line.rstrip("/"), line.endswith("/")))
    except OSError:
        pass
    # never copied, whatever .gitignore says: secrets and the state of an installation
    for extra in (".env", ".env.*", "ops.env", "*.key", "*.pem", "credentials.txt", "__pycache__", "*.pyc", ".git",
                  "answers", "answers.*"):
        rules.append((extra, False))
    return rules


def ignored(rel, is_dir, rules):
    """rel: path from the repository root. The subset of .gitignore syntax this repository uses."""
    if rel.endswith(".env.example") or (os.path.basename(rel).startswith("answers") and rel.endswith(".example")):
        return False
    parts = rel.split("/")
    for pat, dir_only in rules:
        if dir_only and not is_dir:
            continue
        segs = pat.lstrip("/").split("/")
        if len(segs) == 1 and not pat.startswith("/"):
            if fnmatch.fnmatchcase(parts[-1], segs[0]):
                return True
        elif len(segs) == len(parts) and all(fnmatch.fnmatchcase(p, s) for p, s in zip(parts, segs)):
            return True
    return False


def answers_file(rel):
    """A filled answers file of the installer (secrets): never copied, also when .gitignore does not name it."""
    name = os.path.basename(rel)
    return (name == "answers" or name.startswith("answers.")) and not name.endswith(".example")


def source_files(src):
    """The files to install, relative to the repository root."""
    if os.path.exists(os.path.join(src, ".git")) and shutil.which("git"):
        r = subprocess.run(["git", "-c", f"safe.directory={src}", "-C", src, "ls-files", "-co", "--exclude-standard", "-z", "--", *PARTS],
                           capture_output=True)
        if r.returncode == 0:
            return sorted(f for f in r.stdout.decode().split("\0")
                          if f and os.path.lexists(os.path.join(src, f)) and not answers_file(f))
    rules, out = ignore_rules(src), []
    for part in PARTS:
        for root, dirs, files in os.walk(os.path.join(src, part)):
            base = os.path.relpath(root, src)
            dirs[:] = [d for d in dirs if not ignored(f"{base}/{d}", True, rules)]
            out += [f"{base}/{f}" for f in files if not ignored(f"{base}/{f}", False, rules)]
    return sorted(out)


def same(a, b):
    if os.path.islink(a):
        return os.path.islink(b) and os.readlink(a) == os.readlink(b)
    if os.path.islink(b) or not os.path.isfile(b):
        return False
    if bool(os.stat(a).st_mode & 0o111) != bool(os.stat(b).st_mode & 0o111):
        return False
    with open(a, "rb") as fa, open(b, "rb") as fb:
        return fa.read() == fb.read()


PACKS = "aibridge/locales/"


def file_sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def gone_packs(src, dest, listed):
    """Language files an earlier copy put in DEST (the list LISTED) that SRC no longer has and that nobody changed since.
    A file or a language somebody added is in no list, so it is never one of them."""
    try:
        with open(listed, encoding="utf-8") as f:
            had = json.load(f)
    except (TypeError, OSError, ValueError):
        return []
    now, out = set(source_files(src)), []
    for rel, sha in had.items():
        path = os.path.join(dest, rel)
        if rel.startswith(PACKS) and ".." not in rel.split("/") and rel not in now and os.path.isfile(path) \
           and not os.path.islink(path) and file_sha(path) == sha:
            out.append(rel)
    return sorted(out)


def differing(src, dest):
    return [f for f in source_files(src) if not same(os.path.join(src, f), os.path.join(dest, f))]


def code_diff(src, dest, listed=None):
    return differing(src, dest) + gone_packs(src, dest, listed)


def code_copy(src, dest, uid, gid, listed=None):
    changed, gone = differing(src, dest), gone_packs(src, dest, listed)
    for rel in gone:
        os.remove(os.path.join(dest, rel))
        d = os.path.dirname(rel)
        while d.startswith(PACKS):   # the folder of a language that is gone, once it is empty
            try:
                os.rmdir(os.path.join(dest, d))
            except OSError:
                break
            d = os.path.dirname(d)
    for rel in changed:
        a, b = os.path.join(src, rel), os.path.join(dest, rel)
        missing, d = [], os.path.dirname(b)
        while d and not os.path.isdir(d):
            missing.append(d)
            d = os.path.dirname(d)
        for d in reversed(missing):
            os.mkdir(d, 0o755)
            os.chmod(d, 0o755)
            os.chown(d, uid, gid)
        if os.path.lexists(b):
            os.remove(b)
        if os.path.islink(a):
            os.symlink(os.readlink(a), b)
        else:
            shutil.copyfile(a, b)
            os.chmod(b, 0o755 if os.stat(a).st_mode & 0o111 else 0o644)
        os.chown(b, uid, gid, follow_symlinks=False)
    if listed:
        paths = {f: os.path.join(src, f) for f in source_files(src) if f.startswith(PACKS)}
        with open(listed, "w", encoding="utf-8") as f:
            json.dump({rel: file_sha(a) for rel, a in paths.items() if not os.path.islink(a)}, f)
    return len(changed) + len(gone)


def copied_paths(dockerfile_text):
    out = []
    for line in dockerfile_text.replace("\\\n", " ").splitlines():
        words = line.split()
        if words[:1] == ["COPY"]:
            args = [w for w in words[1:] if not w.startswith("--")]
            if not any(w.startswith("--from=") for w in words[1:]):
                out += args[:-1]
    return out


def inputs_hash(src, dockerfile):
    ctx = os.path.join(src, os.path.dirname(dockerfile))
    text = open(os.path.join(src, dockerfile), encoding="utf-8").read()
    h = hashlib.sha256(text.encode())
    files = []
    for p in copied_paths(text):
        full = os.path.join(ctx, p)
        if os.path.isdir(full):
            for root, dirs, names in os.walk(full):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                files += [os.path.join(root, n) for n in names if not n.endswith(".pyc")]
        else:
            files.append(full)
    for f in sorted(files):
        h.update(os.path.relpath(f, ctx).encode() + b"\0")
        with open(f, "rb") as fh:
            h.update(hashlib.sha256(fh.read()).digest())
    return h.hexdigest()


# ---------- KEY=VALUE files ----------
def env_read(path):
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                k, sep, v = line.rstrip("\n").partition("=")
                if sep and not k.startswith("#"):
                    out[k] = v
    except OSError:
        pass
    return out


def env_set(path, key, value):
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
        st = os.stat(path)
    except FileNotFoundError:
        lines, st = [], None
    lines = [ln for ln in lines if not ln.startswith(key + "=")] + [f"{key}={value}"]
    tmp = f"{path}.tmp.{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    if st and os.geteuid() == 0:
        os.chown(tmp, st.st_uid, st.st_gid)
    os.replace(tmp, path)


# ---------- the stack ----------
def ops_path():
    sys.path.insert(0, os.path.join(os.getcwd(), "ops"))


def stdin_line():
    return sys.stdin.readline().strip()


def shapes(provider, model, verify, stream=None):
    """Refuse a wrong token, id or key early, with the same patterns the repository's scripts use."""
    ops_path()
    import stack_keys
    import stack_telegram
    read = (stream or sys.stdin).readline
    token, uid, key = read().strip(), read().strip(), read().strip()
    if bool(token) != bool(uid):
        die("TELEGRAM_BOT_TOKEN and TELEGRAM_USER_ID go together: one of the two is missing")
    if token and not stack_telegram.TOKEN_RE.fullmatch(token):
        die("TELEGRAM_BOT_TOKEN does not look like a bot token (digits, a colon, 35 characters)")
    if uid and not stack_telegram.ID_RE.fullmatch(uid):
        die("TELEGRAM_USER_ID must be a number of 5 to 15 digits")
    if token and uid == token.split(":")[0]:
        die("TELEGRAM_USER_ID is the bot's own id (the digits before the colon in the token); yours is the number "
            "@userinfobot gives you")
    if bool(provider) != bool(key):
        die("LLM_PROVIDER and LLM_API_KEY go together: one of the two is missing")
    if provider:
        if provider not in stack_keys.LLM:
            die("LLM_PROVIDER must be one of " + ", ".join(stack_keys.LLM))
        if not re.fullmatch(stack_keys.SHAPE[provider], key):
            die(f"LLM_API_KEY does not look like a {provider} key")
        if not model and provider != "nvidia" and verify != "yes":
            die(f"LLM_MODEL is required for {provider} when VERIFY_LIVE is not yes (nothing is asked of the provider to pick one)")
    if model and not re.fullmatch(r"[A-Za-z0-9._:/-]{3,100}", model):
        die("LLM_MODEL has characters a model id does not have")


def telegram(name, uid, verify):
    ops_path()
    import stack_telegram
    check = stack_telegram.get_me if verify == "yes" else (lambda token: ("(not verified)", None))
    return stack_telegram.main([name, uid, "--no-recreate"], token_check=check)


def telegram_state(name, uid):
    token = stdin_line()
    envf = os.path.join("stacks", name, ".env")
    e = env_read(envf)
    if e.get("TELEGRAM_BOT_TOKEN") != token or e.get("TELEGRAM_ALLOWED_USERS") != uid:
        die("stacks/%s/.env does not hold this bot yet" % name)
    conf = json.load(open("ops/wake/stacks.json"))
    if not any(s["name"] == name and s.get("telegram_env") for s in conf["stacks"]):
        die("the waker does not watch this bot yet")
    r = subprocess.run(["docker", "inspect", "-f", "{{json .Config.Env}}", f"stack-{name}-hermes"], capture_output=True, text=True)
    have = [] if r.returncode else (json.loads(r.stdout or "[]") or [])
    if f"TELEGRAM_BOT_TOKEN={token}" not in have or f"TELEGRAM_ALLOWED_USERS={uid}" not in have:
        die("the Hermes container was not recreated with the bot yet")


# the line Hermes's Telegram adapter logs (at WARNING, so on stderr) when it drops a message of somebody not allowed
BLOCKED_RE = re.compile(r" WARNING [\w.]+: \[Telegram[^\]\n]*\] Blocked unauthorized user (\d{5,15}) in chat (\d{5,15})$", re.M)


def blocked_in_logs(name):
    """Ids the awake assistant dropped, from `docker logs` only: the files under persist/ are the agent's to write."""
    try:
        r = subprocess.run(["docker", "logs", "--tail", "20000", f"stack-{name}-hermes"], stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return []
    return [user for user, chat in BLOCKED_RE.findall(r.stdout) if user == chat]   # equal = a private chat


def ignored_by_waker(name):
    """Ids the waker saw write while the assistant slept (tg_ignored in its state file)."""
    try:
        with open(os.path.join("ops", "wake", f"{name}.state.json"), encoding="utf-8") as f:
            ids = json.load(f).get("tg_ignored")
    except (OSError, ValueError, AttributeError):
        return []
    return [str(i) for i in ids if type(i) is int and 10000 <= i < 10**15] if isinstance(ids, list) else []


def telegram_owner(name, uid, live, check=None):
    """For the summary (token on stdin): does Telegram know a chat of the bot with TELEGRAM_USER_ID, and if not, which
    other private ids the bot ignored. It changes nothing and returns 0. Ids only: no name or text a stranger chose."""
    token = stdin_line()
    owner = "unknown"
    # a bot moved to a Local Bot API server is never asked about at the cloud (ops/stack_telegram.py)
    if live == "yes" and not env_read(os.path.join("stacks", name, ".env")).get("TELEGRAM_API_ID"):
        if check is None:
            ops_path()
            import stack_telegram
            check = stack_telegram.chat_known
        owner = {True: "seen", False: "not-seen"}.get(check(token, uid), "unknown")
    ids = []
    if owner != "seen":
        # five of each source, the ones that wrote last: a full record of the waker must not push out what only the log has
        for found in (blocked_in_logs(name), ignored_by_waker(name)):
            ids += list(dict.fromkeys(i for i in reversed(found) if i != uid))[:5][::-1]
        ids = list(dict.fromkeys(ids))
    print(f"owner={owner}")
    print("ignored=" + " ".join(ids))
    return 0


# What keys_server.do_save does after its provider checks, without asking the provider anything.
STORE_UNVERIFIED = r"""
import json, sys
sys.path.insert(0, "/app")
import keys_server as k
kind, name, activate = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
model = sys.argv[4] or k.PROVIDERS[name]["default"]
ok, note = k.store_key(name, sys.stdin.readline().strip(), model, activate)
print(json.dumps({"ok": ok, "msg": ("stored without asking the provider (VERIFY_LIVE is not yes); model " + model) if ok else note}))
"""


def llm_key(name, provider, model, verify):
    ops_path()
    import stack_keys
    if verify != "yes":
        stack_keys.INSIDE = STORE_UNVERIFIED
    return stack_keys.main([name, provider] + (["--model", model] if model else []))


def llm_state(name, provider, model, key):
    """Read from the stack's saved copy (root only), so a sleeping stack is not woken to answer."""
    persist = os.path.join("stacks", name, "persist")
    try:
        auth = open(os.path.join(persist, "auth.json"), encoding="utf-8").read()
        config = open(os.path.join(persist, "config.yaml"), encoding="utf-8").read()
    except FileNotFoundError:
        return "the stack has not saved its settings yet"
    if key not in auth:
        return "the key is not stored in the stack"
    block, got = False, {}
    for line in config.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):   # the model block is full of comments and blank lines
            continue
        if not line.startswith((" ", "\t")):
            block = line.startswith("model:")
        elif block:
            k, sep, v = line.strip().partition(":")
            if sep:
                got[k] = v.strip().strip("'\"")
    if got.get("provider") != provider or (model and got.get("default") != model):
        return f"the stack's model is {got.get('provider')}/{got.get('default')}, not the one asked for"
    return ""


def llm_stored(stack_dir):
    """Providers with a key in the stack: its compose .env, or what its Hermes saved. Names only, never a value."""
    have = set()
    for name, value in env_read(os.path.join(stack_dir, ".env")).items():
        if value and name in ("NVIDIA_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "HF_TOKEN"):
            have.add({"HF_TOKEN": "huggingface"}.get(name, name.split("_")[0].lower()))
    try:
        with open(os.path.join(stack_dir, "persist", "auth.json"), encoding="utf-8") as f:
            pool = json.load(f).get("credential_pool") or {}
        have |= {name for name, keys in pool.items() if keys}
    except (OSError, ValueError, AttributeError):
        pass
    return sorted(have)


def telegram_verify():
    ops_path()
    import stack_telegram
    user, why = stack_telegram.get_me(stdin_line())
    if user:
        print("bot @" + user)
        return 0
    print(why, file=sys.stderr)
    return 3 if why == "bad_token" else 1


def credentials_fix(stack_dir, public_host):
    """provision_stack.sh writes credentials.txt before the bot and the key are added, with words for the operator's own
    setup: keep the logins, correct the rest. Written in place (owner and mode stay)."""
    env = env_read(os.path.join(stack_dir, ".env"))
    fd = os.open(os.path.join(stack_dir, "credentials.txt"), os.O_RDWR | os.O_NOFOLLOW)
    with os.fdopen(fd, "r+", encoding="utf-8") as f:
        lines = f.read().splitlines()
        for i, line in enumerate(lines):
            if line.startswith("Web UI"):
                lines[i] = f"Web UI:  http://{env.get('LAN_IP', '')}:{env.get('WEB_PORT', '')}" + (
                    f"      public name: https://{public_host}" if public_host else "")
            elif line.startswith("LLM key:"):
                have = llm_stored(stack_dir)
                lines[i] = "LLM key: " + (f"stored in the stack ({', '.join(have)})" if have
                                          else "NONE yet: add one on the keys page (/keys/) of the web page")
            elif line.startswith("Telegram:"):
                lines[i] = "Telegram: " + ("enabled" if env.get("TELEGRAM_BOT_TOKEN") else "not enabled (optional)")
        f.seek(0)
        f.truncate()
        f.write("\n".join(lines) + "\n")


# ---------- the GPU host ----------
MASTER = os.path.join("ops", "gateways.json")   # the operator's master list (ops/gateways_sync.py), relative to ~/aibridge
GPU_HOST, BY = "gpu", "_written_by"              # BY marks a host entry the installer made: only that one it may correct


def gpu_merge(master, name, addr, token, proxy=""):
    """The master with the GPU host, and stack NAME allowed to use it (voice notes read "gpu", the web page's voice "voice").
    Nothing else is touched. An entry written by hand only gets what it lacks; ValueError names the keys that disagree.
    proxy: "new" sets the stack's "credproxy": true when the host is registered for it the first time, "always" also later;
    a "credproxy" that is there, false too, is left as it is."""
    out = copy.deepcopy(master)
    want = {"addr": addr, "stt": 8620, "gate_port": 8700, "gate_token": token}
    try:
        hosts, stacks = out.setdefault("hosts", {}), out.setdefault("stacks", {})
        host = hosts.get(GPU_HOST)
        if host is None:
            hosts[GPU_HOST] = {**want, BY: "aibridge/install"}
        elif BY in host:
            host.update(want)
        else:
            differs = [k for k, v in want.items() if k in host and host[k] != v]
            if differs:
                raise ValueError(f'{MASTER} has a host "{GPU_HOST}" that this installer did not write, with another '
                                 f'{", ".join(differs)}: correct or remove that entry; nothing was changed')
            for k, v in want.items():
                host.setdefault(k, v)
        stack = stacks.setdefault(name, {})
        first = GPU_HOST not in stack.get("gpu", [])
        for key in ("gpu", "voice"):
            if GPU_HOST not in stack.setdefault(key, []):
                stack[key] = stack[key] + [GPU_HOST]
        if proxy == "always" or (proxy == "new" and first):
            stack.setdefault("credproxy", True)
    except (AttributeError, TypeError):
        raise ValueError(f"{MASTER} does not have the shape of ops/gateways.json.example: nothing was changed") from None
    return out


def proxy_blockers(master, name):
    """What would make ops/gateways_sync.py refuse stack NAME of MASTER with "credproxy": true: entries and files by name,
    never a value. The same three tests as its credproxy_write."""
    ops_path()
    import credproxy
    import gateways_sync
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            cfg = gateways_sync.build(master, name)
    except (KeyError, TypeError, AttributeError) as e:
        raise ValueError(f"ops/gateways_sync.py cannot build the config of {name} from {MASTER} ({type(e).__name__}): "
                         "nothing was changed") from None
    try:
        agent, routes = credproxy.split(cfg, "proxy-token-for-this-check")
    except ValueError as e:
        return [str(e)]
    tokens = gateways_sync.master_tokens(master) | {r["token"] for r in routes}
    return credproxy.leftover_secrets(agent) + gateways_sync.credproxy_leftovers(gateways_sync.stack_dir(name), tokens)


def gpu_plan(master, name, addr, token, proxy=""):
    """gpu_merge, leaving "credproxy" out when this run would be the one to set it and the proxy cannot carry the stack:
    the sync would refuse the stack for as long as the flag is there. -> (the new master, what stands in the way)"""
    new = gpu_merge(master, name, addr, token, proxy)
    if "credproxy" in (master.get("stacks", {}).get(name) or {}) or "credproxy" not in new["stacks"][name]:
        return new, []
    why = proxy_blockers(new, name)
    return (gpu_merge(master, name, addr, token), why) if why else (new, [])


def no_proxy_say(why):
    """The line role_server.sh reads (gpu_check, gpu_apply)."""
    if why:
        print("no-proxy: " + ", ".join(why))


def master_read():
    """(master, its text); an empty one when there is no file yet."""
    try:
        with open(MASTER, encoding="utf-8") as f:
            text = f.read()
        return json.loads(text), text
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as e:   # the content is never shown: it holds tokens
        raise ValueError(f"{MASTER} cannot be read as JSON ({type(e).__name__}): nothing was changed") from None


def private_write(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(text)


def master_write(new, text):
    """Replace the master (0600), keeping the previous TEXT beside it. Returns words that name the kept file."""
    said = ""
    if text is not None:
        first = bak = f"{MASTER}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        n = 1
        while os.path.exists(bak):      # two changes within a second keep both
            n += 1
            bak = f"{first}-{n}"
        private_write(bak, text)
        said = f" (previous file: {bak})"
    private_write(MASTER + ".tmp", json.dumps(new, indent=2) + "\n")
    os.replace(MASTER + ".tmp", MASTER)
    return said


def gpu_register(name, addr, token, proxy=""):
    master, text = master_read()
    new, why = gpu_plan(master, name, addr, token, proxy)
    no_proxy_say(why)
    if new == master:
        os.chmod(MASTER, 0o600)
        return f"{MASTER} already has the GPU host"
    return f"GPU host written to {MASTER} for {name}" + master_write(new, text)


def gpu_state(name, addr, token, proxy=""):
    """"" when the master registers the host and the stack's files are what ops/gateways_sync.py writes from it; else why not."""
    master, _ = master_read()
    new, why = gpu_plan(master, name, addr, token, proxy)
    if new != master or os.stat(MASTER).st_mode & 0o077:
        return f"{MASTER} does not register the GPU host for {name} yet"
    ops_path()
    import gateways_sync
    with contextlib.redirect_stdout(io.StringIO()):
        want = [(os.path.join("stacks", name, "voice", "gateways.json"), gateways_sync.voice_build(master, name))]
        bot = gateways_sync.build(master, name)
    if master["stacks"][name].get("credproxy") is True:   # the bot's copy goes through the proxy, which holds the token
        import credproxy
        folder = os.path.join("stacks", name, "credproxy")
        try:
            with open(os.path.join(folder, "stack.token"), encoding="utf-8") as f:
                mine = f.read().strip()
            with open(os.path.join(folder, "credproxy.env"), encoding="utf-8") as f:
                held = f.read()
        except OSError:
            return f"{folder}/ is not written yet (ops/gateways_sync.py)"
        bot, routes = credproxy.split(bot, mine)
        if held != credproxy.env_file(routes, mine):
            return f"{folder}/credproxy.env is not what ops/gateways_sync.py writes from the master"
    want.append((os.path.join(gateways_sync.stack_dir(name), "gateways.json"), bot))
    for path, cfg in want:
        try:
            with open(path, encoding="utf-8") as f:
                if json.load(f) == cfg:
                    continue
        except (OSError, ValueError):
            pass
        return f"{path} is not what ops/gateways_sync.py writes from the master"
    no_proxy_say(why)
    return ""


# ---------- the language of the stack's texts ----------
WAKER = os.path.join("ops", "wake", "stacks.json")   # relative to ~/aibridge


def lang_merge(master, name, lang):
    """The master with stack NAME's texts in LANG. A "langs" set that lacks it (LANG would be dropped without a warning)
    gets it in front, for this stack only; nothing else is touched."""
    out = copy.deepcopy(master)
    try:
        stack = out.setdefault("stacks", {}).setdefault(name, {})
        stack["lang"] = lang
        langs = stack.get("langs", out.get("langs"))
        if isinstance(langs, list) and langs and lang not in langs:
            stack["langs"] = [lang] + langs
    except (AttributeError, TypeError):
        raise ValueError(f"{MASTER} does not have the shape of ops/gateways.json.example: nothing was changed") from None
    return out


def waker_read(name):
    """(the waker's settings, the entry of stack NAME or None)."""
    try:
        with open(WAKER, encoding="utf-8") as f:
            conf = json.load(f)
        return conf, next((s for s in conf.get("stacks", []) if s.get("name") == name), None)
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError, AttributeError, TypeError) as e:
        raise ValueError(f"{WAKER} cannot be read ({type(e).__name__}): nothing was changed") from None


def lang_register(name, lang):
    """A new stack has no waker entry until it is provisioned: run again after that."""
    master, text = master_read()
    new = lang_merge(master, name, lang)
    conf, entry = waker_read(name)
    said = []
    if new != master:
        said.append(f"written to {MASTER}" + master_write(new, text))
    if entry is not None and entry.get("lang") != lang:
        entry["lang"] = lang
        with open(WAKER + ".tmp", "w", encoding="utf-8") as f:
            json.dump(conf, f, indent=2)
            f.write("\n")
        os.replace(WAKER + ".tmp", WAKER)
        said.append("set in the waker's entry")
    return f"language {lang} of {name}: " + (", ".join(said) or "nothing to change")


def lang_state(name, lang):
    """"" when the master, the bot's copy and the waker's entry of stack NAME are in LANG; else why not."""
    master, _ = master_read()
    if lang_merge(master, name, lang) != master:
        return f"{MASTER} does not set the language {lang} for {name} yet"
    path = os.path.join("stacks", name, "gateways", "gateways.json")
    try:
        with open(path, encoding="utf-8") as f:
            bot = json.load(f)
    except (OSError, ValueError):
        bot = {}
    if bot.get("lang") != lang or lang not in (bot.get("langs") or [lang]):
        return f"{path} is not in {lang} yet (ops/gateways_sync.py)"
    entry = waker_read(name)[1]
    if entry is None or entry.get("lang") != lang:
        return f"the waker's entry of {name} is not in {lang} yet"
    return ""


def main(argv):
    cmd, args = (argv[0] if argv else ""), argv[1:]
    if cmd == "net-plan" and len(args) == 4:
        try:
            plan = net_plan(*args, *read_net())
        except ValueError as e:
            die(str(e))
        for k, v in plan.items():
            print(f"{k}={v}")
    elif cmd == "ssh-peers" and not args:
        print(" ".join(ssh_peers()))
    elif cmd == "docker-plan" and len(args) == 2:
        try:
            plan = docker_plan(args[0].split() + in_use() + [args[1]])
        except ValueError as e:
            die(str(e))
        print("bip=" + plan["bip"])
        print("pools=" + " ".join(plan["pools"]))
    elif cmd == "docker-clash" and len(args) == 1:
        hit = clash(docker_subnets(), args[0].split() + in_use())
        if hit:
            die(f"Docker's network {hit[0]} covers {hit[1]}, which this machine needs (an SSH client, a route or a name server)")
    elif cmd == "peers-ok" and len(args) == 1:
        lost = lost_peers(args[0].split(), lambda ip: subprocess.run(["ip", "-4", "route", "get", ip], capture_output=True,
                                                                    text=True).stdout.split("\n")[0])
        if lost:
            die("the way back to " + ", ".join(lost) + " now leads into Docker")
    elif cmd == "shapes" and len(args) == 3:
        shapes(*args)
    elif cmd == "code-diff" and len(args) in (2, 3):
        changed = code_diff(*args)
        print(f"{len(changed)} of {len(source_files(args[0]))} files differ")
        return 1 if changed else 0
    elif cmd == "code-copy" and len(args) in (4, 5):
        print(f"copied or removed {code_copy(args[0], args[1], int(args[2]), int(args[3]), *args[4:])} files")
    elif cmd == "inputs" and len(args) == 2:
        print(inputs_hash(*args))
    elif cmd == "env-get" and len(args) == 2:
        print(env_read(args[0]).get(args[1], ""))
    elif cmd == "env-set" and len(args) == 3:
        env_set(*args)
    elif cmd == "telegram" and len(args) == 3:
        return telegram(*args)
    elif cmd == "telegram-state" and len(args) == 2:
        telegram_state(*args)
    elif cmd == "telegram-owner" and len(args) == 3:
        return telegram_owner(*args)
    elif cmd == "llm-key" and len(args) == 4:
        return llm_key(*args)
    elif cmd == "llm-state" and len(args) == 3:
        why = llm_state(*args, stdin_line())
        if why:
            die(why)
    elif cmd == "llm-stored" and len(args) == 1:
        print(" ".join(llm_stored(args[0])))
    elif cmd == "telegram-verify" and not args:
        return telegram_verify()
    elif cmd == "credentials-fix" and len(args) == 2:
        credentials_fix(*args)
    elif cmd in ("lang-register", "lang-state") and len(args) == 2:
        try:
            out = (lang_register if cmd == "lang-register" else lang_state)(*args)
        except ValueError as e:
            die(str(e))
        if cmd == "lang-register":
            print(out)
        elif out:
            die(out)
    elif cmd in ("gpu-register", "gpu-state") and len(args) in (2, 3):
        try:
            out = (gpu_register if cmd == "gpu-register" else gpu_state)(*args[:2], stdin_line(), *args[2:])
        except ValueError as e:
            die(str(e))
        if cmd == "gpu-register":
            print(out)
        elif out:
            die(out)
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
