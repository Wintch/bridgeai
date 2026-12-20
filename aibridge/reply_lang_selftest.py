#!/usr/bin/env python3
"""Selftest for the reply-language guard (hermes_plugins/aibridge-jobs/replylang.py and its use in the plugin): the language of a reply
by script and stopwords (es/ru/en and the usual wrong ones: French, Portuguese, Italian, German, CJK), mixed text, code blocks, links,
names, short replies; what counts as a slip with a chosen language and with none; the line added to the turn; the counter line; the one
correction for the next turn; and that the reply itself is never changed. Offline, no model: python3 -I reply_lang_selftest.py"""
import importlib.util
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="reply-lang-selftest-")
PLUGIN_DIR = os.path.join(HERE, "hermes_plugins", "aibridge-jobs")
PREFS, GW, SIG = (os.path.join(TMP, n) for n in ("prefs.json", "gateways.json", "signals.jsonl"))
os.environ.update(AIBRIDGE_PREFS=PREFS, GATEWAYS_CONFIG=GW, ROUTER_EARLY_SIGNALS=SIG, TRABAJOS_DIR=os.path.join(TMP, "ledger"),
                  TRABAJOS_MODULE=os.path.join(HERE, "trabajos.py"))
os.environ.pop("AIBRIDGE_LANG_GUARD", None)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


rl = load("replylang_under_test", os.path.join(PLUGIN_DIR, "replylang.py"))
p = load("jobs_plugin_under_test", os.path.join(PLUGIN_DIR, "__init__.py"))
data = lambda lang: rl.L.data("reply_lang_selftest", lang)
ES, RU = data("es"), data("ru")
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(name)


ES_TEXT = (ES["reply"])
ES_VOSEO_TEXT = ES["reply_voseo"]
RU_TEXT = (RU["reply"])
EN_TEXT = ("Done, I checked the state of the jobs. The first one finished fine and the second is still in the queue, so I will wait "
      "for it to finish before I start the next one. If you want, I can show you the result afterwards.")
FR_TEXT = (data("fr")["reply"])
PT_TEXT = (data("pt")["reply"])
IT_TEXT = (data("it")["reply"])
DE_TEXT = (data("de")["reply"])
ZH_TEXT = "好的，我已经检查了任务的状态。第一个任务已经顺利完成，第二个任务还在队列中，所以我会等它完成之后再启动下一个任务。"

# --- detect: one language, clear text
for name, text, want in (("Spanish", ES_TEXT, "es"), ("Spanish with voseo", ES_VOSEO_TEXT, "es"), ("Russian", RU_TEXT, "ru"), ("English", EN_TEXT, "en"),
                         ("French", FR_TEXT, "fr"), ("Portuguese", PT_TEXT, "pt"), ("Italian", IT_TEXT, "it"), ("German", DE_TEXT, "de"), ("Chinese", ZH_TEXT, "zh")):
    got = rl.detect(text)
    check(f"detect: {name} text is {want}", got == want, got)
check("detect: Ukrainian text is uk, not Russian", rl.detect(RU["ukrainian"]) == "uk")

# --- detect: not sure means None, never a guess
check("detect: a short reply is not judged", rl.detect(ES["short_reply"]) is None and rl.detect("Done, check the file.") is None and rl.detect("") is None)
check("detect: None is safe", rl.detect(None) is None)
check("detect: a text that is only names and identifiers is not judged",
      rl.detect("María José Fernández, Pavel Ivanov, Jean-Luc Picard, Giovanni Rossi, Hans Müller, Ana Sofía Pereira, Tomás Ortega") is None)
mixed = RU["mixed_reply"]
check("detect: a real mixture of Russian and English is not one language", rl.detect(mixed) is None, rl.detect(mixed))
check("detect: Spanish with a few English technical terms is still Spanish",
      rl.detect(ES["es_with_terms"]) == "es")
check("detect: Russian with Latin product names is still Russian",
      rl.detect(RU["ru_with_products"]) == "ru")
check("detect: a text equally close to two languages is not judged", rl.detect("hotel restaurant information international center " * 4) is None)

