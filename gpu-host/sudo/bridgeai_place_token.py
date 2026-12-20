#!/usr/bin/python3 -I
"""bridgeai-place-token NAME: print one desktop place's gate token (PLACES_ROOT/NAME/.gate.token), for the operator's
post-deploy check (ops/after_batch.py --place NAME opens and closes the place through the gate with it).

Installed root-owned at /usr/local/sbin/bridgeai-place-token. Replaces `sudo cat "$DIR/$P/.gate.token"`: a sudoers argument
wildcard would also match `cat /srv/x/.gate.token /etc/shadow`, and a place's own folder may hold files of the person who
uses it. Here NAME must be a place name (place.py NAME_OK), every path component is opened without following a link,
and the token file must be root's, regular, with one link and no group/other bits.
"""
import os, re, stat, sys

NAME_OK = re.compile(r"[a-z][a-z0-9]{1,11}")                 # place.py NAME_OK
CONF = "/etc/default/bridgeai-places"
ROOT_DEFAULT = "/srv/bridgeai/places"


class Refused(Exception):
    pass


def places_root(conf_text):
    """PLACES_ROOT from the root-owned settings file (a plain absolute path), else the default. Pure."""
    for line in (conf_text or "").splitlines():
        m = re.fullmatch(r"\s*PLACES_ROOT=([\"']?)(/[A-Za-z0-9_./-]+)\1\s*(#.*)?", line)
        if m and "/../" not in m.group(2) + "/" and "/./" not in m.group(2) + "/":
            return m.group(2).rstrip("/") or "/"
    return ROOT_DEFAULT


def settings():
    """(places root, required owner uid). Overrides only when NOT root (the selftest)."""
    if os.geteuid() != 0 and os.environ.get("PLACE_TOKEN_ROOT"):
        return os.environ["PLACE_TOKEN_ROOT"], os.geteuid()
    try:
        text = open(CONF, encoding="utf-8").read()
    except OSError:
        text = ""
    return places_root(text), 0


def read_token(root, name, owner):
    if not isinstance(name, str) or not NAME_OK.fullmatch(name):
        raise Refused("NAME must be a place name: a-z then a-z/0-9, 2-12 characters")
    parts = [p for p in root.split("/") if p] + [name, ".gate.token"]
    dflags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open("/", dflags)
    try:
        for i, p in enumerate(parts):
            last = i == len(parts) - 1
            try:
                nfd = os.open(p, (os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK) if last else dflags, dir_fd=fd)
            except OSError as e:
                where = "/" + "/".join(parts[:i + 1])
                raise Refused(f"{where}: " + ("a link or not a folder; links are never followed" if e.errno in (20, 40)
                                              else "does not exist" if e.errno == 2 else e.strerror))
            os.close(fd)
            fd = nfd
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != owner or st.st_mode & 0o077:
            raise Refused(f"{name}/.gate.token: must be a regular file of root, one link, mode 0600 (place.py writes it so)")
        data = os.read(fd, 4096).decode("ascii", "replace").strip()
    finally:
        os.close(fd)
    if not re.fullmatch(r"[A-Za-z0-9_\-]{16,256}", data):
        raise Refused(f"{name}/.gate.token: unexpected content (not printed)")
    return data


def main(argv):
    if len(argv) != 1:
        sys.stderr.write("usage: bridgeai-place-token NAME\n")
        return 2
    try:
        root, owner = settings()
        sys.stdout.write(read_token(root, argv[0], owner) + "\n")
        return 0
    except Refused as e:
        sys.stderr.write(f"bridgeai-place-token: {e}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
