#!/usr/bin/env python3
"""Selftest of image_tag.py with a fake docker (fake_docker.py): dated tags, prev, pruning, images in use, the dirty tree, the revision
of a tree that is not a git checkout, rollback. No real docker is called. Run: python3 -I gpu-host/lib/image_tag_selftest.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "image_tag.py")
FAKE = os.path.join(HERE, "fake_docker.py")
fails = 0


def check(what, got, want):
    global fails
    if got == want:
        print("ok   " + what)
    else:
        fails += 1
        print(f"FAIL {what}\n     got  {got!r}\n     want {want!r}")


tmp = tempfile.mkdtemp(prefix="image_tag_selftest.")
STATE = os.path.join(tmp, "docker.json")
H = lambda c: "sha256:" + c.ljust(64, "0")                                  # noqa: E731


def reset(images, containers=()):
    with open(STATE, "w") as f:
        json.dump({"images": images, "containers": list(containers), "calls": []}, f)


def st():
    with open(STATE) as f:
        return json.load(f)


def tags_of(repo):
    """{tag: short id} of one repository in the fake."""
    out = {}
    for i, im in st()["images"].items():
        for t in im["tags"]:
            r, _, tg = t.rpartition(":")
            if r == repo:
                out[tg] = i[7:].rstrip("0")
    return out


def run(*args, cwd=None, **env):
    e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.join(tmp, "home"), "DOCKER": f"{sys.executable} -I {FAKE}",
         "FAKE_DOCKER_STATE": STATE, "IMAGE_TAG_STATE_DIR": os.path.join(tmp, "imgstate"), "IMAGE_TAG_DATE": "20261201",
         "UPKEEP_STATE_DIR": os.path.join(tmp, "upkeep-none"), "GIT_CONFIG_NOSYSTEM": "1"}
    e.update({k: str(v) for k, v in env.items()})
    r = subprocess.run([sys.executable, "-I", TOOL, *args], capture_output=True, text=True, cwd=cwd or tmp, env=e, timeout=120)
    return r.returncode, r.stdout + r.stderr


def git(d, *a):
    subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True,
                   env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": tmp, "GIT_CONFIG_NOSYSTEM": "1"})


# --- a git tree with two build folders
repo = os.path.join(tmp, "repo")
os.makedirs(os.path.join(repo, "svc"))
os.makedirs(os.path.join(repo, "other"))
open(os.path.join(repo, "svc", "Dockerfile"), "w").write("FROM scratch\n")
open(os.path.join(repo, "other", "x"), "w").write("x\n")
git(repo, "init", "-q")
git(repo, "add", "-A")
git(repo, "commit", "-q", "-m", "one")
head = subprocess.run(["git", "-C", repo, "rev-parse", "--short=7", "HEAD"], capture_output=True, text=True).stdout.strip()
svc = os.path.join(repo, "svc")

rc, out = run("rev", svc)
check("rev: a clean git tree gives its short commit", out.split()[0], head)
open(os.path.join(repo, "other", "x"), "w").write("changed\n")
check("rev: a change outside the build folder leaves it clean", run("rev", svc)[1].split()[0], head)
open(os.path.join(svc, "new.txt"), "w").write("n\n")
check("rev: a new file in the build folder marks it -dirty", run("rev", svc)[1].split()[0], head + "-dirty")
os.remove(os.path.join(svc, "new.txt"))
git(repo, "checkout", "-q", "--", "other/x")

# --- a tree that is not a git checkout: IMAGE_TAG_REV, then upkeep's last deploy, then norev
plain = os.path.join(tmp, "plain", "gpu-host")
os.makedirs(os.path.join(plain, "lib"))
os.makedirs(os.path.join(plain, "upkeep"))
os.makedirs(os.path.join(plain, "imggen"))
shutil.copy(TOOL, os.path.join(plain, "lib", "image_tag.py"))
shutil.copy(os.path.join(os.path.dirname(HERE), "upkeep", "upkeep.py"), os.path.join(plain, "upkeep", "upkeep.py"))
for f in os.listdir(os.path.dirname(HERE)):                               # what upkeep.py loads next to it (driver_watch, gpu_selfcheck, ...)
    if f.endswith(".py") and not f.endswith("_selftest.py"):
        shutil.copy(os.path.join(os.path.dirname(HERE), f), os.path.join(plain, f))
open(os.path.join(plain, "imggen", "Dockerfile"), "w").write("FROM scratch\n")
ptool = os.path.join(plain, "lib", "image_tag.py")


def prun(*args, **env):
    e = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.join(tmp, "home"), "IMAGE_TAG_DATE": "20261201"}
    e.update({k: str(v) for k, v in env.items()})
    r = subprocess.run([sys.executable, "-I", ptool, *args], capture_output=True, text=True, cwd=tmp, env=e, timeout=120)
    return r.returncode, r.stdout + r.stderr


ims = os.path.join(plain, "imggen")
check("rev, no git: nothing recorded is norev", prun("rev", ims, UPKEEP_STATE_DIR=os.path.join(tmp, "nope"))[1].split()[0], "norev")
check("rev, no git: IMAGE_TAG_REV is taken", prun("rev", ims, IMAGE_TAG_REV="abcdef1", UPKEEP_STATE_DIR=os.path.join(tmp, "nope"))[1].split()[0], "abcdef1")
rc, out = prun("rev", ims, IMAGE_TAG_REV="main; rm -rf /")
check("rev, no git: a bad IMAGE_TAG_REV is refused", (rc, "IMAGE_TAG_REV must be" in out), (2, True))
import importlib.util  # noqa: E402
spec = importlib.util.spec_from_file_location("up", os.path.join(plain, "upkeep", "upkeep.py"))
up = importlib.util.module_from_spec(spec)
spec.loader.exec_module(up)
tree, _ = up.walk_tree(plain)
digest = up.short(up.tree_digest({r: up.md5_path(p) for r, (p, _s) in tree.items()}))
usd = os.path.join(tmp, "upkeep")
os.makedirs(usd)
with open(os.path.join(usd, "audit.jsonl"), "w") as f:
    f.write(json.dumps({"step": "gate-deploy", "result": "ok", "ref": "0123456789ab (origin/main)", "after": {"tree": "x"}, "at": "a"}) + "\n")
    f.write(json.dumps({"step": "gate-deploy", "result": "ok", "ref": "fedcba987654 (origin/main)", "after": {"tree": digest}, "at": "b"}) + "\n")
    f.write(json.dumps({"step": "gate-deploy", "result": "rolled-back", "ref": "aaaaaaaaaaaa (x)", "after": {"tree": "y"}, "at": "c"}) + "\n")
check("rev, no git: the last applied upkeep deploy, tree unchanged since (a rolled-back one is skipped)", prun("rev", ims, UPKEEP_STATE_DIR=usd)[1].split()[0], "fedcba9")
open(os.path.join(plain, "imggen", "server.py"), "w").write("# hand edit\n")
check("rev, no git: a file added since the deploy marks it -dirty", prun("rev", ims, UPKEEP_STATE_DIR=usd)[1].split()[0], "fedcba9-dirty")
check("rev, no git: a folder outside the deployed gpu-host tree is norev", prun("rev", tmp, UPKEEP_STATE_DIR=usd)[1].split()[0], "norev")

# --- first build over an image made before this helper (no dated tag)
reset({H("a1"): {"tags": ["svc:latest"], "created": "2026-11-20T08:00:00Z"},
       H("e1"): {"tags": ["lscr.io/linuxserver/webtop:debian-kde"], "created": "2026-11-01T00:00:00Z"},
       H("d1"): {"tags": ["debian:trixie-slim"], "created": "2026-11-01T00:00:00Z"}},
      [{"id": "c1", "name": "upscaler", "image": H("a1"), "config": "svc:latest"}])
rc, out = run("build", "svc", "--src", svc, "--", svc, FAKE_BUILD_ID="b2", FAKE_CREATED="2026-12-01T10:00:00Z")
check("build: rc 0, prints the dated tag last", (rc, out.strip().splitlines()[-1]), (0, f"20261201-{head}"))
check("build: dated tag + latest on the new image, prev on the old one, which also gets a dated norev tag of its build day",
      tags_of("svc"), {f"20261201-{head}": "b2", "latest": "b2", "prev": "a1", "20261120-norev": "a1"})
check("build: the temporary build tag is gone", any(t.startswith("building-") for t in tags_of("svc")), False)
check("build: names the container to remake and how", "upscaler: gpu-host/run_services.sh create upscaler" in out, True)
check("build: other repositories untouched", sorted(t for im in st()["images"].values() for t in im["tags"] if not t.startswith("svc:")),
      ["debian:trixie-slim", "lscr.io/linuxserver/webtop:debian-kde"])
log = [json.loads(x) for x in open(os.path.join(tmp, "imgstate", "images.jsonl"))]
check("build: one line in images.jsonl", (log[-1]["action"], log[-1]["dated"], log[-1]["prev_id"][7:].rstrip("0")), ("build", f"20261201-{head}", "a1"))

# --- the same build again (same image): nothing moves
rc, out = run("build", "svc", "--", svc, FAKE_BUILD_ID="b2")
check("rebuild with the same result: prev not moved, no new tag", (rc, tags_of("svc")["prev"], len(tags_of("svc")), "unchanged" in out), (0, "a1", 4, True))

# --- same day, same rev, another result: .2
rc, out = run("build", "svc", "--src", svc, "--", svc, FAKE_BUILD_ID="b3", FAKE_CREATED="2026-12-01T11:00:00Z")
check("same day and rev, another image: a .2 tag, the first dated tag stays on its image",
      (tags_of("svc").get(f"20261201-{head}.2"), tags_of("svc").get(f"20261201-{head}"), tags_of("svc")["prev"]), ("b3", "b2", "b2"))

# --- dirty tree
open(os.path.join(svc, "edit.txt"), "w").write("e\n")
rc, out = run("build", "svc", "--src", svc, "--", svc, FAKE_BUILD_ID="b4", FAKE_CREATED="2026-12-02T10:00:00Z", IMAGE_TAG_DATE="20261202")
check("a build from a tree with changes is -dirty", tags_of("svc").get(f"20261202-{head}-dirty"), "b4")
os.remove(os.path.join(svc, "edit.txt"))

# --- pruning: only 3 dated tags stay; never one a container uses, never latest/prev; other tags untouched
d = st()
d["images"][H("b2")]["tags"].append("svc:cu130")                         # a hand tag on an old build: never removed by the helper
d["containers"].append({"id": "c2", "name": "olddoc", "image": H("a1"), "config": "svc:20261120-norev"})
json.dump(d, open(STATE, "w"))
rc, out = run("build", "svc", "--src", svc, "--", svc, FAKE_BUILD_ID="b5", FAKE_CREATED="2026-12-03T10:00:00Z", IMAGE_TAG_DATE="20261203")
t = tags_of("svc")
check("prune: the newest 3 dated tags stay, the 4th oldest goes", sorted(k for k in t if k[:1] == "2"),
      sorted(["20261120-norev", f"20261201-{head}.2", f"20261202-{head}-dirty", f"20261203-{head}"]))
check("prune: an image a container uses keeps its tag (svc:20261120-norev, used by olddoc and by upscaler)", t.get("20261120-norev"), "a1")
check("prune: a hand tag is never touched, so the image stays", t.get("cu130"), "b2")
check("prune: latest and prev", (t["latest"], t["prev"]), ("b5", "b4"))
rmis = [c for c in st()["calls"] if c[0] == "rmi"]
check("prune: never asks docker to remove a tag of an image in use", [c for c in rmis if c[1].startswith("svc:20261120")], [])
check("prune: never forces", [c for c in rmis if "-f" in c or "--force" in c], [])

# --- prune with an unknown container list removes nothing
before = tags_of("svc")
rc, out = run("build", "svc", "--src", svc, "--", svc, FAKE_BUILD_ID="b6", FAKE_CREATED="2026-12-04T10:00:00Z", IMAGE_TAG_DATE="20261204", FAKE_PS_FAIL="1")
check("prune: docker cannot list containers -> nothing removed", ("nothing removed" in out, all(k in tags_of("svc") for k in before if k not in ("latest", "prev"))), (True, True))

# --- temporary build tags: a stale one (its build is gone) is removed, one whose build still runs (another user's lock) is left alone
dead = next(p for p in range(4000000, 4100000) if not os.path.exists(f"/proc/{p}"))
reset({H("g1"): {"tags": ["svc:latest"], "created": "2026-11-20T08:00:00Z"},
       H("g2"): {"tags": [f"svc:building-{dead}"], "created": "2026-11-30T08:00:00Z"},
       H("g3"): {"tags": [f"svc:building-{os.getpid()}"], "created": "2026-12-01T08:00:00Z"}})
rc, out = run("build", "svc", "--src", svc, "--", svc, FAKE_BUILD_ID="g4")
t = tags_of("svc")
check("prune: a stale building- tag goes, a running build's stays", (rc, f"building-{dead}" in t, t.get(f"building-{os.getpid()}")), (0, False, "g3"))

# --- a git repository around the tree that does not track it (a home folder in git ignoring the copy) is not its revision
outer = os.path.join(tmp, "outer")
os.makedirs(os.path.join(outer, "copy", "gpu-host", "lib"))
os.makedirs(os.path.join(outer, "copy", "gpu-host", "imggen"))
open(os.path.join(outer, ".gitignore"), "w").write("copy/\n")
git(outer, "init", "-q")
git(outer, "add", "-A")
git(outer, "commit", "-q", "-m", "dotfiles")
shutil.copy(TOOL, os.path.join(outer, "copy", "gpu-host", "lib", "image_tag.py"))
open(os.path.join(outer, "copy", "gpu-host", "imggen", "Dockerfile"), "w").write("FROM scratch\n")
r = subprocess.run([sys.executable, "-I", os.path.join(outer, "copy", "gpu-host", "lib", "image_tag.py"), "rev", os.path.join(outer, "copy", "gpu-host", "imggen")],
                   capture_output=True, text=True, cwd=tmp, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.join(tmp, "home"),
                                                                "UPKEEP_STATE_DIR": os.path.join(tmp, "nope"), "GIT_CONFIG_NOSYSTEM": "1"})
check("rev: an enclosing repository that ignores the tree is not its commit (norev, not a clean foreign rev)", r.stdout.split()[:1], ["norev"])

# --- a failed build moves nothing
before = tags_of("svc")
rc, out = run("build", "svc", "--", svc, FAKE_BUILD_ID="b7", FAKE_BUILD_FAIL="1")
check("failed build: rc 1, tags as before", (rc, tags_of("svc")), (1, before))

# --- a live tag that is not latest (stt:gpu)
reset({H("f1"): {"tags": ["stt:gpu", "stt:cpu"], "created": "2026-11-29T00:00:00Z"}}, [{"id": "c3", "name": "stt", "image": H("f1"), "config": "stt:gpu"}])
rc, out = run("build", "stt:gpu", "--src", svc, "--", svc, FAKE_BUILD_ID="f2")
check("live tag gpu: gpu-<date>-<rev>, gpu-prev; the other variant (cpu) untouched",
      tags_of("stt"), {f"gpu-20261201-{head}": "f2", "gpu": "f2", "gpu-prev": "f1", "cpu": "f1"})
rc, out = run("rollback", "stt:gpu", "cpu")
check("rollback to another variant's tag (stt:gpu -> cpu) or a dated tag of another live tag: refused, nothing moved",
      (rc, run("rollback", "stt:gpu", f"20261201-{head}")[0], tags_of("stt")["gpu"]), (2, 2, "f2"))
rc, out = run("rollback", "stt:gpu", f"stt:gpu-20261201-{head}")
check("rollback stt:gpu to its own dated tag given as stt:TAG: accepted (already there)", (rc, "nothing to do" in out), (0, True))

# --- rollback
reset({H("a1"): {"tags": ["bridgeai-place-steam:20261128-1111111"], "created": "2026-11-28T00:00:00Z"},
       H("a2"): {"tags": ["bridgeai-place-steam:20261130-2222222", "bridgeai-place-steam:prev"], "created": "2026-11-30T00:00:00Z"},
       H("a3"): {"tags": ["bridgeai-place-steam:20261201-3333333", "bridgeai-place-steam:latest"], "created": "2026-12-01T00:00:00Z"}},
      [{"id": "c4", "name": "alphadoc", "image": H("a3"), "config": "bridgeai-place-steam:latest"},
       {"id": "c5", "name": "betadoc", "image": H("a2"), "config": "bridgeai-place-steam:latest"},
       {"id": "c6", "name": "pinneddoc", "image": H("a3"), "config": "bridgeai-place-steam:20261201-3333333"}])
rc, out = run("rollback", "bridgeai-place-steam")
t = tags_of("bridgeai-place-steam")
check("rollback: latest -> prev's image, prev -> the image it left", (rc, t["latest"], t["prev"]), (0, "a2", "a3"))
check("rollback: names the place on the left image (recreate while closed), not the one already on it nor one pinned to a dated tag",
      ("sudo bridgeai-place recreate alpha" in out, "betadoc" in out, "pinned" in out), (True, False, False))
rc, out = run("rollback", "bridgeai-place-steam")
check("rollback twice undoes it", (tags_of("bridgeai-place-steam")["latest"], tags_of("bridgeai-place-steam")["prev"]), ("a3", "a2"))
rc, out = run("rollback", "bridgeai-place-steam", "20261128-1111111")
t = tags_of("bridgeai-place-steam")
check("rollback to a dated tag: latest there, prev = what latest left; every image keeps its dated tag",
      (rc, t["latest"], t["prev"], t["20261130-2222222"]), (0, "a1", "a3", "a2"))
rc, out = run("rollback", "bridgeai-place-steam", "20261128-1111111")
check("rollback to where latest already is: nothing to do", (rc, "nothing to do" in out), (0, True))
rc, out = run("rollback", "bridgeai-place-steam", "20260101-0000000")
check("rollback to a tag that does not exist: refused, lists the dated tags", (rc, "does not exist" in out, "20261201-3333333" in out), (2, True, True))
rc, out = run("rollback", "bridgeai-place-steam", "debian:trixie-slim")
check("rollback to another repository: refused", (rc, "another image" in out), (2, True))
check("rollback refuses a third-party or registry name", run("rollback", "lscr.io/linuxserver/webtop:debian-kde")[0], 2)
rc, out = run("list", "bridgeai-place-steam")
check("list: newest first, marks latest/prev and who uses each", (out.splitlines()[0].startswith("bridgeai-place-steam:20261201-3333333"),
      "[prev]" in out.splitlines()[0], "used by alphadoc, pinneddoc" in out), (True, True, True))
check("build refuses a -t of its own", run("build", "svc", "--", "-t", "x:y", svc)[0], 2)
check("build refuses -tNAME and --tag=NAME too", (run("build", "svc", "--", "-tx:y", svc)[0], run("build", "svc", "--", "--tag=x:y", svc)[0]), (2, 2))
wrap = subprocess.run(["sh", os.path.join(os.path.dirname(HERE), "image_rollback.sh"), "bridgeai-place-steam"], capture_output=True, text=True, cwd=tmp,
                      env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.path.join(tmp, "home"), "DOCKER": f"{sys.executable} -I {FAKE}",
                           "FAKE_DOCKER_STATE": STATE, "IMAGE_TAG_STATE_DIR": os.path.join(tmp, "imgstate")})
check("image_rollback.sh NAME: the same rollback through the wrapper", (wrap.returncode, tags_of("bridgeai-place-steam")["latest"]), (0, "a3"))

shutil.rmtree(tmp, ignore_errors=True)
print(f"\n{'all ok' if not fails else f'{fails} FAILED'}")
sys.exit(1 if fails else 0)
