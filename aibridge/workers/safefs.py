"""Files under a folder that somebody else can write (a person's space, a copy a job container wrote): the one way the always-on
runner, apply.py, agenda_file.py and the space reader touch them (WORKERS.md "Links in a person's folder").

The rule: the ROOT of such a folder is the operator's (a config path: links there are followed), and NOTHING below it is followed.
`folder()` and `held()` walk down with a directory descriptor per component (O_NOFOLLOW), so swapping a folder for a link at any moment
cannot redirect what comes after: they give a path /proc/self/fd/<n>[/name] that stays in the folder that was walked. The last name is
then opened with O_NOFOLLOW (`open_file`, `read`) or replaced by a new file of a random name (`write`), and rename, link, unlink and
mkdir never follow it. A link or a special file where a folder or a regular file is wanted raises `Refused` (an OSError).

A script fed to `python3 -` (a one-shot container, the Docker host) gets this module in front of its source (`bundle`).
Linux only (/proc/self/fd). Standard library only.
"""
import contextlib
import errno
import os
import shutil
import stat

MAX_READ = 16 * 1024 * 1024
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC


class Refused(OSError):
    """A link, or something that is not what was asked for, below the root."""


def _parts(rel):
    rel = str(rel)
    out = [p for p in rel.split("/") if p not in ("", ".")]
    if rel.startswith("/") or ".." in out:
        raise Refused(errno.EINVAL, "not a path below the root")
    return out


@contextlib.contextmanager
def folder(root, rel="", create=None):
    """The folder root/rel held open -> "/proc/self/fd/<n>". No component below root is followed. `create`: a mode (less the umask)
    for the missing ones. FileNotFoundError when one is missing, Refused when one is a link or not a folder."""
    parts = _parts(rel)
    fd = os.open(root, _DIR)          # the root itself may be a link: the operator's
    try:
        for name in parts:
            if create is not None:
                try:
                    os.mkdir(name, create, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                nxt = os.open(name, _DIR | os.O_NOFOLLOW, dir_fd=fd)
            except OSError as e:
                if e.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise Refused(e.errno, "a link or not a folder", name) from None
                raise
            os.close(fd)
            fd = nxt
        yield f"/proc/self/fd/{fd}"
    finally:
        os.close(fd)


@contextlib.contextmanager
def held(root, rel, create=None):
    """root/rel as a path whose folder is held open (folder()). The last name may be anything, or nothing: open it with open_file."""
    parts = _parts(rel)
    if not parts:
        raise Refused(errno.EINVAL, "no name")
    with folder(root, "/".join(parts[:-1]), create) as d:
        yield d + "/" + parts[-1]


def open_file(path, flags, mode=0o600):
    """os.open of a name in a held folder: never through a link, never a hang on a FIFO, a regular file only, and for writing only one
    that has no other name (a hard link)."""
    try:
        fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, mode)
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENXIO):
            raise Refused(e.errno, "a link or not a regular file", os.path.basename(path)) from None
        raise
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or (flags & (os.O_WRONLY | os.O_RDWR) and st.st_nlink > 1):
        os.close(fd)
        raise Refused(errno.EINVAL, "not a regular file of its own", os.path.basename(path))
    return fd


def read(root, rel, cap=MAX_READ):
    """The bytes of the regular file root/rel, at most `cap`. FileNotFoundError when missing, Refused for a link, a special file or a
    bigger one."""
    with held(root, rel) as path:
        with os.fdopen(open_file(path, os.O_RDONLY), "rb") as f:
            data = f.read(cap + 1)
    if len(data) > cap:
        raise Refused(errno.EFBIG, "too big", os.path.basename(str(rel)))
    return data


def write(path, data, mode=0o666, exact=False):
    """Replace a name in a held folder with a new file of these bytes (or of an open binary file's content, copied in blocks): created under a random name (O_EXCL), then renamed, so a link
    at either name is replaced or refused, never followed. `mode` is less the umask, as open() would give; `exact` sets it."""
    tmp = f"{path}.{os.urandom(8).hex()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    try:
        with os.fdopen(fd, "wb") as f:
            if exact:
                os.fchmod(f.fileno(), mode)
            if hasattr(data, "read"):
                shutil.copyfileobj(data, f)
            else:
                f.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def lstat(root, rel):
    """lstat of root/rel, None when it is missing. Refused when a folder on the way is a link."""
    try:
        with held(root, rel) as path:
            return os.lstat(path)
    except FileNotFoundError:
        return None


