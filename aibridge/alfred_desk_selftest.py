#!/usr/bin/env python3
"""Offline selftest of alfred_desk.py and of alfred.py with a business file. Synthetic business, fake clock."""
import contextlib
import datetime as dt
import io
import itertools
import os
import sys
import tempfile
import zoneinfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import alfred  # noqa: E402
import alfred_desk  # noqa: E402

OWNER, CONN = 1000, "c1"
TZ = zoneinfo.ZoneInfo("America/Argentina/Buenos_Aires")
FAILS = []


def check(name, got, want=True):
    if got != want:
        FAILS.append(name)
        print(f"FAIL {name}: got {got!r}, want {want!r}")


def at(day, hour):
    return dt.datetime(2026, 12, day, hour, 0, tzinfo=TZ).timestamp()


desk = alfred_desk.Desk.load(os.path.join(HERE, "alfred.example.json"))
NOW = at(14, 10)        # Monday, open


def ask(text, lang="es", now=NOW):
    person, lines, topics = desk.read(text, lang, now)
    return person, " | ".join(lines), topics


check("a served area", "Sí, trabajamos en Capital" in ask("¿Trabajan en capital?")[1])
r = ask("trabajan en Mar del Plata el 20/12? necesito durlock")[1]
check("another branch's area is referred", "example_mdp_bot" in r)
check("and nothing else is said for it", "20/12" not in r and "ARS" not in r)
check("an area not served", "No trabajamos en Córdoba" in ask("llegan a cordoba?")[1])
check("an unknown area is not invented", "te la confirma una persona" in ask("llegan a mi zona?")[1])
check("a working day is not promised", "La disponibilidad la confirma una persona" in ask("el 15/12 pueden?")[1])
check("a holiday", "no trabajamos" in ask("y el 25/12?")[1])
check("a Sunday", "no trabajamos" in ask("el domingo pueden?")[1])
r = ask("el 21/12 tienen lugar?")[1]
check("a full day goes to the fallback", "completo" in r and "example_mdp_bot" in r)
check("tomorrow, but not 'in the morning'", ("15/12" in ask("mañana pueden?")[1], ask("a la mañana pueden?")[1]), (True, ""))
check("a rough price with quantity", "desde ARS 500.000" in ask("cuanto sale 20 m2 de durlock")[1])
check("a unit price", "ARS 25.000 por m2" in ask("precio de una pared de yeso")[1])
check("no price in the file, none said", "te lo pasa una persona" in ask("arreglan un techo?")[1])
r = ask("tienen piso flotante?")[1]
check("out of stock goes elsewhere", "stock" in r and "example_pisos_bot" in r)
check("a price question with no known job", "qué trabajo es" in ask("me pasan un presupuesto?")[1])
check("asking for a person", [ask(t)[0] for t in ("quiero hablar con alguien", "me llaman? persona", "hola")], [True, True, False])
check("in russian", ("человек" and ask("позвоните мне", "ru")[0], "ARS" in ask("сколько стоит durlock", "ru")[1]), (True, True))
check("when open, in minutes", "en unos 30 minutos" in desk.eta("es", NOW))
check("after closing, the next opening", "15/12 09:00" in desk.eta("es", at(14, 20)))
check("on a Sunday, Monday", "14/12 09:00" in desk.eta("es", at(13, 11)))
check("what the owner set wins", "20 minutos" in desk.eta("es", at(14, 20), 20))
for bad in ({"zones": {"x": {"refer": "nobody"}}}, {"reasons": {"weather": None}}, {"hours": {"mon": "18:00-09:00"}},
            {"fallbacks": {"a": {"name": "A"}}}, {"items": [{"name": "x"}]}):
    try:
        alfred_desk.Desk({"name": "x", **bad})
        check(f"a mistake in the file stops the start: {bad}", False)
    except ValueError:
        pass


# what a review found
check("zones are shown as written", "En Mar del Plata no" in ask("mar del plata")[1])
check("thousands are thousands", "37.500.000" in ask("cuanto sale 1.500 m2 de durlock")[1])
check("a size is not a quantity", "por m2" in ask("durlock de 4 metros por 2,5 metros")[1])
check("units are not square metres", "por m2" in ask("3 unidades de pared")[1])
check("a long number is not echoed", len(ask("durlock " + "9" * 4000 + " m2")[1]) < 300)
check("a weekday beside a date is that date", ask("viernes 25/12")[2], ["25/12"])
check("a date in words", ask("el 25 de diciembre pueden?")[2], ["25/12"])
check("the day after tomorrow", ask("pasado mañana pueden?")[2], ["16/12"])
check("this morning is not tomorrow", ask("esta mañana les escribí")[2], [])
check("24/7 and half a metro are not dates", ask("atienden 24/7? necesito 1/2 metro")[2], [])
r = ask("estoy en av. Córdoba 1500, capital, cuanto sale 20 m2 de durlock")[1]
check("a street is not a zone", ("No trabajamos" in r, "500.000" in r), (False, True))
check("arrival time is not an area", ask("a qué hora llegan?")[1], "")
check("plural and spoken forms", (ask("me llaman?")[0], ask("llamame")[0], "500.000" in ask("precios de 20 m2 de paredes")[1],
                                  ask("trabajan los sábados?")[2]), (True, True, True, ["19/12"]))
