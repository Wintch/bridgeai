#!/usr/bin/env python3
"""What is inside one bot, repeatable (S10 step 1): counts only, never a file's content.

Runs inside a throwaway container of the agent image, with the stack's persist dir at /p and its workdir at /w, both read-only,
no network (ops/after_batch.py does that for every stack):

  python3 -I bot_inventory.py NAME            CHECK lines for one bot (inventory.NAME and triage.NAME)
  python3 -I bot_inventory.py NAME --json     the whole inventory as JSON (skills with their sha256)
  python3 -I bot_inventory.py --aggregate DIR [--accept]
                                              on the Docker host, over DIR/<name>.json of every bot: CHECK lines for all of them,
                                              with the fleet's common files taken out (see "Inherited" below) and the reviewed ones
                                              (REVIEWED, below); --accept adds every finding left to REVIEWED, after a person read them
Reviewed: INV_REVIEWED (default ops/bot_inventory_reviewed.json on the Docker host, never in git) maps "<bot>/<file>" to the sha256
of a flagged file someone read and found harmless (a skill's own "do not tell the person the tool name" style rule). It is not
reported again while its content stays the same; any change flags it again.

Inventory:
  - skills under /p/skills, against the image's own list (/app/image-skills.json, {relative path: sha256}):
    image (same file), learned (an image skill the bot changed), own (not in the image), by top-level folder;
  - memories (/p/memories/*.md);
  - the workdir: files per top-level folder, scripts (.py .sh .js .cjs .mjs) outside third-party trees, and the third-party
    trees themselves (a Python venv, node_modules, an unpacked app with its own license folder), named by folder only.
Inherited: a skill file that is not in the current image but is identical (same path, same sha256) in at least two thirds of the
bots is a leftover of an earlier image (upstream dropped it; start_hermes.sh keeps every skill the image does not have, so it stays
in every persist dir). It is counted apart, not as the bot's own. A skill shared by a few bots (the job-search ones) stays own.
Triage: content_guard (injection at medium, secret shapes) over the memories and the learned and own skills. The image's own
skills and the inherited ones are the same in every bot and were looked at once (S10 step 5, 2026-11-30): not reported again.
A file is named in the JSON by its relative path only. The CHECK lines carry numbers and names of files that need a look.
Coverage: "nothing flagged" covers only what was read. Each file the triage could not read whole is listed in triage.coverage with
why: size cap (only the first TEXT_MAX bytes were scanned), not UTF-8 (over 1 % undecodable), binary (over 1 % NUL bytes), unsupported
(an archive, image, PDF, executable or other media by its first bytes: content_guard cannot look inside) or unreadable (an OS error;
it no longer stops the whole inventory). Text is told by how a file decodes, never by its first bytes alone, and whatever is not text
is still scanned as far as it decodes: a header or a stray NUL never hides a file from the scan. The CHECK line says "N of M" and
names them. A memory or a markdown file (SKILL.md, its references) not read whole fails the line: that is text the agent reads and
follows, so an unexamined one is not a clean one; an incidental binary (an icon in a skill folder) leaves it ok, named. Idea: NVIDIA
SkillSpector's scan-completeness ledger (a partial scan is never reported SAFE; required SKILL.md content that cannot be read is fatal),
https://github.com/NVIDIA/SkillSpector, commit aadffa3 (2026-11-29), docs/scan-completeness.md, Apache-2.0, read 2026-12-01; reimplemented.
"""
import hashlib, importlib.util, json, os, sys

P = os.environ.get("INV_PERSIST", "/p")
W = os.environ.get("INV_WORKDIR", "/w")
IMAGE_LIST = os.environ.get("INV_IMAGE_SKILLS", "/app/image-skills.json")
GUARD = os.environ.get("INV_CONTENT_GUARD", "/app/content_guard.py")
SCRIPT_EXT = (".py", ".sh", ".js", ".cjs", ".mjs")
TEXT_MAX = int(os.environ.get("INV_TEXT_MAX", "1000000"))   # bytes of one file the triage reads
SKIP_WALK = {".git", "__pycache__", ".cache", "cache"}


def sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def third_party(dirpath, dirnames, filenames):
    """A folder that is someone else's software, kept whole: a Python venv, node_modules, site-packages, an unpacked app."""
    base = os.path.basename(dirpath)
    return ("pyvenv.cfg" in filenames or base in ("node_modules", "site-packages", "dist-packages")
            or ("license" in dirnames and any(f.lower().startswith(("readme", "copying", "license")) for f in filenames)))


def skills():
    try:
        image = json.load(open(IMAGE_LIST))
    except (OSError, ValueError):
        image = None
    out = {"image": 0, "learned": [], "own": [], "image_list": image is not None}
    root = os.path.join(P, "skills")
    for d, ds, fs in os.walk(root):
        ds[:] = [x for x in ds if x not in SKIP_WALK]
        for f in fs:
            p = os.path.join(d, f)
            rel = os.path.relpath(p, root)
            if rel.startswith(".") or not os.path.isfile(p):
                continue
            try:
                h = sha(p)
            except OSError:   # named in the triage's coverage as unreadable instead of stopping the whole inventory
                h = "unreadable"
            if image is None or rel not in image:
                out["own"].append([rel, h])
            elif h == image[rel]:
                out["image"] += 1
            else:
                out["learned"].append([rel, h])
    return out


def memories():
    d = os.path.join(P, "memories")
    try:
        return sorted(f for f in os.listdir(d) if f.endswith(".md"))
    except OSError:
        return []


def workdir():
    per_top, scripts, trees = {}, 0, []
    for d, ds, fs in os.walk(W):
        rel = os.path.relpath(d, W)
        if third_party(d, ds, fs) and rel != ".":
            trees.append(rel)
            ds[:] = []
            continue
        ds[:] = [x for x in ds if x not in SKIP_WALK]
        top = rel.split(os.sep)[0] if rel != "." else "(top)"
        per_top[top] = per_top.get(top, 0) + len(fs)
        scripts += sum(1 for f in fs if f.endswith(SCRIPT_EXT))
    return {"files_per_top": dict(sorted(per_top.items(), key=lambda x: -x[1])), "scripts": scripts, "third_party": sorted(trees)}