def is_file(root, rel):
    """True for a regular file reached without any link below the root."""
    try:
        st = lstat(root, rel)
    except OSError:
        return False
    return st is not None and stat.S_ISREG(st.st_mode)


def take(root, rel, dest):
    """Move the regular, non-empty file root/rel to `dest` (a path in a folder only the caller writes). -> True when moved, False when
    there is nothing to take, Refused when it is a link or a special file."""
    try:
        with held(root, rel) as path:
            st = os.lstat(path)
            if stat.S_ISREG(st.st_mode) and not st.st_size:
                return False
            if stat.S_ISREG(st.st_mode):
                os.replace(path, dest)
                st = os.lstat(dest)          # what was moved, not what was looked at
                if stat.S_ISREG(st.st_mode):
                    return True
                os.unlink(dest)
            raise Refused(errno.EINVAL, "not a regular file", os.path.basename(str(rel)))
    except FileNotFoundError:
        return False


def tidy(root, unlink_others=False):
    """A local copy that a job wrote (root: the caller's own folder): give this user back its access to the folders and files it owns
    (a job, or the modes the other side had, may have taken it), and with `unlink_others` remove every link and special file. Walked
    by descriptor: nothing is followed. It goes on past what it cannot do and then raises the first OSError."""
    def own(path, st, want):
        if st.st_uid == os.geteuid() and st.st_mode & want != want:
            os.chmod(path, stat.S_IMODE(st.st_mode) | want)
    own(root, os.stat(root), 0o700)
    failed, todo = None, [""]
    while todo:
        rel = todo.pop()
        try:
            with folder(root, rel) as d:
                for name in os.listdir(d):
                    try:
                        fd = os.open(f"{d}/{name}", os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
                        try:
                            st = os.fstat(fd)
                            if stat.S_ISDIR(st.st_mode):
                                own(f"/proc/self/fd/{fd}", st, 0o700)      # that very entry, whatever its name points at by now
                                todo.append(f"{rel}/{name}".lstrip("/"))
                            elif stat.S_ISREG(st.st_mode):
                                own(f"/proc/self/fd/{fd}", st, 0o600)
                            elif unlink_others:
                                os.unlink(f"{d}/{name}")
                        finally:
                            os.close(fd)
                    except OSError as e:
                        failed = failed or e
        except OSError as e:
            failed = failed or e
    if failed:
        raise failed


def resolve(root, rel, mount):
    """root/rel as a container that has `root` mounted at `mount` would resolve it: the path below root with no link left in it, or
    None when a link leads outside. Advice only (the folder can change right after): open the result without following links."""
    todo, done, hops = str(rel).split("/"), [], 0
    while todo:
        name = todo.pop(0)
        if name in ("", "."):
            continue
        if name == "..":
            if not done:
                return None
            done.pop()
            continue
        try:
            target = os.readlink(os.path.join(root, *done, name))
        except OSError:
            done.append(name)
            continue
        hops += 1
        if hops > 40:
            return None
        if target.startswith("/"):
            if target != mount and not target.startswith(mount + "/"):
                return None
            done, target = [], target[len(mount):]
        todo = target.split("/") + todo
    return "/".join(done)


def leaves(root, rel, mount):
    """True when a link on the way to root/rel points outside the folder, as seen by a container that has `root` mounted at `mount`.
    Only to SAY so (a refusal the operator can see): the container follows links in its own namespace whatever this answers."""
    return resolve(root, rel, mount) is None


def bundle(script):
    """The source of the file `script` with this module in front, as bytes for `python3 -`: its `import safefs` finds it."""
    with open(__file__, encoding="utf-8") as f:
        lib = f.read()
    with open(script, "rb") as f:
        source = f.read()
    head = ("import sys, types\n_m = types.ModuleType('safefs')\nexec(compile(%r, 'safefs', 'exec'), _m.__dict__)\n"
            "sys.modules['safefs'] = _m\ndel _m\n") % lib
    return head.encode() + source
