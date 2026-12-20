"""Reply-language guard, the deterministic half: which language a model reply is in (script plus a stopword count, never a model call),
which language the person expects, and the one-line instruction put in front of a turn.

Used by the aibridge-jobs plugin (__init__.py loads this file by path; nothing here imports Hermes):
  expected()    "es", "ru" or "en": the person's /settings language, else the stack's "lang" in gateways.json; None while they chose
                "auto" or nothing is set (same order as router.person_lang and patches/reply_language.py).
  detect(text)  the language of a reply: "es" "ru" "en" "fr" "pt" "it" "de" "uk", a script code ("zh" CJK and kana, "ko", "ar", "he",
                "th", "hi", "el") or None when the text is too short, mixed or not clearly one language. Code blocks, URLs, paths,
                MEDIA lines, identifiers, numbers and mentions are not read, so a reply that is prose in one language around a lot of code,
                names or links is judged by the prose only.
  slip()        the wrong language the reply is in, or None. With a chosen language: any other language. With none (auto): only a
                language outside Spanish/Russian/English (French, Portuguese, a CJK reply...), because the plugin cannot see the person's
                message in that hook and a person who writes Russian but asked for Spanish answers is not wrong.
  guard_line()  the instruction appended to the turn (pre_llm_call context), after the ledger block, so it is the last thing the model
                reads before it writes; with the voseo register (register()) one more sentence: vos forms, never the tu ones.
  register()    "vos" or "tu" from the forms a message uses (only forms whose spelling differs), else the session's previous one.
  signal()      one early-alert line (category wrong_lang, k = the detected code): a counter, never text. Same format as router.signal.

The words detect() counts and the forms register() reads are data of each language:
locales/<tag>/hermes_plugins.aibridge-jobs.replylang.data.json.
"""
import importlib.util
import json
import os
import re
import time


