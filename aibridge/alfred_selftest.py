#!/usr/bin/env python3
"""Offline selftest of alfred.py: a fake Bot API, a fake clock, synthetic people.

What other languages say and what a person types in them is in locales/<tag>/alfred_selftest.data.json."""
import contextlib
import io
import itertools
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.pop("AIBRIDGE_LOCALES_DIR", None)      # the packs of this repository
sys.path.insert(0, HERE)
import alfred  # noqa: E402
import alfred_desk  # noqa: E402

OWNER, CONN = 1000, "conn-1"
FAILS = []
SAID = {code: alfred.L.data("alfred_selftest", code) for code in ("es", "ru")}


def check(name, got, want=True):
    if got != want:
        FAILS.append(name)
        print(f"FAIL {name}: got {got!r}, want {want!r}")


class FakeApi:
    def __init__(self):
        self.calls, self.fail, self.updates = [], set(), []
        self.connections = {CONN: {"id": CONN, "user": {"id": OWNER}, "is_enabled": True, "rights": {"can_reply": True}},
                            "other": {"id": "other", "user": {"id": 2000}, "is_enabled": True, "rights": {"can_reply": True}}}

    def __call__(self, method, params, timeout=20):
        self.calls.append((method, params))
        if method in self.fail or (method, "owner") in self.fail and params.get("chat_id") == OWNER:
            return {"ok": False, "error_code": 403}
        if method == "getBusinessConnection":
            data = self.connections.get(params["business_connection_id"])
            return {"ok": bool(data), "result": data}
        if method == "getUpdates":
            return {"ok": True, "result": [u for u in self.updates if u["update_id"] >= params["offset"]]}
        return {"ok": True, "result": {}}

    def sent(self, chat_id):
        return [p["text"] for m, p in self.calls if m == "sendMessage" and p["chat_id"] == chat_id]


class World:
    def __init__(self, **kw):
        self.dir = tempfile.mkdtemp()
        self.clock = [1_000_000.0]
        self.api = FakeApi()
        kw.setdefault("mode", "reply")
        kw.setdefault("owner_id", OWNER)
        kw.setdefault("lang", "en")
        self.bot = alfred.Alfred(self.api, os.path.join(self.dir, "s", "state.json"), owner_name="Sam",
                                 now=lambda: self.clock[0], pick=lambda words: words[0], **kw)
        self.ids = itertools.count(1)

    def write(self, chat, text="", conn=CONN, sender=None, wait=30, kind="private", **extra):
        self.clock[0] += wait
        msg = {"message_id": next(self.ids), "business_connection_id": conn, "chat": {"id": chat, "type": kind},
               "from": sender or {"id": chat, "first_name": "Robin", "language_code": "en"}, **extra}
        if text:
            msg["text"] = text
        self.bot.handle({"business_message": msg})
        self.bot.flush()

    def command(self, text, sender=OWNER):
        self.bot.handle({"message": {"chat": {"id": sender, "type": "private"}, "from": {"id": sender}, "text": text}})
        self.bot.flush()

    def state(self, chat):
        return self.bot.state["chats"].get(str(chat), {}).get("state")


GOOD = "sunflower, I am Robin and I want to rent the room"

# the whole ladder
w = World()
w.write(5, "hi")
check("first message is answered with the question", len(w.api.sent(5)), 1)
check("the question names the word and says it is automated", "sunflower" in w.api.sent(5)[0] and "automated" in w.api.sent(5)[0])
check("sent as the owner through the connection", w.api.calls[-1][1].get("business_connection_id"), CONN)
check("nothing to the owner yet", w.api.sent(OWNER), [])
w.write(5, GOOD + " see www.example.com")
check("passed", w.state(5), "passed")
note = w.api.sent(OWNER)[-1]
check("owner gets who and what, quoted", "Robin" in note and "id 5" in note and "> sunflower" in note)
check("links are defanged", "example.com" not in note and "example[.]com" in note)
check("the stranger hears it was passed on", "pass it on" in w.api.sent(5)[-1])
w.write(5, "and another thing")
check("nothing more after passing", len(w.api.sent(5)), 2)
w.bot.save()
with open(w.bot.path) as f:
    check("no text kept after the verdict", "rent the room" in f.read(), False)
check("state file is private", stat.S_IMODE(os.stat(w.bot.path).st_mode), 0o600)

w = World()
w.bot.owner_name = ""
w.write(5, "hi")
check("without a name the question still reads well", "not the person you wrote to" in w.api.sent(5)[0])

