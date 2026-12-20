#!/usr/bin/env python3
"""Offline selftest of alfred_desk.py and of alfred.py with a business file. Synthetic business, fake clock.

The business these checks run against is a Spanish one (the "business" entry of the es data file), so that its words are matched
the way a real one's are; what its customers type and read is in locales/<tag>/alfred_desk_selftest.data.json."""
import contextlib
import datetime as dt
import io
import itertools
import json
import os
import sys
import tempfile
import zoneinfo

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.pop("AIBRIDGE_LOCALES_DIR", None)      # the packs of this repository
sys.path.insert(0, HERE)
import alfred  # noqa: E402
import alfred_desk  # noqa: E402

OWNER, CONN = 1000, "c1"
TZ = zoneinfo.ZoneInfo("America/Argentina/Buenos_Aires")
FAILS = []
ES, RU = (alfred.L.data("alfred_desk_selftest", code) for code in ("es", "ru"))


def check(name, got, want=True):
    if got != want:
        FAILS.append(name)
        print(f"FAIL {name}: got {got!r}, want {want!r}")


def at(day, hour):
    return dt.datetime(2026, 12, day, hour, 0, tzinfo=TZ).timestamp()


BUSINESS = os.path.join(tempfile.mkdtemp(), "business.json")
with open(BUSINESS, "w", encoding="utf-8") as f:
    json.dump(ES["business"], f)
desk = alfred_desk.Desk.load(BUSINESS)
check("the shipped example business loads", bool(alfred_desk.Desk.load(os.path.join(HERE, "alfred.example.json")).vocabulary()))
NOW = at(14, 10)        # Monday, open


def ask(text, lang="es", now=NOW):
    person, lines, topics = desk.read(text, lang, now)
    return person, " | ".join(lines), topics


check("a served area", ES["served_a"] in ask(ES["served_q"])[1])
r = ask(ES["other_branch_q"])[1]
check("another branch's area is referred", "example_mdp_bot" in r)
check("and nothing else is said for it", "20/12" not in r and "ARS" not in r)
check("an area not served", ES["not_served_a"] in ask(ES["not_served_q"])[1])
check("an unknown area is not invented", ES["unknown_area_a"] in ask(ES["unknown_area_q"])[1])
check("a working day is not promised", ES["workday_a"] in ask(ES["workday_q"])[1])
check("a holiday", ES["closed_a"] in ask(ES["holiday_q"])[1])
check("a Sunday", ES["closed_a"] in ask(ES["sunday_q"])[1])
r = ask(ES["full_q"])[1]
check("a full day goes to the fallback", ES["full_a"] in r and "example_mdp_bot" in r)
check("tomorrow, but not 'in the morning'", ("15/12" in ask(ES["tomorrow_q"])[1], ask(ES["in_the_morning_q"])[1]), (True, ""))
check("a rough price with quantity", ES["quantity_a"] in ask(ES["quantity_q"])[1])
check("a unit price", ES["unit_price_a"] in ask(ES["unit_price_q"])[1])
check("no price in the file, none said", ES["no_price_a"] in ask(ES["no_price_q"])[1])
r = ask(ES["no_stock_q"])[1]
check("out of stock goes elsewhere", "stock" in r and "example_pisos_bot" in r)
check("a price question with no known job", ES["unknown_job_a"] in ask(ES["unknown_job_q"])[1])
check("asking for a person", [ask(t)[0] for t in ES["person_qs"]], [True, True, False])
check("in russian", (ask(RU["call_me_q"], "ru")[0], "ARS" in ask(RU["how_much_q"], "ru")[1]), (True, True))
check("when open, in minutes", ES["eta_open_a"] in desk.eta("es", NOW))
check("after closing, the next opening", "15/12 09:00" in desk.eta("es", at(14, 20)))
check("on a Sunday, Monday", "14/12 09:00" in desk.eta("es", at(13, 11)))
check("what the owner set wins", ES["eta_20_a"] in desk.eta("es", at(14, 20), 20))
for bad in ({"zones": {"x": {"refer": "nobody"}}}, {"reasons": {"weather": None}}, {"hours": {"mon": "18:00-09:00"}},
            {"fallbacks": {"a": {"name": "A"}}}, {"items": [{"name": "x"}]}):
    try:
        alfred_desk.Desk({"name": "x", **bad})
        check(f"a mistake in the file stops the start: {bad}", False)
    except ValueError:
        pass


