#!/usr/bin/env python3
"""Make the public copy of this repository: one commit per publication on a local branch, never a push.

The development history stays where it is. The public branch starts with no parent and gets, at each run, the tree of the source commit
without the paths of ops/publish/public_exclude.txt and without the `# private-pack-begin` .. `# private-pack-end` blocks of the
Dockerfile and the lines between a `<!-- private-begin -->` line and the next `<!-- private-end -->` line of any Markdown document. Markdown
links to a left-out path are taken out too (a table row or list item that only pointed there goes whole), so the
documents keep their links where the files exist. Its history is its own, so later publications are plain fast-forwards.

Names that identify a person or this installation are replaced in file contents and file names, so the development tree (and what it
deploys) keeps them and the public copy does not. The list stays outside the repository (--names, BRIDGEAI_PUBLIC_NAMES, else
~/.config/bridgeai/public-names.txt), one "old => new" per line, "re:pattern => template" for a regular expression. Plain names keep
their case (lower, UPPER, Capitalized). No list, or a name that is still there afterwards, and nothing is exported.

gateway sysadmin downloads its installer from the public repository at a pinned commit (INSTALL_COMMIT in sysadmin.py). When the pinned
commit is not part of the public branch with the same installer files, a second commit pins the first one.

  ops/export_public.py [--source HEAD] [--branch public] [--message "..."] [--names FILE] [--scan "aibridge/ops/privacy_scan.sh --tree"]
"""
import argparse
import os
import posixpath
import re
import shlex
import subprocess
import sys
import tempfile

LIST = "aibridge/ops/publish/public_exclude.txt"
DOCKERFILE = "aibridge/Dockerfile.hermes-agent"
SYSADMIN = "aibridge/sysadmin.py"
HOSTCARE = "aibridge/ops/hostcare/"
INSTALL_FILES = ("install.sh", "hostcare_mcp.py", "audit_root.py")
NAMES = "~/.config/bridgeai/public-names.txt"
BEGIN, END = "# private-pack-begin", "# private-pack-end"
MD_BEGIN, MD_END = "<!-- private-begin -->", "<!-- private-end -->"
PIN = re.compile(r'^INSTALL_COMMIT = "([0-9a-f]{40})"', re.M)


class Refused(Exception):
    pass


def git(*args, env=None, data=None, check=True):
    p = subprocess.run(["git", *args], input=data, capture_output=True, text=True, env={**os.environ, **(env or {})})
    if check and p.returncode:
        raise Refused(f"git {' '.join(args[:2])}: {p.stderr.strip()}")
    return p.stdout if check else (p.returncode, p.stdout)


def show(rev, path):
    rc, out = git("show", f"{rev}:{path}", check=False)
    return out if rc == 0 else None


def excluded(source):
    text = show(source, LIST)
    if text is None:
        raise Refused(f"{LIST} is not in the source commit")
    paths = [x.strip() for x in text.splitlines() if x.strip() and not x.lstrip().startswith("#")]
    if not paths:
        raise Refused(f"{LIST} names no path")
    return paths


def strip_blocks(text):
    out, inside = [], False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith(BEGIN):
            if inside:
                raise Refused(f"{DOCKERFILE}: a private-pack block opens inside another")
            inside = True
        elif line.lstrip().startswith(END):
            if not inside:
                raise Refused(f"{DOCKERFILE}: {END} without a begin")
            inside = False
        elif not inside:
            out.append(line)
    if inside:
        raise Refused(f"{DOCKERFILE}: a private-pack block is not closed")
    return "".join(out)


def strip_md_blocks(doc, text):
    """The Markdown without the lines between a private-begin and a private-end marker line (the markers go too)."""
    if MD_BEGIN not in text and MD_END not in text:
        return text
    out, inside = [], False
    for line in text.splitlines(keepends=True):
        mark = line.strip()
        if mark == MD_BEGIN:
            if inside:
                raise Refused(f"{doc}: a private block opens inside another")
            inside = True
        elif mark == MD_END:
            if not inside:
                raise Refused(f"{doc}: {MD_END} without a begin")
            inside = False
        elif not inside:
            out.append(line)
    if inside:
        raise Refused(f"{doc}: a private block is not closed")
    return "".join(out).rstrip("\n") + "\n"


LINK = re.compile(r"\[((?:[^\[\]]|\[[^\]]*\])*)\]\(([^)\s]+)\)")


def left_out(doc, target, paths):
    if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:|#|/", target):
        return False
    full = posixpath.normpath(posixpath.join(posixpath.dirname(doc), target.split("#")[0]))
    return any(full == p or full.startswith(p + "/") for p in paths)


