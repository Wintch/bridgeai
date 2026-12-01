#!/usr/bin/env python3
"""Offline check of the "reasoning_budget" key in gateways_sync.build(): a valid integer (64..4096, or 0 = none) reaches the bot's
gateways.json, anything else is dropped with a note. Run: python3 -I ops/gateways_sync_reasoning_selftest.py"""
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
    master = {"hosts": {}, "stacks": {"s": ({"reasoning_budget": value} if present else {})}}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = gs.build(master, "s")
    return out.get("reasoning_budget", "absent"), buf.getvalue()


check("a valid budget passes through", built(768), (768, ""))
check("the range ends pass", (built(64)[0], built(4096)[0]), (64, 4096))
check("0 (send no extra) is kept, not dropped as empty", built(0), (0, ""))
for bad in ("512", -5, 63, 4097, 99999, True, 1.5, None):
    got, note = built(bad)
    check(f"a bad value {bad!r} is dropped" + (" with a note" if bad is not None else ""), (got, bool(note) == (bad is not None)), ("absent", True))
check("no key: nothing written, no note", built(None, present=False), ("absent", ""))
print()
if FAIL:
    print(f"{len(FAIL)} FAILED: {FAIL}")
    sys.exit(1)
print("gateways_sync_reasoning_selftest: all ok")
