#!/usr/bin/env python3
"""review_hook.py + review_gitea.py against a fake Gitea (a local HTTP server that records every call). No network, no real Gitea.

Checked: the signature is verified before anything is parsed; only push / pull_request of listed repositories and branches are queued; a deleted
branch, a fork, an action of the review account itself and a replay are dropped; a burst of pushes is ONE review of the latest commit after the quiet
time; the sticky comment is created once and edited afterwards (never a second one, never someone else's comment); the commit status is set; with no
pull request nothing is commented; a Gitea that fails is retried once and then only logged; a newer push supersedes a running review; the hold file
exists while work is queued; the token never appears in a log line, an error, the store or a repr; redirects are not followed; the client refuses
any call outside its five; the comment is short, English, one line per check and cannot be turned into markup by a check's text; the config is
refused when it is loose, weak or incomplete. Run:  python3 -I ops/review/review_hook_selftest.py
"""
import contextlib
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import review_gitea as G   # noqa: E402
import review_hook as H    # noqa: E402

fails = []
REAL = sys.stdout      # the checks print here even while a block captures the receiver's log lines
TOKEN = "tok-" + "A1b2C3d4" * 6
SECRET = "s" * 40
ACCOUNT = "review-bot"
SHA1, SHA2, SHA3 = "1" * 40, "2" * 40, "3" * 40


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""), file=REAL)
    if not ok:
        fails.append(name)


class Fake:
    """A Gitea that remembers: pulls, comments {number: [..]}, statuses, and every request it saw."""

    def __init__(self):
        self.calls, self.pulls, self.comments, self.statuses = [], [], {}, []
        self.next_id, self.mode, self.pr_mode = 100, "ok", "ok"
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n)) if n else None
                path = self.path.split("?")[0]
                fake.calls.append({"method": self.command, "path": path, "query": self.path.partition("?")[2], "auth": self.headers.get("Authorization"), "body": body})
                if fake.mode == "fail":
                    return self._send(500, {"message": "boom with a secret " + TOKEN})
                if fake.mode == "redirect":
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1:1/steal")
                    self.end_headers()
                    return
                parts = path.split("/")
                q = dict(x.split("=") for x in self.path.partition("?")[2].split("&") if "=" in x)
                lo = (int(q.get("page", 1)) - 1) * int(q.get("limit", 50))
                if self.command == "GET" and path.endswith("/pulls"):
                    return self._send(200, fake.pulls[lo:lo + int(q.get("limit", 50))])
                if self.command == "GET" and path.endswith("/comments"):
                    return self._send(200, fake.comments.get(int(parts[-2]), [])[lo:lo + int(q.get("limit", 50))])
                if self.command == "POST" and path.endswith("/pulls"):
                    if fake.pr_mode == "no-diff":
                        return self._send(422, {"message": "no changes between the two branches"})
                    fake.next_id += 1
                    fake.pulls.append({"number": fake.next_id, "head": {"ref": body["head"], "repo": {"full_name": "org/site"}}, "title": body["title"], "body": body["body"]})
                    return self._send(201, {"number": fake.next_id})
                if self.command == "POST" and path.endswith("/comments"):
                    fake.next_id += 1
                    c = {"id": fake.next_id, "body": body["body"], "user": {"login": ACCOUNT}}
                    fake.comments.setdefault(int(parts[-2]), []).append(c)
                    return self._send(201, c)
                if self.command == "PATCH" and "/issues/comments/" in path:
                    for cs in fake.comments.values():
                        for c in cs:
                            if c["id"] == int(parts[-1]):
                                c["body"] = body["body"]
                                return self._send(200, c)
                    return self._send(404, {})
                if self.command == "POST" and "/statuses/" in path:
                    fake.statuses.append({"sha": parts[-1], **body})
                    return self._send(201, {})
                self._send(404, {})

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = do_PATCH = do_DELETE = _go

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def writes(self):
        return [c for c in self.calls if c["method"] != "GET"]


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


def sign(body):
    return hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


_n = [0]


def push(repo="org/site", ref="refs/heads/dev", after=SHA1, sender="alice", n=None, **kw):
    """A push payload. Every call has a different body (the counter `n`), so two calls are never taken for a replay unless the same n is given."""
    _n[0] += 1
    p = {"ref": ref, "before": SHA3, "after": after, "repository": {"full_name": repo}, "sender": {"login": sender}, "commits": [], "n": _n[0] if n is None else n}
    p.update(kw)
    return p


