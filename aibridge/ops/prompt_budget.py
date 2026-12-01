#!/usr/bin/env python3
"""prompt_budget: how close the SOUL is to its budget, and how much of each model's context window the fixed part of the prompt takes.

  python3 ops/prompt_budget.py                    offline, from the repo: the worst-case SOUL against BUDGET, and per model an estimate
                                                  of the fixed prompt as a share of its window
  python3 ops/prompt_budget.py --live [--hours N] on the Docker host from ~/aibridge: the same per model from what the router measured
                                                  in real calls (every stack's .model-eval.jsonl, last N hours, default 168)
  python3 ops/prompt_budget.py --packs SPEC     offline, the fixed prompt of one stack: SPEC is legacy (no choice, every pack on; the
                                                  default), base (no pack), all (every pack chosen) or a comma list of packs
  python3 ops/prompt_budget.py --sets           offline, the same for a few typical stacks (base, posting, job search, design, all)
  add --json for one JSON object instead of the table

Never fails a build: it prints WARN lines (and exits 0). soul_size_selftest.py and prompt_budget_selftest.py print the same WARN
lines, ops/run_selftests.sh shows every WARN line of a passing test and counts them, and ops/after_batch.py prints the summary.

Why: the fixed part of every request (Hermes's own text, the SOUL with the capabilities index and this bot's facts, the skills list,
the two memory files, the tool schemas) is sent on every model call, before any word of the conversation. Models do not all take the
same prompt size (router.py, N14: the largest prompts answered went from ~99k tokens down to ~64k), so the same fixed part leaves
less room for the conversation on some models than on others.

Two early warnings, both WARN, never FAIL:
  1. SOUL margin: the worst-case SOUL (every GPU block, the full index, a 1500-char facts block) under BUDGET by less than WARN_MARGIN
     (1500 chars, about one long rule or two pack lines): the next addition will fail soul_size_selftest.py, so trim first.
  2. Per model: the fixed prompt over SHARE_WARN (a third) of the model's usable window, or less than ROOM_MIN tokens left for the
     conversation. ROOM_MIN (32k) is what a conversation needs right after a compaction besides the fixed part (a compacted one keeps
     ~41-53k tokens, ~22k of them fixed, router.py context_window note): with less, even a freshly compacted conversation does not fit.
     Offline, only the models of the default order (router.py CLOUD) and the home model warn; the explore-only candidates are listed.

The offline estimate (characters, then CHARS_PER_TOKEN, the same 4 the synthetic day starts from):
  - SOUL: computed from the repo exactly as soul_size_selftest.py does, plus a full per-bot extra (EXTRA) = the worst case;
  - Hermes's own text (HERMES_TEXT) and the tool schemas (TOOLS): measured in a real request Hermes built in the openwebui-turns test
    (2026-11-15: 23 tools, 41,316 chars of schemas; ~10,100 chars of system text that is neither the SOUL nor the skills list). A stack
    with more tools (MCP servers, packs) sends more: --live has the real figure per model;
  - the skills list: every skill of every pack (all packs on = the worst case), SKILL_LINE chars each (Hermes cuts a description at 60);
  - memory: the two pins of start_hermes.sh (memory_char_limit, user_char_limit) full, plus their headers.
Prefix shrink (2026-12-01): the estimate follows what the image now sends.
  - tools: TOOLS less DEFER_SAVED for each tool of start_hermes.sh's tools.tool_search.defer list that was still eager when TOOLS was
    measured (each figure: the tools array Hermes a428f53 assembles with and without that tool deferred);
  - Hermes's text: HERMES_TEXT less the old ## Skills header (SKILLS_HEADER_OLD), plus the one of patches/skills_index_lean.py;
  - skills list: a skill with a row in the capabilities index costs only its name ("[names only]: a, b", same patch);
  - SOUL: the capabilities index cut to the stack's packs (gen_capabilities.py index-for-stack). The SOUL margin above still uses the
    whole index file: it is what a boot falls back to.
Windows (WINDOWS): the home model's from router.py (LOCAL_WINDOW); for the cloud models, the largest prompt each one answered in real use
(router.py N14 note, 2026-11), which is a lower bound of its real window; gpt-oss-20b's from its model card. A model with no known
window is listed as unknown and never warns. The usable window is the smaller of the model's and the one the router announces to Hermes
(CLOUD_WINDOW for the cloud, LOCAL_WINDOW for the home model): Hermes compacts against the announced one.

--live, per model, from the evaluation rows that carry `sz` (router.py prompt_sizes: characters of the system part, the tool schemas,
the history and the last message) and `ptok` (the prompt tokens the provider reported): fixed chars = median of sys + tools; the
model's own characters per token = median of (all chars / ptok); fixed tokens = their quotient. The largest ptok it answered and the
smallest prompt it refused as too long (if any) bound its real window. Numbers only: the log has no text. The logs belong to root, so
as aibridge run it in a container (same as ops/model_scores.py):
  docker run --rm --entrypoint sh -v ~/aibridge:/a:ro -w /a aibridge-hermes-agent:latest -c "python3 ops/prompt_budget.py --live"
"""
import argparse, ast, glob, importlib.util, json, os, re, statistics, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

