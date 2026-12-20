#!/usr/bin/env python3
"""Alfred's business desk: what a customer can be told right away, from one configuration file.

Zones, dates, rough prices, where else to go, and when a person can talk. Keyword matching only: no model, and nothing
is said that the file does not hold. Used by alfred.py when ALFRED_BUSINESS names a file. See ALFRED.md.

Languages: the replies are written here in English and translated by the language packs (locales/README.md). What a customer
types is recognized in every installed language (locales/<tag>/alfred_desk.data.json). aibridge_lang.py and locales/ come from
the repository, or from copies beside this file; without them everything is in English.
"""
import datetime as dt
import importlib.util
import json
import os
import re
import sys
import unicodedata
import zoneinfo

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
REASONS = ("zone", "date", "availability", "stock")
HERE = os.path.dirname(os.path.abspath(__file__))
LANG_PLACES = (HERE, "/usr/local/lib/aibridge")      # beside this file (the repository, a copy), else where the bot's image has it
AREA = "alfred_desk"                                 # this module's messages and words inside each language pack


class _English:
    """Stands in for aibridge_lang where it is not installed: every reply is the source text, English."""
    mark = staticmethod(lambda text: text)
    markc = staticmethod(lambda context, text: text)
    available = staticmethod(lambda: {"en": {"name": "English"}})
    pack_file = staticmethod(lambda code, name: None)
    data = staticmethod(lambda area, code: {})
    words = staticmethod(lambda area, key: [])

    def tr(self, text, code=None, /, **values):
        return re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)

    def trc(self, context, text, code=None, /, **values):
        return self.tr(text, code, **values)


