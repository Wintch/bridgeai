#!/usr/bin/env python3
"""ops/project_publish.py reading a Gitea branch (ops/project_gitea.py), end to end against a stand-in Gitea on 127.0.0.1
(API and git over HTTP, both asking for the token) and a fake stack: only commits that came through approved pull requests
reach the stack, --force included; the token is never printed or sent elsewhere; a doubtful setting publishes nothing.
Stdlib + git: python3 ops/project_gitea_selftest.py"""
import base64, glob, http.server, json, os, subprocess, sys, tempfile, threading, urllib.parse
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp(prefix="pgitea-")
root, work, served = f"{tmp}/aibridge", f"{tmp}/work", f"{tmp}/server"
bare = f"{served}/owner/name.git"
TOKEN = "selftest-read-token-0123456789"
env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
env.update(PROJECTS_CONFIG=f"{tmp}/projects.json", PROJECTS_STATE=f"{tmp}/state/projects.json", PROJECT_SYNC_NPM="0",
           PRIVATE_REPLACEMENTS=f"{tmp}/private.txt", OPS_ENV=f"{tmp}/none.env", HOME=tmp, no_proxy="127.0.0.1",
           GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x",
           GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
fails, PRS, REVIEWS, SEEN = [], [], {}, []
MODE = {"redirect": False}


CLOCK = [0]


def now():
    """The stand-in server's clock: later calls are later."""
    CLOCK[0] += 1
    return f"2026-01-01T{CLOCK[0] // 3600:02d}:{CLOCK[0] // 60 % 60:02d}:{CLOCK[0] % 60:02d}+00:00"


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


class Gitea(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def answer(self, code, body=b"", headers=()):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        auth = self.headers.get("Authorization", "")
        SEEN.append((url.path, bool(auth)))
        if MODE.get("git-redirect") and url.path.endswith("/info/refs"):
            return self.answer(302, headers=[("Location", f"http://127.0.0.1:{MODE['git-redirect']}" + self.path)])
        good = auth == f"token {TOKEN}"
        if auth.startswith("Basic "):
            good = base64.b64decode(auth[6:]).decode().partition(":")[2] == TOKEN
        if not good:
            return self.answer(401, headers=[("WWW-Authenticate", 'Basic realm="t"')])
        if url.path.startswith("/api/v1/repos/owner/name/"):
            if MODE["redirect"]:
                return self.answer(302, headers=[("Location", "/elsewhere")])
            q = urllib.parse.parse_qs(url.query)
            tail = url.path[len("/api/v1/repos/owner/name/"):]
            items = PRS if tail == "pulls" else REVIEWS.get(int(tail.split("/")[1]), [])
            n = int(q["page"][0])
            return self.answer(200, json.dumps(items[n - 1:n]).encode())      # one per page: paging is always exercised
        path = os.path.realpath(os.path.join(served, url.path.lstrip("/")))
        if not path.startswith(served + "/") or not os.path.isfile(path):
            return self.answer(404)
        self.answer(200, open(path, "rb").read(), [("Content-Type", "application/octet-stream")])


def G(*a, check_=True):
    r = subprocess.run(["git", "-C", work, *a], capture_output=True, text=True, env=env)
    if check_ and r.returncode:
        raise SystemExit(f"git {a}: {r.stderr}")
    return r.stdout.strip()


def put(files):
    for p, body in files.items():
        os.makedirs(os.path.dirname(f"{work}/{p}"), exist_ok=True)
        open(f"{work}/{p}", "w").write(body)


def commit(files, msg):
    put(files)
    G("add", "-A"); G("commit", "-qm", msg)
    return G("rev-parse", "HEAD")


def push():
    G("push", "-qf", bare, "release")
    subprocess.run(["git", "-C", bare, "update-server-info"], check=True, env=env)


def branch(name, text):
    """A pull request's head: one commit on a branch made from release."""
    G("checkout", "-q", "-b", name, "release")
    head = commit({"app.txt": text}, name)
    G("checkout", "-q", "release")
    return head


def pull(merge, head, *said, base="release", merge_base=None):
    n = len(PRS) + 1
    PRS.append({"number": n, "merged": True, "base": {"ref": base}, "merge_commit_sha": merge, "merged_at": now(),
                "merge_base": merge_base or G("merge-base", merge + "^1", head)})
    REVIEWS[n] = []
    G("push", "-qf", bare, f"{head}:refs/pull/{n}/head")                      # as Gitea keeps every pull request's head
    subprocess.run(["git", "-C", bare, "update-server-info"], check=True, env=env)
    for who, state in said:
        review(n, who, state, head)
    return n


def review(n, who, state, head, **kw):
    REVIEWS[n].append(dict(dict(id=len(REVIEWS[n]) + 1, user={"login": who}, state=state, commit_id=head, submitted_at=now()), **kw))


def merged(name, text, *said):
    head = branch(name, text)
    G("merge", "-q", "--no-ff", "-m", "merge " + name, name)
    push()
    return pull(G("rev-parse", "HEAD"), head, *said), head


def back(to):
    """Put the server's branch back on a known good commit ."""
    G("reset", "-q", "--hard", to)
    push()


def publish(*a):
    r = subprocess.run([sys.executable, f"{HERE}/project_publish.py", *a], capture_output=True, text=True, env=env)
    return r.returncode, r.stdout + r.stderr


shipped = lambda: open(f"{root}/stacks/ana/workdir/tool/app.txt").read() if os.path.exists(f"{root}/stacks/ana/workdir/tool/app.txt") else None
state = lambda: json.load(open(f"{tmp}/state/projects.json")) if os.path.exists(f"{tmp}/state/projects.json") else {}

os.makedirs(f"{root}/stacks/ana/workdir/tool")                               # the module is installed on the stack
os.symlink(HERE, f"{root}/ops")
open(f"{tmp}/private.txt", "w").write("Secretname Lastname==>REDACTED\n")
open(f"{tmp}/token", "w").write(TOKEN + "\n")
os.chmod(f"{tmp}/token", 0o600)
os.makedirs(served)
subprocess.run(["git", "init", "-q", "--bare", "-b", "release", bare], check=True, env=env)
subprocess.run(["git", "init", "-q", "-b", "release", work], check=True, env=env)
base = commit({"app.txt": "v1\n"}, "v1")
push()
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Gitea)
threading.Thread(target=server.serve_forever, daemon=True).start()

GITEA = {"url": f"http://127.0.0.1:{server.server_address[1]}", "repo": "owner/name", "branch": "release",
         "token_file": f"{tmp}/token", "approved_by": "boss", "approved_from": base}


PROTECT = [r"^cv\.md$"]


def conf(gitea=GITEA, **kw):
    p = dict({"gitea": gitea, "dest": "tool", "stacks": ["ana"], "protect": PROTECT, "settle_min": 0}, **kw)
    json.dump({"vm": f"local:{root}", "projects": {"tool": p}}, open(f"{tmp}/projects.json", "w"))


def refused(name, *a):
    """The head on the server is not approved: nothing changes on the stack and nothing is remembered as refused."""
    before = shipped()
    rc, out = publish(*a)
    check(f"{name}: not published", (rc, "waits for approval" in out, shipped(), "tool#refused" in state()), (0, True, before, False))


conf()
rc, out = publish()
check("the starting point is published from the server, with no local checkout", (rc, shipped()), (0, "v1\n"))
check("the token is never printed", TOKEN in out, False)

merged("two", "v2\n", ("boss", "APPROVED"))
rc, out = publish()
check("an approved pull request is published", (rc, shipped()), (0, "v2\n"))

n, head = merged("three", "v3\n")
refused("a merge without approval")
sys.path.insert(0, HERE)
import project_gitea
mirror, = glob.glob(f"{tmp}/**/project-repos/tool.git", recursive=True)
full = project_gitea.git(mirror, "rev-parse", "refs/bridgeai/release").stdout.strip()
for how, rev in (("a branch name", "refs/bridgeai/release"), ("a short commit id", full[:12])):
    check(f"asked about {how}, the check still judges the commit", project_gitea.unapproved(GITEA, mirror, rev)[:1], [full])
refused("--force does not skip the approval", "run", "--force")
rc, out = publish("--dry-run")
check("a dry run says so and fails", (rc, "waits for approval" in out), (1, True))
review(n, "someone-else", "APPROVED", head)
refused("another person's approval")
review(n, "boss", "APPROVED", head, dismissed=True)
refused("a dismissed approval")
review(n, "boss", "APPROVED", head)
review(n, "boss", "REQUEST_CHANGES", head)
refused("changes requested after approving")
review(n, "boss", "COMMENT", head)
refused("a later comment does not undo the request for changes")
review(n, "boss", "APPROVED", head)
rc, out = publish()
check("approving afterwards publishes the same commit", (rc, shipped()), (0, "v3\n"))
good = G("rev-parse", "HEAD")

first = branch("late", "approved text\n")
G("checkout", "-q", "late")
second = commit({"app.txt": "added after the approval\n"}, "more")
G("checkout", "-q", "release"); G("merge", "-q", "--no-ff", "-m", "merge late", "late"); push()
pull(G("rev-parse", "HEAD"), first, ("boss", "APPROVED"))
refused("a commit pushed after the approval")
back(good)

commit({"app.txt": "pushed straight\n"}, "direct")
push()
refused("a direct push")
merged("on-top", "approved on top of a direct push\n", ("boss", "APPROVED"))
refused("an approved pull request does not bless a direct push under it")
back(good)

head = branch("typed", "reviewed\n")
G("merge", "-q", "--no-ff", "--no-commit", "typed")
put({"sneaked.txt": "typed into the merge\n"})
G("add", "-A"); G("commit", "-qm", "merge typed"); push()
pull(G("rev-parse", "HEAD"), head, ("boss", "APPROVED"))
refused("a change typed into the merge commit")
back(good)

head = branch("squashed", "squashed\n")
G("merge", "-q", "--squash", "squashed"); G("commit", "-qm", "squash"); push()
pull(G("rev-parse", "HEAD"), head, ("boss", "APPROVED"))
refused("a squash merge")
back(good)

head = branch("other-base", "other base\n")
G("merge", "-q", "--no-ff", "-m", "merge other-base", "other-base"); push()
pull(G("rev-parse", "HEAD"), head, ("boss", "APPROVED"), base="integration")
refused("a pull request into another branch")
back(good)

G("checkout", "-q", "--orphan", "rewritten")
commit({"app.txt": "rewritten\n"}, "new history")
G("push", "-qf", bare, "rewritten:release"); subprocess.run(["git", "-C", bare, "update-server-info"], check=True, env=env)
rc, out = publish()
check("a rewritten history is refused", (rc, shipped()), (1, "v3\n"))
G("checkout", "-qf", "release"); push()

n, head = merged("revived", "v3r\n", ("boss", "APPROVED"))
review(n, "boss", "REQUEST_CHANGES", head, dismissed=True)
refused("a dismissed request for changes does not revive the older approval")
back(good)

# the branch moves on while a pull request is open: still approved (one merge base, the automatic result)
G("checkout", "-q", "-b", "side-a", "release"); commit({"a.txt": "a\n"}, "a1"); a_head = commit({"a2.txt": "a\n"}, "a2")
G("checkout", "-q", "release"); G("checkout", "-q", "-b", "side-b"); b_head = commit({"b.txt": "b\n"}, "b1")
G("checkout", "-q", "release")
G("merge", "-q", "--no-ff", "-m", "A", "side-a"); push(); pull(G("rev-parse", "HEAD"), a_head, ("boss", "APPROVED"))
G("merge", "-q", "--no-ff", "-m", "B", "side-b"); push()
n = pull(G("rev-parse", "HEAD"), b_head, ("boss", "APPROVED"))
review(n, "boss", "COMMENT", b_head)
rc, out = publish()
check("two pull requests of several commits, the second behind the branch, are published", (rc, "waits" in out, state().get("tool#commit")),
      (0, False, G("rev-parse", "HEAD")))
good = G("rev-parse", "HEAD")

# crossed history: the diff shows only a new file, the merge undoes an approved fix
fork = good
G("checkout", "-q", "-b", "fix", fork); fixed = commit({"app.txt": "FIXED\n"}, "fix")
G("checkout", "-q", "-b", "other", fork); other = commit({"c.txt": "c\n"}, "other")
G("checkout", "-q", "release")
G("merge", "-q", "--no-ff", "-m", "fix", "fix"); push(); pull(G("rev-parse", "HEAD"), fixed, ("boss", "APPROVED"))
G("merge", "-q", "--no-ff", "-m", "other", "other"); push(); pull(G("rev-parse", "HEAD"), other, ("boss", "APPROVED"))
rc, out = publish()
check("the fix is published", (rc, shipped()), (0, "FIXED\n"))
both = G("rev-parse", "HEAD")
G("checkout", "-q", "-b", "crossed", other); G("merge", "-q", "--no-ff", "--no-commit", fixed)
put({"app.txt": "v3\n", "new.txt": "harmless\n"}); G("add", "-A"); G("commit", "-qm", "crossed")
crossed = G("rev-parse", "HEAD")
G("checkout", "-q", "release"); G("merge", "-q", "--no-ff", "-m", "crossed", "crossed"); push()
pull(G("rev-parse", "HEAD"), crossed, ("boss", "APPROVED"))
refused("a crossed history that undoes a fix the shown diff does not mention")
back(both)

# rewound under an open pull request: its base stays above the rewound commit
commit({"sneaked.txt": "below the pull request\n"}, "direct")
under = G("rev-parse", "HEAD")
head = branch("on-direct", "reviewed against the direct push\n")
G("reset", "-q", "--hard", both); G("merge", "-q", "--no-ff", "-m", "merge on-direct", "on-direct"); push()
pull(G("rev-parse", "HEAD"), head, ("boss", "APPROVED"), merge_base=under)
refused("a commit that was below the pull request's base")
back(both)

G("reset", "-q", "--hard", good); push()                                       # someone moves the branch back to an older approved state
rc, out = publish()
check("the branch moving back from what was published is refused", (rc, shipped()), (1, "FIXED\n"))
G("reset", "-q", "--hard", both); push()

head = branch("clash", "one side\n")
commit({"app.txt": "other side\n"}, "direct")
G("merge", "-q", "--no-ff", "clash", check_=False); G("add", "-A"); G("commit", "-qm", "merge clash"); push()
pull(G("rev-parse", "HEAD"), head, ("boss", "APPROVED"))
refused("a merge with its conflict markers committed")
back(both)

# two stacked pull requests: the second undoes the first one's fix, and its diff did not show it when it was approved
G("checkout", "-q", "-b", "stack-fix", both); x = commit({"guard.txt": "closed\n"}, "fix the guard")
G("checkout", "-q", "-b", "stack-top", x); os.remove(f"{work}/guard.txt"); y = commit({"feature.txt": "f\n"}, "feature")
early = now()
G("checkout", "-q", "release")
G("merge", "-q", "--no-ff", "-m", "stack-fix", "stack-fix"); push(); pull(G("rev-parse", "HEAD"), x, ("boss", "APPROVED"))
G("merge", "-q", "--no-ff", "-m", "stack-top", "stack-top"); push()
n = pull(G("rev-parse", "HEAD"), y)
review(n, "boss", "APPROVED", y, submitted_at=early)
refused("an approval given before another pull request was merged")
PRS[n - 1]["merge_base"], right = G("merge-base", both, y), PRS[n - 1]["merge_base"]
review(n, "boss", "APPROVED", y)
refused("approved late, on a diff that starts before the other pull request (it hides the undoing)")
PRS[n - 1]["merge_base"] = right
rc, out = publish()
check("approved again against what the branch had: published", (rc, "waits" in out), (0, False))
both = G("rev-parse", "HEAD")


def landed(head, *, approved_at=None, merge_base=None):
    """A pull request that fast-forwarded or rebased: the branch's tip is what it left."""
    push()
    n = pull(G("rev-parse", "HEAD"), head, merge_base=merge_base or G("merge-base", both, head))
    review(n, "boss", "APPROVED", head, **({"submitted_at": approved_at} if approved_at else {}))


G("checkout", "-q", "-b", "ff", both); commit({"ff1.txt": "1\n"}, "ff one"); h = commit({"ff2.txt": "2\n"}, "ff two")
G("checkout", "-q", "release"); G("merge", "-q", "--ff-only", "ff"); landed(h)
rc, out = publish()
check("a fast-forward of several commits is published", (rc, "waits" in out, state().get("tool#commit")), (0, False, h))
both = h

G("checkout", "-q", "-b", "rb", both); c1 = commit({"rb.txt": "rb\n"}, "to be rebased")
G("checkout", "-q", "release"); merged("moved", "moved on\n", ("boss", "APPROVED")); moved = G("rev-parse", "HEAD")
G("cherry-pick", c1); push()
n = pull(G("rev-parse", "HEAD"), c1, ("boss", "APPROVED"), merge_base=both)
rc, out = publish()
check("rebased copies of the approved commits are published", (rc, "waits" in out), (0, False))
both = G("rev-parse", "HEAD")

G("checkout", "-q", "-b", "rb2", both); c2 = commit({"rb2.txt": "as reviewed\n"}, "rebased with a change")
G("checkout", "-q", "release"); G("cherry-pick", c2); put({"extra.txt": "slipped in\n"}); G("add", "-A"); G("commit", "-q", "--amend", "--no-edit")
push(); pull(G("rev-parse", "HEAD"), c2, ("boss", "APPROVED"), merge_base=both)
refused("a rebased copy with something added")
back(both)

G("checkout", "-q", "-b", "ff-fix", both); x = commit({"guard.txt": "closed again\n"}, "fix")
G("checkout", "-q", "-b", "ff-top", x); os.remove(f"{work}/guard.txt"); y = commit({"feature2.txt": "f\n"}, "feature two")
early = now()
G("checkout", "-q", "release"); G("merge", "-q", "--ff-only", "ff-fix"); landed(x)
G("merge", "-q", "--ff-only", "ff-top"); landed(y, approved_at=early, merge_base=both)
refused("stacked fast-forwards approved early (the walk stops where the other one landed)")
back(both)

G("checkout", "-q", "-b", "o1", both); o1 = commit({"o1.txt": "1\n"}, "o1")
G("checkout", "-q", "-b", "o2", both); commit({"o2.txt": "2\n"}, "o2")
G("checkout", "-q", "release"); G("merge", "-q", "--no-ff", "-m", "octopus", "o1", "o2"); push()
pull(G("rev-parse", "HEAD"), o1, ("boss", "APPROVED"))
refused("an octopus merge")
back(both)

G("checkout", "-q", "-b", "edits", both); e = commit({"app.txt": "edited by the pull request\n"}, "edit")
G("checkout", "-q", "-b", "removes", both); os.remove(f"{work}/app.txt"); G("add", "-A"); G("commit", "-qm", "remove"); r = G("rev-parse", "HEAD")
G("checkout", "-q", "release"); G("merge", "-q", "--no-ff", "-m", "removes", "removes"); push()
pull(G("rev-parse", "HEAD"), r, ("boss", "APPROVED"))
G("merge", "-q", "--no-ff", "edits", check_=False); G("add", "-A"); G("commit", "-qm", "keep it"); push()
pull(G("rev-parse", "HEAD"), e, ("boss", "APPROVED"))
refused("a modify/delete conflict resolved by hand")
back(both)

G("checkout", "-q", "-b", "p1", both); p1 = commit({"p1.txt": "1\n"}, "p1")
G("checkout", "-q", "-b", "p2"); p2 = commit({"p2.txt": "2\n"}, "p2")
G("checkout", "-q", "release")
tree = G("merge-tree", "--write-tree", both, p2).split()[0]
G("reset", "-q", "--hard", G("commit-tree", tree, "-p", both, "-p", p2, "-p", p1, "-m", "three parents")); push()
pull(G("rev-parse", "HEAD"), p2, ("boss", "APPROVED"))
refused("a merge with three parents, even of approved commits")
back(both)

closed = merged("never", "closed, not merged\n", ("boss", "APPROVED"))[0]
PRS[closed - 1]["merged"] = False
refused("a pull request that was not merged")
PRS[closed - 1]["merged"] = True
pull(G("rev-parse", "HEAD"), base)                                          # a second entry for the same commit, with no review
rc, out = publish()
check("two pull requests recorded on one commit: the approved one counts", (rc, "waits" in out), (0, False))
both = G("rev-parse", "HEAD")

kept, keep_state = G("rev-parse", "HEAD"), open(f"{tmp}/state/projects.json").read()
os.remove(f"{tmp}/state/projects.json")
G("checkout", "-q", "--orphan", "again"); commit({"app.txt": "other history\n"}, "other"); G("push", "-qf", bare, "again:release")
subprocess.run(["git", "-C", bare, "update-server-info"], check=True, env=env)
rc, out = publish()
check("a history without the starting point is refused on a first run too", (rc, "approved_from" in out or "Problem" in out), (1, True))
G("checkout", "-qf", "release"); push(); open(f"{tmp}/state/projects.json", "w").write(keep_state)

merged("four", "v4\n", ("boss", "APPROVED"))


def fails_closed(name, **changes):
    before = shipped()
    conf(**changes)
    rc, out = publish()
    check(f"{name}: publishes nothing", (rc, shipped(), TOKEN in out), (1, before, False))


fails_closed("a misspelt approval key", gitea={**{k: v for k, v in GITEA.items() if k != "approved_by"}, "approve_by": "boss"})
fails_closed("a starting point without an approver", gitea={k: v for k, v in GITEA.items() if k != "approved_by"})
put({"notes.txt": "from the working folder\n"})
fails_closed("unapprovable extra files", extra=["notes.txt"], src=work)
fails_closed("both approval keys misspelt", gitea={**{k: v for k, v in GITEA.items() if not k.startswith("approv")}, "aproved_by": "boss"})
fails_closed("approval keys outside the gitea block", gitea={k: v for k, v in GITEA.items() if not k.startswith("approv")},
             approved_by="boss", approved_from=base)
os.remove(f"{work}/notes.txt")
fails_closed("an address with credentials in it", gitea=dict(GITEA, url="http://x:y@127.0.0.1:1"))
fails_closed("a branch that reads as an option", gitea=dict(GITEA, branch="--upload-pack=x"))
open(f"{tmp}/wrong", "w").write("not-the-token\n")
os.chmod(f"{tmp}/wrong", 0o600)
fails_closed("a wrong token", gitea=dict(GITEA, token_file=f"{tmp}/wrong"))
os.chmod(f"{tmp}/token", 0o644)
fails_closed("a token file others can read", gitea=GITEA)
os.chmod(f"{tmp}/token", 0o600)
conf()
MODE["redirect"] = True
del SEEN[:]
rc, out = publish()
check("a redirect from the API is not followed", (rc, any(p == "/elsewhere" for p, _ in SEEN)), (1, False))
MODE["redirect"] = False
stolen = []


class Thief(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        stolen.append(self.headers.get("Authorization"))
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="t"')
        self.end_headers()


thief = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Thief)
threading.Thread(target=thief.serve_forever, daemon=True).start()
MODE["git-redirect"] = thief.server_address[1]
rc, out = publish()
check("a redirect of the fetch never gets the token", (rc, any(stolen)), (1, False))
del MODE["git-redirect"]
thief.shutdown()
fails_closed("a starting point that is not a commit id", gitea=dict(GITEA, approved_from="refs/bridgeai/release"))
conf()
rc, out = publish()
check("and with everything in order the approved release goes out", (rc, shipped()), (0, "v4\n"))

mirror = f"{tmp}/state/project-repos/tool.git"
kept = "".join(open(os.path.join(d, f), errors="replace").read() for d, _, fs in os.walk(mirror) for f in fs if f in ("config", "FETCH_HEAD", "packed-refs"))
check("the token is not stored in the publisher's repository", (os.path.isdir(mirror), TOKEN in kept), (True, False))

os.makedirs(f"{mirror}/refs/bridgeai", exist_ok=True)
open(f"{mirror}/refs/bridgeai/release.lock", "w").close()                  # what a power cut during a fetch leaves
merged("locked", "v4b\n", ("boss", "APPROVED"))
rc, out = publish()
check("a lock left by a cut run does not stop publishing for good", (rc, shipped()), (0, "v4b\n"))

evil = subprocess.run(["git", "-C", work, "hash-object", "-w", "--stdin"], input="x", capture_output=True, text=True, env=env).stdout.strip()
sys.path.insert(0, HERE)
import project_publish
check("a tree entry that leaves its folder is not a safe name",
      [project_publish.safe_path(p) for p in ("/etc/x", "a/../x", "a/.GIT/x", "a//x", "a/b.c", ".gitignore")],
      [False, False, False, False, True, True])

merged("five", "v5\n")
conf(gitea={k: v for k, v in GITEA.items() if k not in ("approved_by", "approved_from")})
rc, out = publish()
check("without approved_by the branch is published as it is", (rc, shipped()), (0, "v5\n"))

# without "gitea": an "extra" file of the working folder never replaces the committed one
put({"app.txt": "work in progress\n"})
json.dump({"vm": f"local:{root}", "projects": {"tool": {"src": work, "ref": "release", "extra": ["app.txt"], "dest": "tool",
                                                        "stacks": ["ana"], "protect": PROTECT, "settle_min": 0}}}, open(f"{tmp}/projects.json", "w"))
rc, out = publish("run", "--force")
check("a committed file listed in extra ships as committed", (rc, shipped()), (0, "v5\n"))

server.shutdown()
print("\n".join(fails) or "project_gitea_selftest: all ok")
sys.exit(1 if fails else 0)
