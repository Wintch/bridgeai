#!/usr/bin/env python3
"""Rank the cloud models from what the router measured under real use, and recommend a best-first order.

  python3 ops/model_scores.py [--hours 168] [--min-calls 20] [--json]      (on the Docker host from ~/aibridge)

Reads every stack's evaluation log (router.py EVAL_LOG: user1-workdir/.model-eval.jsonl, stacks/*/workdir/.model-eval.jsonl).
One line per cloud call, metadata only: model, mode (explore, best, vision), conversation and turn hash prefixes, result,
time to first byte, total time, finish reason, tool calls and how many had arguments that do not parse, answer size,
stray-script characters and tool arguments leaked as text. Plus one line per 👍/👎 the person gave a
reply ("feedback": 1, -1, or 0 when taken back; the last one per message counts), on Telegram as a reaction and in the web chat
as the thumbs under an answer (ops/web_ratings.py, ops/web-ratings/<stack>.jsonl). Never the text, so this report shows none either.

The logs belong to root (the router runs as root in the container), so as aibridge the script cannot read them and says
which; run it in a container then:
  docker run --rm --entrypoint sh -v ~/aibridge:/a:ro -w /a aibridge-hermes-agent:latest -c "python3 ops/model_scores.py"

Per model: calls and conversations; ok = answered / attempts (timeouts and HTTP errors are failures; a 429, a used-up free
allowance or rate limit, is counted apart in "cuota" and not held against the model); bad args = tool calls
cut or malformed; length = answers stopped by the token limit; empty =
answered with no text and no tool call; odd = answers with characters of a script nobody here writes (Chinese, Korean,
Arabic... inside a Russian reply), a word that fuses Latin and Cyrillic letters ("вing"; the router's "mix", from 2026-12-09) or tool
arguments shown as text; 👍/👎 = the person's verdicts; turn = median seconds and
model calls of the person's turns that model handled alone.
Score = 100 x ok x (1 - bad args) x (1 - length) x (1 - empty) x (1 - odd) x verdict, minus one point per 6 s of median
turn, where verdict = 2 x (👍 + 1) / (👍 + 👎 + 2): 1 with no votes, 1.5 after two 👍, 0.4 after three 👎. The person's judgement
and reliability first, speed second: after the first night speed and errors alone put gpt-oss-20b first, and its replies
read worst.
Models with fewer than --min-calls calls are listed apart ("little data") and left out of the order.

The order goes into the stack's entry of ops/gateways.json as "cloud_order": [...]; with "cloud_mode": "explore" removed
the router then runs best first (python3 ops/gateways_sync.py, no restart). Vision calls are shown but not ranked.
"""
import argparse, glob, json, os, statistics, sys, time

# each log plus its older generation (router.py append_line moves a log past 5 MB to NAME.1.jsonl), then the web chat's 👍/👎 that
# ops/web_ratings.py writes per stack in the same line format (ops/web-ratings/<stack>.jsonl): (path, stack)
LOGS = [(p, "hernik" if base.startswith("user1") else base.split("/")[1]) for base in ["user1-workdir"] + sorted(glob.glob("stacks/*/workdir"))
        for p in (f"{base}/.model-eval.1.jsonl", f"{base}/.model-eval.jsonl")] + \
       [(p, os.path.basename(p)[:-6]) for p in sorted(glob.glob("ops/web-ratings/*.jsonl"))]


def load(since):
    rows = []
    for p, stack in LOGS:
        if os.path.exists(p) and not os.access(p, os.R_OK):
            print(f"⚠️  {p}: no read permission (owned by root); run the script in a container, see the header", file=sys.stderr)
            continue
        try:
            for line in open(p):
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and isinstance(e.get("ts"), (int, float)) and e["ts"] >= since and e.get("model"):
                    e["stack"] = stack
                    rows.append(e)
        except OSError:
            pass
    return rows


def med(v):
    return round(statistics.median(v), 1) if v else None


def verdicts(rows):
    """model -> (👍, 👎): the last vote per (stack, message) counts, 0 = taken back."""
    last = {}
    for e in rows:
        if "feedback" in e:
            last[(e["stack"], e.get("msg") or e["ts"])] = e
    out = {}
    for e in last.values():
        up, down = out.get(e["model"], (0, 0))
        out[e["model"]] = (up + (e["feedback"] == 1), down + (e["feedback"] == -1))
    return out


