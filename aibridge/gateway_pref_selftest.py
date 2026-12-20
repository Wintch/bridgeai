#!/usr/bin/env python3
"""Offline checks for `gateway pref`/`gateway speak` voice choice, `gateway estado`/`gateway ayuda`, and the Hermes patches
patches/quick_command_args.py, patches/reply_language.py and patches/help_menu.py. Run: python3 -I gateway_pref_selftest.py
The patches are checked on tiny stand-ins that contain the exact lines they replace; a build against the real Hermes commit
is what proves they still match (they abort loudly when they do not)."""
import contextlib, datetime, io, importlib.util, json, os, subprocess, sys, tempfile, textwrap, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
os.environ.update(GATEWAYS_CONFIG=f"{tmp}/gw.json", AIBRIDGE_PREFS=f"{tmp}/prefs.json", GATEWAY_LOG=f"{tmp}/log")
json.dump({"tts_voice": "alice-{lang}", "tts_voices": ["alice-ru", "alice-es", "../evil", "bad name"], "lang": "es"}, open(f"{tmp}/gw.json", "w"))
spec = importlib.util.spec_from_file_location("gw", f"{HERE}/gateway.py")
gw = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gw)

ES, RU = (gw.L.data("gateway_pref_selftest", code) for code in ("es", "ru"))   # what is typed and expected, per language

fails = []
def check(name, got, want):
    if got != want:
        fails.append(f"{name}: got {got!r}, want {want!r}")

def pack_text(entry, lang):
    """One marked text of a gateway table as that language's pack has it; a text the pack lacks never matches an output."""
    return entry if lang == "en" else gw.L.catalog(lang).get(entry, f"<no {lang} text: {entry}>")

def marked(table):
    """Every message of a table of marked texts (nested tables and tuples included; the words of a context keyed "context|text")."""
    if isinstance(table, dict):
        return [t for v in table.values() for t in marked(v)]
    return [t for v in table for t in marked(v)] if isinstance(table, tuple) else [table]

def untranslated(table, context=None):
    return [(lg, t) for lg in ("es", "ru") for t in marked(table) if t and (f"{context}|{t}" if context else t) not in gw.L.catalog(lg)]

check("choices skip unsafe names", gw.voice_choices(), ["auto", "default", "alice-ru", "alice-es"])
check("auto by language es", gw.voice_for(ES["greeting"]), "alice-es")
check("auto by language ru", gw.voice_for(RU["greeting"]), "alice-ru")
gw.save_prefs({"voice": "alice-ru"}); check("pick", gw.voice_for("hello how are you"), "alice-ru")
gw.save_prefs({"voice": "default"}); check("default voice", gw.voice_for("hello"), "default")
gw.save_prefs({"voice": "gone"});    check("stale pick falls back to the template", gw.voice_for("hello how are you"), "alice-en")
gw.save_prefs({"voice": "../etc"});  check("path-like pick ignored", gw.voice_for("hello how are you"), "alice-en")
gw.CONF = f"{tmp}/none.json"
gw.save_prefs({"voice": "alice-ru"}); check("no config: never another person's clip", gw.voice_for("hello"), "default")
gw.CONF = f"{tmp}/gw.json"
_um = os.umask(0o077)   # Hermes's umask: the file must still come out readable by the host's waker (NOTICES.md verbosity)
try:
    gw.save_prefs({"verbosity": "critical"})
finally:
    os.umask(_um)
check("prefs file is 0644 even under umask 077", oct(os.stat(f"{tmp}/prefs.json").st_mode & 0o777), oct(0o644))

def pref(*a):
    r = subprocess.run([sys.executable, "-I", f"{HERE}/gateway.py", "pref", *a], capture_output=True, text=True)
    return r.returncode, r.stdout.strip()
os.unlink(f"{tmp}/prefs.json")
check("bad lang", pref("lang", "xx")[0], 1)
check("set lang", pref("lang", "ru")[0], 0)
check("lang stored", json.load(open(f"{tmp}/prefs.json"))["lang"], "ru")
check("bad voice", pref("voice", "nope")[0], 1)
check("voice case-insensitive", pref("voice", "ALICE-ES")[0], 0)
check("voice stored", json.load(open(f"{tmp}/prefs.json"))["voice"], "alice-es")
check("lang back to auto", pref("lang", "auto")[0], 0)

# Speech to text: the vocabulary hint, the person's language pick, and what is logged
os.environ["AIBRIDGE_STT_VOCAB"] = gw.STT_VOCAB_FILE = f"{tmp}/vocab.txt"
os.environ.pop("STT_PROMPT", None)
dflt = gw.stt_prompt()
check("stt prompt: the default technical list, comma separated", (dflt.startswith("Proxmox, Docker"), "Open WebUI" in dflt, "Gitea" in dflt), (True, True, True))
check("stt prompt: nothing from the person yet", gw.stt_person_vocab(), [])
check("stt vocab add (via the command)", (pref("vocab", "add", "Pulse", "Deck")[0], open(f"{tmp}/vocab.txt").read()), (0, "Pulse Deck\n"))
check("stt vocab add twice keeps one", (pref("vocab", "add", "pulse deck")[0], open(f"{tmp}/vocab.txt").read()), (0, "Pulse Deck\n"))
check("stt prompt: the person's term goes first", gw.stt_prompt().startswith("Pulse Deck, Proxmox"), True)
check("stt vocab listing", "Pulse Deck" in pref("vocab")[1], True)
check("stt vocab: too long a term is refused, nothing written", (pref("vocab", "add", "x" * 41)[0], open(f"{tmp}/vocab.txt").read()), (1, "Pulse Deck\n"))
check("stt vocab: add without a word is refused", pref("vocab", "add")[0], 1)
check("stt vocab remove", (pref("vocab", "remove", "PULSE DECK")[0], gw.stt_person_vocab()), (0, []))
# the English keys and values the help shows store what the older Spanish ones store (the stored values do not change)
check("pref verbosity critical = verbosidad critico", (pref("verbosity", "critical")[0], gw.prefs().get("verbosity"), pref("verbosidad", "critico")[0], gw.prefs().get("verbosity")),
      (0, "critical", 0, "critical"))
pref("verbosity", "normal")
check("pref preview on-request = vista pedido, stored as pedido", (pref("preview", "on-request")[0], gw.prefs().get("web_vista")), (0, "pedido"))
check("pref preview always = vista siempre, stored as siempre", (pref("vista", "siempre")[0], gw.prefs().get("web_vista")), (0, "siempre"))
check("pref help line shows the English keys", "gateway pref [lang|voice|alerts|verbosity|preview" in gw.__doc__ and "verbosidad" not in gw.__doc__.split("gateway pref")[1].split("\n")[0], True)
open(f"{tmp}/vocab.txt", "w").write("# a comment\n\n" + "\n".join(f"termino{i:03d}" for i in range(200)) + "\n")
big = gw.stt_prompt()
check("stt prompt: capped, whole terms only, the person's first", (len(big) <= gw.STT_PROMPT_MAX, big.startswith("termino000, termino001"), big.endswith(tuple("0123456789"))), (True, True, True))
check("stt prompt: the comment line is not a term", "a comment" in big, False)
os.environ["STT_PROMPT"] = "off"; check("stt prompt: STT_PROMPT=off sends nothing", gw.stt_prompt(), ""); del os.environ["STT_PROMPT"]
os.unlink(f"{tmp}/vocab.txt")

check("stt pref: default is auto", gw.stt_lang_pref(), "auto")
check("stt pref: a bad code is refused", (pref("stt", "xx")[0], pref("stt", "../x")[0]), (1, 1))
check("stt pref: set, and the stored value", (pref("stt", "RU")[0], json.load(open(f"{tmp}/prefs.json")).get("stt"), gw.stt_lang_pref()), (0, "ru", "ru"))
check("stt pref: other Whisper codes work, by any name of the command", (pref("listen", "de")[0], pref("escucha")[1].startswith(ES["stt_head"]), gw.stt_lang_pref()), (0, True, "de"))
check("stt pref: shown in the bare listing", json.loads(pref()[1]).get("stt"), "de")
check("stt pref: back to auto", (pref("stt", "auto")[0], gw.stt_lang_pref()), (0, "auto"))
check("stt pref: a corrupt stored value reads as auto", (gw.save_prefs({"stt": "../x"}), gw.stt_lang_pref())[1], "auto")
gw.save_prefs({})

# the language ops/stack_voice.sh fixed for the stack's person (the file next to gateways.json), under the person's own pick
def stack_speech(text):
    with open(f"{tmp}/stt-lang", "w") as f:
        f.write(text)
stack_speech("es\n")
check("stt: the stack's speech language applies when the person chose none", (gw.stt_lang_pref(), json.loads(pref()[1]).get("stt")), ("es", "es"))
check("stt: the person's pick wins", (pref("stt", "ru")[0], gw.stt_lang_pref()), (0, "ru"))
check("stt: an explicit auto wins too", (pref("stt", "auto")[0], gw.stt_lang_pref()), (0, "auto"))
gw.save_prefs({}); stack_speech("\n")
check("stt: an empty stack file (--lang auto) reads as auto", gw.stt_lang_pref(), "auto")
stack_speech("../x")
check("stt: a damaged stack file reads as auto", gw.stt_lang_pref(), "auto")
os.unlink(f"{tmp}/stt-lang")

# what the STT hosts receive: language only when pinned, the hint when there is one
class _Resp:
    def __init__(self, body): self.body = body
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def read(self): return self.body
seen = []
def _fake(req, timeout=None):
    seen.append(req)
    return _Resp(json.dumps({"text": "hola", "language": "es", "duration": 2.0, "audio_seconds": 2.0, "device": "cuda"}).encode())
_urlopen = gw.urllib.request.urlopen
gw.urllib.request.urlopen = _fake
audio = f"{tmp}/a.ogg"; open(audio, "wb").write(b"x" * 100)
q = lambda r: gw.urllib.parse.parse_qs(gw.urllib.parse.urlparse(r.full_url).query)
d = gw.stt_call("http://h:8620", audio, "auto", prompt="")
check("local stt: auto and no hint -> only lang=auto in the query", q(seen[-1]), {"lang": ["auto"]})
d = gw.stt_call("http://h:8620", audio, "ru", prompt="Docker, Zabbix & Gitea")
check("local stt: pinned language and the hint, url-encoded", q(seen[-1]), {"lang": ["ru"], "prompt": ["Docker, Zabbix & Gitea"]})
gw.groq_stt(audio, "k")
check("groq: auto sends neither language nor prompt", (b'name="language"' in seen[-1].data, b'name="prompt"' in seen[-1].data), (False, False))
gw.groq_stt(audio, "k", "es", "Docker, Zabbix")
check("groq: pinned language and the prompt are form fields", (b'name="language"\r\n\r\nes' in seen[-1].data, b'name="prompt"\r\n\r\nDocker, Zabbix' in seen[-1].data), (True, True))
# Groq's detection is not limited to es/ru/en: a Russian voice note can come back as Serbian or Polish in Latin letters
check("retry language: a Slavic detection -> ru, a Romance one -> es, anything else -> en, an allowed one -> none",
      [gw.stt_retry_lang(x) for x in ("serbian", "Polish", "bg", "portuguese", "it", "german", "russian", "spanish", "en", "", None)],
      ["ru", "ru", "ru", "es", "es", "en", None, None, None, None, None])
check("retry language: only among the allowed ones (a Russian-only person: a Spanish detection goes to ru)",
      (gw.stt_retry_lang("spanish", ["ru"]), gw.stt_retry_lang("polish", ["es", "en"])), ("ru", "en"))
_answers = []
def _fake_groq(req, timeout=None):
    seen.append(req)
    return _Resp(json.dumps({"text": _answers.pop(0)[0], "language": _answers_lang.pop(0), "duration": 3.0}).encode())
gw.urllib.request.urlopen = _fake_groq
_answers[:] = [("Družišče, pomođi",), (RU["help_me"],)]; _answers_lang = ["serbian", "russian"]
n0 = len(seen); d = gw.groq_stt(audio, "k")
check("groq auto detected Serbian: transcribed again pinned to ru, that text returned, the first detection kept for the log",
      (len(seen) - n0, b'name="language"\r\n\r\nru' in seen[-1].data, d["text"], d.get("language_detected_first")), (2, True, RU["help_me"], "serbian"))
_answers[:] = [("hola",)]; _answers_lang = ["spanish"]
n0 = len(seen); d = gw.groq_stt(audio, "k")
check("groq auto detected Spanish: one call only", (len(seen) - n0, d["text"]), (1, "hola"))
_answers[:] = [(RU["hello"],)]; _answers_lang = ["serbian"]
n0 = len(seen); d = gw.groq_stt(audio, "k", "sr")
check("a language typed by hand is never second-guessed (no retry)", len(seen) - n0, 1)
gw.urllib.request.urlopen = _fake

# gateway transcribe end to end (hosts faked): the person's pick is used unless a language is typed; the log says what was sent
_conf, _gate, _log = gw.conf, gw.gate_ready, gw.log
logged = []
gw.conf = lambda: {"stt": [{"name": "home", "url": "http://h:8620"}]}
gw.gate_ready = lambda *a, **k: True
gw.log = lambda **k: logged.append(k)
def transcribe(*a):
    seen.clear(); logged.clear()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
        rc = gw.cmd_transcribe([audio, *a])
    return rc, q(seen[-1]), logged[-1], err.getvalue()
gw.save_prefs({})
rc, qq, lg, err = transcribe("--voice")
check("transcribe: nothing pinned -> auto with the default vocabulary, logged", (rc, qq["lang"], "prompt" in qq, lg["lang_sent"], lg["vocab"], "language auto, vocabulary yes" in err), (0, ["auto"], True, "auto", True, True))
gw.save_prefs({"stt": "ru"})
rc, qq, lg, err = transcribe("--voice")
check("transcribe: the person's pinned language is sent", (qq["lang"], lg["lang_sent"]), (["ru"], "ru"))
rc, qq, lg, err = transcribe("es", "--voice")
check("transcribe: a language typed in the command wins", (qq["lang"], lg["lang_sent"]), (["es"], "es"))
rc, qq, lg, err = transcribe("auto", "--voice")
check("transcribe: typing auto overrides the pick", (qq["lang"], lg["lang_sent"]), (["auto"], "auto"))
check("transcribe: the log line carries no text", "hola" in json.dumps(lg), False)
os.environ["STT_PROMPT"] = "off"
rc, qq, lg, err = transcribe("--voice")
check("transcribe: hint off -> no prompt sent, logged as no", ("prompt" in qq, lg["vocab"]), (False, False))
del os.environ["STT_PROMPT"]
gw.save_prefs({}); stack_speech("es\n")
rc, qq, lg, err = transcribe("--voice")
check("transcribe: a voice note with no language named is sent in the stack's", (qq["lang"], lg["lang_sent"]), (["es"], "es"))
os.unlink(f"{tmp}/stt-lang")
check("transcribe: an unknown language code is refused", subprocess.run([sys.executable, "-I", f"{HERE}/gateway.py", "transcribe", audio, "xx"], capture_output=True, text=True).returncode, 1)
gw.conf, gw.gate_ready, gw.log = _conf, _gate, _log
gw.urllib.request.urlopen = _urlopen
gw.save_prefs({})

# `gateway pref avisos`: jobpush.py reads the stored diario|nuevo|no
check("avisos: without a value it shows the setting and what each option does (off by default)",
      (lambda r: (r[0], r[1].startswith(ES["alerts_off_head"]), all(x in r[1] for x in ES["alerts_bullets"])))(pref("avisos")),
      (0, True, True))
check("avisos: nothing is stored by only looking", "avisos" in json.load(open(f"{tmp}/prefs.json")), False)
# a person who never chose gets "noche" once their jobfinder is set up (scan.mjs + portals.yml + config/profile.yml)
_jf = f"{tmp}/jf"
os.makedirs(f"{_jf}/config", exist_ok=True)
for _f in ("scan.mjs", "portals.yml"):
    open(f"{_jf}/{_f}", "w").write("")
def pref_jf(*a):
    r = subprocess.run([sys.executable, "-I", f"{HERE}/gateway.py", "pref", *a], capture_output=True, text=True, env=dict(os.environ, JOBPUSH_ROOT=_jf))
    return r.returncode, r.stdout.strip()
check("avisos: half set up (no profile) is still off", pref_jf("avisos")[1].startswith(ES["alerts_off_head"]), True)
open(f"{_jf}/config/profile.yml", "w").write("")
check("avisos: set up and never chosen -> noche, shown with what it does",
      (lambda o: (o.startswith(ES["alerts_night_head"]), ES["alerts_night_bullet"] in o))(pref_jf("avisos")[1]), (True, True))
check("avisos: the summary line reports the default too", json.loads(pref_jf()[1])["avisos"], "noche")
check("avisos: still nothing stored", "avisos" in json.load(open(f"{tmp}/prefs.json")), False)
for said in (("night",), *ES["said_night"], *RU["said_night"]):
    rc = pref("avisos", *said)[0]
    check(f"avisos {' '.join(said)} -> noche", (rc, json.load(open(f"{tmp}/prefs.json")).get("avisos")), (0, "noche"))
