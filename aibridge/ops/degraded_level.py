#!/usr/bin/env python3
"""Which model each stack would answer with right now, and how far that is from normal (degraded mode; this program only reads).

Runs on the Docker host after every provider-uptime run (provider-uptime.service ExecStartPost, every 5 min). For each stack in
ops/wake/stacks.json it builds the chain of models the stack tries and walks it, skipping an entry when:
  * its provider is "down" in ops/provider_uptime.py's state (only while that state is fresh: a stale one is unknown, never down);
  * its provider's API host is in the routers' avoid list (provider-status.json, ops/provider_status.py);
  * the stack has no key for it, or every key it has is rejected or out of quota (ops/key_check.py, key_status.json);
  * it is the home model and feature_status says "llm_local" is off for the stack.
The first entry left is the model expected to answer. Its level is ABSOLUTE: the tier of that model in
ops/model_tiers.json (0 normal, 1 substitute, 2 reduced, 3 home), 4 when nothing is left. A stack whose main is already a tier-2 model is
level 2 all the time. A second walk with NVIDIA down answers "what if NVIDIA falls" for each stack.

Chains:
  * router stacks (config.yaml's model.base_url is the stack's own router on loopback): gateways.json "local_only" = home only;
    "cloud_direct" = the cloud order (the stack's "cloud_order" names first, then router.py's CLOUD, read from its source), with the home
    model after it when "local_last" is true too (so a fallen cloud there is the home tier, not N4); otherwise home first, then the
    cloud order. "cloud_mode": "explore" is flagged: each new conversation may start on another candidate.
  * pinned stacks (any other model.provider): model.default, then fallback_providers in their order.
Hysteresis: a stack's level changes only after HOLD evaluations in a row agree (both ways), so one bad probe moves nothing.
Provider: each row also says who serves the model expected to answer ("provider": the key, "provider_label": the name the overview
shows: NVIDIA, Token Harbor, OpenRouter, Gemini, Groq, Cloudflare, Hugging Face, or "Home (<host>)" for the home model, by the
gateways.json host that serves it; "Home (PC)" for the operator's PC), and so does the "if NVIDIA falls" walk.

Writes ~/.local/state/degraded_levels.json (DEGRADED_STATE) with written_at and expires: a reader treats a file past expires as no data.
It only reports: nothing it computes goes into a stack, nobody is told and nothing is restricted by it (limiting tool calls in degraded
mode is degraded_tool_guard.py). The waker passes the file to the operator's overview page.

  degraded_level.py            compute, write the state file, print one line per stack
  degraded_level.py --quiet    the same without the table (the unit)
  degraded_level.py --dry-run  print only, keep the state file as it is
  degraded_level.py --json     print the computed state as JSON (implies --dry-run)
Reads only files and, for a config.yaml the host cannot read, a `docker cp` of that one file (as provider_uptime.py does). No network.
"""
import argparse, ipaddress, json, os, re, sys, time, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
sys.path.insert(0, HERE)
import providers  # noqa: E402

AIBRIDGE = os.path.dirname(HERE)
STATE = os.path.expanduser(os.environ.get("DEGRADED_STATE", "~/.local/state/degraded_levels.json"))
UPTIME = os.path.expanduser(os.environ.get("PROVIDER_UPTIME_STATE", "~/.local/state/provider_uptime.json"))
KEYS = os.path.expanduser(os.environ.get("KEY_STATUS_STATE", "~/.local/state/key_status.json"))
FEATURES = os.path.expanduser(os.environ.get("FEATURE_STATUS_STATE", "~/.local/state/feature_status.json"))
AVOID = os.environ.get("PROVIDER_STATUS_DIRS", "~/aibridge/gateways-user50:~/aibridge/stacks/*/gateways")
STACKS = os.environ.get("DEGRADED_STACKS", os.path.join(HERE, "wake", "stacks.json"))
MASTER = os.environ.get("DEGRADED_MASTER", os.path.join(HERE, "gateways.json"))
TIERS = os.environ.get("MODEL_TIERS", os.path.join(HERE, "model_tiers.json"))
ROUTER = os.environ.get("DEGRADED_ROUTER", os.path.join(AIBRIDGE, "router.py"))

