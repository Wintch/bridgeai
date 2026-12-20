#!/usr/bin/env python3
"""Offline selftest of Alfred's voice notes and translation: a fake Bot API, fake services, synthetic people.

What is typed, said and read in each language is in locales/<tag>/alfred_voice_selftest.data.json."""
import itertools
import json
import os
import sys
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ.pop("AIBRIDGE_LOCALES_DIR", None)      # the packs of this repository
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import alfred  # noqa: E402
import alfred_desk  # noqa: E402
import alfred_voice  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OWNER = 1000
FAILS = []
ES, RU = (alfred.L.data("alfred_voice_selftest", code) for code in ("es", "ru"))
# the desk's checks use a Spanish business: its words are matched the way a real one's are
BUSINESS = os.path.join(tempfile.mkdtemp(), "business.json")
with open(BUSINESS, "w", encoding="utf-8") as f:
    json.dump(alfred.L.data("alfred_desk_selftest", "es")["business"], f)


def check(name, got, want=True):
    if got != want:
        FAILS.append(name)
        print(f"FAIL {name}: got {got!r}, want {want!r}")


class FakeApi:
    def __init__(self):
        self.calls, self.files, self.fetched, self.voices, self.mid = [], {}, [], [], itertools.count(500)

    def __call__(self, method, params, timeout=20):
        self.calls.append((method, params))
        return {"ok": True, "result": {"message_id": next(self.mid)}}

    def download(self, file_id):
        self.fetched.append(file_id)
        return self.files.get(file_id)

    def send_voice(self, chat_id, audio):
        self.voices.append((chat_id, audio))
        return {"ok": True, "result": {"message_id": next(self.mid)}}

    def sent(self, chat_id):
        return [p["text"] for m, p in self.calls if m == "sendMessage" and p["chat_id"] == chat_id]

    def of(self, method):
        return [p for m, p in self.calls if m == method]


class FakeInterp:
    """A "voice note" is bytes "<lang>|<what is said>"; a translation is the text marked with its target."""
    stt_url = "x"

    def __init__(self):
        self.down, self.hints = set(), []

    def translate(self, text, target):
        return None if "llm" in self.down else f"[{target}] {text}"

    def transcribe(self, audio, hint=""):
        self.hints.append(hint)
        lang, _, text = audio.decode().partition("|")
        return None if "stt" in self.down else (text, lang)

    def speak(self, text):
        return None if "tts" in self.down else b"OGG " + text.encode()


class World:
    def __init__(self, worker="ru", desk=True, interp=True, direct=True, **kw):
        self.dir = tempfile.mkdtemp()
        self.clock = [1_000_000.0]
        self.api = FakeApi()
        self.interp = FakeInterp() if interp else None
        self.desk = alfred_desk.Desk.load(BUSINESS) if desk else None
        self.args = dict(owner_id=OWNER, owner_name="Sam", mode="reply", lang="es", direct=direct, desk=self.desk,
                         now=lambda: self.clock[0], pick=lambda words: words[0], interp=self.interp, worker_lang=worker,
                         max_replies_per_day=200, **kw)
        self.path = os.path.join(self.dir, "state.json")
        self.bot = alfred.Alfred(self.api, self.path, **self.args)
        self.ids = itertools.count(1)

    def _handle(self, msg):
        self.bot.handle({"message": msg})
        while not self.bot.flush():
            pass
        self.bot.flush()

    def write(self, chat, text="", lang="es", voice=None, seconds=5, wait=30, **extra):
        self.clock[0] += wait
        msg = {"message_id": next(self.ids), "chat": {"id": chat, "type": "private"},
               "from": {"id": chat, "first_name": "Robin", "language_code": lang}, **extra}
        if text:
            msg["text"] = text
        if voice is not None:
            fid = f"f{msg['message_id']}"
            self.api.files[fid] = voice.encode()
            msg["voice"] = {"file_id": fid, "duration": seconds}
        self._handle(msg)

    def owner(self, text="", reply_to=None, voice=None, from_bot=True):
        self.clock[0] += 30
        msg = {"message_id": next(self.ids), "chat": {"id": OWNER, "type": "private"}, "from": {"id": OWNER, "language_code": "es"}}
        if text:
            msg["text"] = text
        if voice is not None:
            self.api.files["w"] = voice.encode()
            msg["voice"] = {"file_id": "w", "duration": 5}
        if reply_to is not None:
            msg["reply_to_message"] = {"message_id": reply_to, "from": {"is_bot": from_bot}}
        self._handle(msg)

    def thread_of(self, chat):
        return max(int(m) for m, c in self.bot.state["threads"].items() if c == chat)

    def passed(self, chat, lang="es"):
        said = {"es": ES, "ru": RU}[lang]
        self.write(chat, said["talk_q"], lang=lang)
        self.write(chat, said["request"], lang=lang)


