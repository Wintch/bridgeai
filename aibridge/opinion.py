#!/usr/bin/env python3
"""opinion: what the person tells the system to improve it, and what they let the administrator look at.

  opinion TEXT...                 a note for the administrator, who reads it to improve the assistant
  opinion private TEXT...         a note only kept in the person's own space; nothing here reads it
  opinion data                    show what the person shares                                         (compartir: the older name)
  opinion data none|usage|all     change it                                                           (nada|uso|todo, the stored values, work too)

Installed in the image as /usr/local/bin/opinion; the /feedback and /settings slash commands (aibridge-controls plugin), the older /opinion and /compartir,
and the agent call the same code. The words for "private", "data", "note" and each level of every installed language are accepted everywhere
(locales/<tag>/opinion.data.json); the answer is in the person's language (locales/README.md; English when there is none). State lives in /workdir
(the person's folder, outside the image):
  .opiniones.jsonl            notes for the administrator (ops/opiniones.py lists them)
  .opiniones-privadas.jsonl   private notes (no tool of ours reads this file)
  .compartir.json             {"level": "nada"|"uso"|"todo", "ts": ...}; no file means "uso". The stored values never change: ops tools read them.

Levels, the same wording in the manual (locales/*/manual.md):
  nada (none)    the administrator does not review how the person uses it, not even counts (the technical records the server needs stay, no conversation text)
  uso (usage)    (default) which tools were used, how many times, errors, timings, which model answered; never message text or file contents
  todo (all)     the administrator may read the conversation, only to improve the assistant; keys and long secret-like strings are masked
ops/chat_review.py and ops/stack_usage.sh read .compartir.json and refuse what the level does not allow.
A key pasted into a note is masked before it is written, and the person is told.
"""
import importlib.util
import json
import os
import re
import sys
import time


def _lang_module():
    """aibridge_lang.py: beside this file (the repo), else where the image installs it."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "aibridge_lang.py"), "/usr/local/lib/aibridge/aibridge_lang.py"):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise SystemExit("opinion: aibridge_lang.py is not installed")


L = _lang_module()

DIR = os.environ.get("AIBRIDGE_OPINION_DIR", "/workdir")
PREFS = os.environ.get("AIBRIDGE_PREFS", "/workdir/.prefs.json")
LEVELS = ("nada", "uso", "todo")
# Stored level -> the word that shows it (messages) and the key of the words a person types for it (locales/<tag>/opinion.data.json).
SHOWN = {"nada": L.markc("sharing level", "none"), "uso": L.markc("sharing level", "usage"), "todo": L.markc("sharing level", "all")}
TYPED = {"nada": "level_none", "uso": "level_usage", "todo": "level_all"}
DEFAULT_LEVEL = "uso"
MAX_CHARS = 2000
KEY = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|nvapi-[A-Za-z0-9_-]{8,}|gsk_[A-Za-z0-9]{8,}|AIza[0-9A-Za-z_-]{20,}|thk_[A-Za-z0-9_-]{16,}|[A-Za-z0-9_-]{40,})")

TXT = {   # what the person reads, in their language (locales/)
    "empty": L.mark("Write your opinion after the command. For example: /feedback I liked how fast it answers.\n"
                    "If you want it to stay only with you: /feedback private TEXT.\n"
                    "To choose how much the administrator may review: /feedback data none, usage or all."),
    "sent": L.mark("Noted. The administrator will read it to improve the assistant. Thank you."),
    "private": L.mark("Noted in your own space. Nobody reads it: it is only yours."),
    "masked": L.mark("Careful: something looked like a key and I blanked it before saving. Keys do not go in the chat."),
    "level": L.mark("What you share: {lvl}. {what}\n"
                    "To change it: /feedback data none, /feedback data usage or /feedback data all."),
    "set": L.mark("Done, you now share: {lvl}. {what}"),
    "bad": L.mark("I did not understand. The levels are: none, usage, all. Try /feedback data usage.\n"
                  'If you meant a note that starts with "data", write /feedback note data ...'),
    "note": L.mark("The administrator runs the server: this is an agreement about what he looks at, not a technical barrier."),
    "failed": L.mark("I could not save the note ({error})."),
}
WHAT = {   # what each sharing level lets the administrator see
    "nada": L.mark("The administrator does not review how you use me, not even counts. "
                   "The server keeps the technical records it needs to run, with no conversation text."),
    "uso": L.mark("The administrator may see which tools I used, how many times, errors, timings and which model answered. "
                  "Never the text of your messages or the content of your files."),
    "todo": L.mark("The administrator may read the conversation, only to improve the assistant. Keys and long secret-like strings are blanked."),
}


def lang():
    return L.for_person(None, PREFS)


def typed(key):
    """The words a person may type for `key`, in every installed language."""
    return L.words("opinion", key)


def level_of(word):
    """The stored level a typed word means, else None."""
    return next((lvl for lvl, key in TYPED.items() if word in typed(key)), None)


def level():
    """The person's sharing level; "uso" when nothing was chosen or the file is unreadable."""
    try:
        v = json.load(open(os.path.join(DIR, ".compartir.json"))).get("level")
    except (OSError, ValueError, AttributeError):
        return DEFAULT_LEVEL
    return v if v in LEVELS else DEFAULT_LEVEL


