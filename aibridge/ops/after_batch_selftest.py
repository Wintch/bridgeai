#!/usr/bin/env python3
"""Offline test of ops/after_batch.py's door check: the installed program and the live page's design mark, both compared with the repo.

Run from anywhere:  python3 -I ops/after_batch_selftest.py
"""
import hashlib, importlib.util, os, sys, types

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("after_batch", os.path.join(HERE, "after_batch.py"))
ab = importlib.util.module_from_spec(spec); spec.loader.exec_module(ab)
fails = []


def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


class P:
    def __init__(self):
        self.rows = []

    def add(self, name, ok, detail=""):
        self.rows.append((name, bool(ok)))


src = open(ab.DOOR_PY, "rb").read()
mark = ab.re.search(rb"DESIGN_MARK = '(<meta [^']+>)'", src).group(1).decode()
same = lambda cmd, **k: types.SimpleNamespace(stdout=hashlib.sha256(src).hexdigest() + "  /usr/local/sbin/bridgeai-door\n")
old = lambda cmd, **k: types.SimpleNamespace(stdout="0" * 64 + "  /usr/local/sbin/bridgeai-door\n")
gone = lambda cmd, **k: types.SimpleNamespace(stdout="")
conf = {"DOOR_SSH": "door@example.invalid", "DOOR_URL": "https://door.example.invalid"}
for name, run, page, want in [
        ("published and live: both ok", same, "<head>" + mark + "</head>", [("door.code", True), ("door.mark", True)]),
        ("an older program installed", old, "<head>" + mark + "</head>", [("door.code", False), ("door.mark", True)]),
        ("program unreadable", gone, "<head>" + mark + "</head>", [("door.code", False), ("door.mark", True)]),
        ("the live page has an older mark", same, '<meta name="design-guide" content="guia-sitios@0000000">', [("door.code", True), ("door.mark", False)]),
        ("the live page has no mark", same, "<html></html>", [("door.code", True), ("door.mark", False)])]:
    p = P()
    ab.check_door(conf, p, run=run, fetch=lambda url, page=page: page)
    check(name, p.rows, want)
seen = []
p = P()
ab.check_door(conf, p, run=same, fetch=lambda url: seen.append(url) or mark)
check("the live page is asked with a fresh query (no cache)", "nc=" in seen[0] and seen[0].startswith(conf["DOOR_URL"] + "/_door/login"), True)
p = P()
ab.check_door({}, p)
check("no door configured: no check", p.rows, [])
lines = ab.prompt_budget_lines()
check("the prompt budget summary is printed (ops/prompt_budget.py): its last line has the SOUL margin and the tightest model",
      lines[-1].startswith("prompt budget: worst-case SOUL") and "margin" in lines[-1] and "tightest model" in lines[-1], True)
if fails:
    print("after_batch_selftest: FAIL\n  " + "\n  ".join(fails))
    sys.exit(1)
print("after_batch_selftest: all ok")