# a voice note is heard like a typed message
w = World()
w.write(5, voice="es|" + ES["area_q"])
check("the desk answers a spoken question", any(ES["item"] in t.lower() for t in w.api.sent(5)))
check("nothing relayed before the filter is passed", w.api.sent(OWNER), [])
w.write(6, voice="es|" + ES["spam"])
check("spam said aloud is still spam", w.bot.state["chats"]["6"]["strikes"], 1)
w.write(7, voice="es|" + ES["greeting"], seconds=alfred.VOICE_MAX_S + 1)
check("a long voice note is not downloaded", len(w.api.fetched), 2)
w.bot.state["voices"] = [w.clock[0]] * alfred.VOICE_ALL_CAP
w.write(8, voice="es|" + ES["greeting"])
check("the daily allowance stops the listening", len(w.api.fetched), 2)

# a Russian-speaking customer, a Spanish-speaking worker
w = World(worker="es")
w.passed(5, lang="ru")
w.write(5, voice="ru|" + RU["wall_wednesday"], lang="ru")
seen = w.api.sent(OWNER)
check("translated and original together", "[es] " + RU["wall_start"] in seen[-1] and "> " + RU["wall_start"] in seen[-1])
check("spoken to the worker in their language", w.api.voices[-1][0] == OWNER and w.api.voices[-1][1].startswith(b"OGG [es]"))
before = len(w.api.sent(5))
w.owner(ES["reply"], reply_to=w.thread_of(5))
check("the reply reaches the customer translated, and says so", w.api.sent(5)[before:], ["[ru] " + ES["reply"] + "\n" + RU["machine"]])
check("the worker is told what was sent, and back", "> [ru] " + ES["reply_start"] in w.api.sent(OWNER)[-1] and "> [es] [ru] " + ES["reply_start"] in w.api.sent(OWNER)[-1])
w.owner(voice="es|" + ES["spoken_reply"], reply_to=w.thread_of(5))
check("a spoken reply arrives as text and voice", w.api.sent(5)[-1].startswith("[ru] " + ES["spoken_reply"] + "\n") and w.api.voices[-1] == (5, ("OGG [ru] " + ES["spoken_reply"]).encode()))
again = alfred.Alfred(w.api, w.path, **w.args)
again.state.update(w.bot.state)
w.bot.save()
check("threads survive a restart", alfred.Alfred(w.api, w.path, **w.args).state["threads"], w.bot.state["threads"])

# what was typed in Cyrillic is remembered over the app's language
w = World(worker="es")
w.passed(5, lang="ru")
w.write(5, RU["good_day"], lang="en")
w.write(5, "ok", lang="en")
check("a Russian writer stays Russian", w.bot.state["chats"]["5"]["lang"], "ru")

# passing by voice
w = World(worker="ru")
w.write(5, ES["talk_q"])
w.write(5, voice="es|" + ES["request"])
check("the word can be said", w.bot.state["chats"]["5"]["state"], "passed")
check("the recogniser was told which word", w.interp.hints[-1], ES["word_hint"])
w2 = World()
w2.write(6, ES["talk_q"])
w2.write(6, voice="es|" + ES["misheard"])
w2.write(6, ES["word"])
check("a misheard word can be typed", w2.bot.state["chats"]["6"]["state"], "passed")
check("the first message is translated and spoken", any("[ru] " + ES["word"] in t for t in w.api.sent(OWNER)) and w.api.voices[-1][1].startswith(b"OGG [ru]"))

# same language: no translation, the note itself
w = World(worker="es")
w.passed(5)
w.write(5, voice="es|" + ES["arriving"])
check("same language is not translated", "[es]" not in w.api.sent(OWNER)[-1] and "> " + ES["arriving_start"] in w.api.sent(OWNER)[-1])
check("the original note is forwarded", w.api.of("sendVoice")[-1]["voice"].startswith("f"))
w.write(5, photo=[{"file_id": "p"}], caption="")
check("a photo is copied to the worker", w.api.of("copyMessage")[-1]["from_chat_id"], 5)
w.bot.state["paused"] = True
w.write(5, ES["still_waiting"])
check("a passed customer is relayed even while paused", "> " + ES["still_waiting"] in w.api.sent(OWNER)[-1])

# failures never lose a message
w = World(worker="ru")
w.passed(5)
w.interp.down = {"llm"}
w.write(5, ES["cannot_tomorrow"])
check("untranslated goes as it came, and says so", ES["cannot_tomorrow"] in w.api.sent(OWNER)[-1] and ES["not_translated"] in w.api.sent(OWNER)[-1])
before = len(w.api.sent(5))
w.owner(RU["fine"], reply_to=w.thread_of(5))
check("an untranslatable reply is not sent", len(w.api.sent(5)), before)
check("and the worker is told", w.api.sent(OWNER)[-1], ES["not_sent"])
w.interp.down = {"stt"}
w.write(5, voice="es|" + ES["greeting"])
check("an unheard note is forwarded", ES["not_heard"] in w.api.sent(OWNER)[-1] and bool(w.api.of("sendVoice")))
w.interp.down = {"tts"}
w.write(5, voice="es|" + ES["greeting_again"])
check("no audio is said, the text arrived", w.api.sent(OWNER)[-1] == ES["no_voice"] and "> [ru] " + ES["greeting_again"] in w.api.sent(OWNER)[-2])

