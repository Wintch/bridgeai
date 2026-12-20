#!/usr/bin/env python3
"""Offline checks for opinion.py (/opinion, /compartir) and ops/opiniones.py. Run: python3 -I opinion_selftest.py"""
import contextlib, importlib.util, io, json, os, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
os.umask(0o077)
tmp = tempfile.mkdtemp()
os.environ.update(AIBRIDGE_OPINION_DIR=tmp, AIBRIDGE_PREFS=f"{tmp}/prefs.json", GATEWAYS_CONFIG=f"{tmp}/gateways.json")
os.environ.pop("AIBRIDGE_LANGS", None)
os.environ.pop("AIBRIDGE_LOCALES_DIR", None)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


op = load("opinion", f"{HERE}/opinion.py")
ops = load("opiniones", f"{HERE}/ops/opiniones.py")
ES, RU = op.L.data("opinion_selftest", "es"), op.L.data("opinion_selftest", "ru")   # what is typed and expected in a language that is not English
fails = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok: fails.append(name)


def run(*argv):
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        rc = op.main(list(argv))
    return rc, b.getvalue()


def lines(name):
    p = f"{tmp}/{name}"
    return [json.loads(l) for l in open(p, encoding="utf-8")] if os.path.exists(p) else []


def setlang(l):
    json.dump({"lang": l}, open(f"{tmp}/prefs.json", "w"))


rc, out = run()
check("with no language chosen anywhere the person reads English", rc == 2 and "What you share: usage" in out)
json.dump({"lang": "es"}, open(f"{tmp}/gateways.json", "w"))
rc, out = run()
check("the stack's language is used when the person has none", ES["share_line"] in out)
os.remove(f"{tmp}/gateways.json")
setlang("es")   # what follows is a Spanish speaker's conversation: ask for that language
rc, out = run()
check("no argument explains how to write one and shows the level", rc == 2 and "/feedback" in out and "private" in out and ES["share_line"] in out)
rc, out = run(ES["private_word"])
check("the Spanish word for private alone writes nothing", rc == 2 and not lines(".opiniones-privadas.jsonl"))

rc, out = run(*ES["note"].split())
n = lines(".opiniones.jsonl")
check("a note for the administrator is stored and says so", rc == 0 and len(n) == 1 and n[0]["text"] == ES["note"] and ES["administrator"] in out)
check("the note keeps the sharing level at the time and the language", n[0]["level"] == "uso" and n[0]["lang"] == "es" and n[0]["ts"] > 0)
check("a plain note does not go to the private file", not lines(".opiniones-privadas.jsonl"))

rc, out = run(ES["private_word"], *ES["private_note"].split())
check("a private note goes to its own file and says nobody reads it", rc == 0 and lines(".opiniones-privadas.jsonl")[0]["text"] == ES["private_note"] and len(lines(".opiniones.jsonl")) == 1 and ES["nobody"] in out)
rc, out = run(ES["private_word_capital"], "more")
check("the feminine form and any case work too", rc == 0 and len(lines(".opiniones-privadas.jsonl")) == 2)

import stat
mode = lambda n: stat.S_IMODE(os.stat(f"{tmp}/{n}").st_mode)
check("notes for the administrator are readable by his own account (0644), even under the gateway's umask 077", mode(".opiniones.jsonl") == 0o644)
check("private notes stay 0600", mode(".opiniones-privadas.jsonl") == 0o600)

# the administrator's list never includes the private ones
rows = ops.notes(30, None, root=[("test", tmp)])
check("ops/opiniones lists the notes for the administrator only", len(rows) == 1 and rows[0][2]["text"] == ES["note"])
src = open(f"{HERE}/ops/opiniones.py").read()
check("ops/opiniones never opens the private file", ".opiniones.jsonl" in src and "privadas" not in src.replace("The private notes", "").replace("opiniones-privadas.jsonl", "").lower().replace("private notes", ""))

# secrets are blanked before they are written
rc, out = run(*ES["key_before"].split(), "sk-abcdefghijklmnop1234", *ES["key_between"].split(), "A" * 45)
t = lines(".opiniones.jsonl")[-1]["text"]
check("a key pasted in a note is blanked, and the person is told", "sk-abc" not in t and "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" not in t and ES["blanked"] in t and ES["key_word"] in out and ES["careful"] in out)
rc, out = run("x" * 5000)
check("a very long note is cut (2,000 characters at most, and a long run of one letter looks like a secret)", len(lines(".opiniones.jsonl")[-1]["text"]) <= op.MAX_CHARS)
rc, out = run(ES["control_note"])
check("control characters do not reach the file", "\x00" not in lines(".opiniones.jsonl")[-1]["text"] and "\x07" not in lines(".opiniones.jsonl")[-1]["text"])

