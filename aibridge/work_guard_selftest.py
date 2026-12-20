#!/usr/bin/env python3
"""Selftest of the aibridge-jobs claimed-work guard (transform_llm_output step 5): a reply that says work is under way / on its way / sent,
with no work tool call in its turn and nothing in the job ledger, gets one fixed line at the end; the model's text is never changed.
Offline, temp files only: python3 -I work_guard_selftest.py"""
import importlib.util, json, os, sys, tempfile, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
for k, v in {"TRABAJOS_DIR": "ledger", "GATEWAY_LOG": "gateway-log.jsonl", "AIBRIDGE_PREFS": "prefs.json", "AIBRIDGE_JOBS_DIR": "jobs",
             "AGENDA_FILE": "agenda.json", "ROUTER_EARLY_SIGNALS": "signals.jsonl", "ROUTER_CONSENT_FILE": "consent.json",
             "GATEWAYS_CONFIG": "gateways.json"}.items():
    os.environ[k] = os.path.join(TMP, v)
os.environ["TRABAJOS_MODULE"] = os.path.join(HERE, "trabajos.py")
os.environ["AIBRIDGE_ROUTER_MODULE"] = os.path.join(HERE, "router.py")
os.environ["AIBRIDGE_LANG_GUARD"] = "0"          # the language check has its own test; here its counter lines would mix with ours
os.environ.pop("AIBRIDGE_WORK_GUARD", None)
os.makedirs(os.environ["AIBRIDGE_JOBS_DIR"], exist_ok=True)
spec = importlib.util.spec_from_file_location("jobs_plugin", os.path.join(HERE, "hermes_plugins", "aibridge-jobs", "__init__.py"))
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
ES, RU = p.L.data("work_guard_selftest", "es"), p.L.data("work_guard_selftest", "ru")
t = p._ledger()
rl = p._replylang()
SIG = rl.SIGNALS
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        fails.append(name)


def reset(prefs=None):
    _st_shutil.rmtree(t.ROOT, ignore_errors=True)
    for n in os.listdir(os.environ["AIBRIDGE_JOBS_DIR"]):
        os.remove(os.path.join(os.environ["AIBRIDGE_JOBS_DIR"], n))
    p._state.update(sig=None, data=None)
    p._TURN_WORK.clear()
    rl._SIG_RECENT.clear()
    for f in (SIG, os.environ["AIBRIDGE_PREFS"]):
        if os.path.exists(f):
            os.remove(f)
    if prefs is not None:
        json.dump(prefs, open(os.environ["AIBRIDGE_PREFS"], "w"))


_n = [0]


def out(text, platform="telegram", tool=None, session="s", turn=None):
    """transform_llm_output for one new turn, after an optional tool call (name, args) in that same turn."""
    _n[0] += 1
    turn = turn if turn is not None else f"turn-{_n[0]}"
    p.pre_llm_call(session_id=session, platform=platform, user_message=ES["hello"], turn_id=turn)
    if tool:
        p.post_tool_call(tool_name=tool[0], args=tool[1], result="{}", session_id=session, turn_id=turn)
    return p.transform_llm_output(response_text=text, session_id=session, platform=platform, turn_id=turn, model="m")


def signals():
    try:
        return [json.loads(x) for x in open(SIG) if x.strip()]
    except OSError:
        return []


ES_LINE, EN_LINE, RU_LINE = (p.WORK_GUARD_TEXT["none"][x] for x in ("es", "en", "ru"))
PEND_ES = p.WORK_GUARD_TEXT["pend"]["es"]
INCIDENT = ES["incident"]

check("the plugin finds the router's claims_work", callable(getattr(p._router(), "claims_work", None)), True)
check("es: the two lines, the words stored replies already hold", [p.WORK_GUARD_TEXT[k]["es"] for k in ("none", "pend")], ES["lines"])
check("ru: the two lines, the words stored replies already hold", [p.WORK_GUARD_TEXT[k]["ru"] for k in ("none", "pend")], RU["lines"])

# --- the incident
reset()
got = out(INCIDENT)
check("incident: no tool call, empty ledger: the Spanish line at the end", got, INCIDENT + "\n\n" + ES_LINE)
check("incident: the model's text is kept as it was, in front", isinstance(got, str) and got.startswith(INCIDENT), True)
check("incident: one early-alert line, the category and the language only", [(x.get("cat"), x.get("k"), x.get("src"), sorted(x)) for x in signals()],
      [("fake_work", "es", "plugin", ["cat", "k", "n", "src", "ts"])])
