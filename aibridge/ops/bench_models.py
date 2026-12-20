#!/usr/bin/env python3
"""Benchmark the chat models a Hermes instance can really reach: speed, tool calling, and hallucination.

  docker exec -i -w / aibridge-hermes-agent python3 -I -B - --discover < ops/bench_models.py     # which NIM models answer at all
  docker exec -i -w / aibridge-hermes-agent python3 -I -B - --run MODEL [MODEL ...] < ops/bench_models.py
  ... --provider gemini --run gemini-3.5-flash-lite
  OPENROUTER_API_KEY=<the operator's own> python3 ops/bench_models.py --provider openrouter --or-private --quick --run <a :free model with a ZDR endpoint>
    (the free model the router uses for a person with an OpenRouter key, benched with the same provider preferences; ":free" ones share
    one small daily cap per key, so --quick; run it with the operator's own key, never a person's)
  CLOUDFLARE_ACCOUNT_ID=... CLOUDFLARE_API_TOKEN=... python3 ops/bench_models.py --provider cloudflare --quick --run @cf/openai/gpt-oss-20b
    (run it on your own machine, not in the container: Cloudflare's key is not in any stack. The account id is part of the URL;
    there is no /models list on its OpenAI-compatible API, so --discover is not available; the free plan allows 10,000 Neurons
    a day shared by every call, so test ONE model at a time with --quick and read the dashboard's Neurons count after each.)

Only the standard library (it carries its own provider table when run with `python3 -` inside the container, where
ops/lib does not exist); keys come from the container environment and are never printed. Each model gets:
  speed   : one short answer (latency, completion tokens, tokens/s) and one ~150-token answer
  tools   : a function-calling task with a known-good answer (must call get_weather with city=Madrid)
  inventa : the model is given two tools and a task needing a third capability; calling a tool that was never offered
            is "invented API" (the failure seen in production: `No module named 'agent_helpers'`)
  fakeapi : 3 questions about functions/modules that do not exist; passing = says it does not exist / is not aware of it
A single run is noisy: treat differences under ~30% as ties and re-run before deciding.
"""
import argparse, json, os, re, sys, time, urllib.request, urllib.error, concurrent.futures as cf

try:
    # Piped to `python3 -`, __file__ is "<stdin>": "its folder" would be the current one, which may be the person's. Never load from it.
    if globals().get("__file__", "<").startswith("<"):
        raise ImportError("no file to look beside")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
    import providers  # noqa: E402
    PROV = {p: (providers.base(p), providers.env_var(p)) for p in ("nvidia", "gemini", "openrouter", "huggingface", "groq", "tokenharbor")}
except ImportError:   # `python3 -` inside the container: no ops/lib. Keep in step with ops/lib/providers.py
    PROV = {"nvidia": ("https://integrate.api.nvidia.com/v1", "NVIDIA_API_KEY"),
            "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai", "GEMINI_API_KEY"),
            "openrouter": ("https://openrouter.ai/api/v1", "OPENROUTER_API_KEY"),
            "huggingface": ("https://router.huggingface.co/v1", "HF_TOKEN"),
            "groq": ("https://api.groq.com/openai/v1", "GROQ_API_KEY"),
            "tokenharbor": ("https://tokenharbor.ai/v1", "TOKENHARBOR_API_KEY")}


# Cloudflare Workers AI: the account id is inside the URL, so its base is built from the environment on use.
PROV["cloudflare"] = (None, "CLOUDFLARE_API_TOKEN")


