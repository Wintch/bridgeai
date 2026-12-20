#!/usr/bin/env python3
"""Offline checks for gpu-host/sudo/bridgeai_place_token.py (run unprivileged on a fake places folder). Run: python3 -I gpu-host/sudo/place_token_selftest.py"""
import os, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bridgeai_place_token as pt  # noqa: E402

FAIL = []


def chk(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        FAIL.append(name)


def refused(*a):
    try:
        pt.read_token(*a)
    except pt.Refused as e:
        return str(e)
    return None


if os.geteuid() == 0:
    sys.exit("run the selftest as a normal user")

chk("root: default without a settings file", pt.places_root("") == "/srv/bridgeai/places")
chk("root: PLACES_ROOT from the settings file", pt.places_root("X=1\nPLACES_ROOT=/data/places\n") == "/data/places")
chk("root: a quoted path", pt.places_root('PLACES_ROOT="/data/places/"') == "/data/places")
for bad in ("PLACES_ROOT=data", "PLACES_ROOT=/a/../etc", "PLACES_ROOT=$(id)", "PLACES_ROOT=/a b"):
    chk(f"root: {bad!r} ignored", pt.places_root(bad) == "/srv/bridgeai/places")

t = tempfile.mkdtemp()
me = os.geteuid()
os.makedirs(os.path.join(t, "pl1"))
tok = "A" * 43
p = os.path.join(t, "pl1", ".gate.token")
open(p, "w").write(tok + "\n")
os.chmod(p, 0o600)
chk("token: read", pt.read_token(t, "pl1", me) == tok)
for bad in ("../x", "Pl1", "p", "pl1/x", "a" * 13, "pl1 ", ""):
    chk(f"token: name {bad!r} refused", refused(t, bad, me) is not None)
os.chmod(p, 0o640)
chk("token: group-readable refused", "0600" in (refused(t, "pl1", me) or ""))
os.chmod(p, 0o600)
chk("token: another owner refused", refused(t, "pl1", me + 1) is not None)
os.makedirs(os.path.join(t, "pl2"))
open(os.path.join(t, "secret"), "w").write("S" * 40)
os.chmod(os.path.join(t, "secret"), 0o600)
os.symlink(os.path.join(t, "secret"), os.path.join(t, "pl2", ".gate.token"))
chk("token: a symlink refused", "link" in (refused(t, "pl2", me) or ""))
os.symlink(os.path.join(t, "pl1"), os.path.join(t, "pl3"))
chk("token: a symlinked place folder refused", "link" in (refused(t, "pl3", me) or ""))
os.makedirs(os.path.join(t, "pl4"))
os.link(os.path.join(t, "secret"), os.path.join(t, "pl4", ".gate.token"))
chk("token: a hard link refused", refused(t, "pl4", me) is not None)
os.makedirs(os.path.join(t, "pl5"))
open(os.path.join(t, "pl5", ".gate.token"), "w").write("root:x:0:0:root:/root:/bin/bash\n")
os.chmod(os.path.join(t, "pl5", ".gate.token"), 0o600)
e = refused(t, "pl5", me)
chk("token: odd content refused and not printed", e is not None and "root:x" not in e, e)
chk("token: a missing place says so", "does not exist" in (refused(t, "nope", me) or ""))
env = dict(os.environ, PLACE_TOKEN_ROOT=t)
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "bridgeai_place_token.py"), "pl1"], capture_output=True, text=True, env=env)
chk("CLI: prints the token", r.returncode == 0 and r.stdout.strip() == tok, r.stderr)
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "bridgeai_place_token.py"), "pl1", "extra"], capture_output=True, text=True, env=env)
chk("CLI: one argument only", r.returncode == 2)

print(f"\n{len(FAIL)} failed" if FAIL else "\nall ok")
sys.exit(1 if FAIL else 0)
