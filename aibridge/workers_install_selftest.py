#!/usr/bin/env python3
"""Offline test of workers/install.sh: it runs for real into a scratch HOME (fake docker, ssh, rsync, systemctl), then the installed programs
are run from what it copied and nothing else. Checks that a Spanish person gets Spanish from them, and that a language removed from the
repository does not stay installed. Run: python3 -I workers_install_selftest.py"""
import atexit, json, os, shutil, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="workers-install-")
atexit.register(shutil.rmtree, TMP, True)
HOME, BIN = os.path.join(TMP, "home"), os.path.join(TMP, "bin")
DEST = os.path.join(HOME, ".local", "lib", "aibridge-workers")
FAILS = []


def check(name, cond, info=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  [{info}]"))
    if not cond:
        FAILS.append(name)


os.makedirs(BIN)
os.makedirs(HOME)
for cmd in ("docker", "ssh", "rsync", "systemctl", "loginctl"):
    with open(os.path.join(BIN, cmd), "w") as f:
        f.write("#!/bin/sh\nexit 0\n")
    os.chmod(os.path.join(BIN, cmd), 0o755)


def install(*args):
    """The first run of a machine stops after writing the example config, past the step that copies the files."""
    env = {"PATH": BIN + os.pathsep + os.environ["PATH"], "HOME": HOME, "WORKERS_CONFIG": os.path.join(TMP, "workers.json")}
    if os.path.exists(env["WORKERS_CONFIG"]):
        os.unlink(env["WORKERS_CONFIG"])
    return subprocess.run(["bash", os.path.join(HERE, "workers", "install.sh"), *args], env=env, capture_output=True, text=True, timeout=120)


def removed_from_the_repository():
    """What an older install left: a language and a file the repository no longer has."""
    gone = os.path.join(DEST, "locales", "xx")
    os.makedirs(gone, exist_ok=True)
    with open(os.path.join(gone, "pack.json"), "w") as f:
        json.dump({"code": "xx", "name": "Gone", "plural": "one-other"}, f)
    os.makedirs(os.path.join(DEST, "locales", "es"), exist_ok=True)
    with open(os.path.join(DEST, "locales", "es", "zz_old.json"), "w") as f:
        json.dump({"notice|ready": "OLD"}, f)


def leftovers():
    return [p for p in ("locales/xx/pack.json", "locales/es/zz_old.json") if os.path.exists(os.path.join(DEST, p))]


PROBE = """
import importlib.util, sys
def load(name):
    spec = importlib.util.spec_from_file_location(name, sys.argv[1] + "/" + name + ".py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
for name, table, key, context in (("avisos", "TXT", "ready", "notice"), ("background", "TXT", None, None), ("trabajos", "TXT", "h_running", "ledger"),
                                  ("revista_job", None, None, None)):
    m = load(name)
    L = m.L
    root = L.root() if hasattr(L, "root") else "stand-in"
    spanish = L.trc(context, getattr(m, table)[key], "es") if key else ""
    print(name, root, "es" in (L.available() if hasattr(L, "available") else []), "xx" in (L.available() if hasattr(L, "available") else []),
          spanish != getattr(m, table)[key] if key else True)
"""

r = install()
check("install.sh runs on a fresh home", r.returncode == 0, (r.stdout + r.stderr)[-800:])
p = subprocess.run([sys.executable, "-I", "-B", "-c", PROBE, DEST], capture_output=True, text=True, env={"PATH": os.environ["PATH"], "HOME": HOME})
rows = [line.split() for line in p.stdout.splitlines()]
want = os.path.join(DEST, "locales")
check("the installed avisos, background, trabajos and revista_job read the packs installed with them, and speak Spanish",
      p.returncode == 0 and len(rows) == 4 and all(row[1:] == [want, "True", "False", "True"] for row in rows), (rows, p.stderr[-600:]))

removed_from_the_repository()
r = install("--dry-run")
check("a dry run names the old language files and leaves them", r.returncode == 0 and "rm -f " + os.path.join(DEST, "locales/xx/pack.json") in r.stdout
      and len(leftovers()) == 2, (r.stdout[-800:], leftovers()))
r = install()
check("an update removes the language and the file the repository no longer has, and keeps the rest",
      r.returncode == 0 and leftovers() == [] and not os.path.isdir(os.path.join(DEST, "locales", "xx"))
      and os.path.isfile(os.path.join(DEST, "locales", "es", "avisos.json")) and os.path.isfile(os.path.join(DEST, "aibridge_lang.py")),
      (r.returncode, leftovers(), r.stderr[-400:]))

print("workers_install_selftest: " + ("all ok" if not FAILS else "FAILED: " + ", ".join(FAILS)))
sys.exit(1 if FAILS else 0)