HOLD = 2                  # evaluations in a row that must agree before a level changes (provider_uptime uses the same HOLD_RUNS)
TTL = 15 * 60             # expires = written_at + TTL: three missed runs and the overview says "sin datos"
UPTIME_FRESH = 30 * 60    # provider_uptime's state older than this is unknown
LEVEL_NAMES = {0: "normal", 1: "substitute", 2: "reduced", 3: "home", 4: "no model"}
NAME_PREFIX = (("NVIDIA", "nvidia"), ("Token Harbor", "tokenharbor"), ("Gemini", "gemini"), ("OpenRouter", "openrouter"),
               ("Cloudflare", "cloudflare"), ("Hugging Face", "huggingface"), ("HuggingFace", "huggingface"), ("Groq", "groq"))
HOST_PROVIDER = {urllib.parse.urlparse(d["base"]).hostname: p for p, d in providers.PROVIDERS.items()}
LOOPBACK = ("127.0.0.1", "localhost", "::1")
PROVIDER_LABELS = {"nvidia": "NVIDIA", "tokenharbor": "Token Harbor", "openrouter": "OpenRouter", "gemini": "Gemini", "groq": "Groq",
                   "cloudflare": "Cloudflare", "huggingface": "Hugging Face"}
HOST_RE = re.compile(r"[A-Za-z0-9._-]{1,32}")      # "Home (<host>)" stays within the overview's 40-character provider field


# ---------------------------------------------------------------- reading

def load_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def provider_of_name(name):
    for prefix, p in NAME_PREFIX:
        if isinstance(name, str) and name.startswith(prefix):
            return p
    return None


ENTRY_RE = re.compile(r'\(\s*"([^"]+)",\s*(?:"https?://[^"]+"|[A-Z_]+),\s*"([^"]+)",\s*"[A-Z_]+"\s*\)')


def router_lists(path=None):
    """(CLOUD, CANDIDATES) of router.py as [(display name, model id)], read from its source (importing it would start a router)."""
    try:
        src = open(path or ROUTER).read()
        a = src.index("\nCLOUD = [")
        b = src.index("\nCANDIDATES = CLOUD + [", a)
        c = src.index("\n]", b)
    except (OSError, ValueError):
        return [], []
    cloud = ENTRY_RE.findall(src[a:b])
    return cloud, cloud + ENTRY_RE.findall(src[b:c])


def _unq(v):
    return v.strip().strip('"').strip("'") if isinstance(v, str) else v


def parse_config(text):
    """{"default", "provider", "base_url", "fallbacks": [{"provider", "model", "base_url"}]} from a Hermes config.yaml, by lines (no yaml
    module on the host). Only these fields are looked at; a key in the file is never read into anything."""
    out = {"default": None, "provider": None, "base_url": None, "fallbacks": []}
    if not text:
        return out
    m = re.search(r"^model:[ \t]*\n((?:[ \t]+.*\n?|[ \t]*#.*\n?|\n)*)", text, re.M)
    if m:
        for k, field in (("default", r"(?:default|model)"), ("provider", r"provider"), ("base_url", r"base_url")):
            f = re.search(r"^[ \t]+" + field + r":[ \t]*(\S+)", m.group(1), re.M)
            out[k] = _unq(f.group(1)) if f else None
    fb = re.search(r"^fallback_providers:[ \t]*(\[\])?[ \t]*\n((?:[ \t]+.*\n?|[ \t]*-.*\n?)*)", text, re.M)
    if fb and not fb.group(1):
        cur = None
        for line in fb.group(2).splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith("- "):
                cur = {}
                out["fallbacks"].append(cur)
                s = s[2:].strip()
            k, sep, v = s.partition(":")
            if cur is not None and sep and k.strip() in ("provider", "model", "base_url"):
                cur[k.strip()] = _unq(v)
    return out


def config_reader(stack):
    """The stack's config.yaml: host side, else `docker cp` (provider_uptime's reader), and `docker cp` also when the host copy is absent
    (a stack whose persist folder lives elsewhere, like the first stack's)."""
    import provider_uptime
    text = provider_uptime.default_config_reader(stack)
    if text is None and stack.get("brain"):
        import early_alert
        raw = early_alert.cp_read(stack["brain"], "/root/.hermes/config.yaml", 262144)
        text = raw.decode("utf-8", "replace") if raw else None
    return text


def master_entry(master, name):
    st = (master or {}).get("stacks") or {}
    e = st.get(name) or (st.get(name.replace("guest-", "guest:", 1)) if name.startswith("guest-") else None)
    return e if isinstance(e, dict) else {}