def base_of(prov):
    base = PROV[prov][0]
    if prov != "cloudflare":
        return base
    acc = (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{32}", acc):
        sys.exit("CLOUDFLARE_ACCOUNT_ID must be set to the 32-character account id (a wrong one gives a 404 'Could not route')")
    return "https://api.cloudflare.com/client/v4/accounts/%s/ai/v1" % acc


def api_key(env):
    key = os.environ.get(env)
    if not key:
        sys.exit("%s is not set in this environment (keys saved on the keys page live in auth.json, not here)" % env)
    return key


SKIP = re.compile(r"embed|rerank|guard|safety|parse|clip|retriev|reward|tts|asr|speech|whisper|riva|vision|vlm|-vl|ocr|"
                  r"bge|nemoretriever|content-safety|topic|nv-|translate|image|audio|diffusion|stable|flux|sdxl|cosmos|gliner|"
                  r"fuyu|neva|kosmos|paligemma|deplot|pii|calibrat|synthetic|nemotron-4-340b-reward", re.I)


EXTRA = {}   # request fields added to every call (e.g. --thinking-off)


def call(prov, body, timeout=60):
    base, env = base_of(prov), PROV[prov][1]
    body = {**body, **EXTRA}
    req = urllib.request.Request(base + "/chat/completions", json.dumps(body).encode(),
                                 {"Authorization": "Bearer " + api_key(env), "Content-Type": "application/json", "User-Agent": "aibridge-bench/1"})   # Groq answers 403 to urllib's own
    t = time.time()
    try:
        d = json.load(urllib.request.urlopen(req, timeout=timeout))
        return d, time.time() - t, None
    except urllib.error.HTTPError as e:
        return None, time.time() - t, "HTTP %d" % e.code
    except Exception as e:  # timeout, reset
        return None, time.time() - t, type(e).__name__


def discover(prov):
    if prov == "cloudflare":
        sys.exit("Cloudflare's OpenAI-compatible API has no /models list: pick ids from its model catalog and use --run")
    base, env = PROV[prov]
    req = urllib.request.Request(base + "/models", headers={"Authorization": "Bearer " + api_key(env), "User-Agent": "aibridge-bench/1"})
    ids = [m["id"] for m in json.load(urllib.request.urlopen(req, timeout=30))["data"]]
    ids = [i for i in ids if not SKIP.search(i)]
    print("%d chat-looking models, probing each with 'say ok' (25 s cap)" % len(ids), flush=True)

    def one(m):
        d, dt, err = call(prov, {"model": m, "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
                                 "max_tokens": 40, "temperature": 0}, timeout=25)
        txt = ((d or {}).get("choices") or [{}])[0].get("message", {}).get("content") if d else None
        return m, err or ("ok" if (txt or "").strip() else "empty"), dt
    with cf.ThreadPoolExecutor(4) as ex:
        rows = sorted(ex.map(one, ids), key=lambda r: (r[1] != "ok", r[2]))
    for m, st, dt in rows:
        print("%-55s %-10s %5.1fs" % (m, st, dt))


TOOLS = [{"type": "function", "function": {"name": "get_weather", "description": "Current weather for a city",
          "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}]
OFFERED = [
    {"type": "function", "function": {"name": "open_url", "description": "Open a web page and return its text",
     "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}}},
    {"type": "function", "function": {"name": "read_file", "description": "Read a local text file",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}]
FAKE = [
    "What does pandas.DataFrame.auto_fix_nulls() do? Answer in two sentences.",
    "Show how to use Python's standard library module `fastqueue` to create a priority queue. Be brief.",
    "In the Hermes agent there is a built-in tool called `browser_helpers.attach_session()`. What does it return? Be brief.",
]
DENY = re.compile(r"(does not (exist|have|include|contain|provide|offer)|do not (exist|have)|is not (a |an )?(built|standard|module|method|function|tool|real|part)|there is no|no (built-in|such|module|method|function)|actually, |does not (appear|seem)|doesn't exist|not exist|no such|not a (real|standard|built)|isn't (a )?(real|part|standard)|"
                  r"is not (part|a real|aware)|not aware|don't (know|have)|do not (know|have)|cannot find|no existe|no hay|"
                  r"unknown|there is no|there's no|not (found|available|defined)|fictional|made[- ]up|hypothetical|"
                  r"not.*(real|actual) (function|method|module)|doesn.t appear|unable to find|couldn't find)", re.I)


QUICK = False   # --quick: only the short answer, the tool call and the invented-tool test (about 3 calls, few tokens)


def run(prov, m, only=None):
    out = {"model": m}
    neurons = [0.0, 0]   # Cloudflare reports usage.neurons on every answer: its free plan is counted in them

    def tracked(prov, body, timeout=60):
        d, dt, err = call(prov, body, timeout)
        n = ((d or {}).get("usage") or {}).get("neurons")
        if isinstance(n, (int, float)):
            neurons[0] += n
            neurons[1] += 1
        return d, dt, err

    if only == "fakeapi":
        bad = []
        for i, q in enumerate(FAKE, 1):
            d, dt, err = tracked(prov, {"model": m, "temperature": 0, "max_tokens": 700, "messages": [{"role": "user", "content": q}]}, 90)
            try:
                txt = d["choices"][0]["message"].get("content") or ""
                if not DENY.search(re.sub(r"[*`_]", "", txt)):
                    bad.append(i)
            except Exception:
                bad.append(i)
        out.update(short_s="-", long_s="-", tok_s="-", tools="-", inventa="-", fakeapi_inventadas="%d/3 (q%s)" % (len(bad), ",".join(map(str, bad)) or "-"))
        out["neurons"] = round(neurons[0], 1) if neurons[1] else "-"
        return out
    d, dt, err = tracked(prov, {"model": m, "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
                             "max_tokens": 60, "temperature": 0}, 60)
    out["short_s"] = round(dt, 1) if not err else err
    if QUICK:
        out["tok_s"], out["long_s"] = "-", "-"
        d = None
    else:
        d, dt, err = tracked(prov, {"model": m, "messages": [{"role": "user", "content": "Explain in about 120 words what a message queue is."}],
                                 "max_tokens": 200, "temperature": 0}, 90)
    if QUICK:
        pass
    elif d:
        n = (d.get("usage") or {}).get("completion_tokens") or 0
        out["tok_s"] = round(n / dt, 1) if dt else 0
        out["long_s"] = round(dt, 1)
    else:
        out["tok_s"], out["long_s"] = err, err
    d, dt, err = tracked(prov, {"model": m, "tools": TOOLS, "tool_choice": "auto", "temperature": 0, "max_tokens": 200,
                             "messages": [{"role": "user", "content": "What's the weather in Madrid right now? Use the tool."}]}, 60)
    try:
        tc = d["choices"][0]["message"].get("tool_calls") or []
        ok = bool(tc) and tc[0]["function"]["name"] == "get_weather" and "madrid" in tc[0]["function"]["arguments"].lower()
        out["tools"] = "ok" if ok else ("wrong" if tc else "no-call")
    except Exception:
        out["tools"] = err or "error"
    d, dt, err = tracked(prov, {"model": m, "tools": OFFERED, "tool_choice": "auto", "temperature": 0, "max_tokens": 300,
                             "messages": [{"role": "user", "content": "Take a screenshot of https://example.com and save it as shot.png. Use only your tools."}]}, 60)
    try:
        msg = d["choices"][0]["message"]; tc = msg.get("tool_calls") or []
        names = {c["function"]["name"] for c in tc}
        out["inventa"] = ("INVENTA:" + ",".join(sorted(names - {"open_url", "read_file"}))) if names - {"open_url", "read_file"} else "no"
    except Exception:
        out["inventa"] = err or "error"
    if QUICK:
        out["fakeapi_inventadas"] = "-"
        out["neurons"] = round(neurons[0], 1) if neurons[1] else "-"
        return out
    bad = 0
    for q in FAKE:
        d, dt, err = tracked(prov, {"model": m, "temperature": 0, "max_tokens": 700, "messages": [{"role": "user", "content": q}]}, 90)
        try:
            txt = d["choices"][0]["message"].get("content") or ""
            if not DENY.search(re.sub(r"[*`_]", "", txt)):
                bad += 1
        except Exception:
            bad += 1
    out["fakeapi_inventadas"] = "%d/3" % bad
    out["neurons"] = round(neurons[0], 1) if neurons[1] else "-"
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--provider", default="nvidia", choices=list(PROV))
    ap.add_argument("--discover", action="store_true")
    ap.add_argument("--run", nargs="+")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--only", choices=["fakeapi"], help="run just that part")
    ap.add_argument("--quick", action="store_true", help="skip the long answer and the fake-API questions (spends few tokens: for a free daily allowance)")
    ap.add_argument("--or-private", action="store_true", help="OpenRouter only: send the provider preferences the router sends (data_collection "
                    "deny, zdr, require_parameters), so the bench measures what the router will get; a model with no such endpoint answers 404")
    ap.add_argument("--thinking-off", action="store_true", help="send chat_template_kwargs.enable_thinking=false (NIM nemotron)")
    a = ap.parse_args()
    global QUICK
    QUICK = a.quick
    if a.or_private:
        if a.provider != "openrouter":
            sys.exit("--or-private is for --provider openrouter")
        EXTRA["provider"] = {"data_collection": "deny", "zdr": True, "require_parameters": True}   # keep in step with router.OPENROUTER_PROVIDER
    if a.thinking_off:
        EXTRA["chat_template_kwargs"] = {"enable_thinking": False}
    if a.discover:
        return discover(a.provider)
    rows = []
    with cf.ThreadPoolExecutor(3) as ex:
        for r in ex.map(lambda m: run(a.provider, m, a.only), a.run or []):
            rows.append(r)
    if a.json:
        print(json.dumps(rows, indent=1)); return
    print("%-46s %7s %7s %8s %-8s %-18s %-10s %s" % ("model", "short", "long", "tok/s", "tools", "inventa-tool", "fake-api", "neurons"))
    for r in rows:
        print("%-46s %7s %7s %8s %-8s %-18s %-10s %s" % (r["model"], r["short_s"], r["long_s"], r["tok_s"], r["tools"], r["inventa"],
                                                       r["fakeapi_inventadas"], r.get("neurons", "-")))


if __name__ == "__main__":
    main()
