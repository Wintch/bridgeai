#!/usr/bin/env python3
"""Offline test of export_public.py on a synthetic repository: what leaves the public copy, its own history, the installer pin.
Run: python3 -I ops/export_public_selftest.py"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "export_public.py")
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + (f"  [{str(detail)[-800:]}]" if detail and not ok else ""))
    if not ok:
        fails.append(name)


def main():
    with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as side:
        env = dict(os.environ, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
        for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
            env.pop(k, None)

        def git(*a):
            return subprocess.run(["git", "-C", d, *a], check=True, capture_output=True, text=True, env=env).stdout.strip()

        def write(path, text):
            os.makedirs(os.path.dirname(os.path.join(d, path)), exist_ok=True)
            with open(os.path.join(d, path), "w") as f:
                f.write(text)

        def commit(msg):
            git("add", "-A")
            git("commit", "-q", "-m", msg)

        names = os.path.join(side, "names.txt")

        def set_names(text):
            with open(names, "w") as f:
                f.write(text)

        set_names("# who and where\nzaphod => member1\nre:(?<![a-z])oldbox(?=[0-9]) => hv\n")
        env["BRIDGEAI_PUBLIC_NAMES"] = names

        def export(*extra, scan="true"):
            return subprocess.run([sys.executable, "-I", TOOL, "--scan", scan, *extra], cwd=d, env=env, capture_output=True, text=True)

        def files(rev):
            return git("ls-tree", "-r", "--name-only", rev).split("\n")

        git("init", "-q", "-b", "main")
        git("config", "user.name", "t")
        git("config", "user.email", "t@users.noreply.example.test")
        write("aibridge/ops/publish/public_exclude.txt", "# c\naibridge/pack\naibridge/CHANGELOG.md\naibridge/ops/publish/public_exclude.txt\n")
        write("aibridge/pack/guide.md", "secret guide\n")
        write("aibridge/CHANGELOG.md", "deploy diary\n")
        write("aibridge/app.py", "print(1)\n")
        write("aibridge/Dockerfile.hermes-agent", "FROM x\nCOPY app.py /a\n# private-pack-begin\nCOPY pack/ /p/\n# private-pack-end\nRUN true\n")
        for f in ("install.sh", "hostcare_mcp.py", "audit_root.py"):
            write("aibridge/ops/hostcare/" + f, f + " 1\n")
        write("aibridge/sysadmin.py", 'INSTALL_COMMIT = "' + "0" * 40 + '"\n')
        write("aibridge/README.md", "| doc | where |\n|---|---|\n| diary | [`CHANGELOG.md`](CHANGELOG.md) |\n"
                                    "| both | [`app`](app.py), [`g`](pack/guide.md) |\n- [guide](pack/guide.md): the guide\n"
                                    "Read [the diary](CHANGELOG.md#x) and [the app](app.py).\n[web](https://example.test/pack/guide.md)\n")
        commit("first, with things that stay private")

        r = export()
        check("first export works", r.returncode == 0, r.stdout + r.stderr)
        head = git("rev-parse", "public")
        doc = git("show", "public:aibridge/README.md")
        check("a row or list item that only pointed to something left out goes whole", "diary |" not in doc and "- [guide]" not in doc and "|---|---|" in doc, doc)
        check("a row with another link keeps it and loses the dead one", "| both | [`app`](app.py) |" in doc, doc)
        check("prose keeps the words without the link; live and outside links stay",
              "Read the diary and [the app](app.py)." in doc and "[web](https://example.test/pack/guide.md)" in doc, doc)
        check("the development copy keeps its links", "](CHANGELOG.md)" in git("show", "main:aibridge/README.md"))
        check("the excluded paths are not in the public tree", not any("pack/" in f or "CHANGELOG" in f for f in files("public")), files("public"))
        check("the list of left-out paths leaves itself out of the public tree", "aibridge/ops/publish/public_exclude.txt" not in files("public"), files("public"))
        own = "aibridge/ops/publish/public_exclude.txt"
        real = os.path.join(HERE, "publish", "public_exclude.txt")
        if os.path.exists(real):          # the public copy does not have the list: nothing to check there
            with open(real) as f:
                check("the real list names itself, so the public copy does not show which notes stay out", own in [x.strip() for x in f], own)
        check("no commit of the public branch ever held them", git("log", "--format=%h", "public", "--", "aibridge/pack", "aibridge/CHANGELOG.md") == "")
        check("the public history does not hang from the development one",
              len(git("rev-list", "public").split()) == 2 and git("rev-list", "--max-parents=0", "public") != git("rev-list", "--max-parents=0", "main"))
        docker = git("show", "public:aibridge/Dockerfile.hermes-agent")
        check("the marked Dockerfile block is left out, the rest stays", "pack" not in docker and "COPY app.py" in docker and "RUN true" in docker, docker)
        pinned = git("show", "public:aibridge/sysadmin.py").split('"')[1]
        check("the installer is pinned to a commit of the public branch", pinned == git("rev-parse", "public~1"), pinned)

        r = export()
        check("the same source again publishes nothing", r.returncode == 0 and git("rev-parse", "public") == head and "nothing new" in r.stdout, r.stdout + r.stderr)

        write("aibridge/sysadmin.py", f'INSTALL_COMMIT = "{pinned}"\n')
        write("aibridge/app.py", "print(2)\n")
        commit("the development repo takes the public pin")
        r = export()
        check("a later export is one commit on top (a fast-forward), with the pin kept",
              r.returncode == 0 and git("rev-parse", "public~1") == head and pinned in git("show", "public:aibridge/sysadmin.py"), r.stdout + r.stderr)

        write("aibridge/ops/hostcare/install.sh", "install.sh 2\n")
        commit("installer changed")
        head = git("rev-parse", "public")
        r = export()
        new_pin = git("show", "public:aibridge/sysadmin.py").split('"')[1]
        check("a changed installer is pinned again, to a commit that holds it",
              r.returncode == 0 and new_pin != pinned and git("show", new_pin + ":aibridge/ops/hostcare/install.sh") == "install.sh 2"
              and git("merge-base", "--is-ancestor", head, "public") == "", r.stdout + r.stderr)

        head = git("rev-parse", "public")
        write("aibridge/app.py", "print(3)\n")
        commit("more")
        r = export(scan="false")
        check("a failed scan leaves the public branch where it was", r.returncode == 1 and git("rev-parse", "public") == head, r.stdout + r.stderr)

        write("aibridge/Dockerfile.hermes-agent", "FROM x\nCOPY pack/ /p/\n")
        commit("unmarked copy")
        r = export()
        check("an unmarked COPY of a private path is refused", r.returncode == 1 and "pack/" in r.stderr and git("rev-parse", "public") == head, r.stderr)

        write("aibridge/Dockerfile.hermes-agent", "FROM x\n# private-pack-begin\nRUN true\n")
        commit("open block")
        r = export()
        check("a block that is not closed is refused", r.returncode == 1 and "not closed" in r.stderr, r.stderr)

        write("aibridge/Dockerfile.hermes-agent", "FROM x\nRUN a \\\n  # private-pack-begin\n  COPY pack/ /p/\n  # private-pack-end\n")
        commit("indented markers")
        r = export()
        check("indented markers leave their block out too", r.returncode == 0 and "pack" not in git("show", "public:aibridge/Dockerfile.hermes-agent"), r.stdout + r.stderr)

        good = "keep one\n<!-- private-begin -->\nthe private flow\n[x](../pack/guide.md)\n<!-- private-end -->\nkeep two\n"
        write("aibridge/ops/NOTES.md", good)
        commit("a Markdown block")
        r = export()
        out = git("show", "public:aibridge/ops/NOTES.md") if r.returncode == 0 else ""
        check("the lines between the Markdown markers are left out, markers too, the rest stays",
              out == "keep one\nkeep two" and "private" not in out, out + r.stderr)
        check("the development copy keeps its Markdown block", git("show", "main:aibridge/ops/NOTES.md") == good.rstrip("\n"))
        for text, word, what in (("keep\n<!-- private-begin -->\nsecret\n", "not closed", "a Markdown block that is not closed"),
                                 ("keep\n<!-- private-end -->\n", "without a begin", "a Markdown end marker without a begin"),
                                 ("<!-- private-begin -->\n<!-- private-begin -->\nx\n<!-- private-end -->\n", "opens inside", "a Markdown block that opens inside another")):
            head = git("rev-parse", "public")
            write("aibridge/ops/NOTES.md", text)
            commit("bad block")
            r = export()
            check(what + " is refused", r.returncode == 1 and word in r.stderr and git("rev-parse", "public") == head, r.stderr)
        write("aibridge/ops/NOTES.md", "prose that names the marker `<!-- private-begin -->` inline stays whole\n")
        commit("an inline mention")
        r = export()
        check("a marker inside a line of prose is not a marker",
              r.returncode == 1 or "inline stays whole" in git("show", "public:aibridge/ops/NOTES.md"), r.stderr)

        head = git("rev-parse", "public")
        write("aibridge/ops/publish/public_exclude.txt", "aibridge/pack\naibridge/CHANGELOG.md\naibridge/renamed\n")
        commit("an entry that matches nothing")
        r = export()
        check("an entry of the list that matches nothing is refused", r.returncode == 1 and "aibridge/renamed" in r.stderr and git("rev-parse", "public") == head, r.stderr)
        write("aibridge/ops/publish/public_exclude.txt", "aibridge/pack\naibridge/CHANGELOG.md\n")
        commit("entry removed")
        git("branch", "bad", "main")
        r = export("--branch", "bad")
        check("a public branch that sits on the development history is refused", r.returncode == 1 and "shares history" in r.stderr, r.stderr)

        write("aibridge/stacks/zaphod.yml", "name: zaphod # ZAPHOD_HOST, Zaphod's, on oldbox4 and OLDBOX5\n")
        commit("a person and a host")
        r = export()
        out = git("show", "public:aibridge/stacks/member1.yml") if r.returncode == 0 else ""
        check("names are replaced in contents and file names, keeping their case",
              out == "name: member1 # MEMBER1_HOST, Member1's, on hv4 and HV5" and "aibridge/stacks/zaphod.yml" not in files("public"), out + r.stderr)
        check("the development copy keeps its names", "zaphod" in git("show", "main:aibridge/stacks/zaphod.yml"))

        head = git("rev-parse", "public")
        write("aibridge/stacks/zaphod.yml", "zaPHod\n")
        commit("a case nothing replaces")
        r = export()
        check("a name that would stay is refused", r.returncode == 1 and "still in" in r.stderr and git("rev-parse", "public") == head, r.stderr)
        write("aibridge/stacks/zaphod.yml", "ok\n")
        with open(os.path.join(d, "aibridge/logo.bin"), "wb") as f:
            f.write(b"\0\1zaphod")
        commit("a binary file with the name")
        r = export()
        check("a binary file that holds a name is refused", r.returncode == 1 and "logo.bin" in r.stderr, r.stderr)
        os.remove(os.path.join(d, "aibridge/logo.bin"))
        commit("binary gone")
        r = export("--message", "for zaphod")
        check("a commit message with a name is refused", r.returncode == 1 and "message" in r.stderr, r.stderr)
        for text, word in (("", "names nothing"), ("zaphod\n", "old => new")):
            set_names(text)
            r = export()
            check(f"a list of names that is {'empty' if not text else 'malformed'} is refused", r.returncode == 1 and word in r.stderr, r.stderr)
        os.remove(names)
        r = export()
        check("without the list of names nothing is exported", r.returncode == 1 and "missing" in r.stderr and git("rev-parse", "public") == head, r.stderr)
        set_names("zaphod => member1\n")

        git("config", "user.email", "someone@example.test")
        r = export()
        check("an author address that is not no-reply is refused", r.returncode == 1 and "no-reply" in r.stderr, r.stderr)

    print(f"\n{len(fails)} failed" if fails else "\nall passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
