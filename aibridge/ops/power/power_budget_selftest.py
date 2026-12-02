#!/usr/bin/env python3
"""Offline checks of power_budget.py with a fake wake service and a fake gate (no network). Run: python3 -I power_budget_selftest.py"""
import importlib.util, json, os, sys, tempfile, threading

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("power_budget", os.path.join(HERE, "power_budget.py"))
pb = importlib.util.module_from_spec(spec); spec.loader.exec_module(pb)
LOG, fails = [], []
pb.log = lambda msg: LOG.append(msg)


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    if not cond:
        fails.append(name)


tmp = tempfile.mkdtemp(prefix="power-")
ptok = os.path.join(tmp, "aishur-power.token"); open(ptok, "w").write("P1\n")
cfgp = os.path.join(tmp, "power.json")
json.dump({"budget_w": 720, "margin": 0.85, "release": 0.75, "extra_w": 20, "reserve_s": 240, "maint_minutes": 10,
           "queue_ttl_s": 1800, "queue_tries": 2, "retry_s": 60, "state_file": os.path.join(tmp, "state.json"),
           "machines": {"pve1": {"always": True, "idle_w": 35}, "pve2": {"always": True, "idle_w": 80}, "pve3": {"always": True, "idle_w": 85},
                        "pve4": {"idle_w": 55, "load_w": 130, "asleep_w": 3},
                        "aishur": {"idle_w": 70, "load_w": 350, "asleep_w": 3, "gpu_idle_w": 17, "busy_w": 60,
                                   "gate": {"url": "http://aishur:8700", "power_token_file": ptok}}}}, open(cfgp, "w"))
conf = pb.load_config(cfgp)
clock = [1000.0]
W = {"awake": {"pve4": False, "aishur": False}, "draw": 17.0, "gate_up": True, "calls": [], "maint": None, "despertar_ok": True}


def fake(method, url, token=None, body=None, timeout=4):
    """The wake service and aishur's gate, with the gate's owner rule: power never replaces nor lifts the operator's."""
    W["calls"].append((method, url, token, body))
    if url.endswith("/estado"):
        return 200, {k: {"despierta": v} for k, v in W["awake"].items()}
    if url.startswith("http://aishur:8700/"):
        if not W["gate_up"] or not W["awake"]["aishur"]:
            return 0, {}
        if token != "P1":
            return 401, {}
        if url.endswith("/power/state"):
            return 200, {"gpu": {"draw_w": W["draw"]}}
        if url.endswith("/power/maintenance"):
            cur = W["maint"]
            if body["on"]:
                if cur and cur["owner"] == "operator":
                    return 200, {"maintenance": cur, "mine": False}
                W["maint"] = {"owner": "power", "why": body["why"], "until": int(clock[0] + 60 * body["minutes"])}
                return 200, {"maintenance": W["maint"], "mine": True}
            lifted = bool(cur and cur["owner"] == "power")
            if lifted:
                W["maint"] = None
            return 200, {"lifted": lifted}
    if "/despertar?" in url:
        return (200, {"estado": "despertando"}) if W["despertar_ok"] else (0, {})
    return 404, {}


b = pb.Budget(conf, now=lambda: clock[0], http=fake)
check("limits: 720 W x 0.85 = 612, release 540", (b.limit_w, b.release_w) == (612, 540))
total, per = b.tick()
check("base: always-on + the two asleep + extra = 35+80+85+3+3+20", total == 226, (total, per))
check("a GPU host is woken to work: its wake_w defaults to load_w; a plain host's to idle_w",
      (conf["machines"]["aishur"]["wake_w"], conf["machines"]["pve4"]["wake_w"]) == (350, 55))
