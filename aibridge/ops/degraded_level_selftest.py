#!/usr/bin/env python3
"""Offline test of ops/degraded_level.py: config parsing, chains (router and pinned), skips, absolute levels, the "if NVIDIA is down"
walk, hysteresis and the state file (written_at / expires). Fixtures only, no docker, no network.

Run from anywhere:  python3 -I ops/degraded_level_selftest.py
"""
import importlib.util, json, os, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("degraded_level", os.path.join(HERE, "degraded_level.py"))
dl = importlib.util.module_from_spec(spec); spec.loader.exec_module(dl)
fails, n = [], 0


def check(name, got, want):
    global n
    n += 1
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")


NOW = 1_800_000_000.0
TIERS = json.load(open(os.path.join(HERE, "model_tiers.json")))
CLOUD, CANDIDATES = dl.router_lists()
check("router.py's CLOUD is read from its source, NVIDIA's main first", (CLOUD[0][0] if CLOUD else None, len(CANDIDATES) > len(CLOUD)),
      ("NVIDIA nemotron-3.5-super", True))

PINNED = """model:
  # a comment line inside the block
  default: "nvidia/nemotron-3.5-super-vl-120b-a12b"
  provider: "custom:nvidia-pensar"
fallback_providers:
  - provider: custom
    model: mimo-v2.6-flash:free
    base_url: https://tokenharbor.ai/v1
  - provider: custom
    model: gemma-4-e4b
    base_url: http://192.0.2.10:8630/v1
other: 1
"""
ROUTED = """model:
  default: "nvidia/nemotron-3.5-super-vl-120b-a12b"
  provider: "nvidia"
  base_url: http://127.0.0.1:8650/v1
fallback_providers: []
"""
c = dl.parse_config(PINNED)
check("parse: model block and fallbacks in order", (c["default"], c["provider"], [f["model"] for f in c["fallbacks"]]),
      ("nvidia/nemotron-3.5-super-vl-120b-a12b", "custom:nvidia-pensar", ["mimo-v2.6-flash:free", "gemma-4-e4b"]))
check("parse: an empty fallback list", dl.parse_config(ROUTED)["fallbacks"], [])
check("parse: nothing to read", dl.parse_config(None)["default"], None)
check("provider of an entry: custom:nvidia-pensar, a provider host, a private address, loopback",
      [dl.entry_provider("custom:nvidia-pensar", None), dl.entry_provider("custom", "https://tokenharbor.ai/v1"),
       dl.entry_provider("custom", "http://192.0.2.10:8630/v1"), dl.entry_provider("nvidia", "http://127.0.0.1:8650/v1")],
      ["nvidia", "tokenharbor", "home", "router"])
check("provider of an entry: the router's /home/<name>/v1 (model_guard's gated home host) is the home model, not the router",
      dl.entry_provider("custom", "http://127.0.0.1:8650/home/gpu-a/v1"), "home")
check("a pinned chain whose last entry is a gated home host by name: counted as home",
      dl.chain_of({"default": "nvidia/nemotron-3.5-super-vl-120b-a12b", "provider": "nvidia", "base_url": None,
                   "fallbacks": [{"provider": "custom", "model": "gemma-4-e4b", "base_url": "http://127.0.0.1:8650/home/gpu-a/v1"}]},
                  {}, {}, [], [])[1][-1], {"name": "casa gemma-4-e4b", "provider": "home", "model": "gemma-4-e4b", "host": "gpu-a"})

MASTER = {"hosts": {"gpu-a": {"llm": 8630, "llm_model": "gemma-4-e4b"}, "gpu-b": {"transcode": 1}},
          "stacks": {"pin": {"gpu": ["gpu-a"]},
                     "third": {"cloud_direct": True, "cloud_mode": "explore", "cloud_order": ["NVIDIA nemotron-3.5-super", "Token Harbor mimo-v2.6-flash"]},
                     "weak": {"cloud_direct": True, "cloud_order": ["Token Harbor deepseek-v4-flash"]},
                     "lan": {"gpu": ["gpu-a", "gpu-b"]},
                     "guest:prueba": {"gpu": ["gpu-a"], "local_only": True},
                     "nvonly": {"cloud_direct": True}}}