# what a review found
check("zones are shown as written", ES["zone_as_written_a"] in ask("mar del plata")[1])
check("thousands are thousands", "37.500.000" in ask(ES["thousands_q"])[1])
check("a size is not a quantity", ES["per_m2_a"] in ask(ES["size_q"])[1])
check("units are not square metres", ES["per_m2_a"] in ask(ES["pieces_q"])[1])
check("a long number is not echoed", len(ask("durlock " + "9" * 4000 + " m2")[1]) < 300)
check("a weekday beside a date is that date", ask(ES["weekday_date_q"])[2], ["25/12"])
check("a date in words", ask(ES["worded_date_q"])[2], ["25/12"])
check("the day after tomorrow", ask(ES["after_tomorrow_q"])[2], ["16/12"])
check("this morning is not tomorrow", ask(ES["this_morning_q"])[2], [])
check("24/7 and half a metro are not dates", ask(ES["not_dates_q"])[2], [])
r = ask(ES["street_q"])[1]
check("a street is not a zone", (ES["not_served_start"] in r, "500.000" in r), (False, True))
check("arrival time is not an area", ask(ES["arrival_q"])[1], "")
check("plural and spoken forms", (ask(ES["call_q"])[0], ask(ES["call_me_q"])[0], "500.000" in ask(ES["plural_q"])[1],
                                  ask(ES["saturdays_q"])[2]), (True, True, True, ["19/12"]))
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
w.write(ES["greeting"])
check("greeting says it is automated and what it can do", ES["automated_a"] in w.api.sent(5)[-1] and ES["person"] in w.api.sent(5)[-1])
w.write(ES["capital_q"])
check("answered at once, no word asked", ES["yes_a"] in w.api.sent(5)[-1] and ES["word"] not in w.api.sent(5)[-1])
check("introduces itself only once", ES["intro_a"] in w.api.sent(5)[-1], False)
check("the owner is not bothered by questions", w.api.sent(OWNER), [])
w.write(ES["talk_q"])
check("a person is behind the word", ES["word"] in w.api.sent(5)[-1])
check("the desk's own wording", (ES["put_through_a"] in w.api.sent(5)[-1], ES["not_owner_a"] in w.api.sent(5)[-1]), (True, False))
w.write(ES["date_again_q"])
check("questions are still answered while it waits", "15/12" in w.api.sent(5)[-1])
w.write(ES["request"])
check("the customer hears when", ES["minutes_30"] in w.api.sent(5)[-1] and ES["phone_a"] in w.api.sent(5)[-1])
note = w.api.sent(OWNER)[-1]
check("the owner gets who, what was asked and what was said",
      all(x in note for x in ("Alex", "Capital", "15/12", ES["minutes_30"], ES["quoted_word"])))
w.write(ES["details"])
check("the details reach the owner", "5555" in w.api.sent(OWNER)[-1] and ES["requested_a"] in w.api.sent(5)[-1])
w.write(ES["plata_q"])
check("and questions keep working", ES["plata_a"] in w.api.sent(5)[-1])
w.write(ES["owner_here"], sender={"id": OWNER})
before = len(w.api.sent(5))
w.write(ES["capital_q"])
check("once the person writes, Alfred is silent", len(w.api.sent(5)), before)

w = World(now=at(14, 20))
w.command("/eta 15")
w.write(ES["person"])
w.write(ES["budget_request"])
check("the owner's own time is what is said", ES["minutes_15"] in w.api.sent(5)[-1])
w.command("/eta off")
w.write(ES["person"])
check("without it, the opening hours", "15/12 09:00" in w.api.sent(5)[-1])

w = World()
for _ in range(4):
    w.write("asdf qwer")
check("what it cannot read: menu, one hint, then silence", len(w.api.sent(5)), 2)
w = World()
for i in range(alfred.DESK_CHAT_CAP + 5):
    w.clock[0] += 60
    w.write(ES["capital_q"])
