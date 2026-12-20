#!/usr/bin/env python3
"""The aibridge-controls plugin: every command answers the person with text and never raises. No Hermes needed: python3 controls_selftest.py"""
import importlib.util, json, os, sys, tempfile, time, types
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))
tmp = tempfile.mkdtemp()
os.environ.update(AIBRIDGE_PREFS=f"{tmp}/prefs.json", GATEWAYS_CONFIG=f"{tmp}/no-gateways.json")
os.environ.pop("AIBRIDGE_LANGS", None)
os.environ.pop("AIBRIDGE_LOCALES_DIR", None)


def setlang(code):
    json.dump({"lang": code}, open(f"{tmp}/prefs.json", "w"))


spec = importlib.util.spec_from_file_location("controls", os.path.join(os.path.dirname(os.path.abspath(__file__)), "hermes_plugins", "aibridge-controls", "__init__.py"))
c = importlib.util.module_from_spec(spec); spec.loader.exec_module(c)
EN, ES, RU = (c.L.data("controls_selftest", code) for code in ("en", "es", "ru"))   # what is typed and expected in each language
fails = []
def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok: fails.append(name)

calls = []
def fake(argv, timeout=30):
    calls.append(argv)
    return {"subs-fetch": "chan_subs   10 files  en-orig  RUNNING  last 10 min 5  last hour 20\ntotal 10 files", "dormir": "nothing running", "archivo": "EXISTS  /x\n-> note for the agent", "opinion": "Noted.", "manual": "📖 guide", "gateway": "Language: auto\nsecond line", "paquetes": "packs ok", "trabajos": ("Running:\n• t1  alpha — running" if argv[-1] != "--todo" else "Everything kept:\n• t0  old — done")}[argv[0]]
c._run = fake
reg = {}
shown = {}
def register(name, fn, description="", args_hint=""):
    reg[name], shown[name] = fn, (description, args_hint)


ctx = types.SimpleNamespace(register_command=register)
c.register(ctx)
check("with no language chosen anywhere the person reads English", EN["not_understood"] in reg["dormir"]("xyzzy")
      and shown["sleep"] == (EN["sleep_description"], EN["text_hint"]))
setlang("es")   # what follows is a Spanish speaker's conversation: ask for that language
c.register(ctx)
check("the command list is described in the person's language", shown["sleep"] == (ES["sleep_description"], ES["text_hint"]) and shown["controles"][1] == "")
check("twenty-one commands registered: the English names, the older ones, the owner's /publicar (/publish) and the person's /produccion (/production, /lgtm)", sorted(reg) == ["archivos", "compartir", "controles", "dormir", "feedback", "files", "jobs", "lgtm", "manual", "opinion", "paquete", "paquetes", "parar", "produccion", "production", "publicar", "publish", "retomar", "settings", "sleep", "trabajos"])
check("/trabajos shows the files on disk and the processes", "10 files" in reg["trabajos"]() and "nothing running" in reg["trabajos"]())
calls.clear(); out = reg["trabajos"]()
check("/trabajos puts the work ledger first, then the subtitle and process sections",
      calls[0] == ["trabajos", "lista"] and out.startswith("Running:") and out.index("t1  alpha") < out.index(ES["subtitles_section"]) < out.index(ES["processes_section"]))
calls.clear(); out = reg["jobs"]("all")
check("/jobs all -> trabajos lista --todo and nothing else", calls == [["trabajos", "lista", "--todo"]] and "Everything kept" in out)
calls.clear()
check("the words for all, in Spanish and in Russian, do the same", all(reg["jobs"](w) and calls[-1] == ["trabajos", "lista", "--todo"] for w in ES["jobs_all"] + RU["jobs_all"]))
calls.clear(); out = reg["jobs"]("")
check("/jobs alone starts with the ledger", calls[0] == ["trabajos", "lista"] and out.startswith("Running:"))
help_es = reg["controles"](); setlang("ru"); help_ru = reg["controles"](); setlang("es")
check("the help names /jobs all in es and ru", "/jobs all" in help_es and RU["help_all"] in help_ru)
check("a bad /jobs argument lists the forms, /jobs all included", "/jobs all" in reg["jobs"]("xyz"))
calls.clear(); reg["parar"]("")
check("/parar with no argument stops everything (no filter)", calls[-1] == ["dormir", "--parar", "--usuario"])
calls.clear(); reg["parar"]("theory extra words")
check("/parar theory passes only the first word as the filter", calls[-1] == ["dormir", "--parar", "--usuario", "theory"])
for arg, flag in [("", None)] + ES["dormir"]:
    calls.clear(); reg["dormir"](arg)
    check(f"/dormir {arg!r} -> dormir {flag or '(plain)'}", calls[-1] == (["dormir", "--usuario"] + ([flag] if flag else [])))
