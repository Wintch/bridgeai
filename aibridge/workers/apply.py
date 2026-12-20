#!/usr/bin/env python3
"""Host side of a worker push: put what an always-on worker produced into a person's workdir on the Docker host, by the ownership
rules of WORKERS.md, and nothing else.

The worker (worker.py) never writes into a stack's workdir directly. It copies its outputs with rsync into an inbox it owns on the
Docker host (aibridge/worker-inbox/<stack>/<type>/, the aibridge user's), then runs THIS file there, fed on stdin to `python3 -`:
by default inside a one-shot container of the stack's own image as root (the workdir's files belong to the stack's root, the way
ops/project_sync.py installs node_modules), or with the host's python3 as the aibridge user ("apply": "direct" in workers.json).

  python3 - --type subs     --inbox DIR --workdir DIR [--subs-dir descargas]
  python3 - --type jobnight --inbox DIR --workdir DIR [--jobfinder-dir jobfinder]
  python3 - --type revista  --inbox DIR --workdir DIR

What it does with the inbox (an applied file leaves the inbox; one that failed stays and is tried again by the next push):
  subs     srt/<channel>/<file>.srt  -> <workdir>/<subs-dir>/<channel>/   only when that name does NOT exist there (never replaced)
           state/<path>              -> <workdir>/<subs-dir>/<path>       the scan state (.nocaps.tsv, .ids.cache, ...): replaced only
                                                                          when the host's copy is not newer than the worker's
           notices/<name>.txt        -> <workdir>/.worker-notices/        what the cron used to send to Telegram; never replaced
  jobnight pending-<ts>.json         -> merged into <workdir>/<jobfinder-dir>/data/.jobpush-pending.json under the same lock
                                        jobpush.py takes (data/.jobpush-pending.lock), with jobpush.py's own merge rules (merge_pending)
           signals-<ts>.jsonl        -> appended to <workdir>/.early-signals.jsonl (known keys only, O_APPEND)
  revista  revista/<YYYY-MM-DD>.md   -> <workdir>/revista/<date>.md, or <date>-2.md, -3, ... when that name exists (never replaced)
Nothing is ever deleted in the workdir, and nothing is written through a symlink or outside the workdir: the workdir itself may be
reached through the operator's links, everything below it is walked with directory descriptors and never followed (safefs.py, in front
of this source when it runs from stdin), and every temp file is new, with a random name. A link on the way, inside the workdir or not,
is an error for that file: it stays in the inbox.
Who owns what it creates: in a folder of an unprivileged space (the person's agent runs unprivileged: the folder is AGENT_UID's, setgid, with a
shared group; ops/stack_nonroot.sh) a new file is 0660 and a new folder 2770, given to the agent (AGENT_UID:<the folder's group>) when
this runs as root, so the agent can edit it and the space's group shares it, as if the agent had written it with its umask 007.
Anywhere else, as before: 0644 files, 0755 folders, owned by whoever runs this (the stack's root in the one-shot container).
It prints one JSON line of counts: {"applied", "kept_host", "merged", "appended", "errors"}. Exit 0, or 1 when something failed.
Standard library only (the host's python3 and the image's).
"""
import argparse
import fcntl
import json
import os
import re
import shutil
import stat
import sys

try:
    import safefs          # in front of this source when it runs from stdin (safefs.bundle), else the file beside it
except ImportError:
    sys.path.append(os.path.dirname(os.path.abspath(__file__)))
    import safefs

PENDING_ROWS_MAX = 200   # as jobpush.py
SIGNAL_KEYS = {"ts", "cat", "n", "k", "v", "src"}
AGENT_UID = 10001   # Dockerfile.hermes-agent AGENT_UID (worker_s7_selftest.py keeps them equal)


