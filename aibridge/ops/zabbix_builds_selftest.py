#!/usr/bin/env python3
"""Offline: build age in Zabbix (ops/after_batch.py -> template "bridgeai builds"). The per-unit numbers judge_builds hands out, the trapper
packet (a fake Zabbix trapper on 127.0.0.1 reads it), off when not configured, one owner per alert (Zabbix takes build-age only when it took
the values; behind stays a Warning nothing delivers, so after_batch keeps it), the handover close on the ops bot side, the template's keys,
severities and macros against the code, and provision.py builds-host's dry run (no API call).
Run: python3 -I ops/zabbix_builds_selftest.py"""
import importlib.util, json, os, re, socket, struct, subprocess, sys, tempfile, threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
spec = importlib.util.spec_from_file_location("after_batch", os.path.join(HERE, "after_batch.py"))
ab = importlib.util.module_from_spec(spec); spec.loader.exec_module(ab)
YAML = open(os.path.join(HERE, "zabbix", "template_bridgeai_builds.yaml")).read()
fails = []


def check(name, got, want=True):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        fails.append(name)


NOW, H, D = 1_800_000_000, 3600, 86400
ROWS = [{"kind": "stack", "n": "fresh", "img": "aaaaaaaaaaaa", "latest": "aaaaaaaaaaaa", "rev": "new1234", "built": NOW - 2 * D},
        {"kind": "stack", "n": "late", "img": "bbbbbbbbbbbb", "latest": "aaaaaaaaaaaa", "rev": "mid4321", "built": NOW - 3 * D, "running": False},
        {"kind": "stack", "n": "old", "img": "cccccccccccc", "latest": "aaaaaaaaaaaa", "rev": "old5678", "built": NOW - 10 * D},
        {"kind": "stack", "n": "pinned", "img": "dddddddddddd", "latest": "aaaaaaaaaaaa", "rev": "can0001", "built": NOW - D, "canary": True},
        {"kind": "place", "n": "desk", "img": "eeeeeeeeeeee", "current": False, "built": NOW - 2 * D, "tag_built": NOW - 10 * H},
        {"kind": "place", "n": "nodate", "img": "ffffffffffff", "current": None, "built": None}]
ct = {"old5678": NOW - 10 * D, "new1234": NOW - 2 * D, "mid4321": NOW - 3 * D}.get
units = []
checks, alerts = ab.judge_builds(ROWS, NOW, deployed="new1234", deployed_at=NOW - 8 * H, commit_time=ct, units=units)
u = {x["unit"]: x for x in units}
check("judge_builds: one unit per row, places as place-<name>, the same return as before", (sorted(u), len(checks)),
      (["fresh", "late", "old", "pinned", "place-desk", "place-nodate"], 6))
check("unit numbers: age in days, behind 0/1, hours behind, the build text",
      [(n, u[n]["age_days"], u[n]["behind"], u[n]["behind_h"], u[n]["id"]) for n in ("fresh", "late", "old", "pinned", "place-desk", "place-nodate")],
      [("fresh", 2.0, 0, 0.0, "build-new1234"), ("late", 3.0, 1, 8.0, "build-mid4321"), ("old", 10.0, 1, 8.0, "build-old5678"),
       ("pinned", 1.0, 0, 0.0, "build-can0001"), ("place-desk", 2.0, 1, 10.0, "image eeeeeeeeeeee"), ("place-nodate", None, 0, 0.0, "image ffffffffffff")])
check("without units the call is as before (no list needed)", ab.judge_builds(ROWS, NOW, "new1234", NOW - 8 * H, ct) == (checks, alerts), True)

items = ab.build_zbx_items("bridgeai-builds", units)
check("push: the discovery first, every unit with its kind", (items[0][1], json.loads(items[0][2])[4]), ("bridgeai.build.discovery", {"{#UNIT}": "place-desk", "{#KIND}": "place"}))
check("push: an unknown age is left out, never sent as 0", [k for _, k, _ in items if "place-nodate" in k],
      ["bridgeai.build.id[place-nodate]", "bridgeai.build.behind[place-nodate]", "bridgeai.build.behind_h[place-nodate]"])
