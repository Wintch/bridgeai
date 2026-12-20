#!/usr/bin/env python3
"""Self-test for ops/privacy_scan.sh: runs the real script in a throwaway git repo with a throwaway private list.
No network. Run: python3 ops/privacy_scan_selftest.py

The fake secrets below are assembled at run time so this file itself never matches the scan.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[:300]))
    if not cond:
        fails.append(name)


repo = tempfile.mkdtemp()
os.makedirs(f"{repo}/aibridge/ops/lib")
shutil.copy(f"{HERE}/privacy_scan.sh", f"{repo}/aibridge/ops/privacy_scan.sh")
shutil.copy(f"{HERE}/lib/private_pattern.sh", f"{repo}/aibridge/ops/lib/private_pattern.sh")
private = f"{repo}/private.txt"
open(private, "w").write("Zorblaxian==>REDACTED\nregex:qq[0-9]{3}zz==>x\n")
env = {**os.environ, "PRIVATE_REPLACEMENTS": private, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}
env.pop("PRIVACY_SCAN_SKIP", None)


def git(*a):
    return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, env=env)


git("init", "-q")
git("config", "user.email", "t@example.org")
git("add", "aibridge")
git("commit", "-qm", "scanner")


def scan_staged(name, text):
    """Stage one file with `text`, scan, unstage. Returns (rc, output)."""
    p = os.path.join(repo, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(text)
    git("add", "-f", name)
    r = subprocess.run(["bash", f"{repo}/aibridge/ops/privacy_scan.sh"], capture_output=True, text=True, env=env, cwd=repo)
    git("rm", "-q", "--cached", "-f", name)
    os.remove(p)
    return r.returncode, r.stdout + r.stderr


tg_secret = "AB" + "c" * 20 + "_" + "D" * 12          # 35 chars, NOT starting with AA (the old pattern missed these)
must_block = {
    "a Telegram token not starting with AA": "token " + "123456789:" + tg_secret,
    "a Telegram token starting with AA": "8" * 10 + ":AA" + "x" * 33,
    "an OpenRouter key": "key = '" + "sk-" + "or-v1-" + "a1" * 16 + "'",
    "a HERMES_API_KEY value": "HERMES_API_KEY=" + "hk-" + "0123456789abcdef" * 3,
    "an env password with a literal value": "OPENWEBUI_ADMIN_PASSWORD=" + "Qm7rT2vX9pLs4KwZ",
    "an NVIDIA key": "nvapi-" + "Q" * 30,
    "an Argentine mobile number": "llamame al +54 9 11 " + "4567-8901",
    "a word from the private list": "hola Zorblaxian",
    "a regex from the private list": "id qq123zz",
}
for what, text in must_block.items():
    rc, out = scan_staged("notes.md", text)
    check("blocks " + what, rc == 1 and "PRIVACY" in out, out)
    check("never prints the whole value: " + what, text.split()[-1][6:] not in out or len(text.split()[-1]) <= 10, out)

must_pass = {
    "the word risk-assessment-for-the-new-release": "see the risk-assessment-for-the-new-release page",
    "an env reference, not a value": 'NVIDIA_API_KEY="$(grep -m1 NVIDIA_API_KEY stacks/x/.env | cut -d= -f2-)"',
    "an empty token line": "TELEGRAM_BOT_TOKEN=\nTELEGRAM_ALLOWED_USERS=",
    "a test fixture value": "TMDB_API_KEY=goodkey1234567890abcd",
    "a short placeholder": "HERMES_API_KEY=hk-abc",
    "a sha256 pin": "ARG X_SHA256=" + "ab12" * 16,
    "a US test phone": "+12025550100",
    "a plain id with a colon": "build 12345678:done",
}
for what, text in must_pass.items():
    rc, out = scan_staged("notes.md", text)
    check("lets through " + what, rc == 0, out)

for name in ("stacks/x/.env", "ops/ops.env", "ops/gateways.json", "ops/wake/stacks.json", "stacks/x/workdir/.starter-key",
             "stacks/x/credentials.txt", "hermes-config/state.db"):
    rc, out = scan_staged(name, "nothing secret here\n")
    check("rejects the file name " + name, rc == 1 and "must never be committed" in out, out)
for name in ("ops/gateways.json.example", "ops/wake/stacks.json.example", "docs/env.md"):
    rc, out = scan_staged(name, "nothing secret here\n")
    check("accepts the file name " + name, rc == 0, out)

r = subprocess.run(["bash", f"{repo}/aibridge/ops/privacy_scan.sh", "--push"], capture_output=True, text=True,
                   env={**env, "PRIVATE_REPLACEMENTS": f"{repo}/missing.txt"}, cwd=repo)
check("--push refuses to report clean without the private list", r.returncode == 2, r.stderr)

# Two remotes: --push REMOTE scans what THAT remote lacks, even if another remote already holds it.
repo2 = tempfile.mkdtemp()
os.makedirs(f"{repo2}/aibridge/ops/lib")
shutil.copy(f"{HERE}/privacy_scan.sh", f"{repo2}/aibridge/ops/privacy_scan.sh")
shutil.copy(f"{HERE}/lib/private_pattern.sh", f"{repo2}/aibridge/ops/lib/private_pattern.sh")


def git2(*a):
    return subprocess.run(["git", "-C", repo2, *a], capture_output=True, text=True, env=env)


def push_scan(*args):
    return subprocess.run(["bash", f"{repo2}/aibridge/ops/privacy_scan.sh", "--push", *args], capture_output=True, text=True, env=env, cwd=repo2)


git2("init", "-q", "-b", "main")
git2("config", "user.email", env["GIT_AUTHOR_EMAIL"])   # the operator's own address: only content is judged below
open(f"{repo2}/a.txt", "w").write("clean\n")
git2("add", "a.txt")
git2("commit", "-q", "-m", "clean start")
git2("update-ref", "refs/remotes/pub/main", "HEAD")
git2("update-ref", "refs/remotes/inner/main", "HEAD")
open(f"{repo2}/b.txt", "w").write("this has Zorblaxian in it\n")
git2("add", "b.txt")
git2("commit", "-q", "-m", "internal detail")
check("--push REMOTE: a commit the remote lacks is scanned", push_scan("pub").returncode == 1)
git2("update-ref", "refs/remotes/inner/main", "HEAD")
check("--push REMOTE: a commit only the OTHER remote holds is still scanned for the public one", push_scan("pub").returncode == 1)
check("--push REMOTE: nothing new for that remote, nothing to report", push_scan("inner").returncode == 0)
check("--push REMOTE: a remote name nobody knows scans the whole history", push_scan("nobody").returncode == 1)
# the pushed commits are scanned, not the checked-out ones
dirty = subprocess.run(["git", "-C", repo2, "rev-parse", "HEAD"], capture_output=True, text=True, env=env).stdout.strip()
git2("checkout", "-q", "--orphan", "other")
git2("rm", "-q", "-r", "-f", "--cached", ".")
git2("commit", "-q", "--allow-empty", "-m", "clean branch")
clean = subprocess.run(["git", "-C", repo2, "rev-parse", "HEAD"], capture_output=True, text=True, env=env).stdout.strip()
check("--push REMOTE SHA: a dirty commit pushed from a clean checkout is caught", push_scan("pub", dirty).returncode == 1)
check("--push REMOTE SHA: a clean pushed commit passes", push_scan("pub", clean).returncode == 0)
git2("checkout", "-q", "-f", "main")
check("--push REMOTE SHA: a clean pushed commit passes from a dirty checkout", push_scan("pub", clean).returncode == 0)


def rev():
    return subprocess.run(["git", "-C", repo2, "rev-parse", "HEAD"], capture_output=True, text=True, env=env).stdout.strip()


def fresh(branch):
    """A branch at the clean start, which both remotes hold."""
    git2("checkout", "-q", "-f", "-B", branch, "pub/main")


fresh("side")
open(f"{repo2}/s.txt", "w").write("side\n")
git2("add", "s.txt")
git2("commit", "-q", "-m", "side work")
fresh("merger")
open(f"{repo2}/m.txt", "w").write("main\n")
git2("add", "m.txt")
git2("commit", "-q", "-m", "main work")
git2("merge", "-q", "--no-ff", "--no-commit", "side")
check("a clean merge passes before the addition", push_scan("pub", "side", "HEAD").returncode == 0)
open(f"{repo2}/evil.txt", "w").write("Zorblaxian only in the merge\n")
git2("add", "evil.txt")
git2("commit", "-q", "-m", "merge")
r = push_scan("pub", rev())
check("--push: what a merge commit adds on its own is scanned", r.returncode == 1 and "commits to push" in r.stderr, r.stderr)
r = subprocess.run(["bash", f"{repo2}/aibridge/ops/privacy_scan.sh", "--history"], capture_output=True, text=True, env=env, cwd=repo2)
check("--history: the same", r.returncode == 1, r.stderr)

for what, path, message, extra, expect in (
        ("a private word in the commit message", "n.txt", "about Zorblaxian", {}, "commit messages to push"),
        ("a file that must never be committed", "auth.json", "add", {}, "must never be committed"),
        ("somebody else's address as author", "n.txt", "add", {"GIT_AUTHOR_EMAIL": "other@example.net"}, "of somebody else")):
    fresh("push-check")
    open(f"{repo2}/{path}", "w").write("plain\n")
    git2("add", "-f", path)
    subprocess.run(["git", "-C", repo2, "commit", "-q", "-m", message], capture_output=True, env={**env, **extra})
    r = push_scan("pub", rev())
    check("--push: " + what, r.returncode == 1 and expect in r.stderr, r.stderr)

git2("checkout", "-q", "-f", "main")
check("--push REMOTE none: nothing is sent, a dirty checkout does not block it", push_scan("pub", "none").returncode == 0)

# The installed pre-push hook scans with its own copy, so a worktree whose scanner is older cannot wave a push through.
fresh("installed")
shutil.copy(f"{HERE}/pre_push_guard.sh", f"{repo2}/aibridge/ops/pre_push_guard.sh")
subprocess.run(["bash", f"{repo2}/aibridge/ops/privacy_scan.sh", "--install"], capture_output=True, env=env, cwd=repo2)
open(f"{repo2}/aibridge/ops/privacy_scan.sh", "w").write("#!/bin/sh\nexit 0\n")
r = subprocess.run(["sh", f"{repo2}/.git/hooks/pre-push", "pub", "git@example.test:o/r.git"], cwd=repo2, capture_output=True, text=True,
                   env={**env, "GUARD_SELFTESTS": "true"}, input=f"refs/heads/main {dirty} refs/heads/main {'0' * 40}\n")
check("the installed hook does not use the checkout's scanner", r.returncode == 1 and "PRIVACY" in r.stderr, r.stderr)
r = subprocess.run(["bash", f"{repo2}/.git/hooks/scan/privacy_scan.sh", "--tree"], capture_output=True, text=True,
                   env={**env, "PRIVATE_REPLACEMENTS": f"{repo2}/missing.txt"}, cwd=repo2)
check("--tree refuses to report clean without the private list", r.returncode == 2, r.stderr)
shutil.rmtree(repo2)

shutil.rmtree(repo)
print("\n%s" % ("all passed" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
