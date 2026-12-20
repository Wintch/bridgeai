#!/usr/bin/env python3
"""Host side of a worker pull: copy the files a job reads out of a person's workdir into a folder of the worker's own on the Docker
host, which rsync then pulls (worker.py; WORKERS.md "Links in a person's folder"). Fed on stdin to `python3 -` over ssh, with
safefs.py in front of it.

  python3 - WORKDIR STAGING [--skip=PATTERN]... -- [ITEM]...

ITEM is a path below WORKDIR: a file, or with a trailing "/" a folder taken whole. STAGING is removed first, and only that happens with
no ITEM. rsync could not do this: its sending side follows a link anywhere in the path it is given, and a folder swapped for a link
while it walks. Here every folder is opened with O_NOFOLLOW from the one before it, so nothing outside WORKDIR is ever read:
  - an ITEM that is a link, or lies behind one, is refused and reported;
  - a link inside a folder ITEM is copied as a link (as rsync -a did), never followed;
  - special files are left out; a file or folder this user cannot read (or a folder whose entries it cannot look at) becomes one with
    no permission bits, so rsync fails on it only if it needs it, as it did on the original;
  - a name too long for the staging path is left out;
  - a workdir, or an ITEM's own folder, that this user cannot enter fails the whole call (exit 1).
PATTERN: "/a/b/" leaves out that folder of an ITEM, anything else is matched against names.
Prints ONE JSON line: {"refused": [ITEM, ...], "files": N}. Exit 0; 3 when the copy would take too much of this disk. Standard library.
"""
import errno
import fnmatch
import json
import os
import shutil
import stat
import sys

try:
    import safefs          # in front of this source when it runs from stdin (safefs.bundle), else the file beside it
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))
    import safefs

MARK = "/.collect/"        # STAGING must hold this: what is removed is only ever a folder of this script's
MAX_BYTES = 8 << 30        # and never more than a quarter of the free space
MAX_DEPTH = 100


class TooBig(Exception):
    pass


def remove(staging):
    for d, dirs, _ in os.walk(staging):
        for name in dirs:
            p = os.path.join(d, name)
            if not os.path.islink(p):
                os.chmod(p, 0o700)         # a placeholder of an unreadable folder
    shutil.rmtree(staging, ignore_errors=True)


def placeholder(dest, st):
    with open(dest, "xb") as f:
        f.truncate(st.st_size)
    os.utime(dest, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.chmod(dest, 0)


def folder_placeholder(dest, st):
    """placeholder() of a folder that may already be there, partly copied."""
    try:
        os.mkdir(dest, 0o700)
    except FileExistsError:
        pass
    os.utime(dest, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.chmod(dest, 0)


class Collector:
    def __init__(self, budget, skip):
        self.budget, self.files, self.taken = budget, 0, []
        self.dirs = {p.strip("/") for p in skip if p.startswith("/")}
        self.names = [p for p in skip if not p.startswith("/")]

    def file(self, src, dest, st):
        """The regular file `src` (in a held folder), at most the size it had: a file that keeps growing cannot keep us."""
        try:
            fd = safefs.open_file(src, os.O_RDONLY)
        except PermissionError:
            placeholder(dest, st)
            return
        with os.fdopen(fd, "rb") as fi:
            st = os.fstat(fi.fileno())
            self.budget -= st.st_size
            if self.budget < 0:
                raise TooBig()
            with open(dest, "xb") as fo:
                left = st.st_size
                while left > 0:
                    block = fi.read(min(left, 1 << 20))
                    if not block:
                        break
                    fo.write(block)
                    left -= len(block)
                os.fchmod(fo.fileno(), stat.S_IMODE(st.st_mode) & 0o777)
        os.utime(dest, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.files += 1

    def tree(self, src, dest, rel="", depth=0):
        """src: a held folder's /proc/self/fd path."""
        os.mkdir(dest, 0o700)
        for name in os.listdir(src):
            path, out, below = src + "/" + name, os.path.join(dest, name), (rel + "/" + name).lstrip("/")
            if any(fnmatch.fnmatchcase(name, p) for p in self.names):
                continue
            try:
                # PermissionError here: this folder can be listed but not entered. It goes up: the whole folder is unreadable
                st = os.lstat(path)
                if stat.S_ISLNK(st.st_mode):
                    os.symlink(os.readlink(path), out)
                elif stat.S_ISDIR(st.st_mode):
                    if below in self.dirs or depth >= MAX_DEPTH:
                        continue
                    try:
                        with safefs.folder(src, name) as sub:
                            self.tree(sub, out, below, depth + 1)
                    except PermissionError:
                        folder_placeholder(out, st)
                elif stat.S_ISREG(st.st_mode):
                    self.file(path, out, st)
            except (FileNotFoundError, safefs.Refused):
                continue                    # gone, or swapped while we looked: as a file that vanished under rsync
            except OSError as e:
                if e.errno != errno.ENAMETOOLONG:
                    raise                   # a full disk must never pass for a complete copy
        st = os.stat(src)
        os.utime(dest, ns=(st.st_atime_ns, st.st_mtime_ns))

    def item(self, workdir, staging, item):
        """-> False when the item is refused (a link). A missing one is left out: rsync then says so, as before."""
        rel = item.rstrip("/")
        out = os.path.join(staging, *safefs._parts(rel))
        try:
            with safefs.held(workdir, rel) as src:
                st = os.lstat(src)
                if stat.S_ISLNK(st.st_mode):
                    return False
                if os.path.lexists(out):
                    # already taken as part of a folder item: this one only asks whether it is a link (now or when it was copied)
                    return not os.path.islink(out)
                os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)
                if item.endswith("/") and stat.S_ISDIR(st.st_mode):
                    self.taken.append(item)
                    try:
                        with safefs.folder(workdir, rel) as sub:
                            self.tree(sub, out)
                    except PermissionError:
                        folder_placeholder(out, st)
                elif not item.endswith("/") and stat.S_ISREG(st.st_mode):
                    self.file(src, out, st)
        except FileNotFoundError:
            pass
        except safefs.Refused:
            return False
        except PermissionError:
            if not any(item.startswith(t) for t in self.taken):
                raise                        # not "missing": the pull fails as a pull
        return True


def main(argv):
    workdir, staging = argv[0], os.path.abspath(argv[1])
    rest = argv[2:]
    cut = rest.index("--")
    skip, items = [a[len("--skip="):] for a in rest[:cut] if a.startswith("--skip=")], rest[cut + 1:]
    if MARK not in staging:
        print("collect: not a staging folder", file=sys.stderr)
        return 2
    remove(staging)
    refused, files = [], 0
    if items:
        os.umask(0o077)
        os.makedirs(staging, mode=0o700, exist_ok=True)
        c = Collector(min(MAX_BYTES, shutil.disk_usage(staging).free // 4), skip)
        try:
            refused = [i for i in items if not c.item(workdir, staging, i)]
        except TooBig:
            remove(staging)
            print("collect: too much to copy", file=sys.stderr)
            return 3
        files = c.files
    print(json.dumps({"refused": refused, "files": files}))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