# --- detect: code, links, paths, numbers, mentions are not read
CODE = "```python\n" + "def the_function(self, what, for_, with_): return the_value and not that_one if this else those_ones\n" * 6 + "```\n"
check("detect: a Spanish reply around a code block full of English words is Spanish", rl.detect(ES_TEXT + "\n" + CODE + ES_VOSEO_TEXT) == "es")
check("detect: an unclosed code fence hides the rest, so a short reply before it is not judged", rl.detect(ES["unclosed_fence"] + EN_TEXT * 3) is None)
check("detect: an English reply is English even with Spanish file names and a Spanish link",
      rl.detect(EN_TEXT + ES["spanish_paths"]) == "en")
check("detect: links, paths and MEDIA lines alone are not a language", rl.detect("MEDIA:/workdir/descargas/video_final.mp4 https://example.com/some/long/path/to/the/file.html " * 3) is None)
check("detect: inline code is skipped", rl.detect("`the and you for that with this` " * 6 + ES_TEXT) == "es")

# --- expected(): same order as router.person_lang
def put(path, obj):
    if obj is None:
        if os.path.exists(path):
            os.remove(path)
    else:
        json.dump(obj, open(path, "w"))


put(PREFS, None)
put(GW, None)
check("expected: no files, none", rl.expected() is None)
put(GW, {"lang": "ru"})
check("expected: the stack's lang when the person chose nothing", rl.expected() == "ru")
put(PREFS, {"voice": "x"})
check("expected: a prefs file without lang does not hide the stack's", rl.expected() == "ru")
put(PREFS, {"lang": "es"})
check("expected: the person's choice wins over the stack's", rl.expected() == "es")
put(PREFS, {"lang": "auto"})
check("expected: auto means follow the message, whatever the stack says", rl.expected() is None)
put(PREFS, {"lang": "fr"})
put(GW, {"lang": "de"})
check("expected: a language outside es/ru/en is ignored", rl.expected() is None)
open(PREFS, "w").write("{not json")
put(GW, {"lang": "en"})
check("expected: an unreadable prefs file falls to the stack's", rl.expected() == "en")
put(PREFS, None)
put(GW, None)

# --- slip(): chosen language
check("slip, chosen es: a French reply is a slip (fr)", rl.slip(FR_TEXT, "es") == "fr")
check("slip, chosen es: a Spanish reply is fine", rl.slip(ES_TEXT, "es") is None)
check("slip, chosen es: an English reply is a slip", rl.slip(EN_TEXT, "es") == "en")
check("slip, chosen es: a Russian reply is a slip", rl.slip(RU_TEXT, "es") == "ru")
check("slip, chosen ru: a Spanish reply is a slip", rl.slip(ES_TEXT, "ru") == "es")
check("slip, chosen ru: a Russian reply is fine, with English product names in it",
      rl.slip(RU["ru_products_short"], "ru") is None)
check("slip, chosen en: a Chinese reply is a slip (zh)", rl.slip(ZH_TEXT, "en") == "zh")
check("slip, chosen es: a short or doubtful reply is never a slip", rl.slip("Oui, c'est fait.", "es") is None and rl.slip(mixed, "es") is None)
check("slip, chosen es: Spanish with code and links is fine", rl.slip(ES_TEXT + "\n" + CODE + " https://example.com/x", "es") is None)
# --- slip(): none chosen (auto): only what is outside es/ru/en
check("slip, auto: a French reply is a slip", rl.slip(FR_TEXT, None) == "fr")
check("slip, auto: Portuguese, Italian, German and Chinese replies are slips",
      [rl.slip(t, None) for t in (PT_TEXT, IT_TEXT, DE_TEXT, ZH_TEXT)] == ["pt", "it", "de", "zh"])
check("slip, auto: Spanish, Russian and English replies are never slips (the plugin cannot see which language the person wrote in)",
      [rl.slip(t, None) for t in (ES_TEXT, RU_TEXT, EN_TEXT, ES_VOSEO_TEXT)] == [None] * 4)