check("incident: the signal carries no text of the reply", ES["pictures_word"] in open(SIG, encoding="utf-8").read() if os.path.exists(SIG) else "missing", False)
reset()
check("the shell's `jobs` builtin in the same turn does not count as work", out(INCIDENT, tool=("terminal", {"command": "jobs"})), INCIDENT + "\n\n" + ES_LINE)
check("a read-only tool (web_search) does not count either", out(INCIDENT, tool=("web_search", {"query": "cats"})), INCIDENT + "\n\n" + ES_LINE)
check("`gateway image` in the foreground counts: no line", out(INCIDENT, tool=("terminal", {"command": "gateway image 'cats' /workdir/g.png"})), None)
check("a background terminal command counts: no line", out(INCIDENT, tool=("terminal", {"command": "sleep 1", "background": True})), None)
check("`trabajos plan` counts: no line", out(INCIDENT, tool=("terminal", {"command": "trabajos plan 'video' -- gateway makevideo x"})), None)
check("any other tool that is not read-only counts (image_generate)", out(INCIDENT, tool=("image_generate", {"prompt": "cats"})), None)
check("a tool call in ANOTHER turn does not cover this one", (out("ok", tool=("image_generate", {})), out(INCIDENT)), (None, INCIDENT + "\n\n" + ES_LINE))

# --- the ledger
reset()
t.start("render alfa", "image", "gateway image 'a' /workdir/a.png", pid=os.getpid())
check("a job running from an earlier turn: no line", out(INCIDENT), None)
reset()
e = t.start("queued gpu", "image", "gateway image 'b' /workdir/b.png", pid=os.getpid())
t.note(e, t.WAIT_NOTE + " (2 ahead)")
check("a job waiting in the GPU queue is running too: no line", out(INCIDENT), None)
reset()
e = t.start("done", "image", "gateway image 'c' /workdir/c.png", now=int(time.time()) - 300)
t.finish(e, 0, now=int(time.time()) - 120)
check("a job done fine 2 minutes ago backs an 'I already sent it': no line", out(ES["sent_it"]), None)
reset()
e = t.start("old done", "image", "gateway image 'd' /workdir/d.png", now=int(time.time()) - 3 * 3600)
t.finish(e, 0, now=int(time.time()) - 2 * 3600)
check("'already sent' is not looked at by the guard (it may be an earlier turn's work, or a send the ledger does not track)",
      [out(x) for x in (ES["sent_it"], ES["sent_a_while_ago"], ES["mailed_it"],
                        "I've already sent it.", RU["sent_it_ru"])], [None] * 5)
reset()
t.plan("planned video", "gateway makevideo --secs 5 -- 'p' /workdir/v.mp4")
check("only a queued job that never started: the pending line", out(INCIDENT), INCIDENT + "\n\n" + PEND_ES)
check("its early-alert line says pend", [x.get("k") for x in signals()], ["pend"])
reset()
json.dump({"aviso": "a1", "title": "render", "started": int(time.time()), "timeout_min": 60}, open(os.path.join(os.environ["AIBRIDGE_JOBS_DIR"], "a1.json"), "w"))
check("a live 'on job end' aviso: no line", out(INCIDENT), None)
reset()
os.makedirs(t.ROOT, exist_ok=True)
open(os.path.join(t.ROOT, "ledger.json"), "w").write("{}")
_load = t.load
t.load = lambda: (_ for _ in ()).throw(RuntimeError("broken ledger"))
check("a ledger that cannot be read: no line, the reply untouched", out(INCIDENT), None)
t.load = _load
reset()
check("no ledger file at all: the line", out(INCIDENT), INCIDENT + "\n\n" + ES_LINE)

# --- what is not a claim, or is backed by the reply itself
reset()
for text in ES["no_claim"] + RU["no_claim"] + ["When you confirm, I'll send them."]:
    check(f"no line: {text[:40]!r}", out(text), None)

# --- the incident's other phrases, and status reports about third parties (job-search stacks say these all the time)
reset()
for text in ES["es_claims"]:
    check(f"es claim, the line: {text[:40]!r}", out(text), text + "\n\n" + ES_LINE)