code, d = b.admit("aishur")
check("waking aishur reserves its load at once (226 - 3 + 350)", code == 200 and d["total_w"] == 573, d)
W["awake"]["aishur"] = True
total, per = b.tick()
check("aishur awake with its card still idle stays counted at its reservation, not 70", per["aishur"]["est_w"] == 350 and total == 573, per["aishur"])
code, d = b.admit("pve4")
check("pve4 does not fit beside aishur's reservation (573 + 52 > 612)", code == 409 and d["need_w"] == 52, d)
clock[0] += 300                                                   # the reservation ends: the measured draw counts again
total, per = b.tick()
check("after reserve_s the measured draw counts (aishur idle: 70)", per["aishur"]["est_w"] == 70 and total == 293, per["aishur"])
code, d = b.admit("pve4")
check("now pve4 fits", code == 200, d)

# a reading never erases a reservation made while it ran (the admit lands between read() and the publish)
b2 = pb.Budget(dict(conf, state_file=""), now=lambda: clock[0], http=fake)
W["awake"] = {"pve4": False, "aishur": False}
b2.tick()
base = b2.read()
check("the admit during a reading is admitted", b2.admit("aishur")[0] == 200)
with b2.lock:
    t2, p2 = b2._publish(base)
check("the reading published after it keeps the reservation", p2["aishur"]["est_w"] == 350 and t2 == 573, p2["aishur"])
check("so a second wake is not given the same room", b2.admit("pve4")[0] == 409)

# two admits at the same moment: only one gets the room
b3 = pb.Budget(dict(conf, state_file="", machines=dict(conf["machines"], pve4=dict(conf["machines"]["pve4"], wake_w=200))),
               now=lambda: clock[0], http=fake)
b3.tick()
res, gate = [], threading.Barrier(2)
def go(n):
    gate.wait(); res.append((n, b3.admit(n)[0]))
ts = [threading.Thread(target=go, args=(n,)) for n in ("aishur", "pve4")]
[t.start() for t in ts]; [t.join() for t in ts]
check("two admits at once: one is admitted, the other refused (226 + 347 + 197 > 612)", sorted(c for _, c in res) == [200, 409], res)

# hold: maintenance of owner power with an end, renewed before it ends, lifted on release; never over the operator's
W["awake"] = {"pve4": True, "aishur": True}; W["draw"] = 240.0; W["maint"] = None
b4 = pb.Budget(dict(conf, state_file=""), now=lambda: clock[0], http=fake)
total, per = b4.tick()
check("over the limit (35+80+85+55+353+20 = 628): HOLD and maintenance of owner power with an end",
      b4.hold and W["maint"]["owner"] == "power" and W["maint"]["until"] == int(clock[0] + 600), (total, W["maint"]))
n_before = sum(1 for c in W["calls"] if c[1].endswith("/power/maintenance"))
clock[0] += 100; b4.tick()
check("not asked again while far from its end", sum(1 for c in W["calls"] if c[1].endswith("/power/maintenance")) == n_before)
clock[0] += 300; b4.tick()
check("renewed before it ends (less than 4 min left)", W["maint"]["until"] == int(clock[0] + 600))
W["draw"] = 17.0
b4.tick()
check("released under 540 W: its maintenance lifted", not b4.hold and W["maint"] is None, W["maint"])
W["maint"] = {"owner": "operator", "why": "limpieza", "until": int(clock[0] + 1800)}
W["draw"] = 240.0
b4.tick()
check("the operator's maintenance is kept and not counted as ours (asked again in a minute)",
      W["maint"]["owner"] == "operator" and b4.maint["aishur"] == clock[0] + 300, (W["maint"], b4.maint))
W["maint"] = None                                                 # the operator lifts theirs during the hold
clock[0] += 61; b4.tick()
check("...and once it ends during the hold, the power maintenance goes on", W["maint"] and W["maint"]["owner"] == "power", W["maint"])
W["draw"] = 17.0; b4.tick(); W["maint"] = None

# a run that died during a hold left its maintenance: the next run lifts it at its first tick
W["maint"] = {"owner": "power", "why": "power: old", "until": int(clock[0] + 300)}
b5 = pb.Budget(dict(conf, state_file=""), now=lambda: clock[0], http=fake)
b5.tick()
check("a leftover power maintenance is lifted at start", W["maint"] is None)