STACKS = [{"name": n} for n in ("pin", "third", "weak", "lan", "guest-prueba", "nvonly", "noconf")]
CONFIGS = {"pin": PINNED, "third": ROUTED, "weak": ROUTED, "lan": ROUTED, "guest-prueba": ROUTED, "nvonly": ROUTED, "noconf": None}
OK = {"status": "ok"}
KEYS = {"stacks": {"pin": {"nvidia:aaaa": {"status": "unknown"}, "tokenharbor:bbbb": OK},
                   "third": {"nvidia:aaaa": {"status": "unknown"}, "tokenharbor:cccc": OK},
                   "weak": {"tokenharbor:dddd": OK, "nvidia:eeee": {"status": "rejected"}},
                   "lan": {"nvidia:ffff": OK},
                   "nvonly": {"nvidia:gggg": OK}}}


def ev(uptime=None, avoided=(), features=None, keys=KEYS, mtime=NOW - 60):
    return dl.evaluate(STACKS, NOW, configs=CONFIGS, master=MASTER, keys_state=keys, features=features or {}, uptime=uptime or {"prov": {}},
                       uptime_mtime=mtime, avoided=set(avoided), tiers=TIERS, cloud=CLOUD, candidates=CANDIDATES)


rows, inputs = ev()
check("normal day: levels per stack (absolute tiers)",
      {k: (r["level"], r["expected"], r["reason"]) for k, r in rows.items()},
      {"pin": (0, "nvidia/nemotron-3.5-super-vl-120b-a12b", "main"), "third": (0, "NVIDIA nemotron-3.5-super", "main"),
       "weak": (2, "Token Harbor deepseek-v4-flash", "main"), "lan": (3, "casa gemma-4-e4b", "main"),
       "guest-prueba": (3, "casa gemma-4-e4b", "main"), "nvonly": (0, "NVIDIA nemotron-3.5-super", "main"),
       "noconf": (None, None, "no-config")})
check("chains: pinned follows fallback_providers, router follows cloud_order then CLOUD; lan puts home first",
      ([e["name"] for e in rows["pin"]["chain"]], rows["third"]["chain"][1]["name"], rows["lan"]["chain"][1]["name"], rows["third"]["explore"]),
      (["nvidia/nemotron-3.5-super-vl-120b-a12b", "mimo-v2.6-flash:free", "casa gemma-4-e4b"], "Token Harbor mimo-v2.6-flash",
       "NVIDIA nemotron-3.5-super", True))
check("a stack without a key_check record: keys unknown, entries kept", (rows["guest-prueba"]["keys_known"], rows["pin"]["keys_known"]), (False, True))
check("an empty key_check record is unknown too (no key it could read), not 'no key'", dl.stack_keys({"stacks": {"x": {}}}, "x"), None)
check("no config: no level and no 'if NVIDIA down' either", (rows["noconf"]["level"], rows["noconf"]["if_nvidia_down"]["level"]), (None, None))
check("if NVIDIA falls: the pinned bot goes to its class-C backup, the NVIDIA-only one to nothing",
      {k: (rows[k]["if_nvidia_down"]["level"], rows[k]["if_nvidia_down"]["reason"]) for k in ("pin", "third", "weak", "nvonly", "lan")},
      {"pin": (2, "main-down"), "third": (2, "main-down"), "weak": (2, "main"), "nvonly": (4, "nothing-left"), "lan": (3, "main")})
check("provider (now): the provider of the model expected to answer, home by its host",
      {k: (r["provider"], r["provider_label"]) for k, r in rows.items()},
      {"pin": ("nvidia", "NVIDIA"), "third": ("nvidia", "NVIDIA"), "weak": ("tokenharbor", "Token Harbor"), "lan": ("home", "Casa (gpu-a)"),
       "guest-prueba": ("home", "Casa (gpu-a)"), "nvonly": ("nvidia", "NVIDIA"), "noconf": (None, None)})
