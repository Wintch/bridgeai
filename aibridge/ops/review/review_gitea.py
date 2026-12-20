#!/usr/bin/env python3
"""Gitea side of the code reviewer: a small API client and the text of the review comment. Standard library only.

The client can do exactly six things on one Gitea (the address from the config, nothing else): list open pull requests, open one (so that the
comments have a place), list the comments of one, create or edit a comment, and set a commit status. It never follows a redirect (the token would go with it), never reads more than
1 MB of answer, and has no method that merges, approves, pushes or deletes. Paths and methods are checked against an allow list before
anything is sent. The token is sent only in the Authorization header and is never part of an error message or a log line.

The comment is a "sticky" one: the first review of a branch creates it, the next ones edit it, so a pull request carries one comment per
reviewer (per model), not one per push. Only a comment written by the configured account is ever edited.
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,38}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\Z")
SHA_RE = re.compile(r"^[0-9a-f]{40}\Z")
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}\Z")
MARKER_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,60}\Z")
MAX_ANSWER = 1024 * 1024
MAX_COMMENT = 20000
MAX_ITEMS = 8          # findings listed per check: the reviewer is read by an agent and has to be short
PAGE = 50
MAX_PAGES = 5

# method, path pattern (after /api/v1): the only calls this client makes
ALLOWED = [
    ("GET", re.compile(r"^/repos/[^/]+/[^/]+/pulls$")),
    ("GET", re.compile(r"^/repos/[^/]+/[^/]+/issues/[0-9]{1,9}/comments$")),
    ("POST", re.compile(r"^/repos/[^/]+/[^/]+/issues/[0-9]{1,9}/comments$")),
    ("POST", re.compile(r"^/repos/[^/]+/[^/]+/pulls$")),               # opens a pull request (never merges one: no /merge path is allowed)
    ("PATCH", re.compile(r"^/repos/[^/]+/[^/]+/issues/comments/[0-9]{1,12}$")),
    ("POST", re.compile(r"^/repos/[^/]+/[^/]+/statuses/[0-9a-f]{40}$")),
]
STATE_OF = {"pass": "success", "warn": "success", "fail": "failure", "received": "pending", "error": "error"}
WORD_OF = {"pass": "PASS", "warn": "WARN", "fail": "FAIL", "info": "INFO", "received": "RECEIVED", "error": "ERROR"}
MARK_OF = {"pass": "✅", "warn": "⚠️", "fail": "❌", "info": "ℹ️", "received": "⏳", "error": "❌"}


class GiteaError(Exception):
    """An API call that did not work. Carries the HTTP status (0 when there was none) and never any text from the answer."""

    def __init__(self, status, what):
        super().__init__(f"{what}: {status or 'no answer'}")
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


class Gitea:
    def __init__(self, base, token, account, timeout=10, opener=None):
        if not re.match(r"^https?://[^/\s]+$", base or ""):
            raise ValueError("the Gitea address must be http(s)://host[:port] with no path")
        if not token or not account:
            raise ValueError("token and account are required")
        self.base = base.rstrip("/") + "/api/v1"
        self._token = token
        self.account = account.lower()
        self.timeout = timeout
        self._opener = opener or urllib.request.build_opener(_NoRedirect)

    def __repr__(self):
        return f"Gitea({self.base!r}, account={self.account!r})"

    def _call(self, method, path, body=None, query=None):
        if not any(m == method and p.match(path) for m, p in ALLOWED):
            raise GiteaError(0, "call not allowed")
        url = self.base + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", "token " + self._token)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(req, timeout=self.timeout) as r:
                raw = r.read(MAX_ANSWER + 1)
        except urllib.error.HTTPError as e:
            raise GiteaError(e.code, "Gitea refused") from None
        except (urllib.error.URLError, OSError, ValueError):
            raise GiteaError(0, "Gitea not reachable") from None
        if len(raw) > MAX_ANSWER:
            raise GiteaError(0, "answer too large")
        try:
            return json.loads(raw.decode("utf-8")) if raw.strip() else None
        except ValueError:
            raise GiteaError(0, "answer is not JSON") from None

    def _pages(self, path, query=None):
        for page in range(1, MAX_PAGES + 1):
            got = self._call("GET", path, query={**(query or {}), "page": page, "limit": PAGE})
            if not isinstance(got, list):
                raise GiteaError(0, "unexpected answer")
            if not got:
                return
            yield from got
        raise GiteaError(0, "too many pages")   # never guess from a partial list: a duplicate comment is worse than a failed post

    def find_pr(self, repo, branch):
        """Number of the open pull request whose head is `branch` of THIS repository (a fork's branch of the same name does not count; the
        list has no head filter), or None."""
        _check_repo(repo)
        for pr in self._pages(f"/repos/{repo}/pulls", {"state": "open"}):
            if not isinstance(pr, dict):
                continue
            head = pr.get("head") or {}
            head_repo = str((head.get("repo") or {}).get("full_name") or "")
            if head.get("ref") == branch and head_repo.lower() == repo.lower() and isinstance(pr.get("number"), int):
                return pr["number"]
        return None

    def open_pr(self, repo, head, base, title, body):
        """Open a pull request from branch `head` into `base` of the SAME repository and return its number (None when Gitea does not say). Gitea refuses
        with 4xx when the branches do not differ or one is already open: that is a GiteaError for the caller to treat as "no pull request"."""
        _check_repo(repo)
        for name in (head, base):
            if not BRANCH_RE.match(name or ""):
                raise ValueError("bad branch name")
        if head == base:
            raise ValueError("head and base are the same branch")
        made = self._call("POST", f"/repos/{repo}/pulls", {"head": head, "base": base, "title": _clean(title, 200), "body": _clean(body, 1000)})
        number = (made or {}).get("number")
        return number if isinstance(number, int) and number > 0 else None

    def upsert_comment(self, repo, number, marker, body):
        """Create the comment carrying `marker`, or edit the one of this account that already has it. Returns ("created"|"updated", id)."""
        _check_repo(repo)
        if not MARKER_RE.match(marker):
            raise ValueError("bad marker")
        tag = f"<!-- {marker} -->"
        if tag not in body:
            raise ValueError("the body must carry its marker")
        for c in self._pages(f"/repos/{repo}/issues/{int(number)}/comments"):
            if isinstance(c, dict) and tag in (c.get("body") or "")[:200] and ((c.get("user") or {}).get("login") or "").lower() == self.account and isinstance(c.get("id"), int):
                self._call("PATCH", f"/repos/{repo}/issues/comments/{c['id']}", {"body": body})
                return "updated", c["id"]
        made = self._call("POST", f"/repos/{repo}/issues/{int(number)}/comments", {"body": body})
        return "created", (made or {}).get("id")

    def set_status(self, repo, sha, state, context, description, target_url=None):
        _check_repo(repo)
        if not SHA_RE.match(sha):
            raise ValueError("bad sha")
        if state not in ("pending", "success", "failure", "error"):
            raise ValueError("bad state")
        body = {"state": state, "context": context[:60], "description": description[:140]}
        if target_url:
            body["target_url"] = target_url
        self._call("POST", f"/repos/{repo}/statuses/{sha}", body)


def _check_repo(repo):
    if not REPO_RE.match(repo or ""):
        raise ValueError("bad repository name")


def overall(sections):
    """pass, warn or fail from the sections; "received" when none has run a check yet."""
    st = [s.get("status") for s in sections]
    if "error" in st:
        return "error"
    if "fail" in st:
        return "fail"
    if "warn" in st:
        return "warn"
    if "pass" in st:
        return "pass"
    return "received"


_DEFANG = str.maketrans({"<": "‹", ">": "›", "[": "(", "]": ")", "!": "\u00a1", "@": "＠", "#": "＃", "&": "+", "\\": "/", "|": "/", "`": "'"})


def _clean(text, n):
    """One line of plain text, cut at n: no control characters, and nothing Gitea would turn into markup. Links, images, HTML tags, @mentions,
    #references, bare addresses and table breaks are all defused (the characters are swapped for look-alikes), so a text taken from a
    repository can never become a clickable link, a notification or a heading in the bot's comment."""
    t = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text)).translate(_DEFANG)
    t = re.sub(r"(?i)(\w)://", r"\1 ://", t)
    t = re.sub(r"(?i)\bwww\.", "www .", t).strip()
    return t if len(t) <= n else t[: n - 1] + "…"