def score(rows, min_calls):
    votes = verdicts(rows)
    rows = [e for e in rows if "feedback" not in e]
    by = {}
    for e in rows:
        if e.get("mode") != "vision":
            by.setdefault(e["model"], []).append(e)
    turns = {}                                   # (stack, turn) -> answered calls; a turn counts for a model it ran alone on
    for e in rows:
        if e.get("turn") and not e.get("aux") and not e.get("sub") and e.get("result") == "ok" and e.get("mode") != "vision":
            turns.setdefault((e["stack"], e["turn"]), []).append(e)
    out = []
    for model, es in by.items():
        ok = [e for e in es if e.get("result") == "ok"]
        quota = sum(e.get("result") == "HTTP 429" for e in es)
        tooled = [e for e in ok if e.get("tools")]
        own = [t for t in turns.values() if {e["model"] for e in t} == {model}]
        span = [max(e["ts"] for e in t) - min(e["ts"] - (e.get("s") or 0) for e in t) for t in own]
        r = {"model": model, "calls": len(es), "conversations": len({(e["stack"], e.get("session")) for e in es if e.get("session")}),
             "ok": len(ok) / max(1, len(es) - quota), "quota": quota, "timeouts": sum(e.get("result") == "TimeoutError" for e in es),
             "errors": sum(e.get("result") not in ("ok", "TimeoutError", "HTTP 429") for e in es),
             "bad_args": sum(e.get("bad_args") or 0 for e in tooled) / max(1, sum(e.get("tools") or 0 for e in tooled)),
             "length": sum(e.get("finish") == "length" for e in ok) / max(1, len(ok)),
             "empty": sum(not e.get("tools") and not e.get("out") for e in ok) / max(1, len(ok)),
             "odd": sum(bool(e.get("odd") or e.get("leak") or e.get("mix")) for e in ok) / max(1, len(ok)),
             "up": votes.get(model, (0, 0))[0], "down": votes.get(model, (0, 0))[1],
             "ttfb": med([e["ttfb"] for e in ok if e.get("ttfb") is not None]), "call_s": med([e["s"] for e in ok if e.get("s")]),
             "turns": len(own), "turn_s": med(span), "steps": med([len(t) for t in own]),
             "neurons": round(sum(e.get("neurons") or 0 for e in es), 1)}
        rel = r["ok"] * (1 - r["bad_args"]) * (1 - r["length"]) * (1 - r["empty"]) * (1 - r["odd"])
        rel *= 2 * (r["up"] + 1) / (r["up"] + r["down"] + 2)
        r["score"] = round(100 * rel - (r["turn_s"] or r["call_s"] or 0) / 6, 1)
        r["enough"] = r["calls"] - quota >= min_calls
        out.append(r)
    out.sort(key=lambda r: (not r["enough"], -r["score"]))
    vision = {}
    for e in rows:
        if e.get("mode") == "vision":
            v = vision.setdefault(e["model"], {"calls": 0, "ok": 0, "s": []})
            v["calls"] += 1
            if e.get("result") == "ok":
                v["ok"] += 1
                v["s"].append(e.get("s") or 0)
    return out, {m: {"calls": v["calls"], "ok": round(v["ok"] / v["calls"], 2), "s": med(v["s"])} for m, v in vision.items()}


def pct(x):
    return f"{100 * x:.0f}%"


FREE_NEURONS = 10000     # Cloudflare Workers AI free plan, per UTC day, shared by every model of the account


def cloudflare_days(rows):
    """Per UTC day for the Cloudflare models: calls, answered, quota errors (429), Neurons spent, and the Neurons spent
    BEFORE the day's first 429 -- the cap as it was really enforced, which was far above the documented
    10,000 (67,232 Neurons were answered before the first refusal). Newest day first."""
    days = {}
    for e in sorted((e for e in rows if "feedback" not in e and str(e.get("model", "")).startswith("Cloudflare")),
                    key=lambda e: e.get("ts", 0)):
        d = days.setdefault(time.strftime("%Y-%m-%d", time.gmtime(e["ts"])),
                            {"calls": 0, "ok": 0, "quota": 0, "neurons": 0.0, "before_429": None})
        d["calls"] += 1
        d["ok"] += e.get("result") == "ok"
        if "429" in str(e.get("result")):
            d["quota"] += 1
            if d["before_429"] is None:
                d["before_429"] = round(d["neurons"])
        d["neurons"] += e.get("neurons") or 0
    for d in days.values():
        d["neurons"] = round(d["neurons"])
        d["per_call"] = round(d["neurons"] / d["ok"]) if d["ok"] else None
        d["fits"] = int(FREE_NEURONS / d["per_call"]) if d["per_call"] else None
    return dict(sorted(days.items(), reverse=True))


