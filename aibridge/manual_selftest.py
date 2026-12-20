#!/usr/bin/env python3
"""Offline checks for manual.py and the manuals of the language packs (locales/<tag>/manual.md). Run: python3 -I manual_selftest.py"""
import contextlib, importlib.util, io, json, os, re, shutil, stat, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
os.makedirs(f"{tmp}/bin")
os.environ.update(AIBRIDGE_LOCALES_DIR=f"{HERE}/locales", AIBRIDGE_MANUAL_OUT=f"{tmp}/out", AIBRIDGE_PREFS=f"{tmp}/prefs.json", GATEWAYS_CONFIG=f"{tmp}/gateways.json")
os.environ.pop("AIBRIDGE_LANGS", None)
spec = importlib.util.spec_from_file_location("manual", f"{HERE}/manual.py")
mn = importlib.util.module_from_spec(spec); spec.loader.exec_module(mn)
ES, RU = mn.L.data("manual_selftest", "es"), mn.L.data("manual_selftest", "ru")   # what is expected in a language that is not English
NEVER = "|".join(re.escape(w) for w in mn.L.words("manual_selftest", "never_promises"))
fails = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok: fails.append(name)


def run(*argv):
    b = io.StringIO()
    with contextlib.redirect_stdout(b):
        rc = mn.main(list(argv))
    return rc, b.getvalue()


def fake_pandoc(ok=True):
    p = f"{tmp}/bin/pandoc"
    # the fake refuses to run when the gateway's Python variables reach it, as weasyprint would break on them
    open(p, "w").write("#!/bin/sh\n[ -z \"$PYTHONPATH$PYTHONHOME$VIRTUAL_ENV\" ] || { echo poisoned env >&2; exit 7; }\nout=\nwhile [ $# -gt 0 ]; do [ \"$1\" = -o ] && out=$2; shift; done\n" + ('printf %%PDF-fake > "$out"\n' if ok else "echo boom >&2; exit 1\n"))
    os.chmod(p, 0o755)
    os.environ["AIBRIDGE_MANUAL_PATH"] = f"{tmp}/bin:/usr/bin:/bin"


written = sorted(d for d in os.listdir(f"{HERE}/locales") if os.path.isfile(f"{HERE}/locales/{d}/manual.md"))
texts = {l: open(f"{HERE}/locales/{l}/manual.md", encoding="utf-8").read() for l in written}
whole = [l for l in written if json.load(open(f"{HERE}/locales/{l}/pack.json", encoding="utf-8"))["status"] == "complete"]   # a draft may be shorter
check("the manual exists in at least English, Spanish and Russian", {"en", "es", "ru"} <= set(whole))

# the manuals themselves
h2 = {l: re.findall(r"^## .*", texts[l], re.M) for l in whole}
check("the manuals have the same number of sections", len({len(v) for v in h2.values()}) == 1 and len(h2["es"]) >= 7)
check("each starts with a title", all(t.lstrip().startswith("# ") for t in texts.values()))
words = {l: len([w for w in t.split() if not re.fullmatch(r"[|:-]+", w)]) for l, t in texts.items() if l in whole}   # table rules and pipes are not words
check(f"each is about 3 printed pages ({words})", all(800 <= w <= 2100 for w in words.values()))
tables = {l: [ln for ln in texts[l].splitlines() if ln.startswith("|")] for l in whole}
check("the 'what works where' table has the same rows in all", len({len(v) for v in tables.values()}) == 1 and len(tables["es"]) >= 10
      and all(ln.count("|") == 4 for v in tables.values() for ln in v))
check("the table says what the web chat cannot do (reminders, /produccion, commands)",
      all(w in t for t in texts.values() for w in ("/feedback data", "/produccion", "👍")) and all("/place" in t or "/lugar" in t for t in texts.values()))
ayuda_src = open(f"{HERE}/gateway.py", encoding="utf-8").read()
plug_src = open(f"{HERE}/hermes_plugins/aibridge-controls/__init__.py", encoding="utf-8").read()
builtin = {"commands", "stop", "new", "retry", "undo", "model", "btw",
           "lugar"}     # the older name of /place, still a quick command (start_hermes.sh); the Spanish manual keeps it
known = {c for c in re.findall(r'"([a-z]+)":\s*\(', ayuda_src)} | {c for c in re.findall(r'\("([a-z]+)", cmd_', plug_src)} | builtin
for l, t in texts.items():
    used = set(re.findall(r"(?<![\w/])/([a-z]{3,})\b", re.sub(r"https?://\S+", "", t)))
    check(f"{l}: every /command it mentions exists ({sorted(used - known) or 'none unknown'})", used <= known | {"workdir"})
    check(f"{l}: it documents the sharing choice and the three levels", all(w in t for w in (("/feedback data", "none", "usage", "all") if l == "en" else ("/compartir", "nada", "uso", "todo", "/opinion"))))
    check(f"{l}: it never promises that nobody, not even the administrator, can see the keys", not re.search(NEVER, t, re.I))
