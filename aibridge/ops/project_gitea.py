#!/usr/bin/env python3
"""Where ops/project_publish.py gets a project from when it has a "gitea" block: a branch on a Gitea server, fetched into the
publisher's OWN bare repository (the project's working checkout, its local branches and its git settings play no part), and,
with "approved_by", only commits that reached the branch through pull requests that login approved.

  "gitea": {"url": "http://<gitea>:3000", "repo": "owner/name", "branch": "release",
            "token_file": "~/.config/bridgeai/<name>.token",   read access to that repository only; mode 600, one line
            "approved_by": "<login>",                          optional; needs "approved_from"
            "approved_from": "<40-hex commit>"}                the starting point: it and everything before it are accepted

What counts as approved: walking the branch back from its tip to "approved_from", every step is what one pull request into the
branch brought (a merge commit, a fast-forward or rebased copies of its commits), where
  - the login's last APPROVED / REQUEST_CHANGES review is APPROVED (not dismissed) on exactly the head that was merged;
  - it was given after the previous pull request was merged: nothing entered the branch between the approval and this merge, so
    the diff that was reviewed is the change that landed (two stacked pull requests could otherwise undo each other unseen);
  - the pull request's diff (from its merge base, as Gitea shows it) starts where the merge really starts;
  - there is a single merge base, and the result is exactly what "git merge-tree" gives for the branch and that head.
A direct push, a squash merge, a commit pushed after the approval or a rewritten history is not approved. Once something was
published, the branch may only move forward from it (undo with a revert in a pull request).

So: APPROVE EACH PULL REQUEST RIGHT BEFORE MERGING IT. One that was approved before another was merged needs a new Approve. If
something got merged unapproved, nothing after it goes out until the operator has looked at the branch and moved "approved_from"
to its current tip.

Gitea lets an administrator merge without any review, hence this check; protect the branch (no push, no force push): an
administrator who removes the protection, rewinds the branch and merges, or a pull request whose target was changed to this
branch after its approval, is not caught here.
"""
import datetime, json, os, re, shlex, shutil, stat, subprocess, urllib.error, urllib.request

KEYS = {"url", "repo", "branch", "token_file", "approved_by", "approved_from"}
PAGE, MAX_PAGES, TIMEOUT, MAX_ANSWER = 50, 40, 20, 8_000_000


class Problem(ValueError):
    """A setting or a server answer that stops the project; the text holds no secret and goes into the alert."""


def settings(name, g, extra):
    """The block, checked. Anything doubtful is an error: a misspelt "approved_by" must not mean "no approval needed"."""
    if not isinstance(g, dict) or set(g) - KEYS:
        raise Problem(f"\"gitea\" has unknown keys: {', '.join(sorted(set(g) - KEYS)) if isinstance(g, dict) else g!r}")
    for k, pat in (("url", r"https?://[^\s@?#]+"), ("repo", r"[\w.][\w.-]*/[\w.][\w.-]*"), ("branch", r"\w[\w./-]*")):
        if not re.fullmatch(pat, str(g.get(k, ""))):
            raise Problem(f"\"gitea\".{k} is missing or not usable")
    if not re.fullmatch(r"\w[\w.-]*", name):
        raise Problem("the project name cannot be used as a folder name")
    if not g.get("token_file"):
        raise Problem("\"gitea\".token_file is missing")
    if ("approved_by" in g) != ("approved_from" in g):
        raise Problem("\"gitea\".approved_by and \"gitea\".approved_from go together")
    if "approved_by" in g:
        if not str(g["approved_by"]).strip():
            raise Problem("\"gitea\".approved_by is empty")
        if not re.fullmatch(r"[0-9a-f]{40}", str(g["approved_from"])):
            raise Problem("\"gitea\".approved_from must be a full 40-character commit id")
        if extra:
            raise Problem("\"extra\" files come from a working folder and nobody approves them: version them in the project "
                             "and remove \"extra\"")
    return dict(g, url=g["url"].rstrip("/"), token_file=os.path.expanduser(g["token_file"]))


