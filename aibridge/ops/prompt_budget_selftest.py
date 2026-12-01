#!/usr/bin/env python3
"""Offline test of ops/prompt_budget.py: the per-model table covers every model the router can use, the thresholds warn where the
docstring says, the live table reads evaluation rows the way router.py writes them, and the real numbers of today's repo are printed
(a WARN line here is an early warning that ops/run_selftests.sh shows; it never fails the test).

Run from anywhere:  python3 -I ops/prompt_budget_selftest.py
"""
import contextlib, importlib.util, io, json, os, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("prompt_budget", os.path.join(HERE, "prompt_budget.py"))
pb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pb)
FAIL = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        FAIL.append(name)


# --- the repo's own numbers ---
local, cloud = pb.router_windows()
check("router.py windows are read (home 81920-ish, cloud larger)", 32000 <= local <= cloud, f"{local} {cloud}")
default, explore = pb.router_models()
check("router.py's default order and explore candidates are read", len(default) >= 3 and "NVIDIA nemotron-3.5-super" in default
      and "Token Harbor deepseek-v4-flash" in explore and not set(default) & set(explore), f"{default} {explore}")
stale = [k for k in pb.WINDOWS if k != "home" and k not in default + explore]
check("every model with a known window is one router.py can use (a renamed model is not left behind)", not stale, f"{stale}")
check("the memory pins of start_hermes.sh are read", pb.memory_caps() == (3600, 1800), f"{pb.memory_caps()}")
check("the skills count leaves the retired ones out", 50 < pb.skills_count() < 200 and pb.skills_count() == len(
    (set(json.load(open(os.path.join(pb.ROOT, "skill_packs.json")))["base"]["skills"]).union(
        *[set(p["skills"]) for p in json.load(open(os.path.join(pb.ROOT, "skill_packs.json")))["packs"].values()]))
    - set(json.load(open(os.path.join(pb.ROOT, "skill_packs.json"))).get("retired", []))))
f = pb.fixed_estimate()
check("the fixed estimate adds its parts and divides by the chars per token", f["chars"] == sum(f["parts"].values())
      and f["tokens"] == round(f["chars"] / pb.CHARS_PER_TOKEN) and all(v > 0 for v in f["parts"].values()), f"{f}")
t = pb.offline_table()
names = [r["model"] for r in t["models"]]
check("the table has the home model first, then every router model once", names == ["home"] + default + explore, f"{names}")
home = t["models"][0]
check("the home model's usable window is router.py's LOCAL_WINDOW", home["usable"] == local and home["window"] == local)
check("a cloud model's usable window is capped at the window the router announces", all(
    r["usable"] is None or r["usable"] <= cloud for r in t["models"][1:]))
check("an unknown window is listed, never judged", all(("share" in r) == (r["usable"] is not None) for r in t["models"]))
check("an explore-only model never warns (a note at most)", all(not r.get("warn") for r in t["models"] if r["role"] == "explore"))

# --- thresholds ---
check("judge: a third or less of the window and room enough -> no warning", pb.judge(20000, 100000)[2] is None)
check("judge: over a third -> warning", (pb.judge(34000, 100000)[2] or "").startswith("the fixed prompt is 34%"))
check("judge: under ROOM_MIN left -> warning", "tokens left" in (pb.judge(10000, 10000 + pb.ROOM_MIN - 1)[2] or ""))
check("judge: exactly ROOM_MIN left is fine", pb.judge(10000, 10000 + pb.ROOM_MIN)[2] is None)
check("soul margin: WARN only between the budget and the margin", pb.soul_margin_warning(pb.BUDGET - 1) is not None
      and pb.soul_margin_warning(pb.BUDGET - pb.WARN_MARGIN) is None and pb.soul_margin_warning(pb.BUDGET + 1) is None)

# --- live rows, as router.py evaluate() writes them ---
def row(model, sys_c, tools_c, hist, last, ptok, result="ok", aux=False, ts=None):
    return {"ts": ts or time.time(), "model": model, "aux": aux, "result": result, "ptok": ptok,
            "sz": {"sys": sys_c, "tools": tools_c, "hist": hist, "last": last, "ntools": 30, "top": []}}


rows = [row("M", 40000, 40000, 20000, 0, 25000), row("M", 40000, 40000, 60000, 0, 35000), row("M", 40000, 40000, 0, 0, 20000),
        row("M", 40000, 40000, 300000, 0, None, result="HTTP 400 too long"),
        row("M", 1, 1, 1, 1, 1, aux=True),                         # a compaction/aux call: not the person's prompt
        {"ts": time.time(), "model": "M", "result": "ok"},          # no sizes (older rows)
        row("N", 30000, 30000, 0, 0, None)]                         # no ptok: the default chars per token
live = {r["model"]: r for r in pb.live_table(rows)}
m = live.get("M", {})
check("live: fixed chars = median sys + tools of the answered calls", m.get("fixed_chars") == 80000 and m.get("calls") == 3, f"{m}")
check("live: chars per token measured per model (median of all chars / ptok)", m.get("chars_per_token") == 4.0, f"{m}")
check("live: fixed tokens and the largest prompt answered", m.get("fixed_tokens") == 20000 and m.get("largest_answered") == 35000, f"{m}")
check("live: a 'too long' refusal bounds the window and is used for the share", m.get("smallest_refused") == 95000
      and m.get("window") == 95000 and round(m.get("share", 0), 3) == round(20000 / 95000, 3), f"{m}")
