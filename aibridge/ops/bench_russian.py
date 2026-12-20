#!/usr/bin/env python3
"""Benchmark the router's cloud models on Russian text: which one writes clean Russian.

  docker exec -i -w / aibridge-hermes-agent python3 -I -B - [--runs 2] [--only NAME ...] [--trials] [--max-tokens N] [--out FILE] < ops/bench_russian.py

The prompts come from the language packs installed in that container (aibridge_lang.py and locales/; $AIBRIDGE_LOCALES_DIR points at
another copy of locales/).

Run it in the operator's own container (the keys come from its environment, never printed; a person's key is never used). Only the
standard library. Every model of the router's CANDIDATES gets the same eight Russian prompts (chat, explanation, summary of an English
posting, a short letter, a translation from Spanish, a list, a correction, a plain explanation), --runs times each. The prompts are
invented, they hold nothing about anyone.

What is counted needs no judge (a human reads the saved answers for grammar and tone):
  cyr    share of the letters of the answer that are Cyrillic (a Russian answer should be near 100 %, minus names and terms)
  fused  words that mix Cyrillic and Latin letters with no hyphen or apostrophe (a Latin tail glued to a Cyrillic letter: the failure a
         person saw in a Russian chat), per 1000 words. A Latin abbreviation joined by a hyphen to a Russian word is not counted.
  odd    letters of a script nobody here writes (CJK, kana, Hangul, Arabic, Hebrew, Indic), the router's own ODD_SCRIPT
  fail   calls that failed, or ended by the token limit, or came back empty
  s      median seconds of a call
The answers go to --out (default /tmp/bench-russian.json) so a person who reads Russian can judge the two or three best.
A single run is noisy: treat small differences as ties and look at fused and odd over all answers, not at one.
"""
import argparse, importlib.util, json, os, re, statistics, sys, time, urllib.request, urllib.error, concurrent.futures as cf


class _NoPacks:
    """Stands in for aibridge_lang where it is not installed: there are no prompts to send."""
    data = staticmethod(lambda area, code: {})


