#!/usr/bin/env python3
"""Alfred: a screener for the private messages strangers send to one person's Telegram account.

The person (the owner) connects this bot to their own account (Telegram "Secretary Mode") for new chats from non-contacts.
Alfred climbs a short ladder with each stranger and tells the owner only about those who pass. No tools, nothing executed,
and no model decides anything: fixed texts and fixed rules. It never deletes, never marks as read, and never hides anything:
every message stays in the owner's Telegram whatever Alfred decides. Setup, limits and what is stored: ALFRED.md.

With ALFRED_TRANSLATE_URL it also understands voice notes and stands between a customer and the person who attends, each in
their own language, with services that run on this machine (alfred_voice.py).

With ALFRED_BUSINESS naming a business file it is also a front desk (alfred_desk.py): questions about areas, dates and
prices are answered at once, and the question with a word guards only the way to a person.

Run: ALFRED_TOKEN=... ALFRED_OWNER_ID=... python3 alfred.py
"""
import http.client
import json
import os
import re
import secrets
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))      # also under python3 -I
import alfred_desk  # noqa: E402
import alfred_voice  # noqa: E402

UPDATES = ["message", "business_connection", "business_message"]
MIN_REASON_WORDS = 4        # words besides the challenge word for an answer to say something
BLOCK_STRIKES = 3           # spam-looking messages before a chat is left alone for good
FLOOD_N, FLOOD_S = 6, 60    # this many messages inside this many seconds is one strike
BUFFER_CHARS = 600          # what an unfinished answer may keep; erased with the verdict
KEEP_DAYS = 30              # chats not passed or trusted are forgotten after this long without a message
OUTBOX_MAX = 200
NOTICE_CHARS = 3500         # under Telegram's limit for one message
BAD_NOTICE_TRIES = 5        # a notice Telegram refuses as malformed is dropped after this many rounds, never blocking the rest
REPORTS_CHAT, REPORTS_ALL = 5, 100      # "observing only" notices in a day: per chat, in all
DETAILS_MAX = 3             # messages passed on while a call is waiting for a phone number
PHONE = re.compile(r"(?:\d[\s().-]?){7,}")
DESK_CHAT_CAP = 10          # replies to one customer in a day
ETA_VALID_S = 2 * 3600      # how long "/eta 20" holds
VOICE_MAX_S = 120           # a longer voice note is passed on as it is, not listened to
VOICE_CHAT_CAP, VOICE_ALL_CAP = 20, 200     # voice notes of strangers listened to in a day: per chat, in all
AUDIO_BYTES = 20 * 1048576  # Telegram's own limit for a bot's download
RELAY_CAP = 100             # messages of one customer passed to the person in a day
PIECE_CHARS = 3200          # one relayed message; longer is split
THREADS_MAX = 1000          # messages the person can still reply to

SPAM = re.compile(
    r"\b(airdrop|crypto ?signals?|forex|binary options|guaranteed (profit|income)|earn \$?\d+|passive income"
    r"|ganancias? garantizadas?|ingresos pasivos|gan[aá] dinero)\b"
    r"|(пассивн\w+ доход|быстрый заработок|ставки на спорт|казино|заработ\w+ от \d)", re.I)

WORDS = {
    "es": ["girasol", "farol", "mandarina", "brújula", "tortuga", "ventana"],
    "en": ["sunflower", "lantern", "tangerine", "compass", "turtle", "window"],
    "ru": ["подсолнух", "фонарь", "мандарин", "компас", "черепаха", "окно"],
}

WORD_HINT = {"es": "La palabra es {}.", "en": "The word is {}.", "ru": "Слово: {}."}      # told to the speech recogniser

