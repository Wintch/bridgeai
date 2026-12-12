#!/usr/bin/env python3
"""Gitea webhook -> code review of a pushed branch: the receiver, the queue and the posting of the result. Standard library only.

  python3 ops/review/review_hook.py serve        listen (see ops/review/README.md for the unit, the config and the Gitea webhook)

One delivery, in this order (the first failing check ends it, and the answer says only that):
  1. POST /gitea with a body of at most 1 MB;
  2. X-Gitea-Signature must be the hex HMAC-SHA256 of the RAW body under the secret, compared in constant time, BEFORE anything is parsed;
  3. only the events "push" and "pull_request" (opened, reopened, synchronized), only for a repository and a branch the config lists, never a
     deleted branch, a pull request from a fork (and any whose head repository is missing), and, when "ignore_own" is set, an action of the
     review account itself;
  4. replay: the delivery id and the SHA-256 of the body are remembered 24 h; a duplicate is dropped;
  5. the branch is queued by (repository, branch) and waits `quiet_seconds` without a newer push: a burst of pushes becomes ONE review of the
     latest commit. A review that finishes after a newer push arrived is not posted (the newer one will be).
A review is a list of sections ({"name", "status": pass|warn|fail|info|error, "detail", "items"}) from the reviewer function (step 1: none are
enabled, so the comment says "received"). The result goes to three places: a sticky comment on the open pull request of that branch
(created once, then edited), a commit status on the commit, and one line in the results store (JSON lines, for comparing reviewers and
models later). With no open pull request only the status and the store line are written.

Hold: while a review is queued or running, the file `hold_file` exists (the sleep script of the host reads it), and it is removed when the queue is
empty, at start and at exit (also on SIGTERM, i.e. `systemctl stop`).

Config (never in git): JSON, mode 600:
  {"bind": "127.0.0.1:8671", "secret": "<same as the Gitea webhook, 32+ chars>", "gitea": "http://host:3000", "account": "<login of the review account>",
   "token_file": "/path/to/token (mode 600)", "repos": ["owner/repo", "owner/*"], "branches": ["dev", "dev/*"], "quiet_seconds": 90,
   "store": "/path/reviews.jsonl", "hold_file": "/path/review.hold", "ignore_own": false}
"open_pr": {"dev": "main"}: when a push to dev finds no open pull request, open one into main (never merged by this code).
"ignore_own": true drops every event whose sender is the review account (use it once that account also pushes branches, so its own pushes cannot
loop); off by default because the account that pushes may be the same one that reviews.
The token can also come from $REVIEW_GITEA_TOKEN. Logs: one JSON line per event; never a body, a comment, a signature, the token or a secret.
Env (tests): REVIEW_HOOK_CONFIG.
"""
import collections
import fnmatch
import hashlib
import hmac
import json
import os
import re
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import review_gitea as G   # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.environ.get("REVIEW_HOOK_CONFIG", os.path.join(HERE, "review_hook.json"))
MAX_BODY = 1024 * 1024    # a push that touches many files lists them all in the payload
SEEN_TTL = 24 * 3600
SEEN_MAX = 10000
MIN_SECRET = 32
MAX_QUEUE = 50
RETRY_S = 30
ATTEMPTS = 2
ZERO_SHA = "0" * 40
PR_ACTIONS = {"opened", "reopened", "synchronized", "synchronize"}
MARKER = "code-review:v1:checks"
PR_BODY = "Opened by the review bot so that its notes have a place. It reviews what is pushed to this branch and never merges."
CONTEXT = "code-review"


def log(**kw):
    kw = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **kw}
    print(json.dumps(kw, separators=(",", ":")), flush=True)


def _secret_file(path, what):
    try:
        st = os.stat(path)
        text = open(path).read()
    except OSError:
        sys.exit(f"no {what} at {path}")
    if st.st_mode & 0o077:
        sys.exit(f"{path} must be mode 600 (it holds the {what}): chmod 600 {path}")
    return text