def home_hosts(master, entry):
    """[(host name, model)] of the home "llm" hosts this stack may use (its gpu list, narrowed by gpu_only), in its order."""
    only = entry.get("gpu_only") if isinstance(entry.get("gpu_only"), dict) else {}
    out = []
    for h in entry.get("gpu") or []:
        host = ((master or {}).get("hosts") or {}).get(h) or {}
        if host.get("llm") and "llm" in only.get(h, ["llm"]):
            out.append((h, host.get("llm_model") or "local"))
    return out


def home_models(master, entry):
    """[model] of the home "llm" hosts this stack may use (its gpu list, narrowed by gpu_only)."""
    return [m for _, m in home_hosts(master, entry)]


def home_host_of(base_url, master):
    """The gateways.json host behind a pinned home entry: the router's /home/<name>/v1, else the host whose addr is the URL's address;
    None when it cannot be told."""
    u = urllib.parse.urlparse(base_url) if base_url else None
    if not u or not u.hostname:
        return None
    m = re.match(r"/home/([^/]+)/", u.path or "")
    if u.hostname in LOOPBACK and m:
        return m.group(1)
    for name, h in ((master or {}).get("hosts") or {}).items():
        if isinstance(h, dict) and h.get("addr") == u.hostname:
            return name
    return None


def provider_label(e):
    """The name the overview shows for who serves an entry: the provider's, or "Home (<host>)" for the home model ("Home (PC)" for the
    operator's PC, a host named pc or *-pc); None for an entry nobody can serve (router, unknown)."""
    if not e:
        return None
    p = e.get("provider")
    if p == "home":
        h = e.get("host")
        if not (isinstance(h, str) and HOST_RE.fullmatch(h)):
            return "Home"
        return "Home (PC)" if h.lower() == "pc" or h.lower().endswith("-pc") else f"Home ({h})"
    return PROVIDER_LABELS.get(p)


def avoid_hosts(now, pattern=None):
    """Hosts the routers avoid now, from the first provider-status.json found (every stack gets the same file)."""
    import glob
    for pat in (pattern or AVOID).split(":"):
        for d in sorted(glob.glob(os.path.expanduser(pat))):
            d = load_json(os.path.join(d, "provider-status.json"))
            if isinstance(d, dict):
                return {a["host"] for a in d.get("avoid") or [] if isinstance(a, dict) and float(a.get("until") or 0) > now}
    return set()


def uptime_down(u, now, mtime):
    """Providers provider_uptime calls down, or None when its state is missing or stale (unknown is never down)."""
    if not isinstance(u, dict) or not mtime or now - mtime > UPTIME_FRESH:
        return None
    return {p for p, d in (u.get("prov") or {}).items() if isinstance(d, dict) and d.get("state") == "down"}


def stack_keys(ks, name):
    """{provider: set(statuses)} of one stack from key_status.json, or None when key_check has no record of it (keys unknown)."""
    rec = ((ks or {}).get("stacks") or {}).get(name)
    if not isinstance(rec, dict) or not rec:       # no record, or key_check found no key it could read: unknown, not "no key"
        return None
    out = {}
    for kid, e in rec.items():
        if isinstance(e, dict):
            out.setdefault(kid.split(":")[0], set()).add(e.get("status") or "unknown")
    return out


def home_off(features, name, now):
    e = ((features or {}).get("features") or {}).get("llm_local")
    if not isinstance(e, dict) or e.get("state") != "off":
        return False
    if e.get("until") and float(e["until"]) < now:
        return False
    return not e.get("stacks") or name in e["stacks"]


# ---------------------------------------------------------------- chains and tiers

def entry_provider(provider, base_url):
    """Provider key of a pinned entry: by its base_url host (a private address is the home model, loopback the stack's router, and the
    router's /home/<name>/v1 a home model by name, model_guard's chain entry for a gated host), else a provider name inside the provider
    string (custom:nvidia-pensar is NVIDIA)."""
    u = urllib.parse.urlparse(base_url) if base_url else None
    host = u.hostname if u else None
    if host:
        if host in LOOPBACK:
            return "home" if u.path.startswith("/home/") else "router"
        if host in HOST_PROVIDER:
            return HOST_PROVIDER[host]
        try:
            if ipaddress.ip_address(host).is_private:
                return "home"
        except ValueError:
            pass
        if host.endswith("cloudflare.com"):
            return "cloudflare"
    name = (provider or "").lower()
    for p in providers.PROVIDERS:
        if p in name:
            return p
    return name or "unknown"


def tier_of(e, tiers):
    t = (tiers.get("models") or {}).get(e["name"], (tiers.get("models") or {}).get(e.get("model")))
    if t is None:
        t = (tiers.get("providers") or {}).get(e["provider"], tiers.get("default", 2))
    if providers.PRIVACY.get(e["provider"]) == "C":
        t = max(t, 2)              # class C is never above "reduced"
    return int(t)


