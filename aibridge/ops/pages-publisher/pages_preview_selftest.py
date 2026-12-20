#!/usr/bin/env python3
"""Offline test of the PREVIEW publisher (publish-preview.sh + deploy-preview.sh): a bot's push to the dev branch becomes a Pages preview, never touches
production or the working clone, shows broken references instead of blocking, and says what happened on the preview-status branch.

Run from anywhere:  python3 -I ops/pages-publisher/pages_preview_selftest.py
"""
import json, os, subprocess, sys, tempfile
import atexit as _a, shutil as _s, signal as _g
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_a.register(_s.rmtree, tempfile.tempdir, True)
_g.signal(_g.SIGTERM, lambda *_: sys.exit(143))
HERE = os.path.dirname(os.path.abspath(__file__))
PREV, GATE, DEPLOY = (os.path.join(HERE, n) for n in ("publish-preview.sh", "check-new-assets.py", "deploy-preview.sh"))
ok = True
def chk(what, cond, detail=None):
    global ok; ok &= bool(cond); print(("ok   " if cond else "FAIL ") + what + ("" if cond or detail is None else f"  [{detail!r}]"), flush=True)

T = tempfile.mkdtemp()
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
def git(*a, cwd=None): return subprocess.run(["git", *a], cwd=cwd, env=ENV, capture_output=True, text=True)
def sh(path, body):
    open(path, "w").write("#!/bin/bash\n" + body); os.chmod(path, 0o755); return path

origin, src, site = f"{T}/o.git", f"{T}/src", f"{T}/sites/demo"
git("init", "-q", "--bare", "-b", "main", origin); git("clone", "-q", origin, src); os.makedirs(f"{T}/sites")
git("clone", "-q", origin, site); git("checkout", "-q", "-b", "main", cwd=site)
os.makedirs(f"{site}/ev"); open(f"{site}/index.html", "w").write('<img src="ev/a.avif">\n'); open(f"{site}/ev/a.avif", "w").write("x")
git("add", "-A", cwd=site); git("commit", "-q", "-m", "v1", cwd=site); git("remote", "rename", "origin", "gitea", cwd=site); git("push", "-q", "gitea", "main", cwd=site)
git("pull", "-q", "origin", "main", cwd=src)
prod_sha = git("rev-parse", "HEAD", cwd=site).stdout.strip()
state = f"{T}/state"; os.makedirs(state); open(f"{state}/.published-demo", "w").write(prod_sha)   # production: v1 is live
calls = f"{T}/calls.txt"
ok_sh = sh(f"{T}/ok.sh", f'echo "deploy $1 $2" >> {calls}\necho "✨ Deployment complete! Take a peek over at https://267c4588.demo-qe9.pages.dev"\n')
silent = sh(f"{T}/silent.sh", 'echo "Getting User settings..."\necho "Logs were written to /x.log"\n')
auth = sh(f"{T}/auth.sh", 'echo "Authentication error [code: 10000]"\n')
def run(deploy, retry=600, status="preview-status", branch="dev"):
    return subprocess.run(["bash", PREV, "demo", branch], env=dict(os.environ, SITES_DIR=f"{T}/sites", STATE_DIR=state, DEPLOY_CMD=deploy, GATE=GATE,
                                                                   RETRY_AFTER=str(retry), STATUS_REF=status), capture_output=True, text=True)
def bot(edit, msg, branch="dev"):
    git("fetch", "-q", "origin", cwd=src)
    if git("rev-parse", "--verify", "-q", f"origin/{branch}", cwd=src).returncode == 0:
        git("checkout", "-q", "-B", branch, f"origin/{branch}", cwd=src)
    else:
        git("checkout", "-q", "-B", branch, "origin/main", cwd=src)
    edit(); git("add", "-A", cwd=src); git("commit", "-q", "-m", msg, cwd=src); git("push", "-q", "origin", branch, cwd=src)