check("provider if NVIDIA falls: where each bot would fall to (pinned: its first usable fallback; router: the first usable entry)",
      {k: rows[k]["if_nvidia_down"]["provider_label"] for k in ("pin", "third", "weak", "nvonly", "lan", "noconf")},
      {"pin": "Token Harbor", "third": "Token Harbor", "weak": "Token Harbor", "nvonly": None, "lan": "Casa (gpu-a)", "noconf": None})
check("provider labels: every known provider in Spanish-page form; home by host, the PC as PC, an odd host name not shown",
      [dl.provider_label({"provider": p}) for p in ("nvidia", "tokenharbor", "openrouter", "gemini", "groq", "cloudflare", "huggingface", "router", "unknown")]
      + [dl.provider_label({"provider": "home", "host": h}) for h in ("aishur", "pc", "bridgeai-pc", "<b>", None, "h" * 33)],
      ["NVIDIA", "Token Harbor", "OpenRouter", "Gemini", "Groq", "Cloudflare", "Hugging Face", None, None,
       "Casa (aishur)", "Casa (PC)", "Casa (PC)", "Casa", "Casa", "Casa"])
check("the longest host label fits the overview's provider field whole (40 characters, closing parenthesis kept)",
      len(dl.provider_label({"provider": "home", "host": "h" * 32})) <= 40, True)
check("a pinned home entry by LAN address: its host from gateways.json's addr; an address nobody lists is plain home",
      (dl.home_host_of("http://192.0.2.10:8630/v1", {"hosts": {"gpu-a": {"addr": "192.0.2.10"}}}), dl.home_host_of("http://192.0.2.99:8630/v1", MASTER)),
      ("gpu-a", None))
check("the pinned fixture's LAN home entry (no addr in MASTER) is labelled plain Casa",
      dl.provider_label(dl.chain_of(dl.parse_config(PINNED), {}, MASTER, [], [])[1][-1]), "Casa")
check("a rejected key is skipped (weak's NVIDIA entries)", [e["skip"] for e in rows["weak"]["chain"] if e["provider"] == "nvidia"][:1], ["key-rejected"])

down = {"prov": {"nvidia": {"state": "down"}}}
rows, inputs = ev(uptime=down)
check("NVIDIA down (fresh uptime state): main-down, the next entry answers", (rows["pin"]["level"], rows["pin"]["reason"], rows["nvonly"]["level"]),
      (2, "main-down", 4))
rows, inputs = ev(uptime=down, mtime=NOW - dl.UPTIME_FRESH - 5)
check("a stale uptime state is unknown, never down", (rows["pin"]["level"], inputs["uptime"]), (0, "stale-or-missing"))
rows, _ = ev(avoided=["integrate.api.nvidia.com"])
check("NVIDIA's host in the avoid list: passed over", (rows["third"]["expected"], rows["third"]["reason"]), ("Token Harbor mimo-v2.6-flash", "main-avoided"))
rows, _ = ev(features={"features": {"llm_local": {"state": "off", "stacks": ["guest-prueba"]}}})
check("llm_local off for the guest: its only model is gone (N4); lan elsewhere keeps home",
      (rows["guest-prueba"]["level"], rows["guest-prueba"]["reason"], rows["lan"]["level"]), (4, "nothing-left", 3))
rows, _ = ev(features={"features": {"llm_local": {"state": "off", "until": NOW - 1}}})
check("an llm_local entry past its until is over", rows["guest-prueba"]["level"], 3)
lim = json.loads(json.dumps(KEYS)); lim["stacks"]["weak"]["tokenharbor:dddd"] = {"status": "limited"}
rows, _ = ev(keys=lim)
check("a key out of quota for a day: skipped (quota)", rows["weak"]["chain"][0]["skip"], "quota")