def merge_pending(old, new):
    """Two night summaries into one, the way jobpush.pending_add() merges one run into the file: counters add up, an offer seen again
    keeps its latest verdict and goes last, the latest closing-soon list wins, expired items are added once. old = what waits on the
    host (not delivered yet), new = what the worker found since its last push."""
    if not isinstance(old, dict) or not old:
        return dict(new)
    if not isinstance(new, dict) or not new:
        return dict(old)
    p = dict(old)
    sinces = [x for x in (old.get("since"), new.get("since")) if isinstance(x, (int, float))]
    if sinces:
        p["since"] = min(sinces)
    p["last"] = max(old.get("last") or 0, new.get("last") or 0)
    for k in ("runs", "failed", "checked", "new"):
        p[k] = int(old.get(k) or 0) + int(new.get(k) or 0)
    merged = {}
    for r in list(old.get("rows") or []) + list(new.get("rows") or []):
        if isinstance(r, list) and len(r) == 3 and isinstance(r[0], dict) and r[0].get("url"):
            merged.pop(r[0]["url"], None)
            merged[r[0]["url"]] = r
    p["rows"] = list(merged.values())[-PENDING_ROWS_MAX:]
    if "closing" in new:
        p["closing"] = new["closing"]
    keys = {e.get("key") for e in old.get("expired") or [] if isinstance(e, dict)}
    p["expired"] = list(old.get("expired") or []) + [e for e in new.get("expired") or [] if isinstance(e, dict) and e.get("key") not in keys]
    return p