TEXTS = {
    "es": {
        "owner": "la persona a la que le escribís",
        "ask": "Hola. Soy Alfred, un asistente automático: no soy {owner}. Para avisarle de tu mensaje, contame en una respuesta quién "
               "sos y qué necesitás, e incluí la palabra «{word}». Lo que contestes se lo paso a {owner}.",
        "retry": "Me falta una parte: contame en pocas palabras quién sos y qué necesitás, e incluí la palabra «{word}».",
        "passed": "Listo, se lo paso. Cuándo contesta depende de {owner}; no puedo prometer plazos.",
        "notice": "Alfred: alguien pasó el filtro.\nDe: {who}\nEscribió (sin verificar, son sus palabras):\n{quote}",
        "would_ask": "Alfred (solo observo): a {who} le preguntaría quién es. Escribió:\n{quote}",
        "would_hold": "Alfred (solo observo): a {who} lo dejaría sin respuesta ({why}). Escribió:\n{quote}",
        "capped": "Alfred: llegué al tope de respuestas de hoy. {who} pidió una persona y no le pude contestar:\n{quote}",
        "status": "Modo: {mode}. {paused}\nPreguntados: {asked}. Pasaron: {passed}. Retenidos: {held}. Bloqueados: {blocked}. "
                  "Tuyos: {trusted}. Avisos sin entregar: {outbox}.",
        "paused": "En pausa.", "running": "Activo.", "ok": "Listo.",
        "help": "/status, /pause, /resume, /reset, /eta 20, /eta off",
        "call": "Alfred: {who} pide hablar con una persona.\nSe le dijo: {eta}\nConsultó: {topics}\nEscribió (sin verificar):\n{quote}",
        "call_details": "Alfred: {who} dejó datos para la llamada (sin verificar):\n{quote}",
        "would_answer": "Alfred (solo observo): a {who} le contestaría:\n{reply}\nEscribió:\n{quote}",
        "relay": "💬 {who}:", "original": "Original:", "not_translated": "(no pude traducirlo; va como llegó)",
        "not_heard": "(un audio que no pude escuchar; va como llegó)", "attachment": "(mandó un archivo)",
        "doubt_numbers": "⚠ Revisá números y fechas contra el original.", "doubt_short": "⚠ La traducción quedó mucho más corta que el original.",
        "sent": "Enviado:", "sent_asis": "Enviado como está.", "back": "Vuelto a tu idioma:",
        "not_sent": "No se envió: no pude traducirlo. Probá de nuevo en un rato.", "not_delivered": "No se envió: Telegram no lo aceptó.",
        "no_voice": "(no pude generar el audio)", "unknown_thread": "No sé a quién va esa respuesta. Respondé a un mensaje más nuevo de esa persona.",
        "machine": "(traducción automática)",
        "relay_full": "Alfred: {who} mandó demasiados mensajes hoy; los que siguen no te los paso.",
    },
    "en": {
        "owner": "the person you wrote to",
        "ask": "Hello. This is Alfred, an automated assistant: I am not {owner}. So that {owner} hears about your message, tell me in "
               "one reply who you are and what you need, and include the word “{word}”. What you answer is passed on to {owner}.",
        "retry": "One part is missing: say in a few words who you are and what you need, and include the word “{word}”.",
        "passed": "Done, I will pass it on. When there is an answer is up to {owner}; I cannot promise a time.",
        "notice": "Alfred: someone passed the filter.\nFrom: {who}\nThey wrote (unverified, their words):\n{quote}",
        "would_ask": "Alfred (observing only): I would ask {who} who they are. They wrote:\n{quote}",
        "would_hold": "Alfred (observing only): I would not answer {who} ({why}). They wrote:\n{quote}",
        "capped": "Alfred: today's reply ceiling is reached. {who} asked for a person and got no answer:\n{quote}",
        "status": "Mode: {mode}. {paused}\nAsked: {asked}. Passed: {passed}. Held: {held}. Blocked: {blocked}. "
                  "Yours: {trusted}. Notices not delivered yet: {outbox}.",
        "paused": "Paused.", "running": "Running.", "ok": "Done.",
        "help": "/status, /pause, /resume, /reset, /eta 20, /eta off",
        "call": "Alfred: {who} asks to talk to a person.\nThey were told: {eta}\nThey asked about: {topics}\nThey wrote (unverified):\n{quote}",
        "call_details": "Alfred: {who} left details for the call (unverified):\n{quote}",
        "would_answer": "Alfred (observing only): I would answer {who}:\n{reply}\nThey wrote:\n{quote}",
        "relay": "💬 {who}:", "original": "Original:", "not_translated": "(I could not translate it; here it is as it came)",
        "not_heard": "(a voice note I could not listen to; here it is as it came)", "attachment": "(sent a file)",
        "doubt_numbers": "⚠ Check numbers and dates against the original.", "doubt_short": "⚠ The translation is much shorter than the original.",
        "sent": "Sent:", "sent_asis": "Sent as it is.", "back": "Back in your language:",
        "not_sent": "Not sent: I could not translate it. Try again in a while.", "not_delivered": "Not sent: Telegram did not take it.",
        "no_voice": "(I could not make the audio)", "unknown_thread": "I do not know who that reply is for. Reply to a newer message of that person.",
        "machine": "(machine translation)",
        "relay_full": "Alfred: {who} sent too many messages today; I will not pass on the next ones.",
    },
    "ru": {
        "owner": "тот, кому вы пишете",
        "ask": "Здравствуйте. Это Alfred, автоматический помощник: я не {owner}. Чтобы {owner} узнал о вашем сообщении, напишите в одном "
               "ответе, кто вы и что вам нужно, и добавьте слово «{word}». Ваш ответ будет передан: {owner}.",
        "retry": "Не хватает части: напишите коротко, кто вы и что вам нужно, и добавьте слово «{word}».",
        "passed": "Готово, передам. Когда будет ответ, решает {owner}; сроков обещать не могу.",
        "notice": "Alfred: кто-то прошёл фильтр.\nОт: {who}\nТекст (не проверено, слова отправителя):\n{quote}",
        "would_ask": "Alfred (только наблюдаю): спросил бы у {who}, кто это. Текст:\n{quote}",
        "would_hold": "Alfred (только наблюдаю): не отвечал бы {who} ({why}). Текст:\n{quote}",
        "capped": "Alfred: дневной лимит ответов исчерпан. {who} просит человека и не получил ответа:\n{quote}",
        "status": "Режим: {mode}. {paused}\nСпрошено: {asked}. Прошли: {passed}. Задержаны: {held}. Заблокированы: {blocked}. "
                  "Ваши: {trusted}. Недоставленных уведомлений: {outbox}.",
        "paused": "Пауза.", "running": "Работает.", "ok": "Готово.",
        "help": "/status, /pause, /resume, /reset, /eta 20, /eta off",
        "call": "Alfred: {who} просит поговорить с человеком.\nОтвет: {eta}\nСпрашивали: {topics}\nТекст (не проверено):\n{quote}",
        "call_details": "Alfred: {who} оставил данные для звонка (не проверено):\n{quote}",
        "would_answer": "Alfred (только наблюдаю): ответил бы {who}:\n{reply}\nТекст:\n{quote}",
        "relay": "💬 {who}:", "original": "Оригинал:", "not_translated": "(не удалось перевести; как пришло)",
        "not_heard": "(голосовое, которое не удалось прослушать; как пришло)", "attachment": "(прислал файл)",
        "doubt_numbers": "⚠ Сверьте цифры и даты с оригиналом.", "doubt_short": "⚠ Перевод намного короче оригинала.",
        "sent": "Отправлено:", "sent_asis": "Отправлено как есть.", "back": "Обратно на ваш язык:",
        "not_sent": "Не отправлено: не удалось перевести. Попробуйте чуть позже.", "not_delivered": "Не отправлено: Telegram не принял.",
        "no_voice": "(не удалось сделать голосовое)", "unknown_thread": "Не знаю, кому этот ответ. Ответьте на более новое сообщение этого человека.",
        "machine": "(автоматический перевод)",
        "relay_full": "Alfred: {who} прислал слишком много сообщений сегодня; следующие не передаю.",
    },
}