def load_config(path=CONFIG):
    """The config dict, checked. Exits (with a message that never shows a secret) on anything wrong."""
    try:
        cfg = json.loads(_secret_file(path, "config"))
    except ValueError:
        sys.exit(f"{path} is not valid JSON")
    if not isinstance(cfg, dict):
        sys.exit(f"{path} must hold a JSON object")
    secret = cfg.get("secret")
    if not isinstance(secret, str) or len(secret) < MIN_SECRET or secret.startswith("<"):
        sys.exit(f"{path}: the webhook secret is missing, shorter than {MIN_SECRET} characters or still the placeholder: use `openssl rand -hex 32`")
    token = os.environ.get("REVIEW_GITEA_TOKEN", "").strip()
    if not token and cfg.get("token_file"):
        token = _secret_file(cfg["token_file"], "token").strip()
    if not token:
        sys.exit("no Gitea token: set token_file in the config or $REVIEW_GITEA_TOKEN")
    cfg["token"] = token
    for k in ("gitea", "account", "store"):
        if not isinstance(cfg.get(k), str) or not cfg[k]:
            sys.exit(f"{path}: \"{k}\" is required")
    for k in ("repos", "branches"):
        v = cfg.get(k)
        if not isinstance(v, list) or not v or not all(isinstance(x, str) and x for x in v):
            sys.exit(f"{path}: \"{k}\" must be a non-empty list of names or patterns")
    q = cfg.get("quiet_seconds", 90)
    if not isinstance(q, int) or isinstance(q, bool) or not 0 <= q <= 3600:
        sys.exit(f"{path}: \"quiet_seconds\" must be an integer from 0 to 3600")
    cfg["quiet_seconds"] = q
    op = cfg.get("open_pr", {})
    if not isinstance(op, dict) or not all(isinstance(k, str) and isinstance(v, str) and G.BRANCH_RE.match(k) and G.BRANCH_RE.match(v) and k != v for k, v in op.items()):
        sys.exit(f"{path}: \"open_pr\" must map a branch name to a different base branch name, e.g. {{\"dev\": \"main\"}}")
    cfg["open_pr"] = op
    if not isinstance(cfg.get("ignore_own", False), bool):
        sys.exit(f"{path}: \"ignore_own\" must be true or false")
    cfg.setdefault("bind", "127.0.0.1:8671")
    return cfg


def signature_ok(secret, header, body):
    """True when `header` is the hex HMAC-SHA256 of body under `secret`. Empty header or empty secret never match."""
    if not header or not isinstance(header, str) or not secret:
        return False
    want = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest().encode()
    return hmac.compare_digest(header.strip().lower().encode(), want)


def default_reviewer(job):
    """Step 1: no check is enabled yet, so the review only says it was received."""
    return [{"name": "Review", "status": "info", "detail": "request received; no checks are enabled yet", "items": []}]


