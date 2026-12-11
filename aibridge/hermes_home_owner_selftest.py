#!/usr/bin/env python3
"""start_hermes.sh gives ~/.hermes to root on every start, so `docker exec <guest> hermes -z ...` (the one-shot task runner) works.

Why: the image's ~/.hermes belongs to the upstream installer's user (uid 10001); the Hermes CLI answers "unsafe_control_path ... expected
uid 0" to a caller that is not the owner, and every call through `docker exec` is root. The fix is the block between `# BEGIN home-owner`
and `# END home-owner`; this test runs exactly that block against a fake `id` and `chown`:
  as root           -> one `chown root:root <home>/.hermes`, nothing else
  not as root       -> no chown at all
  chown fails       -> the block still succeeds (also under `set -e`), so the start goes on
  position          -> after the directory is made, before the first config call that runs Hermes
Run from anywhere:  python3 -I hermes_home_owner_selftest.py"""
import atexit, os, re, shutil, subprocess, sys, tempfile

here = os.path.dirname(os.path.abspath(__file__))
SCRIPT = open(os.path.join(here, "start_hermes.sh")).read()
fails = []
scratch = tempfile.mkdtemp(prefix="homeowner-selftest-")
atexit.register(shutil.rmtree, scratch, True)


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


m = re.search(r"^# BEGIN home-owner\n(.*?)^# END home-owner\n", SCRIPT, re.S | re.M)
check("start_hermes.sh has the home-owner block", m is not None)
if m is None:
    print("\n1 check(s) failed: the fix is missing")
    sys.exit(1)
BLOCK = m.group(1)

home = os.path.join(scratch, "home")
os.makedirs(os.path.join(home, ".hermes"))
log = os.path.join(scratch, "chown.log")


def run(uid, chown_rc=0, strict=False):
    """Run the block with a fake id (uid) and a fake chown (records its arguments, exits chown_rc). Returns (rc, calls)."""
    bindir = os.path.join(scratch, f"bin-{uid}-{chown_rc}")
    os.makedirs(bindir, exist_ok=True)
    for name, body in (("id", f'#!/bin/sh\n[ "$1" = "-u" ] && echo {uid}\n'),
                       ("chown", f'#!/bin/sh\necho "$@" >> "{log}"\nexit {chown_rc}\n')):
        path = os.path.join(bindir, name)
        open(path, "w").write(body)
        os.chmod(path, 0o755)
    if os.path.exists(log):
        os.unlink(log)
    r = subprocess.run(["bash", "-c", ("set -eu\n" if strict else "set -u\n") + BLOCK + "\necho reached-end"],
                       env={"PATH": bindir + ":/usr/bin:/bin", "HOME": home}, capture_output=True, text=True, timeout=20)
    calls = open(log).read().splitlines() if os.path.exists(log) else []
    return r, calls


r, calls = run(0)
check("as root: exactly one chown, to root:root, of ~/.hermes", calls == [f"root:root {home}/.hermes"], str(calls))
check("as root: the block finishes and the script goes on", r.returncode == 0 and "reached-end" in r.stdout, r.stderr[:120])
r, calls = run(1000)
check("not as root: no chown", calls == [], str(calls))
check("not as root: the block finishes", r.returncode == 0 and "reached-end" in r.stdout, r.stderr[:120])
for strict in (False, True):
    r, calls = run(0, chown_rc=1, strict=strict)
    check(f"chown fails ({'set -e' if strict else 'plain'}): the start goes on", r.returncode == 0 and "reached-end" in r.stdout and len(calls) == 1,
          f"rc={r.returncode} {r.stderr[:100]}")

pos = SCRIPT.index("# BEGIN home-owner")
mk = SCRIPT.index('mkdir -p "$HOME/.hermes"')
first_call = re.search(r"^\s*(cfg_set|cfg_get|hermes) ", SCRIPT[mk:], re.M)
check("block comes after the directory is made", mk < pos)
check("block comes before the first command that runs Hermes", first_call is not None and pos < mk + first_call.start(),
      "no hermes call found" if first_call is None else "")
check("only one block", SCRIPT.count("# BEGIN home-owner") == 1)

if fails:
    print(f"\n{len(fails)} check(s) failed: " + ", ".join(fails))
    sys.exit(1)
print("\nALL OK")
