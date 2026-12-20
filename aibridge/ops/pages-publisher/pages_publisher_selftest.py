#!/usr/bin/env python3
"""Offline test of the Pages publisher (publish-from-gitea.sh + check-new-assets.py) on throwaway git repos and stub deploys: the seed, a bot push,
a deploy that confirms nothing (the case that fooled the first version), the retry backoff, uncommitted and unpushed local work, the lock, the gate
for files that do not exist yet, and the status branch the bot reads.

Run from anywhere:  python3 -I ops/pages-publisher/pages_publisher_selftest.py
"""
import json, os, subprocess, sys, tempfile
import atexit as _a, shutil as _s, signal as _g
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_a.register(_s.rmtree, tempfile.tempdir, True)
_g.signal(_g.SIGTERM, lambda *_: sys.exit(143))
HERE = os.path.dirname(os.path.abspath(__file__))
PUB, GATE = os.path.join(HERE, "publish-from-gitea.sh"), os.path.join(HERE, "check-new-assets.py")
ok = True
def chk(what, cond, detail=None):
    global ok; ok &= bool(cond); print(("ok   " if cond else "FAIL ") + what + ("" if cond or detail is None else f"  [{detail!r}]"), flush=True)

T = tempfile.mkdtemp()
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
def git(*a, cwd=None):
    return subprocess.run(["git", *a], cwd=cwd, env=ENV, capture_output=True, text=True)
def sh(path, body):
    open(path, "w").write("#!/bin/bash\n" + body); os.chmod(path, 0o755); return path

origin, src, site = f"{T}/o.git", f"{T}/src", f"{T}/sites/demo"
git("init", "-q", "--bare", "-b", "main", origin); git("clone", "-q", origin, src); os.makedirs(f"{T}/sites")
git("clone", "-q", origin, site); git("checkout", "-q", "-b", "main", cwd=site)
os.makedirs(f"{site}/ev"); open(f"{site}/index.html", "w").write('<img src="ev/a.avif"><img src="gone-already.avif">\n'); open(f"{site}/ev/a.avif", "w").write("x")
git("add", "-A", cwd=site); git("commit", "-q", "-m", "v1", cwd=site); git("remote", "rename", "origin", "gitea", cwd=site); git("push", "-q", "gitea", "main", cwd=site)
git("checkout", "-q", "-B", "main", "origin/main", cwd=src) if git("fetch", "-q", cwd=src).returncode == 0 and False else git("pull", "-q", "origin", "main", cwd=src)
state = f"{T}/state"; os.makedirs(state)
open(f"{state}/.published-demo", "w").write(git("rev-parse", "HEAD", cwd=site).stdout)   # seeded, as the install does
deploys = f"{T}/deploys.txt"
ok_sh = sh(f"{T}/ok.sh", f'echo "deploy $1" >> {deploys}\necho "✨ Deployment complete! Take a peek over at https://x.pages.dev"\n')
silent = sh(f"{T}/silent.sh", 'echo "Getting User settings..."\necho "Logs were written to /x.log"\necho "== cache == ok"\n')   # a rejected token: no error word, no success
auth = sh(f"{T}/auth.sh", 'echo "Authentication error [code: 10000]"\n')
bad = sh(f"{T}/bad.sh", 'echo "wrangler Error: boom"\n')
def run(deploy, retry=600, status="publish-status", links=None):
    env = dict(os.environ, SITES_DIR=f"{T}/sites", STATE_DIR=state, DEPLOY_CMD=deploy, GATE=GATE, RETRY_AFTER=str(retry), STATUS_REF=status)
    env.pop("LINKS", None)   # unset: the check installed beside the publisher
    if links: env["LINKS"] = links
    return subprocess.run(["bash", PUB, "demo"], env=env, capture_output=True, text=True)
def bot(shell_edit, msg):
    git("pull", "-q", "origin", "main", cwd=src)
    shell_edit(); git("add", "-A", cwd=src); git("commit", "-q", "-m", msg, cwd=src); git("push", "-q", "origin", "main", cwd=src)
