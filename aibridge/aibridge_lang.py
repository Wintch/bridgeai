#!/usr/bin/env python3
"""aibridge_lang: one folder per language; English is the source text in the code (locales/README.md).

    locales/<tag>/pack.json      the manifest: code, name, english_name, plural, status
    locales/<tag>/<area>.json    {"English source text": "translation"}; "context|text" keys; a plural entry holds a list
    locales/<tag>/<file>         a long text of that language, such as manual.md (pack_file)

A caller:  L.tr("Turn {n} is done", lang, n=3)           the translation, else the English source
           L.trc("task", "done", lang)                   the same text in two senses: the context tells them apart
           L.trn("{n} file", "{n} files", n, lang)       the right plural form of that language (trnc: with a context)
           L.mark("text")  L.markc("task", "done")  L.markn("{n} file", "{n} files")    source strings kept in a table
           L.for_person(arg)                             the language to answer in, out of the ones this installation chose
The language is passed by position: a keyword is a {placeholder} value.

Adding a language is adding its folder: nothing here lists languages. A missing folder, file or entry, a broken file or
a translation whose {placeholders} differ from the source's gives English: a translation can never break a reply.
Placeholders are plain {name} substitution, not str.format: a pack cannot reach into the objects it is given.
Standard library only; callers load it by path (they run under python3 -I).
"""
import json
import os
import re
import stat
import sys

SOURCE = "en"
# The folder name: BCP 47 language, with at most a region or a Chinese script ("es", "pt-BR", "zh-Hant").
TAG = re.compile(r"[a-z]{2,3}(-([A-Z]{2}|[0-9]{3}|Hans|Hant))?")
FIELD = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
PREFS_MAX = 64 * 1024      # a person's .prefs.json, as avisos.py reads it
# Plural rules by name (pack.json "plural"): number of forms, and which one a whole number takes.
PLURALS = {
    "one-other": (2, lambda n: 0 if n == 1 else 1),
    "east-slavic": (3, lambda n: 0 if n % 10 == 1 and n % 100 != 11 else 1 if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else 2),
    "none": (1, lambda n: 0),
}
_catalogs, _available = {}, {}


def root():
    """The folder that holds the language folders: $AIBRIDGE_LOCALES_DIR, else locales/ beside this file, else the installed one."""
    env = os.environ.get("AIBRIDGE_LOCALES_DIR")
    if env:
        return env
    beside = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")
    return beside if os.path.isdir(beside) else "/usr/local/share/aibridge/locales"


def _inside(base, *parts):
    """The path of a regular file under `base`, else None: a link in a pack must not hand out another file of the machine."""
    path = os.path.join(base, *parts)
    real, top = os.path.realpath(path), os.path.realpath(base)
    return path if real.startswith(top + os.sep) and os.path.isfile(real) else None


def _read_json(path):
    if not path:
        return {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _names(folder):
    try:
        return sorted(os.listdir(folder))
    except OSError:
        return []


def available():
    """{tag: manifest} of every language folder with a manifest that names itself. English is always there: it is the code's own text."""
    base = root()
    if base not in _available:
        out = {SOURCE: {"code": SOURCE, "name": "English", "english_name": "English", "plural": "one-other", "status": "complete"}}
        for code in _names(base):
            if TAG.fullmatch(code):
                manifest = _read_json(_inside(base, code, "pack.json"))
                if manifest.get("code") == code:
                    out[code] = manifest
        _available[base] = out
    return _available[base]


def chain(code):
    """The tag and its parents: "pt-BR" is read from pt-BR, then pt."""
    parts = (code or "").split("-")
    return ["-".join(parts[:i]) for i in range(len(parts), 0, -1) if parts[0]]


def normalize(value):
    """The installed tag for what a person, a config or a locale says ("es-AR", "pt_BR.UTF-8", "C"), else None."""
    if not isinstance(value, str):
        return None
    v = value.strip().split(".")[0].split("@")[0].replace("_", "-").lower()
    if v in ("c", "posix"):
        return SOURCE
    have = {code.lower(): code for code in available()}
    for tag in chain(v):
        if tag in have:
            return have[tag]
    return None


def parse_set(value):
    """An installation's chosen languages ("es,ru" or a list), in order, the first one primary; unknown ones are left out."""
    items = re.split(r"[,:\s]+", value) if isinstance(value, str) else value if isinstance(value, (list, tuple)) else []
    out = []
    for item in items:
        code = normalize(item)
        if code and code not in out:
            out.append(code)
    return out


def choose(*wanted, langs=None):
    """The first of `wanted` (argument, person's preference, stack's setting...) that the installation offers; a regional
    variant and its base language stand for each other. `langs` is the installation's set (else $AIBRIDGE_LANGS, else
    every language present). With none wanted: the set's first, else English."""
    asked = langs if langs else os.environ.get("AIBRIDGE_LANGS", "")
    chosen = parse_set(asked)
    if asked and not chosen:
        print(f"aibridge_lang: no installed language in {asked!r}; offering every one", file=sys.stderr)
    for value in wanted:
        code = normalize(value)
        if not code:
            continue
        if not chosen or code in chosen:
            return code
        for other in chosen:
            if chain(other)[-1] == chain(code)[-1]:
                return other
    return chosen[0] if chosen else SOURCE


def _setting(path, key):
    return _read_json(path if os.path.isfile(path) else None).get(key)


def _preference(path, key):
    """A key of the person's preferences file. Their folder is theirs to rearrange and the always-on runner reads it with more
    rights than theirs: no link, no wait on a FIFO, a regular file of a sane size only."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return None
            raw = f.read(PREFS_MAX + 1)
        data = json.loads(raw.decode("utf-8-sig")) if len(raw) <= PREFS_MAX else None
    except (OSError, ValueError, RecursionError):
        return None
    return data.get(key) if isinstance(data, dict) else None


def for_person(arg=None, prefs=None, config=None):
    """The language for one person: the argument, else their own preference, else the stack's "lang", inside the stack's
    "langs" set. `prefs` and `config` default to the files a bot has."""
    prefs = prefs or os.environ.get("AIBRIDGE_PREFS", "/workdir/.prefs.json")
    config = config or os.environ.get("GATEWAYS_CONFIG", "/etc/aibridge/gateways.json")
    return choose(arg, _preference(prefs, "lang"), _setting(config, "lang"), langs=_setting(config, "langs"))


def translated(area):
    """The languages a module has messages in: English, and every installed language with that module's <area>.json."""
    base = root()
    return [c for c in available() if c == SOURCE or any(_inside(base, tag, f"{area}.json") for tag in chain(c))]


def catalog(code):
    """Every message of a language: all its *.json files but the manifest and *.data.json, its base language underneath.
    English has none: its text is the source."""
    base = root()
    key = (base, code)
    if key not in _catalogs:
        entries = {}
        if code and TAG.fullmatch(code) and code != SOURCE:
            for tag in reversed(chain(code)):
                for name in _names(os.path.join(base, tag)):
                    if name.endswith(".json") and name != "pack.json" and not name.endswith(".data.json"):
                        entries.update(_read_json(_inside(base, tag, name)))
        _catalogs[key] = entries
    return _catalogs[key]


def fill(text, values):
    """{name} replaced by values[name]; anything else in braces stays as written."""
    return FIELD.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text) if values else text


