#!/usr/bin/env python3
"""Selftest for the stray-fragment scrub in hermes_plugins/aibridge-jobs (step 0 of transform_llm_output): the router's Scrub, loaded from
router.py, on the final answer of turns the router did not serve (a pinned stack). Cleaned like the router; quoted runs and code kept; off
while the person writes in such a script (noted by pre_llm_call, last 4 messages, per session and turn, bounded); not again on a
local-first turn; idempotent on already-cleaned text; any failure leaves the answer unchanged and logs once. Offline:
python3 -I scrub_plugin_selftest.py"""
import importlib.util
import logging
import os
import sys
import tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="scrub-plugin-selftest-")
os.environ["TRABAJOS_DIR"] = os.path.join(TMP, "ledger")               # an empty ledger: no job notice in these answers
os.environ["TRABAJOS_MODULE"] = os.path.join(HERE, "trabajos.py")
os.environ["GATEWAY_LOG"] = os.path.join(TMP, "gateway-log.jsonl")
os.environ["GATEWAYS_CONFIG"] = os.path.join(TMP, "gateways.json")
os.environ["AIBRIDGE_PREFS"] = os.path.join(TMP, "prefs.json")
os.environ["PUBLIC_LINKS_MODULE"] = os.path.join(HERE, "public_links.py")
os.environ["AIBRIDGE_ROUTER_MODULE"] = os.path.join(HERE, "router.py")
os.environ["AIBRIDGE_LANG_GUARD"] = "0"
os.environ.pop("AIBRIDGE_SCRUB", None)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


p = load("jobs_plugin_scrub", os.path.join(HERE, "hermes_plugins", "aibridge-jobs", "__init__.py"))
r = load("router_for_scrub_test", os.path.join(HERE, "router.py"))
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(name)


PIN = "nvidia/nemotron-3.5-super"           # a pinned stack: the provider's own model name, not the router's


def out(text, sid="s", turn="t", model=PIN, platform="telegram"):
    """What the person gets: the hook's rewrite, or the answer itself when it returns None."""
    got = p.transform_llm_output(response_text=text, session_id=sid, platform=platform, turn_id=turn, model=model)
    return text if got is None else got


check("the plugin loads router.py and its Scrub", p._router() is not None and callable(p._router().Scrub))

# a pinned stack's answer is cleaned exactly like the router cleans a local-first one
CASES = [("Это слово한어во в тексте", "Это словово в тексте"), ("Hola mundo日 qué tal", "Hola mundo qué tal"),
         ("Это ставка,部分 ставка выше", "Это ставка, ставка выше"), ("Итак, 部分 ставка выше", "Итак, ставка выше"),
         ("部分 ставка выше", "ставка выше"), ("Мы 지금 идём", "Мы идём"), ("Скажи 어디: здесь", "Скажи: здесь"),
         ("Готово 部分.", "Готово."), ("Text, 다음 more text", "Text, more text"), ("Абзац.\n\n部分 ставка", "Абзац.\n\nставка")]
for text, want in CASES:
    check(f"pinned answer cleaned {text!r}", out(text) == want and r.Scrub().text(text) == want, repr(out(text)))
check("a cleaned answer is returned as the rewrite (Hermes stores what the person sees)",
      p.transform_llm_output(response_text="Мы 지금 идём", session_id="s", platform="api_server", turn_id="t1", model=PIN) == "Мы идём")
check("a delegated subagent's and a cron answer are cleaned too", out("Мы 지금 идём", platform="subagent") == "Мы идём" and out("Мы 지금 идём", platform="cron") == "Мы идём")
check("no model name given (older hook payload): cleaned", out("Мы 지금 идём", model=None) == "Мы идём")

# kept: quoted, bracketed, backticks, next to a digit, longer or several runs, code fences, a whole foreign answer
KEEP = ["Он спросил «哪些» вчера", 'Он спросил "哪些" вчера', "Он спросил [哪些] вчера", "Слово `哪些` значит", "Город (圣何塞) там",
        "Глава 2 部分 первая", "Фраза 这是一个很长的句子 значит", "Фраза 你好 世界 значит", "日本語のテキストです",
        "Код:\n```\nx = 1  /* 注释 */ y\n```\nготово", "Слово مرحبا тут", "Обычный ответ без чужих букв."]
for text in KEEP:
    check(f"kept {text!r}", p.transform_llm_output(response_text=text, session_id="s", platform="telegram", turn_id="k", model=PIN) is None)

# the router served the turn: it already cleaned it, no second pass
for m in ("local-first", "local-only"):
    check(f"model {m!r}: left to the router", p.transform_llm_output(response_text="Мы 지금 идём", session_id="s", platform="telegram", turn_id="lf", model=m) is None)

# idempotent: an answer already cleaned (by the router or by this hook) is not changed again
for text, want in CASES:
    check(f"idempotent on {want!r}", p.transform_llm_output(response_text=want, session_id="s", platform="telegram", turn_id="i", model=PIN) is None
          and out(out(text)) == out(text))

# off while the person writes in such a script (pre_llm_call notes it; the output hook cannot see the person's message)
p.pre_llm_call(session_id="cjk", platform="telegram", user_message="Что значит 部分?", turn_id="c1", conversation_history=[])
check("the person wrote CJK: the answer is untouched", out("Это 部分 часть", sid="cjk", turn="c1") == "Это 部分 часть")
hist = [{"role": "user", "content": "Как сказать 你好?"}, {"role": "assistant", "content": "Так"}] + \
       [{"role": "user", "content": f"вопрос {i}"} for i in range(2)]
