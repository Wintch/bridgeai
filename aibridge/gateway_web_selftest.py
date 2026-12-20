#!/usr/bin/env python3
"""Offline checks for `gateway web vista`, `gateway web variante` and `gateway web volver`. A local bare repo
stands in for Gitea; a fake renderer (AIBRIDGE_WEB_RENDERER) stands in for headless Chromium, so the orchestration is tested
anywhere: which folders are served, the side-by-side sheet, the MEDIA lines, the clean-up, the network-block flag. One real
render runs when Playwright and a Chromium exist on this machine (skipped otherwise).
The older `gateway web estado|publicar|deshacer|descartar|avif` checks are in gateway_pref_selftest.py.
Run: python3 -I gateway_web_selftest.py"""
import contextlib, datetime, glob, http.server, importlib.util, io, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.error, urllib.parse, urllib.request
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
os.environ.update(GATEWAYS_CONFIG=f"{tmp}/gw.json", GATEWAY_LOG=f"{tmp}/log", AIBRIDGE_PREFS=f"{tmp}/prefs.json",
                  AIBRIDGE_WEB_VISTAS=f"{tmp}/vistas", TZ="America/Argentina/Buenos_Aires")
spec = importlib.util.spec_from_file_location("gw", f"{HERE}/gateway.py")
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)
from PIL import Image

os.makedirs(f"{tmp}/tmp")
import tempfile as _tf
_tf.tempdir = f"{tmp}/tmp"          # every temp dir the code makes lands here, so leaks are countable

ES = gw.L.data("gateway_web_selftest", "es")       # the date words a Spanish speaker types

fails = []
def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")

