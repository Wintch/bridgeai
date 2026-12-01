#!/usr/bin/env python3
"""image_tag: every image build on a GPU host gets a dated tag, the old one stays as a way back.

    image_tag.py build NAME[:LIVE] [--src DIR] [--] DOCKER_BUILD_ARGS...   build, then promote (below); the build's own -t is added here
    image_tag.py rollback NAME[:LIVE] [TAG]                               point LIVE back to :prev (default) or to a dated TAG
    image_tag.py list NAME[:LIVE]                                         the dated tags, newest first, with what LIVE, prev and containers use
    image_tag.py rev [DIR]                                                the revision a build from DIR would carry (nothing changes)

LIVE is the tag the containers are made from (default `latest`; `stt:gpu`, `llm:cuda`, `tts-piper:multi` keep theirs). After a successful build:
  - the new image is tagged NAME:YYYYMMDD-<rev> (LIVE latest) or NAME:LIVE-YYYYMMDD-<rev> (any other LIVE), <rev> being the short commit of the
    git tree the build came from with `-dirty` when DIR has uncommitted changes; for a tree that is not a git checkout: IMAGE_TAG_REV (the
    operator's), else the rev of the last upkeep deploy of this gpu-host tree (`-dirty` when the tree changed since), else `norev`.
    A second build the same day from the same rev with a different result gets `.2`, `.3`... (a dated tag is never moved to another image);
  - the image LIVE named moves to NAME:prev (NAME:LIVE-prev), LIVE points to the new one;
  - only the newest IMAGE_TAG_KEEP (3) dated tags of NAME (and LIVE) stay. Never removed: a tag on an image a container uses (running or not),
    on the image LIVE or prev names, any tag that is not a dated one of this NAME (e.g. imggen:cu130, llm:cuda-v0.7.0), and any other
    repository (webtop, debian...). `docker rmi` is never forced: a tag goes, the image goes only when it has no tag and no container left.
An image that would lose its last tag of NAME when prev moves first gets a dated tag of its own build day with rev `norev`, so nothing
built before this helper becomes an unnamed image. A build that gives the very image LIVE already names changes nothing.

Nothing here needs root. Builds of the same NAME wait for each other (a lock in IMAGE_TAG_STATE_DIR, default
~/.local/state/bridgeai-images, which also keeps images.jsonl: one line per promote and rollback). DOCKER overrides the docker command
(the selftest's fake). Exit: 0 done (or nothing to do), 1 the build or a docker step failed, 2 bad arguments or a refused name.
"""
import datetime
import fcntl
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
GPU = os.path.dirname(HERE)                                              # the gpu-host tree this file sits in
REPO_RE = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")                    # a local repository, no registry and no path: never a third-party image
TAG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
REV_RE = re.compile(r"(?:[0-9a-f]{7,40}|norev)(?:-dirty)?")
SERVICES = ("upscaler", "transcoder", "stt", "tts", "imggen", "vidgen", "vidpost", "mosher", "llm", "tts-hq")   # run_services.sh's containers
KEEP = 3


class Fail(Exception):
    """A refusal (code 2: bad arguments or a refused name) or a failed docker step (code 1)."""
    def __init__(self, msg, code=2):
        super().__init__(msg)
        self.code = code


def docker_cmd():
    return shlex.split(os.environ.get("DOCKER") or "docker")


