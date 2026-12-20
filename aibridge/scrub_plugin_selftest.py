#!/usr/bin/env python3
"""Selftest for the stray-fragment scrub in hermes_plugins/aibridge-jobs (step 0 of transform_llm_output): the router's Scrub, loaded from
router.py, on the final answer of turns the router did not serve (a pinned stack). Cleaned like the router; quoted runs and code kept; off
while the person writes in such a script (noted by pre_llm_call, last 4 messages, per session and turn, bounded); not again on a
local-first turn; idempotent on already-cleaned text; any failure leaves the answer unchanged and logs once. What is written in Spanish and
Russian is in locales/<tag>/scrub_plugin_selftest.data.json. Offline: python3 -I scrub_plugin_selftest.py"""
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
L = load("aibridge_lang", os.path.join(HERE, "aibridge_lang.py"))
ES, RU = L.data("scrub_plugin_selftest", "es"), L.data("scrub_plugin_selftest", "ru")
FRAGMENT, CLEAN, PART = RU["fragment"], RU["clean"], RU["part"]      # a stray Hangul word, the same without it, a CJK word to keep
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
CASES = [*RU["cases"], *ES["cases"], ("Text, \ub2e4\uc74c more text", "Text, more text")]       # (answer, what the person gets)
for text, want in CASES:
    check(f"pinned answer cleaned {text!r}", out(text) == want and r.Scrub().text(text) == want, repr(out(text)))
check("a cleaned answer is returned as the rewrite (Hermes stores what the person sees)",
      p.transform_llm_output(response_text=FRAGMENT, session_id="s", platform="api_server", turn_id="t1", model=PIN) == CLEAN)
check("a delegated subagent's and a cron answer are cleaned too", out(FRAGMENT, platform="subagent") == CLEAN and out(FRAGMENT, platform="cron") == CLEAN)
check("no model name given (older hook payload): cleaned", out(FRAGMENT, model=None) == CLEAN)

# kept: quoted, bracketed, backticks, next to a digit, longer or several runs, code fences, a whole foreign answer
KEEP = [*RU["keep"], "\u65e5\u672c\u8a9e\u306e\u30c6\u30ad\u30b9\u30c8\u3067\u3059"]           # the last one: a whole answer in Japanese
check("the cases of every language are there", len(CASES) == 10 and len(KEEP) == 12, (len(CASES), len(KEEP)))
for text in KEEP:
    check(f"kept {text!r}", p.transform_llm_output(response_text=text, session_id="s", platform="telegram", turn_id="k", model=PIN) is None)

# the router served the turn: it already cleaned it, no second pass
for m in ("local-first", "local-only"):
    check(f"model {m!r}: left to the router", p.transform_llm_output(response_text=FRAGMENT, session_id="s", platform="telegram", turn_id="lf", model=m) is None)

# idempotent: an answer already cleaned (by the router or by this hook) is not changed again
for text, want in CASES:
    check(f"idempotent on {want!r}", p.transform_llm_output(response_text=want, session_id="s", platform="telegram", turn_id="i", model=PIN) is None
          and out(out(text)) == out(text))

# off while the person writes in such a script (pre_llm_call notes it; the output hook cannot see the person's message)
p.pre_llm_call(session_id="cjk", platform="telegram", user_message=RU["asks"], turn_id="c1", conversation_history=[])
check("the person wrote CJK: the answer is untouched", out(PART, sid="cjk", turn="c1") == PART)
hist = [{"role": "user", "content": RU["how_to_say"]}, {"role": "assistant", "content": RU["so"]}] + \
       [{"role": "user", "content": f"{RU['question']} {i}"} for i in range(2)]
p.pre_llm_call(session_id="h", platform="api_server", user_message=RU["more"], turn_id="h1", conversation_history=hist + [{"role": "user", "content": RU["more"]}])
check("CJK in one of the last 4 messages (history): still off", out(PART, sid="h", turn="h1") == PART)
p.pre_llm_call(session_id="h2", platform="api_server", user_message=RU["and_this"], turn_id="h2", conversation_history=[{"role": "user", "content": RU["hi"]}])
check("the current message counts when the history does not carry it yet", out(PART, sid="h2", turn="h2") == PART)
p.pre_llm_call(session_id="h", platform="api_server", user_message=RU["fifth"], turn_id="h3",
               conversation_history=hist + [{"role": "user", "content": RU["more"]}, {"role": "user", "content": RU["fifth"]}])