def _lang_module(places=LANG_PLACES):
    """aibridge_lang.py, with the locales/ folder beside it, else the stand-in."""
    for folder in places:
        path = os.path.join(folder, "aibridge_lang.py")
        if os.path.isfile(path):
            try:
                spec = importlib.util.spec_from_file_location("aibridge_lang", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
            except Exception as exc:      # a broken copy must not take Alfred down
                print(f"alfred: cannot load {path} ({type(exc).__name__}): everything is in English", file=sys.stderr)
    return _English()


L = _lang_module()

TXT = {   # what the customer reads, in their language (locales/)
    "ask": L.mark("To put you through to a person, tell me in one reply who you are and what you need, and include the word “{word}”."),
    "intro": L.mark("This is Alfred, the automated assistant of {name}."),
    "menu": L.mark("You can ask me about an area, a date or a quote, or write “person” to talk to someone."),
    "lost": L.mark("I cannot answer that. Write “person” and I will put you through."),
    "zone_yes": L.mark("Yes, we work in {zone}."),
    "zone_no": L.mark("We do not work in {zone}."),
    "zone_refer": L.mark("We do not serve {zone} ourselves."),
    "zone_unknown": L.mark("I do not have that area on my list; a person will confirm it."),
    "date_yes": L.mark("{date} is a working day. A person confirms availability."),
    "date_no": L.mark("We do not work on {date}."),
    "date_full": L.mark("{date} is already full."),
    "no_stock": L.mark("We have no {item} in stock right now."),
    "estimate": L.mark("Rough figure for {qty} {unit} of {item}: from {currency} {total}. A person confirms it."),
    "estimate_unit": L.mark("Rough figure for {item}: from {currency} {price} per {unit}. A person confirms it."),
    "no_price": L.mark("A person will give you the price of {item}."),
    "which_job": L.mark("Tell me the job, the quantity, the area and the date, or write “person”."),
    "refer": L.mark("{who} can help you with that: {contact}"),
    "eta_minutes": L.mark("A person can talk to you in about {minutes} minutes."),
    "eta_at": L.mark("A person can talk to you from {when}."),
    "eta_later": L.mark("A person will answer as soon as they can; I cannot give you a time yet."),
    "details": L.mark("Leave me a phone number and the time that suits you for the call."),
    "noted": L.mark("Noted. The call is requested; a person confirms it."),
}

# What a customer types, matched against folded text (lower case, no accents; the Cyrillic short i folds to the plain one). This
# is the built-in copy of locales/en/alfred_desk.data.json, for a copy without packs; each installed language adds its own.
ENGLISH = {
    "person": ["human", "person", "someone", "call me", "phone call"],          # asks for a person
    "area": ["area"],                                                           # asks whether a place is served
    "price": ["quote", "price", "how much"],
    "today": ["today"],
    "tomorrow": ["tomorrow"],
    "day_after_tomorrow": [],
    "weekdays": ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"],      # Monday first
    "months": [],                               # January first; with "worded_date", a date written in words
    "worded_date": "",                          # a pattern: group 1 the day, group 2 {months}
    "area_units": ["m2"],                       # after a number: a quantity of surface or length
    "count_units": [],                          # after a number: a quantity of pieces
    "count_unit_names": [],                     # what a business file writes as "unit" for something sold by the piece
    "not_a_date_before": ["m2", "kg"],          # "1/2" followed by one of these is a measure
    "units_after_number": ["m2"],               # "<place> 1500 <unit>" is a place and a quantity, not a street number
    "dimension_units": ["m"],                   # "4 m x 2" is a size, not a quantity
    "dimension_by": ["x"],
    "street_prefixes": [],                      # "<prefix> <zone>" is a street, not the zone
}


def say(lang, key, /, **values):
    """The desk's reply `key` in language `lang`."""
    return L.tr(TXT[key], lang, **values)


def languages():
    """The languages Alfred has texts in: English, and every installed pack that translates alfred.py."""
    return ["en"] + [c for c in L.available() if c != "en" and L.pack_file(c, "alfred.json") != L.pack_file("en", "alfred.json")]


def words(area, key, english):
    """What a person may type for `key`, in every installed language; the built-in English without packs."""
    return L.words(area, key) or list(english[key])


def local(area, lang, key, english):
    """One language's own value of `key`, else English's."""
    return L.data(area, lang).get(key) or L.data(area, "en").get(key) or english[key]


def per_language(key):
    """[(pack data, value of `key`)] of every installed language that has one, English last."""
    found = [(d, d[key]) for d in (L.data(AREA, c) for c in sorted(L.available(), key=lambda c: (c == "en", c))) if d.get(key)]
    return found or ([(ENGLISH, ENGLISH[key])] if ENGLISH[key] else [])


def any_of(entries):
    """One pattern out of several; one that matches nothing when there is none."""
    return "(?:" + "|".join(entries) + ")" if entries else "(?!)"


def _typed(key):
    return words(AREA, key, ENGLISH)


HUMAN = re.compile(r"\b" + any_of(_typed("person")) + r"\b")
ASKS_ZONE = re.compile(r"\b" + any_of(_typed("area")) + r"\b")
ASKS_PRICE = re.compile(r"\b" + any_of(_typed("price")) + r"\b")
TODAY = re.compile(r"\b" + any_of(_typed("today")) + r"\b")
TOMORROW = re.compile(r"\b" + any_of(_typed("tomorrow")) + r"\b")
DAY_AFTER = re.compile(r"\b" + any_of(_typed("day_after_tomorrow")) + r"\b")
COUNTED = re.compile(any_of(_typed("count_units")))
QUANTITY = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3}){1,2}(?:,\d{1,2})?|\d{1,7}(?:[.,]\d{1,2})?)\s*"
                      r"(" + any_of(_typed("area_units") + _typed("count_units")) + r")\b")
DIMENSIONS = re.compile(r"\d\s*" + any_of(_typed("dimension_units")) + r"?\s*" + any_of(_typed("dimension_by")) + r"\s*\d")  # a size
NUMERIC_DATE = re.compile(r"\b(?!24/7\b)(?:(\d{4})-(\d{2})-(\d{2})|(\d{1,2})/(\d{1,2})(?:/(\d{4}))?)\b"
                          r"(?!\s*" + any_of(_typed("not_a_date_before")) + r"\b)")
WORDED_DATES = [(re.compile(r"\b" + pattern.replace("{months}", "|".join(d["months"])) + r"\b"), d["months"])
                for d, pattern in per_language("worded_date") if len(d.get("months") or []) == 12]
STREET = "".join(f"(?<!{re.escape(w)} )" for w in _typed("street_prefixes"))
AFTER_STREET_NUMBER = any_of(_typed("units_after_number"))
WEEKDAYS = {word: day for _, names in per_language("weekdays") for day, word in enumerate(names[:7])}


def fold(text):
    plain = "".join(c for c in str(text or "") if unicodedata.category(c)[0] != "C" or c == "\n")
    return "".join(c for c in unicodedata.normalize("NFKD", plain.casefold()) if not unicodedata.combining(c))


def mentions(text, name):
    """A word or phrase, singular or plural."""
    return re.search(r"(?<!\w)" + re.escape(fold(name)) + r"(?:e?s)?(?!\w)", text) is not None


