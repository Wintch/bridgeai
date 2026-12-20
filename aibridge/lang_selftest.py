#!/usr/bin/env python3
"""Offline checks for aibridge_lang.py and the language packs in locales/. Run: python3 -I lang_selftest.py

  python3 -I lang_selftest.py --write-en    writes locales/en/<area>.json (the English side of every message) from the code
"""
import ast, contextlib, importlib.util, io, json, os, re, shutil, subprocess, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
for var in ("AIBRIDGE_LOCALES_DIR", "AIBRIDGE_LANGS"):
    os.environ.pop(var, None)
spec = importlib.util.spec_from_file_location("aibridge_lang", f"{HERE}/aibridge_lang.py")
L = importlib.util.module_from_spec(spec); spec.loader.exec_module(L)
PACKS = f"{HERE}/locales"
CALLS = ("tr", "trc", "trn", "trnc", "mark", "markc", "markn")
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(name)


# ---- the sources the code hands to the packs ----
def code_files(top):
    """Every file of the repository under `top` that git would keep; without git, the files of this folder."""
    try:
        run = subprocess.run(["git", "-C", top, "ls-files", "-z", "--cached", "--others", "--exclude-standard"], capture_output=True, check=True)
        names = [n for n in run.stdout.decode("utf-8", "replace").split("\0") if n]
        found = [os.path.join(top, n) for n in names if not n.startswith((".", "private/", "local-notes/"))]
    except (OSError, subprocess.CalledProcessError):
        found = [os.path.join(b, n) for b, dirs, files in os.walk(HERE) for n in files
                 if not any(part.startswith(".") or part in ("node_modules", "__pycache__") for part in os.path.relpath(b, HERE).split(os.sep) if part != ".")]
    return sorted(f for f in found if os.path.isfile(f))


def area(path):
    """The pack file that holds a module's messages: its path inside the repository, dots for slashes."""
    rel = os.path.relpath(path, HERE)
    if rel.startswith(".." + os.sep):
        rel = os.path.relpath(path, os.path.dirname(HERE))
    rel = rel[:-3] if rel.endswith(".py") else rel
    parts = [p for p in rel.split(os.sep) if p != "__init__"]
    return ".".join(parts) + ".json"


def literal(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def used_sources(files):
    """(sources, problems): sources is {key: (area, one or None, other, where)} for every text the code hands to the packs;
    problems are the calls that cannot be checked."""
    sources, problems = {}, []
    for path in files:
        if path.endswith("selftest.py") or os.path.basename(path) == "aibridge_lang.py":
            continue
        with open(path, "rb") as f:
            head = f.read(4_000_000)
        if not (path.endswith(".py") or head.startswith(b"#!/usr/bin/env python")) or b"aibridge_lang.py" not in head:
            continue
        rel = os.path.relpath(path, os.path.dirname(HERE))
        try:
            tree = ast.parse(head)
        except (SyntaxError, ValueError) as exc:
            problems.append(f"{rel}: cannot be read ({exc})")
            continue
        calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and isinstance(n.func.value, ast.Name) and n.func.value.id == "L" and n.func.attr in CALLS]
        if not any(isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "L" for t in n.targets) for n in ast.walk(tree)):
            problems.append(f"{rel}: loads aibridge_lang but does not call it L")
        marked = any(n.func.attr.startswith("mark") for n in calls)
        for n in calls:
            at, kind, args = f"{rel}:{n.lineno}", n.func.attr, list(n.args)
            context = None
            if kind in ("trc", "trnc", "markc"):
                context = literal(args.pop(0)) if args else None
                if context is None:
                    problems.append(f"{at}: the context must be a literal")
                    continue
            plural = kind in ("trn", "trnc", "markn")
            wanted = args[:2] if plural else args[:1]
            texts = [literal(a) for a in wanted]
            if len(texts) == (2 if plural else 1) and all(t is not None for t in texts):
                one, other = (texts[0], texts[1]) if plural else (None, texts[0])
                key = f"{context}|{other}" if context else other
                seen = sources[key][0] if key in sources else set()
                sources[key] = (seen | {area(path)}, one, other, at)
                for t in texts:
                    if re.search(r"\{[A-Za-z_]\w*[:!][^{}]*\}", t):
                        problems.append(f"{at}: format numbers before passing them: placeholders are {{name}} only")
                for kw in n.keywords:
                    if kw.arg in ("code", "lang") and "{" + kw.arg + "}" not in other:
                        problems.append(f"{at}: the language is passed by position, {kw.arg}= is taken as a placeholder value")
                continue
            # a text from a table is fine when this file marks its tables: L.tr(TXT[key], lang), L.trn(*PAIR, n, lang)
            table = args and isinstance(args[0].value if isinstance(args[0], ast.Starred) else args[0], (ast.Name, ast.Subscript))
            if not (table and marked and not kind.startswith("mark")):
                problems.append(f"{at}: the text must be a literal, or come from a table of marked texts")
    return sources, problems