class Applier:
    def __init__(self, workdir):
        self.wd = os.path.realpath(workdir)
        self.counts = {"applied": 0, "kept_host": 0, "merged": 0, "appended": 0, "errors": 0}

    def held(self, path, create=None):
        """`path` (built from self.wd) with every folder below the workdir held open and none of them a link (safefs.held)."""
        return safefs.held(self.wd, os.path.relpath(path, self.wd), create)

    @staticmethod
    def shared(folder):
        """The folder's stat when it belongs to an unprivileged space (AGENT_UID's, setgid, a group that is not root), else None. A folder this
        (non-root) process made in such a space counts too: `apply: direct` as the worker's user cannot give it to the agent, and what
        goes below it must still be the group's."""
        try:
            st = os.stat(folder)
        except OSError:
            return None
        mine = st.st_uid == os.geteuid() != 0
        return st if (st.st_uid == AGENT_UID or mine) and st.st_mode & stat.S_ISGID and st.st_gid != 0 else None

    def settle(self, path, folder, is_dir=False):
        """A new entry of `folder` the way that folder wants it (the docstring at the top): never through a link (`path` is in a held
        folder, the entry itself is opened without following it). The mode is set only when it is not already right: a chmod by root
        without CAP_FSETID (the one-shot container has CHOWN, DAC_OVERRIDE, FOWNER only) clears the setgid bit of an entry whose group
        root is not in, so such a folder made by makedirs (2770 from mkdir itself) is never chmodded after its chown (it lost setgid,
        and what was written below it became root's 0644)."""
        fd = os.open(path, os.O_PATH | os.O_NOFOLLOW)
        try:
            if stat.S_ISLNK(os.fstat(fd).st_mode):
                raise OSError("symlink")
            st = self.shared(folder)
            if st and os.geteuid() == 0:
                os.lchown(path, AGENT_UID, st.st_gid)
            want = (0o2770 if is_dir else 0o660) if st else (0o755 if is_dir else 0o644)
            if stat.S_IMODE(os.fstat(fd).st_mode) != want:
                os.chmod(f"/proc/self/fd/{fd}", want)     # that very entry, whatever its name points at by now
        finally:
            os.close(fd)

    def makedirs(self, d):
        """Create d below the workdir, one component at a time, refusing any symlink on the way. In an unprivileged folder a new folder is made 0770
        under umask 007 and inherits setgid from its parent, so it is 2770 with no chmod (settle)."""
        rel = os.path.relpath(d, self.wd)
        if rel.startswith(".."):
            raise OSError("outside the workdir")
        parts = [] if rel == "." else rel.split(os.sep)
        for i in range(len(parts)):
            with safefs.held(self.wd, "/".join(parts[:i + 1])) as cur:
                if os.path.islink(cur):
                    raise OSError("symlink on the way")
                if not os.path.isdir(cur):
                    shared = self.shared(os.path.dirname(cur))
                    old = os.umask(0o007 if shared else 0o077)
                    try:
                        os.mkdir(cur, 0o770 if shared else 0o700)
                    finally:
                        os.umask(old)
                    self.settle(cur, os.path.dirname(cur), is_dir=True)

    @staticmethod
    def source(src):
        """An inbox file, opened for reading: a regular file only."""
        return os.fdopen(safefs.open_file(src, os.O_RDONLY), "rb")

    def _write_tmp(self, src, dest):
        """src copied to a new file beside dest (a held path): a random name, O_EXCL, never one somebody could have put there."""
        tmp = os.path.join(os.path.dirname(dest), f".{os.path.basename(dest)[:150]}.{os.urandom(8).hex()}.worker-tmp")
        with self.source(src) as fi:
            st = os.fstat(fi.fileno())
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as fo:
                shutil.copyfileobj(fi, fo)
                fo.flush()
                os.utime(fo.fileno(), (st.st_atime, st.st_mtime))
        self.settle(tmp, os.path.dirname(dest))
        return tmp

    def copy_new(self, src, dest):
        """Only when nothing has that name yet: a file the person or their bot made is never replaced. True = done with src."""
        self.makedirs(os.path.dirname(dest))
        with self.held(dest) as at:
            if os.path.islink(at):
                raise OSError("unsafe destination")
            if os.path.lexists(at):
                self.counts["kept_host"] += 1
                return True
            tmp = self._write_tmp(src, at)
            try:
                os.link(tmp, at, follow_symlinks=False)    # fails if the name appeared meanwhile: the host's file wins
                self.counts["applied"] += 1
            except FileExistsError:
                self.counts["kept_host"] += 1
            finally:
                os.unlink(tmp)
        return True

    def copy_if_newer(self, src, dest):
        """Shared scan state: replaced only when the host's copy is not newer than the worker's (rsync --update's rule)."""
        self.makedirs(os.path.dirname(dest))
        with self.held(dest) as at:
            if os.path.islink(at):
                raise OSError("unsafe destination")
            if os.path.lexists(at) and os.lstat(at).st_mtime > os.lstat(src).st_mtime:
                self.counts["kept_host"] += 1
                return True
            tmp = self._write_tmp(src, at)
            if os.path.lexists(at) and os.lstat(at).st_mtime > os.lstat(src).st_mtime:   # changed while we copied
                os.unlink(tmp)
                self.counts["kept_host"] += 1
                return True
            os.replace(tmp, at)
        self.counts["applied"] += 1
        return True

    def merge_pending_file(self, src, data_dir):
        with self.source(src) as f:
            new = json.loads(f.read().decode("utf-8"))
        with safefs.folder(self.wd, os.path.relpath(data_dir, self.wd)) as data:
            path, lock = os.path.join(data, ".jobpush-pending.json"), os.path.join(data, ".jobpush-pending.lock")
            if os.path.islink(path):
                raise OSError("unsafe destination")
            fresh_lock = not os.path.lexists(lock)
            with os.fdopen(safefs.open_file(lock, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o666), "a") as lk:
                if fresh_lock:
                    self.settle(lock, data)   # jobpush (the agent, in an unprivileged space) opens this lock for writing too
                fcntl.lockf(lk, fcntl.LOCK_EX)
                try:
                    with os.fdopen(safefs.open_file(path, os.O_RDONLY), "rb") as f:
                        old = json.loads(f.read().decode("utf-8"))
                except (FileNotFoundError, ValueError):
                    old = {}
                tmp = f"{path}.{os.urandom(8).hex()}.part"
                with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666), "w", encoding="utf-8") as f:
                    f.write(json.dumps(merge_pending(old, new), ensure_ascii=False))
                self.settle(tmp, data)
                os.replace(tmp, path)
        self.counts["merged"] += 1
        return True

    def append_signals(self, src, path):
        out = []
        with self.source(src) as f:
            for line in f:
                try:
                    rec = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if isinstance(rec, dict) and set(rec) <= SIGNAL_KEYS and isinstance(rec.get("cat"), str) and re.match(r"^[a-z0-9_]{1,32}$", rec["cat"]):
                    out.append(json.dumps(rec, separators=(",", ":")) + "\n")
        if out:
            with self.held(path) as at:
                fresh = not os.path.lexists(at)
                with os.fdopen(safefs.open_file(at, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a") as f:
                    if fresh:
                        self.settle(at, os.path.dirname(at))
                    f.write("".join(out))
            self.counts["appended"] += len(out)
        return True

    def save_magazine(self, src, folder, day):
        """The revista of `day` as <folder>/<day>.md, or <day>-2.md, -3, ... when that name is taken: never replaced."""
        self.makedirs(folder)
        for n in range(1, 100):
            with self.held(os.path.join(folder, f"{day}.md" if n == 1 else f"{day}-{n}.md")) as dest:
                if os.path.islink(dest):
                    raise OSError("unsafe destination")
                if os.path.lexists(dest):
                    continue
                tmp = self._write_tmp(src, dest)
                try:
                    os.link(tmp, dest, follow_symlinks=False)   # fails if the name appeared meanwhile: try the next one
                except FileExistsError:
                    continue
                finally:
                    os.unlink(tmp)
            self.counts["applied"] += 1
            return True
        raise OSError("no free name")

    def take(self, fn, src, *a):
        """Run one step; the inbox file goes once it is done with, and stays for the next push when the step failed."""
        try:
            if fn(src, *a):
                os.unlink(src)
        except (OSError, ValueError) as e:
            self.counts["errors"] += 1
            print(f"apply: {os.path.basename(src)}: {type(e).__name__}", file=sys.stderr)


def regular(path):
    """A regular file itself: a link in the inbox (or a FIFO) is never read."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def files_under(root):
    out = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if not os.path.islink(os.path.join(d, x)))
        out += [os.path.relpath(os.path.join(d, f), root) for f in sorted(files) if regular(os.path.join(d, f))]
    return out


def prune_empty(root):
    for d, dirs, files in os.walk(root, topdown=False):
        if d != root and not os.listdir(d):
            try:
                os.rmdir(d)
            except OSError:
                pass


def main(argv):
    ap = argparse.ArgumentParser()
    ap.add_argument("--type", required=True, choices=("subs", "jobnight", "revista"))
    ap.add_argument("--inbox", required=True)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--subs-dir", default="descargas")
    ap.add_argument("--jobfinder-dir", default="jobfinder")
    a = ap.parse_args(argv)
    ap_ = Applier(a.workdir)
    if not os.path.isdir(a.inbox):
        print(json.dumps(ap_.counts))
        return 0
    if not os.path.isdir(ap_.wd):
        print(json.dumps(dict(ap_.counts, errors=1)))
        return 1
    if a.type == "subs":
        base = os.path.join(ap_.wd, a.subs_dir)
        for rel in files_under(os.path.join(a.inbox, "srt")):
            if rel.endswith(".srt"):
                ap_.take(ap_.copy_new, os.path.join(a.inbox, "srt", rel), os.path.join(base, rel))
        for rel in files_under(os.path.join(a.inbox, "state")):
            ap_.take(ap_.copy_if_newer, os.path.join(a.inbox, "state", rel), os.path.join(base, rel))
        for rel in files_under(os.path.join(a.inbox, "notices")):
            ap_.take(ap_.copy_new, os.path.join(a.inbox, "notices", rel), os.path.join(ap_.wd, ".worker-notices", os.path.basename(rel)))
    elif a.type == "revista":
        for rel in files_under(os.path.join(a.inbox, "revista")):
            m = re.match(r"^([0-9]{4}-[0-9]{2}-[0-9]{2})\.md$", rel)
            if m:
                ap_.take(ap_.save_magazine, os.path.join(a.inbox, "revista", rel), os.path.join(ap_.wd, "revista"), m.group(1))
    else:
        data = os.path.join(ap_.wd, a.jobfinder_dir, "data")
        names = sorted(n for n in os.listdir(a.inbox) if regular(os.path.join(a.inbox, n)))
        if any(n.startswith("pending-") for n in names) and not os.path.isdir(data):
            ap_.counts["errors"] += 1
            print("apply: the jobfinder has no data folder on this host", file=sys.stderr)
        else:
            for n in names:
                if re.match(r"^pending-[0-9T:.Z-]+\.json$", n):
                    ap_.take(ap_.merge_pending_file, os.path.join(a.inbox, n), data)
        for n in names:
            if re.match(r"^signals-[0-9T:.Z-]+\.jsonl$", n):
                ap_.take(ap_.append_signals, os.path.join(a.inbox, n), os.path.join(ap_.wd, ".early-signals.jsonl"))
    prune_empty(a.inbox)
    print(json.dumps(ap_.counts))
    return 1 if ap_.counts["errors"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
