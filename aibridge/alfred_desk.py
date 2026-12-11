#!/usr/bin/env python3
"""Alfred's business desk: what a customer can be told right away, from one configuration file.

Zones, dates, rough prices, where else to go, and when a person can talk. Keyword matching only: no model, and nothing
is said that the file does not hold. Used by alfred.py when ALFRED_BUSINESS names a file. See ALFRED.md.
"""
import datetime as dt
import json
import re
import unicodedata
import zoneinfo

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
REASONS = ("zone", "date", "availability", "stock")

TEXTS = {
    "es": {
        "ask": "Para pasarte con una persona, contame en una respuesta quién sos y qué necesitás, e incluí la palabra «{word}».",
        "intro": "Soy Alfred, el asistente automático de {name}.",
        "menu": "Podés preguntarme por una zona, una fecha o un presupuesto, o escribir «persona» para hablar con alguien.",
        "lost": "Eso no lo sé contestar. Escribí «persona» y te paso con alguien.",
        "zone_yes": "Sí, trabajamos en {zone}.",
        "zone_no": "No trabajamos en {zone}.",
        "zone_refer": "En {zone} no atendemos nosotros.",
        "zone_unknown": "Esa zona no la tengo en la lista; te la confirma una persona.",
        "date_yes": "El {date} es día de trabajo. La disponibilidad la confirma una persona.",
        "date_no": "El {date} no trabajamos.",
        "date_full": "El {date} ya está completo.",
        "no_stock": "Ahora no tenemos stock de {item}.",
        "estimate": "Estimativo para {qty} {unit} de {item}: desde {currency} {total}. Lo confirma una persona.",
        "estimate_unit": "Estimativo de {item}: desde {currency} {price} por {unit}. Lo confirma una persona.",
        "no_price": "El precio de {item} te lo pasa una persona.",
        "which_job": "Contame qué trabajo es, la cantidad, la zona y para cuándo, o escribí «persona».",
        "refer": "Para eso te puede atender {who}: {contact}",
        "eta_minutes": "Una persona puede hablar con vos en unos {minutes} minutos.",
        "eta_at": "Una persona puede hablar con vos a partir del {when}.",
        "eta_later": "Una persona te contesta apenas pueda; todavía no puedo darte un horario.",
        "details": "Dejame un teléfono y el horario que te sirve para la llamada.",
        "noted": "Anotado. La llamada queda pedida; la confirma una persona.",
    },
    "en": {
        "ask": "To put you through to a person, tell me in one reply who you are and what you need, and include the word “{word}”.",
        "intro": "This is Alfred, the automated assistant of {name}.",
        "menu": "You can ask me about an area, a date or a quote, or write “person” to talk to someone.",
        "lost": "I cannot answer that. Write “person” and I will put you through.",
        "zone_yes": "Yes, we work in {zone}.",
        "zone_no": "We do not work in {zone}.",
        "zone_refer": "We do not serve {zone} ourselves.",
        "zone_unknown": "I do not have that area on my list; a person will confirm it.",
        "date_yes": "{date} is a working day. A person confirms availability.",
        "date_no": "We do not work on {date}.",
        "date_full": "{date} is already full.",
        "no_stock": "We have no {item} in stock right now.",
        "estimate": "Rough figure for {qty} {unit} of {item}: from {currency} {total}. A person confirms it.",
        "estimate_unit": "Rough figure for {item}: from {currency} {price} per {unit}. A person confirms it.",
        "no_price": "A person will give you the price of {item}.",
        "which_job": "Tell me the job, the quantity, the area and the date, or write “person”.",
        "refer": "{who} can help you with that: {contact}",
        "eta_minutes": "A person can talk to you in about {minutes} minutes.",
        "eta_at": "A person can talk to you from {when}.",
        "eta_later": "A person will answer as soon as they can; I cannot give you a time yet.",
        "details": "Leave me a phone number and the time that suits you for the call.",
        "noted": "Noted. The call is requested; a person confirms it.",
    },
    "ru": {
        "ask": "Чтобы передать вас сотруднику, напишите в одном ответе, кто вы и что вам нужно, и добавьте слово «{word}».",
        "intro": "Это Alfred, автоматический помощник: {name}.",
        "menu": "Спросите про район, дату или расчёт, или напишите «человек», чтобы поговорить с сотрудником.",
        "lost": "На это я ответить не могу. Напишите «человек», и я передам.",
        "zone_yes": "Да, мы работаем: {zone}.",
        "zone_no": "Мы не работаем: {zone}.",
        "zone_refer": "{zone} обслуживаем не мы.",
        "zone_unknown": "Этого района нет в списке; его подтвердит сотрудник.",
        "date_yes": "{date} — рабочий день. Свободное время подтвердит сотрудник.",
        "date_no": "{date} мы не работаем.",
        "date_full": "{date} уже всё занято.",
        "no_stock": "Сейчас нет в наличии: {item}.",
        "estimate": "Примерно за {qty} {unit}, {item}: от {total} {currency}. Подтвердит сотрудник.",
        "estimate_unit": "Примерно, {item}: от {price} {currency} за {unit}. Подтвердит сотрудник.",
        "no_price": "Цену ({item}) назовёт сотрудник.",
        "which_job": "Напишите, какая работа, объём, район и дата, или напишите «человек».",
        "refer": "С этим поможет {who}: {contact}",
        "eta_minutes": "Сотрудник сможет поговорить примерно через {minutes} мин.",
        "eta_at": "Сотрудник сможет поговорить начиная с {when}.",
        "eta_later": "Сотрудник ответит, как только сможет; время назвать пока не могу.",
        "details": "Оставьте телефон и удобное время для звонка.",
        "noted": "Записано. Звонок запрошен; сотрудник его подтвердит.",
    },
}

