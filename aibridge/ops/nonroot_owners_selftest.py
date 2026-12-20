#!/usr/bin/env python3
"""Offline checks for ops/nonroot_owners.py: the record lists every entry once with its owner, a link is listed and never followed,
the restore puts recorded owners back and gives an entry made later 0:0, and the CLI round trip works on folders this user owns (changing
an owner to ANOTHER uid needs root, so that part is planned, not applied). Run: python3 -I ops/nonroot_owners_selftest.py"""
import atexit
import io
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import nonroot_owners as no  # noqa: E402

tmp = tempfile.mkdtemp(prefix="nonroot-")
atexit.register(shutil.rmtree, tmp, True)
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[:300]))
    if not cond:
        fails.append(name)


a, b, outside = (os.path.join(tmp, x) for x in ("a", "b", "outside"))
for d in (a, b, outside):
    os.makedirs(d)
os.makedirs(os.path.join(a, "sub/deeper"))
open(os.path.join(a, "sub/deeper/f.txt"), "w").write("x")
open(os.path.join(a, "top.json"), "w").write("{}")
open(os.path.join(outside, "secret"), "w").write("s")
os.symlink(outside, os.path.join(a, "link-out"))
open(os.path.join(b, "only"), "w").write("y")

buf = io.BytesIO()
no.record([a, b], buf)
got = no.parse(buf.getvalue())
me = (os.getuid(), os.getgid())
check("every entry of both folders is recorded once, the folder itself as ''",
      sorted(got[0]) == sorted(["", "sub", "sub/deeper", "sub/deeper/f.txt", "top.json", "link-out"]) and sorted(got[1]) == ["", "only"], got)
check("the owners are read, and the mode", all(v[:2] == me and isinstance(v[2], int) for m in got.values() for v in m.values()), got)
check("a link is listed but never followed (nothing of the folder it points to)", not any("secret" in r for r in got[0]), got[0])

open(os.path.join(a, "made-later"), "w").write("z")
plan = {p: (u, g) for p, u, g, _ in no.plan_restore(got, [a, b])}
check("restore: recorded entries get their recorded owner", plan[os.path.join(a, "top.json")] == me and plan[os.path.join(b, "only")] == me, plan)
check("restore: an entry made after the record goes to 0:0", plan[os.path.join(a, "made-later")] == (0, 0), plan)
check("restore: never reaches through the link", not any("secret" in p for p in plan), list(plan))

tool = os.path.join(HERE, "nonroot_owners.py")
r = subprocess.run([sys.executable, "-I", tool, "record", a], capture_output=True)
check("CLI record prints NUL-separated entries and a count", r.returncode == 0 and r.stdout.count(b"\0") == 7 and b"recorded 7 entries" in r.stderr, r)
r = subprocess.run([sys.executable, "-I", tool, "give", f"{me[0]}:{me[1]}", a, b], capture_output=True, text=True)
check("CLI give to this user's own uid works and counts", r.returncode == 0 and "0 could not be changed" in r.stderr, r.stderr)
if os.getuid() != 0:
    r = subprocess.run([sys.executable, "-I", tool, "give", "10001:10001", b], capture_output=True, text=True)
    check("CLI give to another uid without root: exit 1, said, nothing half-hidden", r.returncode == 1 and "2 could not be changed" in r.stderr, r.stderr)
r = subprocess.run([sys.executable, "-I", tool, "nonsense"], capture_output=True, text=True)
check("an unknown command prints the usage", r.returncode != 0 and "record" in r.stderr, r.stderr)

# ---- shared group: shared folders get the shared group, setgid folders, group rw files; the private ones do not
mode_of = lambda p: os.lstat(p).st_mode & 0o7777
before_top, before_b = mode_of(os.path.join(a, "top.json")), mode_of(os.path.join(b, "only"))
rec = subprocess.run([sys.executable, "-I", tool, "record", a, b], capture_output=True).stdout
r = subprocess.run([sys.executable, "-I", tool, "give-shared", f"{me[0]}:{me[1]}", str(me[1]), "1", a, b], capture_output=True, text=True)
check("give-shared runs", r.returncode == 0 and "0 could not be changed" in r.stderr, r.stderr)
check("a shared folder is setgid with group rwx; its files group rw", mode_of(b) & 0o2070 == 0o2070 and mode_of(os.path.join(b, "only")) & 0o060 == 0o060, (oct(mode_of(b)), oct(mode_of(os.path.join(b, "only")))))
check("a private folder keeps its modes", mode_of(os.path.join(a, "top.json")) == before_top, oct(mode_of(os.path.join(a, "top.json"))))
check("a link is never chmod-ed through (what it points to keeps its mode)", mode_of(outside) & 0o2000 == 0, oct(mode_of(outside)))
rl = os.path.join(tmp, "rec"); open(rl, "wb").write(rec)
r = subprocess.run([sys.executable, "-I", tool, "restore", rl, a, b], capture_output=True, text=True)
check("restore puts the recorded modes back too", r.returncode == 0 and mode_of(os.path.join(b, "only")) == before_b and mode_of(b) & 0o2000 == 0, (r.stderr, oct(mode_of(os.path.join(b, "only")))))
old = no.parse(b"0\t5:6\tx\0")
check("a record from before modes were kept still parses (mode None: owner only)", old == {0: {"x": (5, 6, None)}}, old)

