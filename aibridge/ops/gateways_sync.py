#!/usr/bin/env python3
"""Write each stack's gateway config from the operator's master list (run on the Docker host from ~/aibridge).

  python3 ops/gateways_sync.py           write stacks/<name>/gateways/gateways.json and gateways-user50/gateways.json
  python3 ops/gateways_sync.py --check   print what each stack would get, change nothing
  python3 ops/gateways_sync.py --prune   also remove the gateways.json of stacks no longer in the master (kept as .removed)

Master: ops/gateways.json (never in git; see ops/gateways.json.example). A key "guest:<name>" under "stacks" is a guest
(guests/<name>/gateways/gateways.json, mounted by guests/docker-compose.guest.yml; it has no voice container, so no "voice"). Each person's file lists only the gateways
that person may use, so nobody sees another person's Claude machine or the LAN layout they have no access to.
Guest stacks cannot reach the LAN (docker-user-fw.sh): a GPU host listed for one needs a GUEST_PINHOLES line too, and
this script says so. "voice": ["gpu-desktop", "<gpu-box-2>"] under a stack gives it ONLY the stt and tts entries
of those hosts, in stacks/<name>/voice/gateways.json for its voice-proxy (ops/stack_voice.sh --home), which reaches
them from a second network foot instead of a firewall line. A host that keeps its services stopped behind a gate is woken by
that voice-proxy only when the stack also has it in "gpu" (the entry then carries the gate and its token, and the file is 0600);
with the host in "voice" alone the entry has no gate, so the service must already be running. "gpu_only": {"<host>": ["transcode"]} under a stack limits that host to
the listed services for that stack (e.g. a bot that may use a machine's transcoder but not its video model); the gate still gets the
host's token, since the gate cannot tell services apart. Hosts reached by container name (CPU boxes on the VM)
are dropped here: speech never runs on the VM's CPU.
"public_urls": {"http://<private host>:<port>": "https://<public address>"} (top level of the master for the whole installation, and/or under a stack,
which wins per key) is copied to the stack's file: the filter on the bot's answers (public_links.py) rewrites a link to that private address
into the public one; without an entry the link is replaced by a note.
"confirmer": {"url": "http://<confirmer>:8790"} at the top level and {"token", "person"} under a stack (ops/confirmer/confirmer.py stack-token writes
them) give that stack the out-of-band confirmer: `gateway web produccion` then asks the person's ✅ on the confirmer's own bot.
The running containers read the file on every call: no restart needed. A stack that is no longer in the master loses its
file; one failing stack does not stop the others (exit 1 at the end).
"credproxy": true under a stack, a guest or "user50" (the main stack): the bot's copy holds no service token, every url+token entry
goes through that stack's own nginx (ops/credproxy.py); it takes effect at the stack's next recreate (ops/recreate_hermes.sh), and so
does removing the flag. It needs the stack's agent unprivileged (ops/stack_nonroot.sh on) and, on the main stack, the installed
docker-user-fw.sh to know the proxy's network. The main stack also gets credproxy/host.gateways.json (0600, the real entries) for the
tools that run on the host (ops/opschat.py).
"""
import glob, json, os, re, sys, urllib.parse

CANAL_CHAT = re.compile(r"^(@[A-Za-z][A-Za-z0-9_]{4,31}|-100[0-9]{5,15})$")
MASTER = os.path.join("ops", "gateways.json")


GUEST_PREFIX = "guest:"   # a master entry "guest:<name>" is a one-container guest (guests/<name>, ops/provision_guest.sh), not a stack


def stack_dir(name):
    if name.startswith(GUEST_PREFIX):
        return os.path.join("guests", name[len(GUEST_PREFIX):], "gateways")
    return "gateways-user50" if name == "user50" else os.path.join("stacks", name, "gateways")


def voice_build(master, name):
    """Only the stt and tts entries of the hosts a person may use for SPEECH (master "voice" list): their voice-proxy reads
    this file, so a guest gets the home GPU for speech without being handed the transcoder, the LLM or the upscaler.
    An entry carries its host's "gate" {"url", "token"} and the "stack" name only when the host is also in the stack's "gpu"
    list and has a gate_token: the stack already holds that same token (gates_build), so it gains no permission."""
    out = {"stt": [], "tts": []}
    gates = gates_build(master, name)
    for host in master.get("stacks", {}).get(name, {}).get("voice", []):
        h = master["hosts"][host]
        if "addr" not in h:                           # reached by container name = a CPU box on this VM: never for speech
            print(f"note: {name}: voice host {host} ignored (speech on the VM CPU is prohibited)")
            continue
        for kind in out:
            if h.get(f"{kind}_url"):
                entry = {"name": host, "url": h[f"{kind}_url"]}
            elif h.get(kind):
                entry = {"name": host, "url": f"http://{h['addr']}:{h[kind]}"}
            else:
                continue
            if host in gates:
                entry["gate"] = {"url": gates[host]["url"], "token": gates[host]["token"]}
                entry["stack"] = name
            out[kind].append(entry)
    return {k: v for k, v in out.items() if v}


def voice_has_gate(cfg):
    return any("gate" in e for v in cfg.values() for e in v)