# --- bounded time: one long token without spaces, or many email-like tokens, used to take seconds to minutes (per-position regex)
import time as _t
for name, blob in (("a 200 KB token without spaces", "x" * 200000), ("50k email-like tokens", "a@" * 50000),
                   ("2 MB of base64-like text", "QUJD" * 500000), ("long ordinary prose", (ES_TEXT + " ") * 3000)):
    t0 = _t.monotonic(); rl.detect(blob); dt = _t.monotonic() - t0
    check(f"detect is fast on {name} ({dt:.3f} s)", dt < 0.5, dt)
check("detect: a long Spanish text after a huge token is still judged on its first 30k characters",
      rl.detect(ES_TEXT * 20 + " " + "y" * 100000) == "es")
check("detect: a reply that is only emoji is not judged", rl.detect("🙂🎉👍 " * 40) is None)
check("line: the correction leaves room for a language the person asked for",
      "unless the person asked for another language" in rl.guard_line("es", ES["hello"], "fr"))
# --- guard_line
check("line, auto: names the three languages and says an automatic notice is not the person",
      "Spanish, Russian or English" in rl.guard_line(None) and "Background process" in rl.guard_line(None) and "French" in rl.guard_line(None))
check("line, chosen: names the language and ranks it over the message and tool output",
      "Reply language: Russian." in rl.guard_line("ru") and "tool output" in rl.guard_line("ru"))
check("line, chosen: skipped when the message already carries its [reply in X] tag", rl.guard_line("ru", RU["tagged_hi"]) == "")
check("line, chosen: a different tag text is not mistaken for ours", rl.guard_line("ru", ES["klingon_hello"]) != "")
check("line, correction: names the wrong language and the right one",
      "Your last reply was in French" in rl.guard_line("es", ES["hello"], "fr") and "write this one in Spanish" in rl.guard_line("es", ES["hello"], "fr"))
check("line, correction without a chosen language asks for the person's language, never a specific one",
      "write this one in the person's language" in rl.guard_line(None, ES["hello"], "pt"))
check("line: the same inputs give the same bytes (the provider's prompt cache stays valid)", rl.guard_line(None) == rl.guard_line(None) and rl.guard_line("es") == rl.guard_line("es"))
check("line: short (under 400 characters with the correction)", len(rl.guard_line("es", ES["hello"], "fr")) < 400 and len(rl.guard_line(None, "", "pt")) < 500)

# --- the plugin: counter, correction, kill switch, the reply is never changed
def sig_lines():
    try:
        return [json.loads(l) for l in open(SIG).read().splitlines()]
    except OSError:
        return []


def reset_plugin():
    p._LANG_SLIPS.clear()
    rl._SIG_RECENT.clear()
    p._state.update(sig=None, data=None)
    if os.path.exists(SIG):
        os.remove(SIG)


reset_plugin()
check("the plugin loads replylang", p._replylang() is not None)
put(PREFS, {"lang": "es"})
check("a Spanish reply with Spanish chosen: no counter and the reply is left alone",
      p.transform_llm_output(response_text=ES_TEXT, session_id="s1", platform="telegram", turn_id="t1") is None and sig_lines() == [])
out = p.transform_llm_output(response_text=FR_TEXT, session_id="s1", platform="telegram", turn_id="t2")
check("a French reply with Spanish chosen: the reply is NOT changed (None = leave it)", out is None, out)
check("... and exactly one counter line is written: wrong_lang, k fr, src plugin, no text",
      len(sig_lines()) == 1 and sig_lines()[0]["cat"] == "wrong_lang" and sig_lines()[0].get("k") == "fr" and sig_lines()[0]["src"] == "plugin"
      and FR_TEXT[:20] not in open(SIG).read(), sig_lines())
ctx = p.pre_llm_call(session_id="s1", platform="telegram", user_message="[IMPORTANT: Background process proc_1 completed (exit code 0)]")
check("the next turn gets the standing line and the one correction",
      ctx and "Reply language: Spanish." in ctx["context"] and "Your last reply was in French: write this one in Spanish, unless the person asked for another language." in ctx["context"], ctx)