check("live: no ptok -> the default chars per token", live.get("N", {}).get("fixed_tokens") == round(60000 / pb.CHARS_PER_TOKEN), f"{live.get('N')}")
check("live: a model with no known window and no ptok is listed without a share", "share" not in live.get("N", {}))

with tempfile.TemporaryDirectory() as tmp:
    for base in ("user1-workdir", "stacks/a/workdir"):
        os.makedirs(os.path.join(tmp, base))
    with open(os.path.join(tmp, "user1-workdir", ".model-eval.jsonl"), "w") as fh:
        fh.write(json.dumps(row("M", 40000, 40000, 0, 0, 20000)) + "\nnot json\n")
        fh.write(json.dumps(row("M", 40000, 40000, 0, 0, 20000, ts=time.time() - 30 * 86400)) + "\n")
    with open(os.path.join(tmp, "stacks", "a", "workdir", ".model-eval.1.jsonl"), "w") as fh:
        fh.write(json.dumps(row("M", 40000, 40000, 0, 0, 20000)) + "\n")
    got = pb.load_rows(tmp, 168)
    check("live: every stack's log and its older generation are read, old rows and bad lines skipped", len(got) == 2, f"{len(got)}")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pb.main(["--live", "--root", tmp, "--json"])
    check("--live --json prints one object", rc == 0 and json.loads(out.getvalue())["models"][0]["model"] == "M")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = pb.main(["--live", "--root", os.path.join(tmp, "nothing")])
    check("--live with no logs says so and exits 0", rc == 0 and "no evaluation rows" in out.getvalue())

out = io.StringIO()
with contextlib.redirect_stdout(out):
    rc = pb.main(["--json"])
j = json.loads(out.getvalue())
check("offline --json has the SOUL margin and the models", rc == 0 and j["soul"]["margin"] == pb.BUDGET - j["soul"]["worst"] and j["models"])
lines = pb.summary_lines()
check("the after_batch summary ends with the info line", lines[-1].startswith("prompt budget: worst-case SOUL"), f"{lines}")

# --- the prefix-shrink layout (2026-12-01): deferred tools, short skills header, names-only skills, the index cut to the packs ---
dl = pb.defer_list()
check("the defer list of start_hermes.sh is read", "delegate_task" in dl and "cronjob_manage" in dl, f"{dl}")
check("tools: TOOLS less what each newly deferred tool saved", pb.tools_chars() == pb.TOOLS - sum(v for k, v in pb.DEFER_SAVED.items() if k in dl)
      and pb.tools_chars() < pb.TOOLS, f"{pb.tools_chars()}")
check("Hermes's text: the old skills header out, the short one in", pb.HERMES_TEXT - pb.SKILLS_HEADER_OLD < pb.hermes_text_chars() < pb.HERMES_TEXT - 700,
      f"{pb.hermes_text_chars()}")
fb, fe, fa, fl = (pb.fixed_estimate(x) for x in ("base", "jobs", "all", None))
check("per stack: base < job search < every pack; legacy is the default and the worst case",
      fb["tokens"] < fe["tokens"] < fa["tokens"] and fl == pb.fixed_estimate() == pb.fixed_estimate("legacy") and fl["chars"] >= fb["chars"],
      f"{fb['tokens']} {fe['tokens']} {fa['tokens']} {fl['tokens']}")
check("per stack: only the SOUL index and the skills list change with the packs",
      all(fb["parts"][k] == fa["parts"][k] for k in ("hermes_text", "memory", "tools")) and fb["parts"]["soul"] < fa["parts"]["soul"]
      and fb["parts"]["skills_list"] < fa["parts"]["skills_list"])
check("per stack: an indexed skill costs less than a described one", pb.stack_parts({"broadcast"})[1] - pb.stack_parts(set())[1] < pb.SKILL_LINE)
try:
    pb.pack_choice("nope,empleo")
    check("an unknown pack name stops with a message", False)
except SystemExit as e:
    check("an unknown pack name stops with a message", "nope" in str(e))
check("an older pack name counts as the new one (equipo -> team, empleo -> jobs)", pb.pack_choice("equipo,empleo") == {"team", "jobs"})
out = io.StringIO()
with contextlib.redirect_stdout(out):
    rc = pb.main(["--sets", "--json"])
rows = json.loads(out.getvalue())
check("--sets --json: one row per typical stack, legacy last", rc == 0 and len(rows) == len(pb.SETS) and rows[-1]["packs"] == "legacy"
      and rows[-1]["tokens"] == fl["tokens"], f"{rows[-1]}")
out = io.StringIO()
with contextlib.redirect_stdout(out):
    rc = pb.main(["--packs", "jobs"])
check("--packs empleo prints its row", rc == 0 and f" {fe['tokens']} " in out.getvalue(), out.getvalue())

# --- today's numbers: the table, and any early warning (a WARN line, not a failure) ---
for r in t["models"]:
    if r.get("share") is not None:
        print(f"     {r['model']}: window {r['usable']}, fixed ~{r['fixed_tokens']} tokens = {r['share']:.0%}, room {r['room']}")
for line in lines[:-1]:
    print(line)
print("\n".join(FAIL) or "prompt_budget_selftest: all ok")
sys.exit(1 if FAIL else 0)