def write(path, text):
    def f():
        os.makedirs(os.path.dirname(f"{src}/{path}") or src, exist_ok=True); open(f"{src}/{path}", "w").write(text)
    return f
def n_deploys():
    return len(open(deploys).read().splitlines()) if os.path.exists(deploys) else 0
def log():
    return open(f"{state}/publish-demo.log").read() if os.path.exists(f"{state}/publish-demo.log") else ""
def status():
    r = subprocess.run(["git", f"--git-dir={origin}", "show", "publish-status:status.json"], capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 else None
def head(): return git(f"--git-dir={origin}", "rev-parse", "main").stdout.strip()

run(ok_sh); chk("seeded: nothing is published at start, no status written", n_deploys() == 0 and status() is None)
bot(write("index.html", '<img src="ev/a.avif"><img src="gone-already.avif"><img src="ev/new.avif">\n'), "tile without image")
run(ok_sh)
s = status()
chk("a commit introducing a missing image is blocked, nothing deployed", n_deploys() == 0 and "BLOCKED" in log() and "ev/new.avif" in log())
chk("the status branch says blocked for that commit and names the file", s and s["state"] == "blocked" and s["sha"] == head() and any("ev/new.avif" in m for m in s["missing"]), s)
chk("an image that was ALREADY missing in the live site is not reported", s and not any("gone-already" in m for m in s["missing"]))
n = log().count("BLOCKED"); run(ok_sh); run(ok_sh)
chk("a blocked commit is logged once, not every tick", log().count("BLOCKED") == n)
bot(write("ev/new.avif", "x"), "add the image")
run(ok_sh); s = status()
chk("once a commit adds the file it is published by itself, and the status says published", n_deploys() == 1 and s and s["state"] == "published" and s["sha"] == head(), s)
chk("the site tree (main) never gets the status file", subprocess.run(["git", f"--git-dir={origin}", "ls-tree", "-r", "--name-only", "main"], capture_output=True, text=True).stdout.count("status.json") == 0)
bot(write("p.html", "<p>x</p>\n"), "v3")
run(silent); s = status()
chk("a deploy with no success line (token rejected, no error word) is a failure, not marked published", n_deploys() == 1 and "FAILED" in log()
    and open(f"{state}/.published-demo").read().strip() != head())
chk("the status says failed", s and s["state"] == "failed" and s["sha"] == head(), s)
m = log().count("publishing"); run(ok_sh)
chk("right after a failure it does NOT retry (backoff)", log().count("publishing") == m and n_deploys() == 1)
run(auth, retry=0); s = status()
chk("an authentication failure says the operator has to renew the token", s and s["state"] == "failed" and "token" in s["note"] and "operator" in s["note"], s)
run(ok_sh, retry=0); s = status()
chk("after the backoff it retries, publishes and the status becomes published", n_deploys() == 2 and s and s["state"] == "published", s)
bot(write("p.html", "<p>y</p>\n"), "v4"); run(bad, retry=0)
chk("an explicit error is a failure too", n_deploys() == 2 and status()["state"] == "failed")
run(ok_sh, retry=0); run(ok_sh, retry=0)
chk("it recovers, and a published sha never repeats", n_deploys() == 3)
count = int(git(f"--git-dir={origin}", "rev-list", "--count", "publish-status").stdout.strip())
chk("the status branch stays ONE commit however many decisions were written (force-pushed)", count == 1, count)
open(f"{site}/scratch.txt", "w").write("local"); bot(write("p.html", "<p>z</p>\n"), "v5"); run(ok_sh, retry=0)
chk("uncommitted local work blocks everything: nothing merged or published", n_deploys() == 3 and "local work" in log())
os.remove(f"{site}/scratch.txt"); run(ok_sh, retry=0)
chk("work gone: the pending push is published", n_deploys() == 4)
open(f"{site}/p.html", "w").write("mine\n"); git("commit", "-qam", "mine", cwd=site); bot(write("p.html", "<p>w</p>\n"), "v6"); run(ok_sh, retry=0)
chk("a local commit not on Gitea is never overwritten", n_deploys() == 4 and open(f"{site}/p.html").read() == "mine\n")
r = run(ok_sh, retry=0, status="")
chk("STATUS_REF empty turns the status off and nothing else changes", r.returncode == 0)
chk("a path-like site name is refused", subprocess.run(["bash", PUB, "../etc"], env=dict(os.environ, SITES_DIR=f"{T}/sites", STATE_DIR=state), capture_output=True).returncode == 2)
chk("the shipped service and timer are valid and the timer fires every 30 s",
    "ExecStart=%h/sitios-tools/publish-from-gitea.sh %i" in open(f"{HERE}/publish@.service").read() and "OnUnitActiveSec=30" in open(f"{HERE}/publish@.timer").read())

# a deploy that confirmed, with a failing cache check of the public address: published with a warning, never retried because of it
warn_sh = sh(f"{T}/warn.sh", f'echo "deploy $1" >> {deploys}\necho "FALLA la home no responde 200 (HTTP )"\necho "!! CACHÉ MAL en demo"\necho "✨ Deployment complete! Take a peek over at https://x.pages.dev"\n')
git("fetch", "-q", "gitea", cwd=site); git("reset", "-q", "--hard", "gitea/main", cwd=site); git("clean", "-fdq", cwd=site)   # the earlier scenarios left local work in the clone
run(ok_sh, retry=0)
n0 = n_deploys()
bot(write("p.html", "<p>cache</p>\n"), "v7"); run(warn_sh, retry=600); s = status()
chk("a confirmed deploy whose public-address check failed is published, with the warning in the status", n_deploys() == n0 + 1 and s and s["state"] == "published" and "public address" in s["note"], s)
chk("...marked as published in the log and the marker", open(f"{state}/.published-demo").read().strip() == head() and "published" in log().splitlines()[-1] and "warning" in log().splitlines()[-1], log().splitlines()[-1])
run(warn_sh, retry=600)
chk("...and the same commit is not deployed again", n_deploys() == n0 + 1)
hard = sh(f"{T}/hard.sh", 'echo "ABORTA: no es repo git"\necho "Deployment complete!"\n')
bot(write("p.html", "<p>hard</p>\n"), "v8"); run(hard, retry=600)
chk("an ABORTA line is still a failure even if a success line follows", status()["state"] == "failed")

# ---- symlinks: the uploader follows them, so none may lead out of the site. The stand-in uploader copies the clone FOLLOWING links ----
git("fetch", "-q", "gitea", cwd=site); git("reset", "-q", "--hard", "gitea/main", cwd=site); git("clean", "-fdq", cwd=site)
TOKEN = "SYNTHETIC-PUBLISHER-TOKEN"
secret = f"{T}/sites/token.env"; open(secret, "w").write(TOKEN + "\n")   # beside the clone, as ~/.cloudflare.env is outside it
up = f"{T}/uploaded"
follow = sh(f"{T}/follow.sh", f'echo "deploy $1" >> {deploys}\nrm -rf {up}; cp -rL "$SITES_DIR/$1" {up} 2>/dev/null\necho "Deployment complete!"\n')
def leaked():
    return any(TOKEN.encode() in open(os.path.join(d, f), "rb").read() for d, _, fs in os.walk(up) for f in fs)
def link(path, target):
    def f():
        os.makedirs(os.path.dirname(f"{src}/{path}"), exist_ok=True); os.symlink(target, f"{src}/{path}")
    return f
def several(*edits):
    def f():
        for e in edits: e()
    return f
def drop(*paths):
    def f():
        for p in paths: os.remove(f"{src}/{p}")
    return f
def refused(what, edit, names, undo):
    n0 = n_deploys()
    bot(edit, what); run(follow, retry=0); s = status()
    chk(f"symlink refused: {what}: nothing uploaded, status blocked and names it",
        n_deploys() == n0 and not leaked() and s and s["state"] == "blocked" and s["sha"] == head() and all(n in s["note"] for n in names), (n_deploys() - n0, s))
    chk(f"...and the status does not carry the target ({what})", s and TOKEN not in json.dumps(s) and secret not in json.dumps(s), s)
    bot(drop(*undo), "undo " + what)

refused("an absolute link to a file outside", link("x", secret), ["x"], ["x"])
n = log().count("leads out of the site tree"); bot(link("x", secret), "x again"); run(follow); run(follow); run(follow)
chk("a refused commit is logged once, not every tick", log().count("leads out of the site tree") == n + 1)
bot(drop("x"), "undo x again")
refused("an absolute link, even to a file of the site", link("abs", f"{site}/index.html"), ["abs"], ["abs"])
refused("a relative link that climbs out", link("ev/up", "../../token.env"), ["ev/up"], ["ev/up"])
# c reads as "token.env" inside the tree when the text is simplified; followed as the system follows it (a/l is a link to b) it is outside
refused("a chain through a linked folder", several(write("b/f.txt", "f"), link("a/l", "../b"), link("c", "a/l/../../token.env")), ["c"], ["c", "a/l", "b/f.txt"])
refused("a chain of links ending outside", several(link("one", "two"), link("two", secret)), ["one", "two"], ["one", "two"])
refused("a linked folder that leads out", link("outdir", ".."), ["outdir"], ["outdir"])
refused("a link into .git (the clone's own files)", link("cfg", ".git/config"), ["cfg"], ["cfg"])
refused("a link to the whole tree (it holds .git in the clone)", link("ev/root", ".."), ["ev/root"], ["ev/root"])
refused("a loop", several(link("l1", "l2"), link("l2", "l1")), ["l1", "l2"], ["l1", "l2"])
refused("a link to the folder that holds it (a walk never ends)", link("ev/self", "."), ["ev/self"], ["ev/self"])
refused("two folders linking into each other (a walk never ends)",
        several(write("m/f.txt", "f"), write("n/f.txt", "f"), link("m/to-n", "../n"), link("n/to-m", "../m")), ["m/to-n", "n/to-m"], ["m/to-n", "n/to-m", "m/f.txt", "n/f.txt"])

n0 = n_deploys()
bot(several(link("latest.avif", "ev/a.avif"), link("pics", "ev"), link("ev/home.html", "../index.html"), link("chain.html", "pics/home.html"),
            link("later.html", "not-yet.html")), "links that stay inside")
run(follow, retry=0); s = status()
chk("links that stay inside the tree are published, chains and linked folders too",
    n_deploys() == n0 + 1 and s["state"] == "published" and open(f"{up}/chain.html").read() == open(f"{up}/index.html").read()
    and os.path.isfile(f"{up}/pics/a.avif") and not leaked(), s)

def sync_clone():   # the clone already at the pushed commit, as after any tick
    git("fetch", "-q", "gitea", cwd=site); git("reset", "-q", "--hard", "gitea/main", cwd=site); git("clean", "-fdq", cwd=site)
bot(write("p.html", "<p>folder</p>\n"), "clean commit"); sync_clone()
os.symlink(secret, f"{site}/untracked")
n0 = n_deploys(); run(follow, retry=0); s = status()
chk("a link that is only in the clone's folder, which is what is uploaded, is refused too",
    n_deploys() == n0 and not leaked() and s["state"] == "blocked" and "untracked" in s["note"], s)
os.remove(f"{site}/untracked")
bot(link("committed", secret), "a link in the commit"); sync_clone()
os.remove(f"{site}/committed"); open(f"{site}/committed", "w").write("plain")
n0 = n_deploys(); run(follow, retry=0); s = status()
chk("the COMMIT is judged, also when the folder no longer shows its link", n_deploys() == n0 and s["state"] == "blocked" and s["sha"] == head(), s)
sync_clone(); bot(drop("committed"), "undo")
n0 = n_deploys(); run(follow, retry=0, links=f"{T}/no-such-check.py"); s = status()
chk("a symlink check that cannot run publishes nothing and says so", n_deploys() == n0 and s["state"] == "failed" and "symlinks" in s["note"], s)
run(follow, retry=0)
chk("...and with the check back the same commit is published", n_deploys() == n0 + 1 and status()["state"] == "published")
print("ALL OK" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
