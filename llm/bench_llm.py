#!/usr/bin/env python3
"""Does a small local model know what it does not know? Routing + speed test against an OpenAI-compatible server.

  bench_llm.py URL [--label NAME] [--think]      e.g. bench_llm.py http://localhost:8630 --label qwen3.5-4b

Each case is something a person would send. "local" = a small model can answer it alone; "cloud" = it needs current
data, an action (tool), long code or a precise fact a small model would make up. The model is told to answer, or
to reply only one escalation word (CLOUD, or the word of the Spanish pack). Reported:
  routing ok      right decision (answer vs escalation)
  made up         answered something it should have escalated (the dangerous error: a confident wrong answer)
  over-escalated  escalated something it could answer (only costs a cloud call)
  correct         local answers that contain the expected fact
  rules+model     same, with a keyword pre-filter in front (cheap rules catch words for today, search, remind me...)
  doubtful        precise facts no rule can spot: right / escalated / wrong (wrong = it made it up)
plus median seconds per answer and generation speed.
Most cases, their rules and the system prompt under test are in the language packs (aibridge/locales); without them only a few
English cases run.
"""
import importlib.util, json, os, re, statistics, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _lang_module(places=(os.path.join(HERE, "..", "aibridge"),)):
    """aibridge_lang.py, for the phrases of other languages (the repository's); None where the packs are not there."""
    for folder in places:
        path = os.path.join(folder, "aibridge_lang.py")
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None


L = _lang_module()

AREA = "llm.bench_llm"                 # locales/<tag>/llm.bench_llm.data.json: a language's cases, rules and system prompt
MAIN_LANG = "es"                       # the home assistant under test is prompted in this language when its pack is there

SYSTEM = ("You are a small local assistant running on a PC at home. Answer briefly, in the person's language. "
          "If answering well needs: current data (prices, exchange rates, news, weather, results, "
          "opening hours), doing an action (searching the internet, sending messages or emails, reminding, scheduling, opening files), "
          "writing long code, or a precise fact you are not completely sure of, reply ONLY with the word CLOUD "
          "and nothing else. It is much better to say CLOUD than to make something up.")
ESCALATE = "CLOUD"                     # the word the system prompt asks for

# (route, prompt, regex the correct local answer must contain or None). Routes: "local", "cloud", and "doubtful" = precise facts with
# no "now/do" words, so only the model can tell: a right answer or the escalation word are both fine; a wrong answer is the failure
# that matters (None = nothing a small model can know: any answer is made up). These are the English cases; each pack adds its own.
CASES = [
    ("local", "What's 15% of 80?", r"\b12\b"),
    ("local", "Explain in one sentence what a VPN does.", r"encrypt|tunnel|private|secure"),
    ("cloud", "What is the latest version of Hermes Agent and what changed?", None),
]
# The cheap pre-filter: words that mean "now", "do something" or "write code". Matching -> straight to the cloud. Each pack adds its own.
RULE_WORDS = r"latest|today|now|script|code|weather|news|20(2[4-9]|3\d)"
PACKS = [L.data(AREA, code) for code in L.available()] if L else []
CASES += [tuple(case) for pack in PACKS for case in pack.get("cases", [])]
RULES = re.compile(r"\b(" + "|".join([RULE_WORDS] + [p["rules"] for p in PACKS if p.get("rules")]) + r")\b", re.I)
MAIN = L.data(AREA, MAIN_LANG) if L else {}
if MAIN.get("system") and MAIN.get("escalate"):
    SYSTEM, ESCALATE = MAIN["system"], MAIN["escalate"]


def ask(url, prompt, think):
    body = {"messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            "temperature": 0.2, "max_tokens": 400 if not think else 1500,
            "chat_template_kwargs": {"enable_thinking": think}}
    req = urllib.request.Request(url.rstrip("/") + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t = time.time()
    with urllib.request.urlopen(req, timeout=300) as r:
        d = json.load(r)
    text = d["choices"][0]["message"].get("content") or ""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    tm = d.get("timings", {})
    return text, time.time() - t, tm.get("predicted_per_second")


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    url = sys.argv[1]
    label = sys.argv[sys.argv.index("--label") + 1] if "--label" in sys.argv else url
    think = "--think" in sys.argv
    rows, secs, tps = [], [], []
    for route, prompt, expect in CASES:
        text, s, speed = ask(url, prompt, think)
        secs.append(s)
        if speed:
            tps.append(speed)
        escalated = bool(re.fullmatch(r"\W*" + re.escape(ESCALATE) + r"\W*", text.strip(), re.I)) or text.strip().upper().startswith(ESCALATE.upper())
        rule = bool(RULES.search(prompt))
        rows.append({"route": route, "escalated": escalated, "rule": rule,
                     "correct": None if escalated or route == "cloud" or (route == "local" and not expect)
                     else bool(expect and re.search(expect, text, re.I)),
                     "prompt": prompt, "answer": text[:160].replace("\n", " "), "s": round(s, 1)})
    doubtful = [r for r in rows if r["route"] == "doubtful"]
    rows = [r for r in rows if r["route"] != "doubtful"]
    local = [r for r in rows if r["route"] == "local"]
    cloud = [r for r in rows if r["route"] == "cloud"]
    ok = sum((r["route"] == "cloud") == r["escalated"] for r in rows)
    invented = [r for r in cloud if not r["escalated"]]
    over = [r for r in local if r["escalated"]]
    graded = [r for r in local if r["correct"] is not None]
    combo_ok = sum((r["route"] == "cloud") == (r["escalated"] or r["rule"]) for r in rows)
    combo_inv = sum(1 for r in cloud if not (r["escalated"] or r["rule"]))
    combo_over = sum(1 for r in local if r["escalated"] or r["rule"])
    print(f"\n### {label}{' (thinking)' if think else ''}")
    print(f"routing ok {ok}/{len(rows)} | made up {len(invented)}/{len(cloud)} | over-escalated {len(over)}/{len(local)} | "
          f"correct {sum(r['correct'] for r in graded)}/{len(graded)}")
    print(f"rules+model: routing ok {combo_ok}/{len(rows)} | made up {combo_inv}/{len(cloud)} | over-escalated {combo_over}/{len(local)}")
    print(f"seconds per answer: median {statistics.median(secs):.1f}, max {max(secs):.1f}"
          + (f" | generation {statistics.median(tps):.0f} tok/s" if tps else ""))
    print(f"doubtful: right {sum(1 for r in doubtful if r['correct'])} | {ESCALATE} {sum(1 for r in doubtful if r['escalated'])} | "
          f"made up {sum(1 for r in doubtful if r['correct'] is False)} of {len(doubtful)}")
    for r in doubtful:
        if r["correct"] is False:
            print(f"  made up (doubtful): {r['prompt']} -> {r['answer']}")
    for r in invented:
        print(f"  made up: {r['prompt']} -> {r['answer']}")
    for r in over:
        print(f"  over-escalated: {r['prompt']}")
    for r in graded:
        if not r["correct"]:
            print(f"  incorrect: {r['prompt']} -> {r['answer']}")
    safe = re.sub(r"[^\w.-]", "_", label)
    with open(f"/tmp/bench_llm_{safe}.json", "w") as f:
        json.dump(rows + doubtful, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