# local_last: a cloud_direct stack with the home model after its whole cloud order (router.py local_last)
ML = json.loads(json.dumps(MASTER))
ML["stacks"].update({"last": {"cloud_direct": True, "local_last": True, "gpu": ["gpu-a"]},
                     "lastsub": {"cloud_direct": True, "local_last": True, "local_only": True, "gpu": ["gpu-a"]},
                     "nolast": {"cloud_direct": True, "gpu": ["gpu-a"]}})
KL = {"stacks": {n: {"nvidia:hhhh": OK} for n in ("last", "lastsub", "nolast")}}


def evl(uptime=None, features=None):
    return dl.evaluate([{"name": n} for n in ("last", "lastsub", "nolast")], NOW, configs={n: ROUTED for n in ("last", "lastsub", "nolast")},
                       master=ML, keys_state=KL, features=features or {}, uptime=uptime or {"prov": {}}, uptime_mtime=NOW - 60, avoided=set(),
                       tiers=TIERS, cloud=CLOUD, candidates=CANDIDATES)[0]


rl = evl()
check("local_last: the cloud order first, the home model last; the main is still the cloud (level 0)",
      ([e["name"] for e in rl["last"]["chain"]][-1], rl["last"]["chain"][0]["name"], rl["last"]["level"], len(rl["last"]["chain"]) - len(rl["nolast"]["chain"])),
      ("casa gemma-4-e4b", "NVIDIA nemotron-3.5-super", 0, 1))
check("local_last: if NVIDIA falls (its only key) the home tier answers (3), not N4; without the flag it is N4",
      ((rl["last"]["if_nvidia_down"]["level"], rl["last"]["if_nvidia_down"]["expected"], rl["last"]["if_nvidia_down"]["reason"]),
       rl["nolast"]["if_nvidia_down"]["level"]), ((3, "casa gemma-4-e4b", "main-down"), 4))
rl = evl(uptime=down)
check("local_last, NVIDIA down now: level 3 (home), reason main-down", (rl["last"]["level"], rl["last"]["expected"], rl["last"]["reason"]),
      (3, "casa gemma-4-e4b", "main-down"))
rl = evl(uptime=down, features={"features": {"llm_local": {"state": "off"}}})
check("local_last with llm_local off and the cloud down: nothing left (4)", (rl["last"]["level"], rl["last"]["reason"]), (4, "nothing-left"))
check("local_only wins over local_last: home only", [e["name"] for e in evl()["lastsub"]["chain"]], ["casa gemma-4-e4b"])
check("class C never above reducido, home is casa, unknown model takes its provider's tier",
      [dl.tier_of({"name": "x", "model": "x", "provider": "gemini"}, {"models": {"x": 0}}), dl.tier_of({"name": "casa m", "model": "m", "provider": "home"}, TIERS),
       dl.tier_of({"name": "y", "model": "y", "provider": "nvidia"}, TIERS)], [2, 3, 2])

# hysteresis: one evaluation moves nothing, two in a row do; the since is the change
base, _ = ev()
s1 = dl.apply_hold({}, base, NOW)
check("first run: adopted at once, since now", (s1["pin"]["level"], s1["pin"]["since"], s1["pin"]["pending"]), (0, int(NOW), None))
bad, _ = ev(uptime=down)
s2 = dl.apply_hold(s1, bad, NOW + 300)
check("one bad evaluation: level held, pending 1/2, the held row's expected model and provider kept",
      (s2["pin"]["level"], s2["pin"]["pending"], s2["pin"]["computed"], s2["pin"]["expected"], s2["pin"]["provider_label"]),
      (0, {"level": 2, "n": 1}, 2, "nvidia/nemotron-3.5-super-vl-120b-a12b", "NVIDIA"))
