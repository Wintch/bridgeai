#!/usr/bin/env python3
"""Offline test of the always-on agenda runner (workers/worker.py agenda-tick, workers/agenda_file.py; AGENDA.md, WORKERS.md section 11).

No container, no network: a fake `docker` first in PATH (it runs `python3 -` scripts with this python3 on the mounted folders, runs the
real trabajos.py for `trabajos registrar`, plays the subs container), and a fake Telegram Bot API on 127.0.0.1.
Covers: the schedule parser is still gateway.py's; due times (cron in the entry's zone, day-of-month OR weekday, weekday 7, `every`,
a missed time runs once, the hour going back runs once, paused and bad entries never due); the start write is under the POSIX lock
on .agenda.lock (held by another process) and never starts one due time twice; a reminder is sent through the stack's bot with the
🕖 Scheduled header in the person's language, a `once` entry is paused after it; `trabajos registrar --origen programado` runs in a
one-shot without network with the right arguments and lands in the person's ledger; the omitido reasons (not_configured, job_active,
busy, bad_entry) and fallo no_bot; the fixed timer goes quiet while the agenda holds its type; a long type runs detached; the agenda
writes through a container when the file is not this user's; no reminder text, token or label in the events.
A failed send is tried again after 1, 5 and 15 min (a chat already sent is not sent twice), then given up: paused, one
ledger line, the operator told (never the person); a late reminder says when it was due and when it went out, one more than 24 h
late is not sent and leaves a FAILED line for the bot; .agenda-send says whether the runner can deliver (ok, no_bot, no_route from
getMe), checked every 30 min; the 1-min tick skips reading an agenda that did not change and has nothing due.
Run: python3 -I worker_agenda_selftest.py
"""
import datetime
import http.server
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "workers"))
import agenda_file  # noqa: E402
import worker  # noqa: E402

# A test chat id written out on its own: the same digits inside a timestamp or a hash are not the id.
CHAT_ID = re.compile(r"(?<![0-9a-f.])(?:111|222)(?![0-9a-f])")

ES, RU = (json.load(open(os.path.join(HERE, "locales", tag, "worker_agenda_selftest.data.json"), encoding="utf-8")) for tag in ("es", "ru"))

FAILS = []


def ok(cond, what, detail=""):
    print(("ok   " if cond else "FAIL ") + what + ("" if cond else f"  {detail}"))
    if not cond:
        FAILS.append(what)


TG_TOKEN = "4343:fake-bot-token-agenda-selftest"
TEXT_MARK = "REMINDERTEXT88"
LABEL_MARK = "waterLABEL"

FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys
ctl = os.environ["FAKE_CTL"]
a = sys.argv[1:]
with open(os.path.join(ctl, "docker.log"), "a") as f:
    f.write(json.dumps(a) + "\n")
if a[0] != "run":
    sys.exit(0)
VAL = {"--name", "--restart", "--network", "--memory", "--memory-swap", "--cpus", "--pids-limit", "--security-opt", "--cap-drop",
       "--cap-add", "--label", "-v", "-e", "--entrypoint", "--user", "-w"}
mounts, entry, i = {}, None, 1
while i < len(a) and a[i].startswith("-"):
    k = a[i]
    if "=" in k:
        i += 1; continue
    if k in VAL:
        v = a[i + 1]
        if k == "-v":
            p = v.split(":"); mounts[p[1]] = p[0]
        elif k == "--entrypoint":
            entry = v
        i += 2
    else:
        i += 1
image, rest = a[i], a[i + 1:]
def host(p):
    for dst in sorted(mounts, key=len, reverse=True):
        if p == dst or p.startswith(dst + "/"):
            return mounts[dst] + p[len(dst):]
    return p
if entry == "python3" and rest[:3] == ["-I", "-B", "-"]:             # agenda_file.py, the space reader, apply.py
    os.execvp("python3", ["python3", "-I", "-B", "-"] + [host(x) for x in rest[3:]])
if entry == "python3" and rest[:1] == ["/usr/local/bin/trabajos"]:
    wd = host("/workdir")
    os.environ.update(TRABAJOS_DIR=os.path.join(wd, ".trabajos"), AIBRIDGE_PREFS=os.path.join(wd, ".prefs.json"))
    os.execvp("python3", ["python3", os.environ["FAKE_TRABAJOS"]] + rest[1:])
if entry == "/bin/sh":                                    # a worker type's container (subs)
    out = os.path.join(ctl, "subs_out")
    if os.path.exists(out):
        sys.stdout.write(open(out).read())
    sys.exit(0)