# ---- ssh refuses a private key that its group can read: in a shared folder nothing under a .ssh folder gets group or other bits
w = os.path.join(tmp, "w")
files = {".ssh/id_site": 0o600, ".ssh/config": 0o600, ".ssh/known_hosts": 0o644, "proj/.ssh/deeper/id_other": 0o600,
         "proj/plain.txt": 0o600, "proj/notes.ssh/n.txt": 0o600}
for rel, m in files.items():
    f = os.path.join(w, rel)
    os.makedirs(os.path.dirname(f), exist_ok=True)
    open(f, "w").write("synthetic")
    os.chmod(f, m)
os.chmod(os.path.join(w, ".ssh"), 0o700)
keygen = shutil.which("ssh-keygen")
if keygen:
    subprocess.run([keygen, "-q", "-t", "ed25519", "-N", "", "-C", "selftest", "-f", os.path.join(w, ".ssh", "real")], check=True)
rec = subprocess.run([sys.executable, "-I", tool, "record", w], capture_output=True).stdout
modes = lambda: {rel: mode_of(os.path.join(w, rel)) for rel in [*files, ".ssh", "proj/.ssh", "proj/.ssh/deeper"]}
before_w = modes()
give_w = [sys.executable, "-I", tool, "give-shared", f"{me[0]}:{me[1]}", str(me[1]), "0", w]
r = subprocess.run(give_w, capture_output=True, text=True)
got_w = modes()
private = [k for k in got_w if ".ssh" in k.split("/")]
check("give-shared: nothing in a .ssh folder (nor the folder) gets group or other bits",
      r.returncode == 0 and len(private) == 7 and not any(got_w[k] & 0o077 for k in private), {k: oct(got_w[k]) for k in private})
check("... while the files beside it are shared as before (a name that only ends in .ssh is not one)",
      got_w["proj/plain.txt"] & 0o060 == 0o060 and got_w["proj/notes.ssh/n.txt"] & 0o060 == 0o060, {k: oct(v) for k, v in got_w.items()})
if keygen:
    r = subprocess.run([keygen, "-y", "-P", "", "-f", os.path.join(w, ".ssh", "real")], capture_output=True, text=True)
    check("... and ssh still takes the key after give-shared", r.returncode == 0, r.stderr)
os.chmod(os.path.join(w, ".ssh/id_site"), 0o660)   # widened by an earlier run
subprocess.run(give_w, capture_output=True)
check("give-shared takes group bits away from a key that already had them", mode_of(os.path.join(w, ".ssh/id_site")) == 0o600, oct(mode_of(os.path.join(w, ".ssh/id_site"))))
rw = os.path.join(tmp, "rec-w"); open(rw, "wb").write(rec)
r = subprocess.run([sys.executable, "-I", tool, "restore", rw, w], capture_output=True, text=True)
check("restore puts the .ssh modes of the record back", r.returncode == 0 and modes() == before_w, (r.stderr, modes(), before_w))

# ---- entries that vanish mid-walk are skipped and counted; unreadable ones are a problem (exit 1), never silently skipped
v = os.path.join(tmp, "v")
os.makedirs(os.path.join(v, "gone-dir"))
os.makedirs(os.path.join(v, "locked"))
for n in ("keep", "temp.tmp", "gone-dir/inner"):
    open(os.path.join(v, n), "w").write("x")
real_lstat, real_scandir = os.lstat, os.scandir
reset = lambda: STATS.update(vanished=0, unreadable=0)
STATS = no.STATS