def english(sources):
    """{area: {key: English}} as the en pack must hold it."""
    out = {}
    for key, (areas, one, other, _) in sources.items():
        for name in areas:
            out.setdefault(name, {})[key] = [one, other] if one is not None else other
    return {name: dict(sorted(table.items())) for name, table in sorted(out.items())}


# ---- the packs that ship ----
def unique(pairs):
    keys = [k for k, _ in pairs]
    twice = sorted({k for k in keys if keys.count(k) > 1})
    if twice:
        raise ValueError(f"the same key twice: {twice[:3]}")
    return dict(pairs)


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f, object_pairs_hook=unique)
    except (OSError, ValueError, RecursionError) as exc:
        return None, str(exc)
    return (data, "") if isinstance(data, dict) else (None, "not a JSON object")


def check_packs(packs, sources):
    links = [os.path.relpath(os.path.join(b, n), packs) for b, dirs, files in os.walk(packs) for n in dirs + files if os.path.islink(os.path.join(b, n))]
    check("no pack holds a link", not links, links)
    codes = sorted(d for d in os.listdir(packs) if os.path.isdir(f"{packs}/{d}"))
    check("every folder is a language tag", all(L.TAG.fullmatch(c) for c in codes), codes)
    rels = {c: sorted(os.path.relpath(os.path.join(b, n), f"{packs}/{c}") for b, _, files in os.walk(f"{packs}/{c}") for n in files) for c in codes}
    want = english(sources)
    have = {}
    for rel in rels.get("en", []):
        if rel.endswith(".json") and rel != "pack.json" and not rel.endswith(".data.json"):
            have[rel], error = load(f"{packs}/en/{rel}")
            check(f"en/{rel} can be read", have[rel] is not None, error)
    stale_en = sorted(set(want) ^ set(have)) + sorted(n for n in set(want) & set(have) if want[n] != have[n])
    check("the en pack is the code's own text (python3 -I lang_selftest.py --write-en)", not stale_en, stale_en[:6])
    for code in codes:
        manifest, error = load(f"{packs}/{code}/pack.json")
        m = manifest or {}
        ok = m.get("code") == code and all(isinstance(m.get(k), str) and m[k] for k in ("name", "english_name")) \
            and m.get("plural") in L.PLURALS and m.get("status") in ("complete", "partial")
        check(f"{code}: the manifest names itself and says what it is", ok, error or m)
        unpaired = [r for r in rels[code] if r not in rels.get("en", [])]
        check(f"{code}: every file has its English counterpart", not unpaired, unpaired)
        if code == "en" or not ok:
            continue
        for rel in rels[code]:
            if rel.endswith(".data.json"):
                mine, error = load(f"{packs}/{code}/{rel}")
                theirs = load(f"{packs}/en/{rel}")[0] or {}
                extra = sorted(set(mine or {}) - set(theirs))
                check(f"{code}/{rel}: its keys are keys of the English file", mine is not None and not extra, error or extra[:5])
        table, clash = {}, []
        for rel in rels[code]:
            if rel.endswith(".json") and rel != "pack.json" and not rel.endswith(".data.json"):
                data, error = load(f"{packs}/{code}/{rel}")
                check(f"{code}/{rel} can be read", data is not None, error)
                for k, v in (data or {}).items():
                    if k in table and table[k] != v:
                        clash.append(k)
                    table[k] = v
        check(f"{code}: no text is translated two ways (give one a context)", not clash, clash[:3])
        forms = L.PLURALS[m["plural"]][0]
        bad = []
        for key, value in table.items():
            if key not in sources:
                continue
            _, one, other, _ = sources[key]
            fields = set(L.FIELD.findall(other))
            if one is None:
                good = L._printable(value) and set(L.FIELD.findall(value)) == fields
            else:
                good = isinstance(value, list) and len(value) == forms and all(L._printable(x) and fields - {"n"} <= set(L.FIELD.findall(x)) <= fields | {"n"} for x in value)
            if not good:
                bad.append(key)
        check(f"{code}: every translation keeps the source's placeholders (a plural has its {forms} forms)", not bad, bad[:3])
        stale = [k for k in table if k not in sources]
        check(f"{code}: no translation of a text the code no longer has", not stale, stale[:5])
        if m["status"] == "complete":
            missing = [f"{k!r} ({s[3]})" for k, s in sources.items() if k not in table]
            missing += [r for r in rels.get("en", []) if not r.endswith(".json") and r not in rels[code]]
            check(f"{code}: complete means every text and every long file is there", not missing, missing[:5])
    return codes