BASE_ENV = dict(os.environ, GIT_AUTHOR_NAME="E", GIT_AUTHOR_EMAIL="e@x", GIT_COMMITTER_NAME="E", GIT_COMMITTER_EMAIL="e@x")
def G(*a, cwd=None, date=None):
    env = dict(BASE_ENV, **({"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date} if date else {}))
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, env=env)

# ---- a fake renderer: fetches the page from the URL it was given (so the served folder is what is rendered), writes a PNG
# whose colour says which version it saw, and records everything it was asked
fake = f"{tmp}/fake_render.py"
open(fake, "w").write('''
import json, os, sys, urllib.request, urllib.error
url, out, width, maxh = sys.argv[1:5]
flags = sys.argv[5:]
body = urllib.request.urlopen(url, timeout=10).read().decode()
try:
    urllib.request.urlopen(url.split("/", 3)[0] + "//" + url.split("/", 3)[2] + "/.git/HEAD", timeout=10)
    git = 200
except urllib.error.HTTPError as e:
    git = e.code
from PIL import Image
col = (200, 40, 40) if "NEW" in body else (40, 40, 200)
Image.new("RGB", (int(width), 3000 if "LONG" in body else 500 + len(body) % 7), col).save(out)
open(os.environ["FAKE_LOG"], "a").write(json.dumps({"url": url, "width": int(width), "flags": flags, "new": "NEW" in body,
    "git": git, "maxh": int(maxh)}) + "\\n")
print(json.dumps({"height": 9000 if "LONG" in body else 600, "cut": "LONG" in body, "blocked": ["fonts.googleapis.com"] if "FONT" in body else []}))
''')
os.environ.update(AIBRIDGE_WEB_RENDERER=fake, FAKE_LOG=f"{tmp}/render.log")
renders = lambda: [json.loads(l) for l in open(f"{tmp}/render.log")] if os.path.exists(f"{tmp}/render.log") else []

web_get_calls = []
_get, _wait, _poll, _conf = gw.web_get, gw.WEB_WAIT, gw.WEB_POLL, gw.CONF

def setup(name, seed_commits):
    """A bare origin with the given commits [(date, {file: text|None}, message)], a config pointing at it, a deploy fake."""
    root = f"{tmp}/{name}"
    origin, seed, W = f"{root}/origin.git", f"{root}/seed", f"{root}/work/site"
    os.makedirs(root)
    G("init", "-q", "--bare", "-b", "main", origin)
    G("clone", "-q", origin, seed)
    for date, files, msg in seed_commits:
        for f, text in files.items():
            if text is None:
                os.remove(f"{seed}/{f}")
            else:
                os.makedirs(os.path.dirname(f"{seed}/{f}") or seed, exist_ok=True)
                open(f"{seed}/{f}", "w").write(text)
        G("add", "-A", cwd=seed); G("commit", "-q", "-m", msg, cwd=seed, date=date); G("push", "-q", "origin", "main", cwd=seed)
    def fake_get(url, timeout=25):
        web_get_calls.append(url)
        path = urllib.parse.unquote(url.split("site.test/", 1)[1].split("?", 1)[0])
        for cand in ([path + "index.html"] if path == "" or path.endswith("/") else [path, path + ".html"]):
            r = subprocess.run(["git", f"--git-dir={origin}", "show", f"main:{cand}"], capture_output=True)
            if r.returncode == 0:
                return 200, r.stdout
        return 404, b""
    gw.web_get, gw.WEB_POLL = fake_get, 0.05
    json.dump({"web": {"repo": origin, "url": "https://site.test/", "dir": W}}, open(f"{root}/gw.json", "w"))
    gw.CONF = f"{root}/gw.json"
    return origin, W

def web(*a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = gw.cmd_web(list(a))
    return rc, buf.getvalue()

gw.PROD_OK = os.path.join(tempfile.mkdtemp(), ".produccion-ok.json")
def approve(age=0):
    json.dump({"at": int(time.time()) - age}, open(gw.PROD_OK, "w"))

def media(out):
    return re.findall(r"^MEDIA:(.+)$", out, re.M)

# =========================================================================== vista
origin, W = setup("vista", [("2026-01-01T12:00:00+0000", {"index.html": "<p>OLD</p>\n", "contact.html": "<p>contact</p>\n", ".secret": "x"}, "seed")])
head = lambda: G(f"--git-dir={origin}", "rev-parse", "main").stdout.strip()
rc, out = web()
check("vista: estado clones", rc, 0)
leaks = lambda: sorted(glob.glob(f"{tmp}/tmp/hermes-*"))

rc, out = web("vista")
check("vista: nothing to compare: copy only, 2 pictures (phone, desktop), no question to ask", (rc, len(media(out)), "shall I publish?" in out, "There are no unpublished changes" in out), (0, 2, False, True))
check("vista: the files are JPEG under the vistas folder", [os.path.dirname(m) == f"{tmp}/vistas" and m.endswith(".jpg") and Image.open(m).format == "JPEG" for m in media(out)], [True, True])
rr = renders()
check("vista: served from 127.0.0.1 at 390 and 1280, network block asked for, .git not served",
      ([bool(re.match(r"http://127\.0\.0\.1:\d+/index\.html$", r["url"])) for r in rr], [r["width"] for r in rr], all("--block-external" in r["flags"] for r in rr),
       {r["git"] for r in rr}, {r["maxh"] for r in rr}), ([True, True], [390, 1280], True, {404}, {4000}))

def refused(url):
    try:
        urllib.request.urlopen(url, timeout=3)
        return False
    except urllib.error.HTTPError:
        return False
    except (urllib.error.URLError, OSError):
        return True
check("vista: the temp dirs are gone and the server is stopped", (leaks(), refused(rr[0]["url"])), ([], True))

# unpublished change: ONE comparison per width, left published, right working copy
open(f"{W}/index.html", "w").write("<p>NEW FONT</p>\n")
n0 = len(renders())
rc, out = web("vista")
rr = renders()[n0:]
ms = media(out)
check("vista: with changes, one sheet per width (2 files), the question to ask, the changed files named",
      (rc, len(ms), "shall I publish?" in out, "index.html" in out, all("compare" in m for m in ms)), (0, 2, True, True, True))
check("vista: published and working copy are two different servers, in that order", (len(rr), len({urlp.split("/")[2] for urlp in (r["url"] for r in rr)}) >= 2,
      [r["new"] for r in rr]), (4, True, [False, True, False, True]))
phone, desk = (Image.open(m) for m in sorted(ms, key=lambda m: "phone" not in m))
check("vista: phone sheet is two 390 px panels side by side, the desktop one is scaled to at most 2000 px",
      (phone.width > 780, phone.width < 860, desk.width <= 2000, desk.width > 1500), (True, True, True, True))
def near(px, want):
    return all(abs(a - b) < 14 for a, b in zip(px, want))
check("vista: left label band is grey (how it is), right one green (how it would look)",
      (near(phone.getpixel((3, 3)), (90, 90, 90)), near(phone.getpixel((phone.width - 3, 3)), (24, 120, 70))), (True, True))
check("vista: published side shows the old page (blue), working copy the new one (red)",
      (near(phone.getpixel((20, 120)), (40, 40, 200)), near(phone.getpixel((phone.width - 20, 120)), (200, 40, 40))), (True, True))
check("vista: blocked third parties are said, the preview may differ", ("fonts.googleapis.com" in out, "look different" in out), (True, True))
check("vista: nothing leaked after a comparison", leaks(), [])

# the published side is origin/<branch>, not a local commit that was never pushed
G("add", "-A", cwd=W); G("commit", "-q", "-m", "local, not pushed", cwd=W)
n0 = len(renders()); rc, out = web("vista")
check("vista: a local unpushed commit is not 'published'", [r["new"] for r in renders()[n0:]], [False, True, False, True])
G("reset", "-q", "--hard", "origin/main", cwd=W)
calls_before = len(web_get_calls); web("vista"); web("vista", "--publicado")
check("vista: no request to the (fake) live site during vista", len(web_get_calls), calls_before)

# --publicado: only the published one, no question, labelled
open(f"{W}/index.html", "w").write("<p>NEW</p>\n")
n0 = len(renders()); rc, out = web("vista", "--publicado")
rr = renders()[n0:]
check("vista --publicado: only the published copy is rendered, not asked to publish",
      (rc, len(rr), [r["new"] for r in rr], len(media(out)), "shall I publish?" in out, all("published" in m for m in media(out))), (0, 2, [False, False], 2, False, True))

# a page that exists only in the working copy: left says it did not exist
open(f"{W}/extra-page.html", "w").write("<p>NEW extra page</p>\n")
rc, out = web("vista", "extra-page")
check("vista: a new page (no .html needed) gets a sheet with 'did not exist' on the left", (rc, len(media(out)), len(renders()[-2:]), renders()[-1]["url"].endswith("/extra-page")), (0, 2, 2, True))
rc, out = web("vista", "missing.html")
check("vista: a page that exists nowhere is an error", (rc, "I cannot find the page" in out), (1, True))
check("vista: odd page arguments are refused", [web("vista", p)[0] for p in ("../x", ".git/config", "a b c d")], [1, 1, 1])
os.remove(f"{W}/extra-page.html")

# long pages are cut and it is said
open(f"{W}/contact.html", "w").write("<p>NEW LONG</p>\n")
rc, out = web("vista", "contact.html")
check("vista: a page taller than the cap is cut and says so", (rc, "9000 px" in out, "4000" in out), (0, True, True))
G("checkout", "--", "contact.html", cwd=W)

# only the last 10 pictures are kept
for _ in range(8):
    web("vista", "--publicado")
check("vista: only the last 10 pictures stay", len(glob.glob(f"{tmp}/vistas/*.jpg")), 10)
check("vista: ends with no temp leftovers", leaks(), [])

# a renderer that fails: clear error, no partial files and no temp dirs
bad = f"{tmp}/bad_render.py"
open(bad, "w").write("import sys\nsys.stderr.write('boom')\nsys.exit(3)\n")
os.environ["AIBRIDGE_WEB_RENDERER"] = bad
rc, out = web("vista")
check("vista: a renderer failure is reported, nothing leaks", (rc, "I could not take the preview" in out, leaks()), (1, True, []))
os.environ["AIBRIDGE_WEB_RENDERER"] = fake
G("checkout", "--", "index.html", cwd=W)

# =========================================================================== variantes
def tree(path):
    return {f: open(f"{path}/{f}").read() for f in sorted(os.listdir(path)) if os.path.isfile(f"{path}/{f}")}
remote_refs = lambda: G(f"--git-dir={origin}", "for-each-ref", "--format=%(refname)").stdout.split()
check("variante: lista starts empty", (web("variante", "lista")[0], "No saved variants" in web("variante", "lista")[1]), (0, True))
h0 = head()
open(f"{W}/index.html", "w").write("<p>A: little-stars</p>\n"); open(f"{W}/stars.js", "w").write("// stars\n")
rc, out = web("variante", "guardar", "stars")
check("variante guardar: saved, the working copy is the published site again, nothing pushed",
      (rc, G("status", "--porcelain", cwd=W).stdout, open(f"{W}/index.html").read(), os.path.exists(f"{W}/stars.js"), head() == h0, remote_refs()),
      (0, "", "<p>OLD</p>\n", False, True, ["refs/heads/main"]))
check("variante: the branch exists locally", G("branch", "--list", "hermes-variante-stars", cwd=W).stdout.strip(), "hermes-variante-stars")
open(f"{W}/index.html", "w").write("<p>B: snowflakes</p>\n")
check("variante guardar: a repeated name is refused unless --reemplazar", (web("variante", "guardar", "stars")[0], "--reemplazar" in web("variante", "guardar", "stars")[1]), (1, True))
check("variante guardar: refused names", [web("variante", "guardar", n)[0] for n in ("Zoë", "with space", "../x", "")], [1, 1, 1, 1])
check("variante guardar: the refusal did not touch the work in progress", open(f"{W}/index.html").read(), "<p>B: snowflakes</p>\n")
rc, out = web("variante", "guardar", "snow")
rc2, out2 = web("variante", "lista")
check("variante lista: both, with their files", (rc, "stars" in out2, "snow" in out2, "stars.js" in out2, remote_refs()), (0, True, True, True, ["refs/heads/main"]))
check("variante guardar: with nothing unpublished it refuses", web("variante", "guardar", "empty")[0], 1)

rc, out = web("variante", "usar", "stars")
check("variante usar: A is in the working copy, unpublished, unstaged", (rc, open(f"{W}/index.html").read(), os.path.exists(f"{W}/stars.js"),
      G("diff", "--cached", "--name-only", cwd=W).stdout, head() == h0), (0, "<p>A: little-stars</p>\n", True, "", True))
n0 = len(renders()); rc, out = web("vista")
check("variante: vista works on whichever variant is in the working copy (published left, A right)", (rc, len(media(out)), "shall I publish?" in out, [r["new"] for r in renders()[n0:]]),
      (0, 2, True, [False, False, False, False]))
rc, out = web("variante", "usar", "snow")
check("variante usar: switching from one untouched variant to the other works", (rc, open(f"{W}/index.html").read(), os.path.exists(f"{W}/stars.js")), (0, "<p>B: snowflakes</p>\n", False))
check("variante lista: marks the one in use", "<- in the working copy now" in web("variante", "lista")[1].split("snow")[1].split("\n")[0], True)
open(f"{W}/index.html", "a").write("<p>unsaved tweak</p>\n")
rc, out = web("variante", "usar", "stars")
check("variante usar: unsaved edits are never discarded to switch", (rc, "are not saved" in out, "tweak" in open(f"{W}/index.html").read()), (1, True, True))
check("variante: both variants are still in `estado`", "stars" in web("estado")[1], True)
rc, out = web("variante", "guardar", "snow", "--reemplazar")
check("variante guardar --reemplazar replaces it", (rc, G("show", "hermes-variante-snow:index.html", cwd=W).stdout), (0, "<p>B: snowflakes</p>\n<p>unsaved tweak</p>\n"))

# the person publishes something else meanwhile (another file): the variant is applied on top of it
other = f"{tmp}/vista/other"
G("clone", "-q", origin, other); open(f"{other}/contact.html", "w").write("<p>contact page, new</p>\n")
G("commit", "-qam", "contact page", cwd=other); G("push", "-q", "origin", "main", cwd=other)
rc, out = web("variante", "usar", "stars")
check("variante usar: applied over what was published elsewhere meanwhile, both there",
      (rc, open(f"{W}/contact.html").read(), open(f"{W}/index.html").read()), (0, "<p>contact page, new</p>\n", "<p>A: little-stars</p>\n"))
# and a variant can be published like any change; the other stays local
rc, out = web("publicar", "little-stars")
check("variante: publishing the one in use pushes only main, the branches stay local", (rc, remote_refs(), "little-stars" in G(f"--git-dir={origin}", "show", "main:index.html").stdout), (0, ["refs/heads/main"], True))
# a plain `git push` in the site folder is refused with what to use (the gateway's own push above went through the same hook)
open(f"{W}/index.html", "a").write("<p>by hand</p>\n"); G("commit", "-qam", "by hand", cwd=W)
r = subprocess.run(["git", "-C", W, "push", "origin", "main"], capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k != "AIBRIDGE_WEB_GATEWAY"})
check("hook: a plain git push is refused and names gateway web publicar", (r.returncode != 0, "gateway web publicar" in r.stderr), (True, True))
G("reset", "-q", "--hard", "origin/main", cwd=W)
rc, out = web("variante", "usar", "stars")
check("variante usar: one that is already published says so", (rc, "is already part of" in out), (0, True))
rc, out = web("variante", "usar", "snow")
check("variante usar: one that clashes with what was published is reported, the copy is left as published", (rc, "no longer fits" in out, G("status", "--porcelain", cwd=W).stdout), (1, True, ""))
web("descartar")
rc, out = web("variante", "borrar", "snow")
check("variante borrar: gone, the site and the copy untouched", (rc, "snow" in web("variante", "lista")[1], remote_refs()), (0, False, ["refs/heads/main"]))
check("variante borrar: an unknown name is an error", web("variante", "borrar", "snow")[0], 1)
web("variante", "borrar", "stars")

# a crash left the folder on a variant branch: nothing pushes it, the next command is back on main
G("checkout", "-q", "-b", "hermes-variante-broken", cwd=W)
open(f"{W}/index.html", "a").write("<p>only in the broken variant</p>\n"); G("commit", "-qam", "broken", cwd=W)
h0 = head(); rc, out = web("estado")
check("a folder left on a variant branch goes back to main before anything else", (rc, G("symbolic-ref", "--short", "HEAD", cwd=W).stdout.strip(), "broken" in open(f"{W}/index.html").read(), head() == h0),
      (0, "main", False, True))
G("branch", "-D", "hermes-variante-broken", cwd=W)

# =========================================================================== volver
tz = gw.now_local().tzinfo
today = gw.now_local().date()
at = lambda days, hhmm: datetime.datetime.combine(today - datetime.timedelta(days=days), datetime.time(*map(int, hhmm.split(":"))), tzinfo=tz).isoformat()
page = lambda v: f"<p>version {v}</p>\n"
origin, W = setup("volver", [
    (at(3, "12:00"), {"index.html": page(1), "legacy.html": "<p>legacy</p>\n"}, "day -3"),
    (at(1, "10:00"), {"index.html": page(2), "extra.html": "<p>extra</p>\n"}, "yesterday morning"),
    (at(1, "22:00"), {"index.html": page(3)}, "yesterday night"),
    (at(0, "00:00"), {"index.html": page(4)}, "today early"),
])
head = lambda: G(f"--git-dir={origin}", "rev-parse", "main").stdout.strip()
shown = lambda f="index.html": G(f"--git-dir={origin}", "show", f"main:{f}").stdout
count = lambda: int(G(f"--git-dir={origin}", "rev-list", "--count", "main").stdout)
web()
log0 = G(f"--git-dir={origin}", "rev-list", "main").stdout.split()
ds = lambda d: (today - datetime.timedelta(days=d)).isoformat()

check("volver: bad dates are refused", [web("volver", *a)[0] for a in ((ES["tomorrow"],), ("2999-01-01",), ())], [1, 1, 1])
rc, out = web("volver", *ES["days_ago_30"])
check("volver: before the first publication says so, nothing changes", (rc, "had no publish" in out, head() == log0[0]), (1, True, True))
rc, out = web("volver", ES["today"])
check("volver: today's end is the head: nothing to go back to", (rc, "already the same" in out, count()), (0, True, 4))

# default: the old files only go to the working copy, nothing is published, the day's publishes are listed
h1 = head(); rc, out = web("volver", ES["yesterday"])
check("volver ayer: stages the last publish of that day (22:00, not 10:00 and not today's), publishes nothing, lists both of yesterday's",
      (rc, head() == h1, count(), open(f"{W}/index.html").read(), G("diff", "--cached", "--name-only", cwd=W).stdout, "NOT published" in out, "gateway web publicar" in out,
       "yesterday morning" in out and "yesterday night" in out, "<- this one" in out, "day -3" in out, "today early" in out),
      (0, True, 4, page(3), "", True, True, True, True, False, False))
rc, out = web("vista")
check("volver ayer then vista: published (today) against yesterday's, asks before publishing", (rc, len(media(out)), "shall I publish?" in out), (0, 2, True))
rc, out = web("publicar", f"Back to how it was on {ds(1)}")
check("volver ayer then publicar: a NEW commit on top, verified live, history only grows",
      (rc, shown(), count(), G(f"--git-dir={origin}", "rev-list", "main").stdout.split()[1:] == log0, "verified live" in out, G("status", "--porcelain", cwd=W).stdout), (0, page(3), 5, True, True, ""))
check("volver ayer: the person's file extra.html (existing then) is still there", shown("extra.html"), "<p>extra</p>\n")
rc, out = web("deshacer")
check("volver: deshacer undoes the volver (back to today's version), history only grows", (rc, shown(), count()), (0, page(4), 6))

# --directo: checks, publishes and verifies at once
rc, out = web("volver", ES["yesterday"], "--directo")
check("volver --directo: published at once, message names the day",
      (rc, shown(), count(), G(f"--git-dir={origin}", "log", "-1", "--format=%s", "main").stdout.strip(), "verified live" in out), (0, page(3), 7, f"Back to how it was on {ds(1)}", True))
rc, out = web("deshacer")
check("volver --directo: deshacer undoes it", (rc, shown(), count()), (0, page(4), 8))

# one commit of the day picked by its code (commit times are not push times: the person chooses among the listed ones)
rev = G(f"--git-dir={origin}", "rev-list", "main").stdout.split()
morning = next(h for h in rev if G(f"--git-dir={origin}", "log", "-1", "--format=%s", h).stdout.strip() == "yesterday morning")
rc, out = web("volver", morning[:7], "--directo")
check("volver CODE: that exact commit is restored, message has the code", (rc, shown(), G(f"--git-dir={origin}", "log", "-1", "--format=%s", "main").stdout.strip()),
      (0, page(2), f"Back to how it was on {ds(1)} ({morning[:7]})"))
web("deshacer")
check("volver CODE: an unknown code and a too short one are refused, nothing changes", [web("volver", c)[0] for c in ("deadbee", "ab")], [1, 1])
check("volver: weekday names (Spanish forms) are the last such day before today",
      [(gw.web_when(a)[0].weekday(), 0 < (today - gw.web_when(a)[0]).days <= 7) for a in ES["weekdays_mon_sat_wed"]], [(0, True), (5, True), (2, True)])
check("volver: the English date words are understood too",
      [(gw.web_when(a)[0].weekday(), 0 < (today - gw.web_when(a)[0]).days <= 7) for a in (["monday"], ["last", "saturday"], ["on", "wednesday"])]
      + [(today - gw.web_when(a.split())[0]).days for a in ("today", "yesterday", "the day before yesterday", "3 days ago")], [(0, True), (5, True), (2, True), 0, 1, 2, 3])

h1 = head()
rc, out = web("volver", *ES["days_ago_3"], "--directo")
check("volver --directo: files that did not exist then need --borrar, are all listed, nothing pushed, copy back as published",
      (rc, "legacy.html" not in out, "extra.html" in out, "--borrar" in out, head() == h1, G("status", "--porcelain", cwd=W).stdout, shown("extra.html")),
      (1, True, True, True, True, "", "<p>extra</p>\n"))
rc, out = web("volver", *ES["days_ago_3"])
check("volver (staged): the files that would be deleted are listed, nothing pushed, the copy has them gone; descartar puts it back",
      (rc, "extra.html" in out, "--borrar" in out, head() == h1, os.path.exists(f"{W}/extra.html"), web("descartar")[0], open(f"{W}/extra.html").read()), (0, True, True, True, False, 0, "<p>extra</p>\n"))
rc, out = web("volver", ds(3), "--borrar", "--directo")
check("volver --borrar --directo with an ISO date: restored, extra.html deleted, legacy.html kept, new commit on top",
      (rc, shown(), G(f"--git-dir={origin}", "cat-file", "-e", "main:extra.html").returncode != 0, shown("legacy.html"), count()), (0, page(1), True, "<p>legacy</p>\n", 11))
rc, out = web("deshacer")
check("volver: deshacer brings extra.html back", (rc, shown("extra.html")), (0, "<p>extra</p>\n"))

# the old --ver spelling still means the default
h1 = head(); rc, out = web("volver", ES["day_before_yesterday"], "--ver")
check("volver: anteayer is the day -3 publish (last before the end of day -2); only the working copy changes (--ver still accepted)",
      (rc, head() == h1, open(f"{W}/index.html").read(), G("diff", "--cached", "--name-only", cwd=W).stdout, "NOT published" in out, "--borrar" in out, "there were no publishes" in out), (0, True, page(1), "", True, True, True))
web("descartar")

# commit times are not push times: a commit made on day -1 but pushed after one made on day -3 is on top of the history
origin, W = setup("volver2", [(at(1, "20:00"), {"index.html": page("A")}, "made yesterday, pushed first"), (at(3, "09:00"), {"index.html": page("B")}, "made 3 days ago, pushed later")])
web()
rc, out = web("volver", ES["yesterday"])
check("volver: a commit dated yesterday that sits under an older-dated one is listed and its code offered, never silently chosen",
      (rc, "made yesterday, pushed first" in out, "gateway web volver CODE" in out, open(f"{W}/index.html").read()), (0, True, True, page("B")))
rc, out = web("volver", G(f"--git-dir={origin}", "rev-list", "main").stdout.split()[1][:7])
check("volver CODE: that commit can be picked", (rc, open(f"{W}/index.html").read()), (0, page("A")))
web("descartar")
check("volver: dirty copy is refused", (open(f"{W}/index.html", "a").write("x") and 0 or web("volver", ES["yesterday"])[0], "unpublished changes" in web("volver", ES["yesterday"])[1]), (1, True))
G("checkout", "--", "index.html", cwd=W)
check("volver: DD/MM/AAAA is understood", gw.web_when([(today - datetime.timedelta(days=2)).strftime("%d/%m/%Y")])[0], today - datetime.timedelta(days=2))
logged = [json.loads(l) for l in open(os.environ["GATEWAY_LOG"]) if '"web"' in l]
check("web: the log has counts, never file names, pages or messages", any(k in json.dumps(logged) for k in ("index", "stars", "snow", "legacy", "extra")), False)
gw.web_get, gw.WEB_WAIT, gw.WEB_POLL, gw.CONF = _get, _wait, _poll, _conf

# =========================================================================== one real render, when this machine can
def find_node_path():
    c = [os.environ.get("NODE_PATH", "")]
    c += glob.glob(os.path.expanduser("~/Documents/jobfinder/node_modules")) + glob.glob(os.path.expanduser("~/.npm/_npx/*/node_modules"))
    try:
        c.append(subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, timeout=30).stdout.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    return next((p for p in c if p and os.path.isdir(os.path.join(p, "playwright"))), None)

np_ = find_node_path()
have_browser = bool(glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium*")) or glob.glob("/opt/ms-playwright/chromium*"))
if shutil.which("node") and np_ and have_browser:
    os.environ["NODE_PATH"] = np_
    del os.environ["AIBRIDGE_WEB_RENDERER"]
    _, W = setup("real", [("2026-01-01T12:00:00+0000", {"index.html": '<link rel="stylesheet" href="https://example.invalid/x.css"><body style="margin:0"><div style="height:700px;background:#2a4"></div></body>\n'}, "seed")])
    web()
    open(f"{W}/index.html", "w").write('<link rel="stylesheet" href="https://example.invalid/x.css"><body style="margin:0"><div style="height:5000px;background:#c33"></div></body>\n')
    rc, out = web("vista")
    if rc and "Executable" in out:
        print("real render: skipped (the Chromium build Playwright wants is not installed)")
    else:
        ms = media(out)
        sizes = sorted(Image.open(m).size for m in ms)
        check("real render: two sheets, phone and desktop, taller page cut at 4000 css px and said, external host blocked",
              (rc, len(ms), "example.invalid" in out, "4000" in out), (0, 2, True, True))
        if len(ms) == 2:
            check("real render: the sheets have a plausible size and fit Telegram's width + height limit", (sizes[0][0] > 1000, sizes[0][1] > 4000, all(a + b <= 10000 for a, b in sizes)), (True, True, True))
        # the site's own scripts may call nothing but the served page: not another 127.0.0.1 port (the stack's MCP servers and
        # gateways listen there), not a WebSocket to one
        hits = []
        class Secret(http.server.BaseHTTPRequestHandler):
            def do_GET(self): hits.append("GET"); self.send_response(200); self.end_headers()
            def do_POST(self): hits.append("POST"); self.send_response(200); self.end_headers()
            def log_message(self, *a): pass
        sec = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Secret)
        threading.Thread(target=sec.serve_forever, daemon=True).start()
        wsock = socket.socket(); wsock.bind(("127.0.0.1", 0)); wsock.listen(5)
        def ws_listener():
            while True:
                try:
                    c, _ = wsock.accept()
                except OSError:
                    return
                hits.append("WS"); c.close()
        threading.Thread(target=ws_listener, daemon=True).start()
        sp, wp = sec.server_address[1], wsock.getsockname()[1]
        open(f"{W}/index.html", "w").write(f"<body style='margin:0'><div style='height:300px;background:#369'></div><script>"
            f"fetch('http://127.0.0.1:{sp}/a',{{mode:'no-cors'}});fetch('http://127.0.0.1:{sp}/b',{{mode:'no-cors',method:'POST',body:'x'}});"
            f"new Image().src='http://127.0.0.1:{sp}/c';try{{new WebSocket('ws://127.0.0.1:{wp}/')}}catch(e){{}}</script></body>\n")
        rc, out = web("vista")
        time.sleep(1)
        sec.shutdown(); wsock.close()
        check("real render: a page script reaching another 127.0.0.1 port (fetch, POST, image, WebSocket) gets nothing through, and the page still renders",
              (rc, len(media(out)), hits), (0, 2, []))
else:
    print("real render: skipped (needs node, playwright and a Chromium build)")

# =========================================================================== the publisher's word (publish-status)
# The site's publisher (another machine) keeps one status.json on the branch publish-status. A blocked or failed commit ends the wait at once
# with the reason; no word, or a word about another commit, leaves the old behaviour (wait, then "does not show yet").
def status_push(origin, sha, state, ref="publish-status", **extra):
    d = tempfile.mkdtemp()
    G("init", "-q", "-b", "pub", d)
    open(f"{d}/status.json", "w").write(json.dumps({"sha": sha, "state": state, "ts": 1, **extra}))
    G("add", "-A", cwd=d); G("commit", "-q", "-m", "status", cwd=d)
    G("push", "-q", "-f", origin, f"pub:refs/heads/{ref}", cwd=d)
    shutil.rmtree(d, ignore_errors=True)

def late_status(origin, old_head, state, sha=None, ref="publish-status", branch="main", **extra):
    def run():
        new = old_head
        for _ in range(200):
            new = G(f"--git-dir={origin}", "rev-parse", branch).stdout.strip()
            if new != old_head:
                break
            time.sleep(0.02)
        status_push(origin, sha or new, state, ref=ref, **extra)
    t = threading.Thread(target=run); t.start(); return t

def stub_not_live(url, timeout=25):
    return 200, b"<p>old</p>\n"

def pubsite(name):
    o, Wd = setup(name, [("2026-01-01T12:00:00+0000", {"index.html": "<p>old</p>\n"}, "seed")])
    web()                                  # clones
    gw.web_get = stub_not_live             # the site never shows the change: only the publisher's word can end the wait
    open(f"{Wd}/index.html", "w").write("<p>new</p>\n<img src=\"x/a.avif\">\n")
    return o, Wd

_w = gw.WEB_WAIT
gw.WEB_WAIT = 30   # an early end must beat this by far; 6 s with a 4 s bar failed under the full suite's load (git and the gateway took > 4 s)
o, Wd = pubsite("pubst-blocked"); h0 = G(f"--git-dir={o}", "rev-parse", "main").stdout.strip()
th = late_status(o, h0, "blocked", missing=["index.html -> x/a.avif"])
t0 = time.time(); rc, out = web("publicar", "new card"); th.join(); took = time.time() - t0
check("publish-status: a blocked commit ends the wait at once and names the missing file", (rc, "NOT published" in out, "x/a.avif" in out, "does not show yet" in out, took < 20), (3, True, True, False, True))
check("publish-status: the text tells the bot not to say it is published and what to do", ("Do not say that it is published" in out, "gateway web avif" in out), (True, True))

o, Wd = pubsite("pubst-failed"); h0 = G(f"--git-dir={o}", "rev-parse", "main").stdout.strip()
th = late_status(o, h0, "failed", note="Cloudflare rejected the token")
t0 = time.time(); rc, out = web("publicar", "another"); th.join(); took = time.time() - t0
check("publish-status: a failed deploy ends the wait with its reason and asks not to loop", (rc, "deploy failed" in out, "Cloudflare rejected the token" in out, "keep checking in a loop" in out, took < 20), (3, True, True, True, True))

o, Wd = pubsite("pubst-other"); h0 = G(f"--git-dir={o}", "rev-parse", "main").stdout.strip()
gw.WEB_WAIT = 1
th = late_status(o, h0, "blocked", sha="deadbeef" * 5, missing=["index.html -> y/b.avif"])
rc, out = web("publicar", "one more"); th.join()
check("publish-status: a word about ANOTHER commit is ignored (old behaviour: wait, then 'does not show yet')", (rc, "does not show yet" in out, "NOT published" in out), (3, True, False))

o, Wd = pubsite("pubst-none")
rc, out = web("publicar", "no status")
check("publish-status: no status branch at all: the old behaviour, nothing breaks", (rc, "does not show yet" in out), (3, True))

o, Wd = pubsite("pubst-ok"); h0 = G(f"--git-dir={o}", "rev-parse", "main").stdout.strip()
gw.WEB_WAIT = 6
seen = {"n": 0}
def live_after_three(url, timeout=25):
    if "/build.txt" in url:      # the stamp: live once the page is
        return (200, open(f"{Wd}/build.txt", "rb").read()) if seen["n"] > 3 else (200, b"old\n")
    seen["n"] += 1
    return (200, b"<p>new</p>\n<img src=\"x/a.avif\">\n") if seen["n"] > 3 else (200, b"<p>old</p>\n")
gw.web_get = live_after_three
th = late_status(o, h0, "published")
rc, out = web("publicar", "goes well"); th.join()
check("publish-status: 'published' does not end the wait early: it still verifies the live site", (rc, "Published and verified live" in out), (0, True))

gw.WEB_WAIT = _w
check("publish-status: a branch without a usable status.json is no word", gw.web_publish_status({"dir": Wd, "ssh_config": "/dev/null"}, "abc"), None)

# =========================================================================== a site with a PREVIEW (branch dev, production main)
# The bot works on dev, whose own address is the preview; `gateway web produccion` (after the person's /produccion) moves what the person approved to main.
def prevsite(name):
    o, Wd = setup(name, [("2026-01-01T12:00:00+0000", {"index.html": "<p>old</p>\n"}, "seed")])
    root = os.path.dirname(o)
    G("push", "-q", "origin", "main:dev", cwd=f"{root}/seed")
    json.dump({"web": {"repo": o, "url": "https://dev.site.test/", "branch": "dev", "prod_branch": "main", "prod_url": "https://site.test/", "dir": Wd}}, open(f"{root}/gw.json", "w"))
    def pget(url, timeout=25):
        host = url.split("//", 1)[1].split("/", 1)[0]
        br = "dev" if host.startswith("dev.") else "main"
        path = urllib.parse.unquote(url.split(host + "/", 1)[1].split("?", 1)[0])
        for cand in ([path + "index.html"] if path == "" or path.endswith("/") else [path, path + ".html"]):
            r = subprocess.run(["git", f"--git-dir={o}", "show", f"{br}:{cand}"], capture_output=True)
            if r.returncode == 0:
                return 200, r.stdout
        return 404, b""
    gw.web_get = pget
    return o, Wd, root
rev = lambda o, b: G(f"--git-dir={o}", "rev-parse", b).stdout.strip()

o, Wd, root = prevsite("prev-flow")
main0 = rev(o, "main")
rc, out = web()
check("preview: estado names the preview and production addresses and nothing waiting", (rc, "PREVIEW: https://dev.site.test/" in out, "production: https://site.test/" in out, "Production already has everything in the preview" in out), (0, True, True, True))
open(f"{Wd}/index.html", "w").write("<p>new</p>\n")
rc, out = web("publicar", "test change")
check("preview: publicar goes to dev, says PREVIEW, not public, and how production is reached",
      (rc, "PREVIEW ready" in out, "NOT the public site" in out, "gateway web produccion" in out, "Published and verified live" in out), (0, True, True, True, False))
check("preview: production (main) did not move, dev did", (rev(o, "main") == main0, rev(o, "dev") != main0), (True, True))
rc, out = web()
check("preview: estado now says one change waits for the person's yes", "1 change(s) in the preview" in out, True)
rc, out = web("produccion")
check("preview: produccion without the person's /produccion refuses, tells what to ask the person, changes nothing", (rc, "PUBLISHES TO PRODUCTION" in out, "/produccion" in out, rev(o, "main") == main0), (1, True, True, True))
open(f"{Wd}/extra.html", "w").write("<p>not published</p>\n")
rc, out = web("produccion", "--confirmado")
check("preview: the old --confirmado flag is no approval (a bot cannot say yes for the person)", (rc, rev(o, "main") == main0), (1, True))
approve(age=2000)
rc, out = web("produccion")
check("preview: an approval older than 10 minutes does not count", (rc, "/produccion" in out, rev(o, "main") == main0), (1, True, True))
approve()
rc, out = web("produccion")
check("preview: unpublished changes in the folder block the move to production", (rc, "unpublished changes" in out, rev(o, "main") == main0), (1, True, True))
web("descartar")
approve()
rc, out = web("produccion")
check("preview: produccion, after the person's /produccion, moves main to the preview commit and verifies the PUBLIC site",
      (rc, "Published and verified live" in out, "https://site.test/" in out, rev(o, "main") == rev(o, "dev"), "PREVIEW" in out), (0, True, True, True, False))
check("preview: the approval is spent by the move", os.path.exists(gw.PROD_OK), False)
rc, out = web("produccion")
check("preview: a second move needs a new /produccion", (rc, rev(o, "main") == rev(o, "dev")), (1, True))
approve(); rc, out = web("produccion")
check("preview: asking again when both are the same checks both ways (repo, then the public address with no cache) and says ALREADY LIVE",
      (rc, "1. Repository" in out and "2. Public site" in out and "ALREADY LIVE" in out), (0, True))
# /produccion runs outside the chat (the controls plugin writes the log); `estado` tells the bot what happened
gw.PROD_LOG = os.path.join(tempfile.mkdtemp(), ".produccion-run.log")
rc, out = web("estado")
check("K1: estado with nothing waiting says production has everything, and no /produccion line without a log",
      ("Production already has everything in the preview" in out, "Last /produccion" in out), (True, False))
open(gw.PROD_LOG, "w").write(f"started={int(time.time()) - 120}\n1. Repository ...\nALREADY LIVE: it is published for everybody\n")
rc, out = web("estado")
check("K1: after a /produccion that went live, estado says PUBLICADO and to answer from it", ("PUBLISHED for everybody" in out, "not from memory" in out), (True, True))
open(gw.PROD_LOG, "w").write(f"started={int(time.time()) - 30}\n")
check("K1: a /produccion still running is said so", "is being published now" in gw.prod_last_run(), True)
open(gw.PROD_LOG, "w").write(f"started={int(time.time()) - 900}\nERROR: there are unpublished changes in the folder\n")
check("K1: a failed one says NOT published and its last line", ("NOT published" in gw.prod_last_run(), "unpublished changes" in gw.prod_last_run()), (True, True))
open(gw.PROD_LOG, "w").write(f"started={int(time.time()) - 900}\n")
check("K1: one that started long ago and printed nothing is not 'running'", "NOT published" in gw.prod_last_run(), True)

o, Wd, root = prevsite("prev-diverged")
web()
G("clone", "-q", o, f"{root}/other"); G("checkout", "-q", "main", cwd=f"{root}/other")
open(f"{root}/other/hotfix.html", "w").write("<p>hotfix</p>\n"); G("add", "-A", cwd=f"{root}/other"); G("commit", "-q", "-m", "hotfix on main", cwd=f"{root}/other"); G("push", "-q", "origin", "main", cwd=f"{root}/other")
open(f"{Wd}/index.html", "w").write("<p>other</p>\n"); web("publicar", "another change")
m1 = rev(o, "main")
approve(); rc, out = web("produccion")
check("preview: production changed from elsewhere (not in dev): refuses, publishes nothing", (rc, "has changes the preview does not have" in out, rev(o, "main") == m1), (1, True, True))

_o2, _W2 = setup("prev-none", [("2026-01-01T12:00:00+0000", {"index.html": "<p>old</p>\n"}, "seed")])
approve(); rc, out = web("produccion")
check("preview: a site without a preview refuses and says publicar already publishes", (rc, "has no preview" in out), (1, True))

# the publisher's word for the preview: preview-status, not publish-status
_w = gw.WEB_WAIT; gw.WEB_WAIT = 30   # see the publish-status block: a wide gap between an early end and a full wait
o, Wd, root = prevsite("prev-status")
web()
gw.web_get = lambda url, timeout=25: (200, b"<p>old</p>\n")             # the preview never shows the change
open(f"{Wd}/index.html", "w").write("<p>broken</p>\n"); h0 = rev(o, "dev")
th = late_status(o, h0, "failed", ref="preview-status", branch="dev", note="Cloudflare rejected the token")
t0 = time.time(); rc, out = web("publicar", "will fail"); th.join()
check("preview: a failed preview deploy (preview-status) ends the wait at once with its reason", (rc, "deploy failed" in out, "rejected the token" in out, time.time() - t0 < 20), (3, True, True, True))
o, Wd, root = prevsite("prev-status2")
web()
gw.WEB_WAIT = 1
gw.web_get = lambda url, timeout=25: (200, b"<p>old</p>\n")
open(f"{Wd}/index.html", "w").write("<p>also broken</p>\n"); h0 = rev(o, "dev")
th = late_status(o, h0, "blocked", ref="publish-status", branch="dev", missing=["x -> y.avif"])   # the PRODUCTION status branch must not speak for a preview
rc, out = web("publicar", "foreign status"); th.join()
check("preview: the production status branch is ignored for a preview (old behaviour: wait, then 'does not show yet')", (rc, "does not show yet" in out, "NOT published" in out), (3, True, False))
gw.WEB_WAIT = 6
o, Wd, root = prevsite("prev-broken")
web()
seen = {"n": 0}
def slow_dev(url, timeout=25):
    if "/build.txt" in url:
        return (200, open(f"{Wd}/build.txt", "rb").read()) if seen["n"] > 3 else (200, b"old\n")
    seen["n"] += 1
    return (200, b"<p>new</p>\n<img src=\"ev/n.avif\">\n") if seen["n"] > 3 else (200, b"<p>old</p>\n")
gw.web_get = slow_dev
open(f"{Wd}/index.html", "w").write("<p>new</p>\n<img src=\"ev/n.avif\">\n"); h0 = rev(o, "dev")
th = late_status(o, h0, "published", ref="preview-status", branch="dev", missing=["index.html -> ev/n.avif"], url="https://dev.site.test")
rc, out = web("publicar", "with a missing picture"); th.join()
check("preview: the preview is up but broken references are listed as a warning, and production is said to refuse", (rc, "PREVIEW ready" in out, "ev/n.avif" in out, "production will refuse" in out), (0, True, True, True))
gw.WEB_WAIT = _w

# every publish carries a stamp no other commit has; `estado` compares the live /build.txt (no cache) with the repo's
gw.WEB_WAIT = 6
o, Wd = pubsite("stamp")
served = {}
gw.web_get = lambda url, timeout=25: (200, served.get("stamp", b"")) if "/build.txt" in url else (200, b"<p>new</p>\n<img src=\"x/a.avif\">\n")
_orig_write = gw.web_stamp_write
def _write_and_serve(w):
    st = _orig_write(w); served["stamp"] = (st + "\n").encode(); return st
gw.web_stamp_write = _write_and_serve
rc, out = web("publicar", "with stamp")
st1 = G(f"--git-dir={o}", "show", "main:build.txt").stdout.strip()
check("K2: publicar commits a build.txt stamp (UTC time + a random code) and verifies it live", (rc, bool(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ [0-9a-f]{8}", st1)), "Published and verified live" in out), (0, True, True))
rc, out = web("estado")
check("K2: estado says the live stamp is the last commit's", "= the one of the last commit ✓" in out, True)
open(f"{Wd}/index.html", "w").write("<p>another</p>\n")
gw.web_stamp_write = _orig_write                      # this time the site keeps serving the old stamp
gw.WEB_WAIT = 1
rc, out = web("publicar", "second")
st2 = G(f"--git-dir={o}", "show", "main:build.txt").stdout.strip()
check("K2: a second publish has a new stamp; with the site still on the old one it is not called live", (st2 != st1, rc), (True, 3))
rc, out = web("estado")
check("K2: estado then says the site does NOT show the last publish yet", "does NOT show the last publish yet" in out, True)
rc, out = web("publicar", "nothing")
check("K2: with nothing changed no stamp alone is published", (rc, G(f"--git-dir={o}", "show", "main:build.txt").stdout.strip()), (0, st2))
gw.WEB_WAIT = _w

# `verificar` only LOOKS: a deploy that cannot become live must not hold a turn for the 240 s of `publicar`
_w, _v = gw.WEB_WAIT, gw.WEB_VERIFY_WAIT
o, Wd = pubsite("verify-once")
web()
gw.web_get = stub_not_live                                   # the site never shows the change
gw.WEB_WAIT, gw.WEB_VERIFY_WAIT = 2, 1
open(f"{Wd}/index.html", "w").write("<p>new</p>\n"); web("publicar", "one")
t0 = time.time(); rc, out = web("verificar"); took = time.time() - t0
check("verificar looks once: a pending deploy returns after WEB_VERIFY_WAIT, not after the wait of publicar", (rc, "does not show yet" in out, "after 1 s" in out, took < 2.0), (3, True, True, True))
check("verificar's wait is short by default (20 s) and publicar's stays long", (_v, _w), (20, 240))
gw.WEB_WAIT, gw.WEB_VERIFY_WAIT = _w, _v

# =========================================================================== the site's remote and ssh files
# A fake `ssh` that behaves like the real one where it matters here: the site's host alias only resolves through the site's config (-F),
# and a private key its group can read is refused (by ssh-keygen, OpenSSH's own check). It serves the local bare repo; `ssh -G` is real ssh.
real_ssh, keygen = shutil.which("ssh"), shutil.which("ssh-keygen")
SITE = "ssh://sitealias/owner/site.git"

def fake_ssh_dir():
    d = f"{tmp}/fakebin"
    os.makedirs(d, exist_ok=True)
    open(f"{d}/ssh", "w").write('''#!/usr/bin/env python3
import os, subprocess, sys
a = sys.argv[1:]
if "-G" in a:
    os.execv(%r, ["ssh"] + a)
cfg, i = None, 0
while a[i].startswith("-"):
    cfg = a[i + 1] if a[i] == "-F" else cfg
    i += 2 if a[i] in ("-F", "-o", "-p") else 1
host, cmd = a[i], " ".join(a[i + 1:])
text = open(cfg).read() if cfg else ""
if "Host " + host + "\\n" not in text:
    sys.exit("ssh: Could not resolve hostname " + host + ": Name or service not known")
key = next(l.split()[1] for l in text.splitlines() if l.strip().startswith("IdentityFile"))
r = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", key], capture_output=True, text=True)
if r.returncode:
    sys.exit(r.stderr + "git@" + host + ": Permission denied (publickey).")
os.execvp(cmd.split()[0], [cmd.split()[0], os.environ["FAKE_ORIGIN"]])
''' % real_ssh)
    os.chmod(f"{d}/ssh", 0o755)
    return d

def ssh_site(name):
    """A site whose configured remote is ssh://<alias>/..., with its ssh folder (config and a real key)."""
    origin, W = setup(name, [("2026-01-01T12:00:00+0000", {"index.html": "<p>hello</p>\n"}, "seed")])
    d = f"{tmp}/{name}/.ssh"
    os.makedirs(d, mode=0o700)
    subprocess.run([keygen, "-q", "-t", "ed25519", "-N", "", "-C", "selftest", "-f", f"{d}/id_site"], check=True)
    open(f"{d}/config", "w").write(f"Host sitealias\n  HostName sitealias.invalid\n  IdentityFile {d}/id_site\n  IdentitiesOnly yes\n")
    json.dump({"web": {"repo": SITE, "url": "https://site.test/", "dir": W, "ssh_config": f"{d}/config"}}, open(f"{tmp}/{name}/gw.json", "w"))
    os.environ["FAKE_ORIGIN"] = origin
    return origin, W, d, f"{d}/id_site"

bits = lambda p: os.stat(p).st_mode & 0o7777
if not (real_ssh and keygen):
    print("skip  no ssh / ssh-keygen here: the remote and ssh file checks need them")
else:
    old_path = os.environ["PATH"]
    os.environ["PATH"] = fake_ssh_dir() + os.pathsep + old_path
    origin, W, sshd, key = ssh_site("keymode")
    os.chmod(key, 0o660); os.chmod(sshd, 0o2770)              # what sharing the working folder with a group did
    rc, out = web("estado")
    check("key: a widened key of this user is put back to 600 (and its folder to 700) before git needs it, and it is said",
          (rc, bits(key), bits(sshd) & 0o077, "I set it to 600" in out), (0, 0o600, 0, True))
    rc, out = web("estado")
    check("key: nothing to say when it is already private", (rc, "I set it to 600" in out), (0, False))
    real_uid, real_access = os.getuid, os.access
    os.getuid, os.access = lambda: real_uid() + 1, lambda p, m, **k: False if p == key else real_access(p, m, **k)
    try:
        rc, out = web("estado")
    finally:
        os.getuid, os.access = real_uid, real_access
    check("key: one that is another user's and cannot be read is named as the problem, for the operator",
          (rc, "another user" in out, "operator" in out, bits(key)), (1, True, True, 0o600))
    # a config that is not in a .ssh folder: the folder it is in is never chmod-ed (it could be the whole working folder)
    elsewhere = f"{tmp}/keymode/shared"
    os.makedirs(elsewhere); shutil.copy(f"{sshd}/config", f"{elsewhere}/config"); os.chmod(elsewhere, 0o770)
    c = json.load(open(gw.CONF)); c["web"]["ssh_config"] = f"{elsewhere}/config"; json.dump(c, open(gw.CONF, "w"))
    rc, out = web("estado")
    check("key: only a .ssh folder is tightened", (rc, bits(elsewhere)), (0, 0o770))
    # a raw git command in the site folder finds the server through the site's ssh config, and the hook is what answers it
    origin, W, sshd, key = ssh_site("remote")
    def raw(*a):
        env = {k: v for k, v in BASE_ENV.items() if k not in ("AIBRIDGE_WEB_GATEWAY", "GIT_SSH_COMMAND", "GIT_SSH")}
        env.update(PATH=os.environ["PATH"], FAKE_ORIGIN=origin)
        return subprocess.run(["git", "-C", W, *a], capture_output=True, text=True, env=env, timeout=60)
    rc, out = web("estado")
    open(f"{W}/index.html", "a").write("<p>by hand</p>\n"); raw("commit", "-qam", "by hand")
    r = raw("push", "origin", "main")
    check("raw git push (right after the first clone): the hook answers, not a name that does not resolve",
          (rc, r.returncode != 0, "gateway web publicar" in r.stderr, "Could not resolve" in r.stderr), (0, True, True, False))
    check("raw git fetch in the site folder works", raw("fetch", "-q", "origin").returncode, 0)
    raw("reset", "-q", "--hard", "origin/main")

    # the remote is edited: put back before anything uses it
    urls = lambda: (raw("remote", "get-url", "--all", "origin").stdout.split(), raw("remote", "get-url", "--push", "--all", "origin").stdout.split())
    elsewhere = "ssh://git@wrong-host.invalid:2200/owner/site.git"
    for label, break_it in (
            ("set-url", [("remote", "set-url", "origin", elsewhere)]),
            ("a push url", [("remote", "set-url", "--push", "origin", elsewhere)]),
            ("an insteadOf rule in the folder", [("config", f"url.{elsewhere}.insteadOf", SITE)]),
            ("the remote removed and added again", [("remote", "remove", "origin"), ("remote", "add", "origin", elsewhere)]),
            ("the remote removed", [("remote", "remove", "origin")])):
        for cmd in break_it:
            raw(*cmd)
        rc, out = web("estado")
        check(f"remote ({label}): restored to the configured one, said without repeating the wrong address",
              (rc, urls(), "I put it back" in out, "wrong-host" in out), (0, ([SITE], [SITE]), True, False))
    rc, out = web("estado")
    check("remote: nothing to say when it is the configured one", (rc, "I put it back" in out), (0, False))
    raw("config", "--unset-all", "core.sshCommand"); raw("config", "--add", "core.sshCommand", "ssh"); raw("config", "--add", "core.sshCommand", "ssh -v")
    rc, out = web("estado")
    check("remote: several core.sshCommand values are replaced by the site's one, not an error",
          (rc, raw("config", "--get-all", "core.sshCommand").stdout.strip().splitlines()), (0, [gw.web_ssh_command(json.load(open(gw.CONF))["web"])]))
    open(f"{W}/index.html", "w").write("<p>published later</p>\n")
    rc, out = web("publicar", "later")
    check("remote: publishing works after the repair", (rc, "published later" in G(f"--git-dir={origin}", "show", "main:index.html").stdout), (0, True))
    # a rewrite outside the folder cannot be repaired from here: refused, nothing sent
    open(f"{tmp}/remote/gitconfig", "w").write(f'[url "{elsewhere}"]\n\tinsteadOf = {SITE}\n')
    os.environ["GIT_CONFIG_GLOBAL"] = f"{tmp}/remote/gitconfig"
    h = G(f"--git-dir={origin}", "rev-parse", "main").stdout
    open(f"{W}/index.html", "w").write("<p>not sent</p>\n")
    rc, out = web("publicar", "not sent")
    del os.environ["GIT_CONFIG_GLOBAL"]
    check("remote: a rewrite from outside the folder is refused with what it is, nothing is sent",
          (rc, "is not the configured one" in out, "operator" in out, G(f"--git-dir={origin}", "rev-parse", "main").stdout == h), (1, True, True, True))
    os.environ["PATH"] = old_path

    # a server that is not there: the command ends well inside the 30 s of the agent's tool call and says what is wrong (real ssh)
    origin, W = setup("unreached", [("2026-01-01T12:00:00+0000", {"index.html": "<p>hello</p>\n"}, "seed")])
    web("estado")                                               # the clone exists; then the address stops answering
    open(f"{tmp}/unreached/ssh_config", "w").write("")          # no Host block for this address, so no ConnectTimeout from a config
    silent = socket.socket(); silent.bind(("127.0.0.1", 0)); silent.listen(8)          # takes the connection, never says a word
    s_ = socket.socket(); s_.bind(("127.0.0.1", 0)); closed_port = s_.getsockname()[1]; s_.close()
    def run_cli(repo):
        c = {"web": {"repo": repo, "url": "https://site.test/", "dir": W, "ssh_config": f"{tmp}/unreached/ssh_config"}}
        json.dump(c, open(f"{tmp}/unreached/gw.json", "w"))
        t0 = time.time()
        try:
            r = subprocess.run([sys.executable, "-I", f"{HERE}/gateway.py", "web", "estado"], capture_output=True, text=True, timeout=25,
                               env=dict(os.environ, GATEWAYS_CONFIG=f"{tmp}/unreached/gw.json"))
        except subprocess.TimeoutExpired:
            return "still running after 25 s", "", 25.0
        return r.returncode, r.stdout, time.time() - t0
    for label, repo, word in (
            ("never answers", f"ssh://git@127.0.0.1:{silent.getsockname()[1]}/owner/site.git", "does not answer"),
            ("refuses", f"ssh://git@127.0.0.1:{closed_port}/owner/site.git", "refuses the connection"),
            ("has no address", "ssh://git@nowhere.invalid/owner/site.git", "does not exist")):
        rc, out, took = run_cli(repo)
        check(f"server that {label}: fails in time, says what is wrong and what not to do",
              (rc, took < 25, word in out, "Do not change the remote" in out), (1, True, True, True))
    run_cli(f"ssh://git@127.0.0.1:{silent.getsockname()[1]}/owner/site.git")
    try:
        env = {k: v for k, v in BASE_ENV.items() if k not in ("GIT_SSH_COMMAND", "GIT_SSH")}
        ended = subprocess.run(["git", "-C", W, "fetch", "origin"], capture_output=True, env=env, timeout=25).returncode != 0
    except subprocess.TimeoutExpired:
        ended = False
    check("raw git in the site folder gives up on a silent server too", ended, True)
    silent.close()
    gw.web_get, gw.WEB_POLL, gw.CONF = _get, _poll, _conf

print("\n".join(fails) or "gateway_web_selftest: all checks passed")
sys.exit(1 if fails else 0)