ctx = p.pre_llm_call(session_id="s1", platform="telegram", user_message=ES["hello"])
check("the turn after that: the correction is gone", ctx and "Your last reply" not in ctx["context"] and "Reply language: Spanish." in ctx["context"], ctx)
p.transform_llm_output(response_text=FR_TEXT, session_id="s2", platform="telegram", turn_id="t3")
p.transform_llm_output(response_text=ES_TEXT, session_id="s2", platform="telegram", turn_id="t4")
ctx = p.pre_llm_call(session_id="s2", platform="telegram", user_message=ES["hello"])
check("a slip that the next reply already fixed leaves no correction", ctx and "Your last reply" not in ctx["context"], ctx)
p.transform_llm_output(response_text=FR_TEXT, session_id="s3", platform="telegram", turn_id="t5")
ctx = p.pre_llm_call(session_id="s4", platform="telegram", user_message=ES["hello"])
check("a correction belongs to its own session", ctx and "Your last reply" not in ctx["context"], ctx)
HIST = [{"role": "user", "content": RU["help_understand"]}, {"role": "assistant", "content": "..."}]
_real_expected = p._replylang().expected
p._replylang().expected = lambda *a, **k: None      # auto: neither the person nor the stack chose a language (novedades)
ctx = p.pre_llm_call(session_id="s5", platform="telegram", user_message=rl.DEFAULT_CAPTION + " [Image attached at: /x/img.jpg]", conversation_history=HIST)
check("plugin: a picture alone after Russian messages gets the Russian line (history from pre_llm_call)",
      ctx and "Write this reply in Russian" in ctx["context"], ctx)
p._replylang().expected = _real_expected
n_before = len(sig_lines())
p.transform_llm_output(response_text=FR_TEXT, session_id="sub1", platform="subagent", turn_id="t6")
ctx = p.pre_llm_call(session_id="sub1", platform="telegram", user_message=ES["hello"])
check("a delegated subagent's reply is not judged: no counter line and no correction for its session",
      len(sig_lines()) == n_before and ctx and "Your last reply" not in ctx["context"], (n_before, sig_lines(), ctx))
check("a message that already has the [reply in X] tag gets no standing line",
      "Reply language" not in ((p.pre_llm_call(session_id="s5", platform="telegram", user_message=ES["hello"] + " [reply in Spanish]") or {}).get("context") or ""))

put(PREFS, None)
reset_plugin()
check("no language chosen: the standing line allows only Spanish, Russian, English",
      "Do not drift into French" in p.pre_llm_call(session_id="a", platform="api_server", user_message=RU["privet"])["context"])
check("no language chosen: a Spanish reply to anyone is not a slip", p.transform_llm_output(response_text=ES_TEXT, session_id="a", platform="api_server") is None and sig_lines() == [])
p.transform_llm_output(response_text=FR_TEXT, session_id="a", platform="api_server")
ctx = p.pre_llm_call(session_id="a", platform="api_server", user_message=RU["privet"])["context"]
check("no language chosen: a French reply is counted and corrected without naming a language to switch to",
      sig_lines() and sig_lines()[0].get("k") == "fr" and "write this one in the person's language" in ctx, (sig_lines(), ctx))

# the notice and the language check share the one hook: the job notice still goes in front, the counter is still written
reset_plugin()
t = p._ledger()
c1 = t.start("clip v2", "video", "gateway makevideo --secs 5 -- 'a car' /workdir/descargas/v2.mp4", pid=None)
t.finish(c1, 143, state="cortado", reason="stopped by a signal")
put(PREFS, {"lang": "es"})
out = p.transform_llm_output(response_text=FR_TEXT, session_id="n1", platform="telegram", turn_id="n")
check("a cut-job notice and a wrong-language reply in one turn: the notice is put in front, the reply text after it is unchanged, one counter",
      isinstance(out, str) and out.startswith("⚠️") and out.endswith(FR_TEXT) and len(sig_lines()) == 1, (out or "")[:80])

# --- the Spanish register (voseo and tuteo must not mix for a voseo speaker)
check("the register instruction the model reads, word for word", rl.REGISTER_LINE == ES["register_line"], rl.REGISTER_LINE)
for text, want in ES["register_cases"] + [("ok", None), (ES["tagged_tell_me_turn"], "vos")]:
    check(f"register({text!r}) = {want}", rl.register(text) == want, rl.register(text))
