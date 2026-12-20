#!/usr/bin/env python3
"""The `cold` field of a GPU job's log line (ops/telemetry.py's stage checks leave a cold start out): 1 when the command woke the GPU host
or the gate answered 202 for that host, else absent (never 0: a gate's 200 or a host without a gate does not mean the model is still loaded;
telemetry tells a warm job from the jobs before it). Run: python3 -I gateway_cold_selftest.py"""
import importlib.util, json, os, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        fails.append(name)


tmp = tempfile.mkdtemp(prefix="gw-cold-")
os.environ["GATEWAYS_CONFIG"] = os.path.join(tmp, "gateways.json")
os.environ["GATEWAY_LOG"] = os.path.join(tmp, "log.jsonl")
json.dump({"gates": {"gpu-x": {"url": "http://192.0.2.10:8700", "token": "t" * 24}}}, open(os.environ["GATEWAYS_CONFIG"], "w"))
spec = importlib.util.spec_from_file_location("gateway", os.path.join(HERE, "gateway.py"))
gw = importlib.util.module_from_spec(spec); spec.loader.exec_module(gw)


def last(**kw):
    gw.log(**kw)
    return json.loads(open(gw.LOG).read().splitlines()[-1])


check("a gated host, nothing known about a start: no cold field (not judged)", "cold" not in last(gateway="image", host="gpu-x", ok=True, seconds=3))
check("a host without a gate: no cold field (its ComfyUI worker still exits after its idle time)",
      "cold" not in last(gateway="image", host="pc", ok=True, seconds=11))
check("the server's own CPU: no cold field", "cold" not in last(gateway="transcode", host="local-cpu", ok=True, seconds=9))
check("a failed job without a host: no cold field", "cold" not in last(gateway="image", host=None, ok=False, error="no_host"))
check("a line that is not a GPU job: untouched", "cold" not in last(gateway="web", host="x", ok=True))
gw.GATE["woke"].add("http://192.0.2.10:8700")
check("the command woke the GPU host: cold 1", last(gateway="makevideo", host="gpu-x", ok=True, seconds=120).get("cold") == 1)
check("the wake's own line is not a job: untouched", "cold" not in last(gateway="gpu_wake", host="gpu-x", ok=True, seconds=20))
gw.GATE["woke"].clear()
gw.GATE["started"] = {"gpu-x"}
check("the gate answered 202 for this host: cold 1", last(gateway="image", host="gpu-x", ok=True, seconds=30).get("cold") == 1)
gw.GATE["started"] = set()
check("starts recorded and none for this host (the gate said 200): no cold field, never 0",
      "cold" not in last(gateway="image", host="gpu-x", ok=True, seconds=3))
check("a cold value the caller set is kept", last(gateway="image", host="gpu-x", ok=True, seconds=3, cold=1).get("cold") == 1)

print("\ngateway_cold_selftest: " + ("all ok" if not fails else f"{len(fails)} FAILED"))
sys.exit(1 if fails else 0)
