#!/usr/bin/env python3
"""Offline check of the confirmer entry in gateways_sync.py (SEC-POL-13): the master's top-level url plus the stack's own token and person
key become the stack's "confirmer"; a stack without its own entry, a short token, a missing url or a bad person key get none (the stack then
keeps the weak approval file), and the summary never prints the token. Run: python3 -I gateways_sync_confirmer_selftest.py"""
import contextlib, importlib.util, io, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("gs", os.path.join(HERE, "gateways_sync.py"))
gs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gs)
FAIL = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        FAIL.append(name)


T = "t" * 43
master = {"confirmer": {"url": "http://198.51.100.20:8790/"}, "hosts": {},
          "stacks": {"a": {"confirmer": {"token": T, "person": "owner"}},
                     "own-url": {"confirmer": {"token": T + "x", "person": "p1", "url": "https://confirm.example"}},
                     "none": {},
                     "short": {"confirmer": {"token": "abc", "person": "owner"}},
                     "badperson": {"confirmer": {"token": T, "person": "a b"}},
                     "notdict": {"confirmer": "yes"},
                     "guest:g": {"confirmer": {"token": T + "g", "person": "owner"}}}}
out, notes = {}, {}
for n in master["stacks"]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out[n] = gs.build(master, n).get("confirmer")
    notes[n] = buf.getvalue()
check("the master's url + the stack's token and person", out["a"], {"url": "http://198.51.100.20:8790", "token": T, "person": "owner"})
check("a stack's own url wins", out["own-url"], {"url": "https://confirm.example", "token": T + "x", "person": "p1"})
check("no entry for the stack: no confirmer, no note", (out["none"], notes["none"]), (None, ""))
check("a short token: none, with a note", (out["short"], "ignored" in notes["short"]), (None, True))
check("a bad person key: none", out["badperson"], None)
check("not an object: none, with a note", (out["notdict"], "ignored" in notes["notdict"]), (None, True))
nomaster = dict(master, confirmer=None)
with contextlib.redirect_stdout(io.StringIO()):
    got = gs.build(nomaster, "a").get("confirmer")
check("no url anywhere: none", got, None)
s = gs.summary(gs.build(master, "a"))
check("the summary says who confirms and never prints the token", (s.get("confirmer"), T in str(s)), ("confirmer as owner", False))
check("a guest gets it too (its pinhole is the operator's)", out["guest:g"]["person"], "owner")
print("gateways_sync_confirmer_selftest: " + ("all ok" if not FAIL else f"{len(FAIL)} failed"))
sys.exit(1 if FAIL else 0)
