#!/usr/bin/env python3
"""Offline test of notice hours in the always-on agenda runner (workers/worker.py agenda-tick + avisos.py; WORKERS.md section 13).

Fake clock (every tick gets its `now`), `apply: direct` (no container), a fake Telegram Bot API on 127.0.0.1, the bot's token read
from a fake persist/.env. Covers: the type defaults (a reminder the person asked goes out at night; a follow-up the bot decided is
checked at its time and held for the window start, state esperando_horario, the entry paused); the task's own push (siempre at
night goes out, horario waits, nunca never pushes); the held items survive a restart of the runner (a fresh module); at the window
start several held items go out as ONE message per chat, each marked "checked HH:MM" and "sent 08:00", and the agenda entries
become listo; a failed send at the window start is tried again (never lost) and, after avisos.PUSH_TRIES, waits for the next
message; the daily digest goes once a day; the person's zone (people.<stack>.timezone) decides the window, not the machine's; the
operator's base reaches the stack side (.avisos-base.json); the config is validated; no text or token in the events.
Run: python3 -I worker_avisos_selftest.py
"""
import datetime
import http.server
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ES = json.load(open(os.path.join(HERE, "locales", "es", "worker_avisos_selftest.data.json"), encoding="utf-8"))
FROM = "desde"      # the stored keys of the notice settings
UNTIL = "hasta"
sys.path.insert(0, os.path.join(HERE, "workers"))
import agenda_file  # noqa: E402
import worker  # noqa: E402

FAILS = []
TG_TOKEN = "4343:fake-bot-token-avisos-selftest"
BA = "America/Argentina/Buenos_Aires"
MAD = "Europe/Madrid"


def ok(cond, what, detail=""):
    print(("ok   " if cond else "FAIL ") + what + ("" if cond else f"  {str(detail)[:1500]}"))
    if not cond:
        FAILS.append(what)