check("a ceiling per customer", len(w.api.sent(5)), alfred.DESK_CHAT_CAP)
w = World()
w.write(ES["capital_q"], entities=[{"type": "url"}])
check("spam rules still come first", w.api.sent(5), [])
w = World(mode="observe")
w.write(ES["capital_q"])
check("observe: nothing to the customer, the answer to the owner",
      (w.api.sent(5), ES["served_capital_a"] in w.api.sent(OWNER)[-1]), ([], True))

# direct: people write to the bot itself; the owner rehearses with plain messages
w = World(mode="observe", direct=True)
w.command(ES["capital_q"], chat=7)
check("direct: whoever writes to the bot is answered, whatever the mode", ES["yes_a"] in w.api.sent(7)[-1])
check("direct: sent as the bot, not through an account", "business_connection_id" in w.api.calls[-1][1], False)
w.command("/status", chat=7)
check("direct: a stranger commands nothing", any(ES["status_mode"] in t for t in w.api.sent(7)), False)
for _ in range(alfred.DESK_CHAT_CAP + 3):
    w.command(ES["capital_q"])
check("direct: the owner rehearses without the ceiling", len(w.api.sent(OWNER)), alfred.DESK_CHAT_CAP + 3)
w.command(ES["person"])
w.command(ES["owner_request"])
check("direct: the whole call flow in one chat", any(ES["asks_to_talk"] in t for t in w.api.sent(OWNER)))
w.command("/reset")
check("reset forgets the rehearsal", str(OWNER) in w.bot.state["chats"], False)
w = World()
w.command(ES["capital_q"], chat=7)
check("without direct, the bot's own chat serves nobody", w.api.sent(7), [])

def passed(**kw):
    w = World(**kw)
    w.write(ES["person"])
    w.write(ES["wall_request"])
    return w


for text in ES["call_details"]:
    w = passed()
    w.write(text)
    check(f"call details reach the owner: {text}", ("> " + text[:6]) in w.api.sent(OWNER)[-1] and ES["noted_a"] in w.api.sent(5)[-1])
w = passed()
w.write(ES["web_details"], entities=[{"type": "url"}])
check("details with a link are not dropped as spam", "example[.]com" in w.api.sent(OWNER)[-1])
w = passed()
w.write(ES["capital_q"])
check("a question while details are pending is answered and passed on",
      (ES["yes_a"] in w.api.sent(5)[-1], "capital" in w.api.sent(OWNER)[-1]), (True, True))
w.write("11 5555 0000")
check("and the phone still arrives", "5555" in w.api.sent(OWNER)[-1])

w = World()
for _ in range(alfred.DESK_CHAT_CAP - 1):
    w.clock[0] += 60
    w.write(ES["capital_q"])
w.write(ES["person"])
w.write(ES["wall_request"])
check("a customer at the ceiling still reaches a person", any(ES["asks_to_talk"] in t for t in w.api.sent(OWNER)))

w = World()
w.write(ES["person"])
w.write(ES["no_word"])
check("an answer without the word gets the price and the reminder", "25.000" in w.api.sent(5)[-1] and ES["word"] in w.api.sent(5)[-1])

w = World()
w.bot.max_replies = 10
for chat in range(100, 130):
    w.write(ES["capital_q"], chat=chat)
w.write(ES["talk_q"])
check("questions cannot use up the way to a person", ES["word"] in w.api.sent(5)[-1])
for chat in range(200, 205):
    w.write(ES["person"], chat=chat)
check("a full ceiling is told to the owner once", len([t for t in w.api.sent(OWNER) if ES["ceiling"] in t]), 1)

w = World(mode="observe")
for _ in range(40):
    w.write(ES["person"])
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
for phrase in RU["person_phrases"]:
    check("asks for a person: " + phrase, bool(alfred_desk.HUMAN.search(alfred_desk.fold(phrase))))

print("alfred desk selftest: " + (f"{len(FAILS)} FAILED" if FAILS else "all checks passed"))
sys.exit(1 if FAILS else 0)