def model_switches(rows):
    """(conversations, conversations served by more than one model): a conversation that moves to another model in the
    middle (a quota error, a cooldown) loses the first model's style and can read as 'worse' for that reason alone."""
    seen = {}
    for e in rows:
        if "feedback" in e or not e.get("session") or e.get("aux"):
            continue
        seen.setdefault(e["session"], set()).add(e.get("model"))
    return len(seen), sum(len(v) > 1 for v in seen.values())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=168)
    ap.add_argument("--min-calls", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    rows = load(time.time() - a.hours * 3600)
    ranked, vision = score(rows, a.min_calls)
    order = [r["model"] for r in ranked if r["enough"]]
    if a.json:
        print(json.dumps({"ranked": ranked, "vision": vision, "cloud_order": order}, indent=1))
        return
    calls = sum("feedback" not in e for e in rows)
    print(f"{calls} calls and {len(rows) - calls} votes in the last {a.hours:g} h, stacks: {sorted({e['stack'] for e in rows}) or '-'}")
    print(f"{'model':36s} {'score':>6s} {'calls':>5s} {'conv':>4s} {'ok':>5s} {'t/out':>5s} {'quota':>5s} {'args✗':>6s} {'cut':>6s} {'empty':>6s} "
          f"{'odd':>5s} {'👍/👎':>6s} {'ttfb':>5s} {'call s':>6s} {'turns':>6s} {'turn s':>7s} {'steps':>5s}")
    for r in ranked:
        print(f"{r['model'][:36]:36s} {r['score']:6.1f} {r['calls']:5d} {r['conversations']:4d} {pct(r['ok']):>5s} {r['timeouts']:5d} {r['quota']:5d} "
              f"{pct(r['bad_args']):>6s} {pct(r['length']):>6s} {pct(r['empty']):>6s} {pct(r['odd']):>5s} {r['up']:>3d}/{r['down']:<2d} "
              f"{r['ttfb'] or '-':>5} {r['call_s'] or '-':>6} "
              f"{r['turns']:6d} {r['turn_s'] or '-':>7} {r['steps'] or '-':>5}" + ("" if r["enough"] else "  (little data)"))
    spent = [r for r in ranked if r["neurons"]]
    if spent:   # Cloudflare's free plan: 10,000 Neurons a day (UTC), shared by every model of the account; past it, error 3036
        day0 = time.time() - time.time() % 86400
        today = sum(e.get("neurons") or 0 for e in rows if e.get("ts", 0) >= day0 and "feedback" not in e)
        print("Neurons (Cloudflare): " + ", ".join(f"{r['model']} {r['neurons']:g} ({r['neurons'] / max(1, r['calls']):.1f} per call)" for r in spent)
              + f"; today (UTC) {today:.0f} of 10000")
    cf = cloudflare_days(rows)
    if cf:
        print("Cloudflare day by day (UTC): day, ok/total calls, 429, Neurons, Neurons before the first 429, Neurons per call, "
              f"calls that fit in {FREE_NEURONS}")
        for day, d in cf.items():
            print(f"  {day}  {d['ok']}/{d['calls']}  429×{d['quota']}  {d['neurons']}  "
                  f"before the 429: {d['before_429'] if d['before_429'] is not None else '-'}  "
                  f"{d['per_call'] if d['per_call'] is not None else '-'}/call  fits {d['fits'] if d['fits'] is not None else '-'}")
    total, moved = model_switches(rows)
    if total:
        print(f"conversations that changed model midway: {moved} of {total}")
    if vision:
        print("vision:", ", ".join(f"{m} {v['calls']} calls, ok {pct(v['ok'])}, {v['s']} s" for m, v in vision.items()))
    print()
    if order:
        print("recommended order (best first), for the stack entry in ops/gateways.json:")
        print('  "cloud_order": ' + json.dumps(order, ensure_ascii=False))
    else:
        print(f"no model has {a.min_calls} calls yet: stay in explore mode")


if __name__ == "__main__":
    main()
