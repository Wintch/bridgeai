#!/usr/bin/env python3
"""Offline test of pre_push_guard.sh: which remote gets which branch, and which checks run for each.
The privacy scan and the battery of selftests are replaced by stubs that only write a line to a log.
Run: python3 -I ops/pre_push_guard_selftest.py"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "pre_push_guard.sh")
ZERO = "0" * 40
SHA = "a" * 40
GITHUB = "git@github.com:example-org/example-repo.git"
GITEA = "http://gitea.example.test:3000/example-org/example-repo.git"
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def stub(path, log, tag, code=0):
    with open(path, "w") as f:
        f.write(f"#!/bin/sh\necho {tag} \"$@\" >> {log}\nexit {code}\n")
    os.chmod(path, 0o755)


def run(guard, url, refs, allowed=None, scan_code=0, tests_code=0, internal=("gitea.example.test",), full=False):
    """Run the guard in a fresh git repo; return (exit code, log lines, stderr)."""
    with tempfile.TemporaryDirectory() as d:
        subprocess.run(["git", "init", "-q", d], check=True)
        for h in internal:
            subprocess.run(["git", "-C", d, "config", "--add", "bridgeai.internalHosts", h], check=True)
        for a in (allowed or []):
            subprocess.run(["git", "-C", d, "config", "--add", "bridgeai.githubBranches", a], check=True)
        log = os.path.join(d, "calls.log")
        scan, tests = os.path.join(d, "scan.sh"), os.path.join(d, "tests.sh")
        stub(scan, log, "scan", scan_code)
        stub(tests, log, "tests", tests_code)
        env = dict(os.environ, GUARD_SCAN=scan, GUARD_SELFTESTS=tests)
        stdin = "".join(f"{lref} {lsha} {rref} {ZERO}\n" for lref, lsha, rref in refs)
        p = subprocess.run(["sh", guard, "origin", url], input=stdin, text=True, cwd=d, env=env, capture_output=True)
        lines = open(log).read().split("\n") if os.path.exists(log) else []
        if full:
            return p.returncode, [x for x in lines if x], p.stderr
        return p.returncode, [x.split()[0] for x in lines if x], p.stderr


def main_ref():
    return [("refs/heads/main", SHA, "refs/heads/main")]


def feat_ref():
    return [("refs/heads/feat/x", SHA, "refs/heads/feat/x")]


def body(guard):
    rc, calls, err = run(guard, GITHUB, main_ref())
    check("github: main goes through, scan then selftests", rc == 0 and calls == ["scan", "tests"], f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, feat_ref())
    check("github: another branch is refused before anything runs", rc == 1 and calls == [] and "feat/x" in err, f"{rc} {calls} {err}")
    rc, calls, err = run(guard, GITHUB, main_ref() + feat_ref())
    check("github: one refused branch among allowed ones refuses the whole push", rc == 1 and calls == [], f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, feat_ref(), allowed=["main", "feat/x"])
    check("github: a branch added with git config is accepted", rc == 0 and calls == ["scan", "tests"], f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, [("refs/heads/release", SHA, "refs/heads/release")], allowed=["main", "release"])
    check("github: the second allowed branch (release) goes through", rc == 0, f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, [("refs/heads/main", SHA, "refs/heads/feat/x-main")], allowed=["main"])
    check("github: the REMOTE name counts, not the local one", rc == 1, f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, [("refs/heads/main", SHA, "refs/heads/mainline")], allowed=["main"])
    check("github: a name that only starts with an allowed one is refused", rc == 1, f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, [("refs/tags/v1", SHA, "refs/tags/v1")])
    check("github: a tag is refused unless listed", rc == 1 and calls == [], f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, [("(delete)", ZERO, "refs/heads/feat/old")])
    check("github: deleting a remote branch is allowed (scan still runs)", rc == 0 and calls == ["scan", "tests"], f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, main_ref(), scan_code=1)
    check("github: a failing privacy scan blocks and the selftests do not run", rc == 1 and calls == ["scan"], f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, main_ref(), tests_code=1)
    check("github: failing selftests block", rc == 1 and calls == ["scan", "tests"], f"{rc} {calls}")
    rc, calls, err = run(guard, "https://github.com/example-org/example-repo.git", feat_ref())
    check("github: the https form of the url is recognised too", rc == 1 and calls == [], f"{rc} {calls}")
    rc, calls, err = run(guard, GITEA, feat_ref())
    check("internal remote: any branch goes through with the privacy scan only", rc == 0 and calls == ["scan"], f"{rc} {calls}")
    rc, calls, err = run(guard, GITEA, feat_ref(), scan_code=1)
    check("internal remote: a failing privacy scan still blocks", rc == 1 and calls == ["scan"], f"{rc} {calls}")
    rc, calls, err = run(guard, GITEA, [("refs/tags/v1", SHA, "refs/tags/v1")])
    check("internal remote: tags go through", rc == 0, f"{rc} {calls}")
    rc, calls, err = run(guard, GITEA, feat_ref(), internal=())
    check("fails closed: an internal remote that is not configured is treated as public", rc == 1 and calls == [], f"{rc} {calls}")
    rc, calls, err = run(guard, "git@gh-alias:example-org/example-repo.git", feat_ref(), internal=())
    check("fails closed: an ssh alias for GitHub is public", rc == 1 and calls == [], f"{rc} {calls}")
    rc, calls, err = run(guard, "git@gh-alias:example-org/example-repo.git", feat_ref())
    check("fails closed: an alias that does not match a configured internal host is public", rc == 1 and calls == [], f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, main_ref(), full=True)
    check("the scan is told which remote is being pushed to", rc == 0 and calls[0] == "scan --push origin", f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, feat_ref())
    check("the refusal says how to fix it", "internalHosts" in err and "githubBranches" in err, err)


body(GUARD)

# Mutations: each broken guard must be caught by the checks above.
src = open(GUARD).read()
MUTATIONS = {
    "allow-list ignored": src.replace('[ "$ok" != 1 ]', 'false'),
    "internal remote runs the battery too": src.replace('[ "$public" = 1 ] && exec "$TESTS"', 'exec "$TESTS"'),
    "scan failure ignored": src.replace('"$SCAN" --push "${1:-}" || exit $?', '"$SCAN" --push "${1:-}"'),
    "scan not told the remote": src.replace('"$SCAN" --push "${1:-}"', '"$SCAN" --push'),
    "unconfigured internal host is trusted": src.replace('public=1\nfor h', 'public=0\nfor h'),
    "prefix match instead of exact": src.replace('[ "refs/heads/$a" = "$rref" ]', 'case "$rref" in "refs/heads/$a"*) true;; *) false;; esac'),
    "deletes refused": src.replace('[ "$lsha" = "$zero" ] && continue', ':'),
    "default is open when nothing is configured": src.replace('|| allowed=main', '|| allowed="main feat/x"'),
}
for name, mutated in MUTATIONS.items():
    assert mutated != src, "mutation did not change the script: " + name
    with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
        f.write(mutated)
    before = len(fails)
    import io
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()):
        body(f.name)
    caught = len(fails) > before
    del fails[before:]
    os.unlink(f.name)
    check("mutation caught: " + name, caught)

print("ALL OK" if not fails else "FAILED: " + ", ".join(fails))
sys.exit(1 if fails else 0)