def delink(doc, text, paths):
    """The Markdown document without its links into the left-out paths."""
    out = []
    for line in text.splitlines(keepends=True):
        links = list(LINK.finditer(line))
        dead = [m for m in links if left_out(doc, m.group(2), paths)]
        if not dead:
            out.append(line)
            continue
        entry = re.match(r"\s*(\||[-*+] |\d+\. )", line)
        if entry and len(dead) == len(links):
            continue
        for m in reversed(dead):
            a, b = m.span()
            if not entry:
                line = line[:a] + m.group(1) + line[b:]
            elif line[b:].startswith(", "):      # one of several links in a cell: the link goes with its separator
                line = line[:a] + line[b + 2:]
            elif line[:a].endswith(", "):
                line = line[:a - 2] + line[b:]
            else:
                line = line[:a] + m.group(1) + line[b:]
        out.append(line)
    return "".join(out)


def replace_file(env, path, text):
    blob = git("hash-object", "-w", "--stdin", data=text).strip()
    mode = git("ls-files", "-s", "--", path, env=env).split()[0]
    git("update-index", "--cacheinfo", f"{mode},{blob},{path}", env=env)


def load_names(path):
    path = os.path.expanduser(path)
    try:
        with open(path, encoding="utf-8") as f:
            rows = [x.strip() for x in f if x.strip() and not x.lstrip().startswith("#")]
    except OSError:
        raise Refused(f"the list of names to replace is missing: {path}")
    rules = []
    for n, row in enumerate(rows, 1):
        old, sep, new = row.partition(" => ")
        if not sep or not old or not new:
            raise Refused(f"{path}: entry {n} is not 'old => new'")
        regex = old.startswith("re:")
        rules.append((re.compile(old[3:] if regex else re.escape(old), re.I), new, regex))
    if not rules:
        raise Refused(f"{path} names nothing")
    return rules


def rename(text, rules):
    for pattern, new, regex in rules:
        def swap(m, new=new, regex=regex):
            got, out = m.group(0), m.expand(new) if regex else new
            if got.islower():
                return out
            if got.isupper():
                return out.upper()
            if got[0].isupper() and got[1:].islower():
                return out.capitalize()
            return out if regex else got          # mixed case: left as it is, and the check after this refuses it
        text = pattern.sub(swap, text)
    return text


def named(text, rules):
    return any(pattern.search(text) for pattern, _, _ in rules)


def blobs(shas):
    """The content of each object, as bytes."""
    p = subprocess.run(["git", "cat-file", "--batch"], input="".join(s + "\n" for s in shas).encode(), capture_output=True)
    if p.returncode:
        raise Refused("git cat-file failed")
    out, data, at = {}, p.stdout, 0
    for sha in shas:
        end = data.index(b"\n", at)
        size = int(data[at:end].split()[2])
        out[sha] = data[end + 1:end + 1 + size]
        at = end + 2 + size
    return out


def replace_names(env, rules):
    """Replace the names in every file and path of the index; refuse if one is still there."""
    entries = []
    for row in git("ls-files", "-s", "-z", env=env).split("\0"):
        if row:
            meta, path = row.split("\t", 1)
            mode, sha, _ = meta.split()
            if mode != "160000":
                entries.append((mode, sha, path))
    content = blobs(sorted({sha for _, sha, _ in entries}))
    updates, left, paths = [], [], {path for _, _, path in entries}
    for mode, sha, path in entries:
        text = content[sha].decode("utf-8", "surrogateescape")
        binary = "\0" in text[:8000]
        new_text = text if binary else rename(text, rules)
        new_path = rename(path, rules)
        if named(new_text, rules) or named(new_path, rules):
            left.append(path)
            continue
        if new_path != path:
            if new_path in paths:
                raise Refused(f"replacing names makes two files collide at {new_path}")
            paths.add(new_path)
            updates.append(f"0 {'0' * 40}\t{path}\0")
        if new_text != text:
            p = subprocess.run(["git", "hash-object", "-w", "--stdin"], input=new_text.encode("utf-8", "surrogateescape"), capture_output=True)
            if p.returncode:
                raise Refused("git hash-object failed")
            sha = p.stdout.decode().strip()
        elif new_path == path:
            continue
        updates.append(f"{mode} {sha}\t{new_path}\0")
    if left:
        raise Refused(f"a name of the list is still in {len(left)} file(s): {', '.join(rename(x, rules) for x in left[:10])}")
    if updates:
        git("update-index", "-z", "--index-info", env=env, data="".join(updates))


def check_copies(tree):
    """Every COPY source of the public Dockerfile exists in the public tree."""
    text = show(tree, DOCKERFILE)
    if text is None:
        return
    for line in text.replace("\\\n", " ").splitlines():
        words = line.split()
        if not words or words[0] != "COPY" or any(w.startswith("--from=") for w in words):
            continue
        for src in [w for w in words[1:-1] if not w.startswith("--")]:
            path = "aibridge/" + src.rstrip("/")
            if not any(c in src for c in "*?[") and git("cat-file", "-e", f"{tree}:{path}", check=False)[0]:
                raise Refused(f"{DOCKERFILE} copies {src}, which the public tree does not have (mark it with {BEGIN})")