check("push: 4 values per unit with an age, all on the one host", (len(items), {h for h, _, _ in items}), (1 + 5 * 4 + 3, {"bridgeai-builds"}))
proto = set(re.findall(r"key: '(bridgeai\.build\.[a-z_]+)\[\{#UNIT\}\]'", YAML))
check("every key sent is a prototype of the template (or its discovery)", {re.sub(r"\[.*", "", k) for _, k, _ in items} - proto, {"bridgeai.build.discovery"})


# ---- the trapper packet, through a fake Zabbix trapper on 127.0.0.1
got = []
srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(2)


def trapper():
    for _ in range(2):
        c, _ = srv.accept()
        head = b""
        while len(head) < 13:
            head += c.recv(13 - len(head))
        n = struct.unpack("<Q", head[5:13])[0]
        body = b""
        while len(body) < n:
            body += c.recv(n - len(body))
        d = json.loads(body)
        got.append((head[:5], d))
        bad = 1 if len(got) == 2 else 0       # the second push: Zabbix refuses one value (an item not discovered yet)
        ans = json.dumps({"response": "success", "info": f"processed: {len(d['data']) - bad}; failed: {bad}; total: {len(d['data'])}; seconds spent: 0.0001"}).encode()
        c.sendall(b"ZBXD\x01" + struct.pack("<Q", len(ans)) + ans); c.close()


threading.Thread(target=trapper, daemon=True).start()
conf = {"BUILDS_ZBX_HOST": "bridgeai-builds", "ZBX_SERVER": "127.0.0.1", "BUILDS_ZBX_PORT": str(srv.getsockname()[1])}
r1 = ab.send_build_zabbix(conf, units)
check("Zabbix took every value: (True, count)", r1, (True, f"{len(items)} values"))
check("the packet: ZBXD header, 'sender data', every value as text on the configured host",
      (got[0][0], got[0][1]["request"], len(got[0][1]["data"]), got[0][1]["data"][2]),
      (b"ZBXD\x01", "sender data", len(items), {"host": "bridgeai-builds", "key": "bridgeai.build.behind[fresh]", "value": "0"}))
r2 = ab.send_build_zabbix(conf, units)
check("Zabbix refused a value: (False, why)", (r2[0], "refused" in r2[1]), (False, True))
check("not configured (no host, or no server), or nothing checked: off, nothing sent",
      (ab.send_build_zabbix({"ZBX_SERVER": "127.0.0.1"}, units), ab.send_build_zabbix({"BUILDS_ZBX_HOST": "h"}, units),
       ab.send_build_zabbix(conf, []), len(got)), (None, None, None, 2))
check("BUILDS_ZBX_SERVER wins over ZBX_SERVER; a Zabbix that is down is (False, why), never an exception",
      ab.send_build_zabbix({**conf, "BUILDS_ZBX_SERVER": "127.0.0.1", "BUILDS_ZBX_PORT": "1"}, units)[0], False)
seen = []
ab.send_build_zabbix({**conf, "BUILDS_ZBX_SERVER": "zbx.example"}, units, push=lambda it, zc: seen.append(zc["ZBX_SERVER"]) or (True, "x"))
check("the server: BUILDS_ZBX_SERVER first", seen, ["zbx.example"])

# ---- one owner per alert, no double
keys = sorted(k for k, _, _ in alerts)
check("the alerts judge_builds makes here", keys, ["build-age:stacks", "build-behind:late", "build-behind:old", "build-behind:place-desk"])
mine, handed = ab.zabbix_owned(alerts, r1)
check("Zabbix took the values: build-age leaves notify (Zabbix's High per unit sends it), behind stays", (sorted(k for k, _, _ in mine), handed),
      (["build-behind:late", "build-behind:old", "build-behind:place-desk"], ("build-age",)))
check("Zabbix refused, or is not configured: after_batch sends everything (the fallback)",
      (ab.zabbix_owned(alerts, r2), ab.zabbix_owned(alerts, None)), ((alerts, ()), (alerts, ())))
