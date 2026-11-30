#!/usr/bin/python3 -I
"""aibridge-fw-pinhole: list, check and edit the pinholes in /etc/default/aibridge-fw without a root shell.

Installed root-owned at /usr/local/sbin/aibridge-fw-pinhole.

  aibridge-fw-pinhole list                                   every GUEST_PINHOLES / HOST_PINHOLES entry, one per line
  aibridge-fw-pinhole check                                  the file parses (bash -n) and every entry is valid, as docker-user-fw.sh wants
  aibridge-fw-pinhole add-guest SUBNET IP PORT COMMENT...    one stack subnet -> one LAN host:port
  aibridge-fw-pinhole rm-guest  SUBNET IP PORT
  aibridge-fw-pinhole add-host  SUBNET PORT COMMENT...       one stack subnet -> one port of this host (HOST_IP must be set)
  aibridge-fw-pinhole rm-host   SUBNET PORT
      add/rm then restart docker-user-fw.service; if the firewall refuses the new file, the previous file is put back and the
      firewall restarted again. --no-apply (last argument) edits only.

The sudoers proposal (SUDO_LEAST_PRIVILEGE.md) gives `list` and `check` without a password; add/rm stay behind the operator's
password: a pinhole is a security decision (SEC-POL-13: a confirmation never comes from the agent's side).

Why a helper: /etc/default/aibridge-fw is SOURCED by bash as root, so a free edit of it is root. This writes only entries
it built itself from validated parts (addresses, a port, a comment from a small character set), atomically, keeping
the previous file as .prev.
"""
import fcntl, ipaddress, os, re, subprocess, sys, tempfile

CONF_DEFAULT = "/etc/default/aibridge-fw"
APPLY_DEFAULT = ["/usr/bin/systemctl", "restart", "docker-user-fw.service"]
LOCK_DEFAULT = "/run/lock/aibridge-fw-pinhole.lock"
GUEST_NET = ipaddress.ip_network("172.28.0.0/16")        # docker-user-fw.sh GUEST_NET
COMMENT_OK = re.compile(r"[\w .,:;()/+>-]{1,100}")        # no quotes, $, backtick, backslash, # or newline
ENTRY = re.compile(r'^\s*"([^"]*)"\s*(?:#(.*))?$')
ARRAYS = {"guest": "GUEST_PINHOLES", "host": "HOST_PINHOLES"}


class Refused(Exception):
    pass


def settings():
    """(conf, apply argv, lock path). Overrides only when NOT root (the selftest); sudo clears the environment anyway."""
    if os.geteuid() != 0:
        e = os.environ
        apply = e.get("AIBRIDGE_FW_APPLY")
        return (e.get("AIBRIDGE_FW_CONF", CONF_DEFAULT), apply.split() if apply else APPLY_DEFAULT,
                e.get("AIBRIDGE_FW_LOCK", LOCK_DEFAULT))
    return CONF_DEFAULT, APPLY_DEFAULT, LOCK_DEFAULT


def subnet(s):
    """A stack subnet inside GUEST_NET, written canonically. Pure."""
    try:
        n = ipaddress.ip_network(s, strict=True)
    except ValueError:
        raise Refused(f"{s!r}: not a network like 172.28.9.0/24 (host bits must be zero)")
    if n.version != 4 or not n.subnet_of(GUEST_NET) or n.prefixlen < 24:
        raise Refused(f"{s}: a pinhole's source must be one stack's subnet (/24 or smaller) inside {GUEST_NET}")
    return str(n)


def dest_ip(s):
    """A single private LAN address that is not a stack's. Pure."""
    try:
        ip = ipaddress.ip_address(s)
    except ValueError:
        raise Refused(f"{s!r}: not an IPv4 address")
    if ip.version != 4 or not ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        raise Refused(f"{s}: the destination must be one private LAN address (no loopback, link-local, multicast)")
    if ip in GUEST_NET:
        raise Refused(f"{s}: inside {GUEST_NET}: stacks never reach each other through a pinhole")
    return str(ip)


