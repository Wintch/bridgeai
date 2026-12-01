#!/usr/bin/env python3
"""Offline check of the "degraded_guard" / "degraded_high_impact" keys in gateways_sync.build() (degraded mode, layer B): "on" or "strict"
reach the bot's gateways.json, the high-impact list keeps only well-formed entries, anything else is dropped with a note.
Run: python3 -I ops/gateways_sync_degraded_selftest.py"""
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


def built(entry):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = gs.build({"hosts": {}, "stacks": {"s": entry}}, "s")
    return out.get("degraded_guard", "absent"), out.get("degraded_high_impact", "absent"), bool(buf.getvalue())


check("no key: nothing written, no note", built({}), ("absent", "absent", False))
check("\"on\" passes", built({"degraded_guard": "on"}), ("on", "absent", False))
check("\"strict\" with a list (tecnico)", built({"degraded_guard": "strict", "degraded_high_impact": ["mcp:*", "cmd:gateway maquina", "zabbix_query"]}),
      ("strict", ["mcp:*", "cmd:gateway maquina", "zabbix_query"], False))
check("a bad list entry is dropped with a note", built({"degraded_guard": "strict", "degraded_high_impact": ["mcp:hostcare", "x; rm -rf /", 5]}),
      ("strict", ["mcp:hostcare"], True))
check("the list without the guard is not written", built({"degraded_high_impact": ["mcp:*"]}), ("absent", "absent", False))
for bad in ("yes", True, 1, "STRICT"):
    check(f"a bad value {bad!r} is dropped with a note", built({"degraded_guard": bad}), ("absent", "absent", True))
print()
if FAIL:
    print(f"{len(FAIL)} FAILED: {FAIL}")
    sys.exit(1)
print("gateways_sync_degraded_selftest: all ok")