for bad in ({"items": [{"name": "x", "keywords": ["x"], "price_from": 5}]}, {"hours": {"fri-mon": "09:00-10:00"}},
            {"zones": {"a": "true"}}):
    try:
        alfred_desk.Desk({"name": "x", **bad})
        check(f"refused at start: {bad}", False)
    except ValueError:
        pass


class FakeApi:
    def __init__(self):
        self.calls = []

    def __call__(self, method, params, timeout=20):
        self.calls.append((method, params))
        if method == "getBusinessConnection":
            return {"ok": True, "result": {"id": CONN, "user": {"id": OWNER}, "is_enabled": True, "rights": {"can_reply": True}}}
        return {"ok": True, "result": {}}

    def sent(self, chat):
        return [p["text"] for m, p in self.calls if m == "sendMessage" and p["chat_id"] == chat]


class World:
    def __init__(self, mode="reply", now=NOW, direct=False):
        self.clock, self.api, self.ids = [now], FakeApi(), itertools.count(1)
        self.bot = alfred.Alfred(self.api, os.path.join(tempfile.mkdtemp(), "state.json"), owner_id=OWNER, owner_name="Sam",
                                 mode=mode, lang="es", now=lambda: self.clock[0], pick=lambda words: words[0], desk=desk,
                                 max_replies_per_day=200, direct=direct)

    def write(self, text, chat=5, sender=None, **extra):
        self.clock[0] += 30
        self.bot.handle({"business_message": {"message_id": next(self.ids), "business_connection_id": CONN, "text": text,
                                              "chat": {"id": chat, "type": "private"},
                                              "from": sender or {"id": chat, "first_name": "Alex"}, **extra}})
        self.bot.flush()

    def command(self, text, chat=OWNER):
        self.clock[0] += 30
        self.bot.handle({"message": {"chat": {"id": chat, "type": "private"}, "from": {"id": chat}, "text": text}})
        self.bot.flush()


w = World()
w.write("hola")
check("greeting says it is automated and what it can do", "asistente automático" in w.api.sent(5)[-1] and "persona" in w.api.sent(5)[-1])
w.write("trabajan en capital?")
check("answered at once, no word asked", "Sí, trabajamos" in w.api.sent(5)[-1] and "girasol" not in w.api.sent(5)[-1])
check("introduces itself only once", "Soy Alfred" in w.api.sent(5)[-1], False)
check("the owner is not bothered by questions", w.api.sent(OWNER), [])
w.write("quiero hablar con una persona")
check("a person is behind the word", "girasol" in w.api.sent(5)[-1])
check("the desk's own wording", ("pasarte con una persona" in w.api.sent(5)[-1], "no soy" in w.api.sent(5)[-1]), (True, False))
w.write("y el 15/12 pueden?")
check("questions are still answered while it waits", "15/12" in w.api.sent(5)[-1])
w.write("girasol, soy Alex y quiero hacer una pared")
check("the customer hears when", "30 minutos" in w.api.sent(5)[-1] and "teléfono" in w.api.sent(5)[-1])
note = w.api.sent(OWNER)[-1]
check("the owner gets who, what was asked and what was said",
      all(x in note for x in ("Alex", "Capital", "15/12", "30 minutos", "> girasol")))
w.write("11 5555 0000, a la tarde")
check("the details reach the owner", "5555" in w.api.sent(OWNER)[-1] and "pedida" in w.api.sent(5)[-1])
w.write("trabajan en la plata?")
check("and questions keep working", "Sí, trabajamos en La Plata" in w.api.sent(5)[-1])
w.write("hola, estoy aca", sender={"id": OWNER})
before = len(w.api.sent(5))
w.write("trabajan en capital?")
check("once the person writes, Alfred is silent", len(w.api.sent(5)), before)

w = World(now=at(14, 20))
w.command("/eta 15")
w.write("persona")
w.write("girasol, soy Alex y quiero un presupuesto")
check("the owner's own time is what is said", "15 minutos" in w.api.sent(5)[-1])
w.command("/eta off")
w.write("persona")
check("without it, the opening hours", "15/12 09:00" in w.api.sent(5)[-1])

w = World()
for _ in range(4):
    w.write("asdf qwer")
check("what it cannot read: menu, one hint, then silence", len(w.api.sent(5)), 2)
w = World()
for i in range(alfred.DESK_CHAT_CAP + 5):
    w.clock[0] += 60
    w.write("trabajan en capital?")
