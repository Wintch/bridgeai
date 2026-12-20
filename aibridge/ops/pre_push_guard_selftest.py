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


def export_guard(guard):
    """With bridgeai.publicIsExport, real commits: a public remote takes only commits of the branch "public"."""
    with tempfile.TemporaryDirectory() as d:
        def git(*a):
            return subprocess.run(["git", "-C", d, *a], check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q", "-b", "main")
        git("config", "user.name", "t")
        git("config", "user.email", "t@example.test")
        git("config", "bridgeai.publicIsExport", "true")
        git("config", "bridgeai.internalHosts", "gitea.example.test")
        os.makedirs(os.path.join(d, "aibridge", "ops", "publish"))
        with open(os.path.join(d, "aibridge", "ops", "publish", "public_exclude.txt"), "w") as f:
            f.write("# c\n\nsecret\n")

        def commit():
            git("add", "-A")
            git("commit", "-q", "--allow-empty", "-m", "c")
            return git("rev-parse", "HEAD")
        clean = commit()
        git("branch", "public", clean)
        git("checkout", "-q", "-b", "side")
        with open(os.path.join(d, "secret"), "w") as f:
            f.write("x\n")
        commit()
        os.unlink(os.path.join(d, "secret"))
        commit()
        git("checkout", "-q", "main")
        git("merge", "-q", "--no-ff", "-m", "merge", "side")     # added and removed on a side branch: the diff log hides it
        merged = git("rev-parse", "HEAD")
        git("reset", "-q", "--hard", clean)
        stray = commit()                                          # clean content, but not an export
        with open(os.path.join(d, "secret"), "w") as f:
            f.write("x\n")
        commit()
        os.unlink(os.path.join(d, "secret"))
        dirty = commit()

        def push(sha, url):
            log = os.path.join(d, ".git", "calls")
            stub(os.path.join(d, ".git", "ok.sh"), log, "call")
            env = dict(os.environ, GUARD_SCAN=os.path.join(d, ".git", "ok.sh"), GUARD_SELFTESTS=os.path.join(d, ".git", "ok.sh"))
            return subprocess.run(["sh", guard, "origin", url], input=f"refs/heads/main {sha} refs/heads/main {ZERO}\n",
                                  text=True, cwd=d, env=env, capture_output=True)
        p = push(dirty, GITHUB)
        check("export mode: a history that once held an excluded path is refused", p.returncode == 1 and "public_exclude" in p.stderr, p.stderr)
        p = push(clean, GITHUB)
        check("export mode: a history without them goes through", p.returncode == 0, p.stderr)
        p = push(dirty, GITEA)
        check("export mode: the internal remote takes everything", p.returncode == 0, p.stderr)
        p = push(merged, GITHUB)
        check("export mode: a merged side branch that once held an excluded path is refused", p.returncode == 1 and "public_exclude" in p.stderr, p.stderr)
        p = push(stray, GITHUB)
        check("export mode: a clean commit that is not on the branch public is refused", p.returncode == 1 and "not on the branch" in p.stderr, p.stderr)
        git("branch", "-f", "public", dirty)
        p = push(dirty, GITHUB)
        check("export mode: a branch public built on the wrong history is refused too", p.returncode == 1 and "public_exclude" in p.stderr, p.stderr)
        git("branch", "-f", "public", clean)
        git("config", "--unset", "bridgeai.publicIsExport")
        p = push(stray, GITHUB)
        check("a clone with a branch public is in export mode without the setting", p.returncode == 1, p.stderr)
        git("update-ref", "refs/remotes/inner/public", clean)
        git("branch", "-D", "public")
        p = push(stray, GITHUB)
        check("a remote's branch public is enough, and without a local one nothing goes out", p.returncode == 1 and "no local branch" in p.stderr, p.stderr)
        git("config", "bridgeai.publicIsExport", "false")
        p = push(dirty, GITHUB)
        check("export mode switched off: the paths are not checked", p.returncode == 0, p.stderr)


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
    check("the scan is told which remote is being pushed to, and which commits", rc == 0 and calls[0] == f"scan --push origin {SHA}", f"{rc} {calls}")
    rc, calls, err = run(guard, GITEA, feat_ref(), full=True)
    check("internal remote: the scan gets the pushed commits too", rc == 0 and calls[0] == f"scan --push origin {SHA}", f"{rc} {calls}")
    for what, refs in (("an up to date push", []), ("a delete", [("(delete)", ZERO, "refs/heads/feat/old")])):
        rc, calls, err = run(guard, GITHUB, refs, full=True)
        check(f"{what} sends no commit, and the scan is told so", rc == 0 and calls[0] == "scan --push origin none", f"{rc} {calls}")
    rc, calls, err = run(guard, GITHUB, feat_ref())
    check("the refusal says how to fix it", "internalHosts" in err and "githubBranches" in err, err)


body(GUARD)
export_guard(GUARD)

# Mutations: each broken guard must be caught by the checks above.
src = open(GUARD).read()
MUTATIONS = {
    "allow-list ignored": src.replace('[ "$ok" != 1 ]', 'false'),
    "internal remote runs the battery too": src.replace('[ "$public" = 1 ] && exec "$TESTS"', 'exec "$TESTS"'),
    "scan failure ignored": src.replace('${pushed:-none} || exit $?', '${pushed:-none}'),
    "scan not told the remote": src.replace('"$SCAN" --push "${1:-}" ${pushed:-none}', '"$SCAN" --push ${pushed:-none}'),
    "scan not told the commits": src.replace('"$SCAN" --push "${1:-}" ${pushed:-none}', '"$SCAN" --push "${1:-}"'),
    "nothing to send scans the checkout": src.replace('${pushed:-none}', '$pushed'),
    "unconfigured internal host is trusted": src.replace('public=1\nfor h', 'public=0\nfor h'),
    "prefix match instead of exact": src.replace('[ "refs/heads/$a" = "$rref" ]', 'case "$rref" in "refs/heads/$a"*) true;; *) false;; esac'),
    "deletes refused": src.replace('[ "$lsha" = "$zero" ] && continue', ':'),
    "default is open when nothing is configured": src.replace('|| allowed=main', '|| allowed="main feat/x"'),
    "a commit off the branch public is accepted": src.replace('git merge-base --is-ancestor "$sha" refs/heads/public ||', 'true ||'),
    "new commits' trees are not checked": src.replace('[ -z "$held" ] || refuse', 'true || refuse'),
    "export mode only when configured": src.replace('&& mode=true', '&& :'),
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
        export_guard(f.name)
    caught = len(fails) > before
    del fails[before:]
    os.unlink(f.name)
    check("mutation caught: " + name, caught)

print("ALL OK" if not fails else "FAILED: " + ", ".join(fails))
sys.exit(1 if fails else 0)