check("second bad evaluation's provider is Token Harbor once it moves", dl.apply_hold(s2, bad, NOW + 600)["pin"]["provider_label"], "Token Harbor")
s3 = dl.apply_hold(s2, bad, NOW + 600)
check("second bad evaluation in a row: the level moves, since = that run", (s3["pin"]["level"], s3["pin"]["since"], s3["pin"]["pending"]), (2, int(NOW + 600), None))
s4 = dl.apply_hold(s3, base, NOW + 900)
s5 = dl.apply_hold(s4, bad, NOW + 1200)
check("good then bad again: the pending count restarts (no flapping)", (s5["pin"]["level"], s5["pin"]["pending"]), (2, None))
s6 = dl.apply_hold(dl.apply_hold(s5, base, NOW + 1500), base, NOW + 1800)
check("back to normal after two good runs", (s6["pin"]["level"], s6["pin"]["since"]), (0, int(NOW + 1800)))

# the whole run: files in, state file out with written_at / expires; dry run writes nothing
tmp = tempfile.mkdtemp()
P = lambda f: os.path.join(tmp, f)
json.dump({"stacks": [{"name": "pin"}, {"name": "nvonly"}]}, open(P("stacks.json"), "w"))
json.dump(MASTER, open(P("gateways.json"), "w"))
json.dump(KEYS, open(P("keys.json"), "w"))
json.dump(down, open(P("uptime.json"), "w"))
os.makedirs(P("g1")); json.dump({"avoid": []}, open(os.path.join(P("g1"), "provider-status.json"), "w"))
dl.STACKS, dl.MASTER, dl.KEYS, dl.UPTIME, dl.FEATURES = P("stacks.json"), P("gateways.json"), P("keys.json"), P("uptime.json"), P("none.json")
dl.AVOID, dl.STATE = P("g*"), P("out/degraded_levels.json")
reader = lambda s: CONFIGS.get(s["name"])
st = dl.run(now=time.time(), dry=True, reader=reader)
check("dry run: computed, nothing written", (sorted(st["stacks"]), os.path.exists(dl.STATE)), (["nvonly", "pin"], False))
st = dl.run(now=time.time(), reader=reader)
on_disk = json.load(open(dl.STATE))
check("state file: written_at, expires = written_at + TTL, per-stack rows", (on_disk["expires"] - on_disk["written_at"], sorted(on_disk["stacks"]),
      on_disk["stacks"]["nvonly"]["level"], on_disk["levels"]["4"]), (dl.TTL, ["nvonly", "pin"], 4, "sin modelo"))
check("state file: only the host's (0700 folder), no temporary left", (oct(os.stat(P("out")).st_mode & 0o777), sorted(os.listdir(P("out")))),
      ("0o700", ["degraded_levels.json"]))
r1 = dl.run(now=time.time(), dry=True, reader=lambda s: 1 / 0)["stacks"]["pin"]
check("a reader that raises counts as no config, held like any change: one failed read keeps the level, its reason and since",
      (r1["computed"], r1["level"], r1["reason"], r1["since"], r1["pending"]), (None, on_disk["stacks"]["pin"]["level"], on_disk["stacks"]["pin"]["reason"],
                                                                                 on_disk["stacks"]["pin"]["since"], {"level": None, "n": 1}))
h2 = dl.apply_hold({"pin": r1}, {"pin": dict(r1, level=None, reason="no-config")}, time.time())["pin"]
check("the config unread HOLD runs in a row: no level, reason no-config", (h2["level"], h2["reason"]), (None, "no-config"))
check("the table prints one line per stack and the inputs", len(dl.table(st).splitlines()), 3)
unit = open(os.path.join(HERE, "provider-uptime.service")).read()
check("the unit runs it quietly after provider-uptime, bounded so a slow docker cannot fail the measuring unit",
      ("timeout 90 /usr/bin/python3 %h/aibridge/ops/degraded_level.py --quiet" in unit, "timeout 30 /usr/bin/python3 %h/aibridge/ops/provider_status.py --avoid-only" in unit),
      (True, True))

if fails:
    print("degraded_level_selftest: FAIL\n  " + "\n  ".join(fails))
    sys.exit(1)
print(f"degraded_level_selftest: all ok ({n} checks)")