# the queue: on disk across restarts, served in order with a reservation, retried, dropped after its tries or its TTL
W["awake"] = {"pve4": False, "aishur": True}; W["draw"] = 240.0
sf = os.path.join(tmp, "q.json")
b6 = pb.Budget(dict(conf, state_file=sf), now=lambda: clock[0], http=fake)
b6.tick()
check("no room (576 + 52 > 612): pve4 refused and queued", b6.admit("pve4", wait=True)[1]["position"] == 1)
b7 = pb.Budget(dict(conf, state_file=sf), now=lambda: clock[0], http=fake)
check("a restart keeps the queue (576 W: no hold, pve4 just does not fit)", [e["name"] for e in b7.queue] == ["pve4"] and not b7.hold, (b7.queue, b7.hold))
W["draw"] = 17.0; W["despertar_ok"] = False
b7.tick()
check("room again but the wake service does not answer: kept at the head for a retry", [e["name"] for e in b7.queue] == ["pve4"]
      and b7.queue[0]["tries"] == 1 and "pve4" not in b7.reserved)
b7.tick()
check("no retry before retry_s", b7.queue[0]["tries"] == 1)
clock[0] += 61; b7.tick()
check("dropped after queue_tries failed asks", b7.queue == [] and any("dropped" in l for l in LOG))
W["despertar_ok"] = True
b7.admit("pve4", wait=True)                                       # not over the limit: admitted directly, nothing queued
check("with room an admit is direct", b7.queue == [] and "pve4" in b7.reserved)
b8 = pb.Budget(dict(conf, state_file=""), now=lambda: clock[0], http=fake)
b8.tick(); b8.hold = True
W["awake"]["pve4"] = False
b8.admit("pve4", wait=True); b8.hold = False
calls = len(W["calls"]); b8.tick()
check("the head is reserved and woken through the wake service", any("/despertar?maquina=pve4" in c[1] for c in W["calls"][calls:])
      and b8.queue == [] and "pve4" in b8.reserved)
b9 = pb.Budget(dict(conf, state_file=""), now=lambda: clock[0], http=fake)
b9.tick(); b9.hold = True; b9.admit("pve4", wait=True)
clock[0] += 1801; b9.tick()
check("a queued request older than queue_ttl_s is dropped", b9.queue == [])
b9.hold = True; b9.admit("pve4", wait=True); W["awake"]["pve4"] = True; b9.tick()
check("a queued machine seen awake leaves the queue", b9.queue == [])

# the EXAMPLE config (power.json.example) as shipped: an awake stack host (pve4) can hold the GPU host (aishur) in the queue.
# Values come from the example file; only its placeholders (LAN addresses, token file) are pointed at the fake gate.
ex = json.load(open(os.path.join(HERE, "power.json.example")))
ex["state_file"] = ""
ex["machines"]["aishur"]["gate"] = {"url": "http://aishur:8700", "power_token_file": ptok}
ex["estado_url"] = "http://wake.invalid/estado"; ex["despertar_url"] = "http://wake.invalid/despertar"
ex_p = os.path.join(tmp, "example.json"); json.dump(ex, open(ex_p, "w"))
exconf = pb.load_config(ex_p)
W["gate_up"] = True; W["despertar_ok"] = True; W["draw"] = 17.0; W["maint"] = None
W["awake"] = {"pve4": True, "aishur": False}
be = pb.Budget(exconf, now=lambda: clock[0], http=fake)
total, per = be.tick()
check("example config: limit is 600 x 0.85 = 510 and aishur wakes at its load (wake_w 350)",
      be.limit_w == 510 and exconf["machines"]["aishur"]["wake_w"] == 350, (be.limit_w, exconf["machines"]["aishur"]["wake_w"]))
check("example config, pve4 awake: total is 35+80+35+3+30 = 183", total == 183, (total, per))
code, d = be.admit("aishur", wait=True)
check("example config, pve4 awake: aishur refused (183 + 347 > 510) and queued, need 347",
      code == 409 and d["why"] == "power" and (d["total_w"], d["need_w"], d["limit_w"]) == (183, 347, 510) and d["position"] == 1 and not d["hold"], d)