# matched against folded text (lower case, no accents; the Cyrillic short i folds to the plain one)
HUMAN = re.compile(r"\b(persona|humano|alguien|asesor|vendedor|hablar|llamada|llamar|llaman|llamen|llamame|llamenme|llamanos|human|person|someone|call me"
                   r"|phone call|человек(?:а|у|ом|е)?|поговорить|позвонить|позвоните|менеджер(?:а|у|ом|е)?|оператор(?:а|у|ом|е)?)\b")
ASKS_ZONE = re.compile(r"\b(zona|cubren|area|раион|раионе)\b|\bllegan (a|hasta)\b(?! las?\b)")
ASKS_PRICE = re.compile(r"\b(presupuestos?|precios?|cuanto (salen?|cuestan?|valen?|cobran)|cotizacion|cotizar|quote|price|how much"
                        r"|цена|стоимость|сколько стоит)\b")
QUANTITY = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3}){1,2}(?:,\d{1,2})?|\d{1,7}(?:[.,]\d{1,2})?)\s*"
                      r"(m2|metros? cuadrados?|metros?|unidades|unidad)\b")
DIMENSIONS = re.compile(r"\d\s*(?:m|mts?|metros?)?\s*(?:x|por)\s*\d")      # "4 x 2,5": a size, not a quantity
NUMERIC_DATE = re.compile(r"\b(?!24/7\b)(?:(\d{4})-(\d{2})-(\d{2})|(\d{1,2})/(\d{1,2})(?:/(\d{4}))?)\b"
                          r"(?!\s*(?:m2|metros?|kg|litros?)\b)")
MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre", "noviembre",
          "diciembre"]