def dk(*args, timeout=120, capture=True):
    """(rc, stdout) of one docker call; a missing docker is rc 127, never an exception."""
    try:
        r = subprocess.run(docker_cmd() + list(args), capture_output=capture, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 127, str(e)
    return r.returncode, (r.stdout or "") if capture else ""


def say(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------------------------------------------------------- names
def split_ref(ref):
    """NAME[:LIVE] -> (name, live). Refused: a registry or a path (any '/'), an id, an odd character."""
    name, _, live = ref.partition(":")
    live = live or "latest"
    if not REPO_RE.fullmatch(name) or len(name) > 100:
        raise Fail(f"{ref!r}: only a local image name (lowercase letters, digits, . _ -; no registry, no '/')")
    if not TAG_RE.fullmatch(live) or live in ("prev",) or live.endswith("-prev") or live.startswith("building-") or dated_re("latest").fullmatch(live):
        raise Fail(f"{ref!r}: {live!r} cannot be the live tag")
    return name, live


def prefix(live):
    return "" if live == "latest" else live + "-"


def prev_tag(live):
    return "prev" if live == "latest" else live + "-prev"


def dated_re(live):
    return re.compile(re.escape(prefix(live)) + r"(\d{8})-((?:[0-9a-f]{7,40}|norev)(?:-dirty)?)(?:\.(\d+))?")


def today():
    d = os.environ.get("IMAGE_TAG_DATE", "")
    if d:
        if not re.fullmatch(r"\d{8}", d):
            raise Fail("IMAGE_TAG_DATE must be YYYYMMDD")
        return d
    return time.strftime("%Y%m%d")


# ---------------------------------------------------------------------------------------------------------------- revision
def git(src, *args):
    try:
        r = subprocess.run(["git", "-C", src, *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def load_upkeep():
    p = os.path.join(GPU, "upkeep", "upkeep.py")
    spec = importlib.util.spec_from_file_location("bridgeai_upkeep_for_image_tag", p)
    if not spec or not os.path.isfile(p):
        return None
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def upkeep_rev(src):
    """(rev, why) from upkeep's audit log: the last applied gate deploy of this gpu-host tree, `-dirty` when the tree's digest is not the one the
    deploy recorded (a file changed or was added by hand since). None when src is not inside this gpu-host tree or no deploy is recorded."""
    if os.path.commonpath([os.path.realpath(src), os.path.realpath(GPU)]) != os.path.realpath(GPU):
        return None
    sd = os.environ.get("UPKEEP_STATE_DIR") or os.path.join(os.path.expanduser("~"), ".local", "state", "bridgeai-upkeep")
    try:
        with open(os.path.join(sd, "audit.jsonl"), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict) or e.get("step") != "gate-deploy" or e.get("result") != "ok":
            continue
        m = re.match(r"([0-9a-f]{12}) ", str(e.get("ref") or ""))
        if not m:
            return None                                                   # the last good deploy came from a directory: no commit to name
        after = (e.get("after") or {}).get("tree") if isinstance(e.get("after"), dict) else None
        dirty = True
        try:
            up = load_upkeep()
            if up and after:
                tree, _skipped = up.walk_tree(GPU)
                dirty = up.short(up.tree_digest({r: up.md5_path(p) for r, (p, _s) in tree.items()})) != after
        except Exception:                                                 # noqa: BLE001 -- unreadable means unknown, and unknown is dirty
            dirty = True
        return m.group(1)[:7] + ("-dirty" if dirty else ""), f"upkeep deploy of {e.get('at', '?')}" + (" (tree changed since)" if dirty else "")
    return None


def revision(src):
    """(rev, where it came from) of a build from src."""
    src = os.path.abspath(src or ".")
    top = git(src, "rev-parse", "--show-toplevel")
    # A git tree around src counts only when it tracks src, or tracks this gpu-host tree from the same top (a new, still untracked folder of
    # this repository): a repository higher up that does not (a home folder kept in git, a parent project) would name its own commit, and
    # would even say "clean" when it ignores the copy.
    if top:
        tracks_src = bool((git(src, "ls-files", "--", ".") or "").strip())
        tracks_gpu = bool((git(GPU, "ls-files", "--", ".") or "").strip()) and (git(GPU, "rev-parse", "--show-toplevel") or "").strip() == top.strip()
        if not (tracks_src or tracks_gpu):
            top = None
    if top:
        head = (git(src, "rev-parse", "--short=7", "HEAD") or "").strip()
        if re.fullmatch(r"[0-9a-f]{7,40}", head):
            st = git(src, "status", "--porcelain", "--untracked-files=normal", "--", ".")
            dirty = st is None or bool(st.strip())
            return head + ("-dirty" if dirty else ""), "git" + (" (uncommitted changes in " + os.path.relpath(src, top.strip()) + ")" if dirty else "")
    env = os.environ.get("IMAGE_TAG_REV", "")
    if env:
        if not REV_RE.fullmatch(env) or env.startswith("norev"):
            raise Fail("IMAGE_TAG_REV must be a short commit (7-40 hex), optionally with -dirty")
        return env, "IMAGE_TAG_REV"
    up = upkeep_rev(src)
    if up:
        return up
    return "norev", "not a git tree, no IMAGE_TAG_REV, no upkeep deploy recorded"


# ---------------------------------------------------------------------------------------------------------------- docker state
def image(ref):
    """{id, tags, created} of an image, or None."""
    rc, out = dk("image", "inspect", ref)
    if rc != 0:
        return None
    try:
        d = json.loads(out)[0]
    except (ValueError, IndexError, KeyError, TypeError):
        return None
    return {"id": d.get("Id"), "tags": d.get("RepoTags") or [], "created": d.get("Created") or ""}


def repo_tags(name):
    """{tag: image id} of every tag of this one repository."""
    rc, out = dk("images", "--no-trunc", "--format", "{{.Repository}}|{{.Tag}}|{{.ID}}", name)
    if rc != 0:
        raise Fail(f"docker images {name} failed", 1)
    tags = {}
    for line in out.splitlines():
        p = line.strip().split("|")
        if len(p) == 3 and p[0] == name and p[1] != "<none>":
            tags[p[1]] = p[2]
    return tags


def containers():
    """[{name, image id, config image}] of every container (running or not), or None when docker cannot list them."""
    rc, out = dk("ps", "-aq", "--no-trunc")
    if rc != 0:
        return None
    ids = out.split()
    if not ids:
        return []
    rc, out = dk("inspect", "--type", "container", *ids)
    try:
        rows = json.loads(out) if rc == 0 else None
    except ValueError:
        rows = None
    if not isinstance(rows, list):
        return None
    return [{"name": str(r.get("Name") or "").lstrip("/"), "image": r.get("Image"), "config": (r.get("Config") or {}).get("Image")} for r in rows]


def tag(src, dst):
    rc, out = dk("tag", src, dst)
    if rc != 0:
        raise Fail(f"docker tag {src} {dst} failed", 1)


def created_day(img):
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", img.get("created") or "")
    return "".join(m.groups()) if m else today()


def free_dated(name, live, day, rev, iid, tags):
    """The dated tag for image iid: day-rev, or day-rev.N when day-rev already names another image."""
    base = f"{prefix(live)}{day}-{rev}"
    n = 1
    while True:
        t = base if n == 1 else f"{base}.{n}"
        if tags.get(t) in (None, iid):
            return t
        n += 1


def keep_named(name, live, iid, tags, moving):
    """Before a tag in `moving` leaves image iid: if no other tag of this repository would stay on it, give it a dated tag of its build day (rev
    norev), so it stays visible, listable and reachable by rollback. Returns the tag it got, or None."""
    left = [t for t, i in tags.items() if i == iid and t not in moving]
    if left:
        return None
    img = image(iid)
    if not img:
        return None
    t = free_dated(name, live, created_day(img), "norev", iid, tags)
    tag(iid, f"{name}:{t}")
    tags[t] = iid
    return t


def recreate_hints(name, live, want, ctrs):
    """Lines naming the containers made from NAME:LIVE that do not run the image LIVE names now, and how to remake each."""
    refs = {f"{name}:{live}"} | ({name} if live == "latest" else set())
    out = []
    for c in ctrs or []:
        if c["config"] not in refs or c["image"] == want:
            continue
        n = c["name"]
        if n in SERVICES:
            how = f"gpu-host/run_services.sh create {n}   (a running one is left alone: stop it first, or wait for the gate's idle stop)"
        elif name.startswith("bridgeai-place") and n.endswith("doc") and len(n) > 3:
            how = f"sudo bridgeai-place recreate {n[:-3]}   (the installed copy of places/place.py; while the place is closed, refused while it runs)"
        elif name == "bridgeai-q3ded":
            how = f"gpu-host/places/q3ded/run.sh ADDRESS {n}"
        else:
            how = "remove it and make it again with the command that made it"
        out.append(f"  {n}: {how}")
    return out


def build_alive(t):
    """True when the build that owns the temporary tag building-PID still runs (this one included): a build under another user (its lock is in
    its own home) or under sudo must not lose its image between its build and its promote."""
    pid = t[len("building-"):]
    return pid.isdigit() and os.path.exists(f"/proc/{pid}")


def prune(name, live, ctrs, keep_ids=(), quiet=False):
    """Untag the dated tags of NAME:LIVE beyond the newest IMAGE_TAG_KEEP, and stale build tags. Returns the tags removed."""
    if ctrs is None:
        say("prune: docker cannot list the containers: nothing removed (an image in use must never go)")
        return []
    try:
        keep = max(1, int(os.environ.get("IMAGE_TAG_KEEP") or KEEP))
    except ValueError:
        keep = KEEP
    tags = repo_tags(name)
    used = {c["image"] for c in ctrs}
    protect = used | {tags.get(live), tags.get(prev_tag(live))} | set(keep_ids)
    rx = dated_re(live)
    dated = []
    for t, i in tags.items():
        m = rx.fullmatch(t)
        if m:
            img = image(i) or {}
            dated.append(((m.group(1), img.get("created") or "", int(m.group(3) or 1)), t, i))
    dated.sort(reverse=True)
    old = [(t, i) for _k, t, i in dated[keep:]]
    old += [(t, i) for t, i in tags.items() if t.startswith("building-") and not build_alive(t)]   # a build stopped between its build and its promote
    removed, kept = [], []
    for t, i in old:
        if i in protect:
            kept.append(t)
            continue
        rc, _ = dk("rmi", f"{name}:{t}")
        (removed if rc == 0 else kept).append(t)
    if not quiet and (removed or kept):
        say(f"prune {name}: removed {', '.join(removed) or 'none'}" + (f"; kept (in use, latest/prev, or docker refused) {', '.join(kept)}" if kept else ""))
    return removed


# ---------------------------------------------------------------------------------------------------------------- state
def state_dir():
    d = os.environ.get("IMAGE_TAG_STATE_DIR") or os.path.join(os.path.expanduser("~"), ".local", "state", "bridgeai-images")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


class Lock:
    def __init__(self, name):
        self.path = os.path.join(state_dir(), f"lock-{name}")

    def __enter__(self):
        self.f = open(self.path, "a")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            say(f"another build or rollback of this image holds {self.path}: waiting")
            fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        self.f.close()


def log(entry):
    entry = {"at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **entry}
    try:
        fd = os.open(os.path.join(state_dir(), "images.jsonl"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError as e:
        say(f"note: images.jsonl not written ({e.strerror})")


# ---------------------------------------------------------------------------------------------------------------- actions
def promote(name, live, new_id, rev, why=""):
    """Name a freshly built image: dated tag, LIVE -> it, the old LIVE -> prev, prune. Returns the dated tag."""
    tags = repo_tags(name)
    old = tags.get(live)
    pv = prev_tag(live)
    if old == new_id:
        have = [t for t, i in tags.items() if i == new_id and dated_re(live).fullmatch(t)]
        say(f"{name}:{live} unchanged: the build gave the image it already names" + (f" ({name}:{have[0]})" if have else "") + "; prev not moved")
        if not have:
            t = free_dated(name, live, today(), rev, new_id, tags)
            tag(new_id, f"{name}:{t}")
            have = [t]
        return have[0]
    dated = free_dated(name, live, today(), rev, new_id, tags)
    tag(new_id, f"{name}:{dated}")
    tags[dated] = new_id
    if old:
        keep_named(name, live, old, tags, {live})                    # the old LIVE keeps a name besides prev
        if tags.get(pv) and tags[pv] != old:
            keep_named(name, live, tags[pv], tags, {pv})             # the image prev leaves keeps one too
        tag(old, f"{name}:{pv}")
    tag(new_id, f"{name}:{live}")
    say(f"tagged {name}:{dated} ({new_id.split(':')[-1][:12]}, rev {rev}{', ' + why if why else ''}); {name}:{live} -> it"
        + (f"; {name}:{pv} -> the previous {old.split(':')[-1][:12]}" if old else ""))
    ctrs = containers()
    removed = prune(name, live, ctrs)
    hints = recreate_hints(name, live, new_id, ctrs)
    if hints:
        say(f"containers made from {name}:{live} that still run the previous image (they take the new one when remade):")
        for h in hints:
            say(h)
    log({"action": "build", "ref": f"{name}:{live}", "dated": dated, "id": new_id, "prev_id": old, "rev": rev, "pruned": removed})
    return dated


def build(ref, src, args):
    name, live = split_ref(ref)
    if not args:
        raise Fail("build needs the docker build arguments (at least the context)")
    if any(a in ("-t", "--tag") or a.startswith("--tag=") or (a.startswith("-t") and not a.startswith("--")) for a in args):   # also -tNAME
        raise Fail("do not pass -t: the helper names the build")
    if src is None:
        ctx = args[-1]
        src = ctx if os.path.isdir(ctx) else "."
    rev, why = revision(src)
    with Lock(name):
        tmp = f"building-{os.getpid()}"
        say(f"building {name}:{live} (rev {rev}) from {os.path.abspath(src)}")
        rc, _ = dk("build", "-t", f"{name}:{tmp}", *args, timeout=6 * 3600, capture=False)
        if rc != 0:
            dk("rmi", f"{name}:{tmp}")
            raise Fail(f"docker build failed (rc {rc}): nothing was retagged, {name}:{live} still names the previous image", 1)
        img = image(f"{name}:{tmp}")
        if not img or not img["id"]:
            raise Fail(f"the build ended but {name}:{tmp} is not there: nothing retagged", 1)
        try:
            dated = promote(name, live, img["id"], rev, why)
        finally:
            dk("rmi", f"{name}:{tmp}")
        return dated


def rollback(ref, target=None):
    name, live = split_ref(ref)
    pv = prev_tag(live)
    if target and ":" in target:
        tn, _, target = target.partition(":")
        if tn != name:
            raise Fail(f"{tn}:{target} is another image: a rollback stays inside {name}")
    target = target or pv
    if not TAG_RE.fullmatch(target) or target.startswith("building-") or target == live:
        raise Fail(f"{target!r} is not a tag to roll back to")
    if target != pv and not dated_re(live).fullmatch(target):              # never another variant: `stt:gpu cpu` would put the CPU build on the GPU
        raise Fail(f"{name}:{target} is not {pv} nor a dated build of {name}:{live} ({prefix(live)}YYYYMMDD-<rev>); move other tags by hand with docker tag")
    with Lock(name):
        tags = repo_tags(name)
        want = tags.get(target)
        if not want:
            dated = [t for t in tags if dated_re(live).fullmatch(t)]
            raise Fail(f"{name}:{target} does not exist; there are: {', '.join(sorted(dated, reverse=True)) or 'no dated tags'}" + (f", {pv}" if pv in tags else ""))
        cur = tags.get(live)
        ctrs = containers()
        if cur == want:
            say(f"{name}:{live} already names {name}:{target} ({want.split(':')[-1][:12]}): nothing to do")
        else:
            if cur:
                keep_named(name, live, cur, tags, {live, pv})        # what LIVE leaves keeps a dated name
                old_prev = tags.get(pv)
                if old_prev and old_prev not in (cur, want):
                    keep_named(name, live, old_prev, tags, {pv})
            tag(want, f"{name}:{live}")
            if cur:
                tag(cur, f"{name}:{pv}")
            names = sorted(t for t, i in tags.items() if i == want and dated_re(live).fullmatch(t))
            say(f"{name}:{live} -> {names[0] if names else target} ({want.split(':')[-1][:12]})"
                + (f"; {name}:{pv} -> the image it left ({cur.split(':')[-1][:12]}): `image_rollback.sh {name}:{live}` again undoes this" if cur else ""))
            log({"action": "rollback", "ref": f"{name}:{live}", "to": target, "id": want, "from_id": cur})
        hints = recreate_hints(name, live, want, ctrs)
        if hints:
            say("recreate these to run it (a running container keeps its image until it is remade):")
            for h in hints:
                say(h)
        elif ctrs is None:
            say("note: docker cannot list the containers: check which ones use this image by hand")
        else:
            say("no container needs a recreate")


def listing(ref):
    name, live = split_ref(ref)
    tags = repo_tags(name)
    ctrs = containers() or []
    rx = dated_re(live)
    rows = sorted(((rx.fullmatch(t).group(1), (image(i) or {}).get("created") or "", t, i) for t, i in tags.items() if rx.fullmatch(t)), reverse=True)
    if not rows:
        say(f"{name}:{live}: no dated tags yet")
    for _d, _c, t, i in rows:
        marks = [m for m, tg in ((live, live), ("prev", prev_tag(live))) if tags.get(tg) == i]
        users = [c["name"] for c in ctrs if c["image"] == i]
        say(f"{name}:{t}  {i.split(':')[-1][:12]}" + (f"  [{', '.join(marks)}]" if marks else "") + (f"  used by {', '.join(users)}" if users else ""))
    for tg in (live, prev_tag(live)):
        i = tags.get(tg)
        if i and not any(r[3] == i for r in rows):
            say(f"{name}:{tg}  {i.split(':')[-1][:12]}  (no dated tag: built before image_tag)")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 2
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "build":
            if not rest:
                raise Fail("build NAME[:LIVE] [--src DIR] [--] DOCKER_BUILD_ARGS...")
            ref, rest = rest[0], rest[1:]
            src = None
            if rest[:1] == ["--src"]:
                if len(rest) < 2:
                    raise Fail("--src needs a directory")
                src, rest = rest[1], rest[2:]
                if not os.path.isdir(src):
                    raise Fail(f"--src {src}: not a directory")
            if rest[:1] == ["--"]:
                rest = rest[1:]
            print(build(ref, src, rest))
        elif cmd == "rollback":
            if len(rest) not in (1, 2):
                raise Fail("rollback NAME[:LIVE] [TAG]")
            rollback(rest[0], rest[1] if len(rest) == 2 else None)
        elif cmd == "list":
            if len(rest) != 1:
                raise Fail("list NAME[:LIVE]")
            listing(rest[0])
        elif cmd == "rev":
            rev, why = revision(rest[0] if rest else ".")
            print(rev + (f"   ({why})" if why else ""))
        else:
            raise Fail(f"unknown command {cmd!r} (build, rollback, list, rev; --help)")
    except Fail as e:
        print(f"image_tag: {e}", file=sys.stderr)
        return e.code
    return 0


if __name__ == "__main__":
    sys.exit(main())