calls.clear()
check("/dormir with a word it does not know does nothing and explains", ES["not_understood"] in reg["dormir"](ES["unknown_word"]) and not calls)
check("/retomar refuses to stack a round on a running one", ES["busy"] in reg["retomar"]())
c._run = lambda argv, timeout=30: ("process 7: python3 /usr/local/bin/subs-fetch --lang en-orig X Y" if argv[0] == "dormir" else "chan_subs   10 files  en-orig  idle  last 10 min 0  last hour 0")
check("/retomar also sees an old-style job that holds no folder lock", ES["busy"] in reg["retomar"]())
c._run = lambda argv, timeout=30: "chan_subs 10 files en-orig idle last 10 min 0 last hour 0\ntotal 10 files; PAUSED by a rate limit for 40 more min" if argv[0] == "subs-fetch" else "x"
check("/retomar respects a rate-limit pause", ES["paused"] in reg["retomar"]())
c._run = fake
out = reg["archivos"]("johnny mnemonic")
check("/archivos hides the notes meant for the agent", "EXISTS" in out and "note for the agent" not in out)
check("/archivos with nothing asks what to look for", ES["files_empty"] in reg["archivos"](""))
calls.clear(); reg["opinion"](ES["opinion_text"])
check("/opinion passes the words to `opinion`", calls[-1] == ["opinion"] + ES["opinion_passed"])
calls.clear(); reg["opinion"](ES["private_note"])
check("/opinion privado passes through too", calls[-1] == ["opinion"] + ES["private_passed"])
calls.clear(); reg["compartir"]("")
check("/compartir alone shows the level", calls[-1] == ["opinion", "compartir"])
calls.clear(); reg["compartir"](ES["share_all"])
check("/compartir todo passes the level and at most one more word (opinion.py refuses extra words)", calls[-1] == ["opinion", "compartir"] + ES["share_all_passed"])
calls.clear(); reg["manual"]("")
check("/manual asks for the short guide", calls[-1] == ["manual"])
calls.clear(); reg["manual"](ES["full_manual"])
check("/manual completo asks for the whole text", calls[-1] == ["manual", "--full"])
import logging, io
buf = io.StringIO(); h = logging.StreamHandler(buf); logging.getLogger().addHandler(h)
reg["opinion"]("MY-PRIVATE-TEXT"); reg["archivos"]("johnny")
logging.getLogger().removeHandler(h)
check("the log never carries the text of an opinion (it does keep the other commands' arguments)", "MY-PRIVATE-TEXT" not in buf.getvalue() and "/opinion" in buf.getvalue() and "johnny" in buf.getvalue())
for arg, flag in [("", None)] + EN["sleep"] + ES["sleep"] + RU["sleep"]:
    calls.clear(); reg["sleep"](arg)
    check(f"/sleep {arg!r} -> dormir {flag or '(plain)'}", calls[-1] == (["dormir", "--usuario"] + ([flag] if flag else [])))
calls.clear()
check("/sleep with a word it does not know does nothing and explains", "/sleep now" in reg["sleep"](ES["unknown_word"]) and not calls)
calls.clear(); reg["jobs"]("stop theory")
check("/jobs stop theory -> the same as /parar theory", calls[-1] == ["dormir", "--parar", "--usuario", "theory"])
calls.clear(); reg["jobs"]("")
check("/jobs alone lists the work", any(c[0] == "subs-fetch" for c in calls) and any(c[0] == "dormir" for c in calls))
check("/jobs resume refuses to stack a round, like /retomar", ES["busy"] in reg["jobs"]("resume"))
wrong = []
for word, kind in EN["jobs_verbs"] + ES["jobs_verbs"] + RU["jobs_verbs"]:
    calls.clear(); out = reg["jobs"](word)
    ran = {"list": lambda: calls[:1] == [["trabajos", "lista"]], "stop": lambda: calls == [["dormir", "--parar", "--usuario"]],
           "resume": lambda: ES["busy"] in out}[kind]()
    if not ran: wrong.append(word)
