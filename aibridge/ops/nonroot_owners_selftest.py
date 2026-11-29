#!/usr/bin/env python3
"""Offline checks for ops/nonroot_owners.py (S7): the record lists every entry once with its owner, a link is listed and never followed,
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
check("the owners are read", all(v == me for m in got.values() for v in m.values()), got)
check("a link is listed but never followed (nothing of the folder it points to)", not any("secret" in r for r in got[0]), got[0])

open(os.path.join(a, "made-later"), "w").write("z")
plan = {p: (u, g) for p, u, g in no.plan_restore(got, [a, b])}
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

print("\n".join(fails) or "nonroot_owners_selftest: all ok")
sys.exit(1 if fails else 0)
