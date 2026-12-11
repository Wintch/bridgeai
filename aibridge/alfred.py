#!/usr/bin/env python3
"""Alfred: a screener for the private messages strangers send to one person's Telegram account.

The person (the owner) connects this bot to their own account (Telegram "Secretary Mode") for new chats from non-contacts.
Alfred climbs a short ladder with each stranger and tells the owner only about those who pass. No model, no tools, nothing
executed: fixed texts and fixed rules. It never deletes, never marks as read, and never hides anything: every message stays in
the owner's Telegram whatever Alfred decides. Setup, limits and what is stored: ALFRED.md.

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
import urllib.request

UPDATES = ["message", "business_connection", "business_message"]
MIN_REASON_WORDS = 4        # words besides the challenge word for an answer to say something
BLOCK_STRIKES = 3           # spam-looking messages before a chat is left alone for good
FLOOD_N, FLOOD_S = 6, 60    # this many messages inside this many seconds is one strike
BUFFER_CHARS = 600          # what an unfinished answer may keep; erased with the verdict
KEEP_DAYS = 30              # chats not passed or trusted are forgotten after this long without a message
OUTBOX_MAX = 200

SPAM = re.compile(
    r"\b(airdrop|crypto ?signals?|forex|binary options|guaranteed (profit|income)|earn \$?\d+|passive income"
    r"|ganancias? garantizadas?|ingresos pasivos|gan[aá] dinero)\b"
    r"|(пассивн\w+ доход|быстрый заработок|ставки на спорт|казино|заработ\w+ от \d)", re.I)

WORDS = {
    "es": ["girasol", "farol", "mandarina", "brújula", "tortuga", "ventana"],
    "en": ["sunflower", "lantern", "tangerine", "compass", "turtle", "window"],
    "ru": ["подсолнух", "фонарь", "мандарин", "компас", "черепаха", "окно"],
}

TEXTS = {
    "es": {
        "ask": "Hola. Soy Alfred, un asistente automático: no soy {owner}. Para avisarle de tu mensaje, contame en una respuesta quién "
               "sos y qué necesitás, e incluí la palabra «{word}». Lo que contestes se lo paso a {owner}.",
        "retry": "Me falta una parte: contame en pocas palabras quién sos y qué necesitás, e incluí la palabra «{word}».",
        "passed": "Listo, se lo paso. Cuándo contesta depende de {owner}; no puedo prometer plazos.",
        "notice": "Alfred: alguien pasó el filtro.\nDe: {who}\nEscribió (sin verificar, son sus palabras):\n{quote}",
        "would_ask": "Alfred (solo observo): a {who} le preguntaría quién es. Escribió:\n{quote}",
        "would_hold": "Alfred (solo observo): a {who} lo dejaría sin respuesta ({why}). Escribió:\n{quote}",
        "status": "Modo: {mode}. {paused}\nPreguntados: {asked}. Pasaron: {passed}. Retenidos: {held}. Bloqueados: {blocked}. "
                  "Tuyos: {trusted}. Avisos sin entregar: {outbox}.",
        "paused": "En pausa.", "running": "Activo.", "ok": "Listo.",
        "help": "/status, /pause, /resume",
    },
    "en": {
        "ask": "Hello. This is Alfred, an automated assistant: I am not {owner}. So that {owner} hears about your message, tell me in "
               "one reply who you are and what you need, and include the word “{word}”. What you answer is passed on to {owner}.",
        "retry": "One part is missing: say in a few words who you are and what you need, and include the word “{word}”.",
        "passed": "Done, I will pass it on. When there is an answer is up to {owner}; I cannot promise a time.",
        "notice": "Alfred: someone passed the filter.\nFrom: {who}\nThey wrote (unverified, their words):\n{quote}",
        "would_ask": "Alfred (observing only): I would ask {who} who they are. They wrote:\n{quote}",
        "would_hold": "Alfred (observing only): I would not answer {who} ({why}). They wrote:\n{quote}",
        "status": "Mode: {mode}. {paused}\nAsked: {asked}. Passed: {passed}. Held: {held}. Blocked: {blocked}. "
                  "Yours: {trusted}. Notices not delivered yet: {outbox}.",
        "paused": "Paused.", "running": "Running.", "ok": "Done.",
        "help": "/status, /pause, /resume",
    },
    "ru": {
        "ask": "Здравствуйте. Это Alfred, автоматический помощник: я не {owner}. Чтобы {owner} узнал о вашем сообщении, напишите в одном "
               "ответе, кто вы и что вам нужно, и добавьте слово «{word}». Ваш ответ будет передан: {owner}.",
        "retry": "Не хватает части: напишите коротко, кто вы и что вам нужно, и добавьте слово «{word}».",
        "passed": "Готово, передам. Когда будет ответ, решает {owner}; сроков обещать не могу.",
        "notice": "Alfred: кто-то прошёл фильтр.\nОт: {who}\nТекст (не проверено, слова отправителя):\n{quote}",
        "would_ask": "Alfred (только наблюдаю): спросил бы у {who}, кто это. Текст:\n{quote}",
        "would_hold": "Alfred (только наблюдаю): не отвечал бы {who} ({why}). Текст:\n{quote}",
        "status": "Режим: {mode}. {paused}\nСпрошено: {asked}. Прошли: {passed}. Задержаны: {held}. Заблокированы: {blocked}. "
                  "Ваши: {trusted}. Недоставленных уведомлений: {outbox}.",
        "paused": "Пауза.", "running": "Работает.", "ok": "Готово.",
        "help": "/status, /pause, /resume",
    },
}


def lang_of(code, default):
    short = str(code or "").lower()[:2]
    return short if short in TEXTS else default


def clean(text):
    """A stranger's text without control, direction or zero-width characters."""
    return "".join(c for c in str(text or "") if c == "\n" or unicodedata.category(c)[0] != "C")