def public_tree(source, index, rules):
    env = {"GIT_INDEX_FILE": index}
    git("read-tree", source, env=env)
    paths = [x.rstrip("/") for x in excluded(source)]
    stale = [p for p in paths if not git("ls-files", "--", p, env=env)]
    if stale:          # a renamed directory or a typo would publish what the entry was meant to keep back
        raise Refused(f"{LIST}: nothing in the source matches {', '.join(stale)}: fix or remove the entry")
    git("rm", "--cached", "-r", "-q", "--", *paths, env=env)
    for doc in git("ls-files", "-z", "--", "*.md", env=env).split("\0"):
        text = show(source, doc) if doc else None
        if text is not None:
            new = delink(doc, strip_md_blocks(doc, text), paths)
            if new != text:
                replace_file(env, doc, new)
    docker = show(source, DOCKERFILE)
    if docker is not None:
        replace_file(env, DOCKERFILE, strip_blocks(docker))
    replace_names(env, rules)
    tree = git("write-tree", env=env).strip()
    check_copies(tree)
    return tree, env


def pin_holds(pin, tree, parent):
    if not parent or git("merge-base", "--is-ancestor", pin, parent, check=False)[0]:
        return False
    return all(show(pin, HOSTCARE + f) == show(tree, HOSTCARE + f) for f in INSTALL_FILES)


def scan(commit, command):
    with tempfile.TemporaryDirectory() as d:
        wt = os.path.join(d, "public")
        git("worktree", "add", "-q", "--detach", wt, commit)
        try:
            p = subprocess.run(shlex.split(command), cwd=wt, capture_output=True, text=True)
            if p.returncode:
                raise Refused("the scan of the public tree failed:\n" + (p.stdout + p.stderr)[-2000:])
        finally:
            git("worktree", "remove", "--force", wt)


def export(source, branch, message, scan_command, any_author=False, names=NAMES):
    rules = load_names(os.path.abspath(os.path.expanduser(names)))
    if named(message, rules):
        raise Refused("the commit message holds a name of the list")
    os.chdir(git("rev-parse", "--show-toplevel").strip())
    source = git("rev-parse", "--verify", source + "^{commit}").strip()
    if not any_author:
        for who in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
            if "users.noreply." not in git("var", who):
                raise Refused(f"{who} is not a no-reply address: set user.email (or pass --any-author)")
    rc, out = git("rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False)
    parent = out.strip() if rc == 0 else None
    if parent and not git("merge-base", source, parent, check=False)[0]:
        raise Refused(f"the branch {branch} shares history with the source: it is not an export, move it away first")
    with tempfile.TemporaryDirectory() as d:
        tree, env = public_tree(source, os.path.join(d, "index"), rules)
        parents = ["-p", parent] if parent else []
        code = show(tree, SYSADMIN) or ""
        found = PIN.search(code)
        repin = False
        if found:
            # the pin of the source, or the one already published: whichever still holds today's installer
            last = PIN.search(show(parent, SYSADMIN) or "") if parent else None
            good = next((m.group(1) for m in (found, last) if m and pin_holds(m.group(1), tree, parent)), None)
            if good and good != found.group(1):
                replace_file(env, SYSADMIN, PIN.sub(f'INSTALL_COMMIT = "{good}"', code, count=1))
                tree = git("write-tree", env=env).strip()
            repin = not good
        if parent and not repin and tree == git("rev-parse", parent + "^{tree}").strip():
            return parent, False
        commit = git("commit-tree", tree, *parents, "-m", message).strip()
        if repin:
            replace_file(env, SYSADMIN, PIN.sub(f'INSTALL_COMMIT = "{commit}"', code, count=1))
            pinned = git("write-tree", env=env).strip()
            commit = git("commit-tree", pinned, "-p", commit, "-m", "sysadmin: pin the installer to this repository").strip()
    scan(commit, scan_command)
    git("update-ref", f"refs/heads/{branch}", commit, *([parent] if parent else []))
    return commit, True


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--source", default="HEAD")
    ap.add_argument("--branch", default="public")
    ap.add_argument("--message", default="Public snapshot")
    ap.add_argument("--scan", default="aibridge/ops/privacy_scan.sh --tree")
    ap.add_argument("--names", default=os.environ.get("BRIDGEAI_PUBLIC_NAMES") or NAMES)
    ap.add_argument("--any-author", action="store_true")
    a = ap.parse_args(argv)
    try:
        commit, new = export(a.source, a.branch, a.message, a.scan, a.any_author, a.names)
    except Refused as e:
        print(f"export_public: {e}", file=sys.stderr)
        return 1
    print(f"export_public: {a.branch} is {commit}" + ("" if new else " (nothing new to publish)"))
    if new:
        print(f"nothing was pushed. To publish: git push <public remote> {a.branch}:main")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
