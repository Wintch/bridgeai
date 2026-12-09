#!/usr/bin/env python3
"""Offline check of the "allow_training" key in gateways_sync.build(): only the boolean true reaches the bot's gateways.json (the router
then may use Token Harbor's ":free" models, whose provider can read, keep and train on chats); anything else leaves it out, so the safe
default holds. Run: python3 -I ops/gateways_sync_training_selftest.py"""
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


def built(value, present=True):
    master = {"hosts": {}, "stacks": {"s": ({"allow_training": value} if present else {})}}
    with contextlib.redirect_stdout(io.StringIO()):
        out = gs.build(master, "s")
    return out.get("allow_training", "absent")


check("true reaches the stack", built(True), True)
for bad in (False, "true", "yes", 1, 0, None, [], {}):
    check(f"{bad!r} is not written", built(bad), "absent")
check("no key: nothing written", built(None, present=False), "absent")
print()
if FAIL:
    print(f"{len(FAIL)} FAILED: {FAIL}")
    sys.exit(1)
print("gateways_sync_training_selftest: all ok")