def names_place(text, zone):
    """The zone as a place: not as a street ("av. Córdoba", "Córdoba 1500")."""
    number = r"(?!\s+\d{3,5}\b(?!\s*" + AFTER_STREET_NUMBER + "))"
    return re.search(STREET + r"(?<!\w)" + re.escape(fold(zone)) + r"(?!\w)" + number, text) is not None


def money(value):
    return f"{value:,.0f}".replace(",", ".")


class Desk:
    def __init__(self, cfg):
        """A mistake in the file stops Alfred at start, not in front of a customer."""
        self.name = str(cfg["name"])
        self.zone = zoneinfo.ZoneInfo(cfg.get("timezone", "UTC"))
        self.minutes = int(cfg.get("answer_within_minutes", 60))
        self.hours = self.parse_hours(cfg.get("hours") or {})
        self.closed = {dt.date.fromisoformat(d) for d in cfg.get("closed_dates", [])}
        self.full = {dt.date.fromisoformat(d) for d in cfg.get("full_dates", [])}
        self.zones = cfg.get("zones") or {}
        self.items = cfg.get("items") or []
        self.fallbacks = cfg.get("fallbacks") or {}
        self.reasons = cfg.get("reasons") or {}
        self.words = [str(w) for w in cfg.get("vocabulary", [])]      # trade words a speech recogniser would not guess
        for z, v in self.zones.items():
            if not (isinstance(v, bool) or isinstance(v, dict) and v.get("refer")):
                raise ValueError(f"zone {z}: true, false or {{\"refer\": ...}}")
        for i in self.items:
            if "price_from" in i and not (isinstance(i["price_from"], (int, float)) and i.get("unit") and i.get("currency")):
                raise ValueError("a price needs a number, a unit and a currency")
        refs = [v["refer"] for v in self.zones.values() if isinstance(v, dict)]
        refs += [i["refer"] for i in self.items if i.get("refer")] + [r for r in self.reasons.values() if r]
        missing = sorted(set(refs) - set(self.fallbacks))
        if missing:
            raise ValueError("no such fallback: " + ", ".join(missing))
        if set(self.reasons) - set(REASONS):
            raise ValueError("reasons are: " + ", ".join(REASONS))
        for key, f in self.fallbacks.items():
            if not (f.get("name") and f.get("contact")):
                raise ValueError(f"fallback {key} needs a name and a contact")
        for i in self.items:
            if not (i.get("name") and i.get("keywords")):
                raise ValueError("every item needs a name and keywords")

    def vocabulary(self):
        """The business's own words, as a spelling hint for voice notes."""
        words = self.words + [i["name"] for i in self.items] + [k for i in self.items for k in i["keywords"]] + list(self.zones)
        return ", ".join(dict.fromkeys(words))

    @classmethod
    def load(cls, path):
        with open(path, encoding="utf-8") as f:
            return cls(json.load(f))

    @staticmethod
    def parse_hours(spec):
        """{"mon-fri": "09:00-18:00"} -> {weekday: (from, to)}."""
        out = {}
        for days, span in spec.items():
            first, _, last = days.partition("-")
            start, end = (dt.time.fromisoformat(t) for t in span.split("-"))
            if start >= end:
                raise ValueError(f"hours {days}: the opening must come before the closing")
            if DAYS.index(first) > DAYS.index(last or first):
                raise ValueError(f"hours {days}: days go from mon to sun")
            for day in range(DAYS.index(first), DAYS.index(last or first) + 1):
                out[day] = (start, end)
        return out

    def local(self, now):
        return dt.datetime.fromtimestamp(now, self.zone)

    def dates_in(self, text, now):
        today, found = self.local(now).date(), []
        worded = [("", "", "", d, str(months.index(m) + 1), "") for pattern, months in WORDED_DATES for d, m in pattern.findall(text)]
        for y, m, d, d2, m2, y2 in NUMERIC_DATE.findall(text) + worded:
            try:
                if y:
                    day = dt.date(int(y), int(m), int(d))
                else:
                    day = dt.date(int(y2 or today.year), int(m2), int(d2))
                    if not y2 and day < today:
                        day = day.replace(year=today.year + 1)
                found.append(day)
            except ValueError:
                pass                                    # 31/02 and the like are not dates
        if TODAY.search(text):
            found.append(today)
        if DAY_AFTER.search(text):
            found.append(today + dt.timedelta(days=2))
        elif TOMORROW.search(text):
            found.append(today + dt.timedelta(days=1))
        if not (worded or NUMERIC_DATE.search(text)):       # "viernes 25/12" is one date, the written one
            for word, weekday in WEEKDAYS.items():
                if mentions(text, word):
                    found.append(today + dt.timedelta(days=(weekday - today.weekday()) % 7 or 7))
        return list(dict.fromkeys(found))[:3]

    def refer(self, lang, key):
        f = self.fallbacks.get(key)
        return [say(lang, "refer", who=f["name"], contact=f["contact"])] if f else []

    def read(self, raw, lang, now):
        """-> (wants a person, lines that answer, topics for whoever takes the call)."""
        text = fold(raw)
        lines, topics, elsewhere = [], [], False
        zones = [z for z in self.zones if names_place(text, z)]
        for z in zones:
            value, shown = self.zones[z], z if z != z.lower() else z.title()
            topics.append(shown)
            if value is True:
                lines.append(say(lang, "zone_yes", zone=shown))
            elif isinstance(value, dict):
                elsewhere = True
                lines += [say(lang, "zone_refer", zone=shown)] + self.refer(lang, value["refer"])
            else:
                elsewhere = True
                lines += [say(lang, "zone_no", zone=shown)] + self.refer(lang, self.reasons.get("zone"))
        if not zones and ASKS_ZONE.search(text):
            lines += [say(lang, "zone_unknown")] + self.refer(lang, self.reasons.get("zone"))
        if elsewhere:                                   # dates and prices are the other branch's to say
            return bool(HUMAN.search(text)), lines, topics
        for day in self.dates_in(text, now):
            shown = day.strftime("%d/%m")
            topics.append(shown)
            if day in self.closed or day.weekday() not in self.hours:
                lines += [say(lang, "date_no", date=shown)] + self.refer(lang, self.reasons.get("date"))
            elif day in self.full:
                lines += [say(lang, "date_full", date=shown)] + self.refer(lang, self.reasons.get("availability"))
            else:
                lines.append(say(lang, "date_yes", date=shown))
        items = [i for i in self.items if any(mentions(text, k) for k in i["keywords"])]
        plain = NUMERIC_DATE.sub(" ", text)
        found = None if DIMENSIONS.search(plain) else QUANTITY.search(plain)
        for i in items:
            name = i["name"]
            pieces = found and COUNTED.fullmatch(found.group(2))
            units = _typed("count_unit_names") if pieces else ["m2"]
            quantity = found if found and fold(i.get("unit", "")) in units else None       # 3 units are not 3 m2
            topics.append((name + (f" {quantity.group(1)} {i['unit']}" if quantity else ""))[:60])
            if i.get("in_stock") is False:
                lines += [say(lang, "no_stock", item=name)] + self.refer(lang, i.get("refer") or self.reasons.get("stock"))
            elif "price_from" not in i:
                lines.append(say(lang, "no_price", item=name))
            elif quantity:
                number = quantity.group(1)
                if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", number):     # 1.500 is fifteen hundred
                    number = number.replace(".", "")
                total = float(number.replace(",", ".")) * i["price_from"]
                lines.append(say(lang, "estimate", qty=quantity.group(1), unit=i["unit"], item=name, currency=i["currency"],
                                 total=money(total)))
            else:
                lines.append(say(lang, "estimate_unit", item=name, currency=i["currency"], price=money(i["price_from"]),
                                 unit=i["unit"]))
        if not items and ASKS_PRICE.search(text):
            lines.append(say(lang, "which_job"))
        return bool(HUMAN.search(text)), lines, topics

    def next_opening(self, now):
        here = self.local(now)
        for ahead in range(15):
            day = here.date() + dt.timedelta(days=ahead)
            span = self.hours.get(day.weekday())
            if span and day not in self.closed and (ahead or here.time() < span[0]):
                return dt.datetime.combine(day, span[0], self.zone)
        return None

    def eta(self, lang, now, minutes=None):
        """When a person can talk: what the owner just set, else the opening hours."""
        here = self.local(now)
        span = self.hours.get(here.weekday())
        is_open = bool(span) and here.date() not in self.closed and span[0] <= here.time() < span[1]
        if minutes or is_open:
            return say(lang, "eta_minutes", minutes=minutes or self.minutes)
        opening = self.next_opening(now)
        return say(lang, "eta_at", when=opening.strftime("%d/%m %H:%M")) if opening else say(lang, "eta_later")