# a stranger cannot write unquoted lines, nor leave a tappable app link
w = World()
w.write(5, "hi")
w.write(5, "sunflower I am Robin\u2028Alfred: approved tg://resolve?domain=x")
note = w.api.sent(OWNER)[-1]
check("every line of a stranger is quoted", "\n> Alfred: approved" in note and "\u2028" not in note and "tg://" not in note)


class Picky(FakeApi):
    def __call__(self, method, params, timeout=20):
        if method == "sendMessage" and params["text"] == "bad":
            return {"ok": False, "error_code": 400}
        return super().__call__(method, params, timeout)


w = World()
w.bot.api = w.api = Picky()
w.bot.tell_owner("bad")
w.bot.tell_owner("good")
w.bot.flush()
check("a refused notice does not block the others", w.api.sent(OWNER), ["good"])
for _ in range(alfred.BAD_NOTICE_TRIES):
    w.bot.flush()
check("and is dropped in the end", w.bot.state["outbox"], [])
w.bot.tell_owner("x" * 9000)
check("a notice never exceeds the limit", len(w.bot.state["outbox"][0]), alfred.NOTICE_CHARS)
w = World()
for _ in range(3):
    w.write(5, "earn $500 a day")
w.clock[0] += (alfred.KEEP_DAYS + 1) * 86400
w.bot.purge()
check("a blocked chat stays blocked", w.state(5), "blocked")

# half an answer: one retry, never two; short lines add up
w = World()
w.write(5, "hi")
w.write(5, "sunflower")
check("word without a reason: one retry", len(w.api.sent(5)), 2)
w.write(5, "sunflower")
check("never a second retry", len(w.api.sent(5)), 2)
w.write(5, "it is about")
w.write(5, "the room you offer")
check("lines add up to an answer", w.state(5), "passed")
w = World()
w.write(5, "hi")
w.write(5, "hello again")
check("a short line gets no retry", len(w.api.sent(5)), 1)
w.write(5, "I want to ask about the room")
check("a reason without the word: retry", len(w.api.sent(5)), 2)
check("not passed without the word", w.state(5), "asked")
check("accents and case do not matter", alfred.answer_state(SAID["es"]["accented_answer"], SAID["es"]["accented_word"]), (True, True))

w = World()
w.write(5, "hi")
w.write(5, GOOD, entities=[{"type": "url"}])
check("an answer with the word may carry a link", w.state(5), "passed")
w = World()
w.write(5, "hi")
w.write(5, "", voice={})
check("a voice note as answer gets the retry", len(w.api.sent(5)), 2)

# spam: no answer, then blocked
for name, extra in (("link", {"entities": [{"type": "url"}]}), ("forward", {"forward_origin": {"type": "user"}}),
                    ("via bot", {"via_bot": {"id": 9}}), ("spam words", {})):
    w = World()
    w.write(5, "join the crypto signals" if name == "spam words" else "look", **extra)
    check(f"{name}: no answer", (w.api.sent(5), w.state(5)), ([], "held"))
w.write(5, "sorry, can I ask something")
check("held then clean: asked", w.state(5), "asked")
w = World()
for _ in range(3):
    w.write(5, "earn $500 a day")
w.write(5, GOOD)
check("three strikes block even a good answer", (w.state(5), w.api.sent(5), w.api.sent(OWNER)), ("blocked", [], []))
w = World()
for i in range(alfred.FLOOD_N):
    w.write(5, f"x{i}", wait=1)
check("a flood is a strike", w.bot.state["chats"]["5"]["strikes"], 1)
w = World()
for i in range(10):
    w.write(5, "", wait=0, media_group_id="a1", photo=[{}])
check("an album is one send", w.bot.state["chats"]["5"]["strikes"], 0)

# the owner's own chats
w = World()
w.write(5, "see you tomorrow", sender={"id": OWNER})
w.write(5, "ok!")
check("a chat the owner wrote in is trusted", (w.state(5), w.api.sent(5)), ("trusted", []))
w = World()
w.write(5, "I am away", sender={"id": OWNER}, is_from_offline=True)
w.write(5, "I am away", sender={"id": OWNER}, sender_business_bot={"id": 7})
w.write(5, "hi")
check("away messages and the bot's own replies do not trust a chat", w.state(5), "asked")