def fake_lstat(vanish=(), deny=()):
    def f(path, *args, **kw):
        if os.fspath(path) in vanish:
            raise FileNotFoundError(2, "No such file or directory", path)
        if os.fspath(path) in deny:
            raise PermissionError(13, "Permission denied", path)
        return real_lstat(path, *args, **kw)
    return f

def fake_scandir(vanish=(), notdir=(), deny=()):
    def f(path=".", *args, **kw):
        if os.fspath(path) in vanish:
            raise FileNotFoundError(2, "No such file or directory", path)
        if os.fspath(path) in notdir:
            raise NotADirectoryError(20, "Not a directory", path)
        if os.fspath(path) in deny:
            raise PermissionError(13, "Permission denied", path)
        return real_scandir(path, *args, **kw)
    return f

try:
    reset()
    os.lstat = fake_lstat(vanish={os.path.join(v, "temp.tmp")})
    buf = io.BytesIO()
    no.record([v], buf)
    got = no.parse(buf.getvalue())[0]
    check("a file that vanishes between listing and lstat is skipped, the rest recorded",
          "temp.tmp" not in got and {"", "keep", "gone-dir", "gone-dir/inner", "locked"} <= set(got), sorted(got))
    check("the vanished file is counted, not an error", STATS == {"vanished": 1, "unreadable": 0}, STATS)
    check("main-level result: exit 0 with the vanished count said", no.finish("record", 0) == 0, STATS)

    reset()
    os.lstat = real_lstat
    os.scandir = fake_scandir(vanish={os.path.join(v, "gone-dir")}, notdir={os.path.join(v, "locked")})
    buf = io.BytesIO()
    no.record([v], buf)
    got = no.parse(buf.getvalue())[0]
    check("a folder that vanishes (FileNotFoundError) or turns into a file (NotADirectoryError) before its listing is skipped, counted",
          STATS == {"vanished": 2, "unreadable": 0} and "keep" in got and "gone-dir" in got and "gone-dir/inner" not in got, (STATS, sorted(got)))

    reset()
    os.scandir = real_scandir
    os.lstat = fake_lstat(deny={os.path.join(v, "keep")})
    buf = io.BytesIO()
    no.record([v], buf)
    check("a PermissionError on lstat is counted as a problem, not skipped quietly", STATS == {"vanished": 0, "unreadable": 1}, STATS)
    check("... and the exit code is 1", no.finish("record", 0) == 1, STATS)

    reset()
    os.lstat = real_lstat
    os.scandir = fake_scandir(deny={os.path.join(v, "locked")})
    list(no.walk(v))
    check("a folder that cannot be listed (PermissionError) is a problem too", STATS == {"vanished": 0, "unreadable": 1}, STATS)

    reset()
    os.scandir = real_scandir
    os.lstat = fake_lstat(vanish={os.path.join(v, "temp.tmp")})
    check("give-shared: a file that vanishes has no mode and is counted", no.shared_mode(os.path.join(v, "temp.tmp")) is None and STATS["vanished"] == 1, STATS)
finally:
    os.lstat, os.scandir = real_lstat, real_scandir

reset()
orig_lchown = os.lchown
def lchown_gone(path, u, g):
    if path.endswith("temp.tmp"):
        raise FileNotFoundError(2, "gone", path)
    if path.endswith("keep"):
        raise PermissionError(1, "not permitted", path)
try:
    os.lchown = lchown_gone
    bad = no.apply([(os.path.join(v, "temp.tmp"), 1, 1), (os.path.join(v, "keep"), 1, 1)])
finally:
    os.lchown = orig_lchown
check("apply: a vanished entry is skipped and counted, a PermissionError still counts as could-not-be-changed", bad == 1 and STATS["vanished"] == 1, (bad, STATS))

# the CLI keeps its exit codes when nothing vanishes
reset()
r = subprocess.run([sys.executable, "-I", tool, "record", v], capture_output=True, text=True)
check("CLI record on a stable folder: exit 0, no vanished line", r.returncode == 0 and "vanished" not in r.stderr and "could not be read" not in r.stderr, r.stderr)
r = subprocess.run([sys.executable, "-I", tool, "record", os.path.join(tmp, "never-existed")], capture_output=True, text=True)
check("CLI record on a mount that vanished: no traceback, said as vanished", r.returncode == 0 and "Traceback" not in r.stderr and "vanished" in r.stderr, r.stderr)

print("\n".join(fails) or "nonroot_owners_selftest: all ok")
sys.exit(1 if fails else 0)