def chain_of(cfg, entry, master, cloud, candidates):
    """(kind, [entry], explore) of one stack. An entry: {"name", "provider", "model"}."""
    first_host = {}
    for h, m in home_hosts(master, entry):
        first_host.setdefault(m, h)           # one entry per model (as before), served by the first host the stack lists for it
    home = [{"name": f"home {m}", "provider": "home", "model": m, "host": h} for m, h in first_host.items()]
    main_p = entry_provider(cfg.get("provider"), cfg.get("base_url"))
    if main_p == "router":
        explore = entry.get("cloud_mode") == "explore"
        if entry.get("local_only") is True:
            return "router", home, False
        by = {n: (n, m) for n, m in candidates}
        names = entry.get("cloud_order") if isinstance(entry.get("cloud_order"), list) else []
        first = [by[n] for n in dict.fromkeys(names) if n in by]
        order = first + [c for c in cloud if c not in first]
        cl = [{"name": n, "provider": provider_of_name(n) or "unknown", "model": m} for n, m in order]
        if entry.get("cloud_direct") is True:     # "local_last": the home model after the whole cloud order (router.py local_last)
            return "router", (cl + home if entry.get("local_last") is True else cl), explore
        return "router", home + cl, explore
    out = []
    if cfg.get("default"):
        p = main_p
        out.append({"name": cfg["default"] if p != "home" else f"home {cfg['default']}", "provider": p, "model": cfg["default"]})
        if p == "home":
            out[-1]["host"] = home_host_of(cfg.get("base_url"), master)
    for f in cfg.get("fallbacks") or []:
        if f.get("model"):
            p = entry_provider(f.get("provider"), f.get("base_url"))
            out.append({"name": f["model"] if p != "home" else f"home {f['model']}", "provider": p, "model": f["model"]})
            if p == "home":
                out[-1]["host"] = home_host_of(f.get("base_url"), master)
    return "pinned", out, False


def skip_reason(e, keys, down, avoided, home_is_off):
    """Why this entry cannot be expected to answer now, or None."""
    p = e["provider"]
    if p == "home":
        return "home-off" if home_is_off else None
    if p in ("unknown", "router"):
        return "unknown-provider"
    if down and p in down:
        return "down"
    base = (providers.PROVIDERS.get(p) or {}).get("base")
    if base and urllib.parse.urlparse(base).hostname in avoided:
        return "avoided"
    if keys is not None and p in providers.PROVIDERS:
        st = keys.get(p)
        if not st:
            return "no-key"
        if st <= {"rejected"}:
            return "key-rejected"
        if st <= {"rejected", "limited"}:
            return "quota"
    return None


def walk(chain, keys, down, avoided, home_is_off, tiers):
    """{level, expected, provider, provider_label, reason, chain}: the first entry left, its tier, who serves it, why the main was passed
    over."""
    rows = [dict(e, tier=tier_of(e, tiers), skip=skip_reason(e, keys, down, avoided, home_is_off)) for e in chain]
    left = [r for r in rows if not r["skip"]]
    main = rows[0] if rows else None
    if not left:
        reason = "no-chain" if not rows else "nothing-left"
        return {"level": 4, "expected": None, "provider": None, "provider_label": None, "reason": reason,
                "main": main["name"] if main else None, "chain": rows}
    exp = left[0]
    reason = "main" if exp is main else "main-" + main["skip"]
    return {"level": exp["tier"], "expected": exp["name"], "provider": exp["provider"], "provider_label": provider_label(exp), "reason": reason,
            "main": main["name"], "chain": rows}


# ---------------------------------------------------------------- the run

def evaluate(stacks, now, *, configs, master, keys_state, features, uptime, uptime_mtime, avoided, tiers, cloud, candidates):
    """{name: computed row} for every stack, with the "if NVIDIA is down" walk. Pure: every input is passed in."""
    down = uptime_down(uptime, now, uptime_mtime)
    out = {}
    for s in stacks:
        name = s["name"]
        entry = master_entry(master, name)
        cfg = parse_config(configs.get(name))
        kind, chain, explore = chain_of(cfg, entry, master, cloud, candidates)
        keys = stack_keys(keys_state, name)
        off = home_off(features, name, now)
        row = walk(chain, keys, down, avoided, off, tiers)
        hyp = walk(chain, keys, (down or set()) | {"nvidia"}, avoided, off, tiers)
        row.update(kind=kind, explore=explore, keys_known=keys is not None, config_read=bool(configs.get(name)),
                   if_nvidia_down={k: hyp[k] for k in ("level", "expected", "provider", "provider_label", "reason")})
        if not configs.get(name):
            row.update(level=None, expected=None, provider=None, provider_label=None, reason="no-config",
                       if_nvidia_down={"level": None, "expected": None, "provider": None, "provider_label": None, "reason": "no-config"})
        out[name] = row
    return out, {"uptime": "fresh" if down is not None else "stale-or-missing", "avoided": sorted(avoided)}