def defang(text):
    """Links in a quoted text must not be one tap away."""
    text = re.sub(r"(?i)\bhttp", "hxxp", text)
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


def quote(text):
    text = defang(clean(text)).strip()[:BUFFER_CHARS] or "—"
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


class Alfred:
    def __init__(self, api, state_path, owner_id=0, owner_name="the owner", mode="observe", lang="en",
                 max_replies_per_day=20, now=time.time, pick=secrets.choice):
        self.api, self.path, self.now, self.pick = api, state_path, now, pick
        self.owner_id, self.owner_name = int(owner_id or 0), owner_name
        self.mode = "reply" if mode == "reply" else "observe"      # anything else observes: the safe side
        self.lang = lang if lang in TEXTS else "en"
        self.max_replies = max_replies_per_day
        self.state = {"offset": 0, "connections": {}, "chats": {}, "outbox": [], "replies": [], "paused": False}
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
        return TEXTS[lang or self.lang][key].format(owner=self.owner_name, **kw)

    # ---- sending
    def tell_owner(self, text):
        self.state["outbox"] = (self.state["outbox"] + [text])[-OUTBOX_MAX:]

    def flush(self):
        while self.state["outbox"]:
            r = self.api("sendMessage", {"chat_id": self.owner_id, "text": self.state["outbox"][0],
                                         "link_preview_options": {"is_disabled": True}})
            if not r.get("ok"):
                return False            # kept and retried: the owner may not have pressed Start yet
            self.state["outbox"].pop(0)
        return True

    def reply(self, conn_id, chat_id, text):
        """Send as the owner into the stranger's chat, within the daily cap. -> True when Telegram took it."""
        day_ago = self.now() - 86400
        self.state["replies"] = [t for t in self.state["replies"] if t > day_ago]
        if len(self.state["replies"]) >= self.max_replies:
            return False
        r = self.api("sendMessage", {"business_connection_id": conn_id, "chat_id": chat_id, "text": text,
                                     "link_preview_options": {"is_disabled": True}})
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
            self.command(update["message"])

    def setup(self, msg):
        """No owner configured yet: only tell a person their own id, so that they can configure it."""
        if (msg.get("chat") or {}).get("type") == "private" and str(msg.get("text", "")).startswith("/start"):
            self.api("sendMessage", {"chat_id": msg["chat"]["id"], "text": f"ALFRED_OWNER_ID={msg['from']['id']}"})

    def command(self, msg):
        if (msg.get("from") or {}).get("id") != self.owner_id or (msg.get("chat") or {}).get("type") != "private":
            return
        cmd = (str(msg.get("text") or "").split() or [""])[0]
        if cmd in ("/pause", "/resume"):
            self.state["paused"] = cmd == "/pause"
            self.tell_owner(self.say("ok"))
        elif cmd == "/status":
            count = {k: 0 for k in ("asked", "passed", "held", "blocked", "trusted", "new")}
            for c in self.state["chats"].values():
                count[c["state"]] += 1
            self.tell_owner(self.say("status", mode=self.mode, paused=self.say("paused" if self.state["paused"] else "running"),
                                     outbox=len(self.state["outbox"]), **count))
        else:
            self.tell_owner(self.say("help"))

    def stranger(self, msg):
        chat, sender = msg.get("chat") or {}, msg.get("from") or {}
        if chat.get("type") != "private" or msg.get("sender_business_bot"):
            return                                      # our own replies come back marked like this
        conn_id = str(msg.get("business_connection_id") or "")
        conn = self.connection(conn_id)
        if conn is None:
            return
        key = str(chat.get("id"))
        c = self.state["chats"].setdefault(key, {"state": "new", "strikes": 0, "times": [], "buffer": ""})
        c["seen"] = self.now()
        if sender.get("id") == self.owner_id:
            if not msg.get("is_from_offline"):          # an away or greeting message is not the owner choosing this chat
                c.update(state="trusted", buffer="", times=[])
            return
        if self.state["paused"] or c["state"] in ("passed", "trusted", "blocked"):
            return
        lang = lang_of(sender.get("language_code"), self.lang)
        why = suspicious(msg)
        if why == "link" and c["state"] == "asked" and answer_state(text_of(msg), c["word"])[0]:
            why = None                                  # an answer to the question may carry the person's own link
        why = why or self.flood(c, msg)
        if why:
            c["strikes"] += 1
            if c["strikes"] >= BLOCK_STRIKES:
                c.update(state="blocked", buffer="", times=[])
            elif c["state"] == "new":
                c["state"] = "held"
            if self.mode == "observe" and not c.get("told_hold"):
                c["told_hold"] = True
                self.tell_owner(self.say("would_hold", who=who(sender), why=why, quote=quote(text_of(msg))))
            return
        if self.mode == "observe" or not conn["can_reply"]:
            if not c.get("told_ask"):
                c["told_ask"] = True
                self.tell_owner(self.say("would_ask", who=who(sender), quote=quote(text_of(msg))))
            return
        if c["state"] in ("new", "held"):
            word = self.pick(WORDS[lang])
            if self.reply(conn_id, chat["id"], self.say("ask", lang, word=word)):
                c.update(state="asked", word=word, lang=lang, retried=False, buffer="")
            return                                      # not sent: the next message tries again
        c["buffer"] = (c["buffer"] + "\n" + clean(text_of(msg))).strip()[-BUFFER_CHARS:]
        has_word, says_why = answer_state(c["buffer"], c["word"])
        if has_word and says_why:
            self.tell_owner(self.say("notice", who=who(sender), quote=quote(c["buffer"])))
            self.reply(conn_id, chat["id"], self.say("passed", c["lang"]))
            c.update(state="passed", buffer="", times=[])
        elif (has_word or says_why or not text_of(msg)) and not c["retried"]:    # no text: a voice note, a photo
            c["retried"] = self.reply(conn_id, chat["id"], self.say("retry", c["lang"], word=c["word"]))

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
                               if c["state"] in ("passed", "trusted") or c.get("seen", 0) > old}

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
    bot = Alfred(Api(token), env.get("ALFRED_STATE") or os.path.expanduser("~/.local/state/alfred/state.json"),
                 owner_id=env.get("ALFRED_OWNER_ID") or 0, owner_name=env.get("ALFRED_OWNER_NAME") or "the owner",
                 mode=env.get("ALFRED_MODE", "observe"), lang=env.get("ALFRED_LANG", "en"),
                 max_replies_per_day=int(env.get("ALFRED_MAX_REPLIES_PER_DAY") or 20))
    print(f"alfred: mode {bot.mode}" + ("" if bot.owner_id else ", no owner yet: send /start to the bot to get your id"), flush=True)
    while True:
        bot.poll()


if __name__ == "__main__":
    main()
