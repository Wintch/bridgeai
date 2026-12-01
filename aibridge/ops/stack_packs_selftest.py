#!/usr/bin/env python3
"""ops/stack_packs.py against a fake ~/aibridge and a fake docker. No network: python3 ops/stack_packs_selftest.py"""
import json, os, shutil, subprocess, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
here = os.path.dirname(os.path.abspath(__file__))
repo = os.path.join(here, "..")
NPACKS = len([p for p in json.load(open(os.path.join(repo, "skill_packs.json")))["packs"].values() if not p.get("gateway_config")])   # not a literal: a new pack must not
                                                                                 # break this test; a config-gated pack does not exist on these test stacks
root = tempfile.mkdtemp()
os.makedirs(os.path.join(root, "ops", "wake"))
json.dump({"stacks": [{"name": "hernik"}, {"name": "herand"}, {"name": "hertin"}]}, open(os.path.join(root, "ops", "wake", "stacks.json"), "w"))
for d in ("user1-workdir", "stacks/herand/workdir", "stacks/hertin/workdir"):
    os.makedirs(os.path.join(root, d))
shutil.copy(os.path.join(repo, "skill_packs.py"), root); shutil.copy(os.path.join(repo, "skill_packs.json"), root)
bindir = os.path.join(root, "bin"); os.makedirs(bindir)
log = os.path.join(root, "docker.log")
open(os.path.join(bindir, "docker"), "w").write(f"""#!/bin/sh
echo "$@" >> {log}
if [ "$1" = inspect ]; then [ "$4" = stack-herand-hermes ] && echo true || echo false; exit 0; fi
if [ "$1" = exec ]; then echo "paquetes: wrote 65 skill(s) disabled"; exit 0; fi
exit 1
""")
os.chmod(os.path.join(bindir, "docker"), 0o755)
env = dict(os.environ, AIBRIDGE_ROOT=root, PATH=bindir + os.pathsep + os.environ["PATH"])

fails = []
def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok: fails.append(name)
def run(*a):
    r = subprocess.run([sys.executable, os.path.join(here, "stack_packs.py"), *a], capture_output=True, text=True, env=env)
    return r.returncode, r.stdout + r.stderr
REN = json.load(open(os.path.join(repo, "skill_packs.json")))["renamed"]
def state(path):
    """The packs written, by their English id; the older id written next to each (for a stack still on an older image) is checked apart."""
    raw = json.load(open(os.path.join(root, path, ".paquetes.json")))["packs"]
    return sorted({REN.get(n, n) for n in raw})
def raw_state(path): return json.load(open(os.path.join(root, path, ".paquetes.json")))["packs"]
dlog = lambda: open(log).read() if os.path.exists(log) else ""

code, out = run("list")
check("list: three people, nobody chose yet, so all are marked as everything on", code == 0 and out.count("no choice made") == 3 and "hernik" in out)
code, out = run("set", "herand", "jobs", "office")
check("set on a RUNNING stack: writes the file in its workdir, then runs `paquetes apply` inside",
      code == 0 and state("stacks/herand/workdir") == ["jobs", "office"] and "exec stack-herand-hermes paquetes apply" in dlog() and "next conversation" in out)
check("the older id of each pack is written next to it (an older image knows only that one)", raw_state("stacks/herand/workdir") == ["empleo", "jobs", "office", "oficina"])
code, out = run("set", "herand", "empleo", "oficina")
check("older (Spanish) pack ids typed are read as the English ones", code == 0 and state("stacks/herand/workdir") == ["jobs", "office"] and "jobs, office" in out)
code, out = run("on", "hertin", "creativo")
check("on for someone who has not chosen: every pack was already on, says so and to use `set`; stopped stack, nothing executed inside",
      code == 0 and len(state("stacks/hertin/workdir")) == NPACKS and "already on" in out and "use `set hertin" in out and "exec stack-hertin-hermes" not in dlog() and "next boot" in out)
code, out = run("set", "hertin", "creativo")
check("set on a STOPPED stack: exactly that pack, says it applies at the next boot", code == 0 and state("stacks/hertin/workdir") == ["creative"] and "next boot" in out)
code, out = run("off", "herand", "office")
check("off removes only that pack (and its older id)", code == 0 and state("stacks/herand/workdir") == ["jobs"] and "oficina" not in raw_state("stacks/herand/workdir"))
code, out = run("set", "hernik", "--none")
check("set --none: only the base, written in hernik's own workdir (user1-workdir)", code == 0 and state("user1-workdir") == [] and "only the base" in out)
code, out = run("all", "hertin")
check("all: every pack written explicitly", code == 0 and len(state("stacks/hertin/workdir")) == NPACKS)
code, out = run("list")
check("list after: nobody is 'no choice made' any more", code == 0 and "no choice made" not in out)
code, out = run("on", "herand", "nope")
check("unknown pack refused, file unchanged", code == 2 and "unknown pack: nope" in out and state("stacks/herand/workdir") == ["jobs"])
code, out = run("on", "ghost", "empleo")
check("unknown person refused with the list of stacks", code == 2 and "hernik" in out and "herand" in out)
code, out = run("on", "../../etc", "empleo")
check("a path-like person name is refused", code == 2)
code, out = run("on", "herand")
check("on without a pack names the packs", code == 2 and "which packs" in out)
code, out = run("show", "herand")
check("show prints that person's packs", code == 0 and "✅ jobs" in out and "⬜ editing" in out)
shutil.rmtree(root)
print("\n".join(fails) or "stack_packs_selftest: all ok")
sys.exit(1 if fails else 0)