check("...and it is not reserved nor woken", "aishur" not in be.reserved and not any("/despertar?maquina=aishur" in c[1] for c in W["calls"]))
be.tick()
check("...a later tick with pve4 still awake leaves it queued", [e["name"] for e in be.queue] == ["aishur"] and "aishur" not in be.reserved)
W["awake"]["pve4"] = False
total, per = be.tick()
check("example config, pve4 asleep: the queued aishur is woken by the queue (total 151 + 347 = 498 <= 510)",
      be.queue == [] and "aishur" in be.reserved and any("/despertar?maquina=aishur" in c[1] for c in W["calls"]), (total, be.queue, be.reserved))
bf = pb.Budget(exconf, now=lambda: clock[0], http=fake)
W["awake"] = {"pve4": False, "aishur": False}
total, per = bf.tick()
code, d = bf.admit("aishur", wait=True)
check("example config, pve4 asleep: total 151 and an admit of aishur is direct (498 <= 510)",
      total == 151 and code == 200 and d["total_w"] == 498 and bf.queue == [], (total, code, d))
# a copy of the table with aishur at wake_w 330 (need 327): fits with pve4 awake, exactly at the limit
ex330 = json.loads(json.dumps(ex)); ex330["machines"]["aishur"]["wake_w"] = 330
p330 = os.path.join(tmp, "example330.json"); json.dump(ex330, open(p330, "w"))
bg = pb.Budget(pb.load_config(p330), now=lambda: clock[0], http=fake)
W["awake"] = {"pve4": True, "aishur": False}
total, per = bg.tick()
code, d = bg.admit("aishur", wait=True)
check("example table with aishur wake_w 330, pve4 awake: admitted, 183 + 327 = 510 = limit",
      total == 183 and code == 200 and d["total_w"] == 510 and d["limit_w"] == 510 and bg.queue == [], (total, code, d))
# a queue entry older than queue_ttl_s is dropped, not admitted, even when there is room by then
bh = pb.Budget(exconf, now=lambda: clock[0], http=fake)
W["awake"] = {"pve4": True, "aishur": False}
bh.tick(); code, d = bh.admit("aishur", wait=True)
queued = code == 409 and [e["name"] for e in bh.queue] == ["aishur"]
W["awake"]["pve4"] = False                                        # room appears, but the entry has waited longer than queue_ttl_s
clock[0] += exconf["queue_ttl_s"] + 1
calls = len(W["calls"]); bh.tick()
check("example config: an entry older than queue_ttl_s (1800 s) is dropped and aishur is not admitted nor woken",
      queued and bh.queue == [] and "aishur" not in bh.reserved and not any("/despertar?maquina=aishur" in c[1] for c in W["calls"][calls:]),
      (queued, bh.queue, bh.reserved))
W["awake"] = {"pve4": False, "aishur": False}

# readings that cannot be made count high
W["awake"]["aishur"] = True; W["gate_up"] = False
t, p = b9.read()["aishur"]["est_w"], None
check("an awake GPU host whose gate is silent counts at load_w", t == 350)
W["gate_up"] = True
bz = pb.Budget(dict(conf, state_file=""), now=lambda: clock[0], http=lambda *a, **k: (0, {}))
pz = bz.read()
check("wake service silent: sleeping-capable machines count at load", pz["pve4"]["state"] == "unknown" and pz["aishur"]["est_w"] == 350, pz)
check("an unknown machine is a 404", b9.admit("nada")[0] == 404)
for bad, why in (({"machines": {}}, "no machines"), ({"release": 0.9}, "release over margin"), ({"machines": {"x": {}}}, "no idle_w"),
                 ({"maint_minutes": 0}, "a maintenance with no end")):
    p = os.path.join(tmp, "bad.json"); json.dump(dict({"machines": {"a": {"idle_w": 1}}}, **bad), open(p, "w"))
    try:
        pb.load_config(p); ok = False
    except ValueError:
        ok = True
    check(f"a bad config is refused: {why}", ok)
print("\n".join(fails) or "power_budget_selftest: all ok")
sys.exit(1 if fails else 0)
