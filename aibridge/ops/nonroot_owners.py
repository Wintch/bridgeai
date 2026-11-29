#!/usr/bin/env python3
"""Owners of a stack's writable folders, for ops/stack_nonroot.sh (S7). Runs as root inside a throwaway container with the folders mounted
at /m/0, /m/1, ... (the files there are root's and the host account has no sudo); never follows a link.

  nonroot_owners.py record M0 [M1 ...]          prints "index<TAB>uid:gid<TAB>relative path" per entry, NUL-separated (the undo list)
  nonroot_owners.py give UID:GID M0 [M1 ...]    gives every entry to UID:GID
  nonroot_owners.py restore LIST M0 [M1 ...]    puts back the owners in LIST; an entry made after it (by the agent) goes to 0:0, as if the
                                                agent had still been root
Prints a count per folder on stderr. Exit 1 when an entry could not be changed (e.g. an NFS export with root_squash)."""
import os
import sys


def walk(top):
    """top itself, then everything under it, as relative paths; links are listed, never followed."""
    yield ""
    for d, dirs, files in os.walk(top, followlinks=False):
        rel = os.path.relpath(d, top)
        for n in dirs + files:
            yield n if rel == "." else os.path.join(rel, n)


def record(mounts, out):
    for i, m in enumerate(mounts):
        n = 0
        for rel in walk(m):
            st = os.lstat(os.path.join(m, rel))
            out.write(f"{i}\t{st.st_uid}:{st.st_gid}\t{rel}\0".encode("utf-8", "surrogateescape"))
            n += 1
        print(f"recorded {n} entries of {m}", file=sys.stderr)


def parse(data):
    """{index: {rel: (uid, gid)}} from a record."""
    got = {}
    for item in data.split(b"\0"):
        if not item:
            continue
        i, owner, rel = item.decode("utf-8", "surrogateescape").split("\t", 2)
        u, g = owner.split(":")
        got.setdefault(int(i), {})[rel] = (int(u), int(g))
    return got


def plan_restore(listed, mounts):
    """[(path, uid, gid)]: the recorded owner of each entry that is still there, 0:0 for one made after the record."""
    out = []
    for i, m in enumerate(mounts):
        known = listed.get(i, {})
        for rel in walk(m):
            u, g = known.get(rel, (0, 0))
            out.append((os.path.join(m, rel), u, g))
    return out


def apply(changes):
    bad = 0
    for path, u, g in changes:
        try:
            os.lchown(path, u, g)
        except OSError:
            bad += 1
    return bad


def main(argv):
    if len(argv) < 2 or argv[0] not in ("record", "give", "restore"):
        sys.exit(__doc__)
    cmd = argv[0]
    if cmd == "record":
        record(argv[1:], sys.stdout.buffer)
        return 0
    if cmd == "give":
        u, g = (int(x) for x in argv[1].split(":"))
        mounts = argv[2:]
        changes = [(os.path.join(m, rel), u, g) for m in mounts for rel in walk(m)]
    else:
        listed = parse(open(argv[1], "rb").read())
        mounts = argv[2:]
        changes = plan_restore(listed, mounts)
    bad = apply(changes)
    print(f"{cmd}: {len(changes) - bad} changed, {bad} could not be changed", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