WORDED_DATE = re.compile(r"\b(\d{1,2}) de (" + "|".join(MONTHS) + r")\b")
STREET = r"(?<!av )(?<!av\. )(?<!avenida )(?<!calle )"
WEEKDAYS = {"lunes": 0, "martes": 1, "miercoles": 2, "jueves": 3, "viernes": 4, "sabado": 5, "domingo": 6, "monday": 0,
            "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}


def fold(text):
    plain = "".join(c for c in str(text or "") if unicodedata.category(c)[0] != "C" or c == "\n")
    return "".join(c for c in unicodedata.normalize("NFKD", plain.casefold()) if not unicodedata.combining(c))


def mentions(text, name):
    """A word or phrase, singular or plural."""
    return re.search(r"(?<!\w)" + re.escape(fold(name)) + r"(?:e?s)?(?!\w)", text) is not None


def names_place(text, zone):
    """The zone as a place: not as a street ("av. Córdoba", "Córdoba 1500")."""
    number = r"(?!\s+\d{3,5}\b(?!\s*(?:m2|metros?|unidades)))"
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
        worded = [("", "", "", d, str(MONTHS.index(m) + 1), "") for d, m in WORDED_DATE.findall(text)]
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
        if re.search(r"\b(hoy|today|сегодня)\b", text):
            found.append(today)
        if re.search(r"\bpasado manana\b", text):
            found.append(today + dt.timedelta(days=2))
        elif re.search(r"\b(tomorrow|завтра)\b|(?<!la )(?<!esta )\bmanana\b", text):
            found.append(today + dt.timedelta(days=1))
        if not (worded or NUMERIC_DATE.search(text)):       # "viernes 25/12" is one date, the written one
            for word, weekday in WEEKDAYS.items():
                if mentions(text, word):
                    found.append(today + dt.timedelta(days=(weekday - today.weekday()) % 7 or 7))
        return list(dict.fromkeys(found))[:3]

    def refer(self, lang, key):
        f = self.fallbacks.get(key)
        return [TEXTS[lang]["refer"].format(who=f["name"], contact=f["contact"])] if f else []

    def read(self, raw, lang, now):
        """-> (wants a person, lines that answer, topics for whoever takes the call)."""
        text, say = fold(raw), TEXTS[lang]
        lines, topics, elsewhere = [], [], False
        zones = [z for z in self.zones if names_place(text, z)]
        for z in zones:
            value, shown = self.zones[z], z if z != z.lower() else z.title()
            topics.append(shown)
            if value is True:
                lines.append(say["zone_yes"].format(zone=shown))
            elif isinstance(value, dict):
                elsewhere = True
                lines += [say["zone_refer"].format(zone=shown)] + self.refer(lang, value["refer"])
            else:
                elsewhere = True
                lines += [say["zone_no"].format(zone=shown)] + self.refer(lang, self.reasons.get("zone"))
        if not zones and ASKS_ZONE.search(text):
            lines += [say["zone_unknown"]] + self.refer(lang, self.reasons.get("zone"))
        if elsewhere:                                   # dates and prices are the other branch's to say
            return bool(HUMAN.search(text)), lines, topics
        for day in self.dates_in(text, now):
            shown = day.strftime("%d/%m")
            topics.append(shown)
            if day in self.closed or day.weekday() not in self.hours:
                lines += [say["date_no"].format(date=shown)] + self.refer(lang, self.reasons.get("date"))
            elif day in self.full:
                lines += [say["date_full"].format(date=shown)] + self.refer(lang, self.reasons.get("availability"))
            else:
                lines.append(say["date_yes"].format(date=shown))
        items = [i for i in self.items if any(mentions(text, k) for k in i["keywords"])]
        plain = NUMERIC_DATE.sub(" ", text)
        found = None if DIMENSIONS.search(plain) else QUANTITY.search(plain)
        for i in items:
            name = i["name"]
            counted = "unidad" if found and found.group(2).startswith("unidad") else "m2"
            quantity = found if found and fold(i.get("unit", "")) == counted else None       # 3 units are not 3 m2
            topics.append((name + (f" {quantity.group(1)} {i['unit']}" if quantity else ""))[:60])
            if i.get("in_stock") is False:
                lines += [say["no_stock"].format(item=name)] + self.refer(lang, i.get("refer") or self.reasons.get("stock"))
            elif "price_from" not in i:
                lines.append(say["no_price"].format(item=name))
            elif quantity:
                number = quantity.group(1)
                if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", number):     # 1.500 is fifteen hundred
                    number = number.replace(".", "")
                total = float(number.replace(",", ".")) * i["price_from"]
                lines.append(say["estimate"].format(qty=quantity.group(1), unit=i["unit"], item=name, currency=i["currency"],
                                                    total=money(total)))
            else:
                lines.append(say["estimate_unit"].format(item=name, currency=i["currency"], price=money(i["price_from"]),
                                                         unit=i["unit"]))
        if not items and ASKS_PRICE.search(text):
            lines.append(say["which_job"])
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
        say, here = TEXTS[lang], self.local(now)
        span = self.hours.get(here.weekday())
        is_open = bool(span) and here.date() not in self.closed and span[0] <= here.time() < span[1]
        if minutes or is_open:
            return say["eta_minutes"].format(minutes=minutes or self.minutes)
        opening = self.next_opening(now)
        return say["eta_at"].format(when=opening.strftime("%d/%m %H:%M")) if opening else say["eta_later"]