def write(path, text):
    def f():
        os.makedirs(os.path.dirname(f"{src}/{path}") or src, exist_ok=True); open(f"{src}/{path}", "w").write(text)
    return f
def n_calls(): return len(open(calls).read().splitlines()) if os.path.exists(calls) else 0
def log(): return open(f"{state}/preview-demo.log").read() if os.path.exists(f"{state}/preview-demo.log") else ""
def status():
    r = subprocess.run(["git", f"--git-dir={origin}", "show", "preview-status:status.json"], capture_output=True, text=True)
    return json.loads(r.stdout) if r.returncode == 0 else None
def dev(): return git(f"--git-dir={origin}", "rev-parse", "dev").stdout.strip()

r = run(ok_sh)
chk("no dev branch yet: nothing happens, quietly", r.returncode == 0 and n_calls() == 0 and status() is None)
bot(write("index.html", '<img src="ev/a.avif"><p>nuevo</p>\n'), "first change")
run(ok_sh); s = status()
chk("a push to dev is deployed as a preview of THAT branch", n_calls() == 1 and open(calls).read().split() == ["deploy", "demo", "dev"], open(calls).read() if os.path.exists(calls) else None)
chk("the status says published, for that commit, with the branch address built from wrangler's hash address",
    s and s["state"] == "published" and s["sha"] == dev() and s["url"] == "https://dev.demo-qe9.pages.dev" and s["deploy_url"] == "https://267c4588.demo-qe9.pages.dev", s)
chk("nothing is flagged missing when the preview has no new broken reference", s and s["missing"] == [], s)
n = n_calls(); run(ok_sh); run(ok_sh)
chk("a previewed commit is not previewed again", n_calls() == n)
chk("production is untouched: marker and working clone stay where they were",
    open(f"{state}/.published-demo").read().strip() == prod_sha and git("rev-parse", "HEAD", cwd=site).stdout.strip() == prod_sha and git("branch", "--show-current", cwd=site).stdout.strip() == "main")
bot(write("index.html", '<img src="ev/a.avif"><img src="ev/nuevo.avif">\n'), "a tile whose picture is not there yet")
run(ok_sh); s = status()
chk("a commit with a broken reference is STILL previewed (the person must see it), and the status names the missing file",
    n_calls() == 2 and s["state"] == "published" and any("ev/nuevo.avif" in m for m in s["missing"]), s)
bot(write("p.html", "<p>otra</p>\n"), "more"); run(silent); s = status()
chk("a deploy with no success line is a failed preview, not marked, and the status says failed", s and s["state"] == "failed" and s["sha"] == dev() and n_calls() == 2, s)
m = log().count("previewing"); run(ok_sh)
chk("right after a failure it does not retry (backoff)", log().count("previewing") == m)
run(auth, retry=0); s = status()
chk("an authentication failure tells the operator to renew the token", s and s["state"] == "failed" and "token" in s["note"] and "operator" in s["note"], s)
run(ok_sh, retry=0); s = status()
chk("after the backoff it retries and the status becomes published", n_calls() == 3 and s["state"] == "published" and s["sha"] == dev(), s)
count = int(git(f"--git-dir={origin}", "rev-list", "--count", "preview-status").stdout.strip())
chk("the status branch stays ONE commit", count == 1, count)
chk("the production status branch is not touched by the preview publisher", subprocess.run(["git", f"--git-dir={origin}", "rev-parse", "--verify", "-q", "publish-status"], capture_output=True).returncode != 0)
chk("STATUS_REF empty turns the status off", run(ok_sh, retry=0, status="").returncode == 0)
chk("a path-like site or branch name is refused", subprocess.run(["bash", PREV, "../etc"], env=dict(os.environ, SITES_DIR=f"{T}/sites", STATE_DIR=state), capture_output=True).returncode == 2
    and subprocess.run(["bash", PREV, "demo", "../x"], env=dict(os.environ, SITES_DIR=f"{T}/sites", STATE_DIR=state), capture_output=True).returncode == 2)