class Receiver:
    def __init__(self, cfg, gitea=None, reviewer=default_reviewer, now=time.time):
        self.cfg = cfg
        self.now = now
        self.gitea = gitea or G.Gitea(cfg["gitea"], cfg["token"], cfg["account"])
        self.reviewer = reviewer
        self.lock = threading.Lock()
        self.jobs = collections.OrderedDict()   # (repo, branch) -> {"sha", "pr", "due", "attempt", "by"}
        self.running = None                     # (repo, branch) of the review in progress
        self.running_sha = None
        self.reviewed = collections.OrderedDict()   # (repo, branch) -> sha last posted: the same commit is not reviewed twice
        self.seen = collections.OrderedDict()   # dedupe key -> time
        self.account = cfg["account"].lower()
        self._sync_hold()

    # ---- the webhook -------------------------------------------------------------------------------------------------------
    def handle(self, path, headers, body):
        """(HTTP code, outcome) for one delivery."""
        if path != "/gitea":
            return 404, "not-found"
        if not signature_ok(self.cfg["secret"], headers.get("X-Gitea-Signature"), body):
            log(outcome="bad-signature")
            return 401, "bad-signature"
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            return 400, "bad-json"
        if not isinstance(payload, dict):
            return 400, "bad-json"
        event = (headers.get("X-Gitea-Event") or "").strip().lower()
        info = self._parse(event, payload)
        if isinstance(info, str):
            log(outcome=info, event=event[:20])
            return 200, info
        repo, branch, sha, pr, by = info
        key = (repo, branch)
        keys = self._replay_keys(headers.get("X-Gitea-Delivery"), body)
        with self.lock:
            if self._seen_before(keys):
                log(outcome="duplicate", repo=repo, branch=branch)
                return 200, "duplicate"
            if key not in self.jobs and len(self.jobs) >= MAX_QUEUE:
                log(outcome="queue-full", repo=repo, branch=branch)
                return 503, "queue-full"      # not remembered as seen: Gitea can redeliver it once the queue has drained
            self._remember(keys)
            if (self.running == key and self.running_sha == sha) or self.reviewed.get(key) == sha:
                log(outcome="already-reviewed", repo=repo, branch=branch, sha=sha[:10])
                return 200, "already-reviewed"    # Gitea sends both a push and a pull_request event for one push
            self.jobs[key] = {"sha": sha, "pr": pr, "due": self.now() + self.cfg["quiet_seconds"], "attempt": 0, "by": by}
            self.jobs.move_to_end(key)
            self._sync_hold()
        log(outcome="queued", repo=repo, branch=branch, sha=sha[:10])
        return 200, "queued"

    def _parse(self, event, p):
        """(repo, branch, sha, pr number or None, sender) for an event that must be reviewed, else a string with the reason it is not."""
        repo_name = ((p.get("repository") or {}).get("full_name") or "")
        sender = (((p.get("sender") or {}).get("login")) or ((p.get("pusher") or {}).get("login")) or ((p.get("pusher") or {}).get("username")) or "")
        if event == "push":
            ref, sha, pr = str(p.get("ref") or ""), str(p.get("after") or ""), None
            if not ref.startswith("refs/heads/"):
                return "ignored-ref"
            branch = ref[len("refs/heads/"):]
        elif event == "pull_request":
            if str(p.get("action") or "") not in PR_ACTIONS:
                return "ignored-action"
            req = p.get("pull_request") or {}
            head = req.get("head") or {}
            branch, sha = str(head.get("ref") or ""), str(head.get("sha") or "")
            pr = req.get("number") if isinstance(req.get("number"), int) and req.get("number") > 0 else None
            head_repo = str((head.get("repo") or {}).get("full_name") or "")
            if head_repo.lower() != repo_name.lower():
                return "ignored-fork"     # another repository, or none (a deleted fork): its code is not reviewed here
        else:
            return "ignored-event"
        if not G.REPO_RE.match(repo_name) or not G.BRANCH_RE.match(branch) or not G.SHA_RE.match(sha):
            return "bad-fields"
        if sha == ZERO_SHA or p.get("deleted") is True:
            return "ignored-delete"
        if self.cfg.get("ignore_own") and sender.lower() == self.account:
            return "ignored-own"
        if not any(fnmatch.fnmatchcase(repo_name.lower(), pat.lower()) for pat in self.cfg["repos"]):
            return "ignored-repo"
        if not any(fnmatch.fnmatchcase(branch, pat) for pat in self.cfg["branches"]):
            return "ignored-branch"
        return repo_name, branch, sha, pr, sender[:40]

    @staticmethod
    def _replay_keys(delivery, body):
        keys = ["b:" + hashlib.sha256(body).hexdigest()]
        if delivery and re.fullmatch(r"[A-Za-z0-9-]{8,64}", delivery):
            keys.append("d:" + delivery)
        return keys

    def _seen_before(self, keys):
        """Called with the lock held."""
        t = self.now()
        for k in [k for k, v in self.seen.items() if t - v > SEEN_TTL]:
            del self.seen[k]
        return any(k in self.seen for k in keys)

    def _remember(self, keys):
        """Called with the lock held, only for a delivery that was accepted."""
        t = self.now()
        for k in keys:
            self.seen[k] = t
        while len(self.seen) > SEEN_MAX:
            self.seen.popitem(last=False)

    # ---- the queue ---------------------------------------------------------------------------------------------------------
    def tick(self):
        """Run every review whose quiet time is over, one at a time. Returns how many ran."""
        n = 0
        while True:
            with self.lock:
                t = self.now()
                due = next(((k, j) for k, j in self.jobs.items() if j["due"] <= t), None)
                if due is None:
                    self._sync_hold()
                    return n
                key, job = due
                del self.jobs[key]
                self.running, self.running_sha = key, job["sha"]
                self._sync_hold()
            try:
                self._review(key, job)
            except Exception as exc:     # one broken review must not take the service (and the queue) down
                log(outcome="review-crashed", repo=key[0], branch=key[1], error=type(exc).__name__)
            finally:
                with self.lock:
                    self.running, self.running_sha = None, None
                    self._sync_hold()
            n += 1

    def _review(self, key, job):
        repo, branch = key
        t0 = time.time()
        sha = job["sha"]
        try:
            sections = self.reviewer({"repo": repo, "branch": branch, "sha": sha})
        except Exception as exc:    # a reviewer that breaks is a result, not a crash
            sections = [{"name": "Review", "status": "error", "detail": f"the reviewer failed ({type(exc).__name__})", "items": []}]
        if not isinstance(sections, list) or not sections or not all(isinstance(s, dict) for s in sections):
            sections = [{"name": "Review", "status": "error", "detail": "the reviewer returned no usable result", "items": []}]
        status = G.overall(sections)
        took = time.time() - t0
        with self.lock:
            newer = key in self.jobs and self.jobs[key]["sha"] != sha
        row = {"ts": int(time.time()), "repo": repo, "branch": branch, "sha": sha, "reviewer": "checks", "status": status, "took_s": round(took, 1),
               "sections": [{"name": str(s.get("name"))[:60], "status": s.get("status"), "findings": len(s.get("items") or [])} for s in sections]}
        if newer:
            row["posted"] = "superseded"
            self._store(row)
            log(outcome="superseded", repo=repo, branch=branch)
            return
        try:
            pr = job["pr"] or self.gitea.find_pr(repo, branch)
            base = self.cfg.get("open_pr", {}).get(branch)
            if pr is None and base:
                try:
                    pr = self.gitea.open_pr(repo, branch, base, f"Review: {branch} to {base} (automatic)", PR_BODY)
                    row["pr_opened"] = pr is not None
                except G.GiteaError as exc:
                    if not 400 <= exc.status < 500:     # a refusal (no difference between the branches, one already open) is not an error
                        raise
                    pr = self.gitea.find_pr(repo, branch)       # a race with a person who opened it first
            row["pr"] = pr
            if pr:
                how, cid = self.gitea.upsert_comment(repo, pr, MARKER, G.render(MARKER, branch, sha, sections, took_s=took))
                row["comment"] = how
            self.gitea.set_status(repo, sha, G.STATE_OF[status], CONTEXT, f"{G.WORD_OF[status]}: " + G._clean(sections[0].get("detail") or "", 100))
            row["posted"] = "ok"
            with self.lock:
                self.reviewed[key] = sha
                self.reviewed.move_to_end(key)
                while len(self.reviewed) > 1000:
                    self.reviewed.popitem(last=False)
        except (G.GiteaError, ValueError) as exc:
            row["posted"] = "failed:" + (str(getattr(exc, "status", "")) or type(exc).__name__)
            if job["attempt"] + 1 < ATTEMPTS:
                with self.lock:
                    if key not in self.jobs:
                        self.jobs[key] = {**job, "attempt": job["attempt"] + 1, "due": self.now() + RETRY_S}
                row["posted"] += " (retry)"
        self._store(row)
        log(outcome="reviewed", repo=repo, branch=branch, sha=sha[:10], status=status, posted=row["posted"])

    def _store(self, row):
        try:
            os.makedirs(os.path.dirname(os.path.abspath(self.cfg["store"])), exist_ok=True)
            fd = os.open(self.cfg["store"], os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a") as f:
                f.write(json.dumps(row, separators=(",", ":")) + "\n")
        except OSError as exc:
            log(outcome="store-failed", error=type(exc).__name__)

    def _sync_hold(self):
        """The hold file exists while something is queued or running. Called with the lock held (or from the constructor)."""
        path = self.cfg.get("hold_file")
        if not path:
            return
        busy = bool(self.jobs) or self.running is not None
        try:
            if busy and not os.path.exists(path):
                open(path, "w").close()
            elif not busy and os.path.exists(path):
                os.unlink(path)
        except OSError as exc:
            log(outcome="hold-failed", error=type(exc).__name__)


def make_handler(receiver):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def log_message(self, *a):
            pass

        def _send(self, code, outcome):
            data = json.dumps({"ok": code == 200, "outcome": outcome}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length", ""))
            except ValueError:
                n = -1
            if not 0 < n <= MAX_BODY:
                log(outcome="body-size")
                return self._send(413, "body-size")
            body = self.rfile.read(n)
            try:
                code, outcome = receiver.handle(self.path, self.headers, body)
            except Exception as e:
                log(outcome="error", error=type(e).__name__)
                code, outcome = 500, "error"
            self._send(code, outcome)

        def do_GET(self):
            self._send(404, "not-found")
        do_PUT = do_DELETE = do_PATCH = do_GET
    return Handler


def serve():
    cfg = load_config()
    host, _, port = cfg["bind"].rpartition(":")
    rec = Receiver(cfg)
    srv = ThreadingHTTPServer((host or "127.0.0.1", int(port)), make_handler(rec))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log(outcome="listening", bind=cfg["bind"])
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))    # `systemctl stop`: run the finally below, so the hold file goes
    try:
        while True:
            try:
                rec.tick()
            except Exception as exc:
                log(outcome="tick-failed", error=type(exc).__name__)
            time.sleep(2)
    finally:
        with rec.lock:
            rec.jobs.clear()
            rec.running = None
            rec._sync_hold()


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        serve()
    else:
        sys.exit(__doc__)