files = code_files(os.path.dirname(HERE))
sources, problems = used_sources(files)
if "--write-en" in sys.argv:
    os.makedirs(f"{PACKS}/en", exist_ok=True)
    want = english(sources)
    for name in os.listdir(f"{PACKS}/en"):
        if name.endswith(".json") and name != "pack.json" and not name.endswith(".data.json") and name not in want:
            os.remove(f"{PACKS}/en/{name}")
    for name, table in want.items():
        with open(f"{PACKS}/en/{name}", "w", encoding="utf-8") as f:
            f.write(json.dumps(table, ensure_ascii=False, indent=2) + "\n")
    print(f"written: {len(want)} files, {len(sources)} messages" + "".join(f"\nnot taken: {p}" for p in problems))
    sys.exit(1 if problems else 0)

check("the scan finds the code's sources", "The full manual, as a PDF:" in sources, sorted(sources)[:5])
check("every text handed to the packs can be checked", not problems, problems)
codes = check_packs(PACKS, sources)
check("the four languages ship", {"en", "es", "pt", "ru"} <= set(codes), codes)

two = f"{tempfile.mkdtemp()}/a.py"
open(two, "w").write("L = 0  # aibridge_lang.py\nL.tr('Same')\n")
shutil.copy(two, two[:-4] + "b.py")
check("a text two modules use is in both their areas", len(english(used_sources([two, two[:-4] + "b.py"])[0])) == 2)

# ---- the scanner itself ----
made = tempfile.mkdtemp()


def scanned(body):
    path = f"{made}/sample.py"
    open(path, "w").write("L = object()  # aibridge_lang.py\n" + body)
    return used_sources([path])


good, none = scanned('T = {"a": L.mark("A"), "p": L.markn("{n} x", "{n} xs"), "c": L.markc("job", "done")}\n'
                     'L.tr(T["a"], lang)\nL.trn(*T["p"], 2, lang)\nL.trc("job", T["c"], lang)\nL.trnc("f", "{n} y", "{n} ys", 2, lang)\n')
check("literals, contexts, plurals and marked tables are read", sorted(good) == ["A", "f|{n} ys", "job|done", "{n} xs"] and not none, (sorted(good), none))
for label, body in (("an f-string", 'L.tr(f"Turn {x}", "es")'), ("a % format", 'L.tr("P %d" % 3, "es")'), ("a concatenation", 'L.tr("C " + M, lang)'),
                    ("an f-string next to a marked table", 'L.mark("A"); L.tr(f"Hi {x}", lang)'), ("a table nobody marks", "L.tr(T[0], lang)"),
                    ("a mark of a variable", "L.mark(x)"), ("a context from a variable", 'L.trc(c, "done", lang)'),
                    ("a keyword for the language", 'L.tr("Hi", code=lang)'), ("a format spec", 'L.tr("{gb:.1f} GB", lang)')):
    _, found = scanned(body)
    check(f"the scan refuses {label}", bool(found), body)
open(f"{made}/other.py", "w").write("import importlib\nLANG = load('aibridge_lang.py')\nLANG.tr('x', c)\n")
check("the scan refuses the module under another name", bool(used_sources([f"{made}/other.py"])[1]))

# ---- behaviour ----
made = tempfile.mkdtemp()


def pack(code, manifest=None, base=made, **files):
    os.makedirs(f"{base}/{code}", exist_ok=True)
    with open(f"{base}/{code}/pack.json", "w", encoding="utf-8") as f:
        f.write(manifest if isinstance(manifest, str) else json.dumps(manifest or {"code": code, "name": code, "english_name": code, "plural": "one-other", "status": "partial"}))
    for name, data in files.items():
        with open(f"{base}/{code}/{name.replace('_dot_', '.')}", "w", encoding="utf-8") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))