check("register: a message with no clear form keeps the previous one", rl.register(ES["ok_go"], "vos") == "vos" and rl.register(ES["thanks"], "tu") == "tu")
check("register: tu forms switch it back", rl.register(ES["can_you_tell_me"], "vos") == "tu")
check("line: voseo adds the register sentence last (Spanish chosen)", rl.guard_line("es", ES["hello"], None, "vos").endswith(rl.REGISTER_LINE))
check("line: voseo with no choice too", rl.guard_line(None, ES["hello"], None, "vos").endswith(rl.REGISTER_LINE))
check("line: voseo even when the message already carries its tag", rl.guard_line("es", ES["tagged_tell_me"], None, "vos") == rl.REGISTER_LINE)
check("line: no register sentence for Russian or English, nor for the tu forms", rl.REGISTER_LINE not in rl.guard_line("ru", "x", None, "vos")
      and rl.REGISTER_LINE not in rl.guard_line("en", "x", None, "vos") and rl.REGISTER_LINE not in rl.guard_line("es", "x", None, "tu"))
check("line with the register: still short", len(rl.guard_line("es", ES["hello"], "fr", "vos")) < 600)

# --- a picture with no words: Hermes's English caption is not the person's language ---
CAP = ("What do you see in this image?  [Image attached at: /root/.hermes/cache/documents/native-inputs/x/img_1.jpg] [screenshot] "
       "Reply language: only Spanish, Russian or English, the language the person writes in")
check("caption_only: the bare caption with image hints and our line", rl.caption_only(CAP) and rl.caption_only(rl.DEFAULT_CAPTION))
check("caption_only: the person's own words after it are not caption-only",
      not rl.caption_only(rl.DEFAULT_CAPTION + RU["what_error"]) and not rl.caption_only(ES["what_do_you_see"]))
check("person_lang: short Russian messages still say Russian (Cyrillic majority)",
      rl.person_lang([RU["help_understand"], RU["privet_bang"]]) == "ru")
check("person_lang: a Spanish history", rl.person_lang([ES["history_help"],
                                                         ES["history_work"]]) == "es")
check("person_lang: earlier captions are left out, nothing clear -> None", rl.person_lang([CAP, "ok"]) is None)
ln = rl.guard_line(None, CAP, None, None, "ru")
check("line, auto + caption-only + Russian before: names Russian and says the caption is not theirs",
      ln.startswith("Reply language: Russian.") and "automatic caption" in ln and "Write this reply in Russian" in ln, ln)
ln = rl.guard_line(None, CAP, None, None, None)
check("line, auto + caption-only + no history: no English because of the caption", "not in English because of the caption" in ln, ln)
check("line, a chosen language wins over the caption case", rl.guard_line("es", CAP).startswith("Reply language: Spanish."))
check("line, auto + a real message: unchanged", rl.guard_line(None, ES["hello"]) == rl.guard_line(None))
reset_plugin()
p._REGISTERS.clear()
ctx1 = p.pre_llm_call(session_id="v", platform="telegram", user_message=ES["turn_vos"])["context"]
ctx2 = p.pre_llm_call(session_id="v", platform="telegram", user_message="[Sat 2026-11-24 01:45:00 -03] ok")["context"]
ctx3 = p.pre_llm_call(session_id="w", platform="telegram", user_message="[Sat 2026-11-24 01:45:00 -03] ok")["context"]
ctx4 = p.pre_llm_call(session_id="v", platform="telegram", user_message=ES["turn_tu"])["context"]
check("plugin: voseo gives the register line; a short 'ok' in the same session keeps it", ctx1.endswith(rl.REGISTER_LINE) and ctx2.endswith(rl.REGISTER_LINE), ctx2[-200:])
check("plugin: another session does not inherit it, and tu forms drop it", rl.REGISTER_LINE not in ctx3 and rl.REGISTER_LINE not in ctx4)
p._REGISTERS.clear()