# deploy-preview.sh itself: the guards that run before wrangler (no network, no token needed)
fake_home = f"{T}/home"; os.makedirs(f"{fake_home}/sites"); open(f"{fake_home}/.cloudflare.env", "w").write("export CF_API_TOKEN=x\nexport CF_ACCOUNT_ID=y\n")
r = subprocess.run(["bash", DEPLOY, "demo", "dev"], env=dict(os.environ, HOME=fake_home), capture_output=True, text=True)
chk("deploy-preview.sh: a site that is not a git repo is refused before anything is sent", r.returncode == 1 and "no es repo git" in r.stdout, r.stdout[-120:])
chk("deploy-preview.sh: valid shell, deploys a BRANCH with --branch and the project is the site", subprocess.run(["bash", "-n", DEPLOY]).returncode == 0
    and '--branch="$branch"' in open(DEPLOY).read() and '--project-name="$site"' in open(DEPLOY).read() and "git -C \"$d\" archive \"$sha\"" in open(DEPLOY).read() and "rev-parse --verify -q \"$REMOTE/$branch^{commit}\"" in open(DEPLOY).read())
chk("the shipped preview service and timer are valid, every 30 s", "ExecStart=%h/sitios-tools/publish-preview.sh %i dev" in open(f"{HERE}/preview@.service").read() and "OnUnitActiveSec=30" in open(f"{HERE}/preview@.timer").read())


# ---- symlinks, with the REAL deploy-preview.sh and a stand-in npx that uploads FOLLOWING links, as an uploader would ----
TOKEN = "SYNTHETIC-PUBLISHER-TOKEN"
home, fake_bin, up, npx_calls = f"{T}/home2", f"{T}/bin", f"{T}/uploaded", f"{T}/npx.txt"
os.makedirs(home); os.makedirs(fake_bin); os.symlink(f"{T}/sites", f"{home}/sites")
open(f"{home}/.cloudflare.env", "w").write(f"export CF_API_TOKEN={TOKEN}\nexport CF_ACCOUNT_ID=y\n")
sh(f"{fake_bin}/npx", f'echo "$@" >> {npx_calls}\nrm -rf {up}; cp -rL "$4" {up}\necho "✨ Deployment complete! Take a peek over at https://1a2b.demo-qe9.pages.dev"\n')
E = dict(os.environ, HOME=home, PATH=fake_bin + os.pathsep + os.environ["PATH"], SITES_DIR=f"{T}/sites", STATE_DIR=state, GATE=GATE, RETRY_AFTER="0")
E.pop("LINKS", None)
def real(links=None):
    return subprocess.run(["bash", PREV, "demo", "dev"], env=dict(E, DEPLOY_CMD=DEPLOY, **({"LINKS": links} if links else {})), capture_output=True, text=True)
def direct():
    return subprocess.run(["bash", DEPLOY, "demo", "dev"], env=E, capture_output=True, text=True)
def uploads(): return len(open(npx_calls).read().splitlines()) if os.path.exists(npx_calls) else 0
def leaked():
    return any(TOKEN.encode() in open(os.path.join(d, f), "rb").read() for d, _, fs in os.walk(up) for f in fs)
def link(path, target):
    def f(): os.symlink(target, f"{src}/{path}")
    return f
for what, target in (("an absolute link to the token file", f"{home}/.cloudflare.env"), ("a relative link that climbs to it", "../../.cloudflare.env"),
                     ("a link into the clone's .git", ".git/config")):
    bot(link("x", target), what); real(); s = status()
    chk(f"preview refuses {what}: nothing uploaded, status blocked and names it",
        uploads() == 0 and not leaked() and s["state"] == "blocked" and s["sha"] == dev() and "(x)" in s["note"] and s["url"] == "", s)
    r = direct()
    chk(f"deploy-preview.sh run by hand refuses it too ({what}), and nothing is uploaded",
        r.returncode == 1 and "ABORTA" in r.stdout and uploads() == 0 and not os.path.exists(f"{home}/deploy-tmp/demo.preview.tree"), r.stdout[-200:])
    bot(lambda: os.remove(f"{src}/x"), "undo")