sys.exit(125)
'''


class Fake(http.server.BaseHTTPRequestHandler):
    seen = []
    fail_chats = set()      # sendMessage to these chats answers ok: false
    getme_ok = True

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        Fake.seen.append({"path": self.path, "body": body})
        good = Fake.getme_ok if self.path.endswith("/getMe") else str(body.get("chat_id")) not in Fake.fail_chats
        data = json.dumps({"ok": good, "result": {}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def ts(y, mo, d, h, mi, tz):
    return int(datetime.datetime(y, mo, d, h, mi, tzinfo=agenda_file.zone(tz)).timestamp())


BA = "America/Argentina/Buenos_Aires"


def due_now(minutes_ago=0):
    """(schedule, created, HH:MM) of a daily cron whose time was `minutes_ago` minutes ago (whole minutes, Buenos Aires)."""
    due = (int(time.time()) // 60 - minutes_ago) * 60
    d = datetime.datetime.fromtimestamp(due, agenda_file.zone(BA))
    return f"{d.minute} {d.hour} * * *", due - 60, d.strftime("%H:%M")


def entry(aid, typ, schedule, **kw):
    e = {"id": aid, "type": typ, "schedule": schedule, "params": {}, "label": typ, "created": int(time.time()) - 3 * 86400,
         "paused": False, "once": False, "tz": BA, "last_run": None, "last_state": None}
    e.update(kw)
    return e


def test_parser_parity():
    """agenda_file's parser is a copy of gateway.py's: same sets for the same fields."""
    tmp = tempfile.mkdtemp(prefix="agenda-gw-")
    os.environ.update(GATEWAYS_CONFIG=f"{tmp}/gw.json", AIBRIDGE_PREFS=f"{tmp}/prefs.json", GATEWAY_LOG=f"{tmp}/log",
                      GATEWAY_WORKDIR=f"{tmp}/workdir")
    os.makedirs(f"{tmp}/workdir")
    json.dump({}, open(f"{tmp}/gw.json", "w"))
    spec = importlib.util.spec_from_file_location("gw_for_agenda", os.path.join(HERE, "gateway.py"))
    gw = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gw)
    fields = ["*", "*/3", "0,30", "1-5", "mon", "jan,jul", "7", "sun-sat", "10-50/20", "5/15", "mon-fri"]
    same = True
    for i in range(5):
        for f in fields:
            try:
                g = gw._cron_field(f, i)
            except ValueError:
                g = "err"
            try:
                a = agenda_file._cron_field(f, i)
            except ValueError:
                a = "err"
            same = same and g == a
    ok(same, "the schedule parser is the same as gateway.py's (_cron_field, every field, names, steps, weekday 7)")
    ok(list(gw.AGENDA_TYPES) == list(agenda_file.TYPES) and gw.AGENDA_TZ == agenda_file.DEFAULT_TZ,
       "the type list and the default zone match gateway.py")
    every = [gw.agenda_schedule(x)[0] for x in ("every 30m", "every 2h", "every 90m")]
    ok([agenda_file.parse(x) for x in every] == [("every", 30), ("every", 120), ("every", 90)],
       "every Nm/Nh as gateway.py normalizes it")
    shutil.rmtree(tmp, ignore_errors=True)


def test_due():
    d = agenda_file.due_at
    created = ts(2026, 11, 20, 8, 0, BA)
    e = entry("a1", "recordatorio", "0 9 * * *", created=created)
    ok(d(e, created + 3600) == ts(2026, 11, 20, 9, 0, BA), "cron: the first match after created, in the entry's zone")
    e["last_run"] = ts(2026, 11, 20, 9, 0, BA) + 30
    ok(d(e, e["last_run"] + 60) == ts(2026, 11, 21, 9, 0, BA), "cron: after a run, the next day's time (never the same due time twice)")
    e["last_run"] = ts(2026, 11, 17, 9, 0, BA) + 30
    now = ts(2026, 11, 20, 12, 0, BA)
    first = d(e, now)
    ok(first == ts(2026, 11, 18, 9, 0, BA) and first <= now, "missed for days: due (at the first missed time)")
    e["last_run"] = now
    ok(d(e, now) > now, "missed for days: runs once, then the next is in the future (no catch-up run by run)")
    midnight = ts(2026, 11, 20, 0, 0, "UTC")
    m, b = (entry("a2", "recordatorio", "0 9 * * *", tz=z, created=midnight) for z in ("Europe/Moscow", BA))
    ok(d(m, 0) == ts(2026, 11, 20, 9, 0, "Europe/Moscow") and d(b, 0) == ts(2026, 11, 20, 9, 0, BA) and d(b, 0) - d(m, 0) == 6 * 3600,
       "the zone of the entry decides the hour")
    fri13 = entry("a3", "recordatorio", "0 9 13 * 5", created=ts(2026, 11, 1, 0, 0, BA))   # 6 Nov is a Friday, 13 Nov too
    ok(d(fri13, 0) == ts(2026, 11, 6, 9, 0, BA), "day of month and weekday both set: either matches (as cron)")
    sun = entry("a4", "recordatorio", "0 9 * * 7", created=ts(2026, 11, 23, 0, 0, BA))      # Mon 23 Nov -> Sun 29 Nov
    ok(d(sun, 0) == ts(2026, 11, 29, 9, 0, BA), "weekday 7 is Sunday")
    ev = entry("a5", "recordatorio", "every 2h")
    ok(d(ev, 1000000) == 1000000, "every: at once when it never ran")
    ev["last_run"] = 2000000
    ok(d(ev, 2000001) == 2000000 + 7200, "every: N after the last run")
    mad = entry("a6", "recordatorio", "30 2 * * *", tz="Europe/Madrid", created=ts(2026, 10, 24, 12, 0, "Europe/Madrid"))
    t1 = d(mad, 0)
    mad["last_run"] = t1 + 10
    t2 = d(mad, 0)
    ok(t2 - t1 > 20 * 3600, "the hour going back (02:30 twice): one run that day, the next one the day after", f"{t1} {t2}")
    ok(d(entry("a7", "recordatorio", "0 9 * * *", paused=True), 0) is None, "a paused entry is never due")
    ok(d(entry("a8", "recordatorio", "bogus"), 0) is None and d(entry("a9", "nope", "0 9 * * *"), 0) is None,
       "a bad schedule or an unknown type is never due")


def wait_for(fn, secs=20):
    end = time.time() + secs
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.1)
    return False


def main():
    test_parser_parity()
    test_due()
    tmp = tempfile.mkdtemp(prefix="agenda-selftest-")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    bot_api = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        run_all(tmp, bot_api)
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAILS:
        print(f"{len(FAILS)} FAILED")
        return 1
    print("all agenda runner checks passed")
    return 0


def run_all(tmp, bot_api):
    shims, ctl = os.path.join(tmp, "shims"), os.path.join(tmp, "ctl")
    os.makedirs(shims)
    os.makedirs(ctl)
    with open(os.path.join(shims, "docker"), "w") as f:
        f.write(FAKE_DOCKER)
    os.chmod(os.path.join(shims, "docker"), 0o755)
    os.environ.update(PATH=shims + os.pathsep + os.environ.get("PATH", ""), FAKE_CTL=ctl, HOME=os.path.join(tmp, "home"),
                      BUS_CONFIG=os.path.join(tmp, "no-bus.json"), FAKE_TRABAJOS=os.path.join(HERE, "trabajos.py"))
    spaces = os.path.join(tmp, "spaces")
    wd, persist = {}, {}
    for s in ("ana", "bob"):
        wd[s], persist[s] = os.path.join(spaces, s, "workdir"), os.path.join(spaces, s, "persist")
        os.makedirs(os.path.join(wd[s], "descargas"))
        os.makedirs(os.path.join(persist[s], "cron"))
        with open(os.path.join(persist[s], ".env"), "w") as f:
            f.write(f"TELEGRAM_BOT_TOKEN={TG_TOKEN}\nTELEGRAM_ALLOWED_USERS=111,222\nNVIDIA_API_KEY=never-read-here\n")
    json.dump({"lang": "es"}, open(os.path.join(wd["ana"], ".prefs.json"), "w"))
    cfg_raw = {"image": "img:t", "apply": "docker", "state_dir": os.path.join(tmp, "state"),
               "types": {"subs": {"schedule": "*-*-* 00/3:00:00"}},
               "people": {"ana": {"local_workdir": wd["ana"], "bot_api": bot_api, "jobs": {"subs": {}}},
                          "bob": {"local_workdir": wd["bob"]}}}
    cfgfile = os.path.join(tmp, "workers.json")
    json.dump(cfg_raw, open(cfgfile, "w"))
    os.environ["WORKERS_CONFIG"] = cfgfile
    cfg = worker.load_config(cfgfile)
    ok(worker.validate(cfg_raw) == [], "config: a person with only local_workdir (reminders) and a person-level bot_api are valid",
       worker.validate(cfg_raw))
    bad = json.loads(json.dumps(cfg_raw))
    bad["people"]["ana"]["bot_api"] = "http://x:1/bot123/"
    bad["people"]["cid"] = {"remote_workdir": "aibridge/stacks/cid/workdir", "bot_api": "http://x:1", "jobs": {"subs": {}}}
    errs = worker.validate(bad)
    ok(any("people.ana.bot_api" in x for x in errs) and any("people.cid" in x and "local data" in x for x in errs),
       "config: a bot_api with a path, and bot_api without local_workdir, are refused", errs)

    def write_agenda(s, entries):
        p = os.path.join(wd[s], ".agenda.json")
        with open(p, "w") as f:
            json.dump({"v": 1, "next": 50, "entries": entries}, f)
        os.chmod(p, 0o600)

    def agenda(s):
        return {e["id"]: e for e in json.load(open(os.path.join(wd[s], ".agenda.json")))["entries"]}

    def events():
        try:
            return [json.loads(x) for x in open(os.path.join(cfg["state_dir"], "events.jsonl"))]
        except OSError:
            return []

    def docker_calls():
        try:
            return [json.loads(x) for x in open(os.path.join(ctl, "docker.log"))]
        except OSError:
            return []

    def jobs_json(s, enabled):
        json.dump({"jobs": [{"name": "subs-nuevos", "prompt": "", "schedule": {"kind": "cron", "expr": "0 */3 * * *"},
                             "enabled": enabled, "state": "scheduled" if enabled else "paused"}]},
                  open(os.path.join(persist[s], "cron", "jobs.json"), "w"))

    def ledger(s):
        try:
            return json.load(open(os.path.join(wd[s], ".trabajos", "ledger.json")))["entries"]
        except (OSError, ValueError):
            return []

    def reset_logs():
        for p in (os.path.join(ctl, "docker.log"), os.path.join(cfg["state_dir"], "events.jsonl")):
            if os.path.exists(p):
                os.remove(p)
        Fake.seen.clear()

    # --- 1. a reminder: the header, the bot, the ledger, once -> paused ------------------------------------------------------------
    sched, created, hm_due = due_now()
    write_agenda("ana", [entry("a1", "recordatorio", sched, params={"text": TEXT_MARK + " drink water"}, label=LABEL_MARK,
                               created=created, once=True)])
    reset_logs()
    rc = worker.cmd_agenda_tick(cfg, spawn=False)
    sends = [x for x in Fake.seen if "/sendMessage" in x["path"]]
    want_head = f"{ES['head']}{LABEL_MARK} {hm_due}\n\n"
    ok(rc == 0 and len(sends) == 2 and {x["body"]["chat_id"] for x in sends} == {"111", "222"},
       "reminder: sent once to each allowed user through the stack's bot", (rc, len(sends)))
    ok(all(x["body"]["text"] == (want_head + TEXT_MARK + " drink water").strip() for x in sends) and all(TG_TOKEN in x["path"] for x in sends),
       "reminder: the first line is '🕖 Scheduled · <label> HH:MM' in their language (on time: no late mark), then the text", sends[:1])
    a1 = agenda("ana")["a1"]
    ok(a1["last_state"] == "listo" and a1["paused"] is True and a1["last_run"] and a1["last_run"] >= created,
       "reminder: last_run set, last_state listo, a `once` entry is paused after its run", a1)
    reg = [c for c in docker_calls() if "/usr/local/bin/trabajos" in c]
    want = ["registrar", "--origen", "programado", "--agenda", "a1", "--etiqueta", LABEL_MARK, "--estado", "listo",
            "--inicio", str(a1["last_run"])]
    ok(len(reg) == 1 and reg[0][reg[0].index("/usr/local/bin/trabajos") + 1:][:len(want)] == want
       and reg[0][-2:] == ["--tipo", "other"] and "--motivo" not in reg[0],
       "ledger: trabajos registrar --origen programado --agenda --etiqueta --estado --inicio --fin --tipo other", reg)
    r0 = reg[0] if reg else []
    ok(r0[r0.index("--network") + 1] == "none" and "-e" not in r0 and f"{wd['ana']}:/workdir" in r0 if r0 else False,
       "ledger: a one-shot with no network, no env, the person's workdir at /workdir")
    led = [x for x in ledger("ana") if x.get("agenda_id") == "a1"]
    ok(len(led) == 1 and led[0]["origin"] == "programado" and led[0]["state"] == "listo",
       "ledger: the run is in the person's ledger as origin programado", led)
    evs = events()
    subj = [x["subject"] for x in evs]
    ok(subj == ["ev.worker.agenda.due", "ev.worker.agenda.started", "ev.worker.agenda.done"], "events: due, started, done", subj)
    raw = open(os.path.join(cfg["state_dir"], "events.jsonl")).read()
    ok(TEXT_MARK not in raw and TG_TOKEN not in raw and LABEL_MARK not in raw and evs[-1]["data"].get("sent") == 2,
       "events: counts only (no text, no label, no token)")
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    ok(not Fake.seen and not events(), "a paused `once` entry does not run again")

    # --- 2. never twice for one due time: two ticks, and the start write itself ----------------------------------------------------
    write_agenda("ana", [entry("a2", "recordatorio", "every 30m", params={"text": "x"}, label="t")])
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    worker.cmd_agenda_tick(cfg, spawn=False)
    ok(len([x for x in Fake.seen if "/sendMessage" in x["path"]]) == 2, "two ticks in a row: one run (2 users), not two")
    write_agenda("ana", [entry("a3", "recordatorio", "every 30m", params={"text": "x"})])
    now = int(time.time())
    first, second = agenda_file.start(wd["ana"], "a3", now), agenda_file.start(wd["ana"], "a3", now)
    ok(first and first["entry"]["last_state"] == "corriendo" and second is None,
       "start: the first takes the due time (corriendo), a second start of the same due time gets nothing")
    ok(agenda_file.end(wd["ana"], "a3", now - 5, "listo") is False and agenda("ana")["a3"]["last_state"] == "corriendo",
       "end: only the run that started at that time sets the state")

    # --- 3. the POSIX lock: another process holds .agenda.lock --------------------------------------------------------------------
    write_agenda("ana", [entry("a4", "recordatorio", "every 30m", params={"text": "x"})])
    holder = subprocess.Popen([sys.executable, "-c", "import fcntl, os, sys, time\n"
                               "fd = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR, 0o600)\nfcntl.lockf(fd, fcntl.LOCK_EX)\n"
                               "print('held', flush=True)\ntime.sleep(1.5)", os.path.join(wd["ana"], ".agenda.lock")],
                              stdout=subprocess.PIPE, text=True)
    holder.stdout.readline()
    t0 = time.time()
    got = agenda_file.start(wd["ana"], "a4", int(time.time()))
    waited = time.time() - t0
    holder.wait()
    ok(got is not None and waited >= 1.0, f"start waits for a POSIX lock held by another process (waited {waited:.1f}s)")
    src = open(os.path.join(HERE, "workers", "agenda_file.py")).read()
    ok("fcntl.lockf(fd, fcntl.LOCK_EX)" in src and "flock" not in src.replace("BSD `flock`", ""),
       "agenda_file locks with lockf (POSIX), never flock")

    # --- 4. the language of the header ---------------------------------------------------------------------------------------------
    json.dump({"lang": "ru"}, open(os.path.join(wd["ana"], ".prefs.json"), "w"))
    sched, created, hm_due = due_now()
    write_agenda("ana", [entry("a5", "recordatorio", sched, params={"text": RU["water"]}, label=RU["water"], created=created)])
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    texts = [x["body"]["text"] for x in Fake.seen if "/sendMessage" in x["path"]]
    ok(texts and texts[0].startswith(f"{RU['head']}{RU['water']} {hm_due}\n\n{RU['water']}"), "the header in the person's language (.prefs.json lang ru)", texts[:1])

    # a person who never chose a language: the operator's people.<stack>.lang (the runner does not read the stack's gateways.json)
    for prefs, aid, head, what in (({}, "a6", ES["head"], "no choice of their own: the header is in people.<stack>.lang"),
                                   ({"lang": "auto"}, "a7", ES["head"], "their choice is auto: people.<stack>.lang"),
                                   ({"lang": "ru"}, "a8", RU["head"], "their own choice wins over people.<stack>.lang")):
        json.dump(prefs, open(os.path.join(wd["ana"], ".prefs.json"), "w"))
        cfg["people"]["ana"]["lang"] = "es"
        sched, created, hm_due = due_now()
        write_agenda("ana", [entry(aid, "recordatorio", sched, params={"text": "x"}, label="t", created=created)])
        reset_logs()
        worker.cmd_agenda_tick(cfg, spawn=False)
        texts = [x["body"]["text"] for x in Fake.seen if "/sendMessage" in x["path"]]
        ok(texts and texts[0].startswith(f"{head}t {hm_due}\n\n"), what, texts[:1])
    ok(worker.validate(dict(cfg_raw, people={"ana": dict(cfg_raw["people"]["ana"], lang="es")})) == []
       and any("people.ana.lang" in x for x in worker.validate(dict(cfg_raw, people={"ana": dict(cfg_raw["people"]["ana"], lang="Spanish")}))),
       "config: people.<stack>.lang is a language tag")
    cfg["people"]["ana"].pop("lang")
    json.dump({"lang": "es"}, open(os.path.join(wd["ana"], ".prefs.json"), "w"))

    # --- 5. fallo no_bot: a person without bot_api ---------------------------------------------------------------------------------
    write_agenda("bob", [entry("a1", "recordatorio", "every 30m", params={"text": "x"}, label="b")])
    reset_logs()
    worker.cmd_agenda_tick(cfg, only="bob", spawn=False)
    b1 = agenda("bob")["a1"]
    last = events()[-1]
    reg = [c for c in docker_calls() if "/usr/local/bin/trabajos" in c]
    ok(not Fake.seen and b1["last_state"] == "fallo" and last["subject"] == "ev.worker.agenda.failed" and last["data"].get("reason") == "no_bot",
       "reminder without bot_api: nothing sent, fallo, event failed reason=no_bot", (b1, last))
    ok(not reg and b1.get("retry", {}).get("n") == 1 and not b1.get("paused") and last["data"].get("retry_in") == 60,
       "a failed send waits for another try in 1 min: not in the ledger yet, not paused", (reg, b1))
    for _ in range(3):
        bb = json.load(open(os.path.join(wd["bob"], ".agenda.json")))
        bb["entries"][0]["retry"]["at"] = int(time.time()) - 1
        write_agenda("bob", bb["entries"])
        worker.cmd_agenda_tick(cfg, only="bob", spawn=False)
    b1 = agenda("bob")["a1"]
    reg = [c for c in docker_calls() if "/usr/local/bin/trabajos" in c]
    ok(reg and reg[0][-4:] == ["--tipo", "other", "--motivo", "no_bot"] and "fallo" in reg[0] and len(reg) == 1 and "retry" not in b1,
       "after the last try the failed run is recorded once, with its short reason (--estado fallo --motivo no_bot)", (reg, b1))

    # --- 6. omitido: the type is not configured for the person; a bad entry is said once -------------------------------------------
    write_agenda("bob", [entry("a2", "subs", "every 3h"), entry("a3", "recordatorio", "bogus", params={"text": "x"})])
    reset_logs()
    worker.cmd_agenda_tick(cfg, only="bob", spawn=False)
    ag = agenda("bob")
    evs = events()
    ok(ag["a2"]["last_state"] == "omitido" and any(e["subject"] == "ev.worker.agenda.skipped" and e["data"].get("reason") == "not_configured" for e in evs),
       "subs for a person without jobs.subs: omitido, reason not_configured")
    ok(not [c for c in docker_calls() if "/usr/local/bin/trabajos" in c], "an omitido run is not recorded in the ledger (it did not run)")
    ok(ag["a3"]["last_state"] == "omitido" and ag["a3"]["last_run"] is None
       and any(e["data"].get("reason") == "bad_entry" for e in evs), "a schedule the runner cannot read: omitido once, reason bad_entry")
    reset_logs()
    worker.cmd_agenda_tick(cfg, only="bob", spawn=False)
    ok(not [e for e in events() if e["data"].get("reason") == "bad_entry"], "the bad entry is not reported again every tick (no loop)")

    # --- 7. subs from the agenda: job_active, then it runs, notice with the header, ledger --tipo subs -------------------------------
    jobs_json("ana", True)
    write_agenda("ana", [entry("a6", "subs", "every 3h", label="subs")])
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    ok(agenda("ana")["a6"]["last_state"] == "omitido" and events()[-1]["data"].get("reason") == "job_active"
       and not [c for c in docker_calls() if "--entrypoint" in c and c[c.index("--entrypoint") + 1] == "/bin/sh"],
       "subs while the stack's own subs-nuevos cron is on: omitido job_active, nothing run")
    rd = [c for c in docker_calls() if "nokeys" in c]
    ok(rd and rd[0][rd[0].index("--network") + 1] == "none" and f"{persist['ana']}:/p:ro" in rd[0],
       "the stack's cron is read without keys, read-only, no network")
    jobs_json("ana", False)
    write_agenda("ana", [entry("a7", "subs", "every 3h", label="subs")])
    with open(os.path.join(ctl, "subs_out"), "w") as f:
        f.write("subs: rate limited, paused 2 h\n")
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    a7 = agenda("ana")["a7"]
    ok(a7["last_state"] == "listo", "subs with the stack's cron paused: it runs through the subs type, listo", a7)
    notes = [os.path.join(wd["ana"], ".worker-notices", n) for n in os.listdir(os.path.join(wd["ana"], ".worker-notices"))] \
        if os.path.isdir(os.path.join(wd["ana"], ".worker-notices")) else []
    hm = datetime.datetime.fromtimestamp(a7["last_run"], agenda_file.zone(BA)).strftime("%H:%M")
    ok(len(notes) == 1 and open(notes[0]).read().startswith(f"{ES['head']}subs {hm}\n\nsubs: rate limited"),
       "the notice a scheduled subs run leaves starts with the 🕖 Scheduled header", [open(n).read()[:60] for n in notes])
    ok(any("AIBRIDGE_LANGS=es" in c for c in docker_calls()), "the subs container is told the person's language (subs_new.py sees no preference file)")
    reg = [c for c in docker_calls() if "/usr/local/bin/trabajos" in c]
    ok(reg and reg[0][-2:] == ["--tipo", "subs"] and "listo" in reg[0], "ledger: a subs run is --tipo subs")
    os.remove(os.path.join(ctl, "subs_out"))

    # --- 8. busy: another subs run holds the type's lock ---------------------------------------------------------------------------
    write_agenda("ana", [entry("a8", "subs", "every 3h", label="subs")])
    lk = worker.SubsJob(cfg, "ana").lock()
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    lk.close()
    ok(agenda("ana")["a8"]["last_state"] == "omitido" and events()[-1]["data"].get("reason") == "busy",
       "another run of the type holds its lock: omitido, reason busy")

    # --- 9. the fixed timer goes quiet while the agenda holds the type --------------------------------------------------------------
    write_agenda("ana", [entry("a9", "subs", "every 3h", last_run=int(time.time()), last_state="listo")])
    reset_logs()
    worker.cmd_run(cfg, "subs", None)
    evs = events()
    ok([e["subject"] for e in evs] == ["ev.worker.subs.skipped"] and evs[0]["data"].get("reason") == "agenda"
       and not [c for c in docker_calls() if "/bin/sh" in c], "fixed timer: skipped reason=agenda, no container, when the agenda holds subs")
    write_agenda("ana", [entry("a9", "subs", "every 3h", paused=True)])
    reset_logs()
    worker.cmd_run(cfg, "subs", None)
    ok(any(e["subject"] == "ev.worker.subs.done" for e in events()), "fixed timer: runs again once the agenda's entry is paused")

    # --- 10. a long type runs detached (agenda-run in its own process) ---------------------------------------------------------------
    write_agenda("ana", [entry("b1", "subs", "every 3h", label="subs")])
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=True)
    ok(wait_for(lambda: agenda("ana")["b1"]["last_state"] == "listo"), "the detached run ends listo and writes its state",
       agenda("ana")["b1"])
    ok(wait_for(lambda: any(e["subject"] == "ev.worker.agenda.done" for e in events())), "the detached run emits done")

    # --- 11. the agenda through a container when the file is not this user's -------------------------------------------------------
    write_agenda("ana", [entry("b2", "recordatorio", "every 30m", params={"text": "x"}, label="t")])
    saved = worker.agenda_in_process
    worker.agenda_in_process = lambda cfg_, lwd, write: False
    try:
        reset_logs()
        worker.cmd_agenda_tick(cfg, spawn=False)
    finally:
        worker.agenda_in_process = saved
    ops = [c[c.index("-") + 1] for c in docker_calls() if "-" in c and f"{wd['ana']}:/workdir" in c and c[c.index("-") + 1] in ("read", "start", "end")]
    ok(ops == ["read", "start", "end"] and agenda("ana")["b2"]["last_state"] == "listo",
       "container mode: read, start and end run as root in a one-shot (agenda_file.py on stdin)", ops)
    one = [c for c in docker_calls() if "start" in c][0]
    ok(one[one.index("--network") + 1] == "none" and "-i" in one, "container mode: no network, the script on stdin")
    ok(oct(os.stat(os.path.join(wd["ana"], ".agenda.json")).st_mode & 0o777) == "0o600", "the agenda stays 0600 after the runner's writes")

    # --- 12. the timer -------------------------------------------------------------------------------------------------------------
    r = subprocess.run([sys.executable, os.path.join(HERE, "workers", "worker.py"), "schedule", "agenda"], capture_output=True, text=True)
    ok(r.stdout.strip() == "*:0/1", "worker.py schedule agenda: every minute by default", r.stdout + r.stderr)
    inst = open(os.path.join(HERE, "workers", "install.sh")).read()
    ok("sync agenda $BG; do" in inst and "KillMode=process" in inst and "agenda_file.py" in inst and "AccuracySec=1s" in inst
       and "ops/lib/notify.py" in inst, "install.sh writes the agenda timer (KillMode=process, AccuracySec=1s), installs agenda_file.py and notify.py")
    ex = json.load(open(os.path.join(HERE, "workers", "workers.json.example")))
    ok(ex.get("agenda_every_min") == 1, "the example config ticks every minute")

    run_new(cfg, wd, persist, write_agenda, agenda, events, docker_calls, ledger, reset_logs)


def run_new(cfg, wd, persist, write_agenda, agenda, events, docker_calls, ledger, reset_logs):
    """Retries, the operator alert, late marks, the 24 h limit, .agenda-send, the read cache."""
    alerts = []
    saved_alert = worker.ops_alert
    worker.ops_alert = lambda text: alerts.append(text) or True
    try:
        _run_new(cfg, wd, persist, write_agenda, agenda, events, docker_calls, ledger, reset_logs, alerts)
    finally:
        worker.ops_alert = saved_alert
        Fake.fail_chats, Fake.getme_ok = set(), True


def _run_new(cfg, wd, persist, write_agenda, agenda, events, docker_calls, ledger, reset_logs, alerts):
    def force_retry(s, aid):
        es = json.load(open(os.path.join(wd[s], ".agenda.json")))["entries"]
        for e in es:
            if e["id"] == aid:
                e["retry"]["at"] = int(time.time()) - 1
        write_agenda(s, es)

    def sends():
        return [x for x in Fake.seen if "/sendMessage" in x["path"]]

    # --- 13. one chat fails: another try 1 min later, to that chat only, with the first due time ------------------------------------
    sched, created, hm_due = due_now()
    write_agenda("ana", [entry("c1", "recordatorio", sched, params={"text": "pill"}, label="pill", created=created, once=True)])
    Fake.fail_chats = {"222"}
    reset_logs()
    t0 = int(time.time())
    worker.cmd_agenda_tick(cfg, spawn=False)
    c1 = agenda("ana")["c1"]
    r = c1.get("retry") or {}
    ok(c1["last_state"] == "fallo" and not c1.get("paused") and r.get("n") == 1 and 59 <= r.get("at", 0) - t0 <= 62
       and len(r.get("done") or []) == 1 and r.get("due") == created + 60,
       "one chat failed: fallo, not paused, another try in 1 min, the chat that got it remembered (as a hash)", c1)
    ok(not CHAT_ID.search(json.dumps(c1)), "the agenda keeps a hash of the chat, never its id")
    ok(not [c for c in docker_calls() if "/usr/local/bin/trabajos" in c] and not alerts,
       "a try that will be repeated is not in the ledger and tells nobody")
    Fake.fail_chats = set()
    force_retry("ana", "c1")
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    c1 = agenda("ana")["c1"]
    got = sends()
    ok(len(got) == 1 and got[0]["body"]["chat_id"] == "222" and got[0]["body"]["text"].startswith(f"{ES['head']}pill {hm_due}\n\n"),
       "the second try goes only to the chat that missed it, with the first due time in the header", got)
    led = [x for x in ledger("ana") if x.get("agenda_id") == "c1"]
    ok(c1["last_state"] == "listo" and c1.get("paused") is True and "retry" not in c1 and len(led) == 1 and led[0]["state"] == "listo",
       "then listo, paused (once), the retry state gone, one ledger line", (c1, led))

    # --- 13b. a try in progress is leased: a second tick (or a manual one) does not take it again -----------------------------------
    sched, created, _ = due_now()
    write_agenda("ana", [entry("c7", "recordatorio", sched, params={"text": "x"}, created=created, once=True, last_run=created + 60,
                               last_state="fallo", retry={"n": 1, "at": int(time.time()) - 1, "due": created + 60, "done": []})])
    now = int(time.time())
    first, second = agenda_file.start(wd["ana"], "c7", now), agenda_file.start(wd["ana"], "c7", now + 60)
    r = agenda("ana")["c7"]["retry"]
    ok(first and first["due"] == created + 60 and second is None and r["at"] == now + agenda_file.RETRY_LEASE_S and r["n"] == 1,
       "a retry being sent is leased: no second start (no double send); a run that dies is tried again after the lease", (first, second, r))
    later = agenda_file.start(wd["ana"], "c7", now + agenda_file.RETRY_LEASE_S)
    ok(later and later["due"] == created + 60, "after the lease the same try is taken again (a run that died is not lost)", later)

    # --- 14. every try fails: 1, 5, 15 min, then given up, paused, one ledger line, the operator told ------------------------------
    sched, created, _ = due_now()
    write_agenda("ana", [entry("c2", "recordatorio", sched, params={"text": TEXT_MARK}, label=LABEL_MARK, created=created, once=True)])
    Fake.fail_chats = {"111", "222"}
    reset_logs()
    gaps = []
    for i in range(4):
        t0 = int(time.time())
        worker.cmd_agenda_tick(cfg, spawn=False)
        c2 = agenda("ana")["c2"]
        if c2.get("retry"):
            gaps.append(c2["retry"]["at"] - t0)
            force_retry("ana", "c2")
    ok([g // 60 for g in gaps] == [1, 5, 15], "the tries come 1, 5 and 15 min apart", gaps)
    led = [x for x in ledger("ana") if x.get("agenda_id") == "c2"]
    ok(c2["last_state"] == "fallo" and c2.get("paused") is True and "retry" not in c2 and len(led) == 1 and led[0]["reason"] == "send",
       "after the 4th failed try: paused, one FAILED ledger line (send)", (c2, led))
    ok(len(alerts) == 1 and "agenda ana: reminder c2 " in alerts[0] and "4 tries" in alerts[0] and "paused" in alerts[0]
       and TEXT_MARK not in alerts[0] and LABEL_MARK not in alerts[0] and TG_TOKEN not in alerts[0],
       "the operator is told once (stack, entry id, tries, reason; never the text, label or token)", alerts)
    ok(any(e["subject"] == "ev.worker.agenda.gave_up" and e["data"].get("tries") == 4 for e in events()), "event gave_up tries=4")
    ok(len(sends()) == 8, "each of the 4 tries went to both chats (neither got it)", len(sends()))
    Fake.fail_chats = set()
    alerts.clear()

    # --- 15. late: both times in the header; more than 24 h late: not sent, a FAILED line for the bot, the operator told -------------
    sched, created, hm_due = due_now(180)
    write_agenda("ana", [entry("c3", "recordatorio", sched, params={"text": "late"}, label="late", created=created, once=True)])
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    got = sends()
    want_d, _ = worker.late_marks(created + 60, int(time.time()), BA)
    ok(got and got[0]["body"]["text"].startswith(ES["late_head"].format(due=want_d))
       and "\n\nlate" in got[0]["body"]["text"], "3 h late: '🕖 Scheduled · <label> · scheduled HH:MM · sent HH:MM', no reason given", got[:1])
    ok(worker.late_marks(ts(2026, 11, 30, 9, 0, BA), ts(2026, 12, 1, 8, 10, BA), BA) == ("30/11 09:00", "01/12 08:10")
       and worker.late_marks(ts(2026, 12, 1, 9, 0, BA), ts(2026, 12, 1, 11, 20, BA), BA) == ("09:00", "11:20"),
       "late marks: HH:MM the same day, dd/mm HH:MM when the day differs")
    ok(revista_text("en", "x", "09:00", "11:20") == "🕖 Scheduled · x · scheduled 09:00 · sent 11:20"
       and revista_text("ru", "x", "09:00", "11:20").startswith(RU["head"] + "x · "), "the late header in en and ru")
    old = int(time.time()) - 25 * 3600
    d_old = datetime.datetime.fromtimestamp(old, agenda_file.zone(BA))
    write_agenda("ana", [entry("c4", "recordatorio", f"{d_old.minute} {d_old.hour} {d_old.day} {d_old.month} *", params={"text": "old"},
                               label="old", created=old - 120, once=True)])
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    c4 = agenda("ana")["c4"]
    led = [x for x in ledger("ana") if x.get("agenda_id") == "c4"]
    ok(not sends() and c4["last_state"] == "omitido" and c4.get("paused") is True and "retry" not in c4,
       "25 h late: not sent, omitido, paused, no retry", c4)
    ok(len(led) == 1 and led[0]["state"] == "fallo" and "24 h late" in led[0]["reason"] and led[0]["notified"] is True,
       "a one-line FAILED note for the bot's next turn (ledger, already 'notified': no notice to the person)", led)
    ok(len(alerts) == 1 and "c4" in alerts[0] and "late" in alerts[0], "the operator is told", alerts)
    alerts.clear()

    # --- 16. .agenda-send: what the runner can deliver, for gateway aviso --------------------------------------------------------------
    for s in ("ana", "bob"):
        for f in (worker._send_file(cfg, s), worker._cache_file(cfg, s)):
            if os.path.exists(f):
                os.remove(f)
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    marks = {s: json.load(open(os.path.join(wd[s], ".agenda-send"))) for s in ("ana", "bob")}
    ok(marks["ana"]["send"] == "ok" and marks["bob"]["send"] == "no_bot" and abs(marks["ana"]["ts"] - time.time()) < 30,
       ".agenda-send: ok for a stack whose bot answers getMe, no_bot for one without bot_api", marks)
    ok(len([x for x in Fake.seen if x["path"].endswith("/getMe")]) == 1, "getMe once (only the stack with a bot_api)")
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    ok(not [x for x in Fake.seen if x["path"].endswith("/getMe")], "the check is not repeated within 30 min")
    def age_check(by):
        p = worker._send_file(cfg, "ana")
        c = json.load(open(p))
        c["ts"] -= by
        json.dump(c, open(p, "w"))

    Fake.getme_ok = False
    age_check(worker.SEND_CHECK_S)
    worker.cmd_agenda_tick(cfg, spawn=False)
    c = json.load(open(worker._send_file(cfg, "ana")))
    ok(json.load(open(os.path.join(wd["ana"], ".agenda-send")))["send"] == "ok" and c["send"] == "ok" and c["fails"] == 1,
       "one getMe that fails is a blip: still ok (no false 'cannot deliver'), checked again sooner", c)
    reset_logs()
    worker.cmd_agenda_tick(cfg, spawn=False)
    ok(not [x for x in Fake.seen if x["path"].endswith("/getMe")], "not re-checked before SEND_RECHECK_S")
    age_check(worker.SEND_RECHECK_S)
    worker.cmd_agenda_tick(cfg, spawn=False)
    ok(json.load(open(os.path.join(wd["ana"], ".agenda-send")))["send"] == "no_route",
       "a Bot API that does not answer getMe twice in a row: no_route")
    ok(json.load(open(worker._send_file(cfg, "ana")))["send"] == "no_route", "and it is kept for SEND_RECHECK_S")
    Fake.getme_ok = True
    age_check(worker.SEND_RECHECK_S)
    worker.cmd_agenda_tick(cfg, spawn=False)
    ok(json.load(open(os.path.join(wd["ana"], ".agenda-send")))["send"] == "ok", "the route back: ok again on the next check")
    ok(open(os.path.join(wd["ana"], ".agenda-runner")).read().strip().isdigit(), ".agenda-runner stays a bare number (older gateways read it so)")
    raw = open(os.path.join(wd["ana"], ".agenda-send")).read()
    ok(TG_TOKEN not in raw and not CHAT_ID.search(raw), ".agenda-send holds no token and no chat")

    # --- 17. the 1-min tick: an unchanged agenda with nothing due is not read again (no container per person per minute) -----------
    sched, created, _ = due_now(-30)                    # due in 30 min
    write_agenda("ana", [entry("c5", "recordatorio", sched, params={"text": "x"}, created=created)])
    saved = worker.agenda_in_process
    worker.agenda_in_process = lambda cfg_, lwd, write: False
    try:
        def reads():
            return len([c for c in docker_calls() if f"{wd['ana']}:/workdir" in c and "read" in c])
        reset_logs()
        worker.cmd_agenda_tick(cfg, only="ana", spawn=False)
        worker.cmd_agenda_tick(cfg, only="ana", spawn=False)
        worker.cmd_agenda_tick(cfg, only="ana", spawn=False)
        ok(reads() == 1, "three ticks, nothing due, file unchanged: one read (a container), not three", reads())
        write_agenda("ana", [entry("c5", "recordatorio", sched, params={"text": "x"}, created=created),
                             entry("c6", "recordatorio", "every 30m", params={"text": "y"}, label="y")])
        reset_logs()
        worker.cmd_agenda_tick(cfg, only="ana", spawn=False)
        ok(reads() == 1 and agenda("ana")["c6"]["last_state"] == "listo", "a changed file (the bot added an entry) is read on the next tick")
        reset_logs()
        c = worker.agenda_cache(cfg, "ana")
        worker.agenda_cache(cfg, "ana", dict(c, read=c["read"] - worker.READ_EVERY_S))
        worker.cmd_agenda_tick(cfg, only="ana", spawn=False)
        ok(reads() == 1, "read again after READ_EVERY_S anyway (the heartbeat for gateway agenda/aviso)")
        reset_logs()
        c = worker.agenda_cache(cfg, "ana")
        worker.agenda_cache(cfg, "ana", dict(c, next=int(time.time()) - 1))
        worker.cmd_agenda_tick(cfg, only="ana", spawn=False)
        ok(reads() == 1, "read again when an entry is due")
    finally:
        worker.agenda_in_process = saved


def revista_text(lang, label, hm, sent):
    return worker.revista_job.scheduled_header(label, hm, lang, sent).strip()


if __name__ == "__main__":
    sys.exit(main())
