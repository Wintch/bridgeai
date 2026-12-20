#!/usr/bin/env python3
"""check-links.py REPO SHA | check-links.py --folder DIR — refuse a site with a symlink that leads out of the site tree.

The bot commits to the site repo, and an uploader that follows links publishes what a link points at: `x -> ~/.cloudflare.env`
would put the publisher's token on a public address. So a symlink is refused when its target is absolute, or when following it
(link by link, through linked folders too, the way the system would) leaves the tree, enters .git, ends at the whole tree (which in
the clone holds .git), or does not end. So is a link to a folder that holds it, directly or through other links: an uploader that
walks the tree would go round for ever. Any other link that stays inside the tree is fine, also when nothing is there.

The first form judges the COMMIT SHA of REPO, read straight from git (no checkout); the second a folder as it lies on disk, which
is what gets uploaded and may hold links no commit has. Exit 0 = fine, 3 = refused (one line per link, "path -> target (why)");
anything else = could not judge, which a publisher treats as a no.
"""
import graphlib
import os
import subprocess
import sys

MAX_LINKS = 40       # links followed for one path, as the kernel does
MAX_STEPS = 10000    # path components walked for one path: links that multiply each other must not run for ever


def follow(links, path):
    """Follow the link at `path` inside a tree whose symlinks are `links` ({path: target}). -> (None, where it ends) when it stays
    inside, else (why not, None)."""
    todo, done, followed = path.split("/")[::-1], [], 0
    for _ in range(MAX_STEPS):
        if not todo:
            return (None, "/".join(done)) if done else ("points at the whole tree", None)
        part = todo.pop()
        if part in ("", "."):
            continue
        if part == "..":
            if not done:
                return "leaves the site tree", None
            done.pop()
            continue
        if part.lower() == ".git":
            return "leads into .git", None
        target = links.get("/".join(done + [part]))
        if target is None:
            done.append(part)
            continue
        followed += 1
        if followed > MAX_LINKS:
            break
        if not target or "\0" in target:
            return "unreadable target", None
        if target.startswith("/"):
            return "absolute", None
        todo.extend(target.split("/")[::-1])
    return "a loop, or too long a chain of links", None


def parents(path):
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def endless(ends):
    """Of the links that stay inside ({path: where it ends}), those a walk of the tree would go round for ever."""
    under = {}
    for path in ends:
        for folder in parents(path):
            under.setdefault(folder, []).append(path)
    try:
        graphlib.TopologicalSorter({path: under.get(end, []) for path, end in ends.items()}).prepare()
    except graphlib.CycleError as error:
        return sorted(set(error.args[1]))
    return []


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, check=True).stdout


def commit_links(repo, sha):
    """({path: target} of the commit's symlinks, paths the tree lists twice or below a link)."""
    links, seen, twice = {}, set(), []
    for entry in git(repo, "ls-tree", "-r", "-z", "--full-tree", sha, "--").split(b"\0"):
        if not entry:
            continue
        meta, name = entry.split(b"\t", 1)
        mode, _, oid = meta.split()
        path = os.fsdecode(name)
        if path in seen:
            twice.append(path)
        seen.add(path)
        if mode == b"120000":
            links[path] = os.fsdecode(git(repo, "cat-file", "blob", oid.decode()))
    # only a hand-made tree has an entry below a link: what it is would depend on who reads the tree
    twice += sorted(path for path in seen if any(folder in links for folder in parents(path)))
    return links, twice


def folder_links(root):
    """{path: target} of every symlink below root. .git is not part of a site (a link that LEADS there is refused)."""
    def unreadable(error):
        raise error
    links = {}
    for d, dirs, files in os.walk(root, onerror=unreadable):
        dirs[:] = [n for n in dirs if n != ".git"]
        for name in dirs + files:
            full = os.path.join(d, name)
            if name != ".git" and os.path.islink(full):
                links[os.path.relpath(full, root)] = os.readlink(full)
    return links


def shown(text):
    return text if text.isprintable() else repr(text)   # a name with a newline must not write its own log line


def main(argv):
    if len(argv) != 2:
        print(__doc__)
        return 2
    if argv[0] == "--folder":
        links, twice = folder_links(argv[1]), []
    else:
        links, twice = commit_links(argv[0], argv[1])
    bad, ends = [f"{shown(p)} -> (listed twice, or below a link, in the commit)" for p in twice], {}
    for path in sorted(links):
        why, end = follow(links, path)
        if why:
            bad.append(f"{shown(path)} -> {shown(links[path])} ({why})")
        else:
            ends[path] = end
    bad += [f"{shown(p)} -> {shown(links[p])} (a walk of the tree would go round for ever)" for p in endless(ends)]
    for line in bad[:20]:
        print(line)
    return 3 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