sev = dict((n, (p, t)) for n, p, t in re.findall(r"name: '([^']+)'\n\s+priority: (\w+)\n(?:.*\n)*?\s+- tag: tier\n\s+value: (\w+)", YAML))
age_t = next(v for n, v in sev.items() if "older than" in n)
behind_t = next(v for n, v in sev.items() if "behind" in n)
check("Zabbix's age trigger is High (sent at once by notify-critical): the owner of build-age", age_t, ("HIGH", "critical"))
check("Zabbix's behind trigger is Warning, tier info: no action delivers it, so build-behind has one route (after_batch)", behind_t, ("WARNING", "info"))
check("every unit-level trigger carries service:build and no unit tag (unit lives on the host)",
      (YAML.count("value: build\n"), re.search(r"- tag: unit\b", YAML)), (2, None))
check("Zabbix's thresholds are the code's (macros {$BUILD.*} = BEHIND_H, BUILD_MAX_AGE_D)",
      (re.search(r"\{\$BUILD\.BEHIND\.H\}'\n\s+value: '(\d+)'", YAML).group(1), re.search(r"\{\$BUILD\.MAX\.AGE\.D\}'\n\s+value: '(\d+)'", YAML).group(1)),
      (str(ab.BEHIND_H), str(ab.BUILD_MAX_AGE_D)))
check("a unit left out of a pass (its host asleep) stays enabled: a disabled item refuses the next push and the age alert would flap to after_batch",
      "enabled_lifetime_type: DISABLE_NEVER" in YAML, True)
ovsrc = open(os.path.join(ROOT, "gpu-host", "overview", "overview.py")).read()
check("the overview page's red uses the same 7 days", "BUILD_OLD_S = 7 * 86400" in ovsrc and ab.BUILD_MAX_AGE_D == 7, True)
uu = re.findall(r"uuid: ([0-9a-f]{32})", "".join(open(os.path.join(HERE, "zabbix", f)).read() for f in os.listdir(os.path.join(HERE, "zabbix")) if f.endswith(".yaml")))
check("template uuids are unique across all the templates (the shared template group aside)",
      [x for x in set(uu) if uu.count(x) > 1 and x != "86b82a593b7e4456bbefc01de8fb67e3"], [])

# the ops bot side: an open build-age alert is closed with words that say Zabbix follows it, not a plain "Resolved"
nd = tempfile.mkdtemp(); os.makedirs(os.path.join(nd, "aibridge", "ops", "lib"))
open(os.path.join(nd, "aibridge", "ops", "lib", "notify.py"), "w").write(
    "import json\nLOG=[]\ndef alert(k,t,quiet=0): LOG.append(['alert',k])\ndef resolve(k,t=None): LOG.append(['resolve',k,t])\n"
    "def active(p=''): return [k for k in ('build-age:stacks','build-behind:fixed') if k.startswith(p)]\n"
    "import atexit\natexit.register(lambda: print(json.dumps(LOG)))\n")


def remote(body):
    r = subprocess.run([sys.executable, "-I", "-c", ab.NOTIFY_PY], input=json.dumps(body), capture_output=True, text=True, env={**os.environ, "HOME": nd})
    return json.loads(r.stdout.strip().splitlines()[-1])


log = remote({"alerts": [list(a) for a in mine], "checked": ["stacks", "fixed", "late", "old", "place-desk"], "handed": list(handed)})
check("handover: the open age alert is closed saying Zabbix follows it; a fixed unit gets the plain resolve; behind alerts sent",
      [(x[0], x[1], (x[2] or "")[:24] if x[0] == "resolve" else None) for x in log],
      [("alert", "build-behind:late", None), ("alert", "build-behind:old", None), ("alert", "build-behind:place-desk", None),
       ("resolve", "build-age:stacks", "Now followed in Zabbix ("), ("resolve", "build-behind:fixed", "")])
check("an older caller (no 'handed') behaves as before", remote({"alerts": [], "checked": ["stacks"]}), [["resolve", "build-age:stacks", None]])
sent = []
ab.send_build_alerts({"AIBRIDGE_HOST": "u@h"}, mine, {"stacks"}, run=lambda *a, **k: sent.append(json.loads(k["stdin"])) or (0, "", ""), handed=handed)
check("send_build_alerts passes the handed kinds", sent[0]["handed"], ["build-age"])

