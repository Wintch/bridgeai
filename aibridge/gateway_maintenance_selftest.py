#!/usr/bin/env python3
"""B29: what the gateway says while the operator's maintenance is on the GPU host (the gate answers 409 {"why": "maintenance", "until"}).
Run: python3 -I gateway_maintenance_selftest.py"""
import importlib.util, os, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        fails.append(name)


os.environ.setdefault("AIBRIDGE_GATEWAYS", os.path.join(tempfile.mkdtemp(prefix="gw-maint-"), "none.json"))
spec = importlib.util.spec_from_file_location("gateway", os.path.join(HERE, "gateway.py"))
gw = importlib.util.module_from_spec(spec); spec.loader.exec_module(gw)

end = int(time.time()) + 1800
hhmm = time.strftime("%H:%M", time.localtime(end))
gw.GATE["refused"] = ["vram", "maintenance"]; gw.GATE["maint_until"] = end
why, say = gw.gate_refused()
check("maintenance is the strongest refusal and says until when", why == "maintenance" and f"until {hhmm}" in say and "{" not in say, say)
gw.GATE["maint_until"] = None
check("with no end time it says nothing about a time", "until" not in gw.gate_refused()[1].split(";")[0], gw.gate_refused()[1])
gw.GATE["refused"] = ["busy"]; gw.GATE.pop("maint_until", None)
check("other refusals are unchanged", gw.gate_refused() == ("busy", gw.GATE_SAYS["busy"]))
check("a bad end time is ignored, never raises", gw.maint_until("x") == "" and gw.maint_until(None) == "")
gw.GATE["refused"] = ["maintenance"]; gw.GATE["maint_until"] = end; gw.GATE["maint_owner"] = "power"
check("the power budget's maintenance says waiting for power, not the operator", gw.gate_refused() == ("maintenance", gw.GATE_SAYS_POWER))
gw.gate_finish()
check("the end time and owner do not leak into the next command", "maint_until" not in gw.GATE and "maint_owner" not in gw.GATE and gw.GATE["refused"] == [])
print("\n".join(fails) or "gateway_maintenance_selftest: all ok")
sys.exit(1 if fails else 0)
