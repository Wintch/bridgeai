#!/usr/bin/env python3
"""Offline check of place-desktop-style's applied stamp (T5): a stamp written by an older version (no LOOK number) makes the --watch loop apply the
look once more (so the machine's name reaches the background); the current stamp does not; a new choice does. Run: python3 -I desktop_style_selftest.py"""
import importlib.machinery, importlib.util, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
home = tempfile.mkdtemp()
os.environ["HOME"] = home
loader = importlib.machinery.SourceFileLoader("pds", os.path.join(HERE, "place-desktop-style"))
spec = importlib.util.spec_from_loader("pds", loader)
pds = importlib.util.module_from_spec(spec)
loader.exec_module(pds)
pds.CHOICE, pds.APPLIED = os.path.join(home, "desktop"), os.path.join(home, "desktop.applied")
pds.MACHINE_INFO = os.path.join(home, "machine.json")
fails = 0


def check(name, ok, detail=""):
    global fails
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    fails += 0 if ok else 1


calls = []
pds.apply = lambda style: (calls.append(style), open(pds.APPLIED, "w").write(pds.stamp(style) + "\n"))
pds.load_widget = lambda: None
pds.time.sleep = lambda s: (_ for _ in ()).throw(SystemExit)   # one turn of the --watch loop


def one_turn():
    calls.clear()
    try:
        pds.main(["--watch"])
    except SystemExit:
        pass
    return list(calls)


open(pds.APPLIED, "w").write("moderno\n")                       # what versions before LOOK wrote
check("an old stamp (no LOOK) is applied once more", one_turn() == ["moderno"])
check("the stamp now carries LOOK", open(pds.APPLIED).read().strip() == f"moderno {pds.LOOK}")
check("the current stamp is not applied again", one_turn() == [])
open(pds.CHOICE, "w").write("clasico\n")
check("a new choice is applied", one_turn() == ["clasico"])
print("desktop_style_selftest: " + ("all ok" if not fails else f"{fails} FAILED"))
sys.exit(1 if fails else 0)