def token(s):
    try:
        st = os.stat(s["token_file"])
        if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077:
            raise Problem("the token file must be a regular file with mode 600")
        value = open(s["token_file"]).read().strip()
    except OSError:
        raise Problem("the token file cannot be read") from None
    if not re.fullmatch(r"\S+", value):
        raise Problem("the token file must hold one token")
    return value


def git(repo, *a, env=None, check=True):
    env = dict(env or os.environ, GIT_NO_REPLACE_OBJECTS="1")
    return subprocess.run(["git", "-C", repo, *a], capture_output=True, text=True, env=env, check=check, timeout=300)


def fetch(name, s, folder):
    """(bare repository, ref) holding the branch as Gitea has it now. The token reaches git through a credential helper that
    reads the file: it is never on a command line, in the repository or in a URL."""
    token(s)                                                       # fails early, with a clear reason
    repo = os.path.join(folder, name + ".git")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "SSH_ASKPASS"}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    os.makedirs(folder, mode=0o700, exist_ok=True)
    helper = ("!f() { test \"$1\" = get || return 0; echo username=token; printf 'password=%s\\n' \"$(cat "
              + shlex.quote(s["token_file"]) + ")\"; }; f")
    ref = "refs/bridgeai/release"
    # what each review approved: after a rebase merge the reviewed commits are on the pull request's ref, not on the branch
    heads = ["+refs/pull/*/head:refs/bridgeai/pull/*"] if "approved_by" in s else []
    for again in (True, False):
        subprocess.run(["git", "init", "-q", "--bare", repo], check=True, env=env, capture_output=True)   # harmless if there
        try:
            git(repo, "-c", "credential.helper=", "-c", "credential.helper=" + helper, "-c", "http.followRedirects=false",
                "-c", "fetch.fsckObjects=true", "fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules",
                f"{s['url']}/{s['repo']}.git", f"+refs/heads/{s['branch']}:{ref}", *heads, env=env)
            return repo, ref
        except subprocess.CalledProcessError as e:
            if not again or not re.search(r"\.lock|not a git repository|corrupt", e.stderr or ""):
                raise
            shutil.rmtree(repo)                                    # a cut run left it broken; it is only a copy


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                                                # a redirect would carry the token somewhere else


def pages(s, path):
    """Every item of a paged Gitea API list (GET only)."""
    opener, key = urllib.request.build_opener(_NoRedirect), token(s)
    for n in range(1, MAX_PAGES + 1):
        url = f"{s['url']}/api/v1/repos/{s['repo']}/{path}{'&' if '?' in path else '?'}limit={PAGE}&page={n}"
        req = urllib.request.Request(url, headers={"Authorization": "token " + key, "Accept": "application/json"})
        with opener.open(req, timeout=TIMEOUT) as r:
            raw = r.read(MAX_ANSWER + 1)
        if len(raw) > MAX_ANSWER:
            raise Problem("Gitea's answer is too large")
        items = json.loads(raw)
        if not isinstance(items, list):
            raise Problem("Gitea's answer is not a list")
        if not items:
            return
        yield from items
    raise Problem("Gitea's list does not end")                  # never judge from a partial list


def descends(repo, ancestor, commit):
    return not git(repo, "merge-base", "--is-ancestor", ancestor, commit, check=False).returncode


def parents_of(repo, commit):
    return git(repo, "rev-list", "--parents", "-n", "1", commit).stdout.split()[1:]


def signature(repo, commit):
    """What a rebase keeps of a commit: author, message and the exact change."""
    meta = git(repo, "show", "-s", "--format=%an%x00%ae%x00%B", commit).stdout
    patch = git(repo, "diff-tree", "-p", "-r", "--root", "--no-commit-id", "--full-index", "--binary", commit).stdout
    ident = subprocess.run(["git", "-C", repo, "patch-id", "--verbatim"], input=patch, capture_output=True, text=True,
                           check=True).stdout.split()[:1]
    return meta, tuple(ident)


