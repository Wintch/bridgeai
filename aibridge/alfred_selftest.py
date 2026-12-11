#!/usr/bin/env python3
"""Offline selftest of alfred.py: a fake Bot API, a fake clock, synthetic people."""
import contextlib
import io
import itertools
import json
import os
import stat
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alfred  # noqa: E402

OWNER, CONN = 1000, "conn-1"
FAILS = []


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
        self.bot = alfred.Alfred(self.api, os.path.join(self.dir, "s", "state.json"), owner_name="Sam", lang="en",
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
check("accents and case do not matter", alfred.answer_state("La BRUJULA, soy Alex y quiero el cuarto", "brújula"), (True, True))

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

print("alfred selftest: " + (f"{len(FAILS)} FAILED" if FAILS else "all checks passed"))
sys.exit(1 if FAILS else 0)