def _lang_module():
    """aibridge_lang.py: two folders up (the repo), else where the image installs it."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "..", "..", "aibridge_lang.py"), "/usr/local/lib/aibridge/aibridge_lang.py"):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise ImportError("replylang: aibridge_lang.py is not installed")


L = _lang_module()
AREA = "hermes_plugins.aibridge-jobs.replylang"

NAMES = {"es": "Spanish", "ru": "Russian", "en": "English", "fr": "French", "pt": "Portuguese", "it": "Italian", "de": "German",
         "uk": "Ukrainian", "zh": "Chinese or Japanese", "ko": "Korean", "ar": "Arabic", "he": "Hebrew", "th": "Thai", "hi": "Hindi",
         "el": "Greek"}
OWN = ("es", "ru", "en")                  # the languages the stack's people use; auto mode flags anything else
MIN_LETTERS = 40                          # a shorter reply (after code, links and numbers are taken out) is never judged
MIN_HITS = 4                              # stopwords of the winning language
MIN_RATIO = 0.08                          # ... as a share of the words: names, identifiers and jargon alone never decide

# The stopwords of each language detect() tells apart by words. "shared_words": common words that more than one language has, which each
# list also holds where they are real words, so _build() cancels them and a Spanish text is not scored as Portuguese because a
# preposition of both was only in the Portuguese list.
_RAW = {}
for _k in ("es", "en", "fr", "pt", "it", "de"):
    _d = L.data(AREA, _k)
    _RAW[_k] = f'{_d.get("stopwords", "")} {_d.get("shared_words", "")}'


def _build():
    """Per language the words it does NOT share with another list: a preposition both have says nothing about Spanish versus Portuguese."""
    sets = {k: set(v.split()) for k, v in _RAW.items()}
    return {k: s - set().union(*(o for k2, o in sets.items() if k2 != k)) for k, s in sets.items()}


STOP = _build()

_FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)
_INLINE = re.compile(r"`[^`\n]{0,200}`")
_NOT_PROSE = re.compile(r"https?://|www\.|@|MEDIA:|[/\\_\d]")
MAX_CHARS = 30000           # a reply is judged by its first 30k characters: enough for any language, and the time stays bounded
MAX_WORD = 40               # a longer ASCII "word" is a hash, base64 or minified code (Chinese and Japanese have no spaces: kept)
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?")
_SCRIPTS = (("zh", "぀-ヿ㐀-䶿一-鿿"), ("ko", "가-힯ᄀ-ᇿ"), ("ar", "؀-ۿ"),
            ("he", "֐-׿"), ("th", "฀-๿"), ("hi", "ऀ-ॿ"), ("el", "Ͱ-Ͽ"))
_SCRIPT_RE = {k: re.compile("[" + r + "]") for k, r in _SCRIPTS}
_CYR = re.compile("[\u0400-\u04ff]")
_UK_ONLY = re.compile("[\u0456\u0457\u0454\u0491\u0406\u0407\u0404\u0490]")     # letters only Ukrainian has
_RU_ONLY = re.compile("[\u044b\u044d\u044a\u0451\u042b\u042d\u042a\u0401]")      # letters only Russian has
_LATIN = re.compile("[A-Za-z\u00c0-\u024f]")


def prose(text):
    """The text with code, links, paths, identifiers, numbers and mentions removed. Linear in the length: a token-level filter
    (an earlier per-position regex took seconds to minutes on one long token without spaces, inside the reply hook)."""
    text = _INLINE.sub(" ", _FENCE.sub(" ", (text or "")[:MAX_CHARS]))
    return " ".join(w for w in text.split() if not (len(w) > MAX_WORD and w.isascii()) and w[0] not in "@#" and not _NOT_PROSE.search(w))


def detect(text):
    """The language of `text` (see the module docstring) or None. Pure: no I/O, no model."""
    t = prose(text)
    cyr, lat = len(_CYR.findall(t)), len(_LATIN.findall(t))
    other = {k: len(r.findall(t)) for k, r in _SCRIPT_RE.items()}
    total = cyr + lat + sum(other.values())
    if total < MIN_LETTERS:
        return None
    top_script, top_n = max(other.items(), key=lambda kv: kv[1])
    if top_n / total >= 0.3:
        return top_script
    if cyr / total >= 0.5:
        return "uk" if len(_UK_ONLY.findall(t)) >= 3 and not _RU_ONLY.search(t) else "ru"
    if lat / total < 0.9:
        return None                                      # a real mixture of scripts: not one language
    words = [w.lower().replace("’", "'") for w in _WORD.findall(t)]
    if not words:
        return None
    scores = sorted(((sum(1 for w in words if w in s), k) for k, s in STOP.items()), reverse=True)
    (s1, lang), (s2, _) = scores[0], scores[1]
    if s1 < MIN_HITS or s1 / len(words) < MIN_RATIO or s1 < 2 * s2 + 1:
        return None
    return lang


def _file_lang(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        v = d.get("lang") if isinstance(d, dict) else None
        return v if isinstance(v, str) else None
    except (OSError, ValueError):
        return None


def expected(prefs=None, gateways=None):
    """"es", "ru" or "en" when the person chose one (/settings language) or the stack sets one; None for "auto" or nothing."""
    chosen = _file_lang(prefs or os.environ.get("AIBRIDGE_PREFS", "/workdir/.prefs.json"))
    if chosen == "auto":
        return None
    if chosen in OWN:
        return chosen
    stack = _file_lang(gateways or os.environ.get("GATEWAYS_CONFIG", "/etc/aibridge/gateways.json"))
    return stack if stack in OWN else None


def slip(text, exp):
    """The wrong language `text` is in, or None (right language, not sure, too short). See the module docstring for auto mode."""
    got = detect(text)
    if got is None:
        return None
    if exp:
        return None if got == exp else got
    return None if got in OWN else got


TAG = re.compile(r"\[reply in (?:Spanish|Russian|English)\]")

# A picture sent with no words: Hermes writes its own English caption, "What do you see in this image?" (agent/image_routing.py), and
# in auto mode ("the language the person writes in") the model took that for the person's language: a person who
# writes Russian sends a screenshot alone and gets the answer in English.
DEFAULT_CAPTION = "What do you see in this image?"
# Since patches/image_default_caption.py Hermes writes this note instead; stored histories still hold the question above.
AUTO_NOTE = ("[Automatic note, not written by the person: they sent only a picture. Respond about what it shows, "
             "in the language of their earlier messages.]")
_BRACKETS = re.compile(r"\[[^\]]*\]")


def caption_only(text):
    """True when the message is Hermes's automatic picture caption and nothing the person typed (stamps, image hints, tags and our
    own reply-language line do not count)."""
    t = (text or "").strip()
    note = next((c for c in (AUTO_NOTE, DEFAULT_CAPTION) if c in t), None)
    if note is None:
        return False
    before, after = t.split(note, 1)
    after = re.sub(r"Reply language:.*", "", after, flags=re.S)
    return not re.search(r"\w", _BRACKETS.sub(" ", before + " " + after))


def person_lang(texts):
    """"es", "ru" or "en" from the person's earlier messages (newest last; captions and bracketed hints left out), else None. Short
    messages are often too short for detect(): then a clear majority of Cyrillic letters says Russian."""
    joined = " ".join(_BRACKETS.sub(" ", t) for t in (texts or [])[-6:] if isinstance(t, str) and t.strip() and not caption_only(t))
    got = detect(joined)
    if got in OWN:
        return got
    letters = re.findall(r"[^\W\d_]", joined)
    cyr = sum(1 for ch in letters if "\u0400" <= ch <= "\u04ff")
    return "ru" if len(letters) >= 3 and cyr * 2 > len(letters) else None

# The register of a Spanish speaker: Rioplatense voseo or tuteo. Answers can mix both
# in one reply. Only forms that differ between the two count, accented or typed without the accent where the spelling still differs; forms
# both share never decide. A message with no clear form keeps the session's last register (register()). The forms are data of the Spanish
# pack, and so are the examples the instruction to the model names.
_ES = L.data(AREA, "es")
_VOS = re.compile(_ES.get("voseo_forms") or "(?!)", re.I)
_TU = re.compile(_ES.get("tu_forms") or "(?!)", re.I)
REGISTER_LINE = ("Register: this person writes Rioplatense Spanish with voseo. In Spanish use vos forms all through the reply ("
                 f'{_ES.get("vos_examples", "")}), never {_ES.get("tu_name", "tu")} forms ({_ES.get("tu_examples", "")}).')


def register(text, prev=None):
    """"vos" or "tu" when the message clearly uses one more than the other, else `prev` (the session's last clear register)."""
    t = TAG.sub("", text or "")
    v, u = len(_VOS.findall(t)), len(_TU.findall(t))
    return "vos" if v > u else "tu" if u > v else prev


def guard_line(exp, user_message="", slipped=None, reg=None, earlier=None):
    """The instruction for this turn. With a chosen language and the message already carrying its `[reply in X]` tag (Hermes's messaging
    gateway and the router add it) the standing line is skipped; after a reply in a wrong language one correction is added. With reg
    "vos" and Spanish possible (chosen, or no choice) the voseo line goes last. '' = nothing."""
    parts = []
    if exp:
        if not TAG.search(user_message or ""):
            n = NAMES[exp]
            parts.append(f"Reply language: {n}. Write this whole reply in {n}, whatever language the message, the tool output or your "
                         "notes are in, unless the person asks for another language.")
    elif caption_only(user_message):
        n = NAMES.get(earlier) if earlier in OWN else None
        parts.append("Reply language: " + (f"{n}. " if n else "") + "The person sent only a picture: the text that came with it is an "
                     "automatic caption, not their words, so it says nothing about their language. "
                     + (f"Write this reply in {n}, the language of their earlier messages." if n else
                        "Write this reply in the language of their earlier messages (Spanish, Russian or English), not in English because "
                        "of the caption."))
    else:
        parts.append("Reply language: only Spanish, Russian or English, the language the person writes in (an automatic notice such as "
                     "\"[IMPORTANT: Background process ...\" is not the person), unless they asked for one. Do not drift into French, Portuguese or any other language on your own.")
    if slipped:
        want = NAMES[exp] if exp else "the person's language (Spanish, Russian or English)"
        parts.append(f"Your last reply was in {NAMES.get(slipped, slipped)}: write this one in {want}, unless the person asked for "
                     "another language.")
    if reg == "vos" and exp in (None, "es"):
        parts.append(REGISTER_LINE)
    return " ".join(parts)


# ---- the counter: one early-alert line, the same shape router.signal writes (categories and small enums, never text)
SIGNALS = os.environ.get("ROUTER_EARLY_SIGNALS", "/workdir/.early-signals.jsonl")
_SIG_SRC = "plugin"
_SIG_CATS = frozenset(("wrong_lang", "fake_work"))
_SIG_K = re.compile(r"^[a-z0-9_]{1,16}$")
_SIG_MAX_BYTES = 200_000
_SIG_PER_MIN = 40
_SIG_RECENT = []


def early_signal(cat, n=1, **small):
    """Append {"ts","cat","n"[,"k"][,"v"],"src"} to SIGNALS (O_NOFOLLOW + O_APPEND, one small write). True when a line was written;
    never raises. A copy of router.signal; early_signals_selftest.py checks that it behaves alike."""
    try:
        now = time.time()
        _SIG_RECENT[:] = [t for t in _SIG_RECENT if now - t < 60]
        if cat not in _SIG_CATS or len(_SIG_RECENT) >= _SIG_PER_MIN:
            return False
        rec = {"ts": int(now), "cat": cat, "n": max(1, min(int(n), 20))}
        if isinstance(small.get("k"), str) and _SIG_K.match(small["k"]):
            rec["k"] = small["k"]
        if isinstance(small.get("v"), int) and not isinstance(small["v"], bool) and 0 <= small["v"] <= 1_000_000:
            rec["v"] = small["v"]
        rec["src"] = _SIG_SRC
        try:
            if os.lstat(SIGNALS).st_size > _SIG_MAX_BYTES:
                os.replace(SIGNALS, SIGNALS[:-6] + ".1.jsonl")
        except OSError:
            pass
        fd = os.open(SIGNALS, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
        try:
            os.fchmod(fd, 0o644)
            os.write(fd, (json.dumps(rec, separators=(",", ":")) + "\n").encode())
        finally:
            os.close(fd)
        _SIG_RECENT.append(now)
        return True
    except Exception:
        return False
