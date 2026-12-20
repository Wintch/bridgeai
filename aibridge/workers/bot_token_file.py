#!/usr/bin/env python3
"""Make, check or remove a stack's bot token file on the always-on machine (WORKERS.md section 12: the send-only route).

The agenda runner sends a person's reminders through their bot without waking the Docker host. With `bot_token_file` in workers.json
it takes the bot's token and allowed users from this file only: no read of the stack's persist, no container. This tool copies the
two values from the stack's own .env into that file, on the same machine, so the token never travels and is never printed.

Run as root by the operator, the script on stdin (nothing to install, nothing left behind):
  ssh ADMIN@ALWAYS_ON 'sudo python3 -I - create --env PERSIST/.env --to /etc/aibridge-workers/bots/STACK.env --owner aibridge' \\
      < aibridge/workers/bot_token_file.py
  ... check  --env PERSIST/.env --to FILE        same | differs (token, users): after a token or allowed-users change
  ... remove --to FILE                           the runner then refuses reminders for that stack (no_bot)

Output: the file name, its owner and mode, the first 12 hex of the token's sha256 and the number of allowed users. Never the token or
a chat id. The folder of the file must be root's and writable only by root (created 0750 root:<owner's group> when missing), so the
worker user can read its file but cannot swap it for a link. Only TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_USERS are copied.
Standard library only. Exit: 0 ok or same, 1 differs or nothing to remove, 2 a refusal (the reason on stderr).
"""
import argparse
import hashlib
import os
import pwd
import re
import stat
import sys

TOKEN_RE = re.compile(r"^[0-9]{3,20}:[A-Za-z0-9_-]{20,128}$")   # worker.py BOT_TOKEN_RE
USERS_RE = re.compile(r"^-?[0-9]{1,20}$")
ENV_MAX = 1 << 20
FILE_MAX = 4096                                                  # worker.py BOT_FILE_MAX


class Refused(Exception):
    pass