# a reply that points nowhere is not read as a customer's message
w = World()
w.owner(ES["greeting"], reply_to=999)
check("unknown thread", w.api.sent(OWNER), [ES["unknown_thread"]])
check("no chat was opened", w.bot.state["chats"], {})

# off by default, and only in the bot's own chat
w = World(interp=False, desk=False)
w.write(5, ES["greeting"])
w.write(5, ES["request"])
check("passed as before", w.bot.state["chats"]["5"]["state"], "passed")
n = len(w.api.sent(OWNER))
w.write(5, ES["other"])
check("without translation nothing new is relayed", len(w.api.sent(OWNER)), n)
w = World(direct=False)
check("no relay for a connected account", w.bot.relaying, False)

# a language a pack adds that the translator does not know: the worker's language instead, never a failure
w = World(worker="es")
w.passed(5)
w.bot.state["chats"]["5"]["lang"] = "de"
w.owner(ES["reply"], reply_to=w.thread_of(5))
check("an unknown target language is not asked of the translator", w.api.sent(5)[-1], ES["reply"])
check("nor taken as the worker's language", World(worker="de").bot.worker_lang, "es")

# doubts about a translation, and the language of what was typed
check("a missing number", alfred_voice.doubts(ES["twenty_metres"], RU["metres"]), ["numbers"])
check("separators do not count", alfred_voice.doubts(ES["money"], RU["money"]), [])
check("much left out", alfred_voice.doubts(ES["injection"], RU["ok"]), ["short"])
check("cyrillic wins over the app's language", alfred_voice.spoken_language(RU["good_day"], "es"), "ru")
check("otherwise the default", alfred_voice.spoken_language("ok 15", "es"), "es")
check("the business words are a hint for the recogniser", "durlock" in alfred_desk.Desk.load(BUSINESS).vocabulary())

# the real clients against a local server
SEEN, ANSWERS = [], {}


class Handler(BaseHTTPRequestHandler):
    def reply(self, body):
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        SEEN.append((self.path, b"", ""))
        self.reply(b"AUDIO")

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        SEEN.append((self.path, data, self.headers["Content-Type"]))
        self.reply(ANSWERS.get(self.path.split("?")[0], b"{}"))

    def log_message(self, *a):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"
real = alfred_voice.Interpreter(base, base, base, vocabulary="drywall, roofing")


def chat(content, finish="stop"):
    return json.dumps({"choices": [{"finish_reason": finish, "message": {"content": content}}]}).encode()


ANSWERS["/v1/chat/completions"] = chat("<msg>" + RU["hello"] + "</msg>")
check("translation, tags removed", real.translate(ES["tag_attack"], "ru"), RU["hello"])
messages = json.loads(SEEN[-1][1])["messages"]
check("the text is wrapped and cannot close the wrapping", messages[1]["content"].count("</msg>"), 1)
check("the instruction says it is not an order", "not to you" in messages[0]["content"] and "Russian" in messages[0]["content"])
ANSWERS["/v1/chat/completions"] = chat("half", "length")
check("a cut translation is no translation", real.translate(ES["greeting"], "ru"), None)
ANSWERS["/transcribe"] = json.dumps({"text": " " + ES["greeting"] + " ", "language": "es"}).encode()
check("speech in", real.transcribe(b"x"), (ES["greeting"], "es"))
check("with the vocabulary", "prompt=drywall" in SEEN[-1][0])
real.transcribe(b"x", ES["word_hint"])
check("the hint goes ahead of it", "prompt=" + urllib.parse.quote_plus(ES["word_hint"] + " drywall") in SEEN[-1][0])
ANSWERS["/v1/audio/speech"] = b"OggS"
check("speech out", real.speak(ES["greeting"]), b"OggS")
check("a service that is not there", alfred_voice.Interpreter("http://127.0.0.1:9").translate(ES["greeting"], "ru"), None)

api = alfred.Api("TOKEN", base)
ANSWERS["/botTOKEN/getFile"] = json.dumps({"ok": True, "result": {"file_path": "voice/a.oga"}}).encode()
check("download", api.download("id"), b"AUDIO")
check("from the file address", SEEN[-1][0], "/file/botTOKEN/voice/a.oga")
ANSWERS["/botTOKEN/sendVoice"] = json.dumps({"ok": True, "result": {"message_id": 1}}).encode()
check("send voice", api.send_voice(5, b"OggS")["ok"])
check("as a multipart upload", "multipart/form-data" in SEEN[-1][2] and b'name="voice"' in SEEN[-1][1] and b"OggS" in SEEN[-1][1])
server.shutdown()

if FAILS:
    sys.exit(f"alfred voice selftest: {len(FAILS)} FAILED")
print("alfred voice selftest: all checks passed")