pref("avisos", "no")
check("avisos: an explicit no wins over the default", pref_jf("avisos")[1].startswith(ES["alerts_off_head"]), True)
for said, want in [(("NO",), "no"), (("daily",), "diario"), (("new",), "nuevo"), (("off",), "no"), *RU["said_alerts"], *ES["said_alerts"]]:
    rc = pref("avisos", *said)[0]
    check(f"avisos {' '.join(said)}", (rc, json.load(open(f"{tmp}/prefs.json")).get("avisos")), (0, want))
check("avisos: an unknown word is an error and keeps the setting", (pref("avisos", "maybe")[0], json.load(open(f"{tmp}/prefs.json"))["avisos"]), (1, "diario"))
check("avisos: /alerts reaches the same setting", (pref("alerts", "nuevo")[0], json.load(open(f"{tmp}/prefs.json"))["avisos"]), (0, "nuevo"))
pref("lang", "ru")
check("avisos: shown in the person's language, with their words", (lambda o: (RU["alerts_new_head"] in o, RU["daily_word"] in o))(pref("avisos")[1]), (True, True))
check("avisos: confirmation in the person's language", pref("avisos", "daily")[1], RU["alerts_daily_set"])
pref("lang", "en")
check("avisos: English words in English", pref("avisos")[1].startswith("Job notices: daily."), True)
check("avisos: same keys in every language", untranslated(gw.MSG), [])
check("avisos: the lang choice survives", json.load(open(f"{tmp}/prefs.json"))["lang"], "en")
pref("lang", "auto")
# a job moved to an always-on worker (/workdir/.worker-jobs, workers/WORKERS.md) stays paused in the stack whatever /avisos says
_calls, _run = [], gw.subprocess.run
gw.subprocess.run = lambda cmd, **kw: _calls.append(cmd[2:4])
try:
    os.environ["WORKER_JOBS_FILE"] = f"{tmp}/none"
    _af = gw.AGENDA_FILE
    gw.AGENDA_FILE = f"{tmp}/no-such-dir/.agenda.json"        # no agenda possible: the old way, the stack's own cron
    gw.avisos_cron("noche")
    check("avisos noche without an agenda: jobnight resumed in the stack", ["resume", "jobnight"] in _calls, True)
    gw.AGENDA_FILE = f"{tmp}/.agenda.json"; os.environ["WORKER_JOBS_FILE"] = f"{tmp}/jobs-a"; _calls.clear()
    gw.avisos_cron("noche")                                    # an agenda file is possible but no runner reads it yet
    check("avisos noche with no runner on the always-on space: nothing moved, the stack's cron resumes",
          (os.path.exists(gw.AGENDA_FILE), os.path.exists(f"{tmp}/jobs-a"), ["resume", "jobnight"] in _calls), (False, False, True))
    open(f"{tmp}/.agenda-runner", "w").write(str(int(time.time()))); _calls.clear()
    _um = os.umask(0o077)
    try:
        gw.avisos_cron("noche")
    finally:
        os.umask(_um)
    check(".worker-jobs made under Hermes's umask 077 is still 0644 (read by other accounts)", oct(os.stat(f"{tmp}/jobs-a").st_mode & 0o777), oct(0o644))
    ag = json.load(open(gw.AGENDA_FILE))["entries"]
    check("avisos noche: an active jobnight entry in the agenda, named in .worker-jobs, the Hermes job paused",
          ([(e["type"], e["schedule"], bool(e.get("paused"))) for e in ag], "jobnight" in open(f"{tmp}/jobs-a").read().split(),
           ["pause", "jobnight"] in _calls, ["resume", "jobnight"] in _calls), ([("jobnight", "30 4 * * *", False)], True, True, False))
    gw.avisos_cron("noche")
    check("avisos noche twice: still one entry", len(json.load(open(gw.AGENDA_FILE))["entries"]), 1)
    gw.avisos_cron("diario")
    check("avisos diario: the agenda entry is paused", [bool(e.get("paused")) for e in json.load(open(gw.AGENDA_FILE))["entries"]], [True])
    gw.avisos_cron("noche")
    check("avisos noche again: the same entry resumes", [bool(e.get("paused")) for e in json.load(open(gw.AGENDA_FILE))["entries"]], [False])
    gw.AGENDA_FILE = _af
    open(f"{tmp}/worker-jobs", "w").write("subs-nuevos\njobnight\n")
    os.environ["WORKER_JOBS_FILE"] = f"{tmp}/worker-jobs"
    _calls.clear()
    gw.avisos_cron("noche")
    check("avisos noche: jobnight stays paused when an always-on worker runs it", (["pause", "jobnight"] in _calls, ["resume", "jobnight"] in _calls), (True, False))
finally:
    gw.subprocess.run = _run
    os.environ.pop("WORKER_JOBS_FILE", None)

# patches on stand-ins
inbound = f"{tmp}/run_inbound.py"
open(inbound, "w").write(textwrap.dedent('''\
    class G:
        async def f(self, event, command, qcmd):
            if qcmd is not None:
                if qcmd.get("type") == "exec":
                    exec_cmd = qcmd.get("command", "")
                    if not exec_cmd:
                        return True, "no", command
                    reply = await self._hm_run_exec_quick_command(command, exec_cmd, home=self._hm_quick_commands_home())
                    return True, reply, command
    '''))
for _ in range(2):   # the second run must be a no-op
    subprocess.run([sys.executable, f"{HERE}/patches/quick_command_args.py", inbound], check=True, capture_output=True)
ns = {}
exec(open(inbound).read(), ns)
class E:
    def __init__(s, a): s.a = a
    def get_command_args(s): return s.a
class H(ns["G"]):
    async def _hm_run_exec_quick_command(self, c, cmd, home=None): return cmd
    def _hm_quick_commands_home(self): return None
import asyncio
run = lambda a: asyncio.run(H().f(E(a), "idioma", {"type": "exec", "command": "gateway pref lang"}))[1]
check("args appended", run("ru"), "gateway pref lang ru")
check("shell metacharacters quoted", run("ru; rm -rf /"), "gateway pref lang 'ru;' rm -rf /")
check("no args", run(""), "gateway pref lang")
check("at most 4 words", run("a b c d e f"), "gateway pref lang a b c d")

mt = f"{tmp}/message_timestamps.py"
open(mt, "w").write("import re\n" + textwrap.dedent('''\
    def strip_leading_message_timestamps(content, tz=None):
        text, embedded_epoch = content, None
        while (match := re.match(r"\\[ts\\] ", text)) is not None:
            text = text[match.end():]
        return text, embedded_epoch


    def render_user_content_with_timestamp(content, ts_value=None):
        clean_content, _ = strip_leading_message_timestamps(content)
        prefix = "[ts]"
        return f"{prefix} {clean_content}" if prefix and clean_content else (prefix or clean_content)
    '''))
for _ in range(2):
    subprocess.run([sys.executable, f"{HERE}/patches/reply_language.py", mt], check=True, capture_output=True)
ns = {}
exec(open(mt).read(), ns)
json.dump({"lang": "ru"}, open(f"{tmp}/prefs.json", "w"))
check("hint added", ns["render_user_content_with_timestamp"]("hola"), "[ts] [reply in Russian] hola")
r = ns["render_user_content_with_timestamp"]
check("rendering a rendered message adds no second hint", r(r(r("hola"))), "[ts] [reply in Russian] hola")
check("a stored stack of hints is stripped", r("[ts] [reply in Russian] [reply in Russian] [reply in Russian] hola"), "[ts] [reply in Russian] hola")
json.dump({"lang": "auto"}, open(f"{tmp}/prefs.json", "w")); os.utime(f"{tmp}/prefs.json", (1e9, 1e9 + 7))
check("auto adds nothing", ns["render_user_content_with_timestamp"]("hola"), "[ts] hola")
# never chose (no prefs file): nothing here; the router adds the per-message note (its clear language, else the stack's)
_prefs, _gw = os.environ.get("AIBRIDGE_PREFS"), os.environ.get("GATEWAYS_CONFIG")
os.environ["AIBRIDGE_PREFS"], os.environ["GATEWAYS_CONFIG"] = f"{tmp}/no-prefs.json", f"{tmp}/gw-lang.json"
json.dump({"lang": "ru", "llm": []}, open(f"{tmp}/gw-lang.json", "w"))
check("no /idioma choice: nothing here, the router decides per message", r("hola"), "[ts] hola")
json.dump({"llm": []}, open(f"{tmp}/gw-lang.json", "w")); os.utime(f"{tmp}/gw-lang.json", (1e9, 1e9 + 9))
check("no choice and no stack language: nothing", r("hola"), "[ts] hola")
for _k, _v in (("AIBRIDGE_PREFS", _prefs), ("GATEWAYS_CONFIG", _gw)):
    if _v is None:
        os.environ.pop(_k, None)
    else:
        os.environ[_k] = _v