def h12(text):
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def read_small(path, cap, one_link=False):
    """A regular file, not followed through a link (the stack's persist is the agent's to write). one_link: also refuse a file with
    other hard links (a .env hard-linked to another stack's would copy that stack's bot)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        raise Refused(f"{path}: missing")
    except OSError as e:
        raise Refused(f"{path}: cannot open ({e.strerror}; a link is refused)")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Refused(f"{path}: not a regular file")
        if st.st_size > cap:
            raise Refused(f"{path}: larger than {cap} bytes")
        if one_link and st.st_nlink != 1:
            raise Refused(f"{path}: has {st.st_nlink} hard links (one expected)")
        return os.read(fd, cap + 1).decode("utf-8", "replace"), st
    finally:
        os.close(fd)


def bot_values(text, where):
    """(token, allowed users as one comma list) from env-style text, checked; nothing else is kept."""
    env = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    tok = env.get("TELEGRAM_BOT_TOKEN", "")
    if not TOKEN_RE.match(tok):
        raise Refused(f"{where}: no TELEGRAM_BOT_TOKEN of a bot token's shape (a web-only stack has none: it needs no file)")
    users = [u.strip() for u in env.get("TELEGRAM_ALLOWED_USERS", "").split(",") if USERS_RE.match(u.strip())]
    if not users:
        raise Refused(f"{where}: no numeric TELEGRAM_ALLOWED_USERS")
    return tok, ",".join(users)


def target(path):
    p = os.path.normpath(path)
    if not p.startswith("/") or p != path.rstrip("/") or not re.match(r"^[A-Za-z0-9._/-]{1,300}$", p):
        raise Refused(f"--to: an absolute plain path (letters, digits, . _ - /), got {path[:80]!r}")
    return p


def safe_dir(d, owner_gid, create):
    """The file's folder: root's (or this user's when not run as root, for tests), writable by nobody else."""
    me = os.geteuid()
    if not os.path.isdir(d) and create:
        parent = os.path.dirname(d)
        if not os.path.isdir(parent):
            os.makedirs(parent, mode=0o755)
        os.mkdir(d, 0o750)
        os.chown(d, me, owner_gid if me == 0 else -1)
        os.chmod(d, 0o750)
    st = os.lstat(d)
    if not stat.S_ISDIR(st.st_mode):
        raise Refused(f"{d}: not a folder (a link is refused)")
    if st.st_uid != me or st.st_mode & 0o022:
        raise Refused(f"{d}: must be owned by {'root' if me == 0 else 'this user'} and writable by nobody else")


def create(env, to, owner):
    try:
        pw = pwd.getpwnam(owner)
    except KeyError:
        raise Refused(f"--owner {owner}: no such user")
    if os.geteuid() != 0 and pw.pw_uid != os.geteuid():
        raise Refused("run as root (or, for a test, with --owner = this user)")
    tok, users = bot_values(read_small(env, ENV_MAX, one_link=True)[0], env)
    to = target(to)
    d = os.path.dirname(to)
    safe_dir(d, pw.pw_gid, create=True)
    if os.path.lexists(to):
        bot_values(read_small(to, FILE_MAX)[0], f"{to} exists and is not a bot token file; refused to replace it")
    tmp = os.path.join(d, f".{os.path.basename(to)}.tmp-{os.getpid()}")
    old = os.umask(0o077)
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.fchmod(fd, 0o600)
            if os.geteuid() == 0:
                os.fchown(fd, pw.pw_uid, pw.pw_gid)
            os.write(fd, f"TELEGRAM_BOT_TOKEN={tok}\nTELEGRAM_ALLOWED_USERS={users}\n".encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, to)
        dfd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        os.umask(old)
        if os.path.lexists(tmp):
            os.unlink(tmp)
    text, st = read_small(to, FILE_MAX)                    # read back: the hash proves the copy
    tok2, users2 = bot_values(text, to)
    if (tok2, users2) != (tok, users) or st.st_uid != pw.pw_uid or stat.S_IMODE(st.st_mode) != 0o600:
        raise Refused(f"{to}: the read-back does not match (removed nothing; check by hand)")
    print(f"created {to} owner={owner} mode=600 token_sha256={h12(tok2)} (the .env's: {h12(tok)}) users={len(users2.split(','))}")
    return 0


def check(env, to):
    tok, users = bot_values(read_small(env, ENV_MAX, one_link=True)[0], env)
    to = target(to)
    text, st = read_small(to, FILE_MAX)
    tok2, users2 = bot_values(text, to)
    diff = [n for n, a, b in (("token", tok, tok2), ("users", users, users2)) if a != b]
    mode = stat.S_IMODE(st.st_mode)
    try:
        who = pwd.getpwuid(st.st_uid).pw_name
    except KeyError:
        who = str(st.st_uid)
    print(f"{'differs (' + ', '.join(diff) + ')' if diff else 'same'}: {to} owner={who} mode={mode:o} "
          f"token_sha256 file={h12(tok2)} env={h12(tok)} users file={len(users2.split(','))} env={len(users.split(','))}")
    if mode & 0o077:
        print(f"WARNING: mode {mode:o}: the runner refuses a file with group or other bits")
    return 1 if diff else 0


def remove(to):
    to = target(to)
    if not os.path.lexists(to):
        print(f"nothing to remove: {to}")
        return 1
    bot_values(read_small(to, FILE_MAX)[0], f"{to} is not a bot token file; refused to remove it")   # root: never any other file
    os.unlink(to)
    print(f"removed {to} (the runner says no_bot for that stack at its next check)")
    return 0


def main(argv):
    ap = argparse.ArgumentParser(description="A stack's bot token file for the agenda runner's send-only route (WORKERS.md 12).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create"); c.add_argument("--env", required=True); c.add_argument("--to", required=True)
    c.add_argument("--owner", required=True, help="the user the workers run as")
    k = sub.add_parser("check"); k.add_argument("--env", required=True); k.add_argument("--to", required=True)
    r = sub.add_parser("remove"); r.add_argument("--to", required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "create":
            return create(a.env, a.to, a.owner)
        if a.cmd == "check":
            return check(a.env, a.to)
        return remove(a.to)
    except Refused as e:
        print(f"bot_token_file: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