check("every word of /jobs, in every language, does its job", not wrong)
calls.clear(); out = reg["files"]("johnny mnemonic")
check("/files searches like /archivos", calls[-1] == ["archivo", "buscar", "johnny", "mnemonic"] and "EXISTS" in out)
check("/files with nothing asks what to look for", ES["files_empty"] in reg["files"](""))
calls.clear(); reg["feedback"]("data none")
check("/feedback passes everything to `opinion`", calls[-1] == ["opinion", "data", "none"])
calls.clear(); reg["feedback"](ES["private_feedback"])
check("/feedback private passes through", calls[-1] == ["opinion"] + ES["private_feedback_passed"])
for words, want in EN["settings"] + ES["settings"] + RU["settings"] + EN["settings_verbs"] + ES["settings_verbs"] + RU["settings_verbs"]:
    calls.clear(); reg["settings"](words)
    check(f"/settings {words} -> {' '.join(want)}", calls[-1] == want)
calls.clear(); reg["settings"]("packs")
check("/settings packs lists the packs", calls[-1] == ["paquetes", "list"])
for words, want in EN["packs"] + ES["packs"] + RU["packs"]:
    calls.clear(); reg["settings"](words)
    check(f"/settings {words} -> {' '.join(want)}", calls[-1] == want)
out = reg["settings"]("")
check("/settings alone shows language, voice, alerts and the feedback level, then the usage", "/settings language" in out and any(c[:2] == ["opinion", "compartir"] for c in calls[-4:]) and out.count("Language: auto") >= 3)
for w, flag in ((RU["late_word"], "--cuando-termine"), (EN["unknown_word_caps"], None)):
    calls.clear(); res = reg["sleep"](w)
    check(f"/sleep {w!r}", (calls and calls[-1] == ["dormir", "--usuario", flag]) if flag else ("/sleep now" in res and not calls))
calls.clear(); reg["settings"](f"packs {RU['pack_on_word']} work")
check("the Russian word to enable switches a pack on", calls[-1] == ["paquetes", "on", "work"])
calls.clear(); reg["manual"](RU["full_manual"])
check("/manual with the Russian word asks for the whole text", calls[-1] == ["manual", "--full"])
c2 = importlib.util.module_from_spec(spec); spec.loader.exec_module(c2)      # a fresh copy: c._run is the stub above
c2.subprocess.run = lambda *a, **k: (_ for _ in ()).throw(ValueError("embedded null byte"))
check("a NUL byte in what the person typed is answered, not raised", ES["unreadable"] in c2._run(["opinion", "a\x00b"]))

check("/settings with an unknown verb says so and shows the usage", ES["not_understood"] in reg["settings"]("colors") and "/settings voice" in reg["settings"]("colors"))
check("/controles lists the commands in both languages", "/parar" in help_es and RU["help_title"] in help_ru and EN["help_title"] not in help_es + help_ru)
c.subprocess.run = lambda *a, **k: (_ for _ in ()).throw(OSError("no such program"))
real = types.ModuleType("x")
real.__file__ = spec.origin
exec(compile(open(spec.origin).read(), spec.origin, "exec"), real.__dict__)
check("a missing program is a line of text, not an exception", ES["cannot_run"] in real._run(["nope"]))
# skill packs: /paquetes lists, /paquete NOMBRE si|no switches, bad input is a usage line
import subprocess as _sp
calls = []
_real_run = c._run if hasattr(c, "_run") else None
c._run = lambda argv, timeout=30: (calls.append(argv), "OK " + " ".join(argv))[1]
check("/paquetes runs `paquetes list`", c.cmd_paquetes("") == "OK paquetes list")
check("/paquete work si -> paquetes on work", c.cmd_paquete("work " + ES["yes_word"]) == "OK paquetes on work")
check("/paquete Office NO -> paquetes off office", c.cmd_paquete("Office " + ES["no_word"]) == "OK paquetes off office")
check("/paquete with one word or a wrong answer is a usage line, nothing runs", c.cmd_paquete("work").startswith(ES["usage"]) and c.cmd_paquete("work " + ES["unsure_word"]).startswith(ES["usage"]) and len(calls) == 3)
check("/controles mentions the packs", "/paquetes" in c.cmd_controles(""))