def port(s):
    if not re.fullmatch(r"[0-9]{1,5}", s or "") or not 1 <= int(s) <= 65535:
        raise Refused(f"{s!r}: a TCP port is 1-65535")
    return str(int(s))


def comment(words):
    c = " ".join(words).strip()
    if not COMMENT_OK.fullmatch(c):
        raise Refused("COMMENT is required: why this exception exists (letters, digits, spaces and .,:;()/+>- only, 100 at most)")
    return c


def parse_entry(text):
    """The parts of one array entry: '"<a> <b> [c]"  # why' -> ([a, b, c], why). A '# ...' inside the quotes is dropped,
    as docker-user-fw.sh does. None for a line that is not an entry. Pure."""
    m = ENTRY.match(text)
    if not m:
        return None
    inner = m.group(1).split("#", 1)
    why = (m.group(2) or (inner[1] if len(inner) > 1 else "")).strip()
    return inner[0].split(), why


def find_array(lines, name):
    """(start, end) line indexes of `NAME=(` ... `)`; a one-line `NAME=()` is expanded in place. None if absent."""
    for i, l in enumerate(lines):
        s = l.strip()
        if re.fullmatch(rf"{name}=\(\s*\)(\s*#.*)?", s):
            lines[i:i + 1] = [f"{name}=(\n", ")\n"]
            return i, i + 1
        if re.fullmatch(rf"{name}=\((\s*#.*)?", s):
            for j in range(i + 1, len(lines)):
                if lines[j].strip() == ")":
                    return i, j
            raise Refused(f"{name}=( has no closing ')' on its own line: edit the file by hand")
    return None


def entries(lines, kind):
    """[(line index, parts, why)] of one array. Pure on the list."""
    span = find_array(lines, ARRAYS[kind])
    if not span:
        return []
    out = []
    for i in range(span[0] + 1, span[1]):
        p = parse_entry(lines[i])
        if p and p[0]:
            out.append((i, p[0], p[1]))
    return out


def validate(parts, kind):
    """Problems of one existing entry, the format docker-user-fw.sh enforces plus this helper's policy. Pure."""
    want = 3 if kind == "guest" else 2
    if len(parts) != want:
        return [f"wants {want} fields"]
    errs = []
    for f, v in zip((subnet, dest_ip, port) if kind == "guest" else (subnet, port), parts):
        try:
            f(v)
        except Refused as e:
            errs.append(str(e))
    return errs


def add(lines, kind, parts, why):
    """Lines with one entry added (unchanged if the same entry is there already) and whether anything changed. Pure-ish (copies)."""
    lines = list(lines)
    for _, p, _ in entries(lines, kind):
        if p == parts:
            return lines, False
    span = find_array(lines, ARRAYS[kind])
    if not span:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines += [f"{ARRAYS[kind]}=(\n", ")\n"]
        span = (len(lines) - 2, len(lines) - 1)
    lines.insert(span[1], f'  "{" ".join(parts)}"   # {why}\n')
    return lines, True


def remove(lines, kind, parts):
    lines = list(lines)
    hits = [i for i, p, _ in entries(lines, kind) if p == parts]
    for i in reversed(hits):
        del lines[i]
    return lines, bool(hits)


def bash_ok(path):
    r = subprocess.run(["/bin/bash", "-n", path], capture_output=True, text=True)
    return r.returncode == 0, r.stderr.strip()