def _lang_module():
    """aibridge_lang.py with locales/: in the repository, else where the image installs it. Piped to `python3 -`, __file__ is
    "<stdin>": "beside it" would be the current folder, which may be the person's, so only the installed one is used then."""
    places = ["/usr/local/lib/aibridge/aibridge_lang.py"]
    if not globals().get("__file__", "<").startswith("<"):
        places.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "aibridge_lang.py"))
    for path in places:
        if os.path.isfile(path):
            try:
                spec = importlib.util.spec_from_file_location("aibridge_lang", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
            except Exception as exc:
                print(f"bench_russian: cannot load {path} ({type(exc).__name__})", file=sys.stderr)
    return _NoPacks()


L = _lang_module()

# Keep in step with router.CANDIDATES (a selftest compares the two): (name, base url, model id, key variable)
MODELS = [
    ("NVIDIA nemotron-3.5-super", "https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3.5-super-vl-120b-a12b", "NVIDIA_API_KEY"),
    ("Token Harbor deepseek-v4.1-flash", "https://tokenharbor.ai/v1", "deepseek-v4.1-flash:free", "TOKENHARBOR_API_KEY"),
    ("Gemini flash-lite", "https://generativelanguage.googleapis.com/v1beta/openai", "gemini-3.5-flash-lite", "GEMINI_API_KEY"),
    ("NVIDIA nemotron-3-ultra", "https://integrate.api.nvidia.com/v1", "nvidia/nemotron-3-ultra-550b-a55b", "NVIDIA_API_KEY"),
    ("Token Harbor mimo-v2.6-flash", "https://tokenharbor.ai/v1", "mimo-v2.6-flash:free", "TOKENHARBOR_API_KEY"),
    ("Token Harbor deepseek-v4-flash", "https://tokenharbor.ai/v1", "deepseek-v4-flash:free", "TOKENHARBOR_API_KEY"),
]
# Providers under study: NOT in the router, so the selftest leaves them out. --trials adds them.
# Each needs the operator's OWN key of that provider; Cloudflare also CLOUDFLARE_ACCOUNT_ID (a text request spends part of the daily
# Neurons that images use: run it with --runs 1).
TRIALS = [
    ("Z.ai glm-4.7-flash", "https://api.z.ai/api/paas/v4", "glm-4.7-flash", "ZAI_API_KEY"),
    ("Groq gpt-oss-120b", "https://api.groq.com/openai/v1", "openai/gpt-oss-120b", "GROQ_API_KEY"),
    ("Groq gpt-oss-20b", "https://api.groq.com/openai/v1", "openai/gpt-oss-20b", "GROQ_API_KEY"),
    ("Cloudflare glm-4.7-flash", "https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1", "@cf/zai-org/glm-4.7-flash", "CLOUDFLARE_API_TOKEN"),
]

# What production sends extra, by name (router.MODEL_EXTRA / REASONING_BUDGET): thinking on with a cap for nemotron-3.5-super
EXTRA = {"NVIDIA nemotron-3.5-super": {"chat_template_kwargs": {"enable_thinking": True, "reasoning_budget": 512}}}

# The eight prompts are data of the Russian language pack (locales/ru/ops.bench_russian.data.json; en/ holds them in English to read).
PROMPTS = L.data("ops.bench_russian", "ru").get("prompts") or []

CYR = re.compile("[Ѐ-ӿ]")
LAT = re.compile("[A-Za-z]")
ODD = re.compile("[֐-ۿऀ-๿぀-ヿ㐀-䶿一-鿿가-힯]")   # router.ODD_SCRIPT
WORD = re.compile(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*")
FENCE = re.compile(r"```.*?(```|$)", re.S)
URL = re.compile(r"https?://\S+|\b\S+@\S+\.\S+")


def measure(text):
    """(Cyrillic letters, all Latin+Cyrillic letters, words, fused words, odd-script letters) of an answer, code blocks and links left out."""
    t = URL.sub(" ", FENCE.sub(" ", text or ""))
    cyr, lat = len(CYR.findall(t)), len(LAT.findall(t))
    words = WORD.findall(t)
    fused = [w for w in words if CYR.search(w) and LAT.search(w) and not re.search(r"[-'’]", w)]
    return cyr, cyr + lat, len(words), fused, len(ODD.findall(t))


def key_of(name):
    """The key as the router reads it: the line in the stack's .env (HERMES_HOME/.env) wins over the process environment, which is fixed when
    the container starts (a key saved later by `gateway services save` is only in the file)."""
    try:
        with open(os.path.join(os.environ.get("HERMES_HOME", "/root/.hermes"), ".env"), encoding="utf-8") as f:
            for ln in f:
                k, _, v = ln.rstrip("\n").partition("=")
                if k == name and v.strip().strip("'\""):
                    return v.strip().strip("'\"")
    except OSError:
        pass
    return os.environ.get(name)


MAX_TOKENS = 900   # --max-tokens: a model that thinks first (GLM, gpt-oss) can spend all of 900 on reasoning and answer nothing


def ask(model, prompt, timeout=120):
    name, base, mid, env = model
    key = key_of(env)
    if not key:
        return None, 0.0, "no key"
    body = {"model": mid, "messages": [{"role": "user", "content": prompt}], "max_tokens": MAX_TOKENS, "temperature": 0.3}
    body.update(EXTRA.get(name, {}))
    base = re.sub(r"\{(\w+)\}", lambda m: re.sub(r"[^0-9A-Za-z_-]", "", os.environ.get(m.group(1), "")), base)
    req = urllib.request.Request(base + "/chat/completions", json.dumps(body).encode(),
                                 {"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "aibridge-bench/1"})   # Groq answers 403 to urllib's own
    t = time.time()
    try:
        d = json.load(urllib.request.urlopen(req, timeout=timeout))
        c = d["choices"][0]
        return {"text": (c.get("message") or {}).get("content") or "", "finish": c.get("finish_reason")}, time.time() - t, None
    except urllib.error.HTTPError as e:
        return None, time.time() - t, "HTTP %d" % e.code
    except Exception as e:   # timeout, reset, a body that is not what we expect
        return None, time.time() - t, type(e).__name__


def bench(model, runs):
    out = {"model": model[0], "answers": [], "errors": []}
    jobs = [(i, r, p) for r in range(runs) for i, p in enumerate(PROMPTS)]
    for i, r, p in jobs:
        a, secs, err = ask(model, p)
        if err or a is None:
            out["errors"].append({"prompt": i, "run": r, "error": err})
            continue
        out["answers"].append({"prompt": i, "run": r, "secs": round(secs, 1), "finish": a["finish"], "text": a["text"]})
    return out


def summary(res):
    ans = res["answers"]
    cyr = sum(measure(a["text"])[0] for a in ans)
    letters = sum(measure(a["text"])[1] for a in ans)
    words = sum(measure(a["text"])[2] for a in ans)
    fused = [w for a in ans for w in measure(a["text"])[3]]
    odd = sum(measure(a["text"])[4] for a in ans)
    bad = len(res["errors"]) + sum(1 for a in ans if a["finish"] == "length" or not a["text"].strip())
    return {"model": res["model"], "answers": len(ans), "cyr": round(100.0 * cyr / letters, 1) if letters else 0.0,
            "fused_per_1000w": round(1000.0 * len(fused) / words, 1) if words else 0.0, "fused_examples": sorted(set(fused))[:6],
            "odd_letters": odd, "fail": bad, "median_s": round(statistics.median([a["secs"] for a in ans]), 1) if ans else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--only", nargs="+", help="part of a model name (case-insensitive); default: every model with a key here")
    ap.add_argument("--out", default="/tmp/bench-russian.json")
    ap.add_argument("--max-tokens", type=int, default=900)
    ap.add_argument("--trials", action="store_true", help="also the providers under study (TRIALS: Z.ai, Groq, Cloudflare)")
    a = ap.parse_args()
    if not PROMPTS:
        print("bench_russian: no Russian prompts here (locales/ru/ops.bench_russian.data.json): run it in a container whose image has "
              "that language pack, or set AIBRIDGE_LOCALES_DIR", file=sys.stderr)
        return 2
    global MAX_TOKENS
    MAX_TOKENS = a.max_tokens
    allm = MODELS + (TRIALS if a.trials else [])
    models = [m for m in allm if key_of(m[3]) and (not a.only or any(o.lower() in m[0].lower() for o in a.only))]
    for m in allm:
        if m not in models and not a.only:
            print("skipped (no key here): " + m[0], file=sys.stderr)
    with cf.ThreadPoolExecutor(3) as ex:
        results = list(ex.map(lambda m: bench(m, a.runs), models))
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    os.chmod(a.out, 0o600)
    print("%-34s %7s %6s %14s %5s %5s %7s" % ("model", "answers", "cyr %", "fused/1000 w", "odd", "fail", "s"))
    for r in results:
        s = summary(r)
        print("%-34s %7d %6.1f %14.1f %5d %5d %7s   %s" % (s["model"], s["answers"], s["cyr"], s["fused_per_1000w"], s["odd_letters"],
                                                          s["fail"], s["median_s"], " ".join(s["fused_examples"])))
    print("answers saved to %s (judge the grammar by reading them)" % a.out)


if __name__ == "__main__":
    sys.exit(main())