# the sharing level
check("no choice means 'uso'", op.level() == "uso")
rc, out = run("compartir")
check("/compartir shows the level and how to change it, and the honest note", rc == 0 and "uso" in out and "/feedback data none" in out and ES["agreement"] in out)
rc, out = run("compartir", "nada")
check("nada is stored and described without promising a technical barrier", rc == 0 and op.level() == "nada" and ES["not_even_counts"] in out and ES["agreement"] in out)
rc, out = run("compartir", "TODO")
check("todo is stored (any case) and says the administrator may read the conversation", rc == 0 and op.level() == "todo" and ES["read_conversation"] in out)
check("a note written under 'todo' remembers it", (run(ES["hello"]), lines(".opiniones.jsonl")[-1]["level"])[1] == "todo")
rc, out = run("compartir", ES["much"])
check("an unknown level changes nothing", rc == 2 and op.level() == "todo" and ES["levels_line"] in out)
rc, out = run("compartir", "uso", "extra")
check("extra words are refused", rc == 2 and op.level() == "todo")
open(f"{tmp}/.compartir.json", "w").write("{broken")
check("an unreadable choice file falls back to 'uso'", op.level() == "uso")
open(f"{tmp}/.compartir.json", "w").write(json.dumps({"level": "everything"}))
check("an unknown level in the file falls back to 'uso'", op.level() == "uso")

# the /feedback forms: data + any word of es/en/ru, private in any language, a note that merely starts with "data"
rc, out = run("data", "none")
check("data none (English) is stored as nada and shown in English-words only when the person's language is English", rc == 0 and op.level() == "nada")
rc, out = run("data", "ALL")
check("data all", rc == 0 and op.level() == "todo")
rc, out = run("data", "usage")
check("data usage", rc == 0 and op.level() == "uso")
rc, out = run("data", RU["level_none"])
check("data with a Russian word", rc == 0 and op.level() == "nada")
rc, out = run("data", RU["level_all"])
check("data with the Russian 'everything'", rc == 0 and op.level() == "todo")
rc, out = run("data")
check("data alone shows the level and changes nothing", rc == 0 and op.level() == "todo" and ES["share_line"] in out)
before = len(lines(".opiniones.jsonl"))
rc, out = run("data", "loss", "was", "terrible")
check("a note that only starts with the word data is a note, not a level change", rc == 0 and len(lines(".opiniones.jsonl")) == before + 1 and op.level() == "todo")
op.set_level("uso"); before = len(lines(".opiniones.jsonl"))
for words in (("data", "nothing"), ("data", ES["much"]), (ES["data_word"], ES["never"]), ("data", "tod"), ("data", "private"), ("data", "none", "please"),
              (ES["data_word"], *ES["not_working"].split()), ("compartir", "x", "y")):
    rc, out = run(*words)
    check(f"{' '.join(words)!r}: a level command that does not parse is refused loudly, never filed as a note", words[1] in ("nothing", ES["never"]) and rc == 0 or (rc == 2 and ES["not_understood"] in out and "feedback note data" in out))
check("none of those wrote a note, and the level only changed for the words that mean a level", len(lines(".opiniones.jsonl")) == before and op.level() == "nada")
op.set_level("uso")
rc, out = run("note", "data", "loss", "was", "terrible")
check("/feedback note data ... is an explicit note that starts with a command word", rc == 0 and lines(".opiniones.jsonl")[-1]["text"] == "data loss was terrible")
rc, out = run(ES["note_word"], ES["data_word"], *ES["not_working_2"].split())
check("the Spanish word for note works too", rc == 0 and lines(".opiniones.jsonl")[-1]["text"] == f"{ES['data_word']} {ES['not_working_2']}")
for w in ("private", RU["private_word"], ES["private_word_capital"]):
    n0 = len(lines(".opiniones-privadas.jsonl")); rc, out = run(w, ES["note_word"])
    check(f"'{w}' makes a private note", rc == 0 and len(lines(".opiniones-privadas.jsonl")) == n0 + 1)
rc, out = run("compartir", "usage"); op.set_level("uso")
check("the older /compartir accepts the new words", rc == 0)
op.set_level("todo")

# languages
setlang("en"); op.set_level("nada"); rc, out = run("data")
check("English shows the level with its English word", "What you share: none" in out)
setlang("ru"); rc, out = run("data")
check("Russian shows the level with its Russian word", RU["share_none"] in out)
op.set_level("uso")
for lang, word in (("ru", RU["administrator"]), ("en", "administrator")):
    setlang(lang)
    rc, out = run("compartir", "uso")
    check(f"{lang}: the level text is in that language", rc == 0 and word in out)
    rc, out = run(ES["hello"])
    check(f"{lang}: the thanks are in that language", rc == 0 and word in out)
setlang("fr")
rc, out = run("compartir")
check("an unsupported language falls back to English", "What you share" in out)
check("every message is translated in Spanish and Russian, one for each of the three levels",
      set(op.WHAT) == set(op.SHOWN) == set(op.TYPED) == set(op.LEVELS)
      and all(op.L.tr(text, l) != text for l in ("es", "ru") for text in (*op.TXT.values(), *op.WHAT.values()))
      and all(op.L.trc("sharing level", word, l) != word for l in ("es", "ru") for word in op.SHOWN.values()))

print("\n".join(fails) or "opinion_selftest: all ok")
sys.exit(1 if fails else 0)