packs = json.load(open(f"{HERE}/skill_packs.json"))
packs = packs.get("packs", packs)
ids = [p["id"] if isinstance(p, dict) and "id" in p else p for p in (packs if isinstance(packs, list) else packs.keys())]
check("every pack id of the catalog appears in the Spanish manual", all(i in texts["es"] for i in ids if i != "base"))

# manual.py
rc, out = run("es")
check("the short guide lists every section's heading", rc == 0 and out.count("•") == len(h2["es"]) and out.startswith("📖"))
fake_pandoc(False)
rc, out = run("es")
check("without a PDF the text still answers and says so", rc == 0 and "MEDIA:" not in out and ES["no_pdf"] in out)
rc, out = run("--pdf", "es")
check("--pdf that cannot build says so and fails", rc == 1 and "MEDIA:" not in out)
check("the reason is kept next to the person's files for the administrator", "boom" in open(f"{tmp}/out/.manual-error.log").read())
fake_pandoc(True)
os.environ["PYTHONPATH"] = "/poison"; os.environ["VIRTUAL_ENV"] = "/poison"
rc, out = run("--pdf", "ru")
os.environ.pop("PYTHONPATH"); os.environ.pop("VIRTUAL_ENV")
pdf = f"{tmp}/out/Hermes-manual-ru.pdf"
check("the build runs in a clean environment (the gateway's PYTHONPATH and VIRTUAL_ENV do not reach pandoc)", rc == 0 and "poisoned" not in open(f"{tmp}/out/.manual-error.log").read().split("boom")[-1])
check("--pdf builds the file and prints a MEDIA: line with its path", rc == 0 and out.strip().splitlines()[-1] == f"MEDIA:{pdf}" and os.path.getsize(pdf) > 0 and not os.path.exists(pdf + ".tmp.pdf"))
m1 = os.path.getmtime(pdf)
os.utime(pdf, (m1 + 100, m1 + 100))
rc, out = run("--pdf", "ru")
check("the PDF is not rebuilt while the text is unchanged", os.path.getmtime(pdf) == m1 + 100)
shutil.copytree(f"{HERE}/locales", f"{tmp}/changed")
with open(f"{tmp}/changed/ru/manual.md", "a", encoding="utf-8") as f:
    f.write("\nmore\n")
os.utime(f"{tmp}/changed/ru/manual.md", (1, 1))   # an image keeps the checkout's dates: a changed text can be older than the PDF
os.environ["AIBRIDGE_LOCALES_DIR"] = f"{tmp}/changed"
os.utime(pdf, (1000, 1000))
run("--pdf", "ru")
check("it is rebuilt when the manual's text changed, whatever its date", os.path.getmtime(pdf) > 1000)
os.environ["AIBRIDGE_LOCALES_DIR"] = f"{HERE}/locales"
rc, out = run("full", "en")
check("'full' prints the whole manual in the asked language", rc == 0 and out.startswith("# Your Hermes") )
json.dump({"lang": "ru"}, open(f"{tmp}/prefs.json", "w"))
rc, out = run()
check("no argument follows the person's /settings language", any(w in out for w in RU["manual_words"]))
json.dump({"lang": "xx"}, open(f"{tmp}/prefs.json", "w"))
rc, out = run("--full")
check("an unknown language with nothing else set gives English", out.startswith("# Your Hermes"))
json.dump({"lang": "es"}, open(f"{tmp}/gateways.json", "w"))
rc, out = run("--full")
check("an unknown language falls back to the stack's", out.startswith(ES["title"]))
json.dump({"langs": ["ru", "es"]}, open(f"{tmp}/gateways.json", "w"))
rc, out = run("--full")
check("with a set of languages and no preference, its first one", out.startswith(texts["ru"].splitlines()[0]))
rc, out = run("--full", "en")
check("an argument outside the installation's set does not switch to it", out.startswith(texts["ru"].splitlines()[0]))
json.dump({"langs": ["es"]}, open(f"{tmp}/gateways.json", "w"))
json.dump({"lang": "ru"}, open(f"{tmp}/prefs.json", "w"))
rc, out = run("--full")
check("a preference outside the set gives the set's language", out.startswith(ES["title"]))
json.dump({"lang": "xx"}, open(f"{tmp}/prefs.json", "w"))
os.remove(f"{tmp}/gateways.json")
rc, out = run("--full", "pt")
check("a language without its own manual gets the English one", out.startswith("# Your Hermes"))
shutil.copytree(f"{HERE}/locales", f"{tmp}/bare", ignore=shutil.ignore_patterns("manual.md"))
os.environ["AIBRIDGE_LOCALES_DIR"] = f"{tmp}/bare"
rc, out = run("es")
check("a missing manual is reported, in the person's language", rc == 1 and ES["missing"] in out)
os.environ["AIBRIDGE_LOCALES_DIR"] = f"{HERE}/locales"
for word in mn.L.words("manual", "full"):
    rc, out = run(word, "es")
    check(f"{word!r} asks for the whole manual", rc == 0 and out.startswith(ES["title"]))

print("\n".join(fails) or "manual_selftest: all ok")
sys.exit(1 if fails else 0)