def when(text):
    return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def approved_step(s, repo, at, pr, merged, pending):
    """(what the branch was before, the commits the step added) if "at" is exactly the approved pull request landed there."""
    said = [r for r in pages(s, f"pulls/{int(pr['number'])}/reviews")
            if (r.get("user") or {}).get("login") == s["approved_by"] and r.get("state") in ("APPROVED", "REQUEST_CHANGES")]
    last = max(said, key=lambda r: r.get("id", 0), default={})   # the last word counts; a dismissed one revives nothing
    head, base = str(last.get("commit_id")), str(pr.get("merge_base"))
    if last.get("state") != "APPROVED" or last.get("dismissed") or not all(re.fullmatch(r"[0-9a-f]{40}", x) for x in (head, base)):
        return None
    held = git(repo, "rev-list", head, "^" + base, check=False)
    if held.returncode:
        return None
    held, parents = set(held.stdout.split()), parents_of(repo, at)
    if len(parents) == 2 and parents[1] == head:                 # a merge commit of exactly that head
        prev = parents[0]
        added = set(git(repo, "rev-list", at, "^" + prev).stdout.split())
    else:                                                        # fast-forward, or rebased copies
        copies = {signature(repo, c) for c in held if len(parents_of(repo, c)) < 2}
        prev, added = at, set()
        while prev and prev in pending and (prev == at or prev not in merged):      # stops where another pull request landed
            p = parents_of(repo, prev)
            if len(p) > 1 or not (prev in held or signature(repo, prev) in copies):
                break
            added.add(prev)
            prev = p[0] if p else None
        if at not in added or not prev:
            return None
    before = merged.get(prev, [])
    if before and when(last.get("submitted_at")) <= min(when(x.get("merged_at")) for x in before):
        return None                                              # approved before the branch changed: not the diff that landed
    common = git(repo, "merge-base", "--all", prev, head, check=False).stdout.split()
    if len(common) != 1:
        return None                                              # crossed history: the diff shown does not say what the merge does
    if base not in (prev, common[0]):
        return None                                              # Gitea shows the diff from a point that is not what was merged onto
    auto = git(repo, "merge-tree", "--write-tree", prev, head, check=False)
    if auto.returncode or auto.stdout.split()[0] != git(repo, "rev-parse", at + "^{tree}").stdout.strip():
        return None                                              # something in the result that the pull request did not hold
    return prev, added


def unapproved(s, repo, head):
    """[] = head may go out. Otherwise the commits from "approved_from" that are not explained, the one where it breaks first."""
    base = s["approved_from"]
    # the walk compares commit ids: a branch name or a short id would match nothing and pass without being judged
    head = git(repo, "rev-parse", "--verify", head + "^{commit}").stdout.strip()
    if not descends(repo, base, head):
        raise Problem("the branch does not contain \"approved_from\": its history was rewritten, or the setting is wrong")
    todo = git(repo, "rev-list", head, "^" + base).stdout.split()
    if not todo:
        return []
    merged = {}                                                  # the commit a pull request left on the branch -> pull requests
    for pr in pages(s, "pulls?state=closed"):
        if pr.get("merged") and (pr.get("base") or {}).get("ref") == s["branch"]:
            merged.setdefault(pr.get("merge_commit_sha"), []).append(pr)
    pending, at = set(todo), head
    while at in pending:
        for pr in merged.get(at, []):
            step = approved_step(s, repo, at, pr, merged, pending)
            if step:
                break
        else:
            below = git(repo, "rev-list", at, "^" + base).stdout.split()
            return [at] + [c for c in below if c != at]          # from here down nothing is explained
        at, added = step
        pending -= added
    return sorted(pending)                                      # anything the walk did not reach is not explained