def write_atomic(conf, text):
    """Write next to conf with the same owner and mode, fsync, keep the old one as .prev, rename."""
    st = os.stat(conf)
    d = os.path.dirname(conf) or "."
    fd, tmp = tempfile.mkstemp(prefix=".aibridge-fw.", dir=d)
    try:
        os.fchmod(fd, st.st_mode & 0o7777)
        if os.geteuid() == 0:
            os.fchown(fd, st.st_uid, st.st_gid)
        os.write(fd, text.encode())
        os.fsync(fd)
        os.close(fd)
        ok, err = bash_ok(tmp)
        if not ok:
            raise Refused(f"the new file does not parse ({err}); nothing changed")
        prev = conf + ".prev"
        with open(conf, "rb") as a, open(prev + ".tmp", "wb") as b:
            b.write(a.read())
        os.chmod(prev + ".tmp", st.st_mode & 0o7777)
        os.replace(prev + ".tmp", prev)
        os.replace(tmp, conf)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def apply_or_restore(conf, apply, out):
    r = subprocess.run(apply, capture_output=True, text=True)
    if r.returncode == 0:
        out.write("firewall reloaded with the new pinholes\n")
        return 0
    out.write(f"the firewall refused the new file ({(r.stderr or r.stdout).strip()[-300:]}); putting the previous one back\n")
    os.replace(conf + ".prev", conf)
    r2 = subprocess.run(apply, capture_output=True, text=True)
    out.write("previous file restored and the firewall reloaded\n" if r2.returncode == 0
              else f"previous file restored but the firewall still fails: look at it NOW (systemctl status docker-user-fw)\n")
    return 1


def run(argv, out=sys.stdout):
    conf, apply, lockp = settings()
    if not argv:
        raise Refused("usage: aibridge-fw-pinhole list|check|add-guest|rm-guest|add-host|rm-host ... (see the header)")
    cmd, args = argv[0], argv[1:]
    no_apply = bool(args) and args[-1] == "--no-apply"
    if no_apply:
        args = args[:-1]
    try:
        lines = open(conf, encoding="utf-8").read().splitlines(keepends=True)
    except OSError as e:
        raise Refused(f"{conf}: {e.strerror}")
    if cmd in ("list", "check") and args:
        raise Refused(f"{cmd} takes no arguments")
    if cmd == "list":
        for kind in ("guest", "host"):
            for _, p, why in entries(lines, kind):
                out.write(f"{kind}\t{' '.join(p)}\t{why}\n")
        return 0
    if cmd == "check":
        ok, err = bash_ok(conf)
        bad = 0 if ok else 1
        if not ok:
            out.write(f"FAIL bash -n: {err}\n")
        for kind in ("guest", "host"):
            for _, p, why in entries(lines, kind):
                for e in validate(p, kind):
                    bad += 1
                    out.write(f"FAIL {kind} {' '.join(p)}: {e}\n")
        out.write("ok: the file parses and every pinhole is valid\n" if not bad else f"{bad} problem(s)\n")
        return 0 if not bad else 1
    if cmd not in ("add-guest", "rm-guest", "add-host", "rm-host"):
        raise Refused(f"unknown command {cmd!r}")
    kind = cmd.split("-")[1]
    n = 3 if kind == "guest" else 2
    if len(args) < n:
        raise Refused(f"{cmd} needs {'SUBNET IP PORT' if kind == 'guest' else 'SUBNET PORT'}" + (" COMMENT" if cmd.startswith("add") else ""))
    parts = [subnet(args[0])] + ([dest_ip(args[1]), port(args[2])] if kind == "guest" else [port(args[1])])
    if cmd.startswith("rm") and len(args) != n:
        raise Refused(f"{cmd} takes exactly {n} arguments")
    os.makedirs(os.path.dirname(lockp), exist_ok=True)
    with open(lockp, "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        lines = open(conf, encoding="utf-8").read().splitlines(keepends=True)   # again, under the lock
        if cmd.startswith("add"):
            new, changed = add(lines, kind, parts, comment(args[n:]))
        else:
            new, changed = remove(lines, kind, parts)
        if not changed:
            out.write(("already there: " if cmd.startswith("add") else "not there: ") + " ".join(parts) + "; nothing changed\n")
            return 0
        write_atomic(conf, "".join(new))
        out.write(("added: " if cmd.startswith("add") else "removed: ") + " ".join(parts) + f" (previous file: {conf}.prev)\n")
        if no_apply:
            out.write("not applied (--no-apply): restart docker-user-fw.service to use it\n")
            return 0
        return apply_or_restore(conf, apply, out)


def main(argv):
    try:
        return run(argv)
    except Refused as e:
        sys.stderr.write(f"aibridge-fw-pinhole: {e}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