check("five messages later: on again", out(PART, sid="h", turn="h3") == RU["part_clean"])
p.pre_llm_call(session_id="parts", platform="api_server", turn_id="p1",
               user_message=[{"type": "text", "text": RU["what_is_this"]}, {"type": "image_url", "image_url": {"url": "data:,"}}])
check("a message in parts (text + image) is read too", out(FRAGMENT, sid="parts", turn="p1") == FRAGMENT)
p.pre_llm_call(session_id="old", platform="telegram", user_message=RU["asks"], turn_id="c9")
check("the turn is remembered too (a compression can give it a new session id)", out(PART, sid="new", turn="c9") == PART)
p.pre_llm_call(session_id="cron-s", platform="cron", user_message=RU["translate"], turn_id="cr")
check("cron and subagent turns are noted as well (their answers are cleaned)", out(PART, sid="cron-s", turn="cr", platform="cron") == PART)
p.pre_llm_call(session_id="cjk", platform="telegram", user_message=RU["thanks"], turn_id="c2",
               conversation_history=[{"role": "user", "content": m} for m in ("a", "b", "c", RU["thanks"])])
check("the person stopped (last 4 plain): on again for the session", out(PART, sid="cjk", turn="c2") == RU["part_clean"])
for i in range(p.SCRUB_OFF_MAX + 50):
    p.note_person_script(f"b{i}", f"bt{i}", "\u4f60\u597d")
check("the off table is bounded and keeps the newest", len(p._SCRUB_OFF) <= p.SCRUB_OFF_MAX and ("s", f"b{p.SCRUB_OFF_MAX + 49}") in p._SCRUB_OFF)
p._SCRUB_OFF.clear()

# the scrub composes with the link filter (step 3) on the cleaned text
got = out(RU["with_link"])
check("scrub and link filter together", "\u90e8\u5206" not in got and "127.0.0.1" not in got, got)

# switch and failures: the answer is never lost
os.environ["AIBRIDGE_SCRUB"] = "0"
check("AIBRIDGE_SCRUB=0: untouched", out(FRAGMENT) == FRAGMENT)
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
check("a failing scrub leaves the answer unchanged", p.transform_llm_output(response_text=FRAGMENT, session_id="s", platform="telegram", turn_id="e1", model=PIN) is None)
check("... and the rest of the steps still run (link filter)", "127.0.0.1" not in out(RU["fragment_link"], turn="e2"))
check("... logged once", Count.n == 1, Count.n)
p._SCRUB["mod"] = None
check("router.py missing: unchanged", p.transform_llm_output(response_text=FRAGMENT, session_id="s", platform="telegram", turn_id="e3", model=PIN) is None)
_ctx = p.pre_llm_call(session_id="s", platform="telegram", user_message="\u4f60\u597d", turn_id="e4")
check("router.py missing: pre_llm_call still works and notes nothing", (_ctx is None or isinstance(_ctx, dict)) and not p._SCRUB_OFF)
p._SCRUB["mod"] = False
os.environ["AIBRIDGE_ROUTER_MODULE"] = os.path.join(TMP, "nothing.py")
check("the loader falls back to the repo's copy when the installed path is missing", p._router() is not None)
bad = os.path.join(TMP, "bad_router.py")
open(bad, "w").write("raise SystemError('broken')\n")
p._SCRUB["mod"] = False
os.environ["AIBRIDGE_ROUTER_MODULE"] = bad
check("a broken router.py: no scrub, no error", p._router() is None and out(FRAGMENT) == FRAGMENT)
check("the plugin still registers the same three hooks", (lambda: (lambda seen: (p.register(type("C", (), {"register_hook": lambda self, n, f: seen.append(n)})()), sorted(seen))[1])([]))()
      == ["post_tool_call", "pre_llm_call", "transform_llm_output"])

print(f"\n{'FAILED: ' + str(len(fails)) if fails else 'all passed'}")
sys.exit(1 if fails else 0)