def voice_write(path, cfg):
    """0600 when it holds a gate token (the voice container runs as root and mounts the folder read-only; nobody else on this host
    needs to read it), else 0644 as always. The mode is set before the content is written."""
    tmp = path + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        os.fchmod(f.fileno(), 0o600 if voice_has_gate(cfg) else 0o644)
        json.dump(cfg, f, indent=1)
    os.replace(tmp, path)


def voice_revoke(path):
    """A stack that lost its "voice" list keeps its file and hosts, as before, but not a gate token it may no longer be allowed."""
    try:
        with open(path) as f:
            cfg = json.load(f)
        if not voice_has_gate(cfg):
            return
        for entries in cfg.values():
            for e in entries:
                e.pop("gate", None)
                e.pop("stack", None)
        voice_write(path, cfg)
        print(f"{path}: gate token removed (the stack has no \"voice\" list now)")
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, AttributeError) as e:     # a damaged file must not stop the stack's other files
        print(f"note: {path}: could not be checked for a gate token ({type(e).__name__}): look at it by hand")


GATE_DEFAULT_PORT = 8700


def gates_build(master, name):
    """{host name: {"url", "token"}} for the hosts in this stack's "gpu" list whose master entry has a "gate_token" (the gate of
    gpu-host/gate; "gate_port" defaults to 8700). The gateway asks the gate to start a stopped service before a job. A stack that has
    a host only in its "voice" list gets no gate token: the gate has one token per host and cannot tell the services apart, so the
    token would also let that stack start the transcoder, the LLM or the video model (voice_build).
    The host's "wake_url" (the wake service's /despertar?maquina=HOST, http only) goes with its gate: a GPU job that finds the host asleep wakes it."""
    allowed = master.get("stacks", {}).get(name, {})
    out = {}
    for host in allowed.get("gpu", []):
        h = master.get("hosts", {}).get(host, {})
        if host in out or not h.get("addr"):
            continue
        port = h.get("gate_port", GATE_DEFAULT_PORT)
        if h.get("gate_port") and not h.get("gate_token"):
            print(f"note: {name}: host {host} has a gate_port but no gate_token: no gate is written for it")
        if h.get("gate_token") and isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536:
            out[host] = {"url": f"http://{h['addr']}:{port}", "token": h["gate_token"]}
            if isinstance(h.get("wake_url"), str) and h["wake_url"].startswith("http://"):   # a GPU job wakes a sleeping host the way the door does
                out[host]["wake_url"] = h["wake_url"]
    return out


def lugares_build(master, name):
    """{host name: {"url", "token"}} for the hosts in this stack's "lugar" list whose master entry has a "host_token" (the gate's /host/*: games,
    state, launch, suspend and power off of a desktop host). A separate list and a separate token from "gpu"/"gate_token": being allowed to
    run jobs on a host must never mean being allowed to start its games or switch it off."""
    out = {}
    for host in master.get("stacks", {}).get(name, {}).get("lugar", []):
        h = master.get("hosts", {}).get(host, {})
        port = h.get("gate_port", GATE_DEFAULT_PORT)
        if h.get("addr") and h.get("host_token") and isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536:
            out[host] = {"url": f"http://{h['addr']}:{port}", "token": h["host_token"]}
    return out


def escritorio_build(master, name):
    """{"url", "token"} of this stack's desktop place (gateway escritorio): the stack's own entry {"escritorio": {"host": H, "token": T}}, with the gate address of
    host H. T is the PLACE token (place.py gate-token): it opens, closes and reads that one place on that host and nothing else, so it is neither the gate token
    nor the host token. Nothing is written without an address and a token."""
    e = master.get("stacks", {}).get(name, {}).get("escritorio")
    if not isinstance(e, dict):
        return {}
    h = master.get("hosts", {}).get(e.get("host"), {})
    port = h.get("gate_port", GATE_DEFAULT_PORT)
    if h.get("addr") and isinstance(e.get("token"), str) and e["token"] and isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536:
        out = {"url": f"http://{h['addr']}:{port}", "token": e["token"]}
        if isinstance(h.get("wake_url"), str) and h["wake_url"].startswith("http://"):   # the host's wake service address (the door's own)
            out["wake_url"] = h["wake_url"]
        return out
    return {}


def escritorios_build(master, name):
    """Every desktop place of this stack (gateway escritorio NOMBRE ...): the stack's "escritorios" list, each {"host", "token", "name", "label", "purpose",
    "aliases"}; each token is that place's own (place.py gate-token), so one entry opens only its own place. An entry without a usable host, token or name
    is left out. [] when the stack has no list (the single "escritorio" keeps working alone)."""
    out = []
    for e in master.get("stacks", {}).get(name, {}).get("escritorios") or []:
        if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not re.fullmatch(r"[a-z][a-z0-9]{1,11}", e["name"]):
            continue
        one = escritorio_build({"hosts": master.get("hosts", {}), "stacks": {name: {"escritorio": e}}}, name)
        if one:
            one["name"] = e["name"]
            for k in ("label", "purpose", "aliases"):
                if e.get(k):
                    one[k] = e[k]
            out.append(one)
    return out