class Fake(http.server.BaseHTTPRequestHandler):
    seen = []
    fail = False

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        Fake.seen.append({"path": self.path, "body": body})
        good = True if self.path.endswith("/getMe") else not Fake.fail
        data = json.dumps({"ok": good, "result": {}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def sends():
    return [x for x in Fake.seen if x["path"].endswith("/sendMessage")]


def ts(y, mo, d, h, mi, tz=BA):
    return int(datetime.datetime(y, mo, d, h, mi, tzinfo=agenda_file.zone(tz)).timestamp())


def cron_at(t, tz=BA):
    d = datetime.datetime.fromtimestamp(t, agenda_file.zone(tz))
    return f"{d.minute} {d.hour} {d.day} {d.month} *"


def entry(aid, t, text, tz=BA, **kw):
    e = {"id": aid, "type": "recordatorio", "schedule": cron_at(t, tz), "params": {"text": text}, "label": text[:40],
         "created": t - 3600, "paused": False, "once": True, "tz": tz, "last_run": None, "last_state": None, "via": "aviso", "due": t}
    e.update(kw)
    return e


def write_agenda(wd, entries):
    json.dump({"v": 1, "next": 50, "entries": entries}, open(os.path.join(wd, ".agenda.json"), "w"))


def agenda(wd):
    return {e["id"]: e for e in json.load(open(os.path.join(wd, ".agenda.json")))["entries"]}


def queue(wd):
    try:
        return json.load(open(os.path.join(wd, ".avisos-cola.json")))
    except OSError:
        return {"items": []}


def events(state):
    try:
        return [json.loads(x) for x in open(os.path.join(state, "events.jsonl"))]
    except OSError:
        return []


def fresh_worker():
    """The runner as a new process would load it: a fresh module (and fresh avisos/agenda_file), state only from files."""
    for name in ("worker_fresh", "avisos", "agenda_file", "revista_job"):
        sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location("worker_fresh", os.path.join(HERE, "workers", "worker.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    tmp = tempfile.mkdtemp(prefix="avisos-worker-")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        run_all(tmp, f"http://127.0.0.1:{srv.server_address[1]}")
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + (f"{len(FAILS)} FAILED: " + "; ".join(FAILS) if FAILS else "all notice-hours runner checks passed"))
    return 1 if FAILS else 0


def run_all(tmp, bot_api):
    os.environ.update(HOME=os.path.join(tmp, "home"), BUS_CONFIG=os.path.join(tmp, "no-bus.json"))
    spaces = os.path.join(tmp, "spaces")
    wd, persist = {}, {}
    for s in ("ana", "eva"):
        wd[s], persist[s] = os.path.join(spaces, s, "workdir"), os.path.join(spaces, s, "persist")
        os.makedirs(wd[s])
        os.makedirs(os.path.join(persist[s], "cron"))
        with open(os.path.join(persist[s], ".env"), "w") as f:
            f.write(f"TELEGRAM_BOT_TOKEN={TG_TOKEN}\nTELEGRAM_ALLOWED_USERS=111,222\nNVIDIA_API_KEY=never-read-here\n")
        json.dump({"lang": "es"}, open(os.path.join(wd[s], ".prefs.json"), "w"))
    state = os.path.join(tmp, "state")
    cfg_raw = {"image": "img:t", "apply": "direct", "state_dir": state, "types": {},
               "people": {"ana": {"local_workdir": wd["ana"], "bot_api": bot_api},
                          "eva": {"local_workdir": wd["eva"], "bot_api": bot_api, "timezone": MAD,
                                  "avisos": {FROM: "08:00", UNTIL: "22:00", "push": {"recordatorio": "horario"}}}}}
    cfgfile = os.path.join(tmp, "workers.json")
    json.dump(cfg_raw, open(cfgfile, "w"))
    os.environ["WORKERS_CONFIG"] = cfgfile

    # --- config ----------------------------------------------------------------------------------------------------------------------
    ok(worker.validate(cfg_raw) == [], "config: people.<stack>.timezone and .avisos are valid", worker.validate(cfg_raw))
    bad = json.loads(json.dumps(cfg_raw))
    bad["people"]["eva"]["avisos"] = {FROM: "25:00", "push": {"novedades": "sometimes", "other": "siempre"}, "x": 1}
    bad["people"]["eva"]["timezone"] = "Mars/Olympus"
    errs = worker.validate(bad)
    ok(any("avisos.desde" in e for e in errs) and any("push.novedades" in e for e in errs) and any("push.other" in e for e in errs)
       and any("unknown key 'x'" in e for e in errs) and any("eva.timezone" in e for e in errs),
       "config: a bad time, a bad push value, an unknown type or key and an unknown zone are refused", errs)
    cfg = worker.load_config(cfgfile)

    # --- the night: 03:10 .. 03:40 (Buenos Aires, window 08:00-22:00 by default) ------------------------------------------------------
    day = (2026, 12, 2)
    t_seg, t_rec, t_hor, t_nun, t_sie = (ts(*day, 3, 10), ts(*day, 3, 15), ts(*day, 3, 20), ts(*day, 3, 25), ts(*day, 3, 30))
    write_agenda(wd["ana"], [
        entry("a1", t_seg, "SEGTEXT check how the render goes", tipo_aviso="seguimiento"),
        entry("a2", t_rec, "RECTEXT take the pill"),
        entry("a3", t_hor, "HORTEXT call grandma", push="horario"),
        entry("a4", t_nun, "NUNTEXT look at the list", push="nunca"),
        entry("a5", t_sie, "SIETEXT wake me", tipo_aviso="seguimiento", push="siempre"),
    ])
    Fake.seen.clear()
    for t in (t_seg, t_rec, t_hor, t_nun, t_sie):
        worker.cmd_agenda_tick(cfg, only="ana", spawn=False, now=t)
    a = agenda(wd["ana"])
    q = queue(wd["ana"])
    by_src = {it["src"].split(":")[1]: it for it in q["items"]}
    texts = [x["body"]["text"] for x in sends()]
    ok(any("RECTEXT" in t for t in texts) and any("SIETEXT" in t for t in texts) and not any(
        k in t for t in texts for k in ("SEGTEXT", "HORTEXT", "NUNTEXT")),
       "night: the asked reminder and a follow-up with push siempre went out; the follow-up, push horario and push nunca did not", texts)
    ok(a["a1"]["last_state"] == "esperando_horario" and a["a1"]["paused"] and a["a3"]["last_state"] == "esperando_horario"
       and a["a4"]["last_state"] == "proximo_mensaje" and a["a2"]["last_state"] == "listo" and a["a5"]["last_state"] == "listo",
       "night: the agenda says esperando_horario / proximo_mensaje / listo, and the once entries are paused",
       {k: (v["last_state"], v["paused"]) for k, v in a.items()})
    ok(by_src.get("a1", {}).get("state") == "esperando_horario" and by_src["a1"]["at"] == ts(*day, 8, 0)
       and by_src["a1"]["checked"] == t_seg and by_src.get("a3", {}).get("at") == ts(*day, 8, 0),
       "night: held items wait for 08:00 in the person's zone, checked at their own time", by_src)
    ok(by_src.get("a4", {}).get("state") == "proximo_mensaje" and by_src["a4"]["at"] is None,
       "night: push nunca waits only for the next message (no time)", by_src.get("a4"))
    held_evs = [e for e in events(state) if e["subject"] == "ev.worker.agenda.held"]
    ok(len(held_evs) == 3, "events: one 'held' per held notice", [e["subject"] for e in events(state)])

    # --- a restart: a fresh runner with only the files; 07:59 nothing, 08:00 ONE message -----------------------------------------------
    w2 = fresh_worker()
    cfg2 = w2.load_config(cfgfile)
    Fake.seen.clear()
    w2.cmd_agenda_tick(cfg2, only="ana", spawn=False, now=ts(*day, 7, 59))
    ok(not sends(), "restart: a fresh runner sends nothing at 07:59")
    w2.cmd_agenda_tick(cfg2, only="ana", spawn=False, now=ts(*day, 8, 0))
    msgs = sends()
    chats = sorted(x["body"]["chat_id"] for x in msgs)
    body = msgs[0]["body"]["text"] if msgs else ""
    ok(chats == ["111", "222"], "08:00: one message per allowed chat (several held items grouped)", chats)
    ok("SEGTEXT" in body and "HORTEXT" in body and "NUNTEXT" not in body and ES["group_count"] in body and ES["sent"] in body
       and ES["checked_1"] in body and ES["checked_2"] in body,
       "08:00: the group carries both held items, each marked checked HH:MM, sent 08:00 once on top", body)
    a, q = agenda(wd["ana"]), queue(wd["ana"])
    ok(a["a1"]["last_state"] == "listo" and a["a3"]["last_state"] == "listo", "08:00: the agenda entries are listo now",
       (a["a1"]["last_state"], a["a3"]["last_state"]))
    ok([it["src"].split(":")[1] for it in q["items"]] == ["a4"], "08:00: only the next-message item stays in the queue", q["items"])
    Fake.seen.clear()
    w2.cmd_agenda_tick(cfg2, only="ana", spawn=False, now=ts(*day, 8, 1))
    ok(not sends(), "08:01: nothing sent twice")
    rel = [e for e in events(state) if e["subject"] == "ev.worker.agenda.released"]
    blob = json.dumps(events(state))
    ok(rel and rel[-1]["data"].get("items") == 2 and not any(k in blob for k in ("SEGTEXT", "HORTEXT", "NUNTEXT", TG_TOKEN)),
       "events: 'released' with counts, never a text or the token", rel[-1:] if rel else blob[-300:])

    # --- a failed send at the window start: tried again, never lost; after PUSH_TRIES it waits for the next message -----------------
    day2 = (2026, 12, 3)
    t6 = ts(*day2, 1, 0)
    write_agenda(wd["ana"], [entry("a6", t6, "FAILTEXT check the backup", tipo_aviso="seguimiento")])
    w2.cmd_agenda_tick(cfg2, only="ana", spawn=False, now=t6)
    Fake.seen.clear()
    Fake.fail = True
    w2.cmd_agenda_tick(cfg2, only="ana", spawn=False, now=ts(*day2, 8, 0))
    it = next((x for x in queue(wd["ana"])["items"] if "FAILTEXT" in x["text"]), {})
    ok(it.get("state") == "esperando_horario" and it.get("tries") == 1 and it.get("at") == ts(*day2, 8, 0) + w2.avisos.RETRY_S
       and not it.get("lease"), "a failed send: kept, tried again after RETRY_S, the lease cleared", it)
    Fake.seen.clear()
    w2.cmd_agenda_tick(cfg2, only="ana", spawn=False, now=ts(*day2, 8, 2))
    ok(not sends(), "a failed send: not retried before its time")
    t = ts(*day2, 8, 5)
    for _ in range(w2.avisos.PUSH_TRIES):
        w2.cmd_agenda_tick(cfg2, only="ana", spawn=False, now=t)
        t += w2.avisos.RETRY_S
    it = next((x for x in queue(wd["ana"])["items"] if "FAILTEXT" in x["text"]), {})
    ok(it.get("state") == "proximo_mensaje" and it.get("at") is None, "after PUSH_TRIES failures: it waits for the next message, never dropped", it)
    Fake.fail = False

    # --- a runner that was down all day comes back at night: what is due is not pushed then, it waits for the next start --------------
    dn, qn = w2.hold_notice(cfg2, "ana", "trabajo", None, "DOWNTEXT render ready", ts(*day2, 3, 0), src="down1")
    Fake.seen.clear()
    w2.cmd_agenda_tick(cfg2, only="ana", spawn=False, now=ts(*day2, 23, 30))
    it = next((x for x in queue(wd["ana"])["items"] if "DOWNTEXT" in x["text"]), {})
    ok(qn and not sends() and it.get("at") == ts(2026, 12, 4, 8, 0) and it.get("state") == "esperando_horario",
       "a runner back at 23:30: the item held for 08:00 is not pushed at night, it moves to the next window start", (sends(), it))

    # --- the daily digest: once a day, inside the window ---------------------------------------------------------------------------------
    os.unlink(os.path.join(wd["ana"], ".avisos-cola.json"))
    day3 = (2026, 12, 4)
    d1, _ = w2.hold_notice(cfg2, "ana", "novedades", None, "NEWS1 new offers", ts(*day3, 4, 30), label="jobs", src="n1")
    d2, _ = w2.hold_notice(cfg2, "ana", "novedades", None, "NEWS2 magazine", ts(*day3, 7, 30), label="magazine", hm="07:30", src="n2")
    ok(d1["state"] == "resumen" and d1["at"] == ts(*day3, 8, 0) and d2["at"] == ts(*day3, 8, 0), "digest: night news wait for 08:00", (d1, d2))
    Fake.seen.clear()
    w2.cmd_agenda_tick(cfg2, only="ana", spawn=False, now=ts(*day3, 8, 0))
    body = sends()[0]["body"]["text"] if sends() else ""
    ok(len(sends()) == 2 and "NEWS1" in body and "NEWS2" in body, "digest: both in one message at 08:00", body)
    ok(queue(wd["ana"]).get("digest_last") == "2026-12-04", "digest: today's digest is marked (the person's local date)", queue(wd["ana"]).get("digest_last"))
    d3, _ = w2.hold_notice(cfg2, "ana", "novedades", None, "NEWS3 a story", ts(*day3, 9, 0), src="n3")
    ok(d3["action"] == "hold" and d3["at"] == ts(2026, 12, 5, 8, 0), "digest: news after today's digest wait for tomorrow's", d3)

    # --- the person's zone (eva: Madrid, the operator's base makes reminders 'horario') ------------------------------------------------
    t_early, t_ok = ts(2026, 12, 2, 6, 0, MAD), ts(2026, 12, 2, 8, 30, MAD)
    write_agenda(wd["eva"], [entry("a1", t_early, "EARLYTEXT", tz=BA), entry("a2", t_ok, "OKTEXT", tz=BA)])
    Fake.seen.clear()
    worker.cmd_agenda_tick(cfg, only="eva", spawn=False, now=t_early)
    eq = queue(wd["eva"])["items"]
    ok(not sends() and eq and eq[0]["at"] == ts(2026, 12, 2, 8, 0, MAD),
       "zone: 06:00 in Madrid (02:00 in the entry's own zone) is held until 08:00 Madrid: the person's zone decides", eq)
    worker.cmd_agenda_tick(cfg, only="eva", spawn=False, now=t_ok)
    texts = [x["body"]["text"] for x in sends()]
    ok(any("EARLYTEXT" in t and ES["early_marks"] in t for t in texts) and any("OKTEXT" in t for t in texts),
       "zone: a tick late in the window still sends the held one (both times in Madrid time) and the due one", texts)
    base = json.load(open(os.path.join(wd["eva"], ".avisos-base.json")))
    ok(base == {FROM: "08:00", UNTIL: "22:00", "push": {"recordatorio": "horario"}, "tz": MAD},
       ".avisos-base.json: the operator's default reaches the stack side with the zone", base)
    # the person's own choice wins over the operator's base
    json.dump({"push": {"recordatorio": "siempre"}}, open(os.path.join(wd["eva"], ".avisos.json"), "w"))
    t_n = ts(2026, 12, 3, 5, 0, MAD)
    write_agenda(wd["eva"], [entry("a3", t_n, "MINETEXT", tz=BA)])
    Fake.seen.clear()
    worker.cmd_agenda_tick(cfg, only="eva", spawn=False, now=t_n)
    ok(any("MINETEXT" in x["body"]["text"] for x in sends()), "the person's .avisos.json wins over the operator's base")

    # --- a queue that cannot be written: pushed now (never lost) -----------------------------------------------------------------------
    real = worker.avisos_call
    worker.avisos_call = lambda c, l, op, *a: None if op == "put" else real(c, l, op, *a)
    try:
        t_q = ts(2026, 12, 6, 3, 0)
        write_agenda(wd["ana"], [entry("a9", t_q, "QFAILTEXT", tipo_aviso="seguimiento")])
        Fake.seen.clear()
        worker.cmd_agenda_tick(cfg, only="ana", spawn=False, now=t_q)
        ok(any("QFAILTEXT" in x["body"]["text"] for x in sends()), "an unwritable queue: the follow-up is pushed at once instead of lost")
    finally:
        worker.avisos_call = real

    # --- held notices for a person who never chose a language: the operator's people.<stack>.lang ---------------------------------------
    json.dump({}, open(os.path.join(wd["ana"], ".prefs.json"), "w"))
    cfg["people"]["ana"]["lang"] = "es"
    day4 = (2026, 12, 8)
    write_agenda(wd["ana"], [entry("a10", ts(*day4, 3, 10), "LANGTEXT", tipo_aviso="seguimiento")])
    worker.cmd_agenda_tick(cfg, only="ana", spawn=False, now=ts(*day4, 3, 10))
    Fake.seen.clear()
    worker.cmd_agenda_tick(cfg, only="ana", spawn=False, now=ts(*day4, 8, 0))
    body = next((x["body"]["text"] for x in sends() if "LANGTEXT" in x["body"]["text"]), "")
    ok(ES["checked_1"] in body, "held notices: the marks are in people.<stack>.lang when the person chose none", body)


if __name__ == "__main__":
    sys.exit(main())