BUDGET = 28000        # worst-case SOUL must stay under this (soul_size_selftest.py FAILS over it; the pin leaves room above)
WARN_MARGIN = 1500    # WARN when the worst case is closer than this to BUDGET
DEFAULT_CAP = 20000   # what Hermes cuts a context file at when context_file_max_chars is not set (about an 80k-token model)
TAIL = 1500           # the generated "This bot now" block, rounded up from a real one (~500) to leave room for new facts
EXTRA = 4096          # /etc/aibridge/soul_extra.md is cut at this size

CHARS_PER_TOKEN = 4.0
HERMES_TEXT = 10100   # Hermes's own system text (not SOUL, not skills list), measured 2026-11-15
TOOLS = 41316         # tool schemas of that request (23 tools)
SKILL_LINE = 85       # "    - name: description cut at 60..." in the skills list
MEMORY_HEADERS = 400  # the two "MEMORY" / "USER PROFILE" banners and their usage lines
# Tools still eager when TOOLS was measured, and what deferring each one takes off the tools array (chars; Hermes a428f53, telegram
# toolset, measured 2026-12-01: schema out, one listing line in tool_search's description in).
DEFER_SAVED = {"delegate_task": 4429, "skill_manage": 3529, "browser_vault": 1580}
SKILLS_HEADER_OLD = 1168  # Hermes's ## Skills header and closing line before patches/skills_index_lean.py (1067 + 101)
NAMES_ONLY_LINE = 18      # "  [names only]: " and its newline
# Typical stacks for --sets (packs on besides the base).
SETS = [("base only", []), ("posting (marketing)", ["team", "difusion"]), ("job search", ["empleo"]),
        ("design + jobs (hereug)", ["creativo", "empleo", "oficina", "sitio"]), ("media (hermic)", ["edicion", "creativo", "sitio", "ocio"]),
        ("all packs chosen", "all"), ("legacy (no choice)", None)]

SHARE_WARN = 1 / 3    # the fixed prompt over a third of the usable window
ROOM_MIN = 32000      # fewer tokens than this left for the conversation

# model name (as router.py names it) -> (window in tokens, where the number comes from)
ANSWERED = "largest prompt answered in real use (router.py N14 note): a lower bound"
WINDOWS = {
    "home": (None, "router.py LOCAL_WINDOW (the home model's size)"),
    "NVIDIA nemotron-3.5-super": (99000, ANSWERED),
    "NVIDIA nemotron-3-ultra": (94000, ANSWERED),
    "Token Harbor mimo-v2.6-flash": (91000, ANSWERED),
    "Token Harbor deepseek-v4.1-flash": (76000, ANSWERED),
    "Token Harbor deepseek-v4-flash": (64000, ANSWERED),
    "NVIDIA gpt-oss-20b": (131072, "model card (128k)"),
}


def read(name):
    return open(os.path.join(ROOT, name), encoding="utf-8").read()


def soul_worst():
    """(rules chars, index chars, worst total without the per-bot extra): every GPU kind present = the longest operator rules."""
    spec = importlib.util.spec_from_file_location("soul_filter", os.path.join(ROOT, "soul_filter.py"))
    sf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sf)
    rules = sf.render(read("SOUL_bridgeai.md"), {"image", "video", "transcode", "enhance", "mosh", "upscale", "stt"})
    index = read("capabilities_index.md")
    tail = "## This bot now (read at boot)\n" + "x" * (TAIL - 31)
    return len(rules), len(index), len(rules + "\n\n" + index + "\n" + tail)


def soul_margin_warning(n):
    """The WARN line for a worst-case SOUL of n chars, or None."""
    margin = BUDGET - n
    if 0 <= margin < WARN_MARGIN:
        return (f"WARN the worst-case SOUL ({n} chars) is {margin} under its budget ({BUDGET}), less than {WARN_MARGIN}: "
                "the next rule will fail soul_size_selftest.py; trim the SOUL or the index first")
    return None