def confirmer_build(master, name):
    """{"url", "token", "person"} of the out-of-band confirmer (ops/confirmer/) for this stack: the URL from the master's top-level
    "confirmer" (or the stack's own), the stack's own token and person key from its entry (ops/confirmer/confirmer.py stack-token writes them).
    Nothing is written when a piece is missing: the stack then keeps the weak approval file and logs it."""
    top = master.get("confirmer") if isinstance(master.get("confirmer"), dict) else {}
    mine = master.get("stacks", {}).get(name, {}).get("confirmer")
    if mine is None:
        return {}
    if not isinstance(mine, dict):
        print(f"note: {name}: \"confirmer\" must be {{\"token\": ..., \"person\": ...}}: ignored")
        return {}
    url = mine.get("url") or top.get("url")
    tok, person = mine.get("token"), mine.get("person")
    if not (isinstance(url, str) and re.fullmatch(r"https?://[^\s/]+/?", url) and isinstance(tok, str) and len(tok) >= 16
            and isinstance(person, str) and re.fullmatch(r"[A-Za-z0-9_:-]{1,40}", person)):
        print(f"note: {name}: \"confirmer\" ignored (needs the master's confirmer url, and a token of 16+ characters and a person key for the stack)")
        return {}
    return {"url": url.rstrip("/"), "token": tok, "person": person}


KINDS = ("transcode", "upscale", "stt", "tts", "llm", "image", "video", "vidpost", "mosh")   # the services a host entry can list


def public_urls(master, allowed):
    """The installation-wide "public_urls" of the master, overridden per stack by the stack's own; only {"http(s)://private prefix": "https://public
    address"} pairs with a public target survive (public_links.build_rules decides; a bad entry is dropped there as well). The master's top-level key
    is plain data, never a host entry."""
    merged = {}
    for src in (master.get("public_urls"), allowed.get("public_urls")):
        if isinstance(src, dict):
            for k, v in src.items():
                if isinstance(k, str) and isinstance(v, str) and k.startswith(("http://", "https://")) and v.startswith(("http://", "https://")):
                    merged[k] = v
    return merged


def languages_build(master, name):
    """The languages this installation offers, the first one its default: the stack's "langs", else the top-level "langs"
    (locales/README.md). Anything that is not a list of language tags is reported and left out."""
    langs = ((master.get("stacks") or {}).get(name) or {}).get("langs", master.get("langs"))
    if not langs:
        return []
    if not (isinstance(langs, list) and all(isinstance(x, str) and re.fullmatch(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})?", x) for x in langs)):
        print(f'note: {name}: "langs" must be a list of language tags, such as ["es", "en"]: left out')
        return []
    packs = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "locales")
    unknown = [x for x in langs if x != "en" and os.path.isdir(packs) and not os.path.isdir(os.path.join(packs, x))]
    if unknown:
        print(f"note: {name}: no language pack for {', '.join(unknown)} (locales/): the bot shows English there")
    return langs