pack("es", a_dot_json={"Hello {who}": "[es] Hello {who}", "Broken {who}": "[es] Broken {other}", "{n} files": ["{n} [es one]", "{n} [es many]"], "Leak {who}": "[es] Leak {who.__class__}",
                       "job|done": "[es] job done", "call|done": "[es] call done", "{n} files in {dir}": ["[es] one file", "{n} [es] files"], "Odd": "\ud800"},
     b_dot_json={"Second": "[es] Second"}, guide_dot_data_dot_json={"Data": "[es] Data"})
pack("ru", {"code": "ru", "name": "ru", "english_name": "Russian", "plural": "east-slavic", "status": "partial"}, a_dot_json={"{n} files": ["{n} [ru one]", "{n} [ru few]", "{n} [ru many]"]})
pack("pt", a_dot_json={"Hello {who}": "[pt] Hello {who}", "Second": "[pt] Second"})
pack("pt-BR", a_dot_json={"Hello {who}": "[pt-BR] Hello {who}"})
pack("zh-Hant")
pack("bad", "{not json")
pack("zz", {"code": "other", "name": "x", "english_name": "x"})
pack("Fr")
pack("it", "﻿" + json.dumps({"code": "it", "name": "it", "english_name": "Italian", "plural": ["one-other"]}), a_dot_json="﻿" + json.dumps({"{n} files": ["[it one]", "[it many]"], "Second": "[it] Second"}))
pack("de", {"code": "de", "name": "de", "english_name": "German", "plural": "french"}, a_dot_json={"{n} files": ["x", "y"]}, deep_dot_json="[" * 100000)
os.environ["AIBRIDGE_LOCALES_DIR"] = made
check("a new folder is a new language, with no code changed; a broken or misnamed one is left out",
      sorted(L.available()) == ["de", "en", "es", "it", "pt", "pt-BR", "ru", "zh-Hant"], sorted(L.available()))
check("a translation is used and its placeholders filled", L.tr("Hello {who}", "es", who="Ana") == "[es] Hello Ana")
check("several message files of a language add up; a *.data.json is not messages", L.tr("Second", "es") == "[es] Second" and L.tr("Data", "es") == "Data")
check("the languages a module has messages in", sorted(L.translated("a")) == ["de", "en", "es", "it", "pt", "pt-BR", "ru"] and L.translated("b") == ["en", "es"], (L.translated("a"), L.translated("b")))
check("English, an unknown language and a missing entry give the source", [L.tr("Hello {who}", c, who="Ana") for c in ("en", "fr", None)] + [L.tr("Bye", "es")] == ["Hello Ana"] * 3 + ["Bye"])
check("a translation with other placeholders, or one that cannot be written, gives the source", L.tr("Broken {who}", "es", who="Ana") == "Broken Ana" and L.tr("Odd", "es") == "Odd")
check("a placeholder cannot reach into an object", L.tr("Leak {who}", "es", who="Ana") == "Leak Ana")
check("braces that are not placeholders stay, and a value is not expanded again", L.fill('{"a": 1} {x}', {"x": "{y}", "y": 2}) == '{"a": 1} {y}')
check("a context gives one text two translations", [L.trc(c, "done", "es") for c in ("job", "call", "other")] == ["[es] job done", "[es] call done", "done"] and L.trc("job", "done", "en") == "done")
check("a regional variant reads its own words, then its base language's", [L.tr("Hello {who}", c, who="A") for c in ("pt-BR", "pt")] == ["[pt-BR] Hello A", "[pt] Hello A"] and L.tr("Second", "pt-BR") == "[pt] Second")
ru = [L.trn("{n} file", "{n} files", n, "ru") for n in (1, 2, 5, 11, 12, 14, 21, 22, 25, 111)]
check("plural forms follow the language's rule", ru == [f"{n} [ru {w}]" for n, w in ((1, "one"), (2, "few"), (5, "many"), (11, "many"), (12, "many"), (14, "many"), (21, "one"), (22, "few"), (25, "many"), (111, "many"))]
      and [L.trn("{n} file", "{n} files", n, "es") for n in (1, 2)] == ["1 [es one]", "2 [es many]"] and [L.trn("{n} file", "{n} files", n, "en") for n in (1, 2)] == ["1 file", "2 files"], ru)
check("a fraction takes the second form; a number passed already formatted is shown as passed",
      L.trn("{n} file", "{n} files", 2.5, "ru") == "2.5 [ru few]" and L.trn("{n} file", "{n} files", 1000, "es", n="1.000") == "1.000 [es many]")