def lang_of(code, default):
    short = str(code or "").lower()[:2]
    return short if short in TEXTS else default


def clean(text):
    """A stranger's text without control, direction or zero-width characters."""
    text = str(text or "").replace("\u2028", "\n").replace("\u2029", "\n")      # they break lines, so they must be quoted
    return "".join(c for c in text if c == "\n" or unicodedata.category(c)[0] != "C")


def defang(text):
    """Links in a quoted text must not be one tap away."""
    text = re.sub(r"(?i)\bhttp", "hxxp", text).replace("://", "[:]//")
    return re.sub(r"(?<=\w)\.(?=[^\W\d_]{2,})", "[.]", text)


def fold(text):
    return "".join(c for c in unicodedata.normalize("NFKD", clean(text).casefold()) if not unicodedata.combining(c))


def words_of(text):
    return re.findall(r"\w+", fold(text))


def answer_state(text, word):
    """-> (has the challenge word, says something besides it)."""
    found, want = words_of(text), fold(word)
    return want in found, len([w for w in found if w != want]) >= MIN_REASON_WORDS


def text_of(msg):
    return str(msg.get("text") or msg.get("caption") or "")


def suspicious(msg):
    """Why this message looks like spam, or None. Deterministic; a held chat still gets asked after a later clean message."""
    if (msg.get("from") or {}).get("is_bot"):
        return "bot"
    if msg.get("via_bot"):
        return "via-bot"
    if msg.get("forward_origin"):
        return "forwarded"
    entities = list(msg.get("entities") or []) + list(msg.get("caption_entities") or [])
    if any(e.get("type") in ("url", "text_link") for e in entities if isinstance(e, dict)):
        return "link"
    if SPAM.search(clean(text_of(msg))):
        return "spam-words"
    return None


def who(sender):
    name = " ".join(clean(sender.get(k)).replace("\n", " ")[:40] for k in ("first_name", "last_name") if sender.get(k)) or "?"
    user = f" @{clean(sender['username'])[:40]}" if sender.get("username") else ""
    return f"{defang(name)}{user} (id {int(sender.get('id') or 0)})"


def quote(text, cap=BUFFER_CHARS):
    text = defang(clean(text)).strip()[:cap] or "—"
    return "\n".join("> " + line for line in text.split("\n"))


