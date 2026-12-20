#!/usr/bin/env python3
"""Offline test of ops/lib/repo_cfg.sh (the repository config guard of ops/run_selftests.sh): a change to core.bare, core.worktree,
core.hooksPath, user.*, a remote URL or an include changes the fingerprint; a new branch or worktree entry, a fetch refspec or a
reordered file does not. Works on throwaway config files only, never on the real repository."""
import os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "lib", "repo_cfg.sh")
FAIL = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAIL.append(name)


BASE = """[core]
\trepositoryformatversion = 0
\tbare = false
\tlogallrefupdates = true
[user]
\tname = Test Person
\temail = test@example.invalid
[remote "origin"]
\turl = https://example.invalid/repo.git
\tfetch = +refs/heads/*:refs/remotes/origin/*
[branch "main"]
\tremote = origin
\tmerge = refs/heads/main
"""
REMOTE = '[remote "origin"]\n\turl = https://example.invalid/repo.git\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
assert REMOTE in BASE

d = tempfile.mkdtemp(prefix="repo-cfg-selftest-")
try:
    cfg = os.path.join(d, "config")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["HOME"] = d                                          # no user or system config can leak in

    def fp(text):
        open(cfg, "w").write(text)
        r = subprocess.run(["bash", "-c", '. "$1"; repo_cfg_sum "$2"', "-", LIB, cfg], capture_output=True, text=True, env=env)
        return r.stdout.strip()

    base = fp(BASE)
    check("a fingerprint is printed", len(base), 64)
    check("the same file gives the same fingerprint", fp(BASE), base)
    ignored = {
        "a new branch section": BASE + '[branch "feat/x"]\n\tremote = origin\n\tmerge = refs/heads/feat/x\n',
        "a branch removed": BASE.replace('[branch "main"]\n\tremote = origin\n\tmerge = refs/heads/main\n', ""),
        "a worktree-style section": BASE + '[worktree]\n\tguessRemote = true\n',
        "a fetch refspec added": BASE.replace("\tfetch = +refs/heads/*:refs/remotes/origin/*\n",
                                              "\tfetch = +refs/heads/*:refs/remotes/origin/*\n\tfetch = +refs/tags/x:refs/tags/x\n"),
        "sections in another order": REMOTE + BASE.replace(REMOTE, ""),
    }
    for name, text in ignored.items():
        check("ignored: " + name, fp(text), base)
    caught = {
        "core.bare = true": BASE.replace("bare = false", "bare = true"),
        "core.worktree set": BASE.replace("[user]", "\tworktree = /elsewhere\n[user]"),
        "core.hooksPath set": BASE.replace("[user]", "\thooksPath = /tmp/hooks\n[user]"),
        "user.email changed": BASE.replace("test@example.invalid", "other@example.invalid"),
        "user.name removed": BASE.replace("\tname = Test Person\n", ""),
        "remote url changed": BASE.replace("https://example.invalid/repo.git", "https://other.invalid/repo.git"),
        "a pushurl added": BASE.replace("\tfetch =", "\tpushurl = https://other.invalid/x.git\n\tfetch ="),
        "a new remote": BASE + '[remote "evil"]\n\turl = https://other.invalid/x.git\n',
        "an include added": BASE + "[include]\n\tpath = /tmp/x.inc\n",
        "an includeIf added": BASE + '[includeIf "gitdir:/x/"]\n\tpath = /tmp/x.inc\n',
        "an extension turned on": BASE + "[extensions]\n\tworktreeConfig = true\n",
    }
    for name, text in caught.items():
        check("caught: " + name, fp(text) != base, True)
    runner = open(os.path.join(HERE, "run_selftests.sh")).read()
    check("run_selftests.sh uses the guard before and after the run", (runner.count("repo_cfg_sum"), "lib/repo_cfg.sh" in runner), (2, True))
finally:
    shutil.rmtree(d, ignore_errors=True)

print("FAILED: " + ", ".join(FAIL) if FAIL else "all repo config guard tests passed")
sys.exit(1 if FAIL else 0)