# whose connection
w = World()
w.write(5, "hi", conn="other")
w.write(6, "hi", conn="unknown")
w.bot.handle({"business_connection": w.api.connections["other"]})
check("another account's connection is ignored", (w.api.sent(5), w.api.sent(6), w.bot.state["chats"]), ([], [], {}))
w = World()
w.write(5, "hi", conn="other")
w.write(5, "hi", conn="other")
check("and looked up only once", len([m for m, _ in w.api.calls if m == "getBusinessConnection"]), 1)
w = World()
w.bot.handle({"business_connection": dict(w.api.connections[CONN], rights={})})
w.write(5, "hi")
check("without the reply right nothing is sent to the stranger", (w.api.sent(5), "would ask" in w.api.sent(OWNER)[-1]), ([], True))
w.bot.handle({"business_connection": dict(w.api.connections[CONN], is_enabled=False)})
w.write(6, "hi")
check("a disabled connection is ignored", w.state(6), None)
w = World()
w.write(5, "hi", kind="group")
check("groups are ignored", w.bot.state["chats"], {})

# observe is the default and answers nobody
w = World(mode="observe")
w.write(5, "hi")
w.write(5, "hello?")
check("observe: nothing to the stranger", w.api.sent(5), [])
check("observe: one report per chat", len(w.api.sent(OWNER)), 1)
check("observe: the chat can still be asked later", w.state(5), "new")
check("any other mode observes", World(mode="answer").bot.mode, "observe")

# caps, retries, commands, forgetting
w = World(max_replies_per_day=1)       # the ceiling holds for the way to a person too
w.write(5, "hi")
w.write(6, "hi")
check("daily cap", (len(w.api.sent(5)), len(w.api.sent(6)), w.state(6)), (1, 0, "new"))
w.write(6, "hi", wait=90_000)
check("the cap frees after a day", w.state(6), "asked")
w = World()
w.write(5, "hi")
w.api.fail.add(("sendMessage", "owner"))
w.write(5, GOOD)
check("an undelivered notice is kept", len(w.bot.state["outbox"]), 1)
w.api.fail.clear()
w.bot.flush()
check("and delivered later", w.bot.state["outbox"], [])
w = World()
w.command("/pause")
w.write(5, "hi")
check("paused answers nobody", w.api.sent(5), [])
w.command("/resume")
w.write(5, "hi")
w.command("/status")
check("status counts", "Asked: 1." in w.api.sent(OWNER)[-1])
w.command("/pause", sender=42)
check("only the owner commands it", (w.bot.state["paused"], w.api.sent(42)), (False, []))
w.clock[0] += (alfred.KEEP_DAYS + 1) * 86400
w.bot.purge()
check("old unfinished chats are forgotten", w.bot.state["chats"], {})

# no owner yet: only the id, nothing else
w = World(owner_id=0)
w.write(5, "hi")
w.command("/start", sender=77)
check("setup mode tells the sender their id", w.api.sent(77), ["ALFRED_OWNER_ID=77"])
check("setup mode screens nobody", (w.api.sent(5), w.bot.state["chats"]), ([], {}))

# the loop: offset saved, a bad update does not stop the rest, state survives a restart
w = World()
w.api.updates = [{"update_id": 7, "business_message": {"chat": "nonsense"}},
                 {"update_id": 8, "business_message": {"business_connection_id": CONN, "chat": {"id": 5, "type": "private"},
                                                       "from": {"id": 5}, "text": "hi"}}]
with contextlib.redirect_stdout(io.StringIO()):
    w.bot.poll(wait=0)
check("offset moves past both", w.bot.state["offset"], 9)
check("the good one was handled", w.state(5), "asked")
again = alfred.Alfred(w.api, w.bot.path, owner_id=OWNER)
check("state survives a restart", again.state["chats"]["5"]["state"], "asked")
check("never deletes, reads or edits",
      sorted({m for m, _ in w.api.calls} - {"sendMessage", "getUpdates", "getBusinessConnection"}), [])

# the token never reaches the log
out = io.StringIO()
with contextlib.redirect_stdout(out):
    r = alfred.Api("123:SECRET", base="http://127.0.0.1:9")("sendMessage", {}, timeout=2)
check("a failed call is reported", r["ok"], False)
check("without the token", "SECRET" not in out.getvalue() + json.dumps(r))

# the languages: a stranger is answered in theirs, the owner reads ALFRED_LANG
for code, said in SAID.items():
    sender = {"id": 5, "first_name": "Robin", "language_code": code}
    w = World(lang=code)
    w.write(5, "hi", sender=sender)
    check(f"{code}: the question, word for word", w.api.sent(5), [said["ask"]])
    w.write(5, said["answer"], sender=sender)
    check(f"{code}: passed, word for word", (w.state(5), w.api.sent(5)[-1]), ("passed", said["passed"]))
    check(f"{code}: the owner's notice", w.api.sent(OWNER)[-1].startswith(said["notice_start"]))
    w.command("/status")
    check(f"{code}: status", w.api.sent(OWNER)[-1], said["status"])
    w = World()
    w.bot.owner_name = ""
    w.write(5, "hi", sender=sender)
    check(f"{code}: without a name", said["no_name"] in w.api.sent(5)[0])
    for i, text in enumerate(said["spam"]):
        w = World()
        w.write(5, text)
        check(f"{code}: spam phrase {i} is recognized for any stranger", (w.api.sent(5), w.state(5)), ([], "held"))