n = log().count("PREVIEW BLOCKED"); bot(link("x", f"{home}/.cloudflare.env"), "again"); real(); real()
chk("a blocked preview is logged once", log().count("PREVIEW BLOCKED") == n + 1)
bot(lambda: (os.remove(f"{src}/x"), os.symlink("index.html", f"{src}/copy.html"), os.symlink("ev", f"{src}/pics")), "links that stay inside")
real(); s = status()
chk("links that stay inside are previewed and work",
    uploads() == 1 and s["state"] == "published" and s["sha"] == dev() and open(f"{up}/copy.html").read() == open(f"{up}/index.html").read()
    and os.path.isfile(f"{up}/pics/a.avif") and not leaked(), s)
# deploy-preview.sh checks twice, the commit before unpacking and the folder before uploading: each refuses when the other one sees nothing
bot(link("x", f"{home}/.cloudflare.env"), "two checks"); git("fetch", "-q", "gitea", "dev", cwd=site); n = uploads()
for blind, keep in (("--folder", "the commit check"), ("commit", "the check of the unpacked folder")):
    half = f"{T}/half.py"
    open(half, "w").write(f"import os, sys\nif (sys.argv[1] == '--folder') == {blind == '--folder'}: sys.exit(0)\n"
                          f"os.execv(sys.executable, [sys.executable, '-I', '-B', {HERE + '/check-links.py'!r}] + sys.argv[1:])\n")
    r = subprocess.run(["bash", DEPLOY, "demo", "dev"], env=dict(E, LINKS=half), capture_output=True, text=True)
    chk(f"deploy-preview.sh: {keep} alone refuses the link", r.returncode == 1 and "ABORTA" in r.stdout and uploads() == n, r.stdout[-200:])
bot(lambda: os.remove(f"{src}/x"), "undo two checks")
# a hand-made tree: x is a link, and x is also a folder that holds a link leading out
def plumb(args, text):
    return subprocess.run(["git", *args], cwd=src, env=ENV, input=text, capture_output=True, text=True, check=True).stdout.strip()
def blob(text): return plumb(["hash-object", "-w", "--stdin"], text)
before = dev()
inner = plumb(["mktree"], f"120000 blob {blob(f'{home}/.cloudflare.env')}\ty\n")
top = plumb(["mktree"], plumb(["ls-tree", before], "") + f"\n120000 blob {blob('ev')}\tx\n040000 tree {inner}\tx\n")
git("push", "-q", "-f", "origin", plumb(["commit-tree", top, "-p", before, "-m", "hand-made"], "") + ":refs/heads/dev", cwd=src)
real(); s = status()
chk("a hand-made tree with a link below a link is refused as blocked, not unpacked", uploads() == 1 and s["state"] == "blocked" and s["sha"] == dev(), s)
git("push", "-q", "-f", "origin", f"{before}:refs/heads/dev", cwd=src)
# what a refusal names is the bot's choice: a target that reads like the success line must not count as one
forged = sh(f"{T}/forged.sh", 'echo "ABORTA: symlinks that are absolute or lead out of the site tree:"\necho "x -> /Deployment complete https://a1.other.pages.dev (absolute)"\nexit 1\n')
bot(write("q.html", "<p>forged</p>\n"), "forged"); run(forged, retry=0); s = status()
chk("a refusal that quotes the success line is a failed preview, with no address", s["state"] == "failed" and s["sha"] == dev() and s["url"] == "", s)
bot(write("p.html", "<p>no check</p>\n"), "no check"); real(links=f"{T}/no-such-check.py"); s = status()
chk("a symlink check that cannot run previews nothing and says so", uploads() == 1 and s["state"] == "failed" and "symlinks" in s["note"], s)
print("ALL OK" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