class Api:
    """Bot API over urllib. The token is part of the URL, so no URL and no exception text is ever printed."""

    def __init__(self, token, base="https://api.telegram.org"):
        self._url = f"{base}/bot{token}/"

    def __call__(self, method, params, timeout=20):
        req = urllib.request.Request(self._url + method, data=json.dumps(params).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            try:
                body = json.loads(e.read().decode())
            except (OSError, ValueError):
                body = {"ok": False, "error_code": e.code}
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            body = {"ok": False, "error_code": 0, "description": type(e).__name__}
        if not body.get("ok"):
            print(f"alfred: {method} failed ({body.get('error_code', '?')})", flush=True)
        return body

    def download(self, file_id):
        """The bytes of a file somebody sent, or None."""
        path = ((self("getFile", {"file_id": file_id}).get("result")) or {}).get("file_path")
        if not path:
            return None
        try:
            with urllib.request.urlopen(self._url.replace("/bot", "/file/bot", 1) + urllib.parse.quote(path), timeout=60) as r:
                data = r.read(AUDIO_BYTES + 1)
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            print(f"alfred: download failed ({type(e).__name__})", flush=True)
            return None
        return data if len(data) <= AUDIO_BYTES else None

    def send_voice(self, chat_id, audio):
        """sendVoice with the audio itself (multipart)."""
        edge = secrets.token_hex(16)
        body = (f'--{edge}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{int(chat_id)}\r\n'
                f'--{edge}\r\nContent-Disposition: form-data; name="voice"; filename="voice.ogg"\r\n'
                f'Content-Type: audio/ogg\r\n\r\n').encode() + audio + f"\r\n--{edge}--\r\n".encode()
        req = urllib.request.Request(self._url + "sendVoice", data=body,
                                     headers={"Content-Type": f"multipart/form-data; boundary={edge}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode())
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as e:
            print(f"alfred: sendVoice failed ({type(e).__name__})", flush=True)
            return {"ok": False}


class Alfred:
    def __init__(self, api, state_path, owner_id=0, owner_name="", mode="observe", lang="en",
                 max_replies_per_day=20, now=time.time, pick=secrets.choice, desk=None, direct=False, interp=None,
                 worker_lang=None):
        self.api, self.path, self.now, self.pick, self.desk = api, state_path, now, pick, desk
        self.interp = interp      # voice and translation (alfred_voice.Interpreter), or None
        self.refused, self.reports = {}, []
        self.direct = direct      # also serve whoever writes to the bot itself, not only through the owner's account
        self.owner_id, self.owner_name = int(owner_id or 0), owner_name
        self.mode = "reply" if mode == "reply" else "observe"      # anything else observes: the safe side
        self.lang = lang if lang in TEXTS else "en"
        self.worker_lang = worker_lang if worker_lang in alfred_voice.LANGUAGES else self.lang     # what customers are translated into
        self.max_replies = max_replies_per_day
        self.state = {"offset": 0, "connections": {}, "chats": {}, "outbox": [], "replies": [], "paused": False,
                      "threads": {}, "voices": []}
        try:
            with open(state_path, encoding="utf-8") as f:
                self.state.update(json.load(f))
        except FileNotFoundError:
            pass            # a broken file raises: starting empty would ask people again who were already settled

    def save(self):
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), mode=0o700, exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def say(self, key, lang=None, **kw):
        texts = TEXTS[lang or self.lang]
        return texts[key].format(owner=self.owner_name or texts["owner"], **kw)

    # ---- sending
    def tell_owner(self, text, to=None, **audio):
        """Queue a message for the owner. TO: the customer's chat a reply to it goes to. AUDIO: speak=text, voice=file id, or
        copy=message id of the customer's chat, sent right after the text."""
        item = {"text": text[:NOTICE_CHARS], "to": to, **audio} if to is not None else text[:NOTICE_CHARS]
        self.state["outbox"] = (self.state["outbox"] + [item])[-OUTBOX_MAX:]

    def thread(self, response, chat_id):
        """Remember which customer a message in the owner's chat is about, so that a reply to it finds them."""
        mid = (response.get("result") or {}).get("message_id")
        if mid:
            self.state["threads"][str(mid)] = chat_id
            for old in list(self.state["threads"])[:-THREADS_MAX]:
                del self.state["threads"][old]

    def attach(self, item):
        if item.get("speak"):
            audio = self.interp.speak(item["speak"]) if self.interp else None
            r = self.api.send_voice(self.owner_id, audio) if audio else {"ok": False}
        elif item.get("voice"):
            r = self.api("sendVoice", {"chat_id": self.owner_id, "voice": item["voice"]})
        elif item.get("copy"):
            r = self.api("copyMessage", {"chat_id": self.owner_id, "from_chat_id": item["to"], "message_id": item["copy"]})
        else:
            return
        if r.get("ok"):
            self.thread(r, item["to"])
        else:
            self.tell_owner(self.say("no_voice"), to=item["to"])

    def flush(self):
        waiting = []
        queue, self.state["outbox"] = list(self.state["outbox"]), []
        while queue:
            item = queue.pop(0)
            text = item if isinstance(item, str) else item["text"]
            r = self.api("sendMessage", {"chat_id": self.owner_id, "text": text, "link_preview_options": {"is_disabled": True}})
            if r.get("ok"):
                self.refused.pop(text, None)
                if not isinstance(item, str):
                    self.thread(r, item["to"])
                    self.attach(item)
            elif r.get("error_code") == 400:            # this one is the problem: the others still go out
                self.refused[text] = self.refused.get(text, 0) + 1
                if self.refused[text] < BAD_NOTICE_TRIES:
                    waiting.append(item)
                else:
                    print("alfred: a notice Telegram refuses was dropped", flush=True)
            else:
                waiting += [item] + queue               # kept and retried: the owner may not have pressed Start yet
                break
        self.state["outbox"] = waiting + self.state["outbox"]      # what attach() queued goes in the next round
        return not waiting

    def capped(self, urgent):
        """The last fifth of the daily ceiling is kept for the way to a person: questions alone cannot use it up."""
        day_ago = self.now() - 86400
        self.state["replies"] = [t for t in self.state["replies"] if t > day_ago]
        return len(self.state["replies"]) >= (self.max_replies if urgent else max(1, self.max_replies * 4 // 5))

    def report(self, c, text):
        """An "observing only" notice, within limits: strangers must not be able to bury the owner."""
        day_ago = self.now() - 86400
        mine = c["reports"] = [t for t in c.get("reports", []) if t > day_ago]
        self.reports = [t for t in self.reports if t > day_ago]
        if len(mine) < REPORTS_CHAT and len(self.reports) < REPORTS_ALL:
            mine.append(self.now())
            self.reports.append(self.now())
            self.tell_owner(text)

    def reply(self, conn_id, chat_id, text, urgent=True):
        """Send into the stranger's chat, within the daily cap. -> True when Telegram took it."""
        if self.capped(urgent):
            return False
        through = {"business_connection_id": conn_id} if conn_id else {}      # none: the person wrote to the bot itself
        r = self.api("sendMessage", {**through, "chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True}})
        if r.get("ok"):
            self.state["replies"].append(self.now())
        return bool(r.get("ok"))

    # ---- updates
    def connection(self, conn_id, data=None):
        """The connection if it belongs to the owner. Anyone can connect a public bot to their account: theirs are ignored."""
        known = self.state["connections"]
        if data is None and conn_id not in known:
            r = self.api("getBusinessConnection", {"business_connection_id": conn_id})
            data = r.get("result") if r.get("ok") else None
        if data is not None:
            if int((data.get("user") or {}).get("id") or 0) != self.owner_id:
                known[conn_id] = {"can_reply": False, "enabled": False}    # remembered, so it is not looked up per message
                return None
            known[conn_id] = {"can_reply": bool((data.get("rights") or {}).get("can_reply")),
                              "enabled": bool(data.get("is_enabled"))}
        c = known.get(conn_id)
        return c if c and c["enabled"] else None

    def handle(self, update):
        if not self.owner_id:
            return self.setup(update.get("message") or {})
        if "business_connection" in update:
            data = update["business_connection"]
            self.connection(str(data.get("id")), data)
        elif "business_message" in update:
            self.stranger(update["business_message"])
        elif "message" in update:
            msg = update["message"]
            mine = (msg.get("from") or {}).get("id") == self.owner_id
            replied = msg.get("reply_to_message")
            if (mine and replied and self.relaying and (msg.get("chat") or {}).get("type") == "private"
                    and not str(msg.get("text") or "").startswith("/")):
                to = self.state["threads"].get(str(replied.get("message_id")))
                if to is not None:
                    return self.answer(msg, to)
                if (replied.get("from") or {}).get("is_bot"):
                    return self.tell_owner(self.say("unknown_thread"))
            if self.direct and not (mine and str(msg.get("text") or "").startswith("/")):
                self.stranger(msg, direct=True)         # the owner's own plain messages too: that is how to rehearse
            else:
                self.command(msg)

    def setup(self, msg):
        """No owner configured yet: only tell a person their own id, so that they can configure it."""
        if (msg.get("chat") or {}).get("type") == "private" and str(msg.get("text", "")).startswith("/start"):
            self.api("sendMessage", {"chat_id": msg["chat"]["id"], "text": f"ALFRED_OWNER_ID={msg['from']['id']}"})

    def command(self, msg):
        if (msg.get("from") or {}).get("id") != self.owner_id or (msg.get("chat") or {}).get("type") != "private":
            return
        cmd = (str(msg.get("text") or "").split() or [""])[0]
        if cmd == "/reset":                             # forget the owner's own rehearsal as a stranger
            self.state["chats"].pop(str(self.owner_id), None)
            self.tell_owner(self.say("ok"))
        elif cmd in ("/pause", "/resume"):
            self.state["paused"] = cmd == "/pause"
            self.tell_owner(self.say("ok"))
        elif cmd == "/eta" and self.desk:
            arg = (str(msg.get("text")).split() + [""])[1]
            if arg.isdigit() and 0 < int(arg) <= 1440:
                self.state["eta"] = {"minutes": int(arg), "until": self.now() + ETA_VALID_S}
            else:
                self.state.pop("eta", None)
            self.tell_owner(self.say("ok"))
        elif cmd == "/status":
            count = {k: 0 for k in ("asked", "passed", "held", "blocked", "trusted", "new")}
            for c in self.state["chats"].values():
                count[c["state"]] += 1
            self.tell_owner(self.say("status", mode=self.mode, paused=self.say("paused" if self.state["paused"] else "running"),
                                     outbox=len(self.state["outbox"]), **count))
        else:
            self.tell_owner(self.say("help"))

    def stranger(self, msg, direct=False):
        chat, sender = msg.get("chat") or {}, msg.get("from") or {}
        if chat.get("type") != "private" or msg.get("sender_business_bot"):
            return                                      # our own replies come back marked like this
        if direct:
            conn_id, conn = None, {"can_reply": True}
        else:
            conn_id = str(msg.get("business_connection_id") or "")
            conn = self.connection(conn_id)
            if conn is None:
                return
        watching = not direct and (self.mode == "observe" or not conn["can_reply"])    # whoever writes to the bot gets answers
        key = str(chat.get("id"))
        c = self.state["chats"].setdefault(key, {"state": "new", "strikes": 0, "times": [], "buffer": ""})
        c["seen"] = self.now()
        if sender.get("id") == self.owner_id and not direct:
            if not msg.get("is_from_offline"):          # an away or greeting message is not the owner choosing this chat
                c.update(state="trusted", buffer="", times=[])
            return
        lang = lang_of(sender.get("language_code"), self.lang)
        if self.interp:
            if alfred_voice.spoken_language(text_of(msg), None):
                c["spoken"] = "ru"                      # a later "ok" must not turn their answers back into the app's language
            lang = c.get("spoken") or lang
        if direct and self.interp and c["state"] == "passed":
            return self.after_pass(chat["id"], sender, msg, c, lang)     # also when paused: nothing else would show it to the owner
        if self.state["paused"] or c["state"] in ("trusted", "blocked") or (c["state"] == "passed" and not self.desk):
            return
        if self.desk and c.get("call") == "details" and text_of(msg) and not watching:
            return self.call_details(conn_id, chat["id"], sender, msg, c, lang)
        why = suspicious(msg)
        if why == "link" and c["state"] == "asked" and answer_state(text_of(msg), c["word"])[0]:
            why = None                                  # an answer to the question may carry the person's own link
        why = why or self.flood(c, msg)
        if not why and self.interp and msg.get("voice") and not watching:
            heard = self.hear(c, msg["voice"])
            if heard:
                msg = dict(msg, text=heard[0])
                if heard[1]:
                    lang = c["spoken"] = heard[1]
                why = suspicious(msg)
        if why:
            c["strikes"] += 1
            if c["strikes"] >= BLOCK_STRIKES:
                c.update(state="blocked", buffer="", times=[])
            elif c["state"] == "new":
                c["state"] = "held"
            if self.mode == "observe" and not direct and not c.get("told_hold"):
                c["told_hold"] = True
                self.report(c, self.say("would_hold", who=who(sender), why=why, quote=quote(text_of(msg))))
            return
        if self.desk:
            return self.at_desk(watching, conn_id, chat["id"], sender, msg, c, lang)
        if watching:
            if not c.get("told_ask"):
                c["told_ask"] = True
                self.report(c, self.say("would_ask", who=who(sender), quote=quote(text_of(msg))))
            return
        if c["state"] in ("new", "held"):
            self.challenge(conn_id, chat["id"], c, lang)
            return                                      # not sent: the next message tries again
        has_word, says_why = self.collect(c, msg)
        if has_word and says_why:
            self.tell_owner(self.say("notice", who=who(sender), quote=quote(c["buffer"])), to=self.thread_of(conn_id, chat["id"]))
            self.first_relay(conn_id, chat["id"], sender, msg, c, lang)
            self.reply(conn_id, chat["id"], self.say("passed", c["lang"]))
            c.update(state="passed", buffer="", times=[])
        elif (has_word or says_why or not text_of(msg)) and not c["retried"]:    # no text: a voice note, a photo
            c["retried"] = self.reply(conn_id, chat["id"], self.say("retry", c["lang"], word=c["word"]))

    def challenge(self, conn_id, chat_id, c, lang, before=()):
        word = self.pick(WORDS[lang])
        # at a desk the person already knows who is speaking: only say what is needed to reach someone
        ask = alfred_desk.TEXTS[lang]["ask"].format(word=word) if self.desk else self.say("ask", lang, word=word)
        if not self.reply(conn_id, chat_id, "\n".join([*before, ask])):
            return False
        c.update(state="asked", word=word, lang=lang, retried=False, buffer="")
        return True

    def collect(self, c, msg):
        c["buffer"] = (c["buffer"] + "\n" + clean(text_of(msg))).strip()[-BUFFER_CHARS:]
        return answer_state(c["buffer"], c["word"])

    # ---- the business desk
    def at_desk(self, watching, conn_id, chat_id, sender, msg, c, lang):
        """Answer what the business file can answer; put the word question only in front of a person."""
        text, now = text_of(msg), self.now()
        person, lines, topics = self.desk.read(text, lang, now)
        say = alfred_desk.TEXTS[lang]
        if watching:
            if lines or person or not c.get("told_ask"):
                c["told_ask"] = True
                shown = lines or [say["details"] if person else say["menu"]]
                self.report(c, self.say("would_answer", who=who(sender), reply="\n".join(shown), quote=quote(text)))
            return
        sent = c["sent"] = [t for t in c.get("sent", []) if t > now - 86400]
        full = len(sent) >= DESK_CHAT_CAP and chat_id != self.owner_id      # stops answers to questions, never the way to a person
        intro = [] if c.get("greeted") else [say["intro"].format(name=self.desk.name)]
        c["topics"] = list(dict.fromkeys(c.get("topics", []) + topics))[-8:]

        def answer(out, urgent=False):
            if out and (urgent or not full) and self.reply(conn_id, chat_id, "\n".join(intro + out), urgent):
                c["greeted"] = True
                c["sent"] = sent + [now]
                return True
            return False

        eta = self.desk.eta(lang, now, self.eta_minutes())
        if c["state"] == "asked":
            has_word, says_why = self.collect(c, msg)
            if has_word and says_why:
                self.tell_owner(self.say("call", who=who(sender), eta=eta, topics=", ".join(c["topics"]) or "—",
                                         quote=quote(c["buffer"])), to=self.thread_of(conn_id, chat_id))
                self.first_relay(conn_id, chat_id, sender, msg, c, lang)
                c.update(state="passed", buffer="", times=[], call="details", details=0)
                answer(lines + [eta, say["details"]], urgent=True)
            else:
                remind = (has_word or says_why or not text) and not c["retried"]      # even beside an answer to a question
                out = lines + ([self.say("retry", c["lang"], word=c["word"])] if remind else [])
                if answer(out, urgent=remind) and remind:
                    c["retried"] = True
        elif person and c["state"] == "passed":
            if not c.get("call"):
                c.update(call="details", details=0)
            answer(lines + [eta] + ([say["details"]] if c["call"] == "details" else []))
        elif person:
            if self.challenge(conn_id, chat_id, c, lang, before=intro + lines):
                c.update(greeted=True, sent=sent + [now])
            elif self.capped(True) and now - self.state.get("capped_told", 0) > 86400:
                self.state["capped_told"] = now
                self.tell_owner(self.say("capped", who=who(sender), quote=quote(text)))
        elif lines:
            answer(lines)
        elif c["state"] != "passed":
            if not c.get("greeted"):
                answer([say["menu"]])
            elif not c.get("lost"):
                c["lost"] = answer([say["lost"]])

    def call_details(self, conn_id, chat_id, sender, msg, c, lang, relayed=False):
        """Pass the message on as it is; a phone number, or enough messages, closes the request."""
        text = text_of(msg)
        person, lines, _ = self.desk.read(text, lang, self.now())
        say = alfred_desk.TEXTS[lang]
        if person and len(text.split()) == 1:           # just "person" again: say when, and keep waiting for the details
            self.reply(conn_id, chat_id, self.desk.eta(lang, self.now(), self.eta_minutes()) + "\n" + say["details"])
            return
        if not relayed:                                 # relayed: the owner has the message already
            self.tell_owner(self.say("call_details", who=who(sender), quote=quote(text)))
        c["details"] = c.get("details", 0) + 1
        phone = PHONE.search(text) is not None
        if phone or c["details"] >= DETAILS_MAX:
            c["call"] = "requested"
        asks = "?" in text and not phone and lines      # a real question is answered; anything else is taken as the details
        self.reply(conn_id, chat_id, "\n".join(lines) if asks else say["noted"])

    # ---- between a customer and the person who attends (the bot's own chat only)
    @property
    def relaying(self):
        return self.direct and self.interp is not None

    def thread_of(self, conn_id, chat_id):
        return chat_id if self.relaying and not conn_id else None

    def hear(self, c, voice):
        """-> (text, language or None) of a voice note, or None. C: the stranger's chat, whose daily allowance it uses."""
        if int(voice.get("duration") or 0) > VOICE_MAX_S:
            return None
        if c is not None:
            day_ago = self.now() - 86400
            mine = c["voices"] = [t for t in c.get("voices", []) if t > day_ago]
            all_ = self.state["voices"] = [t for t in self.state["voices"] if t > day_ago]
            if len(mine) >= VOICE_CHAT_CAP or len(all_) >= VOICE_ALL_CAP:
                return None
            mine.append(self.now())
            all_.append(self.now())
        audio = self.api.download(str(voice.get("file_id")))
        hint = WORD_HINT[c["lang"]].format(c["word"]) if c and c["state"] == "asked" else ""
        return self.interp.transcribe(audio, hint) if audio else None

    def first_relay(self, conn_id, chat_id, sender, msg, c, lang):
        """The message that passed the filter, in the person's language (the notice just sent holds it as written)."""
        c["lang"] = lang
        if self.thread_of(conn_id, chat_id) is not None and (msg.get("voice") or lang != self.worker_lang):
            self.relay(chat_id, sender, c["buffer"], lang, msg.get("voice"))

    def after_pass(self, chat_id, sender, msg, c, lang):
        """A customer who passed: every message goes to the person; the desk still answers what it can."""
        voice = msg.get("voice")
        if voice:
            heard = self.hear(c, voice)
            if heard:
                msg = dict(msg, text=heard[0])
                if heard[1]:
                    lang = c["spoken"] = heard[1]
        c["lang"] = lang
        day_ago = self.now() - 86400
        sent = c["relayed"] = [t for t in c.get("relayed", []) if t > day_ago]
        if len(sent) >= RELAY_CAP and chat_id != self.owner_id:
            if len(sent) == RELAY_CAP:
                sent.append(self.now())
                self.tell_owner(self.say("relay_full", who=who(sender)))
            return
        sent.append(self.now())
        text = text_of(msg)
        other = None if voice or msg.get("text") else msg.get("message_id")       # a photo, a document: copied as it is
        self.relay(chat_id, sender, text, lang, voice, copy=other)
        if self.desk and text and not self.state["paused"]:
            if c.get("call") == "details":
                self.call_details(None, chat_id, sender, msg, c, lang, relayed=True)
            else:
                self.at_desk(False, None, chat_id, sender, msg, c, lang)

    def relay(self, chat_id, sender, text, lang, voice=None, copy=None):
        """One customer message to the owner: translated, with the original beside it, and as audio when it came as audio."""
        lines, spoken = [self.say("relay", who=who(sender))], None
        out = self.interp.translate(text, self.worker_lang) if text and lang != self.worker_lang else None
        if out:
            lines += [quote(out, alfred_voice.TEXT_CHARS), self.say("original"), quote(text, alfred_voice.TEXT_CHARS)]
            lines += [self.say("doubt_" + d) for d in alfred_voice.doubts(text, out)]
            spoken = out
        elif text:
            if lang != self.worker_lang:
                lines.append(self.say("not_translated"))
            lines.append(quote(text, alfred_voice.TEXT_CHARS))
        else:
            lines.append(self.say("not_heard" if voice else "attachment"))
        audio = {}
        if voice:                                       # translated: spoken again; otherwise the note itself
            audio = {"speak": spoken} if spoken else {"voice": str(voice.get("file_id"))}
        elif copy:
            audio = {"copy": copy}
        body = "\n".join(lines)
        pieces = [body[i:i + PIECE_CHARS] for i in range(0, len(body), PIECE_CHARS)]
        for piece in pieces[:-1]:
            self.tell_owner(piece, to=chat_id)
        self.tell_owner(pieces[-1], to=chat_id, **audio)

    def answer(self, msg, chat_id):
        """The owner replied to a message about a customer: send it to them, in their language."""
        c = self.state["chats"].get(str(chat_id))
        if c is None:
            return self.tell_owner(self.say("unknown_thread"))
        voice, text, heard_lang = msg.get("voice"), text_of(msg), None
        if voice:
            heard = self.hear(None, voice)
            text, heard_lang = heard if heard else ("", None)
        if not text or (not voice and not msg.get("text")):      # nothing to translate: the message goes as it is
            r = self.api("copyMessage", {"chat_id": chat_id, "from_chat_id": self.owner_id, "message_id": msg.get("message_id")})
            return self.tell_owner(self.say("sent_asis" if r.get("ok") else "not_delivered"), to=chat_id)
        target = c.get("lang") or self.worker_lang
        source = heard_lang or alfred_voice.spoken_language(text, self.worker_lang)
        out = text if source == target else self.interp.translate(text, target)
        if out is None:
            return self.tell_owner(self.say("not_sent"), to=chat_id)
        said = out if source == target else out + "\n" + self.say("machine", target)
        for i in range(0, len(said), PIECE_CHARS):
            if not self.api("sendMessage", {"chat_id": chat_id, "text": said[i:i + PIECE_CHARS]}).get("ok"):
                return self.tell_owner(self.say("not_delivered"), to=chat_id)
        lines = [self.say("sent"), quote(out, PIECE_CHARS)]
        if voice:
            audio = self.interp.speak(out)
            if not (audio and self.api.send_voice(chat_id, audio).get("ok")):
                lines.append(self.say("no_voice"))
        if source != target:                            # the only way to check a language one cannot read
            back = self.interp.translate(out, self.worker_lang)
            if back:
                lines += [self.say("back"), quote(back, PIECE_CHARS)]
            lines += [self.say("doubt_" + d) for d in alfred_voice.doubts(text, out)]
        self.tell_owner("\n".join(lines), to=chat_id)

    def eta_minutes(self):
        eta = self.state.get("eta") or {}
        return eta.get("minutes") if eta.get("until", 0) > self.now() else None

    def flood(self, c, msg):
        if msg.get("media_group_id") and msg["media_group_id"] == c.get("album"):
            return None                                 # an album is one send
        c["album"] = msg.get("media_group_id")
        c["times"] = [t for t in c["times"] if t > self.now() - FLOOD_S] + [self.now()]
        if len(c["times"]) >= FLOOD_N:
            c["times"] = []
            return "flood"
        return None

    def purge(self):
        old = self.now() - KEEP_DAYS * 86400
        self.state["chats"] = {k: c for k, c in self.state["chats"].items()
                               if c["state"] in ("passed", "trusted", "blocked") or c.get("seen", 0) > old}

    def poll(self, wait=50):
        """One round: deliver what is pending, take new updates, save after each one."""
        if not self.flush():
            wait = min(wait, 10)
        r = self.api("getUpdates", {"offset": self.state["offset"], "timeout": wait, "allowed_updates": UPDATES},
                     timeout=wait + 15)
        if not r.get("ok"):
            time.sleep(min((r.get("parameters") or {}).get("retry_after", 5), 300))
            return
        for u in r["result"]:
            try:
                self.handle(u)
            except Exception as e:      # one malformed update must not stop the rest; its text is not logged
                print(f"alfred: update {u.get('update_id')} skipped ({type(e).__name__})", flush=True)
            self.state["offset"] = u["update_id"] + 1
            self.save()
        self.purge()
        self.flush()
        self.save()


def main():
    env = os.environ
    token = env.get("ALFRED_TOKEN", "")
    if not token:
        sys.exit("alfred: ALFRED_TOKEN is not set (see ALFRED.md)")
    path = env.get("ALFRED_BUSINESS")
    desk = alfred_desk.Desk.load(path) if path else None
    direct = env.get("ALFRED_DIRECT") == "1"
    interp = None
    if env.get("ALFRED_TRANSLATE_URL"):
        interp = alfred_voice.Interpreter(env["ALFRED_TRANSLATE_URL"], env.get("ALFRED_STT_URL", ""), env.get("ALFRED_TTS_URL", ""),
                                          vocabulary=desk.vocabulary() if desk else "")
    bot = Alfred(Api(token), env.get("ALFRED_STATE") or os.path.expanduser("~/.local/state/alfred/state.json"),
                 owner_id=env.get("ALFRED_OWNER_ID") or 0, owner_name=env.get("ALFRED_OWNER_NAME") or "",
                 mode=env.get("ALFRED_MODE", "observe"), lang=env.get("ALFRED_LANG", "en"),
                 max_replies_per_day=int(env.get("ALFRED_MAX_REPLIES_PER_DAY") or (200 if desk else 20)), desk=desk, direct=direct, interp=interp,
                 worker_lang=env.get("ALFRED_WORKER_LANG"))
    print(f"alfred: mode {bot.mode}" + (f", desk of {desk.name}" if desk else "") + (", answering the bot's own chats" if direct else "")
          + (f", translating into {bot.worker_lang}" if bot.relaying else ", listening to voice notes" if interp else "") + ("" if bot.owner_id else ", no owner yet: send /start to the bot to get your id"), flush=True)
    while True:
        bot.poll()


if __name__ == "__main__":
    main()