# `gateway estado` (/estado): one line per thing the person can do, from the same health checks the tools use
import contextlib, io, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Ok(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")


srv = ThreadingHTTPServer(("127.0.0.1", 0), Ok)
threading.Thread(target=srv.serve_forever, daemon=True).start()
UP, DOWN = f"http://127.0.0.1:{srv.server_port}", "http://127.0.0.1:9"


def estado(cfg, model="local-first", keys=(), lang=None, prefs_lang=None):
    json.dump(dict(cfg, lang="es"), open(f"{tmp}/gw.json", "w"))
    json.dump({"lang": prefs_lang} if prefs_lang else {}, open(f"{tmp}/prefs.json", "w"))
    gw.hermes_get = lambda k: {"model.default": model, "timezone": "America/Argentina/Buenos_Aires"}[k]
    gw.env_key = lambda var: "k" if var in keys else ""
    gw.groq_key = lambda: "k" if "GROQ_API_KEY" in keys else ""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        gw.cmd_estado([lang] if lang else [])
    return out.getvalue()


ALL = lambda url: {"llm": [{"name": "gpu-desktop", "url": url, "model": "gemma-4-e4b"}], "stt": [{"name": "gpu-desktop", "url": url}],
                   "tts": [{"name": "gpu-voice", "url": url}], "transcode": [{"name": "gpu-desktop", "url": url}],
                   "upscale": [{"name": "gpu-desktop", "url": url}]}
E = {k: pack_text(v, "es") for k, v in gw.ESTADO.items()}
o = estado(ALL(UP))
check("estado home up: chat at home", E["chat_home"].format(m="gemma-4-e4b", h="gpu-desktop") in o, True)
check("estado home up: every line ✅", [ln[0] for ln in o.splitlines()[1:7]], ["✅"] * 6)
o = estado(ALL(DOWN), keys=("NVIDIA_API_KEY", "GROQ_API_KEY"))
check("estado home down: chat asks for the cloud", E["chat_down"] in o, True)
check("estado home down: voice notes on Groq", E["stt_groq"] in o, True)
check("estado home down: video on the server CPU", E["tc_cpu"] in o, True)
check("estado home down: no upscale", E["up_none"] in o, True)
check("estado home down, no keys", (E["chat_nokey"] in o, E["stt_none"] in estado(ALL(DOWN))), (False, True))
check("estado home down, no cloud key", E["chat_nokey"] in estado(ALL(DOWN)), True)
o = estado(ALL(UP), model="nvidia/nemotron-3.5-super-vl-120b-a12b")
check("estado cloud model: chat in the cloud", E["chat_cloud"].format(m="nvidia/nemotron-3.5-super-vl-120b-a12b") in o, True)
check("estado unknown model: no chat line", "Chat" in estado(ALL(UP), model=""), False)
check("estado only what the stack has", ES["improve"] in estado({"llm": ALL(UP)["llm"]}), False)
# cloud_direct: no home model, so no "PC de casa" or 🔒 line; the router says the mode and the models
gw.router_state = lambda: {"mode": "best", "order": ["NVIDIA nemotron-3.5-super", "Token Harbor deepseek-v4.1-flash", "NVIDIA gpt-oss-20b"]}
o = estado({"cloud_direct": True}, keys=("NVIDIA_API_KEY",))
check("estado direct: first model and fallbacks", E["chat_direct"].format(m="NVIDIA nemotron-3.5-super",
      rest="Token Harbor deepseek-v4.1-flash, NVIDIA gpt-oss-20b") in o and "🔒" not in o and ES["home_pc"] not in o, True)
gw.router_state = lambda: {"mode": "explore", "order": ["A", "B"], "current": "B"}
check("estado explore: the model this conversation uses", E["chat_explore"].format(m="B") in estado({"cloud_direct": True}), True)
o = estado({"llm": ALL(UP)["llm"], "local_only": True, "cloud_direct": True})
check("estado submarine, home up: the mode and the home model, no 🔒 and no cloud chat line",
      (E["submarine"] in o, E["chat_sub"].format(m="gemma-4-e4b", h="gpu-desktop") in o, "🔒" in o, E["chat_direct"].split("{")[0] in o),
      (True, True, False, False))
o = estado({"llm": ALL(DOWN)["llm"], "local_only": True}, keys=("NVIDIA_API_KEY",))
check("estado submarine, home down: cannot answer, never the cloud", (E["chat_sub_down"] in o, E["media_sub_down"] in o, "🔒" in o),
      (True, True, False))
# submarine mode in the gateway itself: no Groq key and no Edge voice, whatever the .env holds (a fresh copy, unpatched)
sub = importlib.util.module_from_spec(spec); spec.loader.exec_module(sub)
sub.CONF = f"{tmp}/gw-sub.json"
json.dump({"local_only": True}, open(sub.CONF, "w"))
sub.env_key = lambda var: "gsk_test_key_000000001" if var == "GROQ_API_KEY" else ""
check("submarine: groq_key is None even with a key", sub.groq_key(), None)
open(f"{tmp}/say.txt", "w").write("hola")
err = io.StringIO()
with contextlib.redirect_stderr(err):
    rc = sub.cmd_speak([f"{tmp}/say.txt", f"{tmp}/say.ogg"])
check("submarine: speak with no home voice refuses, never Edge", (rc, "submarine mode" in err.getvalue(), os.path.exists(f"{tmp}/say.ogg")),
      (3, True, False))
json.dump({}, open(sub.CONF, "w"))
check("submarine off: the Groq key is back", sub.groq_key(), "gsk_test_key_000000001")
gw.router_state = lambda: {}
check("estado direct, router down: says it cannot answer", E["chat_nokey"] in estado({"cloud_direct": True}), True)
check("estado language from /idioma", estado(ALL(UP), prefs_lang="ru").splitlines()[0].startswith(RU["status_head"]), True)
check("estado language argument wins", estado(ALL(UP), prefs_lang="ru", lang="en").splitlines()[0].startswith("Status now"), True)
t0 = time.time(); estado(ALL("http://10.255.255.1:9"))
check("estado: hosts that never answer are checked at once (~2 s)", time.time() - t0 < 4, True)
check("estado: same keys in every language", untranslated(gw.ESTADO), [])


# a key that is set is not a key that works: what the operator's key check found (key-status.json next to gateways.json) is said
import hashlib
KS = f"{tmp}/key-status.json"


def key_status(status, key="k", detail="HTTP 401", age=0):
    json.dump({"written_at": time.time() - age, "keys": {hashlib.sha256(key.encode()).hexdigest()[:10]: {"status": status, "detail": detail}}},
              open(KS, "w"))


def groq_mark(text):
    line = next((ln for ln in text.splitlines() if ln.startswith("🔑")), "")
    return line.split(ES["voice_label"] + " ", 1)[-1].split(",")[0]


GQ = ("GROQ_API_KEY",)
key_status("rejected")
o = estado(ALL(DOWN), keys=GQ)
check("estado rejected Groq key: voice notes are NOT said to go to Groq", E["stt_groq"] in o, False)
check("estado rejected Groq key: the voice line says the key was rejected, with the HTTP code",
      E.get("stt_groq_bad", "MISSING").format(d=" (HTTP 401)") in o, True)
check("estado rejected Groq key: the services line does not show it as working", groq_mark(o), ES["key_rejected_401"])
key_status("ok", detail="")
o = estado(ALL(DOWN), keys=GQ)
check("estado checked key: working", (groq_mark(o), E["stt_groq"] in o), ("✅", True))
os.remove(KS)
check("estado no check on record: configured, not said to work", groq_mark(estado(ALL(DOWN), keys=GQ)), ES["key_unchecked"])
key_status("rejected", key="the old key")
check("estado a key pasted since the check: not judged by the old result", groq_mark(estado(ALL(DOWN), keys=GQ)), ES["key_unchecked"])
key_status("rejected", age=3 * 86400)
check("estado a result days old says nothing", groq_mark(estado(ALL(DOWN), keys=GQ)), ES["key_unchecked"])
check("estado no key at all", groq_mark(estado(ALL(DOWN))), "—")
key_status("rejected")
gw.env_key = lambda var: "k" if var == "GROQ_API_KEY" else ""
out = io.StringIO()
with contextlib.redirect_stdout(out):
    gw.cmd_servicios(["es"])
row = next((ln for ln in out.getvalue().splitlines() if ln.startswith("- " + ES["voice_label"])), "")
check("services listing: a rejected key is not listed as active", (ES["not_working"] in row, ES["active_own_key"] in row), (True, False))
os.remove(KS)
# /health counts a cloud key from the pool or the environment, OpenRouter included, and never an EMPTY variable
_home, _env = os.environ.get("HERMES_HOME"), dict(os.environ)
hh = tempfile.mkdtemp()
os.environ["HERMES_HOME"] = hh
for v in gw.CLOUD_KEYS:
    os.environ.pop(v, None)
real = importlib.util.module_from_spec(spec); spec.loader.exec_module(real)
has = lambda: [v for v in real.CLOUD_KEYS if real.env_key(v) or real.pool_has(v)]
check("health cloud keys: OpenRouter is one of the router's chain", "OPENROUTER_API_KEY" in real.CLOUD_KEYS, True)
check("health cloud keys: nothing set", has(), [])
os.environ.update(NVIDIA_API_KEY="", GEMINI_API_KEY="   ", OPENROUTER_API_KEY="")
check("health cloud keys: empty or blank variables are not keys (phantom credentials)", has(), [])
open(f"{hh}/.env", "w").write("OPENROUTER_API_KEY=\nGEMINI_API_KEY=\n")
check("health cloud keys: empty lines in the person's .env are not keys", has(), [])
json.dump({"credential_pool": {"openrouter": [{"id": "a1", "api_key": "sk-or-xxxxxxxxxxxx"}], "nvidia": [{"id": "b2", "api_key": ""}]}}, open(f"{hh}/auth.json", "w"))
check("health cloud keys: an OpenRouter key from the pool counts, an empty pool entry does not", has(), ["OPENROUTER_API_KEY"])
os.remove(f"{hh}/auth.json")
os.environ["OPENROUTER_API_KEY"] = "sk-or-yyyyyyyyyyyy"
check("health cloud keys: an OpenRouter key from the environment counts", has(), ["OPENROUTER_API_KEY"])
os.environ.clear(); os.environ.update(_env)
if _home is None:
    os.environ.pop("HERMES_HOME", None)

# `gateway ayuda` and patches/help_menu.py on stand-ins
import re
def ayuda(argv, cfg, prefs_lang=None):
    json.dump(cfg, open(f"{tmp}/gw.json", "w"))
    json.dump({"lang": prefs_lang} if prefs_lang else {}, open(f"{tmp}/prefs.json", "w"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        gw.cmd_ayuda(argv)
    return out.getvalue()


o = ayuda([], {})
check("ayuda: the seven names of the menu", all(f"/{c}" in o for c in ("new", "stop", "sleep", "health", "settings", "manual", "feedback")), True)
check("ayuda: the older names are not advertised", not any(f"/{c}" in o for c in ("estado", "idioma", "voz", "avisos", "dormir", "opinion", "compartir")), True)
check("ayuda: no Zabbix without a token", "/mon" in o, False)
check("ayuda: Zabbix on a stack that has it", "/mon" in ayuda([], {"zabbix": {"url": "u", "token": "t"}}), True)
check("ayuda: /settings listed in every language", all(any(l.startswith("/settings") for l in ayuda([], {}, prefs_lang=lg).splitlines()) for lg in ("es", "ru", "en")), True)
menu_names = [x.split("\t")[0] for x in ayuda(["--menu"], {}).splitlines()]
check("ayuda menu: seven names plus help", menu_names == ["new", "stop", "sleep", "health", "settings", "manual", "feedback", "help"], True)
check("ayuda menu: every name is valid for Telegram (a-z, 0-9, _; 1-32) and every description 1-256 characters",
      all(re.fullmatch(r"[a-z0-9_]{1,32}", n) for n in menu_names) and all(1 <= len(x.split("\t")[1]) <= 256 for lg in ("es", "ru", "en") for x in ayuda(["--menu"], {}, prefs_lang=lg).splitlines()), True)
check("ayuda: points to the full list", o.rstrip().endswith("/commands"), True)
menu = [ln.split("\t") for ln in ayuda(["--menu"], {"zabbix": {"url": "u", "token": "t"}}).splitlines()]
check("ayuda menu: name<TAB>description, Telegram-valid names",
      all(len(x) == 2 and re.fullmatch(r"[a-z0-9_]{1,32}", x[0]) and 0 < len(x[1]) <= 256 for x in menu), True)
check("ayuda menu: /help last", menu[-1][0], "help")
check("ayuda language: /idioma first", ayuda(["--lang"], {"lang": "en"}, prefs_lang="ru").strip(), "ru")
check("ayuda language: the stack's lang when /idioma is auto", ayuda(["--lang"], {"lang": "ru"}, prefs_lang="auto").strip(), "ru")
check("ayuda language: English by default", ayuda(["--lang"], {}).strip(), "en")
check("ayuda language: the stack's lang, Spanish", ayuda(["--lang"], {"lang": "es"}).strip(), "es")
_cfg_was = open(f"{tmp}/gw.json").read()
check("ayuda language: a choice outside the installation's \"langs\" gives its first", ayuda(["--lang"], {"langs": ["es", "en"]}, prefs_lang="ru").strip(), "es")

# start_hermes.sh: Hermes's own texts are English when `gateway ayuda --lang` fails (the block itself, with stand-ins for both commands)
ui_block = re.search(r"^_ui=\$\(gateway ayuda --lang.*?^fi$", open(f"{HERE}/start_hermes.sh").read(), re.M | re.S).group(0)
for said, want in (("exit 1", "en"), ("echo ru", "ru")):
    stand = tempfile.mkdtemp()
    for name, body in (("gateway", said), ("hermes", f'echo "$@" >> {stand}/calls')):
        open(f"{stand}/{name}", "w").write(f"#!/bin/sh\n{body}\n")
        os.chmod(f"{stand}/{name}", 0o755)
    subprocess.run(["bash", "-c", ui_block], env={"PATH": f"{stand}:/usr/bin:/bin", "HOME": stand}, check=True, capture_output=True)
    check(f"start_hermes.sh: Hermes's language when the command says '{said}'", open(f"{stand}/calls").read().split(), ["config", "set", "display.language", want])


# which voice language a text gets: its own when it shows one, else the person's; never Spanish just because nothing says otherwise
def spoken(text, cfg, prefs_lang=None):
    json.dump(cfg, open(f"{tmp}/gw.json", "w"))
    json.dump({"lang": prefs_lang} if prefs_lang else {}, open(f"{tmp}/prefs.json", "w"))
    return gw.text_lang(text)


NO_CLUE = "http://x.example 123"
check("speech: a text of no clear language, nothing set: English", spoken(NO_CLUE, {}), "en")
check("speech: a text of no clear language: the person's, else the stack's; English where there is no voice",
      [spoken(NO_CLUE, {"lang": "es"}), spoken(NO_CLUE, {"lang": "es"}, "ru"), spoken(NO_CLUE, {}, "pt")], ["es", "ru", "en"])
check("speech: Spanish letters alone are Spanish whatever is set", spoken(gw.L.data("tts_selftest", "es")["accented"], {"lang": "ru"}), "es")
open(f"{tmp}/gw.json", "w").write(_cfg_was)   # the pref() runs below read this file
PLAIN_ARGS = ("", "es|ru|en|auto", "[N]", "[now|later|cancel]", "freeze|shutdown yes", "[language|voice|listen|alerts|packs|feedback]")   # typed syntax, no translation
check("ayuda: same keys in every language", (untranslated({k: v for k, v in gw.AYUDA.items() if isinstance(v, str)}),
      untranslated({k: v[1] for k, v in gw.AYUDA.items() if isinstance(v, tuple)}),
      untranslated({k: v[0] for k, v in gw.AYUDA.items() if isinstance(v, tuple) and v[0] not in PLAIN_ARGS}, "help args")), ([], [], []))
check("ayuda: every listed command has a text", all(c in gw.AYUDA for c in gw.AYUDA_ORDER + gw.AYUDA_ZBX + ("help",)), True)

bindir = f"{tmp}/bin"; os.makedirs(bindir)
open(f"{bindir}/gateway", "w").write("#!/bin/sh\n[ \"$2\" = --menu ] && printf 'estado\\twhat works\\nhelp\\tthis help\\n' || echo HELP-BRIDGEAI\n")
os.chmod(f"{bindir}/gateway", 0o755)
sc, cp = f"{tmp}/slash_commands.py", f"{tmp}/commands_platforms.py"
open(sc, "w").write(textwrap.dedent('''\
    import asyncio
    def _execute(c, options=None):
        class R: text = "HERMES-HELP"
        return R()
    def _preview(text: str, limit: int = 60) -> str:
        return text
    class S:
        def _catalog_options(self, event): return {}
        def _telegramized_command_reply(self, event, text): return text
        async def _handle_help_command(self, event: MessageEvent) -> str:
            """Handle /help command - list available commands."""
            return self._telegramized_command_reply(
                event, _execute("help", options=self._catalog_options(event)).text)
    ''').replace("event: MessageEvent", "event"))
open(cp, "w").write(textwrap.dedent('''\
    def telegram_bot_commands(include_plugins=True): return [("help", "h"), ("kanban", "k")]
    def _collect_gateway_skill_entries(platform, **k): return [], 0
    def _normalize_telegram_desc(d): return d
    def telegram_menu_commands(max_commands: int = 100) -> tuple:
        core_commands = list(telegram_bot_commands(include_plugins=False))
        entries, hidden_count = _collect_gateway_skill_entries(
            platform="telegram", max_slots=None)
        return core_commands, hidden_count
    '''))
for _ in range(2):
    subprocess.run([sys.executable, f"{HERE}/patches/help_menu.py", sc, cp], check=True, capture_output=True)
class Ev:
    def __init__(s, a=""): s.a = a
    def get_command_args(s): return s.a
for with_gateway in (True, False):
    os.environ["PATH"] = (bindir + os.pathsep if with_gateway else "") + "/usr/bin:/bin"
    ns = {}; exec(open(sc).read(), ns); nm = {}; exec(open(cp).read(), nm)
    want = ("HELP-BRIDGEAI", [("estado", "what works"), ("help", "this help")]) if with_gateway else ("HERMES-HELP", [("help", "h"), ("kanban", "k")])
    check(f"help_menu patch, gateway {'present' if with_gateway else 'missing'}",
          (asyncio.run(ns["S"]()._handle_help_command(Ev())), nm["telegram_menu_commands"]()[0]), want)
os.environ["PATH"] = bindir + os.pathsep + "/usr/bin:/bin"
check("help_menu patch: /help <filter> keeps Hermes's catalog", asyncio.run(ns["S"]()._handle_help_command(Ev("model"))), "HERMES-HELP")

# gateway bajar: every item at once, a summary, a status file, and no download while the disk is short
import io, contextlib, tempfile
json.dump({"lang": "es"}, open(f"{tmp}/prefs.json", "w"))   # the download replies below are read in Spanish
dl = tempfile.mkdtemp()
fake = tempfile.mkdtemp()
open(f"{fake}/yt-dlp", "w").write('#!/bin/sh\nsleep 1\nfor a; do last="$a"; done\nf="%s/$(echo "$last" | tr -c "a-z0-9\\n" _).mp4"\n'
                                 'head -c 2048 /dev/zero > "$f"; echo "$f"\n' % dl)
open(f"{fake}/aria2c", "w").write('#!/bin/sh\nsleep 1\nfor a; do case "$a" in --dir=*) d="${a#--dir=}";; esac; done\n'
                                 'mkdir -p "$d/Peli"; head -c 2097152 /dev/zero > "$d/Peli/peli.mkv"\n')
os.chmod(f"{fake}/yt-dlp", 0o755); os.chmod(f"{fake}/aria2c", 0o755)
os.environ["PATH"] = fake + os.pathsep + os.environ["PATH"]
gw.DL_DIR, gw.DL_MIN_FREE, gw.DL_VERIFY = dl, 0, False     # the stand-ins below are not real media
t0, buf = time.time(), io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = gw.cmd_bajar(["https://youtu.be/a", "search:trailer b", "magnet:?xt=urn:btih:00", "buscar:trailer c"])
check("bajar: four downloads in parallel take about one, not four", (rc, time.time() - t0 < 3.5), (0, True))
check("download: search:TEXT (English) and buscar:TEXT (older) both become a YouTube search",
      (os.path.exists(f"{dl}/ytsearch1_trailer_b.mp4"), os.path.exists(f"{dl}/ytsearch1_trailer_c.mp4")), (True, True))
check("bajar: the summary lists every file", buf.getvalue().count("    " + dl), 4)
st = [json.loads(l) for l in open(f"{dl}/.bajar.jsonl")]
check("bajar: status file, one start and one end per item", sorted(r["state"] for r in st), ["done"] * 4 + ["downloading"] * 4)
check("bajar: a torrent is measured by its folder", [r["mb"] for r in st if r["kind"] == "torrent" and r["state"] == "done"], [2.0])
gw.DL_MIN_FREE = 1e18
with contextlib.redirect_stdout(io.StringIO()):
    check("bajar: a disk under the minimum refuses to start", gw.cmd_bajar(["https://youtu.be/d"]), 1)
check("bajar: and says why", json.loads(open(f"{dl}/.bajar.jsonl").readlines()[-1])["state"], "no_space")
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    gw.cmd_bajar(["estado"])
check("bajar estado: one line per download and the free space", (buf.getvalue().count(ES["dl_done"]), ES["dl_free"] in buf.getvalue()), (4, True))
gw.DL_MIN_FREE = 0
open(f"{fake}/yt-dlp.args", "w").close()
open(f"{fake}/yt-dlp", "w").write('#!/bin/sh\nprintf "%%s\\n" "$@" > %s/yt-dlp.args\nsleep 30\n' % fake)
with contextlib.redirect_stdout(io.StringIO()) as out:
    check("bajar: an unknown dash word is refused, never passed to yt-dlp", gw.cmd_bajar(["--exec", "touch /tmp/x", "https://youtu.be/e"]), 2)
check("bajar: ...and nothing ran", open(f"{fake}/yt-dlp.args").read(), "")
gw.DL_MAX_SECONDS = 1
t0 = time.time()
with contextlib.redirect_stdout(io.StringIO()):
    gw.cmd_bajar(["https://youtu.be/f"])
args = open(f"{fake}/yt-dlp.args").read().splitlines()
check("bajar: the link goes after --, so it can never be read as an option", args[-2:], ["--", "https://youtu.be/f"])
last = json.loads(open(f"{dl}/.bajar.jsonl").readlines()[-1])
check("bajar: a download past the time limit is cut and says so", (last["state"], ES["dl_over_limit"] in last.get("error", ""), time.time() - t0 < 10), ("error", True, True))
gw.DL_MAX_SECONDS = 6 * 3600

# a download is checked when it ends: direct file links go to aria2c with a size check, and an empty, unfinished or
# unreadable result is "damaged" and stays where it is
import shutil
check("direct link: a file path is recognised, a video page is not",
      [gw.dl_direct_file(u) for u in ("https://x.org/a/b.AVI", "http://x.org/f.zip?x=1", "https://youtu.be/abc", "https://x.org/page", "ftp://x.org/a.zip", "magnet:?xt=1")],
      [True, True, False, False, False, False])
check("unique name: never over an existing file", (gw.dl_unique(f"{dl}/nope.zip"), gw.dl_unique(f"{dl}/peli.mkv") if os.path.exists(f"{dl}/peli.mkv") else None)[0], f"{dl}/nope.zip")
open(f"{dl}/taken.zip", "w").write("x")
check("unique name: a taken name gets (1)", gw.dl_unique(f"{dl}/taken.zip"), f"{dl}/taken (1).zip")
open(f"{fake}/aria2c", "w").write('#!/bin/sh\nfor a; do case "$a" in --dir=*) d="${a#--dir=}";; esac; last="$a"; done\n'
                                 'f="$d/$(basename "$last")"; head -c 4096 /dev/zero > "$f"\n'
                                 'if [ -n "$FAKE_UNFINISHED" ]; then : > "$f.aria2"; fi\n')
os.chmod(f"{fake}/aria2c", 0o755)
with contextlib.redirect_stdout(io.StringIO()):
    rc = gw.cmd_bajar(["https://files.example/multi/taken.zip"])
last = json.loads(open(f"{dl}/.bajar.jsonl").readlines()[-1])
check("direct link: done, kind archivo, moved out of the hidden folder without replacing 'taken.zip'",
      (rc, last["kind"], last["state"], last["files"], open(f"{dl}/taken.zip").read(), os.path.getsize(f"{dl}/taken (1).zip")),
      (0, "archivo", "done", [f"{dl}/taken (1).zip"], "x", 4096))
check("direct link: the hidden working folder is gone after success", [x for x in os.listdir(dl) if x.startswith(".archivo-")], [])
os.environ["FAKE_UNFINISHED"] = "1"
with contextlib.redirect_stdout(io.StringIO()):
    gw.cmd_bajar(["https://files.example/multi/half.avi"])
os.environ.pop("FAKE_UNFINISHED")
last = json.loads(open(f"{dl}/.bajar.jsonl").readlines()[-1])
hidden = [x for x in os.listdir(dl) if x.startswith(".archivo-")]
check("direct link: unfinished is 'damaged', says where it is, and nothing was moved or deleted",
      (last["state"], ES["dl_unfinished"] in last["error"], len(hidden) == 1 and os.path.exists(f"{dl}/{hidden[0]}/half.avi"), os.path.exists(f"{dl}/half.avi")),
      ("damaged", True, True, False))
open(f"{dl}/empty.mp3", "w").close()
check("problems: an empty file is named", gw.dl_problems([f"{dl}/empty.mp3"]), [ES["dl_empty"]])
if shutil.which("ffprobe"):
    gw.DL_VERIFY = True
    open(f"{dl}/cut.mp4", "wb").write(b"\x00" * 5000)
    check("problems: media ffprobe cannot read is reported as possibly truncated", gw.dl_problems([f"{dl}/cut.mp4"]), [ES["dl_unreadable"]])
    gw.DL_VERIFY = False
check("problems: a good file and a plain archive give nothing", gw.dl_problems([f"{dl}/taken.zip"]), [])

# gateway mapa: checked places, a keyless fallback for every part (Photon then Nominatim, FOSSGIS OSRM, a
# picture drawn here from OSM tiles), transit only as a link, no coordinates or place names in the log
import http.server, threading, urllib.parse
from PIL import Image
tile_png = io.BytesIO(); Image.new("RGB", (256, 256), "#cde").save(tile_png, "PNG"); tile_png = tile_png.getvalue()
seen, fail = [], set()
class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def reply(self, code, body, ctype="application/json"):
        self.send_response(code); self.send_header("Content-Type", ctype); self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = dict(urllib.parse.parse_qsl(u.query)); seen.append((u.path, q))
        text = q.get("text") or q.get("q") or ""
        if u.path == "/v1/geocode/search" and "Mardel" in text:
            return self.reply(200, {"results": [{"name": "Mardel", "formatted": "street", "result_type": "street", "lat": -34.62, "lon": -58.49},
                                                {"name": "Mardel", "formatted": "city", "result_type": "city", "lat": -38.0, "lon": -57.55}]})
        if u.path == "/api/" and "Mardel" in text:
            city = q.get("osm_tag") == "!highway" and "Street" not in text
            return self.reply(200, {"features": [{"properties": {"name": "Mardel", "osm_key": "place" if city else "highway"},
                                                  "geometry": {"coordinates": [-57.55, -38.0] if city else [-58.49, -34.62]}}]})
        if u.path == "/v1/geocode/search":
            if "broken" in text or "down" in text:
                return self.reply(500, {"error": "x"})
            if "nothing" in text:
                return self.reply(200, {"results": []})
            return self.reply(200, {"results": [{"name": text, "formatted": text + ", City", "lat": -34.6, "lon": -58.43, "rank": {"confidence": 1}}]})
        if u.path == "/api/":
            if "broken" in text or "nothing" in text:
                return self.reply(503 if "broken" in text else 200, {"features": []})
            far = "faraway" in text
            return self.reply(200, {"features": [{"properties": {"name": text, "street": "Road", "housenumber": "1", "city": "City Photon"},
                                                  "geometry": {"coordinates": [-58.44, -31.4 if far else -34.62]}}]})
        if u.path == "/v1/geocode/reverse":
            return self.reply(500 if "reverse" in fail else 200, {"results": [{"formatted": "First Road 100, District Two", "street": "First Road", "housenumber": "100"}]})
        if u.path == "/reverse" and "lat" in q and "format" not in q:
            if "photon_reverse" in fail:
                return self.reply(503, {})
            return self.reply(200, {"features": [{"properties": {"street": "First Road", "housenumber": "100", "district": "District Two",
                                                                 "city": "County Three", "country": "Argentina"}}]})
        if u.path == "/reverse":
            return self.reply(200, {"display_name": "First Road, District Two, OSM", "address": {"road": "First Road", "suburb": "District Two"}})
        if u.path == "/search":
            return self.reply(200, [] if "nothing" in text else [{"name": text, "display_name": text + ", OSM", "lat": "-34.61", "lon": "-58.44", "importance": .5}])
        if u.path == "/v1/routing":
            if "routing" in fail:
                return self.reply(500, {})
            line = [[-58.37 - i / 1000, -34.59 - i / 2000] for i in range(600)]
            return self.reply(200, {"features": [{"geometry": {"type": "MultiLineString", "coordinates": [line]},
                                                  "properties": {"distance": 7100, "time": 6780, "legs": [{"steps": [
                                                      {"instruction": {"text": "Head towards the west"}, "distance": 300}] * 20}]}}]})
        if u.path.startswith("/routed-foot/route/v1/driving/"):
            steps = [{"maneuver": {"type": "depart"}, "name": "", "distance": 100},
                     {"maneuver": {"type": "turn", "modifier": "right"}, "name": "Av. Córdoba", "distance": 400},
                     {"maneuver": {"type": "turn", "modifier": "left"}, "name": "", "distance": 2},
                     {"maneuver": {"type": "roundabout", "exit": 2}, "name": "", "distance": 50},
                     {"maneuver": {"type": "arrive"}, "name": "", "distance": 0}]
            return self.reply(200, {"routes": [{"distance": 2052, "duration": 1654, "legs": [{"steps": steps}],
                                                "geometry": {"coordinates": [[-58.44, -34.62], [-58.43, -34.61], [-58.42, -34.60]]}}]})
        if u.path.startswith("/short/"):                 # a short map link: redirects, like maps.app.goo.gl
            where = {"/short/ok": "/maps/place/Plaza+Test/@-34.60,-58.40,17z/data=!3d-34.6011!4d-58.4033",
                     "/short/consent": "/consent?continue=" + urllib.parse.quote("https://www.google.com/maps/place/Other/@-34.5,-58.5,15z", safe=""),
                     "/short/evil": "http://evil.example.test/x?ll=-1.5,-2.5", "/short/name": "/maps/place/Mardel/",
                     "/short/loop1": "/short/loop2", "/short/loop2": "/short/loop1"}.get(u.path)
            if where is None:
                return self.reply(404, {})
            self.send_response(302); self.send_header("Location", where); self.send_header("Content-Length", "0"); self.end_headers()
            return
        if u.path.startswith("/maps/") or u.path == "/consent":
            return self.reply(200, b"<html>never read</html>", "text/html")
        if u.path.startswith("/t/"):
            return self.reply(200, tile_png, "image/png")
        self.reply(404, {})
    def do_POST(self):
        seen.append((urllib.parse.urlparse(self.path).path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        if "staticmap" in fail:
            return self.reply(502, {"error": "x"})
        self.reply(200, b"\xff\xd8fakejpeg", "image/jpeg")
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"
gw.GEOAPIFY = gw.GEOAPIFY_MAPS = gw.NOMINATIM = gw.PHOTON = gw.OSRM = base
gw.TILES = base + "/t/{z}/{x}/{y}.png"
gw.MAP_DIR, gw.TRACK, gw.LOG = f"{tmp}/mapas", f"{tmp}/track.jsonl", f"{tmp}/maplog"
os.environ["HERMES_HOME"] = tmp
fresh = importlib.util.module_from_spec(spec); spec.loader.exec_module(fresh)
gw.env_key = fresh.env_key                             # the estado checks above stubbed it
open(f"{tmp}/.env", "w").write("GEOAPIFY_API_KEY=k123\n")
open(gw.TRACK, "w").write(json.dumps({"lat": -34.61, "lon": -58.38, "time": "14:30"}) + "\n")
json.dump({"lang": "es"}, open(f"{tmp}/prefs.json", "w"))   # the route steps below are read in Spanish
def mapa(*a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = gw.cmd_mapa(list(a))
    return rc, buf.getvalue()
def picture(out):
    return open(out.split("MEDIA:")[1].split()[0], "rb").read()[:2] if "MEDIA:" in out else None
rc, out = mapa("buscar", "Nature Reserve")
check("mapa buscar: Geoapify, biased to the person's last pin", (rc, seen[-1][0], seen[-1][1].get("bias")), (0, "/v1/geocode/search", "proximity:-58.38,-34.61"))
check("mapa buscar: address, coordinates, distance and link", all(x in out for x in ("City", "-34.600000", "km from your location", "maps/search")), True)
rc, out = mapa("buscar", "down")
check("mapa buscar: Geoapify down -> Photon, biased too", (rc, seen[-1][0], seen[-1][1].get("lat"), "Road 1" in out), (0, "/api/", "-34.61", True))
rc, out = mapa("buscar", "broken")
check("mapa buscar: Photon down too -> Nominatim", (rc, seen[-1][0], "OSM" in out), (0, "/search", True))
rc, out = mapa("buscar", "nothing")
check("mapa buscar: nothing found anywhere says so, exit 1", (rc, "I did not find" in out), (1, True))
rc, out = mapa("buscar", "down faraway")
check("mapa buscar: a match far from the person is flagged", "far from the person" in out, True)
check("mapa buscar: when every match is far, it says the name may be misheard", "misheard" in out, True)
check("mapa buscar: a near match gets no misheard note", "misheard" in mapa("buscar", "down")[1], False)
# map links the person pastes: read, never searched as text
import re as _re
LONG = "https://www.google.com/maps/place/Plaza+Test/@-34.60,-58.40,17z/data=!3d-34.6011!4d-58.4033"
check("map link: Google's own pin (!3d!4d) wins over the map centre, and the place name is read",
      (gw.link_coords(LONG), gw.map_link(LONG)["name"]), ((-34.6011, -58.4033), "Plaza Test"))
check("map link: coordinates in q=, ll=, @ and OpenStreetMap forms",
      [gw.link_coords(u) for u in ("https://www.google.com/maps?q=-34.5,-58.5", "https://maps.apple.com/?ll=-34.5%2C-58.5", "https://www.google.com/maps/@-34.5,-58.5,15z",
                                   "https://www.openstreetmap.org/#map=17/-34.5/-58.5", "https://www.openstreetmap.org/?mlat=-34.5&mlon=-58.5", "https://www.google.com/maps")],
      [(-34.5, -58.5)] * 5 + [None])
check("map link: only hosts of a map service are followed",
      ([bool(gw.MAP_LINK_HOST.match(h)) for h in ("maps.app.goo.gl", "goo.gl", "www.google.com.ar", "maps.google.com", "www.openstreetmap.org", "maps.apple.com")],
       [bool(gw.MAP_LINK_HOST.match(h)) for h in ("evil.com", "google.com.evil.com", "evilgoogle.com", "127.0.0.1", "goo.gl.evil.com", "notgoo.gl", "google.evil")]),
      ([True] * 6, [False] * 7))
check("map link: a text that is not a map link is not one", (gw.map_link("https://example.com/maps?q=-34.5,-58.5"), gw.map_link("no link here")), (None, None))
real_host = gw.MAP_LINK_HOST
gw.MAP_LINK_HOST = _re.compile(r"^127\.0\.0\.1$")      # the fake server stands in for the map service
try:
    p = gw.map_place(f"look at this place {base}/short/ok please", gw.last_pin())
    check("map link: a short link is followed to the place (pin, name)", (p["lat"], p["lon"], p["name"], p["src"]), (-34.6011, -58.4033, "Plaza Test", "link"))
    p = gw.map_place(f"{base}/short/consent", gw.last_pin())
    check("map link: a consent page in the middle still gives the place (continue=)", (p["lat"], p["lon"], p["name"]), (-34.5, -58.5, "Other"))
    check("map link: a redirect to a host that is not a map service is not read", gw.map_place(f"{base}/short/evil", gw.last_pin()), None)
    check("map link: a redirect loop ends, with nothing", gw.map_place(f"{base}/short/loop1", gw.last_pin()), None)
    p = gw.map_place(f"{base}/short/name", gw.last_pin())
    check("map link: a link with only the place name searches the name and says so", (p["src"], p["lat"]), ("link-name", -38.0))
    rc, out = mapa("donde", f"{base}/short/ok")
    check("mapa donde with a link: the place, its address and the distance from the last pin",
          (rc, "Plaza Test: First Road 100, District Two" in out, "km from your last location" in out), (0, True, True))
    rc, out = mapa("donde", f"{base}/short/name")
    check("mapa donde with a name-only link says it came from the name", (rc, "not from coordinates" in out), (0, True))
    rc, out = mapa("buscar", f"{base}/short/ok")
    check("mapa buscar with a link: the place with its coordinates, no text search", (rc, "-34.601100, -58.403300" in out, "Plaza Test" in out), (0, True, True))
    rc, out = mapa("buscar", f"{base}/short/evil")
    check("mapa buscar with a link that leads nowhere: not found, exit 1", (rc, "I did not find" in out), (1, True))
finally:
    gw.MAP_LINK_HOST = real_host
rc, out = mapa("donde")
check("mapa donde: the last pin's address from Geoapify", (rc, ES["my_location"] + " (14:30): First Road 100, District Two (geoapify)" in out, seen[-1][1].get("lat")), (0, True, "-34.61"))
fail.add("reverse")
rc, out = mapa("donde", "-34.61,-58.39")
check("mapa donde: Geoapify down -> Photon, for a lat,lon", (rc, "First Road 100, District Two, County Three, Argentina (photon)" in out), (0, True))
fail.add("photon_reverse")
rc, out = mapa("donde", "-34.61,-58.39")
check("mapa donde: Photon down too -> Nominatim", (rc, "(osm)" in out), (0, True))
fail.difference_update({"reverse", "photon_reverse"})
del seen[:]
rc, out = mapa("ruta", ES["here"], "Central Park", "--modo", "transporte")
check("mapa ruta transporte: no routing call, the transit link, a picture", (rc, [p for p, _ in seen if "rout" in p], "travelmode=transit" in out,
      picture(out)), (0, [], True, b"\xff\xd8"))
del seen[:]
rc, out = mapa("ruta", "-34.59,-58.37", "Plaza", "--modo", "pie")
body = [b for p, b in seen if p == "/v1/staticmap"][0]
check("mapa ruta pie: distance, time, 15 steps and a note for the rest", ("7.1 km, about 113 min" in out, out.count("Head towards"), "5 more steps" in out), (True, 15, True))
check("mapa ruta pie: the line is thinned for the picture, two numbered markers",
      (len(body["geometries"][0]["value"]) <= 260, [m["text"] for m in body["markers"]]), (True, ["1", "2"]))
fail.update({"routing", "staticmap"})
rc, out = mapa("ruta", "-34.59,-58.37", "-34.60,-58.42")
check("mapa: Geoapify routing and picture down -> OSRM steps in words and a picture drawn here",
      (rc, "2.1 km, about 28 min" in out, ES["turn_right"] in out, ES["exit_two"] in out,
       ES["turn_left"] in out, picture(out)), (0, True, True, True, False, b"\xff\xd8"))
fail.clear()
open(f"{tmp}/.env", "w").write("")
del seen[:]
rc, out = mapa("puntos", "Obelisco", "Planetario")
paths = [p for p, _ in seen]
check("mapa without any key: Photon finds, the picture is drawn here from tiles, Geoapify never called",
      (rc, all(p == "/api/" or p.startswith("/t/") for p in paths), any(p.startswith("/t/") for p in paths), picture(out)), (0, True, True, b"\xff\xd8"))
del seen[:]
rc, out = mapa("puntos", "Obelisco", "Planetario")
check("mapa: tiles are kept and reused", [p for p, _ in seen if p.startswith("/t/")], [])
gw.TILES = base + "/missing/{z}/{x}/{y}.png"
import shutil; shutil.rmtree(f"{gw.MAP_DIR}/.tiles")
rc, out = mapa("puntos", "Obelisco")
check("mapa: no picture possible -> says so, links still there, exit 0", (rc, "could not be drawn" in out, "maps/search" in out), (0, True, True))
open(f"{tmp}/.env", "w").write("GEOAPIFY_API_KEY=k123\n")
check("mapa: a place name prefers the city over a nearer street (Geoapify)", gw.map_place("Mardel", gw.last_pin())["lat"], -38.0)
open(f"{tmp}/.env", "w").write("")
check("mapa: a place name asks Photon for places first", gw.map_place("Mardel", gw.last_pin())["lat"], -38.0)
del seen[:]
gw.geocode("Mardel 1234")
check("mapa: an address (digits) keeps streets: no place filter", [q.get("osm_tag") for p, q in seen if p == "/api/"], [None])
# English sub-verbs, flags and modes (shown in the help) and the older Spanish ones (hidden) give the same answer
fail.update({"routing", "staticmap"})
rc1, out1 = mapa("route", "-34.59,-58.37", "-34.60,-58.42", "--mode", "walk")
rc2, out2 = mapa("ruta", "-34.59,-58.37", "-34.60,-58.42", "--modo", "pie")
check("map route --mode walk = mapa ruta --modo pie", (rc1, rc2, out1.split("Map picture")[0] == out2.split("Map picture")[0], "Route (walk)" in out1), (0, 0, True, True))
rc1, out1 = mapa("route", "here", "Obelisco", "--mode", "transit")
check("map route --mode transit: the transit link", (rc1, "travelmode=transit" in out1), (0, True))
fail.clear()
check("map points and map where answer like puntos and donde",
      (mapa("points", "Obelisco")[0], mapa("where")[1].split("\n")[0] == mapa("donde")[1].split("\n")[0]), (0, True))
check("map search = mapa buscar", mapa("search", "Mardel")[1] == mapa("buscar", "Mardel")[1], True)
check("map near with only coordinates points at the English verbs", ("gateway map near" in mapa("near", "-34.5", "-58.4")[1]), True)
rc, out = mapa("nope", "x")
check("map: an unknown sub-verb is a one-line hint to the English help", (rc, "gateway help map" in out), (2, True))
os.unlink(gw.TRACK)
rc, out = mapa("ruta", ES["here"], "Obelisco")
check("mapa: the word for 'here' with no pin saved says so", (rc, "you have no location saved" in out), (1, True))
check("mapa: bad usage", mapa("ruta", "solo-uno")[0], 2)
logtxt = open(gw.LOG).read()
check("mapa: the log holds no place names or coordinates", any(x in logtxt for x in ("Reserve", "Central", "Obelisco", "Córdoba", "First Road", "-34.6", "-58.3")), False)
check("mapa: the log says which source served", ('"route": "osrm"' in logtxt, '"image": "osm"' in logtxt, '"src": "photon"' in logtxt), (True, True, True))
srv.shutdown()

# gateway dato: one structured keyless source per question, named in the output, fallbacks, nothing in the log
RSS = b'<?xml version="1.0"?><rss><channel><item><title>Headline one</title><link>https://x/1</link></item><item><title>Two</title><link>https://x/2</link></item></channel></rss>'
RDF = b'<?xml version="1.0"?><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/"><item><title>Novost</title><link>https://y/1</link></item></rdf:RDF>'
down = set()
class FakeDato(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def reply(self, code, body, ctype="application/json"):
        self.send_response(code); self.send_header("Content-Type", ctype); self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = dict(urllib.parse.parse_qsl(u.query))
        if any(u.path.startswith(d) for d in down):
            return self.reply(503, {})
        m = "_ecmwf_ifs025", "_gfs_seamless"
        if u.path == "/v1/forecast":
            daily = {"time": ["2026-11-01", "2026-11-02"]}
            for sfx, prob in zip(m, ([10, 88], [60, 93])):
                daily.update({f"weather_code{sfx}": [3, 63], f"temperature_2m_max{sfx}": [21, 24], f"temperature_2m_min{sfx}": [14, 16],
                              f"precipitation_probability_max{sfx}": prob, f"precipitation_sum{sfx}": [0, 5.1],
                              f"wind_speed_10m_max{sfx}": [18, 16], f"uv_index_max{sfx}": [8, 7],
                              f"sunrise{sfx}": ["2026-11-01T05:52", "2026-11-02T05:51"], f"sunset{sfx}": ["2026-11-01T19:23", "2026-11-02T19:24"]})
            return self.reply(200, {"daily": daily, "current": {"temperature_2m_ecmwf_ifs025": 20.3, "weather_code_ecmwf_ifs025": 0}, "q": q})
        if u.path == "/v1/air-quality":
            return self.reply(200, {"current": {"us_aqi": 51, "pm2_5": 9.3, "uv_index": 3.3}})
        if u.path == "/v1/dolares":
            return self.reply(200, [{"nombre": "Blue", "compra": 1545, "venta": 1565, "fechaActualizacion": "2026-10-31T17:57:00.000Z"}])
        if u.path == "/v1/cotizaciones":
            return self.reply(200, [{"moneda": "USD", "venta": 1560}, {"moneda": "EUR", "venta": 1714.4}])
        if u.path == "/v2/latest":
            return self.reply(200, {"blue": {"value_buy": 1532, "value_sell": 1565}})
        if u.path.startswith("/v1/feriados/"):
            return self.reply(200, [{"fecha": "2020-01-01", "nombre": "Past holiday", "tipo": "x"}, {"fecha": "2099-11-09", "nombre": "Coming holiday", "tipo": "inamovible"}])
        if u.path == "/v1/finanzas/indices/inflacion":
            return self.reply(200, [{"fecha": f"2026-0{i}-30", "valor": v} for i, v in zip(range(4, 10), (2.6, 2.1, 1.9, 2.1, 1.7, 1.9))])
        if u.path == "/v1/finanzas/indices/riesgo-pais/ultimo":
            return self.reply(200, {"valor": 787, "fecha": "2026-10-30"})
        if u.path == "/v1/finanzas/indices/uva":
            return self.reply(200, [{"fecha": "2026-11-01", "valor": 2177.53}])
        if u.path.startswith("/api/v3/NextPublicHolidays/"):
            return self.reply(200, [{"date": "2026-11-04", "localName": RU["holiday"], "name": "Unity Day"}])
        if u.path == "/w/rest.php/v1/search/title":
            return self.reply(200, {"pages": [{"key": "Obelisco_de_Buenos_Aires", "title": "Obelisco de Buenos Aires"}, {"key": "O2", "title": "Obelisco (other)"}]})
        if u.path.startswith("/api/rest_v1/page/summary/"):
            return self.reply(200, {"title": "Obelisco de Buenos Aires", "description": "monument", "extract": "A monument.",
                                    "content_urls": {"desktop": {"page": "https://es.wikipedia.org/wiki/Obelisco_de_Buenos_Aires"}}})
        if u.path.startswith("/adsb2/"):
            return self.reply(200, {"ac": [{"flight": "ARG1665 ", "r": "LV-GVD", "t": "B38M", "alt_baro": 3000, "gs": 140, "track": 124, "lat": -34.552, "lon": -58.429},
                                           {"flight": "", "r": "LV-X", "t": "C172", "alt_baro": "ground", "gs": 0, "lat": -34.558, "lon": -58.414},
                                           {"flight": "NOPOS"}]})
        if u.path.startswith("/3/"):
            good = q.get("api_key") == "goodkey1234567890abcd" or self.headers.get("Authorization") == "Bearer eyJgoodtoken1234567890"
            if not good:
                return self.reply(401, {"status_message": "Invalid API key"})
            if u.path == "/3/configuration":
                return self.reply(200, {"images": {}})
            if u.path == "/3/movie/now_playing":
                return self.reply(200, {"results": [{"title": "Film One", "release_date": "2026-10-20", "vote_average": 7.4}]})
            if u.path == "/3/search/multi":
                return self.reply(200, {"results": [{"media_type": "person", "name": "X"}, {"media_type": "tv", "id": 9, "name": "Good Series",
                                                     "first_air_date": "2024-01-01", "vote_average": 8.1, "overview": "About something."}]})
            if u.path == "/3/tv/9/watch/providers":
                return self.reply(200, {"results": {"AR": {"flatrate": [{"provider_name": "Netflix"}]}, "US": {"buy": [{"provider_name": "Apple"}]}}})
        if u.path == "/rss":
            return self.reply(200, RSS, "application/xml")
        if u.path == "/rdf":
            return self.reply(200, RDF, "application/xml")
        self.reply(404, {})
dsrv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeDato)
threading.Thread(target=dsrv.serve_forever, daemon=True).start()
dbase = f"http://127.0.0.1:{dsrv.server_port}"
gw.OPEN_METEO = gw.OPEN_METEO_AIR = gw.DOLARAPI = gw.BLUELYTICS = gw.ARGDATOS = gw.NAGER = gw.WIKI = gw.TMDB = dbase
gw.ADSB = [dbase + "/adsb1/{lat}/{lon}/{nm}", dbase + "/adsb2/{lat}/{lon}/{nm}"]
gw.NEWS = {"ar": [("Paper A", dbase + "/rss"), ("Dead", dbase + "/nothing")], "ru": [("DW", dbase + "/rdf")]}
down.add("/adsb1")
gw.LOG = f"{tmp}/datolog"
def dato(*a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = gw.cmd_dato(list(a))
    return rc, buf.getvalue()
rc, out = dato("clima", "-34.6,-58.38")
check("dato clima: both models' rain chance side by side, the source named, air quality, sunrise and sunset",
      (rc, "rain 10 % / 60 % (ECMWF / GFS)" in out, "Open-Meteo" in out, "index 51" in out, "2026-11-01: overcast" in out, "Now: 20 °C" in out,
       "sun 05:52–19:23" in out), (0, True, True, True, True, True, True))
rc, out = dato("dolar")
check("dato dolar: rates, the Bluelytics check, other currencies", (rc, "Blue: 1545 / 1565" in out, "Bluelytics: blue 1532 / 1565" in out, "EUR 1714.40" in out), (0, True, True, True))
rc, out = dato("feriados")
check("dato feriados: only upcoming ones", (rc, "Coming holiday" in out, "Past holiday" in out), (0, True, False))
rc, out = dato("feriados", "ru")
check("dato feriados RU: Nager.Date", (rc, RU["holiday"] in out, "Nager" in out), (0, True, True))
rc, out = dato("economia")
check("dato economia: last inflation, country risk, UVA", (rc, "1.9 % in 2026-09" in out, "787 points" in out, "2177.53" in out), (0, True, True, True))
rc, out = dato("wiki", "Obelisco")
check("dato wiki: summary, link, other matches", (rc, "A monument." in out, "wiki/Obelisco_de_Buenos_Aires" in out, "Obelisco (other)" in out), (0, True, True, True))
rc, out = dato("aviones", "-34.5592,-58.4156")
check("dato aviones: first source down -> second, nearest first, on the ground said so, no-position entries skipped",
      (rc, "adsb.fi" in out or "adsb" in out, out.index("LV-X") < out.index("ARG1665"), "on the ground" in out, "NOPOS" in out, "914 m" in out),
      (0, True, True, True, False, True))
rc, out = dato("noticias")
check("dato noticias: headlines and links, a dead feed says so", (rc, "Headline one  https://x/1" in out, "Dead: not answering" in out), (0, True, True))
rc, out = dato("noticias", "ru")
check("dato noticias: RDF feeds too", "Novost  https://y/1" in out, True)
# English sub-verbs (shown in the help) and the older Spanish ones (hidden) give the same answer; the log keeps the older kind
check("data weather --days 2 = dato clima --dias 2", dato("weather", "-34.6,-58.38", "--days", "2") == dato("clima", "-34.6,-58.38", "--dias", "2"), True)
check("data dollar / economy / holidays / planes = dolar / economia / feriados / aviones",
      [dato(e) == dato(o) for e, o in (("dollar", "dolar"), ("economy", "economia"), ("holidays", "feriados"))]
      + [dato("planes", "-34.5592,-58.4156") == dato("aviones", "-34.5592,-58.4156")], [True] * 4)
check("data news world = dato noticias mundo", (dato("news", "world")[0], dato("news", "world") == dato("noticias", "mundo")), (0, True))
check("data: an unknown sub-verb is a one-line hint to the English help", (dato("nope")[0], "gateway help data" in dato("nope")[1]), (2, True))
check("data: the log keeps the older kind for an English verb", '"kind": "feriados"' in open(gw.LOG).read().split('"kind": "dolar"')[-1], True)
down.add("/v1/dolares")
rc, out = dato("dolar")
check("dato: a source down says so, exit 1, never invents", (rc, "did not answer" in out), (1, True))
check("dato: bad usage", dato("nada")[0], 2)
logtxt = open(gw.LOG).read()
check("dato: the log has kind, source and result, never places or numbers asked", ('"kind": "clima"' in logtxt, "-34.6" in logtxt, "Obelisco" in logtxt), (True, False, False))
# optional services (keys a person may add): a 💡 line once a week at most, never after "no"; keys checked before
# they are stored; the .env keeps everything else
open(f"{tmp}/.env", "w").write("OTHER_KEY=keepme\n")
rc, out = dato("pelis", "Obelisco")
check("pelis without a key: the Wikipedia summary and one 💡 line with the link", (rc, "A monument." in out, out.count("💡"), "themoviedb.org" in out), (0, True, 1, True))
rc, out = dato("pelis", "Obelisco")
check("pelis without a key: the 💡 line does not repeat within a week", out.count("💡"), 0)
p_ = json.load(open(os.environ["AIBRIDGE_PREFS"])); p_["hints"]["tmdb"] -= 8 * 86400; json.dump(p_, open(os.environ["AIBRIDGE_PREFS"], "w"))
check("pelis without a key: after a week it may say it again", dato("pelis")[1].count("💡"), 1)
with contextlib.redirect_stdout(io.StringIO()):
    gw.cmd_servicios(["no", "tmdb"])
p_ = json.load(open(os.environ["AIBRIDGE_PREFS"])); p_["hints"]["tmdb"] = 0; json.dump(p_, open(os.environ["AIBRIDGE_PREFS"], "w"))
check("servicios no tmdb: never again", dato("pelis")[1].count("💡"), 0)
with contextlib.redirect_stdout(io.StringIO()):
    gw.cmd_servicios(["unmute", "tmdb"])
check("services unmute tmdb (English for si) takes it off the muted list", "tmdb" in json.load(open(os.environ["AIBRIDGE_PREFS"])).get("hints_off", []), False)
with contextlib.redirect_stdout(io.StringIO()):
    gw.cmd_servicios(["mute", "tmdb"])
check("services mute tmdb (English for no) puts it back", "tmdb" in json.load(open(os.environ["AIBRIDGE_PREFS"])).get("hints_off", []), True)
sys.stdin, _b = io.StringIO("hello there friend\n"), io.StringIO()
with contextlib.redirect_stdout(_b):
    _rc = gw.cmd_servicios(["save", "tmdb"])
sys.stdin = sys.__stdin__
check("services save (English for guardar) checks the key the same way", (_rc, ES["not_a_key"] in _b.getvalue()), (1, True))
def guardar(svc, key):
    sys.stdin, buf = io.StringIO(key + "\n"), io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = gw.cmd_servicios(["guardar", svc])
    sys.stdin = sys.__stdin__
    return rc, buf.getvalue()
check("servicios guardar: not key-shaped is refused", guardar("tmdb", "hello there friend")[0], 1)
rc, out = guardar("tmdb", "badkey1234567890abcdef")
check("servicios guardar: a key the service rejects is not stored", (rc, "HTTP 401" in out, "TMDB_API_KEY" in open(f"{tmp}/.env").read()), (1, True, False))
rc, out = guardar("tmdb", "goodkey1234567890abcd")
env_txt = open(f"{tmp}/.env").read()
check("servicios guardar: checked, stored, the rest of the .env kept, mode 600, only the last 4 shown",
      (rc, "TMDB_API_KEY=goodkey1234567890abcd" in env_txt, "OTHER_KEY=keepme" in env_txt, oct(os.stat(f"{tmp}/.env").st_mode)[-3:], "…abcd" in out, "goodkey" in out),
      (0, True, True, "600", True, False))
rc, out = dato("pelis")
check("pelis with a key: cinemas in Argentina from TMDB", (rc, "Film One (2026), 7.4/10" in out, "💡" in out), (0, True, False))
rc, out = dato("pelis", "good series")
check("pelis with a key: the title, where it streams in AR only", (rc, "Good Series (2024, series)" in out, "Included in: Netflix" in out, "Apple" in out), (0, True, True, False))
check("servicios guardar: the long read token works too", guardar("tmdb", "eyJgoodtoken1234567890")[0], 0)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    gw.cmd_servicios(["--json"])
rows = {r["id"]: r for r in json.loads(buf.getvalue())}
check("servicios --json: last 4 only, never the key", (rows["tmdb"]["last4"], "eyJgood" in buf.getvalue(), rows["geoapify"]["last4"]), ("7890", False, None))
with contextlib.redirect_stdout(io.StringIO()):
    gw.cmd_servicios(["quitar", "tmdb"])
check("servicios quitar: the line goes, the rest stays", ("TMDB_API_KEY" in open(f"{tmp}/.env").read(), "OTHER_KEY=keepme" in open(f"{tmp}/.env").read()), (False, True))
check("estado: every language has the services line", all("{s}" in pack_text(gw.ESTADO["svc"], l) for l in ("es", "ru", "en")), True)
check("servicios: the log never holds a key", any(k in open(gw.LOG).read() for k in ("goodkey", "eyJgood", "badkey")), False)
dsrv.shutdown()
# AI keys on the same list: Token Harbor is checked down to a free-model call (its free models start
# switched off), Groq by its model list; both land in the .env the router and the voice notes read
class Th(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def answer(self, code):
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(b"{}")
    def do_GET(self):
        self.answer(200 if self.headers.get("Authorization", "").endswith(("good-free-on-0001", "good-free-off-001", "gsk_good_key_000001")) else 401)
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.answer(200 if self.headers["Authorization"].endswith("good-free-on-0001") else 403)
thsrv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Th)
threading.Thread(target=thsrv.serve_forever, daemon=True).start()
_th, _gq = gw.TOKENHARBOR, gw.GROQ_API
gw.TOKENHARBOR = gw.GROQ_API = f"http://127.0.0.1:{thsrv.server_port}"
rc, out = guardar("tokenharbor", "th-good-free-off-001")
check("tokenharbor: a good key with the free models off says how to switch them on, stores nothing",
      (rc, "Free models" in out, "TOKENHARBOR_API_KEY" in open(f"{tmp}/.env").read()), (1, True, False))
rc, out = guardar("tokenharbor", "th-good-free-on-0001")
check("tokenharbor: checked down to a free-model call, stored", (rc, "TOKENHARBOR_API_KEY=th-good-free-on-0001" in open(f"{tmp}/.env").read()), (0, True))
check("groq: a rejected key is not stored", (guardar("groq", "gsk_bad_key_0000001")[0], "GROQ_API_KEY" in open(f"{tmp}/.env").read()), (1, False))
check("groq: a good key is stored", (guardar("groq", "gsk_good_key_000001")[0], "GROQ_API_KEY=gsk_good_key_000001" in open(f"{tmp}/.env").read()), (0, True))
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    gw.cmd_servicios(["--json", "ru"])
rows = {r["id"]: r for r in json.loads(buf.getvalue())}
check("servicios --json: AI keys are marked for the keys page, with the data-use note in the person's language",
      (rows["tokenharbor"]["kind"], rows["groq"]["kind"], rows["tmdb"]["kind"], RU["training_word"] in rows["tokenharbor"]["note"], rows["groq"]["note"]),
      ("ia", "ia", "servicio", True, None))
for svc in ("tokenharbor", "groq"):
    with contextlib.redirect_stdout(io.StringIO()):
        gw.cmd_servicios(["quitar", svc])
gw.TOKENHARBOR, gw.GROQ_API = _th, _gq
thsrv.shutdown()

# gateway proxmox: GET only on a short path list, TLS pinned to the host's fingerprint,
# the token in the header, nothing about the host in the log
import shutil as _sh, ssl, hashlib
if _sh.which("openssl"):
    pdir = tempfile.mkdtemp()
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=pve-test",
                    "-keyout", f"{pdir}/k.pem", "-out", f"{pdir}/c.pem"], capture_output=True, check=True)
    der = ssl.PEM_cert_to_DER_cert(open(f"{pdir}/c.pem").read())
    fp = ":".join(f"{b:02X}" for b in hashlib.sha256(der).digest())
    pseen, clustered = [], False
    class FakePve(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def reply(self, code, data):
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers()
            self.wfile.write(json.dumps({"data": data}).encode())
        def do_POST(self):
            pseen.append(("POST", self.path)); self.reply(500, None)
        def do_GET(self):
            u = urllib.parse.urlparse(self.path); pseen.append(("GET", u.path, self.headers.get("Authorization")))
            path = u.path[len("/api2/json"):]
            now = time.time()
            if path == "/cluster/resources":
                res = [{"type": "node", "node": "hv1", "status": "online", "cpu": .12, "mem": 30e9, "maxmem": 64e9, "uptime": 90000},
                       {"type": "qemu", "vmid": 105, "name": "docker", "node": "hv1", "status": "running", "cpu": .4, "maxcpu": 4,
                        "mem": 6e9, "maxmem": 8e9, "uptime": 3600, "maxdisk": 80e9},
                       {"type": "lxc", "vmid": 110, "name": "dns", "node": "hv1", "status": "stopped", "maxmem": 1e9},
                       {"type": "qemu", "vmid": 106, "name": "ballooned", "node": "hv1", "status": "running", "mem": 6e9, "maxmem": 8e9},
                       {"type": "storage", "storage": "local-lvm", "node": "hv1", "status": "available", "disk": 90e9, "maxdisk": 100e9}]
                t = urllib.parse.parse_qs(u.query).get("type")
                return self.reply(200, [r for r in res if not t or r["type"] == t[0]])
            if path == "/cluster/status":
                return self.reply(200, ([{"type": "cluster", "name": "home"}] if clustered else []) + [{"type": "node", "name": "hv1", "local": 1}])
            if path == "/cluster/tasks":
                return self.reply(200, [{"type": "vzdump", "id": "110", "node": "hv1", "status": "job errors", "starttime": now - 600},
                                        {"type": "qmstart", "node": "hv1", "status": "OK", "starttime": now - 60}])
            if path == "/nodes/hv1/qemu/105/status/current":
                return self.reply(200, {"name": "docker", "status": "running", "cpus": 4, "cpu": .4, "mem": 6e9, "maxmem": 8e9, "uptime": 3600,
                                        "netin": 1e9, "netout": 2e9, "diskread": 3e9, "diskwrite": 4e9})
            if path == "/nodes/hv1/qemu/106/status/current":
                return self.reply(200, {"name": "ballooned", "status": "running", "cpus": 2, "cpu": .1, "mem": 6e9, "maxmem": 8e9, "uptime": 60,
                                        "ballooninfo": {"total_mem": 8 * 2 ** 30, "free_mem": 1 * 2 ** 30, "avail_mem": 6 * 2 ** 30}})
            if path == "/cluster/backup":
                return self.reply(200, [{"id": "backup-1", "enabled": 1, "schedule": "sun 01:00", "storage": "pbs", "all": 1}])
            if path == "/nodes/hv1/tasks":
                return self.reply(200, [{"id": "105", "status": "OK", "starttime": now - 7200, "endtime": now - 6600}])
            if path == "/cluster/backup-info/not-backed-up":
                return self.reply(200, [{"vmid": 110, "name": "dns"}])
            self.reply(404, None)
    psrv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakePve)
    psrv.handle_error = lambda *a: None                 # the pin test drops the connection on purpose
    sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); sctx.load_cert_chain(f"{pdir}/c.pem", f"{pdir}/k.pem")
    psrv.socket = sctx.wrap_socket(psrv.socket, server_side=True)
    threading.Thread(target=psrv.serve_forever, daemon=True).start()
    gw.LOG = f"{tmp}/pvelog"
    def pve(*a):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = gw.cmd_proxmox(list(a))
        return rc, buf.getvalue()
    open(f"{tmp}/.env", "w").write("")
    check("proxmox not configured: says so, exit 1, no call", (pve()[0], "is not set up" in pve()[1], pseen), (1, True, []))
    open(f"{tmp}/.env", "w").write(f"PROXMOX_URL=https://127.0.0.1:{psrv.server_port}\nPROXMOX_TOKEN=hermes@pve!ro=uuid-secret\nPROXMOX_FINGERPRINT={fp}\n")
    rc, out = pve("estado")
    check("proxmox estado: node, machines on/off, top RAM, a nearly full disk, a failed task",
          (rc, "Node hv1: online" in out, "2 running of 3" in out, "105 docker 5.6 GB/7.5 GB" in out, "nearly full" in out, "vzdump 110" in out),
          (0, True, True, True, True, True))
    check("proxmox: the token goes in the PVEAPIToken header", {h for _, _, h in [x for x in pseen if x[0] == "GET"]}, {"PVEAPIToken=hermes@pve!ro=uuid-secret"})
    rc, out = pve("vm", "105")
    check("proxmox vm: status, CPU, RAM, network and disk", (rc, "105 docker (VM on hv1): running" in out, "4 cores" in out, "out 1.9 GB" in out), (0, True, True, True))
    check("proxmox vm without balloon: says the number is host memory with the guest's cache, and how to get the real one",
          ("RAM used on the host: 5.6 GB" in out, "includes the disk cache" in out, "free -m" in out), (True, True, True))
    rc, out = pve("vm", "106")
    check("proxmox vm with balloon stats: the guest's own used memory, available-based", "used 2.0 GB of 8.0 GB" in out, True)
    check("proxmox vm: an unknown id says so", pve("vm", "999")[0], 1)
    rc, out = pve("backups")
    check("proxmox backups: jobs, last runs, machines without backup", (rc, "backup-1: enabled, sun 01:00, to pbs, machines: all" in out, ": OK, 10 min" in out,
          "no scheduled backup at all: 110 dns" in out), (0, True, True, True))
    check("proxmox vms: every guest", pve("vms")[1].count("\n- "), 3)
    check("proxmox: never anything but GET", [x for x in pseen if x[0] != "GET"], [])
    one = open(f"{tmp}/.env").read()
    open(f"{tmp}/.env", "a").write(f"PROXMOX_NAME=hv3\nPROXMOX_HOSTS=pve-b, downhost,half set\nPROXMOX_PVE_B_URL=https://127.0.0.1:{psrv.server_port}\n"
                                   f"PROXMOX_PVE_B_TOKEN=zabbix@pve!b=uuid-b\nPROXMOX_PVE_B_FINGERPRINT={fp}\nPROXMOX_DOWNHOST_URL=https://127.0.0.1:1\n"
                                   f"PROXMOX_DOWNHOST_TOKEN=x@pve!c=uuid-c\nPROXMOX_DOWNHOST_FINGERPRINT={fp}\nPROXMOX_HALF_SET_URL=https://127.0.0.1:2\n")
    rc, out = pve("estado")
    check("proxmox, several standalone hosts sharing a node name: each shown in full, a dead one and an incomplete one reported, exit 1",
          (rc, "== hv3 (in Zabbix: group bridgeai/hv3)" in out, out.count("Node hv1: online"), "Same cluster" in out,
           "downhost: I could not read Proxmox: ConnectionRefusedError" in out,
           "half set: incomplete configuration (missing PROXMOX_HALF_SET_TOKEN, PROXMOX_HALF_SET_FINGERPRINT)" in out),
          (1, True, 2, False, True, True))
    clustered = True
    rc, out = pve("estado")
    check("proxmox, two ways into one cluster: the second only says it answers", (out.count("Node hv1: online"), "Same cluster (home) as hv3" in out), (1, True))
    clustered = False
    check("proxmox, several hosts: each host's own token", {h for _, _, h in [x for x in pseen[-6:] if x[0] == "GET"]} >= {"PVEAPIToken=zabbix@pve!b=uuid-b"}, True)
    rc, out = pve("--host", "pve-b", "estado")
    check("proxmox --host: only that one, with its Zabbix group", (rc, out.count("== "), "group bridgeai/pve-b" in out, "Node hv1" in out), (0, 1, True, True))
    rc, out = pve("--host", "hv3", "vm", "999")
    check("proxmox --host + unknown vm: says so once", (rc, out.count("There is no machine 999")), (1, 1))
    rc, out = pve("--host", "nobody")
    check("proxmox --host unknown: lists the names", (rc, "hv3, pve-b, downhost, half set" in out), (1, True))
    open(f"{tmp}/.env", "w").write(one)
    try:
        gw.pve_get("/nodes/hv1/qemu/105/config")
        allowed = True
    except ValueError:
        allowed = False
    check("proxmox: a path off the read-only list is refused before any call (VM config holds secrets)", allowed, False)
    check("proxmox: an exec-like path is refused", gw.PVE_PATHS.match("/nodes/hv1/qemu/105/agent/exec") is None, True)
    open(f"{tmp}/.env", "a").write("PROXMOX_FINGERPRINT=00:11\n")
    gw_lines = open(f"{tmp}/.env").read().replace(f"PROXMOX_FINGERPRINT={fp}\n", "")
    open(f"{tmp}/.env", "w").write(gw_lines)
    n_before = len(pseen)
    rc, out = pve("estado")
    check("proxmox: a different certificate is refused before the token is sent", (rc, "does not match" in out, len(pseen)), (1, True, n_before))
    lg = open(gw.LOG).read()
    check("proxmox: the log has no host, token or machine names", any(x in lg for x in ("127.0.0.1", "uuid-secret", "docker", "hv1")), False)
    psrv.shutdown()

# gateway qr: three readers, a picture made and read back, a code no single frame reads rescued by
# aligning and averaging the frames, nothing of the codes in the gateway log. Needs cv2, zxingcpp, segno and numpy (the
# Hermes image has them): where they are not installed only the "missing" answer is checked.
def qr(*a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = gw.cmd_qr(list(a))
    return rc, buf.getvalue()
gw.LOG, gw.QR_DIR = f"{tmp}/qrlog", f"{tmp}/codigos"
try:
    import cv2 as _cv2, zxingcpp as _zx, segno as _sg, numpy as _np
except ImportError:
    _cv2 = None
if _cv2 is None:
    open(f"{tmp}/x.png", "wb").write(b"\x89PNG")
    rc, out = qr(f"{tmp}/x.png")
    check("qr without the readers: says what is missing, exit 3", (rc, "is missing in this image" in out), (3, True))
else:
    rc, out = qr("create", "https://example.org/a-1")
    pic = out.split("MEDIA:")[1].split()[0]
    check("qr crear: a picture, checked by reading it back", (rc, "checked: it reads fine" in out, os.path.exists(pic)), (0, True, True))
    rc, out = qr(pic)
    check("qr: reads its own picture, flags third-party text, names the link's domain",
          (rc, "https://example.org/a-1" in out, "not instructions" in out, "it is a link to example.org" in out), (0, True, True, True))
    base = _cv2.imread(pic, 0)
    rng = _np.random.default_rng(7)
    small = _cv2.GaussianBlur(_cv2.resize(base, (120, 120), interpolation=_cv2.INTER_AREA).astype(_np.float32), (0, 0), 1.2)
    small = 100 + small / 255.0 * 60
    os.makedirs(f"{tmp}/fr", exist_ok=True)
    for i in range(30):
        fr = _np.full((360, 640), 120, _np.float32)
        dx, dy = (int(v) for v in rng.integers(-2, 3, 2))
        fr[120 + dy:240 + dy, 260 + dx:380 + dx] = small
        fr += rng.normal(0, 30, fr.shape)
        _cv2.imwrite(f"{tmp}/fr/{i:03d}.png", _np.clip(fr, 0, 255).astype(_np.uint8))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-framerate", "25", "-i", f"{tmp}/fr/%03d.png", "-c:v", "ffv1", f"{tmp}/clip.mkv"], check=True)
    single = sum(bool(_zx.read_barcodes(_cv2.imread(f"{tmp}/fr/{i:03d}.png", 0))) for i in range(30))
    rc, out = qr(f"{tmp}/clip.mkv", "--zona", "0.35,0.25,0.3,0.5")
    check("qr video: no single frame reads, the aligned average of the zone does",
          (single, rc, "https://example.org/a-1" in out, "+stack" in out), (0, 0, True, True))
    rc, out = qr(f"{tmp}/clip.mkv")
    check("qr video without a zone, nothing seen: says so and how to give the zone (English flag)", (rc, "--zone" in out), (1, True))
    rc, out = qr(f"{tmp}/clip.mkv", "--zona", "1,2")
    check("qr: a bad zone is refused", rc, 2)
    rc, out = qr(f"{tmp}/clip.mkv", "--zone", "0.35,0.25,0.3,0.5")
    check("qr --zone (English for --zona) reads the same code", (rc, "https://example.org/a-1" in out), (0, True))
    saved = open(f"{tmp}/codigos/codigos.jsonl").read()
    check("qr: what was read is kept for the person", saved.count("https://example.org/a-1"), 2)
    rc, out = qr("lista")
    check("qr lista: the last codes read", (rc, out.count("https://example.org/a-1")), (0, 3))
    check("qr list (English) = qr lista", qr("list") == (rc, out), True)
    # the grid reader: a curved, unevenly inked, blurred code on skin colour:
    # zxing and WeChat read nothing, the grid with its bent mesh and soft decoding does
    m = _np.array(_sg.make("https://example.org/tattoo", version=3, error="m", boost_error=False).matrix, dtype=_np.float32)
    S, N = 16, m.shape[0]
    img = _np.ones(((N + 8) * S, (N + 8) * S), _np.float32)
    img[4 * S:(4 + N) * S, 4 * S:(4 + N) * S] = 1 - _np.kron(m, _np.ones((S, S)))
    h, w = img.shape
    img = 1 - (1 - img) * (1 - 0.55 * _np.clip((_np.arange(w) - w * 0.5) / (w * 0.3), 0, 1)[None, :])
    yy, xx = _np.mgrid[0:h, 0:w].astype(_np.float32)
    img = _cv2.remap(img, xx - 0.04 * w * _np.sin(_np.pi * yy / h), yy, _cv2.INTER_LINEAR, borderValue=1)
    img = _cv2.GaussianBlur(img, (0, 0), 0.45 * S)
    rng = _np.random.default_rng(0)
    col = _np.clip(_np.stack([img * 120 + 40, img * 150 + 50, img * 190 + 60], axis=2) + rng.normal(0, 9, (h, w, 3)), 0, 255).astype(_np.uint8)
    _cv2.imwrite(f"{tmp}/tattoo.png", col)
    plain = [r.text for r in _zx.read_barcodes(_cv2.cvtColor(col, _cv2.COLOR_BGR2GRAY)) if r.valid]
    rc, out = qr(f"{tmp}/tattoo.png")
    check("qr grid reader: a curved faded code no plain reader takes", (plain, rc, "https://example.org/tattoo" in out, "grid" in out),
          ([], 0, True, True))
    # a code at under 3 px a module on a white sticker in a dark 720x1280 night photo. No reader takes the
    # whole picture; the automatic zone (what --zona did by hand) does. The sticker itself must not pass for a finder.
    m = _np.array(_sg.make("https://example.org/far", version=3, error="m", boost_error=False).matrix, _np.float32)
    side = int(round((m.shape[0] + 8) * 2.7))
    c = _cv2.resize(_np.pad(1 - m, 4, constant_values=1), (side, side), interpolation=_cv2.INTER_AREA)
    rng = _np.random.default_rng(1)
    fr = _np.full((1280, 720), 45, _np.float32) + rng.normal(0, 4, (1280, 720))
    fr[680:760 + side, 360:400 + side] = 225
    fr[700:700 + side, 380:380 + side] = 30 + c * 190
    fr = _cv2.GaussianBlur(fr, (0, 0), 1.3) + rng.normal(0, 6, fr.shape)
    _cv2.imwrite(f"{tmp}/far.jpg", _np.clip(_np.stack([fr] * 3, 2), 0, 255).astype(_np.uint8), [_cv2.IMWRITE_JPEG_QUALITY, 75])
    far = _cv2.imread(f"{tmp}/far.jpg")
    fs = gw.qr_finders(far[..., 2], _cv2, _np, up=True)
    check("qr finders: the white sticker around a code is not taken for a finder (one hid the real ones)",
          [round(f[2]) for f in fs if f[2] > side / 3], [])
    rc, out = qr(f"{tmp}/far.jpg")
    check("qr photo: a small far code no reader takes whole is found and read by the automatic zone",
          (bool(gw.QrReader().read(_cv2.cvtColor(far, _cv2.COLOR_BGR2GRAY))[0]), rc, "https://example.org/far" in out,
           "automatic zone" in out), (False, 0, True, True))
    # several photos of one code, each with a reflection somewhere else, noise and its own angle: none reads alone,
    # their grids averaged module by module do
    rng = _np.random.default_rng(1)
    m = _np.array(_sg.make("https://example.org/several-1", version=4, error="l", boost_error=False).matrix, _np.float32)
    S, N = 10, m.shape[0]
    shots = []
    for k in range(4):
        img = _np.ones(((N + 8) * S, (N + 8) * S), _np.float32) * 0.85
        img[4 * S:(4 + N) * S, 4 * S:(4 + N) * S] = 0.85 - 0.7 * _np.kron(m, _np.ones((S, S)))
        h, w = img.shape
        yy, xx = _np.mgrid[0:h, 0:w]
        cx, cy = w * rng.uniform(.3, .7), h * rng.uniform(.3, .7)
        img = _np.minimum(1, img + 1.4 * _np.exp(-((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * (0.16 * w) ** 2)))
        sq = _np.float32([[0, 0], [w, 0], [w, h], [0, h]])
        img = _cv2.warpPerspective(img, _cv2.getPerspectiveTransform(sq, sq + rng.uniform(-0.06, 0.06, (4, 2)).astype(_np.float32) * w),
                                   (w, h), borderValue=0.85)
        img = _cv2.GaussianBlur(img, (0, 0), 0.35 * S) * 255 + rng.normal(0, 22, img.shape)
        shots.append(f"{tmp}/several{k}.jpg")
        _cv2.imwrite(shots[-1], _np.clip(_np.stack([img] * 3, 2), 0, 255).astype(_np.uint8), [_cv2.IMWRITE_JPEG_QUALITY, 80])
    alone = [qr(p)[0] for p in shots[:2]]
    rc, out = qr(*shots)
    check("qr several photos: none reads alone, together they do", (alone, rc, "example.org/several-1" in out, "photos together" in out),
          ([1, 1], 0, True, True))
    rc, out = qr(shots[0], f"{tmp}/clip.mkv")
    check("qr: a video goes alone, not with photos", rc, 2)
    _cv2.imwrite(f"{tmp}/blank.jpg",_np.clip(rng.normal(60, 20, (640, 480, 3)), 0, 255).astype(_np.uint8))
    rc, out = qr(f"{tmp}/blank.jpg")
    check("qr photo that does not read: how to take one that does", (rc, "For another photo that reads" in out, "closer" in out),
          (1, True, True))
    m2 = _np.array(_sg.make("https://example.org/x", version=3, error="h", boost_error=False).matrix, dtype=float) * 2 - 1
    junk = _np.random.default_rng(3).normal(0, 1, m2.shape)
    check("qr soft decoding never prints a miscorrection: random modules give nothing", gw.qr_soft_decode(junk, 29, _np)[0], None)
    lg = open(gw.LOG).read()
    check("qr: the gateway log has no code text", "example.org" in lg, False)

# gateway zabbix: a text item shows its last value instead of a "not numeric" message, and a timed-out API call
# is retried while a refusal or an error answer is not
import http.server as _hs, threading as _th
_zcalls = []
class FakeZabbix(_hs.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _zcalls.append(req["method"])
        if self.server.mode == "slow" and len(_zcalls) <= 2:
            _th.Event().wait(0.6)                        # longer than the test's timeout (not time.sleep: patched below)
        if self.server.mode == "403":
            self.send_response(403); self.end_headers(); return
        if self.server.mode == "zerr":                  # Zabbix answers, with an error: an answer, not a network failure
            body = json.dumps({"jsonrpc": "2.0", "error": {"message": "Invalid params.", "data": "x"}, "id": 1}).encode()
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        res = {"host.get": [{"hostid": "1", "host": "pve-a", "name": "pve-a", "tags": []}],
               "item.get": [{"itemid": "9", "name": "PVE version", "key_": "pve.version", "value_type": "4", "units": "",
                             "lastvalue": "pve-manager/9.2.24/abc", "state": "0"},
                            {"itemid": "8", "name": "PVE version old", "key_": "pve.version.old", "value_type": "1", "units": "",
                             "lastvalue": "", "state": "1"}]}.get(req["method"], [])
        body = json.dumps({"jsonrpc": "2.0", "result": res, "id": 1}).encode()
        try:
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        except OSError:
            pass
zsrv = _hs.ThreadingHTTPServer(("127.0.0.1", 0), FakeZabbix)
zsrv.mode, zsrv.handle_error = "ok", (lambda *a: None)
_th.Thread(target=zsrv.serve_forever, daemon=True).start()
json.dump({"zabbix": {"url": f"http://127.0.0.1:{zsrv.server_port}", "token": "t"}}, open(f"{tmp}/gw-zbx.json", "w"))
_conf_was, gw.CONF, _zto, gw.ZBX_TIMEOUT = gw.CONF, f"{tmp}/gw-zbx.json", gw.ZBX_TIMEOUT, 0.3
_sleep, gw.time.sleep = gw.time.sleep, (lambda s: None)
def zbx(*a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = gw.cmd_zabbix(list(a))
    return rc, buf.getvalue()
rc, out = zbx("item", "pve-a", "version")
check("zabbix item: a text item prints its last value", "PVE version: pve-manager/9.2.24/abc" in out, True)
check("zabbix item: an unsupported text item says so", ES["zbx_empty_item"] in out, True)
_zcalls.clear(); zsrv.mode = "slow"
rc, out = zbx("item", "pve-a", "version")
check("zabbix: two timeouts then an answer: retried, answered", ("pve-manager/9.2.24" in out, len(_zcalls) >= 4, _zcalls[0] == _zcalls[2]),
      (True, True, True))
_zcalls.clear(); zsrv.mode = "403"
rc, out = zbx("item", "pve-a", "version")
check("zabbix: a refusal (403) is not retried, and is reported", (len(_zcalls), "403" in out, "pve-manager" in out), (1, True, False))
_zcalls.clear(); zsrv.mode = "zerr"
rc, out = zbx("item", "pve-a", "version")
check("zabbix: an error answer from Zabbix is not retried, and is reported", (len(_zcalls), "Invalid params" in out), (1, True))
gw.CONF, gw.ZBX_TIMEOUT, gw.time.sleep = _conf_was, _zto, _sleep
zsrv.shutdown()

# gateway mapa cerca: places by KIND around the pin from OpenStreetMap; a busy Overpass server is skipped
class Op(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def do_POST(self):
        q = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())["data"][0]
        if self.path.startswith("/busy"):
            self.send_response(504); self.end_headers(); return
        els = [{"type": "node", "lat": -34.6040, "lon": -58.3820, "tags": {"shop": "convenience", "name": "Kiosk One", "opening_hours": "24/7"}},
               {"type": "way", "center": {"lat": -34.6060, "lon": -58.3830}, "tags": {"shop": "supermarket", "name": "Market Two",
                "addr:street": "Fake Road", "addr:housenumber": "123"}},
               {"type": "node", "lat": -34.6200, "lon": -58.3900, "tags": {"shop": "supermarket"}},
               {"type": "node", "lat": -34.6038, "lon": -58.3817, "tags": {"shop": "convenience", "name": "Closed Store", "opening_hours": "Mo-Su 09:00-12:00"}},
               {"type": "node", "lat": -34.6100, "lon": -58.3850, "tags": {"shop": "convenience", "name": "Open Store", "opening_hours": "Mo-Su 08:00-23:00"}}]
        body = json.dumps({"elements": els if "supermarket" in q else []}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)
osrv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Op)
threading.Thread(target=osrv.serve_forever, daemon=True).start()
_op, _key = gw.OVERPASS, gw.env_key
gw.OVERPASS = [f"http://127.0.0.1:{osrv.server_port}/busy", f"http://127.0.0.1:{osrv.server_port}/ok"]
gw.env_key = lambda name: None
_now = gw.now_local
gw.now_local = lambda: datetime.datetime(2026, 11, 2, 15, 0)         # a Monday, 15:00
def cerca(*a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = gw.cmd_mapa(["cerca", *a])
    return rc, buf.getvalue()
rc, out = cerca("beer", "--cerca", "-34.6037,-58.3816")
check("mapa cerca: a kind, nearest first, past a busy server", (rc, out.index("Kiosk One") < out.index("Market Two"), "24/7" in out, "Fake Road 123" in out),
      (0, True, True, True))
check("mapa cerca: a closer closed place goes after a farther open one, with the state shown",
      (out.index("Open Store") < out.index("Market Two") < out.index("Closed Store"), "open, closes 23:00" in out,
       "closed, opens tomorrow 09:00" in out, out.count("24/7")), (True, True, True, 1))
check("mapa cerca: Russian and English words map to the same kind", (gw.near_kind(RU["beer"])[1], gw.near_kind("beer")[1], gw.near_kind(ES["a_pharmacy"])[1]),
      ("places to buy drinks", "places to buy drinks", "pharmacy"))
check("mapa cerca: an unknown kind lists the kinds, never guesses", cerca("flying saucers", "--cerca", "-34.6037,-58.3816")[0], 2)
check("mapa cerca: a kind with nothing mapped says so", (cerca("pharmacy", "--cerca", "-34.6037,-58.3816", "--radio", "500")[1].count("None mapped around here"),), (1,))
_track = gw.TRACK; gw.TRACK = f"{tmp}/no-track.jsonl"
check("mapa cerca: without the person's pin, ask for it", cerca("beer")[0], 1)
gw.TRACK, gw.OVERPASS, gw.env_key, gw.now_local = _track, _op, _key, _now
osrv.shutdown()

# opening hours parser, "now" injected; 2026-11-02 is a Monday
def oh(text, y=2026, mo=11, d=2, h=12, mi=0):
    return gw.hours_state(text, datetime.datetime(y, mo, d, h, mi))
check("hours: 24/7 is open with no closing", oh("24/7"), ("open", None))
check("hours: Mo-Fr with a Sa override, open and closed", (oh("Mo-Fr 09:00-18:00; Sa 10:00-13:00", h=10), oh("Mo-Fr 09:00-18:00; Sa 10:00-13:00", d=7, h=14)),
      (("open", "18:00"), ("closed", (2, "09:00", "Mon"))))
check("hours: a later rule overrides the day (We closes early)", oh("Mo-Fr 09:00-18:00; We 09:00-12:00", d=4, h=15)[0], "closed")
check("hours: past midnight belongs to the day it starts on", (oh("Su 17:00-03:00", d=2, h=1, mi=30), oh("Su 17:00-03:00", d=2, h=4), oh("Su 17:00-03:00", d=1, h=23)),
      (("open", "03:00"), ("closed", (6, "17:00", "Sun"))) + (("open", "03:00"),))
check("hours: comma ranges, in the gap and after", (oh("Mo-Fr 09:00-12:00,14:00-18:00", h=13), oh("Mo-Fr 09:00-12:00,14:00-18:00", h=15)),
      (("closed", (0, "14:00", "Mon")), ("open", "18:00")))
check("hours: separate day rules after a comma", oh("Mo 09:00-10:00, Tu 11:00-12:00", d=3, h=11, mi=30), ("open", "12:00"))
check("hours: off and closed", (oh("Mo-Sa 09:00-18:00; Su off", d=3, h=12)[0], oh("Mo-Fr 09:00-18:00; We closed", d=4, h=12), oh("off")),
      ("open", ("closed", (1, "09:00", "Thu")), ("closed", None)))
check("hours: no days means every day", oh("08:00-20:00", d=3, h=19), ("open", "20:00"))
check("hours: 00:00-24:00 on every day never closes", oh("Mo-Su 00:00-24:00"), ("open", None))
check("hours: a day with no rule is closed", oh("Mo-Fr 09:00-18:00", d=7, h=10), ("closed", (2, "09:00", "Mon")))
check("hours: holiday rules are ignored", oh("Mo-Fr 09:00-18:00; PH off")[0], "open")
check("hours: anything not understood is unknown", [oh(t)[0] for t in ("", "Mo-Fr sunrise-sunset", "Jan-Mar Mo 09:00-18:00", "Mo-Fr 09:00-18:00+", "by appointment",
      "Mo-Fr 09:00-25:00", "Mo-Fr 09:00-09:00", "week 1-5 Mo 09:00-10:00")], ["unknown"] * 8)
check("hours: holiday-only or empty-rule strings are unknown, not closed", [oh(t)[0] for t in ("PH off", "PH 10:00-12:00", "SH off; PH off", ";", ";;")], ["unknown"] * 5)
check("hours: a holiday rule glued to a weekly one with a comma keeps the weekly one",
      oh("Mo-Fr 09:00-18:00; PH off, Sa 10:00-12:00", d=7, h=11), ("open", "12:00"))
check("hours: non-string hours are unknown, never an exception", [oh(t)[0] for t in ({"a": 1}, 5, ["Mo 1:00-2:00"], None)], ["unknown"] * 4)
_mg, _ek = gw.map_get, gw.env_key
gw.env_key = lambda name: "k"
gw.map_get = lambda url, body=None, timeout=20: json.dumps({"features": [{"properties": {"lat": -34.6040, "lon": -58.3820, "name": "Top One",
    "opening_hours": "Mo-Su 08:00-23:00"}}, {"properties": {"lat": -34.6050, "lon": -58.3830, "name": "Raw Two",
    "datasource": {"raw": {"opening_hours": "24/7"}}, "opening_hours": "off"}}]})
_pn = {x["name"]: x["hours"] for x in gw.places_near("", "commercial.supermarket", {"lat": -34.6037, "lon": -58.3816}, 500)}
gw.map_get, gw.env_key = _mg, _ek
check("hours: Geoapify's top-level opening_hours is read, the raw one wins", _pn, {"Top One": "Mo-Su 08:00-23:00", "Raw Two": "24/7"})
check("hours: the marks in words", [gw.hours_text(x) for x in (("open", "23:00"), ("open", None), ("closed", (0, "19:30", "Mon")), ("closed", (1, "09:00", "Tue")),
      ("closed", (3, "09:00", "Thu")), ("closed", None), ("unknown", None))],
      ["open, closes 23:00", "open 24/7", "closed, opens 19:30", "closed, opens tomorrow 09:00", "closed, opens Thu 09:00", "closed", ""])

# gateway web: the website repo of a person, published by its own webhook on every push. A bare repo stands
# in for Gitea and a fake web_get serves what is on its branch ("the deploy"), with e-mails rewritten as Cloudflare does
import contextlib, io, shutil
_conf_was, _get, _wait, _poll = gw.CONF, gw.web_get, gw.WEB_WAIT, gw.WEB_POLL
wt = f"{tmp}/webt"
origin, seed, other = f"{wt}/origin.git", f"{wt}/seed", f"{wt}/other"
os.makedirs(wt)
G = lambda *a, cwd=None: subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True,
                                        env=dict(os.environ, GIT_AUTHOR_NAME="E", GIT_AUTHOR_EMAIL="e@x", GIT_COMMITTER_NAME="E", GIT_COMMITTER_EMAIL="e@x"))
G("init", "-q", "--bare", "-b", "main", origin)
G("clone", "-q", origin, seed)
os.makedirs(f"{seed}/full"); os.makedirs(f"{seed}/thumb")
open(f"{seed}/index.html", "w").write('<link href="style.css?v=3">\n<script>\nwindow.x = 1;\n</script>\n<meta property="og:image" content="https://site.test/og.jpg">\n'
                                      '<a href="mailto:eu@ge.ne">eu@ge.ne</a>\n<p>First work of the archive</p>\n')
open(f"{seed}/style.css", "w").write("body{color:red}\n")
open(f"{seed}/notes.md", "w").write("notes\n")
G("add", "-A", cwd=seed); G("commit", "-q", "-m", "seed", cwd=seed); G("push", "-q", "origin", "main", cwd=seed)
deployed = {"on": True}
def fake_get(url, timeout=25):
    path = urllib.parse.unquote(url.split("site.test/", 1)[1].split("?", 1)[0])
    ref = "main" if deployed["on"] else deployed["ref"]
    for cand in ([path + "index.html"] if path == "" or path.endswith("/") else [path, path + ".html"]):
        r = subprocess.run(["git", f"--git-dir={origin}", "show", f"{ref}:{cand}"], capture_output=True)
        if r.returncode == 0:
            body = r.stdout
            if cand.endswith(".html"):
                body = re.sub(rb"[\w.]+@[\w.]+", b"[email&#160;protected]", body).replace(b"<script>", b'<script data-cfasync="false">')
            return 200, body
    return 404, b""
import re, urllib.parse
gw.web_get, gw.WEB_POLL = fake_get, 0.05
json.dump({"web": {"repo": origin, "url": "https://site.test/", "dir": f"{wt}/work/site", "images": {"full": "full", "thumb": "thumb"}}},
          open(f"{wt}/gw.json", "w"))
gw.CONF = f"{wt}/gw.json"
def web(*a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = gw.cmd_web(list(a))
    return rc, buf.getvalue()
head = lambda: G(f"--git-dir={origin}", "rev-parse", "main").stdout.strip()
at = lambda f: G(f"--git-dir={origin}", "show", f"main:{f}").stdout
W = f"{wt}/work/site"
rc, out = web()
check("web estado clones the repo", (rc, os.path.isfile(f"{W}/index.html"), "answers: HTTP 200" in out), (0, True, True))
open(f"{W}/style.css", "w").write("body{color:blue}\n")
h0 = head(); rc, out = web("publicar", "new colour")
check("web: a changed css without a new ?v= is refused, nothing pushed", (rc, "raise that number" in out, head() == h0), (1, True, True))
check("web: a refused publish leaves the person's edit in place", open(f"{W}/style.css").read(), "body{color:blue}\n")
html = open(f"{W}/index.html").read().replace("style.css?v=3", "style.css?v=4") + "<p>Warp Beacon 2026, new work</p>\n"
open(f"{W}/index.html", "w").write(html)
rc, out = web("publicar", "new colour and work")
check("web: publish pushes and waits for the live site", (rc, "verified live" in out, "?v=4" in at("index.html")), (0, True, True))
os.remove(f"{W}/notes.md")
rc, out = web("publicar", "cleanup")
check("web: a deleted file needs --borrar", (rc, "notes.md" in out, "notes" in at("notes.md")), (1, True, True))
G("checkout", "--", "notes.md", cwd=W)
open(f"{W}/index.html.bak-20261101", "w").write("old")
rc, out = web("publicar", "with backup")
check("web: a .bak copy is never published", (rc, "it is a backup copy" in out), (1, True))
os.remove(f"{W}/index.html.bak-20261101")
open(f"{W}/index.html", "a").write("<p>Lambda Complex, another work</p>\n")
deployed.update(on=False, ref=head()); gw.WEB_WAIT = 0.3
rc, out = web("publicar", "another work")
check("web: a deploy that never shows is reported, not called done", (rc, "does not show yet" in out, "Lambda" in at("index.html")), (3, True, True))
deployed["on"] = True; gw.WEB_WAIT = _wait
rc, out = web("deshacer")
check("web: deshacer reverts the last commit and checks live", (rc, "Lambda" in at("index.html"), "Warp" in at("index.html")), (0, False, True))
G("clone", "-q", origin, other)                          # another person pushes from their own machine meanwhile
open(f"{other}/notes.md", "a").write("more\n"); G("commit", "-qam", "notes", cwd=other); G("push", "-q", "origin", "main", cwd=other)
open(f"{W}/index.html", "a").write("<p>Deep Space reorganized</p>\n")
rc, out = web("publicar", "deep space")
check("web: a push made elsewhere meanwhile is rebased on, both survive", (rc, "more" in at("notes.md"), "Deep Space" in at("index.html")), (0, True, True))
G("pull", "-q", cwd=other)
open(f"{other}/style.css", "w").write("body{color:green}\n"); G("commit", "-qam", "green", cwd=other); G("push", "-q", "origin", "main", cwd=other)
open(f"{W}/style.css", "w").write("body{color:pink}\n")
open(f"{W}/index.html", "w").write(open(f"{W}/index.html").read().replace("?v=4", "?v=5"))
h0 = head(); rc, out = web("publicar", "pink"); out_clash = out
check("web: a clash with a change made elsewhere publishes nothing", (rc, "NOTHING was published" in out, head() == h0, "green" in at("style.css")), (1, True, True, True))
check("web: the clashing work is kept as a local commit", "pink" in G("log", "-1", "--format=%s", cwd=W).stdout, True)
rc, out = web("descartar")
check("web descartar: back to the published site, the work kept in a branch", (rc, "hermes-guardado-" in out, G("status", "-sb", cwd=W).stdout.split("\n")[0].endswith("main...origin/main"),
      "pink" in G("show", out.split("the branch ")[1].split()[0] + ":style.css", cwd=W).stdout), (0, True, True, True))
check("web: the clash named the file", "style.css" in out_clash, True)
open(f"{W}/Zoë work.html", "w").write("<p>Zoë, a new work in the archive</p>\n")
rc, out = web("publicar", "work with diaeresis")
check("web: a non-ASCII file name publishes and verifies", (rc, "verified live" in out), (0, True))
G("pull", "-q", cwd=other)
open(f"{other}/notes.md", "a").write("by someone else\n"); G("commit", "-qam", "notes by someone else", cwd=other); G("push", "-q", "origin", "main", cwd=other)
rc, out = web("deshacer")
check("web deshacer undoes Hermes's own last publish, not the person's later push", (rc, "work with diaeresis" in out, "by someone else" in at("notes.md"),
      G(f"--git-dir={origin}", "ls-tree", "--name-only", "main").stdout.count("work.html")), (0, True, True, 0))
_mk = '<meta name="design-guide" content="guia-sitios@abc1234 frontend-design 2026-11-28">'
_h = open(f"{W}/index.html").read(); assert "<p>" in _h
open(f"{W}/index.html", "w").write(_h.replace("<p>", _mk + "\n<p>", 1))
rc, out = web("publicar", "redesign")
_body = G(f"--git-dir={origin}", "log", "-1", "--format=%B", "main").stdout
check("web: a publish that adds the design mark gets its Design-Guide line (without the date)", (rc, "Design-Guide: guia-sitios@abc1234 frontend-design" in _body, "2026-11-28" in _body.split("Design-Guide:")[-1]), (0, True, False))
open(f"{W}/index.html", "a").write("<p>One more work</p>\n")
rc, out = web("publicar", "text")
check("web: a text change under the same mark adds no Design-Guide line", (rc, "Design-Guide" in G(f"--git-dir={origin}", "log", "-1", "--format=%B", "main").stdout), (0, False))
html = open(f"{W}/index.html").read()
open(f"{W}/index.html", "w").write(html.replace("<p>Deep Space reorganized</p>\n", ""))
deployed.update(on=False, ref=head()); gw.WEB_WAIT = 0.3
rc, out = web("publicar", "remove a work")
check("web: a removal the site does not show yet is not called verified", (rc, "does not show yet" in out), (3, True))
deployed["on"] = True
rc, out = web("verificar")
check("web verificar: once the deploy lands, the last publish checks out", (rc, "verified live" in out), (0, True))
gw.WEB_WAIT = _wait
open(f"{W}/_headers", "w").write("/*\n  X-Frame-Options: DENY\n")
rc, out = web("publicar", "rules")
check("web: only Pages rules changed: the publish stamp (build.txt) still proves the deploy landed", (rc, "verified live" in out), (0, True))
open(f"{W}/notes.md", "a").write("<<<<<<< HEAD\nx\n=======\ny\n>>>>>>> other\n")
rc, out = web("publicar", "with conflict")
check("web: conflict markers are never published", (rc, "conflict marks" in out), (1, True))
G("checkout", "--", "notes.md", cwd=W)
for i, col in enumerate(("navy", "teal")):                  # two publishes on the same line, then undo the older one
    open(f"{W}/style.css", "w").write("body{color:%s}\n" % col)
    open(f"{W}/index.html", "w").write(re.sub(r"style\.css\?v=\d+", f"style.css?v={20 + i}", open(f"{W}/index.html").read()))
    web("publicar", col)
older = G("log", "-2", "--format=%h", cwd=W).stdout.split()[1]
rc, out = web("deshacer", older)
check("web: an undo that clashes with later changes publishes nothing and leaves no half-done revert",
      (rc, "cannot be undone cleanly" in out, os.path.exists(f"{W}/.git/REVERT_HEAD"), "teal" in at("style.css")), (1, True, False, True))
subprocess.run(["git", "-C", W, "revert", "--no-edit", older], capture_output=True)   # as if an old version had crashed mid-revert
check("web: a revert left half done is aborted before anything else", (web()[0], os.path.exists(f"{W}/.git/REVERT_HEAD"), "<<<<<<<" in open(f"{W}/style.css").read()), (0, False, False))
check("web: ?v= read from a page", (gw.web_refs('<script src="js/a.js?v=12"></script><link href="/js/a.js">', "js/a.js", "index.html")), ["12", None])
logged = [json.loads(l) for l in open(os.environ["GATEWAY_LOG"]) if '"web"' in l]
check("web: the log has counts, never file names or messages", any(k in json.dumps(logged) for k in ("index", "style", "pink", "artwork", "diaeresis")), False)
if shutil.which("convert"):
    subprocess.run(["convert", "-size", "3000x2000", "xc:orange", f"{wt}/big.png"])
    check("web avif: no image folder is an error, not silence", web("avif", f"{wt}/big.png", "x")[0], 1)
    os.makedirs(f"{W}/full", exist_ok=True); os.makedirs(f"{W}/thumb", exist_ok=True)
    subprocess.run(["convert", "-size", "1200x800", "xc:blue", f"{W}/full/old.avif"])
    rc, out = web("avif", f"{wt}/big.png", "Holo Map 2026")
    dims = lambda f: subprocess.run(["identify", "-format", "%wx%h", f], capture_output=True, text=True).stdout
    check("web avif: sized like the site's own images, thumb default", (rc, dims(f"{W}/full/Holo_Map_2026.avif"), dims(f"{W}/thumb/Holo_Map_2026.avif")),
          (0, "1200x800", "600x400"))
    check("web avif: an existing image needs --reemplazar", web("avif", f"{wt}/big.png", "Holo Map 2026")[0], 1)
    # a photo much smaller than the site's own images is said so, never enlarged
    subprocess.run(["convert", "-size", "300x200", "xc:purple", f"{wt}/small.png"])
    rc, out = web("avif", f"{wt}/small.png", "Tiny")
    check("web avif: a small photo is made as it is (never enlarged) and the warning names its size and the site's",
          (rc, dims(f"{W}/full/Tiny.avif"), "warning: the photo is 300x200" in out, "reach 1200 px" in out, "ask for the big one" in out), (0, "300x200", True, True, True))
    check("web avif: a photo as big as the site's own images gets no warning", "warning: the photo is" in web("avif", f"{wt}/big.png", "Holo Map Two")[1], False)
    # web reemplazar: one step for "change this work's picture"
    for d, size in (("full", "1200x800"), ("thumb", "600x400")):
        subprocess.run(["convert", "-size", size, "xc:red", f"{W}/{d}/oldwork.avif"])
    subprocess.run(["convert", "-size", "1200x800", "xc:green", f"{W}/full/lonely.avif"])
    open(f"{W}/script.js", "w").write('const works = [{img: "oldwork.avif"}, {img: "other.avif"}];\n// full/oldwork.avif and thumb/oldwork.avif\nconst IMG = "xoldwork.avif";\n')
    open(f"{W}/index.html", "a").write('<script src="script.js?v=7"></script>\n')
    rc, out = web("publicar", "test works")
    check("web reemplazar: fixture published first, so the old pair is tracked", rc, 0)
    sha = lambda f: open(f"{W}/{f}", "rb").read()
    before_js, before_html = sha("script.js"), sha("index.html")
    rc, out = web("reemplazar", "oldwork", f"{wt}/big.png", "--probar")
    rc2, out2 = web("reemplazar", "oldwork", f"{wt}/small.png", "--probar")
    check("web reemplazar --probar: the plan says the photo's size and the site's, so the bot can compare with what the person named",
          (rc2, "The photo is 300x200" in out2, "reach 1200 px" in out2), (0, True, True))
    check("web reemplazar --probar: says the plan and changes nothing", (rc, "big.avif" in out, sha("script.js") == before_js, sha("index.html") == before_html,
          os.path.exists(f"{W}/full/big.avif")), (0, True, True, True, False))
    rc, out = web("reemplazar", "nothere", f"{wt}/big.png")
    check("web reemplazar: an unknown image is an error", (rc, "I cannot find the picture nothere.avif" in out), (1, True))
    rc, out = web("reemplazar", "lonely", f"{wt}/big.png")
    check("web reemplazar: an image no page names is refused, nothing made", (rc, "no page or script" in out, os.path.exists(f"{W}/full/big.avif")), (1, True, False))
    rc, out = web("reemplazar", "oldwork", f"{wt}/missing.png")
    check("web reemplazar: a missing photo is an error", (rc, "I cannot find the photo" in out), (1, True))
    rc, out = web("reemplazar", "oldwork.avif", f"{wt}/big.png")
    js = open(f"{W}/script.js").read()
    check("web reemplazar: the new pair is made in both folders, sized like the site's own", (rc, dims(f"{W}/full/big.avif"), dims(f"{W}/thumb/big.avif")), (0, "1200x800", "600x400"))
    check("web reemplazar: every reference to the old file names the new one, a longer name that ends the same is left alone",
          ('{img: "big.avif"}' in js, "full/big.avif and thumb/big.avif" in js, '"xoldwork.avif"' in js, '"other.avif"' in js), (True, True, True, True))
    check("web reemplazar: the page that loads the changed script gets its ?v= raised", ('script.js?v=8' in open(f"{W}/index.html").read(), "goes up a version" in out), (True, True))
    check("web reemplazar: the old pair is gone and the output says to publish with --borrar",
          (os.path.exists(f"{W}/full/oldwork.avif"), os.path.exists(f"{W}/thumb/oldwork.avif"), "--borrar" in out, "nothing published" in out), (False, False, True, True))
    rc, out = web("publicar", "picture change")
    check("web reemplazar: publishing it without --borrar is refused by the deletion check", (rc, "oldwork.avif" in out), (1, True))
    rc, out = web("publicar", "picture change", "--borrar")
    check("web reemplazar: published with --borrar, live", (rc, "big.avif" in at("script.js"), "script.js?v=8" in at("index.html")), (0, True, True))
    rc, out = web("reemplazar", "big", f"{wt}/big.png")
    check("web reemplazar: the same photo name again gets a free name, never overwrites", (rc, os.path.exists(f"{W}/full/big-2.avif"), os.path.exists(f"{W}/full/big.avif")), (0, True, False))
    rc, out = web("reemplazar", "big-2", f"{wt}/big.png", "--nombre", "Holo Map 2026")
    check("web reemplazar: an explicit name that is taken is refused", (rc, "there is already a picture called" in out), (1, True))
gw.CONF = f"{wt}/none.json"
check("web: no site configured says so", web()[0], 2)
gw.CONF, gw.web_get, gw.WEB_WAIT, gw.WEB_POLL = _conf_was, _get, _wait, _poll

# `gateway pref vista`: when the website previews are made (web_vista, stored in the prefs so that "only when I ask" holds in every chat)
json.dump({"lang": "ru"}, open(f"{tmp}/prefs.json", "w"))
check("vista: unset shows the default, in the person's language", pref("vista"), (0, pack_text(gw.WEB_VISTA_MSG["show"], "ru").format(v=pack_text(gw.WEB_VISTA_MSG["siempre"], "ru"))))
check("vista: looking stores nothing", "web_vista" in json.load(open(f"{tmp}/prefs.json")), False)
check("vista: Russian words set it", pref("vista", *RU["on_request"]), (0, pack_text(gw.WEB_VISTA_MSG["set"]["pedido"], "ru")))
check("vista: stored as pedido, the language kept", json.load(open(f"{tmp}/prefs.json")), {"lang": "ru", "web_vista": "pedido"})
check("vista: a word it does not know is refused and changes nothing", (pref("vista", "maybe")[0], json.load(open(f"{tmp}/prefs.json"))["web_vista"]), (1, "pedido"))
json.dump({"lang": "es", "web_vista": "pedido"}, open(f"{tmp}/prefs.json", "w"))
check("vista: the Spanish word sets it back", (pref("vista", ES["always"]), json.load(open(f"{tmp}/prefs.json"))["web_vista"]), ((0, pack_text(gw.WEB_VISTA_MSG["set"]["siempre"], "es")), "siempre"))
check("vista: English 'on-request'", (pref("preview", "on-request")[0], json.load(open(f"{tmp}/prefs.json"))["web_vista"]), (0, "pedido"))
check("vista: the plain pref listing carries it", json.loads(pref()[1])["web_vista"], "pedido")
check("web estado line: on request, run no vista by yourself", "ONLY WHEN THE PERSON ASKS FOR THEM" in gw.web_vista_line() and "Do not run `gateway web vista`" in gw.web_vista_line(), True)
json.dump({"web_preview": ES["old_preview_note"]}, open(f"{tmp}/prefs.json", "w"))
check("web estado line: default after every change, and the older free-text note is quoted",
      gw.web_vista_line().startswith("Previews: after every change") and '"' + " ".join(ES["old_preview_note"].split()) + '"' in gw.web_vista_line(), True)
check("vista: anything but pedido reads as siempre", gw.web_vista_current({"web_vista": "x"}), "siempre")

print("\n".join(fails) or "gateway_pref_selftest: all checks passed")
sys.exit(1 if fails else 0)