check("a ceiling per customer", len(w.api.sent(5)), alfred.DESK_CHAT_CAP)
w = World()
w.write("trabajan en capital?", entities=[{"type": "url"}])
check("spam rules still come first", w.api.sent(5), [])
w = World(mode="observe")
w.write("trabajan en capital?")
check("observe: nothing to the customer, the answer to the owner",
      (w.api.sent(5), "Sí, trabajamos en Capital" in w.api.sent(OWNER)[-1]), ([], True))

# direct: people write to the bot itself; the owner rehearses with plain messages
w = World(mode="observe", direct=True)
w.command("trabajan en capital?", chat=7)
check("direct: whoever writes to the bot is answered, whatever the mode", "Sí, trabajamos" in w.api.sent(7)[-1])
check("direct: sent as the bot, not through an account", "business_connection_id" in w.api.calls[-1][1], False)
w.command("/status", chat=7)
check("direct: a stranger commands nothing", any("Modo:" in t for t in w.api.sent(7)), False)
for _ in range(alfred.DESK_CHAT_CAP + 3):
    w.command("trabajan en capital?")
check("direct: the owner rehearses without the ceiling", len(w.api.sent(OWNER)), alfred.DESK_CHAT_CAP + 3)
w.command("persona")
w.command("girasol, soy yo y quiero una pared")
check("direct: the whole call flow in one chat", any("pide hablar" in t for t in w.api.sent(OWNER)))
w.command("/reset")
check("reset forgets the rehearsal", str(OWNER) in w.bot.state["chats"], False)
w = World()
w.command("trabajan en capital?", chat=7)
check("without direct, the bot's own chat serves nobody", w.api.sent(7), [])

def passed(**kw):
    w = World(**kw)
    w.write("persona")
    w.write("girasol, soy Alex y quiero una pared")
    return w


for text in ("11 5555 0000, mañana a las 10", "pueden llamar a las 18", "llamen después de las 15"):
    w = passed()
    w.write(text)
    check(f"call details reach the owner: {text}", ("> " + text[:6]) in w.api.sent(OWNER)[-1] and "Anotado" in w.api.sent(5)[-1])
w = passed()
w.write("mi web es example.com/contacto", entities=[{"type": "url"}])
check("details with a link are not dropped as spam", "example[.]com" in w.api.sent(OWNER)[-1])
w = passed()
w.write("trabajan en capital?")
check("a question while details are pending is answered and passed on",
      ("Sí, trabajamos" in w.api.sent(5)[-1], "capital" in w.api.sent(OWNER)[-1]), (True, True))
w.write("11 5555 0000")
check("and the phone still arrives", "5555" in w.api.sent(OWNER)[-1])

w = World()
for _ in range(alfred.DESK_CHAT_CAP - 1):
    w.clock[0] += 60
    w.write("trabajan en capital?")
w.write("persona")
w.write("girasol, soy Alex y quiero una pared")
check("a customer at the ceiling still reaches a person", any("pide hablar" in t for t in w.api.sent(OWNER)))

w = World()
w.write("persona")
w.write("Soy Juan, quiero que me hagan una pared de durlock")
check("an answer without the word gets the price and the reminder", "25.000" in w.api.sent(5)[-1] and "girasol" in w.api.sent(5)[-1])

w = World()
w.bot.max_replies = 10
for chat in range(100, 130):
    w.write("trabajan en capital?", chat=chat)
w.write("quiero hablar con una persona")
check("questions cannot use up the way to a person", "girasol" in w.api.sent(5)[-1])
for chat in range(200, 205):
    w.write("persona", chat=chat)
check("a full ceiling is told to the owner once", len([t for t in w.api.sent(OWNER) if "tope" in t]), 1)

w = World(mode="observe")
for _ in range(40):
    w.write("persona")
check("observing: one chat cannot bury the owner", len(w.api.sent(OWNER)), alfred.REPORTS_CHAT)

# alfred.py finds its desk under python3 -I and refuses a broken file at start
out = io.StringIO()
bad = os.path.join(tempfile.mkdtemp(), "b.json")
with open(bad, "w") as f:
    f.write('{"name": "x", "zones": {"a": {"refer": "nobody"}}}')
os.environ.update(ALFRED_TOKEN="1:x", ALFRED_BUSINESS=bad)
try:
    with contextlib.redirect_stdout(out):
        alfred.main()
    check("a broken business file stops main", False)
except ValueError:
    pass

# Russian asks for a person in more than one grammatical case
for phrase in ("позовите человека", "соедините с менеджером", "дайте оператора", "хочу поговорить"):
    check("asks for a person: " + phrase, bool(alfred_desk.HUMAN.search(alfred_desk.fold(phrase))))

print("alfred desk selftest: " + (f"{len(FAILS)} FAILED" if FAILS else "all checks passed"))
sys.exit(1 if FAILS else 0)