check("a plural form may leave out {n} but no other placeholder",
      L.trn("{n} file in {dir}", "{n} files in {dir}", 2, "es", dir="d") == "2 files in d")
check("a plural rule that is unknown or not a name gives English, never an error", [L.trn("{n} file", "{n} files", 2, c) for c in ("it", "de")] == ["2 files", "2 files"])
check("a byte order mark does not lose a language", L.tr("Second", "it") == "[it] Second")
check("locale spellings are understood", [L.normalize(v) for v in ("es-AR", "ru_RU.UTF-8", "C", "POSIX", "EN", "pt_br", "zh-Hant-TW", "nl", "", None, "../es")]
      == ["es", "ru", "en", "en", "en", "pt-BR", "zh-Hant", None, None, None, None])
check("the chosen set keeps its order, without repeats or unknowns, and adds nothing", L.parse_set("ru, es,nl,ru") == ["ru", "es"] and L.parse_set(["es"]) == ["es"] and L.parse_set(None) == [])
check("the first wanted language that the installation offers wins", L.choose(None, "nl", "ru", "es", langs="es,ru") == "ru")
check("a regional variant and its base stand for each other", [L.choose("pt-BR", langs="es,pt"), L.choose("pt", langs="es,pt-BR")] == ["pt", "pt-BR"])
check("a preference outside the set falls to the set's first", L.choose("en", langs="es,ru") == "es")
check("with no set and nothing wanted it is English", L.choose(None, "auto") == "en")
with contextlib.redirect_stderr(io.StringIO()) as said:
    got = L.choose("es", langs="xx,yy")
check("a set with no installed language is reported and ignored", got == "es" and "xx" in said.getvalue())
os.environ["AIBRIDGE_LANGS"] = "ru"
check("the installation's set comes from AIBRIDGE_LANGS when the caller gives none", L.choose("es") == "ru")
os.environ.pop("AIBRIDGE_LANGS")


def person(prefs, config, arg=None):
    for name, data in (("prefs", prefs), ("config", config)):
        open(f"{made}/{name}", "w").write(json.dumps(data))
    return L.for_person(arg, f"{made}/prefs", f"{made}/config")


check("for one person: argument, preference, the stack's language, inside its set",
      [person({"lang": "ru"}, {"lang": "es"}, "pt"), person({"lang": "ru"}, {"lang": "es"}), person({"lang": "auto"}, {"lang": "es"}),
       person({}, {"langs": ["ru", "es"]}), person({"lang": "es"}, {"langs": ["ru"]}), person([], {})] == ["pt", "ru", "es", "ru", "ru", "en"])
pack("en", long_dot_md="hello", only_dot_md="x")
open(f"{made}/es/long.md", "w").write("[es] long")
open(f"{made}/pt/long.md", "w").write("[pt] long")
check("a long text comes from the language, else its base, else English, else nothing",
      [L.pack_file(c, "long.md") for c in ("es", "pt-BR", "ru")] == [f"{made}/es/long.md", f"{made}/pt/long.md", f"{made}/en/long.md"] and L.pack_file("es", "no.md") is None)
open(f"{made}-outside", "w").write("secret")
os.symlink(f"{made}-outside", f"{made}/es/only.md")
os.symlink(f"{made}-outside", f"{made}/es/c.json")
check("a link out of the packs is not followed", L.pack_file("es", "only.md") == f"{made}/en/only.md")
pack("en", w_dot_data_dot_json={"yes": ["yes", "ok"]})
pack("es", w_dot_data_dot_json={"yes": ["[es] yes", "ok"], "no": ["[es] no"]})
pack("pt-BR", w_dot_data_dot_json={"yes": ["[pt] yes"]})
check("data of one language is read from it and its base; recognized words come from every language",
      L.data("w", "es")["yes"] == ["[es] yes", "ok"] and L.data("w", "pt-BR")["yes"] == ["[pt] yes"] and L.data("w", "ru") == {}
      and L.words("w", "yes") == ["yes", "ok", "[es] yes", "[pt] yes"] and L.words("w", "nothing") == [] and L.words("none", "yes") == [])
os.environ["AIBRIDGE_LOCALES_DIR"] = f"{made}/nothing-here"
check("with no packs at all everything still speaks English", sorted(L.available()) == ["en"] and L.tr("Hello {who}", "es", who="Ana") == "Hello Ana")

print("\n".join(fails) or "lang_selftest: all ok")
sys.exit(1 if fails else 0)