p.pre_llm_call(session_id="h", platform="api_server", user_message="ещё", turn_id="h1", conversation_history=hist + [{"role": "user", "content": "ещё"}])
check("CJK in one of the last 4 messages (history): still off", out("Это 部分 часть", sid="h", turn="h1") == "Это 部分 часть")
p.pre_llm_call(session_id="h2", platform="api_server", user_message="а 你好?", turn_id="h2", conversation_history=[{"role": "user", "content": "привет"}])
check("the current message counts when the history does not carry it yet", out("Это 部分 часть", sid="h2", turn="h2") == "Это 部分 часть")
p.pre_llm_call(session_id="h", platform="api_server", user_message="пятый", turn_id="h3",
               conversation_history=hist + [{"role": "user", "content": "ещё"}, {"role": "user", "content": "пятый"}])
check("five messages later: on again", out("Это 部分 часть", sid="h", turn="h3") == "Это часть")
p.pre_llm_call(session_id="parts", platform="api_server", turn_id="p1",
               user_message=[{"type": "text", "text": "Что это: 지금"}, {"type": "image_url", "image_url": {"url": "data:,"}}])
check("a message in parts (text + image) is read too", out("Мы 지금 идём", sid="parts", turn="p1") == "Мы 지금 идём")
p.pre_llm_call(session_id="old", platform="telegram", user_message="Что значит 部分?", turn_id="c9")
check("the turn is remembered too (a compression can give it a new session id)", out("Это 部分 часть", sid="new", turn="c9") == "Это 部分 часть")
p.pre_llm_call(session_id="cron-s", platform="cron", user_message="перевести 你好", turn_id="cr")
check("cron and subagent turns are noted as well (their answers are cleaned)", out("Это 部分 часть", sid="cron-s", turn="cr", platform="cron") == "Это 部分 часть")
p.pre_llm_call(session_id="cjk", platform="telegram", user_message="спасибо", turn_id="c2",
               conversation_history=[{"role": "user", "content": m} for m in ("a", "b", "c", "спасибо")])
check("the person stopped (last 4 plain): on again for the session", out("Это 部分 часть", sid="cjk", turn="c2") == "Это часть")
for i in range(p.SCRUB_OFF_MAX + 50):
    p.note_person_script(f"b{i}", f"bt{i}", "你好")
check("the off table is bounded and keeps the newest", len(p._SCRUB_OFF) <= p.SCRUB_OFF_MAX and ("s", f"b{p.SCRUB_OFF_MAX + 49}") in p._SCRUB_OFF)
p._SCRUB_OFF.clear()

# the scrub composes with the link filter (step 3) on the cleaned text
got = out("Смотри http://127.0.0.1:8080/x 部分 тут")
check("scrub and link filter together", "部分" not in got and "127.0.0.1" not in got, got)

# switch and failures: the answer is never lost
os.environ["AIBRIDGE_SCRUB"] = "0"
check("AIBRIDGE_SCRUB=0: untouched", out("Мы 지금 идём") == "Мы 지금 идём")
os.environ.pop("AIBRIDGE_SCRUB")


class Boom:
    ODD_SCRIPT = r.ODD_SCRIPT

    class Scrub:
        def __init__(self, *a, **k):
            raise RuntimeError("boom")


class Count(logging.Handler):
    n = 0

    def emit(self, record):
        if "fragment scrub failed" in record.getMessage():
            Count.n += 1


p.logger.addHandler(Count())
p._SCRUB["mod"] = Boom
check("a failing scrub leaves the answer unchanged", p.transform_llm_output(response_text="Мы 지금 идём", session_id="s", platform="telegram", turn_id="e1", model=PIN) is None)
check("... and the rest of the steps still run (link filter)", "127.0.0.1" not in out("Мы 지금 идём http://127.0.0.1:9/x", turn="e2"))
check("... logged once", Count.n == 1, Count.n)
p._SCRUB["mod"] = None
check("router.py missing: unchanged", p.transform_llm_output(response_text="Мы 지금 идём", session_id="s", platform="telegram", turn_id="e3", model=PIN) is None)
_ctx = p.pre_llm_call(session_id="s", platform="telegram", user_message="你好", turn_id="e4")
check("router.py missing: pre_llm_call still works and notes nothing", (_ctx is None or isinstance(_ctx, dict)) and not p._SCRUB_OFF)
p._SCRUB["mod"] = False
os.environ["AIBRIDGE_ROUTER_MODULE"] = os.path.join(TMP, "nothing.py")
check("the loader falls back to the repo's copy when the installed path is missing", p._router() is not None)
bad = os.path.join(TMP, "bad_router.py")
open(bad, "w").write("raise SystemError('broken')\n")
p._SCRUB["mod"] = False
os.environ["AIBRIDGE_ROUTER_MODULE"] = bad
check("a broken router.py: no scrub, no error", p._router() is None and out("Мы 지금 идём") == "Мы 지금 идём")
check("the plugin still registers the same three hooks", (lambda: (lambda seen: (p.register(type("C", (), {"register_hook": lambda self, n, f: seen.append(n)})()), sorted(seen))[1])([]))()
      == ["post_tool_call", "pre_llm_call", "transform_llm_output"])

print(f"\n{'FAILED: ' + str(len(fails)) if fails else 'all passed'}")
sys.exit(1 if fails else 0)