# the ledger block and the language line share the context, the line last
reset_plugin()
c2 = t.start("clip v3", "video", "gateway makevideo --secs 5 -- 'a bus' /workdir/descargas/v3.mp4", pid=None)
ctx = p.pre_llm_call(session_id="c", platform="telegram", user_message=ES["hello"])["context"]
check("the ledger block comes first and the language line last", "clip v3" in ctx and ctx.rstrip().endswith("or your notes are in, unless the person asks for another language.")
      and ctx.index("clip v3") < ctx.index("Reply language"), ctx[-200:])

# cron, subagents, kill switch, errors
check("cron gets no line and no counter", p.pre_llm_call(session_id="x", platform="cron", user_message="job") is None
      and p.transform_llm_output(response_text=FR_TEXT, session_id="x", platform="cron") is None)
check("a delegated subagent gets no line", p.pre_llm_call(session_id="x", platform="telegram", parent_session_id="p", user_message="job") is None)
reset_plugin()
os.environ["AIBRIDGE_LANG_GUARD"] = "0"
check("AIBRIDGE_LANG_GUARD=0: no line, no counter, no correction", "Reply language" not in ((p.pre_llm_call(session_id="k", platform="telegram", user_message=ES["hello"]) or {}).get("context") or "")
      and (p.transform_llm_output(response_text=FR_TEXT, session_id="k", platform="telegram"), sig_lines())[1] == [] and p._LANG_SLIPS == {})
del os.environ["AIBRIDGE_LANG_GUARD"]
rl_saved = p._rl["mod"]
p._rl["mod"] = None
check("without replylang the turn is untouched and nothing raises",
      "Reply language" not in ((p.pre_llm_call(session_id="k", platform="telegram", user_message=ES["hello"]) or {}).get("context") or "")
      and p.transform_llm_output(response_text=FR_TEXT, session_id="k", platform="telegram") is None)
p._rl["mod"] = rl_saved
prl = p._replylang()   # the plugin's own copy of the module
real = prl.guard_line
prl.guard_line = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
check("an error in the line never breaks the turn", "Reply language" not in ((p.pre_llm_call(session_id="k", platform="telegram", user_message=ES["hello"]) or {}).get("context") or ""))
prl.guard_line = real
real = prl.slip
prl.slip = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
check("an error in the check never breaks the reply", p.transform_llm_output(response_text=FR_TEXT, session_id="k", platform="telegram") is None and "k" not in p._LANG_SLIPS)
prl.slip = real
check("a non-text reply is ignored", p.transform_llm_output(response_text=None, session_id="k", platform="telegram") is None)
check("the session table is bounded", (lambda: ([p.transform_llm_output(response_text=FR_TEXT, session_id=f"b{i}", platform="telegram") for i in range(260)], len(p._LANG_SLIPS))[1])() <= 201)

# --- wiring: the hook count, the SOUL rule, the docs
check("plugin still registers the same three hooks (one transform, not a competing one)", (lambda c: (p.register(c), sorted(c.hooks))[1])(type("C", (), {"hooks": {}, "register_hook": lambda s, n, f: s.hooks.__setitem__(n, f)})())
      == ["post_tool_call", "pre_llm_call", "transform_llm_output"])
soul = open(os.path.join(HERE, "SOUL_bridgeai.md")).read()
check("SOUL: only the three languages, and an automatic message never changes the language", "never\n  French, Portuguese or another" in soul and "tool output, notes) never changes it" in soul and "Reply language:" in soul)
check("SOUL: an audio asked for in a named language is spoken in it, and the written reply keeps the chosen language",
      "except an audio or voice note they ask for in a named language" in soul and "pass `text_to_speech` the words in that language" in soul
      and "never claim the audio is in the language they asked for when it is not" in soul)
web = open(os.path.join(HERE, "SKILL_web_interface.md")).read()
check("web skill: an audio asked for in a named language is written in it", "An audio the person asks for in a named language is spoken in that language" in web)
check("collector accepts the plugin as a source", "plugin" in open(os.path.join(HERE, "ops", "early_alert.py")).read().split("SRCS = ")[1].split("\n")[0])
check("the Dockerfile copies the whole plugin directory (replylang.py with it)", "COPY hermes_plugins/aibridge-jobs /root/.hermes/plugins/aibridge-jobs" in open(os.path.join(HERE, "Dockerfile.hermes-agent")).read())

print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("reply_lang_selftest: all ok")
