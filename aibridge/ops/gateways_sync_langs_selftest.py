#!/usr/bin/env python3
"""Offline check of the "langs" key in gateways_sync.build(): the installation's set of languages reaches every bot's
gateways.json, a stack's own set wins over the top-level one, and anything that is not a list of language tags is left
out with a note. Run: python3 -I ops/gateways_sync_langs_selftest.py"""
import contextlib, importlib.util, io, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("gs", os.path.join(HERE, "gateways_sync.py"))
gs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gs)
FAIL = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        FAIL.append(name)


def built(top=None, own=None):
    master = {"hosts": {}, "stacks": {"s": ({"langs": own} if own is not None else {})}}
    if top is not None:
        master["langs"] = top
    with contextlib.redirect_stdout(io.StringIO()) as said:
        out = gs.build(master, "s")
    return out.get("langs", "absent"), said.getvalue()


check("the installation's set reaches the stack, in order", built(top=["ru", "es"])[0] == ["ru", "es"])
check("a stack's own set wins", built(top=["ru"], own=["pt-BR", "en"])[0] == ["pt-BR", "en"])
check("no set: nothing written", built()[0] == "absent")
for bad in ("es,ru", [1], ["es; rm"], {"es": 1}):
    got, said = built(top=bad)
    check(f"{bad!r} is reported and left out", got == "absent" and '"langs"' in said, (got, said))
got, said = built(top=["en", "ca"])
check("a language with no pack is kept and reported", got == ["en", "ca"] and "no language pack for ca" in said, said)
print()
if FAIL:
    print(f"{len(FAIL)} FAILED: {FAIL}")
    sys.exit(1)
print("gateways_sync_langs_selftest: all ok")