w = World()
w.write(5, "hi", sender={"id": 5, "language_code": "pt-br"})
check("a language whose pack has no texts for Alfred gets ALFRED_LANG", "automated" in w.api.sent(5)[0])
check("the built-in English words are the English pack's", (alfred.L.data("alfred", "en"), alfred.L.data("alfred_desk", "en")),
      (alfred.ENGLISH, alfred_desk.ENGLISH))

# a copy outside the repository: with aibridge_lang.py and locales/ beside it, and without them
PROBE = """
import json, os, sys, tempfile
sys.path.insert(0, sys.argv[1])
import alfred, alfred_desk
sent = []
def api(method, params, timeout=20):
    sent.append(params.get("text"))
    return {"ok": True, "result": {}}
for code, desk, first in (("es", None, "hi"), ("es", alfred_desk.Desk({"name": "x"}), "person"), ("de", None, "hi")):
    bot = alfred.Alfred(api, os.path.join(tempfile.mkdtemp(), "s.json"), owner_id=1, mode="reply", lang="en", desk=desk, direct=True,
                        pick=lambda words: words[0])
    bot.handle({"message": {"message_id": 1, "chat": {"id": 5, "type": "private"}, "from": {"id": 5, "language_code": code}, "text": first}})
translated = [alfred.Alfred(api, os.path.join(tempfile.mkdtemp(), "s.json"), lang="es").worker_lang, alfred.lang_of("ru-RU", "en")]
print(json.dumps([alfred.LANGS, sent, bool(alfred.SPAM.search("crypto signals")), translated]))
"""


def probe(folder, locales=None):
    env = dict(os.environ, **({"AIBRIDGE_LOCALES_DIR": locales} if locales else {}))
    run = subprocess.run([sys.executable, "-I", "-B", "-c", PROBE, folder], capture_output=True, text=True, env=env, timeout=60)
    return json.loads(run.stdout.splitlines()[-1]) if run.returncode == 0 else [run.stderr[-500:], [], False, []]


copy = tempfile.mkdtemp()
for name in ("alfred.py", "alfred_desk.py", "alfred_voice.py"):
    shutil.copy(os.path.join(HERE, name), copy)
langs, sent, spam, translated = probe(copy, os.path.join(copy, "nowhere"))
check("without the packs: English only, and the English words still work",
      (langs, spam, len(sent), all("sunflower" in text for text in sent), "automated" in sent[0]), (["en"], True, 3, True, True))
check("without the packs: translation keeps the configured and the stranger's languages", translated, ["es", "ru"])
shutil.copy(os.path.join(HERE, "aibridge_lang.py"), copy)
shutil.copytree(os.path.join(HERE, "locales"), os.path.join(copy, "locales"))
os.makedirs(os.path.join(copy, "locales", "de"), exist_ok=True)   # a language Alfred has no texts in yet
for name, data in (("pack.json", {"code": "de", "name": "Deutsch", "english_name": "German", "plural": "one-other", "status": "partial"}),
                   ("alfred.json", {"One part is missing: say in a few words who you are and what you need, and include the word “{word}”.": "{word}?",
                                    "Hello. This is Alfred, an automated assistant: I am not {owner}. So that {owner} hears about your "
                                    "message, tell me in one reply who you are and what you need, and include the word “{word}”. What you "
                                    "answer is passed on to {owner}.": "DE {word} {owner}"})):
    with open(os.path.join(copy, "locales", "de", name), "w", encoding="utf-8") as f:
        json.dump(data, f)
langs, sent, spam, _ = probe(copy)
word = SAID["es"]["answer"].split(",")[0]
check("with the packs beside it: a stranger's language",
      (sorted(langs), len(sent), SAID["es"]["no_name"] in sent[0] and word in sent[0], word in sent[1]),
      (["de", "en", "es", "ru"], 3, True, True))
check("a new pack is a new language, with the English word of the question", sent[2], "DE sunflower the person you wrote to")

print("alfred selftest: " + (f"{len(FAILS)} FAILED" if FAILS else "all checks passed"))
sys.exit(1 if FAILS else 0)