def apply_hold(prev, computed, now):
    """Hysteresis: the stored level moves to a new value only after HOLD runs in a row computed it. Returns the stored rows."""
    out = {}
    for name, row in computed.items():
        old = (prev or {}).get(name) or {}
        lvl = row["level"]
        if "level" not in old or old.get("level") is None:   # nothing known before: taken at once. An unread config (None) is held like any
            stored, since, pend = lvl, int(now), None          # other change: one failed `docker cp` neither blanks a level nor resets "since"
        elif lvl == old["level"]:
            stored, since, pend = lvl, old.get("since") or int(now), None
        else:
            n = (old.get("pending") or {}).get("n", 0) + 1 if (old.get("pending") or {}).get("level") == lvl else 1
            if n >= HOLD:
                stored, since, pend = lvl, int(now), None
            else:
                stored, since, pend = old["level"], old.get("since") or int(now), {"level": lvl, "n": n}
        r = dict(row, level=stored, since=since, pending=pend, computed=lvl)
        if pend:                                 # held: show what the held level said, not the new walk
            for k in ("expected", "provider", "provider_label", "reason", "main"):
                r[k] = old.get(k, r.get(k))
        out[name] = r
    return out


def run(now=None, dry=False, reader=None):
    now = time.time() if now is None else now
    stacks = [s for s in ((load_json(STACKS) or {}).get("stacks") or []) if isinstance(s, dict) and s.get("name")]
    reader = reader or config_reader
    configs = {}
    for s in stacks:
        try:
            configs[s["name"]] = reader(s)
        except Exception:
            configs[s["name"]] = None
    try:
        um = os.path.getmtime(UPTIME)
    except OSError:
        um = None
    cloud, candidates = router_lists()
    computed, inputs = evaluate(stacks, now, configs=configs, master=load_json(MASTER, {}), keys_state=load_json(KEYS, {}),
                                features=load_json(FEATURES, {}), uptime=load_json(UPTIME, {}), uptime_mtime=um, avoided=avoid_hosts(now),
                                tiers=load_json(TIERS, {}) or {}, cloud=cloud, candidates=candidates)
    prev = load_json(STATE, {}) or {}
    rows = apply_hold(prev.get("stacks") if isinstance(prev, dict) else {}, computed, now)
    state = {"v": 1, "written_at": int(now), "expires": int(now + TTL), "inputs": inputs, "levels": LEVEL_NAMES, "stacks": rows}
    if not dry:
        os.makedirs(os.path.dirname(STATE) or ".", mode=0o700, exist_ok=True)
        tmp = f"{STATE}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            json.dump(state, f, indent=1)
        os.replace(tmp, STATE)
    return state


def table(state):
    lines = []
    for name, r in state["stacks"].items():
        lvl = "?" if r["level"] is None else f"N{r['level']} {LEVEL_NAMES[r['level']]}"
        h = r.get("if_nvidia_down") or {}
        hl = "?" if h.get("level") is None else f"N{h['level']}"
        held = f" (computed {'?' if r['computed'] is None else 'N' + str(r['computed'])}, held {r['pending']['n']}/{HOLD})" if r.get("pending") else ""
        lines.append(f"{name:14} {lvl:13} {str(r.get('expected') or '-'):36} {str(r.get('provider_label') or '-'):14} {r['reason']:22} "
                     f"if NVIDIA down: {hl} {h.get('expected') or '-'}{' (' + h['provider_label'] + ')' if h.get('provider_label') else ''}"
                     f"{held}{' [explore]' if r.get('explore') else ''}")
    lines.append(f"inputs: uptime {state['inputs']['uptime']}, avoided {', '.join(state['inputs']['avoided']) or 'none'}")
    return "\n".join(lines)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    state = run(dry=a.dry_run or a.json)
    if a.json:
        print(json.dumps(state, indent=1))
    elif not a.quiet:
        print(table(state))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