def build(master, name):
    allowed = master.get("stacks", {}).get(name, {})
    out = {"transcode": [], "upscale": [], "claude": []}
    out["stt"], out["tts"], out["llm"], out["image"], out["video"], out["vidpost"], out["mosh"] = [], [], [], [], [], [], []
    if allowed.get("cpu"):   # speech never runs on the VM's CPU; the master's "cpu" list is ignored
        print(f"note: {name}: \"cpu\" hosts {allowed['cpu']} ignored (speech on the VM CPU is prohibited)")
    cpu = []
    only = allowed.get("gpu_only") if isinstance(allowed.get("gpu_only"), dict) else {}
    if "gpu_only" in allowed and not isinstance(allowed["gpu_only"], dict):
        print(f"note: {name}: gpu_only must be an object {{\"<host>\": [kinds]}}: ignored, every host keeps all its services")
    for host, kinds in only.items():
        if host not in allowed.get("gpu", []):
            print(f"note: {name}: gpu_only names {host}, which is not in its gpu list (ignored)")
        elif not isinstance(kinds, list):
            print(f"note: {name}: gpu_only for {host} must be a list of kinds: it allows no service of that host")
        else:
            for k in kinds:
                if k not in KINDS:
                    print(f"note: {name}: gpu_only for {host} lists unknown kind {k!r} (known: {', '.join(KINDS)})")
    for host in allowed.get("gpu", []):
        h = master["hosts"][host]
        added = 0
        for kind in KINDS:
            if host in only and kind not in (only[host] if isinstance(only[host], list) else []):
                continue                              # this stack may use only some services of this host
            if h.get(f"{kind}_url"):                  # a service reached by container name (same docker network)
                entry = {"name": host, "url": h[f"{kind}_url"]}
            elif h.get(kind):
                entry = {"name": host, "url": f"http://{h['addr']}:{h[kind]}"}
            else:
                continue
            if kind == "llm":
                entry["model"] = h.get("llm_model", "local")   # the --alias the llama.cpp server answers to
                if isinstance(h.get("llm_prefill_tps"), (int, float)) and h["llm_prefill_tps"] > 0:
                    entry["prefill_tps"] = h["llm_prefill_tps"]   # measured prompt reading speed: the router's cold-start estimate
            if kind in ("image", "video", "vidpost", "transcode", "upscale", "mosh") and h.get(f"{kind}_token"):
                entry["token"] = h[f"{kind}_token"]   # Bearer token of that service (imggen, vidgen and vidpost always have one; transcoder/upscaler when
                                                      # TRANSCODE_TOKEN/UPSCALE_TOKEN is set on the host; mosher always); only stacks allowed this host get it
            if host in cpu:
                entry["slow"] = True                  # voice notes try Groq before a CPU host (~0.5x real time)
            out[kind].append(entry)
            added += 1
        if host in only and not added:
            print(f"note: {name}: gpu_only leaves no service of {host} for this stack (its gate is still written)")
    out["claude"] = allowed.get("claude", [])
    out["gates"] = gates_build(master, name)    # the GPU gates of those hosts (a stack with none gets no "gates" and no "stack")
    out["lugares"] = lugares_build(master, name)   # the games/power control of the hosts this stack may drive (gateway lugar)
    out["escritorio"] = escritorio_build(master, name)   # this person's own desktop place (gateway escritorio): its own token, one place
    if escritorios_build(master, name):                   # several places (a machine per purpose): each with its own token
        out["escritorios"] = escritorios_build(master, name)
        out["escritorio"] = out["escritorio"] or {k: v for k, v in out["escritorios"][0].items() if k in ("url", "token")}
    if out["gates"]:
        out["stack"] = name                     # the stack's name for the gates' usage record
    for k in ("tts_voice", "tts_voices", "lang"):   # the person's own clips (gateway speak, /voz): never another person's;
        if allowed.get(k):                          # "lang": the bot's own texts (/help, /estado) until they pick /idioma
            out[k] = allowed[k]
    langs = languages_build(master, name)   # the installation's set of languages, read by aibridge_lang (locales/README.md)
    if langs:
        out["langs"] = langs
    if allowed.get("cloud_direct") is True:     # the router skips the home model and the consent question (router.py)
        out["cloud_direct"] = True
    if allowed.get("local_only") is True:       # submarine mode: home models only; the router and the gateway read it,
        out["local_only"] = True                # and it wins over cloud_direct there
    if allowed.get("local_last") is True:       # cloud first, the home model only when the whole cloud is down (router.py local_last);
        if allowed.get("cloud_direct") is True:  # it only means something next to cloud_direct (a lan stack already tries home first)
            out["local_last"] = True
        else:
            print(f"note: {name}: \"local_last\" ignored (it needs \"cloud_direct\": true)")
    if allowed.get("allow_training") is True:      # this person agreed that a provider may read/keep/train on their chats (router.py FREE_ROUTE_HOSTS);
        out["allow_training"] = True               # without it the router leaves Token Harbor's ":free" models out, whatever cloud_order says
    if allowed.get("cloud_mode") == "explore":  # each new conversation on another cloud model, to evaluate them (router.py)
        out["cloud_mode"] = "explore"
    if isinstance(allowed.get("explore_skip"), list):  # models left out of the explore experiment (router.py explore_skip)
        out["explore_skip"] = [n for n in allowed["explore_skip"] if isinstance(n, str)]
    if isinstance(allowed.get("cloud_order"), list):   # best first: model names from ops/model_scores.py
        out["cloud_order"] = [n for n in allowed["cloud_order"] if isinstance(n, str)]
    if isinstance(allowed.get("aux_order"), list):     # fast models first for compactions/titles (router.py AUX_FIRST); [] = cloud_order
        out["aux_order"] = [n for n in allowed["aux_order"] if isinstance(n, str)]
    rb = allowed.get("reasoning_budget")
    if isinstance(rb, int) and not isinstance(rb, bool) and (rb == 0 or 64 <= rb <= 4096):
        out["reasoning_budget"] = rb          # router.py MODEL_EXTRA: the thinking cap of nemotron-3.5-super turns (0 = send none)
    elif rb is not None:
        print(f"note: {name}: \"reasoning_budget\" ignored (an integer 64..4096, or 0)")
    dg = allowed.get("degraded_guard")      # degraded mode, layer B (patches/degraded_tool_guard.py): start_hermes.sh exports it to Hermes
    if dg in {"on", "strict"}:
        out["degraded_guard"] = dg
        hi = allowed.get("degraded_high_impact")
        if isinstance(hi, list):
            ok = [h for h in hi if isinstance(h, str) and re.fullmatch(r"(mcp:[\w*-]+|cmd:[\w .-]+|[\w-]+)", h)]
            if len(ok) != len(hi):
                print(f"note: {name}: \"degraded_high_impact\" entries ignored (tool name, mcp:SERVER, mcp:* or cmd:WORDS)")
            if ok:
                out["degraded_high_impact"] = ok
        ma = allowed.get("degraded_mcp_allow")   # the MCP tools a fallback may still use at N2 (all others are refused there)
        if isinstance(ma, list):
            ok = [m for m in ma if isinstance(m, str) and re.fullmatch(r"mcp:[\w-]+(:[\w-]+)?", m)]
            if len(ok) != len(ma):
                print(f"note: {name}: \"degraded_mcp_allow\" entries ignored (mcp:SERVER or mcp:SERVER:TOOL)")
            if ok:
                out["degraded_mcp_allow"] = ok
        elif ma is not None:
            print(f"note: {name}: \"degraded_mcp_allow\" ignored (a list of mcp:SERVER or mcp:SERVER:TOOL)")
    elif dg is not None:
        print(f"note: {name}: \"degraded_guard\" ignored (\"on\" or \"strict\")")
    if isinstance(allowed.get("zabbix"), dict) and allowed["zabbix"].get("url") and allowed["zabbix"].get("token"):
        out["zabbix"] = allowed["zabbix"]       # this stack's read-only Zabbix token (gateway zabbix); the token decides what it sees
    mq = allowed.get("maquinas")
    if isinstance(mq, dict) and mq.get("url") and isinstance(mq.get("machines"), dict) and mq["machines"]:
        out["maquinas"] = mq                    # this stack's own account on the machine-power provider (gateway maquina, /machine)
    if isinstance(allowed.get("web"), dict) and allowed["web"].get("repo") and allowed["web"].get("url"):
        out["web"] = allowed["web"]             # the person's website repo (gateway web; its deploy key lives in the container)
    ch = allowed.get("canal")
    if ch is not None:                          # the person's Telegram channel (gateway channel, pack broadcast): validated here, a bad entry is dropped and said
        title = ch.get("title") if isinstance(ch, dict) else None
        if isinstance(ch, dict) and isinstance(ch.get("chat"), str) and CANAL_CHAT.match(ch["chat"]) and isinstance(title, str) and title.strip() and len(title) <= 80 and not re.search(r"[\x00-\x1f\x7f]", title):
            out["canal"] = {"chat": ch["chat"], "title": title.strip()}
            if isinstance(ch.get("tz"), str) and re.fullmatch(r"[A-Za-z_]+(/[A-Za-z0-9_+-]+){0,2}", ch["tz"]):
                out["canal"]["tz"] = ch["tz"]
        else:
            print(f"note: {name}: \"canal\" ignored (needs chat: @ChannelName or -100..., and a title of at most 80 characters)")
    jd = allowed.get("job_decide")
    if isinstance(jd, dict) and jd.get("enabled") is True:   # the optional job scoring (jobpush.py, Gemini Decision 1); the key lives in the stack's .env
        out["job_decide"] = {"enabled": True}
        if isinstance(jd.get("drop_below"), (int, float)) and not isinstance(jd["drop_below"], bool) and 0 <= jd["drop_below"] <= 1:
            out["job_decide"]["drop_below"] = jd["drop_below"]
        if isinstance(jd.get("key_env"), str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", jd["key_env"]):
            out["job_decide"]["key_env"] = jd["key_env"]
    elif jd is not None:
        print(f"note: {name}: \"job_decide\" ignored (needs {{\"enabled\": true}})")
    cf = confirmer_build(master, name)
    if cf:
        out["confirmer"] = cf                   # the person's yes from outside the container (gateway web produccion, gateway web confirmar)
    pu = public_urls(master, allowed)
    if pu:
        out["public_urls"] = pu                 # private address -> public address, for the links in the bot's answers (public_links.py)
    # This bot's task board (gateway tasks): the block "tasks", or its older name "tareas", is written under the name the master uses, so the
    # operator moves a stack to "tasks" (and "max_chain") only once its image reads them (images before the English names read only "tareas").
    bkey = "tasks" if isinstance(allowed.get("tasks"), dict) else "tareas"
    t = allowed.get(bkey)
    if isinstance(t, dict) and t.get("url") and t.get("repo") and t.get("me"):
        out[bkey] = {k: t[k] for k in ("url", "repo", "me", "peers", "humans") if k in t}   # the token is in the stack's .env, never here
        if "accept_from" in t:                  # whose tasks this bot acts on; a value that is not a list of names means nobody (never "missing", which defaults to peers)
            out[bkey]["accept_from"] = [x for x in t["accept_from"] if isinstance(x, str)] if isinstance(t["accept_from"], list) else []
        for ck in ("max_chain", "max_cadena"):  # chain depth for this owner (max_cadena: the older name); gateway tasks clamps it to 1..5
            if isinstance(t.get(ck), int) and not isinstance(t[ck], bool):
                out[bkey][ck] = t[ck]
    return {k: v for k, v in out.items() if v or k == "reasoning_budget"}   # a reasoning_budget of 0 is a setting, not an empty value


def master_tokens(x):
    """Every service token of the master ("token", "<kind>_token"), whichever stack may use it: what a file the agent reads must not hold."""
    out = set()
    if isinstance(x, dict):
        for k, v in x.items():
            if (k == "token" or str(k).endswith("_token")) and isinstance(v, str) and len(v) >= 8:
                out.add(v)
            else:
                out |= master_tokens(v)
    elif isinstance(x, list):
        for v in x:
            out |= master_tokens(v)
    return out


def credproxy_leftovers(folder, tokens):
    """Files of the folder the agent reads (mounted as /etc/aibridge) that still hold a service token: a gateways.json.removed kept by
    --prune, a copy made by hand. gateways.json and its temporary file are left out: this sync overwrites both."""
    out = []
    for top, _dirs, files in os.walk(folder):
        for f in files:
            p = os.path.join(top, f)
            if (top == folder and f in ("gateways.json", ".gateways.json.tmp")) or not os.path.isfile(p):
                continue
            try:
                with open(p, "rb") as fh:
                    data = fh.read()
            except OSError:
                out.append(p)          # cannot be checked: the agent's uid may still be able to read it
                continue
            if any(t.encode() in data for t in tokens):
                out.append(p)
    return sorted(out)


def credproxy_write(name, cfg, tokens=()):
    """With "credproxy": true on a stack in the master, the bot's gateways.json holds no service token. ops/credproxy.py
    rewrites every url+token entry to the stack's own proxy; the real values go to <stack>/credproxy/credproxy.env (0600, read by docker
    compose only) and the nginx template (no secrets, 0644) to <stack>/credproxy/templates/. The stack's proxy token is made once and
    kept (stack.token, 0600). Returns the bot's copy. The compose side is credproxy.override.yml (the main stack:
    stacks/credproxy.user50.override.yml, its files in ~/aibridge/credproxy), added when <stack>/credproxy/credproxy.env exists."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("credproxy", os.path.join(os.path.dirname(os.path.abspath(__file__)), "credproxy.py"))
    cp = importlib.util.module_from_spec(spec); spec.loader.exec_module(cp)
    root = os.path.dirname(stack_dir(name))
    if not os.path.exists(os.path.join(root, "nonroot")):
        # an agent running as root keeps NET_RAW (Docker's default set; a cap_drop in an override loses to the cap_add of
        # hardening.override.yml) and could ARP-spoof the proxy's gateway on the shared bridge and read the real tokens it sends in clear
        # http: the proxy only protects a stack whose agent runs unprivileged (ops/stack_nonroot.sh on)
        raise ValueError("credproxy needs the stack's agent unprivileged first (ops/stack_nonroot.sh on); nothing written")
    cpd = os.path.join(root, "credproxy")
    os.makedirs(os.path.join(cpd, "templates"), mode=0o755, exist_ok=True)
    tokf = os.path.join(cpd, "stack.token")
    try:
        token = open(tokf).read().strip()
    except OSError:
        token = ""
    if not cp.SAFE_TOKEN.match(token or ""):
        token = cp.new_token()
        fd = os.open(tokf + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(token + "\n")
        os.replace(tokf + ".tmp", tokf)
    agent, routes = cp.split(cfg, token)
    left = cp.leftover_secrets(agent)
    if left:
        raise ValueError(f"credproxy cannot carry {', '.join(left)} (only url+token entries): the bot's copy would still hold it; nothing written")
    old = credproxy_leftovers(stack_dir(name), set(tokens) | {r["token"] for r in routes})
    if old:
        raise ValueError(f"credproxy: the agent reads {stack_dir(name)}/ and these files there hold a service token (or cannot be read): "
                         f"{', '.join(old)}. Move them out of that folder, then sync again; nothing written")
    if name == "user50":
        credproxy_main_checks(routes)
        if any(e.get("name") in cfg.get("gates", {}) for k in ("stt", "tts") for e in cfg.get(k, [])):
            print(f"note: {name}: with credproxy the web page's voice cannot start a stopped speech service of a GPU host: its voice-proxy "
                  "reads the bot's copy and is not on the proxy's network")
    envp = os.path.join(cpd, "credproxy.env")
    before = _digest(envp, os.path.join(cpd, "templates", "default.conf.template"))
    fd = os.open(envp + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(cp.env_file(routes, token))
    os.replace(envp + ".tmp", envp)
    tpl = os.path.join(cpd, "templates", "default.conf.template")
    with open(tpl + ".tmp", "w") as f:
        f.write(cp.template(routes))
    os.chmod(tpl + ".tmp", 0o644)
    os.replace(tpl + ".tmp", tpl)
    if name == "user50":   # host-side tools (ops/opschat.py) cannot reach the proxy: the real entries, for them only, mounted nowhere
        hostp = os.path.join(cpd, "host.gateways.json")
        fd = os.open(hostp + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(cfg, f, indent=1)
        os.replace(hostp + ".tmp", hostp)
    print(f"{name}: credproxy: {len(routes)} route(s); the bot's copy holds no service token")
    if _digest(envp, tpl) != before:
        _credproxy_restart(name)
    return agent


FW_SCRIPT = "/usr/local/sbin/docker-user-fw.sh"   # the installed copy of docker-user-fw.sh (root's, world-readable)


def credproxy_main_checks(routes):
    """What only the main stack can get wrong. Its proxy sits on a network of its own (its default network is shared with other
    containers), so it cannot reach a service by container name (nginx would not even start), the host firewall has to let that
    network out (an installed docker-user-fw.sh older than the proxy drops all of it), and an agent already running outside that network
    must not be handed addresses it cannot reach (the main stack is usually awake)."""
    for r in routes:
        host = urllib.parse.urlparse(r["url"]).hostname or ""
        if "." not in host and host != "gpu-desktop":   # gpu-desktop: an extra_hosts name the proxy has too
            raise ValueError(f"credproxy: {r['where']} is reached by the container name {host!r}, which the main stack's proxy cannot "
                             "resolve (it has its own network): use a LAN address; nothing written")
    try:
        with open(os.environ.get("AIBRIDGE_FW_SCRIPT", FW_SCRIPT)) as f:
            old = "CREDPROXY_SUBNET" not in f.read()
    except OSError:
        old = False                                      # no firewall script on this host: nothing to drop the proxy's traffic
    if old:
        raise ValueError("credproxy: the installed docker-user-fw.sh does not let the proxy's network out: install the current one "
                         "and run it (as root, see its header), then sync again; nothing written")
    if _main_agent_without_proxy():
        raise ValueError("credproxy: aibridge-hermes-agent is running outside the proxy's network, so it would lose every service until "
                         "recreated: when nobody is using it, touch ops/wake/user50.hold and docker stop -t 60 aibridge-hermes-agent, sync, "
                         "ops/recreate_hermes.sh user50, remove the hold; nothing written")
    # not something the proxy can close: the agent's resolve-host shell key reaches an account that reads that host's gate token
    if any(r["where"].startswith("gates.") for r in routes) and os.path.isfile(os.path.join("hermes-ssh-keys", "id_ed25519")):
        print("note: user50: credproxy does not cover the resolve-host shell key (hermes-ssh-keys/id_ed25519): on a GPU host set up with "
              "the resolve-mcp account that shell reads gate.env, which holds that host's GATE_TOKEN (gpu-host/resolve_mcp/README.md)")


def _main_agent_without_proxy():
    """True when the main stack's agent is running and not attached to the proxy's network. No container, or no docker here: False."""
    import subprocess
    try:
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}} {{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}",
                            "aibridge-hermes-agent"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    words = r.stdout.split()
    return r.returncode == 0 and words[:1] == ["true"] and not any(w.endswith("_credproxy") for w in words[1:])


def _digest(*paths):
    import hashlib
    h = hashlib.sha256()
    for p in paths:
        try:
            h.update(open(p, "rb").read())
        except OSError:
            h.update(b"-")
    return h.hexdigest()


def credproxy_container(name):
    """The proxy's container name: compose project "guest-<g>" for a guest, "stack-<name>" for a stack (ops/recreate_hermes.sh);
    the main stack names its containers itself."""
    if name == "user50":
        return "aibridge-credproxy"
    return ("guest-" + name[len(GUEST_PREFIX):] if name.startswith(GUEST_PREFIX) else "stack-" + name) + "-credproxy-1"


def credproxy_compose(name):
    """The docker compose argv that owns this stack's proxy, built like ops/recreate_hermes.sh (project, files, env file)."""
    if name.startswith(GUEST_PREFIX):
        g = name[len(GUEST_PREFIX):]
        argv = ["docker", "compose", "-p", "guest-" + g, "-f", "guests/docker-compose.guest.yml", "--env-file", f"guests/{g}/.env"]
        if os.path.exists(f"guests/{g}/nonroot"):
            argv += ["-f", "guests/nonroot.override.yml"]
        return argv + ["-f", "guests/credproxy.override.yml"]
    if name == "user50":
        argv = ["docker", "compose", "-f", "docker-compose.yml"]
        if os.path.exists("docker-compose.override.yml"):     # this host's own settings: -f stops compose from picking it up by itself
            argv += ["-f", "docker-compose.override.yml"]
        if os.path.exists("nonroot"):
            argv += ["-f", "stacks/nonroot.user50.override.yml"]
        return argv + ["-f", "stacks/credproxy.user50.override.yml"]
    argv = ["docker", "compose", "-p", "stack-" + name, "-f", "stacks/docker-compose.stack.yml", "-f", "stacks/hardening.override.yml",
            "--env-file", f"stacks/{name}/.env"]
    if os.path.exists(f"stacks/{name}/nonroot"):
        argv += ["-f", "stacks/nonroot.override.yml"]
    return argv + ["-f", "stacks/credproxy.override.yml"]


def _credproxy_restart(name):
    """nginx reads its env and template only when the container is CREATED (a `docker restart` keeps the old env: a new route's variable
    would be missing and nginx would loop on "unknown variable"), while the bot reads its copy at every call: when they changed, the proxy
    is recreated at once (`up -d --no-deps --force-recreate credproxy`, a second of 502 at most), so the two never point at different
    upstreams. No container yet: the stack's next recreate (ops/recreate_hermes.sh) creates it; until then the bot's GPU calls fail."""
    import subprocess
    c = credproxy_container(name)
    try:
        if subprocess.run(["docker", "inspect", "-f", "{{.Id}}", c], capture_output=True, timeout=20).returncode != 0:
            print(f"note: {name}: no proxy container {c} yet: recreate the stack now (ops/recreate_hermes.sh {name.replace(GUEST_PREFIX, 'guest-')}) "
                  "or its GPU calls fail")
            return
        r = subprocess.run(credproxy_compose(name) + ["up", "-d", "--no-deps", "--force-recreate", "credproxy"], capture_output=True,
                           text=True, timeout=120)
        print(f"{name}: credproxy recreated with the new routes" if r.returncode == 0
              else f"note: {name}: recreating {c} failed: {r.stderr.strip()[-200:]}")
    except (OSError, subprocess.SubprocessError) as e:
        print(f"note: {name}: could not recreate {c} ({type(e).__name__}): run ops/recreate_hermes.sh for it")


def credproxy_off(name):
    """A stack no longer marked "credproxy": its real tokens must not stay in credproxy.env, and the recreate scripts add the proxy while
    that file exists: the folder is moved aside (kept, one rename from undone) and the stack's next recreate runs without the proxy."""
    import time
    cpd = os.path.join(os.path.dirname(stack_dir(name)), "credproxy")
    if os.path.exists(os.path.join(cpd, "credproxy.env")):
        dst = cpd + ".off-" + time.strftime("%Y%m%d-%H%M%S")
        os.replace(cpd, dst)
        print(f"{name}: credproxy off: {cpd} moved to {dst}; recreate the stack to drop the proxy container")


def summary(cfg):
    """Host names per gateway; the voice settings (tts_voice, tts_voices), cloud_direct, cloud_mode and cloud_order are plain values, not host lists. The Zabbix token
    and the machine-power account are never shown (only the machine aliases)."""
    return {k: ("focus " + str(v.get("group", "-")) if k == "zabbix" else "gate " + ",".join(sorted(v)) if k == "gates" else "lugar " + ",".join(sorted(v)) if k == "lugares" else "desk" if k == "escritorio" else "desks " + ",".join(e.get("name", "?") for e in v) if k == "escritorios" else "site" if k == "web" else "channel " + str(v.get("title")) if k == "canal" else "board as " + str(v.get("me")) if k in ("tasks", "tareas") else "confirmer as " + str(v.get("person")) if k == "confirmer" else
                "machines " + ",".join(sorted(v.get("machines", {}))) if k == "maquinas" else "%d mapped" % len(v) if k == "public_urls" else [h["name"] for h in v] if isinstance(v, list) and v and isinstance(v[0], dict) else v) for k, v in cfg.items()}


def stale_files(master):
    """gateways.json files of stacks that are no longer in the master list (their gateways must not stay reachable)."""
    cands = [os.path.join("gateways-user50", "gateways.json")] if "user50" not in master.get("stacks", {}) else []
    for d in sorted(glob.glob(os.path.join("stacks", "*", "gateways"))):
        if os.path.basename(os.path.dirname(d)) not in master.get("stacks", {}):
            cands.append(os.path.join(d, "gateways.json"))
    for d in sorted(glob.glob(os.path.join("guests", "*", "gateways"))):
        if GUEST_PREFIX + os.path.basename(os.path.dirname(d)) not in master.get("stacks", {}):
            cands.append(os.path.join(d, "gateways.json"))
    return [p for p in cands if os.path.isfile(p)]


def main():
    master = json.load(open(MASTER))
    check = "--check" in sys.argv
    rc = 0
    for name in master.get("stacks", {}):
        try:
            cfg = build(master, name)
            if name != "user50" and any(cfg.get(k) for k in ("transcode", "stt", "tts", "image", "gates")):
                print(f"note: {name} is a guest network; its GPU hosts and their wake_url need a GUEST_PINHOLES line each "
                      "(operator: sudo aibridge-pinhole add SUBNET IP PORT); after_batch ingress.reach lists the missing ones")
            if name.startswith(GUEST_PREFIX) and cfg.get("confirmer"):
                print(f"note: {name}: a guest reaches the confirmer only through a GUEST_PINHOLES line \"<guest subnet> <confirmer ip> <port>\"")
            if name.startswith(GUEST_PREFIX) and not os.path.isdir(os.path.dirname(stack_dir(name))):
                raise FileNotFoundError(f"no guest folder {os.path.dirname(stack_dir(name))} (ops/provision_guest.sh makes it)")
            if name.startswith(GUEST_PREFIX) and master["stacks"][name].get("voice"):
                print(f"note: {name}: \"voice\" ignored, a guest has no voice container (its Telegram voice notes use the \"gpu\" hosts' stt/tts)")
            if check:
                print(name, json.dumps(summary(cfg)))
                continue
            if master["stacks"][name].get("voice") and not name.startswith(GUEST_PREFIX):
                vcfg = voice_build(master, name)
                vd = os.path.join("stacks", name, "voice")
                os.makedirs(vd, exist_ok=True)
                voice_write(os.path.join(vd, "gateways.json"), vcfg)
                print(f"{name} voice: " + ", ".join(f"{k}={[h['name'] for h in v]}" for k, v in vcfg.items())
                      + " (reached through the stack's own voice container; no firewall line needed)")
            elif not name.startswith(GUEST_PREFIX):
                voice_revoke(os.path.join("stacks", name, "voice", "gateways.json"))
            d = stack_dir(name)
            os.makedirs(d, exist_ok=True)
            if master["stacks"][name].get("credproxy") is True:
                cfg = credproxy_write(name, cfg, master_tokens(master))
            else:
                credproxy_off(name)
            tmp = os.path.join(d, ".gateways.json.tmp")
            with open(tmp, "w") as f:
                json.dump(cfg, f, indent=1)
            os.chmod(tmp, 0o644)
            os.replace(tmp, os.path.join(d, "gateways.json"))
            print(f"{name}: " + (", ".join(f"{k}={v}" for k, v in summary(cfg).items()) or "no gateways"))
        except Exception as e:      # a bad host entry or an unwritable directory must not skip the other stacks
            print(f"{name}: FAILED ({type(e).__name__}: {e})", file=sys.stderr)
            rc = 1
    stale = stale_files(master)
    if stale and (not master.get("stacks") or "--prune" not in sys.argv):
        # A half-edited master (empty "stacks", a typo in a name) must not cut live stacks off their hosts: removing
        # a stack's gateways takes an explicit --prune, and is refused while the master lists no stack at all.
        why = "the master lists no stacks" if not master.get("stacks") else "run with --prune to remove them"
        for p in stale:
            print(f"kept {p}: stack not in the master list ({why})")
        stale = []
    if "--prune" in sys.argv and master.get("stacks") and not check:   # a removed stack's voice file keeps no gate token either
        for p in glob.glob(os.path.join("stacks", "*", "voice", "gateways.json")):
            if p.split(os.sep)[1] not in master["stacks"]:
                voice_revoke(p)
    for p in stale:
        try:
            if check:
                print(f"would remove {p} (stack not in the master list)")
            else:
                os.replace(p, p + ".removed")     # kept beside it, so a mistake is one rename away from undone
                print(f"removed {p} (stack not in the master list; old file kept as {os.path.basename(p)}.removed)")
        except OSError as e:
            print(f"{p}: FAILED ({type(e).__name__}: {e})", file=sys.stderr)
            rc = 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