for text in ES["third_party"] + RU["third_party"] + ["Your application is in progress at the company."]:
    check(f"a third party's status, no line: {text[:40]!r}", out(text), None)

# --- languages
reset()
check("en: a claim in English, English line", out("The video is being rendered, I'll send it once it's ready. " * 1), "The video is being rendered, I'll send it once it's ready. \n\n" + EN_LINE)
check("ru: Cyrillic with no prefs: the Russian line", out(RU["images_coming_ru"]),
      RU["images_coming_ru_nl"] + RU_LINE)
for text in ("I'm generating the 5 images now.", "🎨 I'm generating your images now, I'll send them when they're ready.", "Generating your images now!",
             "I'll generate them now."):
    check(f"en: a short or emoji-first English claim with no prefs gets the English line: {text[:30]!r}", out(text), text + "\n\n" + EN_LINE)
check("ru: a short Russian promise", out(RU["will_make_five_ru"]), RU["will_make_five_ru_nl"] + RU_LINE)
reset(prefs={"lang": "ru"})
check("the /settings language wins over the reply's script", out(INCIDENT), INCIDENT + "\n\n" + RU_LINE)
reset()

# --- where it runs
check("cron: no line", out(INCIDENT, platform="cron"), None)
check("a delegated subagent: no line", out(INCIDENT, platform="subagent"), None)
os.environ["AIBRIDGE_WORK_GUARD"] = "0"
check("AIBRIDGE_WORK_GUARD=0: no line", out(INCIDENT), None)
os.environ.pop("AIBRIDGE_WORK_GUARD")

# --- order with the other steps
reset()
e = t.start("broken", "video", "gateway makevideo -- 'x' /workdir/r.mp4", now=int(time.time()) - 600)
t.finish(e, 3, reason="boom", now=int(time.time()) - 60)
got = out(INCIDENT)
check("a failed-job notice (step 2) goes in front and the guard is skipped", (isinstance(got, str) and got.endswith(INCIDENT), ES_LINE in (got or "")), (True, False))
reset()
got = out(ES["claim_with_link"])
check("the link filter still works on the body and the line goes at the end",
      (isinstance(got, str) and "http://gitea:3000" not in got, (got or "").endswith("\n\n" + ES_LINE)), (True, True))
check("the line is not added twice", out(INCIDENT + "\n\n" + ES_LINE), None)

# --- bookkeeping
reset()
for i in range(p.TURN_WORK_MAX + 50):
    p.post_tool_call(tool_name="image_generate", args={}, result="{}", session_id=f"s{i}", turn_id=f"t{i}")
check("the per-turn table stays bounded", len(p._TURN_WORK) <= p.TURN_WORK_MAX, True)
reset()
p.pre_llm_call(session_id="sx", platform="telegram", user_message=ES["hello"])
p.post_tool_call(tool_name="image_generate", args={}, result="{}", session_id="sx")
check("no turn id: the session key backs the turn", p.transform_llm_output(response_text=INCIDENT, session_id="sx", platform="telegram", turn_id=None), None)
p.pre_llm_call(session_id="sx", platform="telegram", user_message=ES["and_another"])
check("the next turn of that session starts empty", p.transform_llm_output(response_text=INCIDENT, session_id="sx", platform="telegram", turn_id=None),
      INCIDENT + "\n\n" + ES_LINE)
reset()
for tool in (("tool_search", {"query": "image"}), ("tool_describe", {"name": "image_generate"}), ("todo_list", {}), ("read_terminal", {}),
             ("x_search", {"query": "x"}), ("video_analyze", {}), ("process_manage", {"action": "list"}), ("process_manage", {"action": "poll", "session_id": "p"})):
    check(f"a read-only call does not back a claim: {tool[0]} {tool[1].get('action', '')}".rstrip(), out(INCIDENT, tool=tool), INCIDENT + "\n\n" + ES_LINE)
check("process_manage that writes or kills counts as work", out(INCIDENT, tool=("process_manage", {"action": "submit", "session_id": "p"})), None)
check("is_work_call: the table", [p.is_work_call(*c) for c in (("terminal", {"command": "ls -la"}), ("terminal", {"command": "gateway makevideo x"}),
                                                                ("read_file", {}), ("send_message", {}), (None, None), ("terminal", "nonsense"))],
      [False, True, False, True, False, False])
print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("work_guard_selftest: all ok")