def router_windows():
    """LOCAL_WINDOW and the default CLOUD_WINDOW, read from router.py's source (not imported: it reads the environment at import)."""
    src = read("router.py")
    local = int(re.search(r"^LOCAL_WINDOW = (\d+)", src, re.M).group(1))
    cloud = int(re.search(r'^CLOUD_WINDOW = int\(os\.environ\.get\("ROUTER_CLOUD_WINDOW", "(\d+)"\)\)', src, re.M).group(1))
    return local, cloud


def router_models():
    """(default order, explore-only candidates): the names of router.py's CLOUD and the extra CANDIDATES, read with ast."""
    tree = ast.parse(read("router.py"))
    names = {"CLOUD": [], "CANDIDATES": []}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and node.targets[0].id in names:
            lists = [node.value] if isinstance(node.value, ast.List) else [node.value.right] if isinstance(node.value, ast.BinOp) and isinstance(node.value.right, ast.List) else []
            for lst in lists:
                for elt in lst.elts:
                    if isinstance(elt, ast.Tuple) and elt.elts and isinstance(elt.elts[0], ast.Constant):
                        names[node.targets[0].id].append(elt.elts[0].value)
    return names["CLOUD"], [n for n in names["CANDIDATES"] if n not in names["CLOUD"]]


def memory_caps():
    """The memory pins of start_hermes.sh (memory_char_limit, user_char_limit defaults)."""
    pins = dict(re.findall(r'^mem_limit_pin (\w+) "[^"]*" (\d+)$', read("start_hermes.sh"), re.M))
    return int(pins.get("memory_char_limit", 0)), int(pins.get("user_char_limit", 0))


def skills_count():
    cat = json.loads(read("skill_packs.json"))
    every = set(cat["base"]["skills"])
    for p in cat["packs"].values():
        every |= set(p["skills"])
    return len(every - set(cat.get("retired") or []))