_pd = tempfile.mkdtemp()
c.PROD_OK, c.PROD_LOG = os.path.join(_pd, ".produccion-ok.json"), os.path.join(_pd, ".produccion-run.log")
c.GATEWAYS_CONFIG = os.path.join(_pd, "gateways.json")      # no confirmer yet: the weak path (the file) below
c.PROD_CMD = [sys.executable, "-c", "import time; time.sleep(1.5); print('Published and verified live')"]
def wait_publish():
    for _ in range(40):
        if not c._prod_running(): break
        time.sleep(0.1)


started = []
for code, words in (("es", ES), ("en", EN), ("ru", RU)):
    setlang(code)
    if os.path.exists(c.PROD_OK): os.unlink(c.PROD_OK)
    out = reg["produccion"]("")
    note = json.load(open(c.PROD_OK))
    started.append(abs(note["at"] - time.time()) < 5 and sorted(note) == ["at"] and words["publishing"] in out)
    wait_publish()
check("/produccion leaves a note with the time and starts the publish at once, in three languages", started == [True, True, True])
setlang("es")
reg["produccion"]("")
check("/production (or /lgtm) while that publish runs does not start a second one", ES["already"] in reg["production"]("") and ES["already"] in reg["lgtm"](""))
for _ in range(40):
    if not c._prod_running(): break
    time.sleep(0.1)
check("the publish's outcome is in the log the bot reads", "Published and verified live" in open(c.PROD_LOG).read() and open(c.PROD_LOG).readline().startswith("started="))
c.PROD_CMD = ["/nonexistent/gateway"]
check("a publish that cannot start leaves the yes for the bot to use", ES["ask_the_bot"] in reg["produccion"]("") and os.path.exists(c.PROD_OK))
reg["produccion"]("no")
check("/produccion no takes the note back", not os.path.exists(c.PROD_OK))
reg["production"]("cancel")
check("cancelling with no note is not an error", not os.path.exists(c.PROD_OK))
kept = []
for word in EN["production_no"] + ES["production_no"] + RU["production_no"]:
    json.dump({"at": 0}, open(c.PROD_OK, "w"))
    reg["produccion"](word)
    if os.path.exists(c.PROD_OK): kept.append(word)
check("every word for no, in every language, takes the note back", not kept)
c.PROD_OK = "/nonexistent-dir/x/.produccion-ok.json"
check("a note that cannot be written is told to the person, never raised", ES["cannot"] in reg["produccion"](""))

# SEC-POL-13: with a confirmer in gateways.json, /produccion writes no file the bot could also write; it starts the publish, which asks the
# person's ✅ on the confirmer's own bot, and says so
c.PROD_OK = os.path.join(_pd, ".produccion-ok.json")
json.dump({"confirmer": {"url": "http://confirmer.test:8790", "token": "t" * 20, "person": "owner"}}, open(c.GATEWAYS_CONFIG, "w"))
check("_has_confirmer reads gateways.json", c._has_confirmer())
c.PROD_CMD = [sys.executable, "-c", "import os; print('wait=' + os.environ.get('GATEWAY_CONFIRM_WAIT', '?'))"]
told = []
for code, words in (("es", ES), ("en", EN), ("ru", RU)):
    setlang(code)
    out = reg["produccion"]("")
    told.append(not os.path.exists(c.PROD_OK) and words["confirmer"] in out)
    wait_publish()
setlang("es")
check("/produccion with a confirmer: no approval file, the person is told to tap ✅ on the CONFIRMER bot, in three languages", told == [True, True, True])
for _ in range(40):
    if not c._prod_running(): break
    time.sleep(0.1)
check("/produccion with a confirmer: the background publish may wait the confirmer request's whole life (600 s)", "wait=600" in open(c.PROD_LOG).read())
c.PROD_CMD = ["/nonexistent/gateway"]
check("/produccion with a confirmer that cannot start: told, and still no file", ES["cannot"] in reg["produccion"]("") and not os.path.exists(c.PROD_OK))
open(c.GATEWAYS_CONFIG, "w").write("{bad json")
check("a broken gateways.json is no confirmer (weak path, never a crash)", not c._has_confirmer())

print("\n".join(fails) or "controls_selftest: all ok")
sys.exit(1 if fails else 0)
