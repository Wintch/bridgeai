#!/usr/bin/env python3
"""Owners of a stack's writable folders, for ops/stack_nonroot.sh. Runs as root inside a throwaway container with the folders mounted
at /m/0, /m/1, ... (the files there are root's and the host account has no sudo); never follows a link. A mount may be a single file (user50's
key files): then that file is its only entry.

  nonroot_owners.py record M0 [M1 ...]          prints "index<TAB>uid:gid:mode<TAB>relative path" per entry (mode in octal), NUL-separated (the undo list)
  nonroot_owners.py give UID:GID M0 [M1 ...]    gives every entry to UID:GID
  nonroot_owners.py give-shared UID:GID SGID IDX M0 [M1 ...]
                                                the same, but the folders whose index is in IDX (comma list) are shared with the host's
                                                writers: owner UID, group SGID, folders setgid with group rwx, files with group rw (the
                                                host account and the always-on VM's workers write there too). A .ssh folder
                                                and everything under it is never shared: no group or other bits (ssh refuses a
                                                private key that has them)
  nonroot_owners.py restore LIST M0 [M1 ...]    puts back the owners in LIST; an entry made after it (by the agent) goes to 0:0, as if the
                                                agent had still been root
Prints a count per folder on stderr. Exit 1 when an entry could not be changed (e.g. an NFS export with root_squash) or could not be
read (PermissionError and the like). An entry that vanishes while walking (a running agent deletes temp files between the listing and the
stat) is skipped and counted on stderr; it is not an error."""
import os
import stat
import sys

VANISHED = (FileNotFoundError, NotADirectoryError)   # gone between listing and stat/lstat/readdir/readlink/lchown: skipped, counted
STATS = {"vanished": 0, "unreadable": 0}


def gone(e):
    """True when e says the entry vanished (counted as skipped); anything else is counted as a read problem the run must report."""
    if isinstance(e, VANISHED):
        STATS["vanished"] += 1
        return True
    STATS["unreadable"] += 1
    return False


def walk(top):
    """top itself, then everything under it, as relative paths; links are listed, never followed. A folder that vanishes or cannot be
    read is counted in STATS (the walk goes on)."""
    yield ""
    for d, dirs, files in os.walk(top, followlinks=False, onerror=gone):
        rel = os.path.relpath(d, top)
        for n in dirs + files:
            yield n if rel == "." else os.path.join(rel, n)


def at(m, rel):
    """The entry `rel` of mount m: m itself for "" (a mount may be a single file, where m + "/" would not exist)."""
    return os.path.join(m, rel) if rel else m


def record(mounts, out):
    for i, m in enumerate(mounts):
        n = 0
        for rel in walk(m):
            try:
                st = os.lstat(at(m, rel))
            except OSError as e:
                gone(e)
                continue
            out.write(f"{i}\t{st.st_uid}:{st.st_gid}:{st.st_mode & 0o7777:o}\t{rel}\0".encode("utf-8", "surrogateescape"))
            n += 1
        print(f"recorded {n} entries of {m}", file=sys.stderr)


def parse(data):
    """{index: {rel: (uid, gid, mode or None)}} from a record (older records have no mode)."""
    got = {}
    for item in data.split(b"\0"):
        if not item:
            continue
        i, owner, rel = item.decode("utf-8", "surrogateescape").split("\t", 2)
        parts = owner.split(":")
        mode = int(parts[2], 8) if len(parts) > 2 else None
        got.setdefault(int(i), {})[rel] = (int(parts[0]), int(parts[1]), mode)
    return got


def plan_restore(listed, mounts):
    """[(path, uid, gid, mode or None)]: the recorded owner (and mode) of each entry that is still there, 0:0 for one made after."""
    out = []
    for i, m in enumerate(mounts):
        known = listed.get(i, {})
        for rel in walk(m):
            u, g, mode = known.get(rel, (0, 0, None))
            out.append((at(m, rel), u, g, mode))
    return out


def apply(changes):
    """(path, uid, gid[, mode]): the owner always; the mode when given, never on a link (chmod would follow it)."""
    bad = 0
    for path, u, g, *rest in changes:
        try:
            os.lchown(path, u, g)
            mode = rest[0] if rest else None
            if mode is not None and not os.path.islink(path):
                os.chmod(path, mode)
        except OSError as e:
            if not gone(e):
                bad += 1
    return bad


def secret(rel):
    """True for a .ssh folder and everything under it, at any depth."""
    return ".ssh" in rel.split(os.sep)


def shared_mode(path, private=False):
    """Group gets what the owner has for sharing: folders setgid + group rwx (new entries inherit the group), files group rw.
    A private entry (secret()) instead loses every group and other bit, also one an earlier run gave it."""
    try:
        st = os.lstat(path)
    except OSError as e:
        gone(e)
        return None   # vanished or unreadable: counted; the owner change that follows says the same
    if stat.S_ISLNK(st.st_mode):
        return None
    if private:
        return st.st_mode & 0o7700
    if stat.S_ISDIR(st.st_mode):
        return (st.st_mode & 0o7777) | 0o2070
    return (st.st_mode & 0o7777) | 0o060


def finish(cmd, bad):
    """Says what was skipped or unreadable; the exit code: 1 when something could not be changed or read, vanished entries alone are fine."""
    if STATS["vanished"]:
        print(f"{cmd}: {STATS['vanished']} entries vanished while walking, skipped", file=sys.stderr)
    if STATS["unreadable"]:
        print(f"{cmd}: {STATS['unreadable']} entries could not be read", file=sys.stderr)
    return 1 if bad or STATS["unreadable"] else 0


def main(argv):
    if len(argv) < 2 or argv[0] not in ("record", "give", "give-shared", "restore"):
        sys.exit(__doc__)
    cmd = argv[0]
    if cmd == "record":
        record(argv[1:], sys.stdout.buffer)
        return finish("record", 0)
    if cmd == "give":
        u, g = (int(x) for x in argv[1].split(":"))
        mounts = argv[2:]
        changes = [(at(m, rel), u, g) for m in mounts for rel in walk(m)]
    elif cmd == "give-shared":
        u, g = (int(x) for x in argv[1].split(":"))
        sg, shared = int(argv[2]), {int(x) for x in argv[3].split(",") if x != ""}
        mounts = argv[4:]
        changes = []
        for i, m in enumerate(mounts):
            for rel in walk(m):
                path = at(m, rel)
                changes.append((path, u, sg, shared_mode(path, secret(rel))) if i in shared else (path, u, g))
    else:
        listed = parse(open(argv[1], "rb").read())
        mounts = argv[2:]
        changes = plan_restore(listed, mounts)
    bad = apply(changes)
    print(f"{cmd}: {len(changes) - bad} changed, {bad} could not be changed", file=sys.stderr)
    return finish(cmd, bad)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