def set_level(new):
    path = os.path.join(DIR, ".compartir.json")
    with open(path + ".tmp", "w") as f:
        json.dump({"level": new, "ts": int(time.time())}, f)
    os.replace(path + ".tmp", path)


def clean(text):
    """The note as it will be stored: control characters out, secret-like strings blanked, length capped. Returns (text, masked)."""
    text = "".join(c for c in text if c == "\n" or c >= " ").strip()[:MAX_CHARS]
    out = KEY.sub(L.tr("[redacted]", lang()), text)
    return out, out != text


def write_note(text, private):
    text, masked = clean(text)
    name = ".opiniones-privadas.jsonl" if private else ".opiniones.jsonl"
    rec = {"ts": int(time.time()), "when": time.strftime("%Y-%m-%d %H:%M"), "lang": lang(), "level": level(), "text": text}
    path = os.path.join(DIR, name)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    # The gateway runs with umask 077, so the file would be root-only and ops/opiniones.py (the administrator's own account) could not read the
    # notes meant for him (it listed 0 notes). Those are 0644; the private ones stay 0600.
    try:
        os.chmod(path, 0o600 if private else 0o644)
    except OSError:
        pass
    return masked


def say_level(key):
    code, lvl = lang(), level()
    shown = L.trc("sharing level", SHOWN[lvl], code)
    return L.tr(TXT[key], code, lvl=shown, what=L.tr(WHAT[lvl], code)) + "\n" + L.tr(TXT["note"], code)


def main(argv):
    code = lang()
    if not argv:
        print(L.tr(TXT["empty"], code) + "\n\n" + say_level("level"))
        return 2
    head = argv[0].lower()
    # The level command. A privacy setting must never turn into a public note by a typo: `compartir` is always strict; `data` and its
    # synonyms are strict with one more word (a level or an error, never a note) and with none (show the level); with three or more words the
    # text is a note unless its first word is a level word (then it is ambiguous, so it is refused and explained).
    if head == "compartir" or head in typed("data"):
        n = len(argv)
        second = argv[1].lower() if n > 1 else ""
        level_form = head == "compartir" or n <= 2 or level_of(second) is not None
        if level_form:
            if n == 1:
                print(say_level("level"))
                return 0
            new = level_of(second)
            if new is None or n > 2:
                print(L.tr(TXT["bad"], code))
                return 2
            set_level(new)
            print(say_level("set"))
            return 0
    private = head in typed("private")
    words = argv[1:] if (private or head in typed("note")) else argv
    text = " ".join(words).strip()
    if not text:
        print(L.tr(TXT["empty"], code))
        return 2
    try:
        masked = write_note(text, private)
    except OSError as exc:
        print(L.tr(TXT["failed"], code, error=exc))
        return 1
    print(L.tr(TXT["private" if private else "sent"], code) + ("\n" + L.tr(TXT["masked"], code) if masked else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