def deliver(rec, payload, event="push", delivery=None, sig=None, path="/gitea", raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    h = {"X-Gitea-Event": event, "X-Gitea-Signature": sign(body) if sig is None else sig}
    if delivery:
        h["X-Gitea-Delivery"] = delivery
    return rec.handle(path, h, body)


tmp = tempfile.mkdtemp(prefix="review-selftest-")
fake = Fake()
clock = Clock()
store = os.path.join(tmp, "out", "reviews.jsonl")
hold = os.path.join(tmp, "review.hold")
cfg = {"secret": SECRET, "token": TOKEN, "gitea": fake.url, "account": ACCOUNT, "repos": ["org/*"], "branches": ["dev", "dev/*"], "quiet_seconds": 90,
       "store": store, "hold_file": hold, "bind": "127.0.0.1:0"}
out = io.StringIO()
with contextlib.redirect_stdout(out):
    rec = H.Receiver(cfg, now=clock)

    # ---- the signature comes first --------------------------------------------------------------------------------------------
    check("no signature: 401 and nothing queued", deliver(rec, push(), sig="") == (401, "bad-signature") and not rec.jobs)
    check("wrong signature: 401", deliver(rec, push(), sig="0" * 64)[0] == 401)
    check("unsigned invalid JSON is 401 (the signature is checked first)", deliver(rec, None, raw=b"{not json", sig="")[0] == 401)
    body = b"{not json"
    check("signed invalid JSON: 400", rec.handle("/gitea", {"X-Gitea-Event": "push", "X-Gitea-Signature": sign(body)}, body)[0] == 400)
    check("signed JSON that is not an object: 400", rec.handle("/gitea", {"X-Gitea-Event": "push", "X-Gitea-Signature": sign(b"[1]")}, b"[1]")[0] == 400)
    check("another path: 404", deliver(rec, push(), path="/other")[0] == 404)

    # ---- what is queued -------------------------------------------------------------------------------------------------------
    check("push to dev of a listed repo: queued", deliver(rec, push(n=500), delivery="d-0000001")[1] == "queued" and ("org/site", "dev") in rec.jobs)
    check("the hold file exists while work is queued", os.path.exists(hold))
    check("the same body again (another delivery id): duplicate", deliver(rec, push(n=500), delivery="d-0000002")[1] == "duplicate")
    check("the same delivery id with another body: duplicate", deliver(rec, push(after=SHA2), delivery="d-0000001")[1] == "duplicate")
    rec2 = H.Receiver(dict(cfg, hold_file=None, ignore_own=True), now=clock)
    for name, payload, ev, why in [
        ("other repo", push(repo="elsewhere/site"), "push", "ignored-repo"),
        ("other branch", push(ref="refs/heads/main"), "push", "ignored-branch"),
        ("a tag", push(ref="refs/tags/v1"), "push", "ignored-ref"),
        ("a deleted branch (zero sha)", push(after="0" * 40), "push", "ignored-delete"),
        ("the review account's own push", push(sender="Review-Bot"), "push", "ignored-own"),
        ("a bad sha", push(after="xyz"), "push", "bad-fields"),
        ("a bad branch name", push(ref="refs/heads/dev/../x y"), "push", "bad-fields"),
        ("an issue event", {"action": "opened"}, "issues", "ignored-event"),
        ("a closed pull request", {"action": "closed", "repository": {"full_name": "org/site"}}, "pull_request", "ignored-action"),
    ]:
        check(f"ignored: {name}", deliver(rec2, payload, event=ev)[1] == why, str(deliver(rec2, payload, event=ev)))
    pr_event = {"action": "synchronized", "repository": {"full_name": "org/site"}, "sender": {"login": "alice"},
                "pull_request": {"number": 7, "head": {"ref": "dev", "sha": SHA2, "repo": {"full_name": "org/site"}}, "base": {"ref": "main"}}}
    check("pull request synchronized from the same repo: queued with its number", deliver(rec2, pr_event, event="pull_request")[1] == "queued" and rec2.jobs[("org/site", "dev")]["pr"] == 7)
    fork = json.loads(json.dumps(pr_event))
    fork["pull_request"]["head"]["repo"]["full_name"] = "stranger/site"
    check("a pull request from a fork is not reviewed", deliver(rec2, fork, event="pull_request")[1] == "ignored-fork")

    # ---- the quiet time and the burst -----------------------------------------------------------------------------------------
    clock.t += 60
    deliver(rec, push(after=SHA2), delivery="d-0000003")
    clock.t += 60                                                # 120 s after the first push, 60 s after the second
    check("before the quiet time nothing runs", rec.tick() == 0 and not fake.writes())
    clock.t += 31
    check("a burst of pushes is one review", rec.tick() == 1)
    check("the hold file is gone when the queue is empty", not os.path.exists(hold))
    check("with no open pull request: no comment, one status", [c for c in fake.calls if c["path"].endswith("/comments")] == [] and len(fake.statuses) == 1)
    check("the status is for the LATEST commit, pending (received), with the context", fake.statuses[0]["sha"] == SHA2 and fake.statuses[0]["state"] == "pending"
          and fake.statuses[0]["context"] == "code-review", str(fake.statuses))
    rows = [json.loads(l) for l in open(store)]
    check("one store line, with the commit and the status, no text of the review", len(rows) == 1 and rows[0]["sha"] == SHA2 and rows[0]["status"] == "received"
          and rows[0]["posted"] == "ok" and rows[0]["pr"] is None, str(rows))
    check("the store file is private (0600)", stat.S_IMODE(os.stat(store).st_mode) == 0o600)

    # ---- the sticky comment ---------------------------------------------------------------------------------------------------
    fake.pulls = [{"number": 3, "head": {"ref": "other", "repo": {"full_name": "org/site"}}},
                  {"number": 5, "head": {"ref": "dev", "repo": {"full_name": "stranger/site"}}},    # a fork with a branch of the same name
                  {"number": 6, "head": {"ref": "dev", "repo": None}},
                  {"number": 9, "head": {"ref": "dev", "repo": {"full_name": "Org/Site"}}}]
    fake.comments[9] = [{"id": 1, "body": "<!-- code-review:v1:checks --> someone else's lookalike", "user": {"login": "mallory"}}]
    clock.t += 1000
    deliver(rec, push(after=SHA3, before=SHA1), delivery="d-0000004")
    clock.t += 100
    rec.tick()
    cs = fake.comments[9]
    check("the review goes to the pull request of THIS repository, not to a fork's branch of the same name", 9 in fake.comments and 5 not in fake.comments and 6 not in fake.comments)
    check("the lookalike of another user is left alone and our own comment is created", len(cs) == 2 and cs[0]["body"].endswith("lookalike") and cs[1]["user"]["login"] == ACCOUNT)
    check("the comment is English, has the marker, the short commit and the branch", "<!-- code-review:v1:checks -->" in cs[1]["body"] and "Code review" in cs[1]["body"]
          and SHA3[:10] in cs[1]["body"] and "`dev`" in cs[1]["body"])
    n_posts = len([c for c in fake.calls if c["method"] == "POST" and c["path"].endswith("/comments")])
    clock.t += 1000
    deliver(rec, push(after=SHA1), delivery="d-0000005")
    clock.t += 100
    rec.tick()
    check("the next review EDITS the comment: still two comments, no new POST", len(fake.comments[9]) == 2 and SHA1[:10] in fake.comments[9][1]["body"]
          and len([c for c in fake.calls if c["method"] == "POST" and c["path"].endswith("/comments")]) == n_posts)
    check("it used a PATCH on its own comment, never on the other user's", any(c["method"] == "PATCH" and c["path"].endswith(f"/issues/comments/{fake.comments[9][1]['id']}") for c in fake.calls)
          and not any(c["path"].endswith("/issues/comments/1") for c in fake.calls))
    check("every request carried the token in the Authorization header", all(c["auth"] == "token " + TOKEN for c in fake.calls))
    check("only GET, POST and PATCH were ever sent", {c["method"] for c in fake.calls} <= {"GET", "POST", "PATCH"})

    # ---- failures, retry, superseded -------------------------------------------------------------------------------------------
    fake.mode = "fail"
    clock.t += 1000
    deliver(rec, push(after=SHA2), delivery="d-0000006")
    clock.t += 100
    rec.tick()
    check("a Gitea that fails: retried once later", ("org/site", "dev") in rec.jobs and rec.jobs[("org/site", "dev")]["attempt"] == 1)
    clock.t += 31
    rec.tick()
    check("after the second failure it is dropped (not retried forever)", ("org/site", "dev") not in rec.jobs)
    rows = [json.loads(l) for l in open(store)]
    check("both failures are in the store with the status code only", rows[-1]["posted"].startswith("failed:500") and "boom" not in json.dumps(rows))
    fake.mode = "ok"

    def reviewer_that_gets_overtaken(job):
        clock.t += 1000
        deliver(rec, push(after=SHA3), delivery="d-0000007")
        return [{"name": "x", "status": "pass", "detail": "ok", "items": []}]
    rec.reviewer = reviewer_that_gets_overtaken
    before = len(fake.writes())
    clock.t += 1000
    deliver(rec, push(after=SHA2), delivery="d-0000008")
    clock.t += 100
    rec.tick()
    check("a review overtaken by a newer push posts nothing", len(fake.writes()) == before and ("org/site", "dev") in rec.jobs)
    check("... and says so in the store", json.loads(open(store).read().splitlines()[-1])["posted"] == "superseded")
    rec.reviewer = H.default_reviewer
    rec.jobs.clear()

    # ---- more behaviours the review of the code asked for -----------------------------------------------------------------------
    rec.jobs.clear()
    own = push(sender="review-bot", n=777)
    check("by default the review account's own push IS reviewed (it may be the same account that pushes)",
          deliver(H.Receiver(dict(cfg, hold_file=None), now=clock), own)[1] == "queued")
    rec.jobs.clear()
    nohead = json.loads(json.dumps(pr_event))
    del nohead["pull_request"]["head"]["repo"]
    check("a pull request with no head repository (deleted fork) is not reviewed", deliver(rec, nohead, event="pull_request")[1] == "ignored-fork")
    nohead["pull_request"]["head"]["repo"] = None
    check("... also when it is null", deliver(rec, nohead, event="pull_request")[1] == "ignored-fork")

    # a delivery refused with 503 is not remembered: it can be redelivered
    full = H.Receiver(dict(cfg, hold_file=None), now=clock)
    for i in range(H.MAX_QUEUE):
        deliver(full, push(repo=f"org/r{i}"))
    late = push(repo="org/late", n=4242)
    check("queue full: 503", deliver(full, late, delivery="d-late-0001")[0] == 503)
    full.jobs.clear()
    check("... and the same delivery is accepted once there is room (it was not remembered)", deliver(full, late, delivery="d-late-0001")[1] == "queued")

    # one push = a push event and a pull_request event with the same commit: reviewed once
    same = H.Receiver(dict(cfg, hold_file=None, quiet_seconds=0), now=clock)
    deliver(same, push(after=SHA2))
    check("a push and then the pull_request event of the same commit merge into one job", deliver(same, dict(pr_event), event="pull_request")[1] == "queued" and len(same.jobs) == 1)
    n_status = len(fake.statuses)
    same.tick()
    check("... one review, one status", len(fake.statuses) == n_status + 1)
    check("the same commit again after it was reviewed is not reviewed again", deliver(same, dict(pr_event, n=9), event="pull_request")[1] == "already-reviewed" and not same.jobs)
    check("a different commit is", deliver(same, push(after=SHA1))[1] == "queued")
    same.jobs.clear()

    # the commit that arrives while the same commit is being reviewed
    seen_during = []
    def reviewer_probe(job):
        if not seen_during:
            seen_during.append(deliver(same, push(after=SHA3))[1])  # a newer commit arrives while this one is being reviewed
        return [{"name": "x", "status": "pass", "detail": "ok", "items": []}]
    same.reviewer = reviewer_probe
    same.reviewed.clear()
    deliver(same, push(after=SHA2, n=31337))
    n_st = len(fake.statuses)
    same.tick()
    check("a newer commit during a review is queued; only the newer one is posted (status for SHA3, none for SHA2)",
          seen_during == ["queued"] and [s["sha"] for s in fake.statuses[n_st:]] == [SHA3])
    same.jobs.clear()
    same.reviewer = H.default_reviewer

    # the pull request number is not carried over from an older event
    pr_first = H.Receiver(dict(cfg, hold_file=None), now=clock)
    deliver(pr_first, dict(pr_event), event="pull_request")
    deliver(pr_first, push(after=SHA3))
    check("a later push does not reuse the pull request number of an older event", pr_first.jobs[("org/site", "dev")]["pr"] is None)

    # a reviewer that returns nothing usable, or crashes outside its own try, does not take the service down
    for bad in ([], None, "text", [1, 2], [{"name": "x", "status": "pass"}, "y"]):
        rec.reviewer = lambda job, bad=bad: bad
        rec.reviewed.clear()
        clock.t += 1000
        deliver(rec, push(after=SHA2))
        clock.t += 100
        try:
            rec.tick()
            survived = True
        except Exception:
            survived = False
        check(f"a reviewer returning {bad!r} becomes an error result and the tick survives", survived and fake.statuses[-1]["state"] == "error")
    rec.reviewer = H.default_reviewer
    def crash_in_review(key, job):
        raise KeyError("boom " + TOKEN)
    keep = rec._review
    rec._review = crash_in_review
    rec.reviewed.clear()
    clock.t += 1000
    deliver(rec, push(after=SHA1))
    clock.t += 100
    try:
        rec.tick()
        survived = True
    except Exception:
        survived = False
    check("an unexpected exception inside a review does not escape tick and the hold is released", survived and rec.running is None and not rec.jobs and not os.path.exists(hold))
    rec._review = keep

    # a retry never overwrites a newer push
    fake.mode = "fail"
    rec.reviewed.clear()
    clock.t += 1000
    deliver(rec, push(after=SHA2))
    clock.t += 100
    def newer_during_failure(job):
        deliver(rec, push(after=SHA3))
        return [{"name": "x", "status": "pass", "detail": "ok", "items": []}]
    rec.reviewer = newer_during_failure
    rec.tick()
    check("the newer push survives a failed older review", rec.jobs[("org/site", "dev")]["sha"] == SHA3 and rec.jobs[("org/site", "dev")]["attempt"] == 0)
    rec.jobs.clear()
    rec.reviewer = H.default_reviewer
    fake.mode = "ok"
    fake.pulls = []
    with open(hold, "w"):
        pass
    check("a stale hold file is removed when the receiver starts", (H.Receiver(dict(cfg), now=clock), not os.path.exists(hold))[1])

    # ---- the reviewer opens the pull request its notes need (only where the config says so) ---------------------------------------
    fake.pulls = []
    fake.comments.clear()
    opener = H.Receiver(dict(cfg, hold_file=None, open_pr={"dev": "main"}, quiet_seconds=0), now=clock)
    n_pr = lambda: len([c for c in fake.calls if c["method"] == "POST" and c["path"].endswith("/pulls")])
    before_pr = n_pr()
    deliver(opener, push(after=SHA1))
    opener.tick()
    opened = [p for p in fake.pulls if p["head"]["ref"] == "dev"]
    check("no open pull request on a mapped branch: the reviewer opens one (head dev, base main) and comments on it",
          n_pr() == before_pr + 1 and len(opened) == 1 and fake.calls[[i for i, c in enumerate(fake.calls) if c["path"].endswith("/pulls") and c["method"] == "POST"][-1]]["body"]["base"] == "main"
          and len(fake.comments.get(opened[0]["number"], [])) == 1, str(fake.pulls))
    check("the pull request says it is automatic and does not merge", "automatic" in opened[0]["title"] and "never merges" in opened[0]["body"])
    row = json.loads(open(store).read().splitlines()[-1])
    check("the store says the pull request was opened by the review", row.get("pr_opened") is True and row["pr"] == opened[0]["number"], str(row))
    n_before = n_pr()
    deliver(opener, push(after=SHA2))
    opener.tick()
    check("the next push finds that pull request: no second one", n_pr() == n_before and len([p for p in fake.pulls if p["head"]["ref"] == "dev"]) == 1)
    fake.pulls = []
    fake.comments.clear()
    fake.pr_mode = "no-diff"
    n_st0, n_before = len(fake.statuses), n_pr()
    deliver(opener, push(after=SHA3))
    opener.tick()
    check("Gitea refuses (no difference between the branches): no pull request, no comment, the status is still set, no retry loop",
          n_pr() == n_before + 1 and not fake.comments and len(fake.statuses) == n_st0 + 1 and not opener.jobs
          and json.loads(open(store).read().splitlines()[-1])["posted"] == "ok")
    fake.pr_mode = "ok"
    other = H.Receiver(dict(cfg, hold_file=None, open_pr={"dev": "main"}, branches=["dev", "dev/*"], quiet_seconds=0), now=clock)
    n_before = n_pr()
    deliver(other, push(ref="refs/heads/dev/x", after=SHA1))
    other.tick()
    check("a branch that is not in open_pr never gets a pull request", n_pr() == n_before)
    plain = H.Receiver(dict(cfg, hold_file=None, quiet_seconds=0), now=clock)
    deliver(plain, push(after=SHA2))
    plain.tick()
    check("without the open_pr setting the reviewer opens nothing", n_pr() == n_before)
    rec.jobs.clear()

    # ---- a reviewer that breaks is a result -----------------------------------------------------------------------------------------
    def broken(job):
        raise RuntimeError("secret " + TOKEN)
    rec.reviewer = broken
    clock.t += 1000
    deliver(rec, push(after=SHA1), delivery="d-0000009")
    clock.t += 100
    rec.tick()
    check("a reviewer that raises becomes an error status", fake.statuses[-1]["state"] == "error" and fake.statuses[-1]["sha"] == SHA1)
    check("the error text never leaves", TOKEN not in json.dumps(fake.comments) and TOKEN not in json.dumps(fake.statuses))
    rec.reviewer = H.default_reviewer

logs = out.getvalue()
check("the token is in no log line", TOKEN not in logs and SECRET not in logs)
check("the token is not in the store", TOKEN not in open(store).read())
check("the client's repr hides the token", TOKEN not in repr(rec.gitea))
check("log lines are JSON, one per event", all(json.loads(l) for l in logs.splitlines() if l.strip()))

# ---- the client on its own -------------------------------------------------------------------------------------------------------
gc = G.Gitea(fake.url, TOKEN, ACCOUNT)
for method, path in [("DELETE", "/repos/org/site/pulls"), ("POST", "/repos/org/site/pulls/3/merge"), ("PUT", "/repos/org/site/pulls/3/merge"),
                     ("POST", "/repos/org/site/pulls/3/reviews"), ("GET", "/user"), ("POST", "/repos/org/site/git/refs"), ("DELETE", "/repos/org/site/issues/comments/5")]:
    n0 = len(fake.calls)
    try:
        gc._call(method, path)
        refused = False
    except G.GiteaError:
        refused = True
    check(f"the client refuses {method} {path} before sending anything", refused and len(fake.calls) == n0)
for head, base in (("dev", "dev"), ("../x", "main"), ("dev", "a b"), ("", "main")):
    n0 = len(fake.calls)
    try:
        gc.open_pr("org/site", head, base, "t", "b")
        refused_pr = False
    except ValueError:
        refused_pr = True
    check(f"open_pr refuses head={head!r} base={base!r} before sending anything", refused_pr and len(fake.calls) == n0)
fake.mode = "redirect"
n = len(fake.calls)
try:
    gc.find_pr("org/site", "dev")
    ok = False
except G.GiteaError as e:
    ok = e.status == 302 and TOKEN not in str(e)
check("a redirect is not followed (the token stays here) and the error has no text from the answer", ok and len(fake.calls) == n + 1)
fake.mode = "ok"
for bad in ("../x", "a b/c", "org", "org/site/extra", ""):
    try:
        gc.find_pr(bad, "dev")
        raised = False
    except ValueError:
        raised = True
    check(f"a bad repository name is refused: {bad!r}", raised)
try:
    gc.upsert_comment("org/site", 9, "code-review:v1:checks", "no marker in the body")
    raised = False
except ValueError:
    raised = True
check("a comment body without its marker is refused", raised)
for base in ("ftp://x", "http://x/path", "x", ""):
    try:
        G.Gitea(base, TOKEN, ACCOUNT)
        raised = False
    except ValueError:
        raised = True
    check(f"a bad Gitea address is refused: {base!r}", raised)
try:
    gc.set_status("org/site", "short", "success", "c", "d")
    raised = False
except ValueError:
    raised = True
check("a status for a bad sha is refused", raised)
dead = G.Gitea("http://127.0.0.1:1", TOKEN, ACCOUNT, timeout=2)
try:
    dead.find_pr("org/site", "dev")
    ok = False
except G.GiteaError as e:
    ok = e.status == 0 and TOKEN not in str(e)
check("a Gitea nobody answers: GiteaError with status 0", ok)

# ---- paging and lookups of the client ----------------------------------------------------------------------------------------------
class Pages(G.Gitea):
    def __init__(self, pages):
        super().__init__(fake.url, TOKEN, ACCOUNT)
        self.pages, self.asked = pages, []

    def _call(self, method, path, body=None, query=None):
        if method == "GET":
            self.asked.append(query["page"])
            return self.pages[query["page"] - 1] if query["page"] <= len(self.pages) else []
        return {"id": 1}


pg = Pages([[{"number": 1, "head": {"ref": "x", "repo": {"full_name": "org/site"}}}] * 3, [{"number": 4, "head": {"ref": "dev", "repo": {"full_name": "org/site"}}}]])
check("a short page does not end the list (a server may cap the page size): the next page is read", pg.find_pr("org/site", "dev") == 4 and pg.asked == [1, 2])
pg = Pages([])
check("an empty first page ends the list", pg.find_pr("org/site", "dev") is None and pg.asked == [1])
pg = Pages([[{"id": i, "body": "x", "user": {"login": "z"}}] * 2 for i in range(G.MAX_PAGES + 2)])
try:
    pg.upsert_comment("org/site", 3, "code-review:v1:checks", "<!-- code-review:v1:checks --> t")
    posted = True
except G.GiteaError:
    posted = False
check("a thread with more comments than the pages read does NOT get a duplicate comment (the post fails instead)", not posted and pg.asked == list(range(1, G.MAX_PAGES + 1)))
pg = Pages([["junk", 3, None, {"number": 8, "head": {"ref": "dev", "repo": {"full_name": "org/site"}}}]])
check("items that are not objects in a list are skipped", pg.find_pr("org/site", "dev") == 8)
for name, rx, bad in (("repository", G.REPO_RE, "org/site\n"), ("branch", G.BRANCH_RE, "dev\n"), ("sha", G.SHA_RE, SHA1 + "\n"), ("marker", G.MARKER_RE, "code-review\n")):
    check(f"the {name} pattern refuses a trailing newline", rx.match(bad) is None)

# ---- the text of the comment -----------------------------------------------------------------------------------------------------
hostile = [{"name": "Weights | `x`", "status": "warn", "detail": "line one\nline two ![img](http://evil) <script>", "items": ["# heading\n- injected", "a" * 900] + [f"item {i}" for i in range(20)]},
           {"name": "Speed", "status": "pass", "detail": "p95 120 ms", "items": []}]
text = G.render("code-review:v1:checks", "dev", SHA1, hostile, took_s=3.2)
check("render: headline WARN, marker first, one table row per check", text.splitlines()[0] == "<!-- code-review:v1:checks -->" and "WARN" in text.splitlines()[1] and text.count("\n| ") == 3)
check("render: a check's text cannot add a line to the table or a heading", "\n# heading" not in text and "line two" in text and "line one line two" in text)
check("render: findings are capped and the cut says so", text.count("\n- ") == G.MAX_ITEMS + 1 and "and 14 more" in text, str(text.count("\n- ")))
check("render: each line is cut (a 900-character finding)", max(len(l) for l in text.splitlines()) < 400)
evil = [{"name": "Links", "status": "warn", "detail": "see [click](http://evil.example/p) or https://evil.example/x www.evil.example <b>x</b> ![i](http://e/p.png) @admin #12 a&amp;b",
         "items": ["> quote", "# h1", "- list", "1. one", "=== setext", "mail me@evil.example", "\\[escaped]"]}]
et = G.render("code-review:v1:checks", "dev", SHA1, evil)
check("render: no markdown link, image, tag, mention, issue reference or bare address survives",
      not any(x in et for x in ("](", "![", "<b", "<img", "@admin", "#12", "me@", "www.evil", "&amp;")) and not re.search(r"\w://", et), et)
check("render: a finding cannot start a quote or a heading of its own",
      not any(l[2:3] in (">", "#") for l in et.splitlines() if l.startswith("- ")) and not any(l[:1] in (">", "#") for l in et.splitlines()), et)
check("render: overall status", G.overall([{"status": "pass"}, {"status": "warn"}]) == "warn" and G.overall([{"status": "info"}]) == "received"
      and G.overall([{"status": "fail"}, {"status": "error"}]) == "error" and G.overall([]) == "received")
check("render: never longer than the limit", len(G.render("code-review:v1:checks", "dev", SHA1, [{"name": "n", "status": "fail", "detail": "d", "items": ["x" * 290] * 8}] * 120)) <= G.MAX_COMMENT)

# ---- the config -------------------------------------------------------------------------------------------------------------------
def write_cfg(name, data, mode=0o600):
    p = os.path.join(tmp, name)
    with open(p, "w") as f:
        f.write(json.dumps(data) if not isinstance(data, str) else data)
    os.chmod(p, mode)
    return p


tok = write_cfg("token", TOKEN + "\n")
good = {"secret": SECRET, "gitea": fake.url, "account": ACCOUNT, "token_file": tok, "repos": ["org/*"], "branches": ["dev"], "store": store}
env = os.environ.pop("REVIEW_GITEA_TOKEN", None)


def refused(path):
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            H.load_config(path)
        return False
    except SystemExit:
        return True


c = H.load_config(write_cfg("good.json", good))
check("a good config loads, the token is read from its file, defaults are set", c["token"] == TOKEN and c["quiet_seconds"] == 90 and c["bind"] == "127.0.0.1:8671")
check("a config readable by others is refused", refused(write_cfg("loose.json", good, 0o644)))
check("a token file readable by others is refused", refused(write_cfg("g2.json", dict(good, token_file=write_cfg("token2", TOKEN, 0o640)))))
check("a short or placeholder secret is refused", refused(write_cfg("w1.json", dict(good, secret="short"))) and refused(write_cfg("w2.json", dict(good, secret="<" + "x" * 40))))
check("no token at all is refused", refused(write_cfg("nt.json", {k: v for k, v in good.items() if k != "token_file"})))
for k in ("gitea", "account", "store", "repos", "branches"):
    check(f"a config without \"{k}\" is refused", refused(write_cfg(f"no-{k}.json", {a: b for a, b in good.items() if a != k})))
check("an empty list of repositories or a bad quiet time is refused", refused(write_cfg("e1.json", dict(good, repos=[]))) and refused(write_cfg("e2.json", dict(good, quiet_seconds=-1)))
      and refused(write_cfg("e3.json", dict(good, quiet_seconds=True))))
check("open_pr must map a branch to a different base branch", refused(write_cfg("op1.json", dict(good, open_pr={"dev": "dev"}))) and refused(write_cfg("op2.json", dict(good, open_pr=["dev"])))
      and refused(write_cfg("op3.json", dict(good, open_pr={"dev": "a b"}))) and not refused(write_cfg("op4.json", dict(good, open_pr={"dev": "main"}))))
check("ignore_own must be a boolean", refused(write_cfg("io.json", dict(good, ignore_own="yes"))) and not refused(write_cfg("io2.json", dict(good, ignore_own=True))))
check("a config that is not JSON is refused", refused(write_cfg("junk.json", "{nope")))
if env is not None:
    os.environ["REVIEW_GITEA_TOKEN"] = env

# ---- the real HTTP server --------------------------------------------------------------------------------------------------------
import http.client   # noqa: E402

with contextlib.redirect_stdout(io.StringIO()):
    rec3 = H.Receiver(dict(cfg, hold_file=None), now=clock)
srv = ThreadingHTTPServer(("127.0.0.1", 0), H.make_handler(rec3))
srv.daemon_threads = True
threading.Thread(target=srv.serve_forever, daemon=True).start()


def http_call(method, path, body=b"", headers=None):
    c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    return r.status, r.read()


b = json.dumps(push(after=SHA2)).encode()
with contextlib.redirect_stdout(io.StringIO()):
    check("HTTP: a signed push is accepted", http_call("POST", "/gitea", b, {"X-Gitea-Event": "push", "X-Gitea-Signature": sign(b), "Content-Length": str(len(b))})[0] == 200)
    check("HTTP: a bad signature is 401", http_call("POST", "/gitea", b, {"X-Gitea-Event": "push", "X-Gitea-Signature": "00"})[0] == 401)
    check("HTTP: a GET is 404", http_call("GET", "/gitea")[0] == 404)
    # only the declared length: the server answers on it without reading, and sending the body raced against its close (broken pipe)
    check("HTTP: an oversized body is 413", http_call("POST", "/gitea", b"", {"X-Gitea-Signature": "00", "Content-Length": str(H.MAX_BODY + 1)})[0] == 413)
    check("HTTP: no body is 413", http_call("POST", "/gitea", b"", {"X-Gitea-Signature": "00"})[0] == 413)
srv.shutdown()

# ---- the real service: SIGTERM releases the hold file --------------------------------------------------------------------------------
import signal       # noqa: E402
import subprocess   # noqa: E402
import time         # noqa: E402

sv_tok = write_cfg("sv-token", TOKEN)
sv_hold = os.path.join(tmp, "sv.hold")
sv_cfg = write_cfg("sv.json", {"secret": SECRET, "gitea": fake.url, "account": ACCOUNT, "token_file": sv_tok, "repos": ["org/*"], "branches": ["dev"],
                               "store": os.path.join(tmp, "sv-store.jsonl"), "hold_file": sv_hold, "quiet_seconds": 3000, "bind": "127.0.0.1:18671"})
proc = subprocess.Popen([sys.executable, "-I", os.path.join(HERE, "review_hook.py"), "serve"], env=dict(os.environ, REVIEW_HOOK_CONFIG=sv_cfg),
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
try:
    up = False
    for _ in range(50):
        try:
            sb = json.dumps(push(after=SHA2)).encode()
            c_ = http.client.HTTPConnection("127.0.0.1", 18671, timeout=2)
            c_.request("POST", "/gitea", body=sb, headers={"X-Gitea-Event": "push", "X-Gitea-Signature": sign(sb)})
            up = c_.getresponse().status == 200
            break
        except OSError:
            time.sleep(0.1)
    check("the service started, accepted a push and holds the host awake", up and os.path.exists(sv_hold))
    proc.send_signal(signal.SIGTERM)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    check("SIGTERM (systemctl stop) removes the hold file and exits cleanly", proc.returncode == 0 and not os.path.exists(sv_hold), str(proc.returncode))
    check("the service's own output has no token or secret", TOKEN not in (proc.stdout.read() + proc.stderr.read()))
finally:
    if proc.poll() is None:
        proc.kill()

import ast   # noqa: E402

mods = set()
for fn in ("review_hook.py", "review_gitea.py"):
    for node in ast.walk(ast.parse(open(os.path.join(HERE, fn)).read())):
        if isinstance(node, ast.Import):
            mods |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module.split(".")[0])
check("the modules import only the standard library and each other", mods <= set(sys.stdlib_module_names) | {"review_gitea"}, str(sorted(mods - set(sys.stdlib_module_names))))
fake.srv.shutdown()
shutil.rmtree(tmp, ignore_errors=True)
if fails:
    print(f"\n{len(fails)} check(s) failed: " + "; ".join(fails))
    sys.exit(1)
print("\nALL OK")