# first bytes of formats content_guard cannot read inside (archives, images, media, documents)
MAGIC = [(b"PK\x03\x04", "zip"), (b"\x1f\x8b", "gzip"), (b"7z\xbc\xaf\x27\x1c", "7z"), (b"\xfd7zXZ\x00", "xz"), (b"(\xb5/\xfd", "zstd"),
         (b"Rar!", "rar"), (b"%PDF", "pdf"), (b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF8", "gif"), (b"RIFF", "riff"),
         (b"\x7fELF", "elf"), (b"OggS", "ogg"), (b"ID3", "mp3"), (b"\x1aE\xdf\xa3", "matroska"), (b"SQLite format 3\x00", "sqlite")]


def read_text(p):
    """(text or None, why it was not read whole or None). The text is the first TEXT_MAX bytes when the file is bigger.
    Text is told by how it decodes, never by its first bytes alone: a file that only starts like an image ("GIF89a" then
    instructions) or carries a stray NUL is text the agent can read, so it is scanned and not named. Whatever does not decode
    as text is still scanned as far as it decodes (as before the coverage report), and named with why."""
    try:
        size = os.path.getsize(p)
        with open(p, "rb") as f:
            raw = f.read(TEXT_MAX)
    except OSError as e:
        return None, f"unreadable ({type(e).__name__})"
    cap = f"size cap (first {TEXT_MAX} of {size} bytes)" if size > TEXT_MAX else None
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace"), cap
    t = raw.decode("utf-8", "replace")
    limit = max(8, len(raw) // 100)
    nul, bad = raw.count(b"\x00"), t.count("\ufffd")
    if nul <= limit and bad <= limit:
        return t, cap
    kind = next((k for m, k in MAGIC if raw.startswith(m)), None)
    if kind is None and raw[4:8] == b"ftyp":
        kind = "mp4"
    if kind is None and raw[257:262] == b"ustar":
        kind = "tar"
    if kind:
        return t, f"unsupported ({kind})"
    if nul > limit:
        return t, "binary"
    return t, f"not UTF-8 ({bad} undecodable characters)"   # more than 1 %: scanned as far as it decodes, not as the agent would read it


def required(label):
    """A file whose text the agent reads and follows: a memory or any markdown (SKILL.md and its references). Not read whole = fail."""
    return label.startswith("memories/") or label.lower().endswith(".md")


def triage(paths):
    try:
        spec = importlib.util.spec_from_file_location("content_guard", GUARD)
        cg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cg)
    except Exception as e:   # no detector: say so instead of reporting a clean triage
        return {"error": f"content_guard unavailable ({type(e).__name__})"}
    flagged, secrets, partial = [], [], []
    for label, p in paths:
        t, why = read_text(p)
        if why:
            partial.append({"file": label, "why": why, "required": required(label)})
        if t is None:
            continue
        r = cg.scan_injection(t, "medium")
        h = hashlib.sha256(t.encode("utf-8", "replace")).hexdigest()
        if r["flagged"]:
            flagged.append({"file": label, "sha": h, "risk": r["risk_score"], "patterns": sorted({m["pattern"] for m in r["matches"]})})
        s = cg.scan_secrets(t)
        if s["count"]:
            secrets.append({"file": label, "sha": h, "types": sorted({x["type"] for x in s["findings"]})})
    return {"scanned": len(paths), "flagged": flagged, "secrets": secrets, "coverage": {"files": len(paths), "not_whole": partial}}


def inventory():
    sk, mem = skills(), memories()
    paths = [("memories/" + m, os.path.join(P, "memories", m)) for m in mem]
    paths += [("skills/" + r, os.path.join(P, "skills", r)) for r, _ in sk["learned"] + sk["own"]]
    return {"skills": sk, "memories": mem, "workdir": workdir(), "triage": triage(paths)}


def lines(name, inv, common=frozenset(), reviewed=None):
    """common: {(relative path, sha256)} of the fleet's inherited skill files; reviewed: {"<bot>/<file>": sha256} (module doc)."""
    reviewed = reviewed or {}
    sk, wd, tr = inv["skills"], inv["workdir"], dict(inv["triage"])
    own = [r for r, h in sk["own"] if (r, h) not in common]
    inherited = len(sk["own"]) - len(own)
    if "error" not in tr:   # findings in inherited files were looked at once for the whole fleet
        keep = {"skills/" + r for r, h in sk["own"] if (r, h) not in common} | {"skills/" + r for r, _ in sk["learned"]}
        keep |= {"memories/" + m for m in inv["memories"]}
        ok = lambda f: f["file"] in keep and reviewed.get(f"{name}/{f['file']}") != f.get("sha")
        n_rev = sum(1 for f in tr["flagged"] + tr["secrets"] if f["file"] in keep and not ok(f))
        tr["flagged"] = [f for f in tr["flagged"] if ok(f)]
        tr["secrets"] = [s for s in tr["secrets"] if ok(s)]
        tr["scanned"] = len(keep)
        tr["reviewed"] = n_rev
        cov = tr.get("coverage")   # absent in an inventory made by an older image: said so, never read as full
        tr["not_whole"] = [c for c in cov["not_whole"] if c["file"] in keep] if cov else None
    own_tops = sorted({r.split("/")[0] for r in own})
    out = [f"CHECK inventory.{name} ok skills {sk['image']} image, {inherited} inherited, {len(sk['learned'])} learned, {len(own)} own"
           + (f" ({', '.join(own_tops[:6])}{'…' if len(own_tops) > 6 else ''})" if own_tops else "")
           + f"; {len(inv['memories'])} memory file(s); workdir {sum(wd['files_per_top'].values())} files, {wd['scripts']} scripts, "
           + f"{len(wd['third_party'])} third-party tree(s)" + ("" if sk["image_list"] else "; no image skill list: every skill counted as own")]
    if "error" in tr:
        out.append(f"CHECK triage.{name} fail {tr['error']}")
        return out
    nw = tr.get("not_whole")
    whole = tr["scanned"] - len(nw or [])
    cover = (f"{whole} of {tr['scanned']}" if nw else f"{tr['scanned']}") + " memories and non-image skills"
    # what was not read whole, by reason, with the first names: a clean result covers only the rest
    gap = ""
    if nw is None:
        gap = "; coverage not reported (inventory from an older image): nothing flagged covers only what it read"
    elif nw:
        why = {}
        for c in nw:
            why.setdefault(c["why"].split(" (")[0], []).append(c["file"])
        gap = "; not read whole: " + ", ".join(f"{len(v)} {k}" for k, v in sorted(why.items())) + " (" \
              + ", ".join(c["file"] for c in sorted(nw, key=lambda c: (not c["required"], c["file"]))[:5]) + ")"
    req = [c["file"] for c in nw or [] if c["required"]]
    if tr["flagged"] or tr["secrets"]:
        names = [f["file"] for f in tr["flagged"]] + [s["file"] for s in tr["secrets"]]
        out.append(f"CHECK triage.{name} fail {len(tr['flagged'])} flagged, {len(tr['secrets'])} with secret shapes, of {cover}: "
                   f"{', '.join(sorted(set(names))[:5])} (read them before trusting the bot's memory){gap}")
    elif req:
        out.append(f"CHECK triage.{name} fail {len(req)} memory or markdown file(s) not read whole, so not known clean: {', '.join(req[:5])}; "
                   f"nothing flagged in {cover}{gap}")
    else:
        out.append(f"CHECK triage.{name} ok {cover} scanned, nothing flagged"
                   + (f" ({tr['reviewed']} reviewed finding(s) unchanged)" if tr.get("reviewed") else "") + gap)
    return out


REVIEWED = os.environ.get("INV_REVIEWED", "ops/bot_inventory_reviewed.json")


def aggregate(d, accept=False):
    """CHECK lines for every DIR/<name>.json, with the fleet's common (inherited) skill files and the reviewed findings taken out."""
    try:
        reviewed = json.load(open(REVIEWED))
    except (OSError, ValueError):
        reviewed = {}
    invs = {}
    for f in sorted(os.listdir(d)):
        if f.endswith(".json"):
            try:
                invs[f[:-5]] = json.load(open(os.path.join(d, f)))
            except (OSError, ValueError):
                invs[f[:-5]] = None
    seen = {}
    for inv in invs.values():
        for r, h in (inv or {}).get("skills", {}).get("own", []):
            if h != "unreadable":   # not a content: the same file unreadable on many bots is never taken for an inherited one
                seen[(r, h)] = seen.get((r, h), 0) + 1
    need = max(3, -(-2 * len([i for i in invs.values() if i]) // 3))   # two thirds, rounded up, at least 3
    common = frozenset(k for k, c in seen.items() if c >= need)
    if accept:   # a person read every finding left: remember them by content (inherited files are never reported, so not kept)
        for name, inv in invs.items():
            if not inv:
                continue
            inherited = {"skills/" + r for r, h in inv["skills"]["own"] if (r, h) in common}
            for f in inv["triage"].get("flagged", []) + inv["triage"].get("secrets", []):
                if f.get("sha") and f["file"] not in inherited:
                    reviewed[f"{name}/{f['file']}"] = f["sha"]
        tmp = REVIEWED + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(reviewed, fh, indent=1, sort_keys=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, REVIEWED)
    out = []
    for name, inv in invs.items():
        out += lines(name, inv, common, reviewed) if inv else [f"CHECK inventory.{name} fail the inventory did not run"]
    return out


def main(argv):
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    if argv[0] == "--aggregate" and len(argv) > 1:
        print("\n".join(aggregate(argv[1], accept="--accept" in argv[2:])))
        return 0
    inv = inventory()
    if "--json" in argv[1:]:
        print(json.dumps(inv, ensure_ascii=False, indent=1))
    else:
        print("\n".join(lines(argv[0], inv)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