def render(marker, branch, sha, sections, reviewer="checks", took_s=None):
    """The comment, in English, short and aimed at an agent: a headline, one line per check, a few findings under each. Plain data only:
    whatever a check or a model produced is cleaned to one line and cut, so it cannot add headings, links or HTML."""
    status = overall(sections)
    head = f"{MARK_OF[status]} **Code review: {WORD_OF[status]}**"
    meta = f"`{_clean(reviewer, 60)}` · branch `{_clean(branch, 100)}` · commit `{sha[:10]}`" + (f" · {took_s:.0f}s" if took_s is not None else "")
    lines = [f"<!-- {marker} -->", head, "", meta, "", "| Check | Result | Detail |", "|---|---|---|"]
    for s in sections:
        lines.append(f"| {_clean(s.get('name', '?'), 60)} | {MARK_OF.get(s.get('status'), '')} {WORD_OF.get(s.get('status'), '?')} | {_clean(s.get('detail', ''), 200)} |")
    for s in sections:
        items = [i for i in (s.get("items") or []) if str(i).strip()]
        if not items:
            continue
        lines += ["", f"**{_clean(s.get('name', '?'), 60)}**"]
        lines += [f"- {_clean(i, 300)}" for i in items[:MAX_ITEMS]]
        if len(items) > MAX_ITEMS:
            lines.append(f"- … and {len(items) - MAX_ITEMS} more")
    text = "\n".join(lines)
    return text if len(text) <= MAX_COMMENT else text[: MAX_COMMENT - 40] + "\n\n(comment cut: too long)"