# main wires it: units from judge_builds, Zabbix first, then notify with what is left
src = open(os.path.join(HERE, "after_batch.py")).read()
m = src[src.index("def main("):]
check("main: judge_builds fills units, Zabbix is pushed before notify, notify gets what Zabbix does not own",
      [m.index(x) for x in ("commit_time_of, units)", "send_build_zabbix(conf, ", "zabbix_owned(alerts, zbx)", "handed=handed)")] ==
      sorted(m.index(x) for x in ("commit_time_of, units)", "send_build_zabbix(conf, ", "zabbix_owned(alerts, zbx)", "handed=handed)")), True)
order = [m.index(x) for x in ("zabbix_owned(alerts, zbx)", "alerts, checked = for_watch(alerts, checked)", "handed=handed)")]
check("main with BUILD_ALERTS=watch: Zabbix's numbers and ownership first, then the watch split, then notify", order == sorted(order), True)
check("main with BUILD_ALERTS=watch pushes only the places' numbers (the watch pushes the stacks': one source per unit)",
      "send_build_zabbix(conf, units_for_watch(units) if watch else units)" in m, True)
mixed = []
ab.judge_builds([{"n": "a", "kind": "stack", "rev": "r1", "built": 1.0}, {"n": "desk", "kind": "place", "built": 1.0, "current": True}],
                10 * 86400.0, units=mixed)
check("units_for_watch: only the place units stay, as build_unit made them",
      ([u["unit"] for u in mixed], [u["unit"] for u in ab.units_for_watch(mixed)]), (["a", "place-desk"], ["place-desk"]))
both = [("build-age:stacks", "t", 1), ("build-age:places", "t", 1), ("build-behind:late", "t", 1), ("build-behind:place-desk", "t", 1)]
al2, handed2 = ab.zabbix_owned(both, (True, "ok"))
al2, ck2 = ab.for_watch(al2, {"stacks", "places", "late", "place-desk"})
check("watch + Zabbix: only the places' behind alert goes to notify here, build-age handed, only place units checked",
      ([k for k, _, _ in al2], handed2, sorted(ck2)), (["build-behind:place-desk"], ("build-age",), ["place-desk", "places"]))
check("settings() reads the Zabbix keys", all(k in ab.KEYS for k in ("BUILDS_ZBX_SERVER", "BUILDS_ZBX_HOST", "BUILDS_ZBX_PORT", "ZBX_SERVER")), True)

# ---- provision.py builds-host: a dry run unless --apply, no API call (no ZBX_URL/ZBX_TOKEN needed)
env = {k: v for k, v in os.environ.items() if not k.startswith(("ZBX_", "HOOK_"))}
r = subprocess.run([sys.executable, "-I", os.path.join(HERE, "zabbix", "provision.py"), "builds-host", "--name", "bridgeai-builds", "--unit", "builds",
                    "--addr", "192.0.2.10", "--import-template"], capture_output=True, text=True, env=env)
out = r.stdout
check("provision dry run: exit 0, says so, touches nothing (no ZBX_URL asked)", (r.returncode, out.startswith("dry run"), "is not set" in r.stderr), (0, True, False))
check("provision dry run: the four items and the discovery",
      all(f"item {k}" in out for k in ("bridgeai.build.discovery", "bridgeai.build.age_days[{#UNIT}]", "bridgeai.build.behind[{#UNIT}]",
                                       "bridgeai.build.behind_h[{#UNIT}]", "bridgeai.build.id[{#UNIT}]")), True)
check("provision dry run: both triggers with their severity and tier",
      (bool(re.search(r"trigger Build of \{#UNIT\} older than .*: HIGH \(tier:critical\)", out)),
       bool(re.search(r"trigger Build of \{#UNIT\} behind .*: WARNING \(tier:info\)", out))), (True, True))
check("provision dry run: host, tags, template and macro named", ("unit:builds" in out, "'bridgeai builds'" in out, "{$BUILDS.TRAPPER.HOSTS}=192.0.2.10" in out),
      (True, True, True))

print("ALL OK" if not fails else f"{len(fails)} FAILED")
sys.exit(1 if fails else 0)