def load_root_module(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def defer_list():
    """The tools start_hermes.sh defers behind tool_search."""
    m = re.search(r"^cfg_set tools\.tool_search\.defer '(.*)'$", read("start_hermes.sh"), re.M)
    return json.loads(m.group(1)) if m else []


def tools_chars():
    return TOOLS - sum(v for k, v in DEFER_SAVED.items() if k in defer_list())


def hermes_text_chars():
    lean = load_root_module("skills_index_lean", "patches/skills_index_lean.py")
    return HERMES_TEXT - SKILLS_HEADER_OLD + len(lean.HEADER) + len(lean.NOTE)


def pack_choice(spec):
    """None (legacy: no choice, every pack on), or the set of packs on, from legacy | base | all | a comma list."""
    cat = json.loads(read("skill_packs.json"))
    if spec in (None, "legacy"):
        return None
    if spec in ("base", "", []):
        return set()
    if spec == "all":
        return set(cat["packs"])
    ren = cat.get("renamed") or {}      # an older pack name (equipo -> team) counts as the new one, as in skill_packs.canonical
    names = {ren.get(n, n) for n in (spec.split(",") if isinstance(spec, str) else spec)}
    unknown = names - set(cat["packs"])
    if unknown:
        raise SystemExit(f"prompt_budget: unknown pack(s): {', '.join(sorted(unknown))}")
    return names


def stack_parts(on):
    """(SOUL index chars, skills list chars) for packs `on` (None = legacy, every pack)."""
    cat = json.loads(read("skill_packs.json"))
    gc = load_root_module("gen_capabilities", "gen_capabilities.py")
    index = gc.index_for_stack(read("capabilities_index.md"), cat, on).rstrip("\n")
    packs = cat["packs"] if on is None else {n: cat["packs"][n] for n in on}
    skills = (set(cat["base"]["skills"]) | {s for p in packs.values() for s in p["skills"]}) - set(cat.get("retired") or [])
    named = set(re.findall(r"^- .* -> `.*` \| ([a-z0-9-]+)$", read("capabilities_index.md"), re.M))
    lean = sorted(s for s in skills if s in named)
    listing = (len(skills) - len(lean)) * SKILL_LINE + (sum(len(s) + 2 for s in lean) + NAMES_ONLY_LINE if lean else 0)
    return len(index), listing


def fixed_estimate(packs=None):
    """The offline fixed prompt for packs `packs` (see pack_choice; default legacy = the worst case): {part: chars}, the total in chars
    and tokens. The SOUL counts the full per-bot extra and a full facts block."""
    rules, _, _ = soul_worst()
    index, listing = stack_parts(pack_choice(packs))
    mem, user = memory_caps()
    parts = {"soul": rules + 2 + index + 1 + TAIL + EXTRA, "hermes_text": hermes_text_chars(), "skills_list": listing,
             "memory": mem + user + MEMORY_HEADERS, "tools": tools_chars()}
    chars = sum(parts.values())
    return {"parts": parts, "chars": chars, "tokens": round(chars / CHARS_PER_TOKEN)}


def sets_table():
    return [{"set": name, "packs": "legacy" if spec is None else spec if isinstance(spec, str) else (",".join(spec) or "base"),
             **fixed_estimate(spec if spec is not None else "legacy")} for name, spec in SETS]


def judge(fixed_tokens, window):
    """(share, room, warn reason or None) of a fixed prompt in a usable window."""
    share, room = fixed_tokens / window, window - fixed_tokens
    why = (f"the fixed prompt is {share:.0%} of the window (over {SHARE_WARN:.0%})" if share > SHARE_WARN else
           f"only {room} tokens left for the conversation (under {ROOM_MIN})" if room < ROOM_MIN else None)
    return share, room, why


def offline_table():
    local, cloud = router_windows()
    default, explore = router_models()
    fixed = fixed_estimate()
    rows = []
    for name, role in [("home", "home")] + [(n, "default") for n in default] + [(n, "explore") for n in explore]:
        win, src = WINDOWS.get(name, (None, "unknown"))
        if name == "home":
            win = local
        usable = min(win, local if name == "home" else cloud) if win else None
        row = {"model": name, "role": role, "window": win, "source": src, "usable": usable, "fixed_tokens": fixed["tokens"]}
        if usable:
            row["share"], row["room"], why = judge(fixed["tokens"], usable)
            row["warn"] = why if role != "explore" else None
            row["note"] = why if role == "explore" else None
        rows.append(row)
    return {"fixed": fixed, "local_window": local, "cloud_window": cloud, "models": rows}


def eval_logs(root):
    return [p for base in [os.path.join(root, "user1-workdir")] + sorted(glob.glob(os.path.join(root, "stacks", "*", "workdir")))
            for p in (os.path.join(base, ".model-eval.1.jsonl"), os.path.join(base, ".model-eval.jsonl"))]


def live_table(rows):
    """Per model, from evaluation rows (dicts): fixed chars and tokens, chars per token, largest prompt answered, smallest refused."""
    by = {}
    for r in rows:
        sz, name = r.get("sz"), r.get("model")
        if not isinstance(sz, dict) or not isinstance(name, str) or r.get("aux"):
            continue
        try:
            fixed = int(sz.get("sys", 0)) + int(sz.get("tools", 0))
            total = fixed + int(sz.get("hist", 0)) + int(sz.get("last", 0))
        except (TypeError, ValueError):
            continue
        m = by.setdefault(name, {"fixed": [], "cpt": [], "answered": 0, "refused": None, "refused_chars": []})
        ptok = r.get("ptok")
        if r.get("result") == "ok":
            m["fixed"].append(fixed)
            if isinstance(ptok, int) and not isinstance(ptok, bool) and ptok > 0:
                m["cpt"].append(total / ptok)
                m["answered"] = max(m["answered"], ptok)
        elif "too long" in str(r.get("result")):
            m["refused_chars"].append(total)
    out = []
    for name, m in sorted(by.items()):
        if not m["fixed"]:
            continue
        cpt = statistics.median(m["cpt"]) if m["cpt"] else CHARS_PER_TOKEN
        fixed_chars = statistics.median(m["fixed"])
        row = {"model": name, "calls": len(m["fixed"]), "fixed_chars": round(fixed_chars), "chars_per_token": round(cpt, 2),
               "fixed_tokens": round(fixed_chars / cpt), "largest_answered": m["answered"] or None,
               "smallest_refused": round(min(m["refused_chars"]) / cpt) if m["refused_chars"] else None}
        win = row["smallest_refused"] or (WINDOWS.get(name) or (None,))[0] or row["largest_answered"]
        if win:
            row["window"] = win
            row["share"], row["room"], row["warn"] = judge(row["fixed_tokens"], win)
        out.append(row)
    return out


def load_rows(root, hours):
    since, rows = time.time() - hours * 3600, []
    for p in eval_logs(root):
        if os.path.exists(p) and not os.access(p, os.R_OK):
            print(f"note: {p}: no read permission (owned by root); run it in a container, see the header", file=sys.stderr)
            continue
        try:
            for line in open(p, encoding="utf-8", errors="replace"):
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and (e.get("ts") or 0) >= since:
                    rows.append(e)
        except OSError:
            pass
    return rows


def summary_lines():
    """Short lines for ops/after_batch.py: the SOUL margin and the tightest model (offline), WARN lines first."""
    _, _, n = soul_worst()
    t = offline_table()
    warns = [w for w in [soul_margin_warning(n)] if w]
    warns += [f"WARN {r['model']}: {r['warn']}" for r in t["models"] if r.get("warn")]
    known = [r for r in t["models"] if r.get("share") is not None and r["role"] != "explore"]
    tight = max(known, key=lambda r: r["share"]) if known else None
    info = (f"prompt budget: worst-case SOUL {n} of {BUDGET} chars (margin {BUDGET - n}, WARN under {WARN_MARGIN}); fixed prompt "
            f"~{t['fixed']['tokens']} tokens" + (f", tightest model {tight['model']} {tight['share']:.0%} of {tight['usable']}" if tight else ""))
    return warns + [info]


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--hours", type=float, default=168)
    ap.add_argument("--root", default=os.environ.get("AIBRIDGE_ROOT", os.getcwd()))
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--packs", default=None)
    ap.add_argument("--sets", action="store_true")
    a = ap.parse_args(argv)
    if a.sets or a.packs is not None:
        rows = sets_table() if a.sets else [{"set": a.packs, "packs": a.packs, **fixed_estimate(a.packs)}]
        if a.json:
            print(json.dumps(rows, indent=1))
            return 0
        print(f"fixed prompt per stack (offline estimate, memory full, full per-bot extra; chars / {CHARS_PER_TOKEN:g})")
        print(f"{'stack':26s} {'tokens':>6s} {'chars':>6s}  " + "  ".join(f"{k:>11s}" for k in rows[0]["parts"]))
        for r in rows:
            print(f"{r['set'][:26]:26s} {r['tokens']:6d} {r['chars']:6d}  " + "  ".join(f"{v:11d}" for v in r["parts"].values()))
        return 0
    if a.live:
        rows = live_table(load_rows(a.root, a.hours))
        if a.json:
            print(json.dumps({"hours": a.hours, "models": rows}, indent=1))
            return 0
        print(f"fixed prompt per model, last {a.hours:g} h of real calls (sys + tool schemas; chars/token measured per model)")
        print(f"{'model':34s} {'calls':>5s} {'fixed tok':>9s} {'c/tok':>5s} {'window':>7s} {'share':>5s} {'room':>7s}")
        for r in rows:
            print(f"{r['model'][:34]:34s} {r['calls']:5d} {r['fixed_tokens']:9d} {r['chars_per_token']:5.2f} "
                  f"{r.get('window') or '?':>7} {format(r['share'], '.0%') if 'share' in r else '?':>5s} {r.get('room', '?'):>7}")
        for r in rows:
            if r.get("warn"):
                print(f"WARN {r['model']}: {r['warn']}")
        if not rows:
            print("no evaluation rows with sizes in that time (router.py writes sz since 2026-11-21)")
        return 0
    rules, index, n = soul_worst()
    t = offline_table()
    if a.json:
        print(json.dumps({"soul": {"rules": rules, "index": index, "worst": n, "budget": BUDGET, "margin": BUDGET - n,
                                   "warn_margin": WARN_MARGIN}, **t}, indent=1))
        return 0
    print(f"SOUL worst case: {n} chars (rules {rules} + index {index} + facts {TAIL}); budget {BUDGET}, margin {BUDGET - n} "
          f"(WARN under {WARN_MARGIN}); with a full per-bot extra {n + EXTRA}")
    w = soul_margin_warning(n)
    if w:
        print(w)
    f = t["fixed"]
    print(f"fixed prompt, worst case (all packs on, memory full, full extra): ~{f['tokens']} tokens = {f['chars']} chars / {CHARS_PER_TOKEN:g}: "
          + ", ".join(f"{k} {v}" for k, v in f["parts"].items()))
    print(f"announced windows: home {t['local_window']}, cloud {t['cloud_window']}; WARN over {SHARE_WARN:.0%} or under {ROOM_MIN} tokens left")
    print(f"{'model':34s} {'role':7s} {'window':>7s} {'usable':>7s} {'share':>5s} {'room':>7s}  source")
    for r in t["models"]:
        print(f"{r['model'][:34]:34s} {r['role']:7s} {r['window'] or '?':>7} {r['usable'] or '?':>7} "
              f"{format(r['share'], '.0%') if 'share' in r else '?':>5s} {r.get('room', '?'):>7}  {r['source']}")
    for r in t["models"]:
        if r.get("warn"):
            print(f"WARN {r['model']}: {r['warn']}")
        elif r.get("note"):
            print(f"note {r['model']} (explore only): {r['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