def _printable(text):
    """A non-empty string that can be written out (a lone surrogate cannot)."""
    if not isinstance(text, str) or not text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _message(key, text, code, values):
    translated = catalog(code).get(key)
    usable = _printable(translated) and set(FIELD.findall(translated)) == set(FIELD.findall(text))
    return fill(translated if usable else text, values)


def tr(text, code=None, /, **values):
    """`text` (English) in language `code`, with its {placeholders} filled."""
    return _message(text, text, code, values)


def trc(context, text, code=None, /, **values):
    """tr for a text that needs two translations (gender, case, sense): the pack's key is "context|text"."""
    return _message(f"{context}|{text}", text, code, values)


def _plural(key, one, other, n, code, values):
    values.setdefault("n", n)   # a caller may pass n already formatted ("1,000")
    forms = catalog(code).get(key)
    rule = available().get(code, {}).get("plural")
    if isinstance(forms, list) and isinstance(rule, str) and rule in PLURALS:
        count, pick = PLURALS[rule]
        if len(forms) == count:
            # a fraction takes the second form where there is one ("2.5 files")
            form = forms[pick(abs(int(n))) if n == int(n) else min(1, count - 1)]
            fields, source = set(FIELD.findall(form)) if _printable(form) else None, set(FIELD.findall(other))
            if fields is not None and source - {"n"} <= fields <= source | {"n"}:
                return fill(form, values)
    return fill(one if abs(n) == 1 else other, values)


def trn(one, other, n, code=None, /, **values):
    """The plural form for `n`. The entry is keyed by the English plural (`other`) and holds that language's forms. {n} is filled."""
    return _plural(other, one, other, n, code, values)


def trnc(context, one, other, n, code=None, /, **values):
    """trn with a context: the pack's key is "context|other"."""
    return _plural(f"{context}|{other}", one, other, n, code, values)


def mark(text):
    """A source string stored in a table: returned as is, translated where it is used. Lets the selftest find it."""
    return text


def markc(context, text):
    """mark for a text used with trc."""
    return text


def markn(one, other):
    """A plural pair stored in a table, for L.trn(*PAIR, n, lang)."""
    return one, other


def data(area, code):
    """Structured data of one language, from its <area>.data.json: recognized words, patterns, examples. {} when it has
    none; a base language's keys are underneath the variant's."""
    base, out = root(), {}
    for tag in reversed(chain(code) or [SOURCE]):
        if TAG.fullmatch(tag):
            out.update(_read_json(_inside(base, tag, f"{area}.data.json")))
    return out


def words(area, key):
    """What a person may type or say for `key`, in every installed language (English first), without repeats. Recognition
    takes all of them, whatever language the person is answered in."""
    out = []
    for code in available():
        found = data(area, code).get(key)
        for word in found if isinstance(found, list) else []:
            if isinstance(word, str) and word not in out:
                out.append(word)
    return out


def pack_file(code, name):
    """Path of a language's own file (manual.md...): its own, else its base language's, else English's, else None."""
    base = root()
    for tag in chain(code) + [SOURCE]:
        if TAG.fullmatch(tag):
            path = _inside(base, tag, name)
            if path:
                return path
    return None
