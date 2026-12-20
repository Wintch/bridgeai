#!/usr/bin/env python3
"""Offline test of the background bridge inside the always-on runner (workers/worker.py bg-tick + background.py + background_bridge.py;
BACKGROUND_TASKS.md). Fake clock, `apply: direct`, a fake Bot API on 127.0.0.1, a loopback transport to the real forced command over the
real runner's spool (fake docker). Covers: the `background` config block (valid, bad, optional), `schedule bg`, no config = nothing; in the
person's hours the "done" notice goes out ONCE through their own bot (a message per allowed chat); at night it is held for 08:00 and goes out
then as one message; a task's own push `siempre` goes out at night; a web-only person keeps it for the next message; a chat that did not get
it is retried without sending twice to the one that did; `tareas: cada` gives one notice per task; the events carry counts, never a task text.
Run: python3 -I worker_background_selftest.py
"""
import datetime
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ES = json.load(open(os.path.join(HERE, "locales", "es", "worker_background_selftest.data.json"), encoding="utf-8"))
sys.path.insert(0, os.path.join(HERE, "workers"))
sys.path.insert(0, os.path.join(HERE, "ops"))
sys.dont_write_bytecode = True
import agenda_file  # noqa: E402
import worker  # noqa: E402
import oneshot_runner as R  # noqa: E402
import workers_task_cmd as WT  # noqa: E402

FAILS = []
TG_TOKEN = "4343:fake-bot-token-background-selftest"
BA = "America/Argentina/Buenos_Aires"


def ok(cond, what, detail=""):
    print(("ok   " if cond else "FAIL ") + what + ("" if cond else f"  {str(detail)[:1500]}"))
    if not cond:
        FAILS.append(what)


class Fake(http.server.BaseHTTPRequestHandler):
    seen = []
    fail_chat = None

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        Fake.seen.append({"path": self.path, "body": body})
        good = True if self.path.endswith("/getMe") else str(body.get("chat_id")) != Fake.fail_chat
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


class Loop:
    """The bridge's transport, straight into the forced command's handler over a spool."""

    def __init__(self, spool):
        self.spool = spool

    def ping(self):
        return True

    def submit(self, remote, prompt, timeout):
        out = WT.handle(f"submit {remote} {timeout}", prompt.encode(), self.spool)[1]
        return "ok" if out.get("ok") else "refused: " + str(out)

    def results(self, remotes):
        return WT.handle("results " + " ".join(remotes), b"", self.spool)[1]["results"]

    def forget(self, remotes):
        WT.handle("forget " + " ".join(remotes), b"", self.spool)


def events(state):
    try:
        return [json.loads(x) for x in open(os.path.join(state, "events.jsonl"))]
    except OSError:
        return []


def main():
    tmp = tempfile.mkdtemp(prefix="bg-worker-")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        run_all(tmp, f"http://127.0.0.1:{srv.server_address[1]}")
    finally:
        srv.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + (f"{len(FAILS)} FAILED: " + "; ".join(FAILS) if FAILS else "all background bridge runner checks passed"))
    return 1 if FAILS else 0


def run_all(tmp, bot_api):
    os.environ.update(HOME=os.path.join(tmp, "home"), BUS_CONFIG=os.path.join(tmp, "no-bus.json"))
    fake_docker = os.path.join(tmp, "docker")
    open(fake_docker, "w").write('#!/usr/bin/env python3\nimport sys\nprint("RESULT " + sys.argv[-1][:20])\n')
    os.chmod(fake_docker, 0o755)
    spool = os.path.join(tmp, "spool")
    os.environ.update(ONESHOT_DOCKER=fake_docker, ONESHOT_CONTAINER="guest-workers", ONESHOT_SPOOL=spool)
    spaces = os.path.join(tmp, "spaces")
    wd, persist = {}, {}
    for s in ("ana", "eva", "web"):
        wd[s], persist[s] = os.path.join(spaces, s, "workdir"), os.path.join(spaces, s, "persist")
        os.makedirs(wd[s])
        os.makedirs(os.path.join(persist[s], "cron"))
        if s != "web":                                        # `web` has no Telegram bot: web only
            with open(os.path.join(persist[s], ".env"), "w") as f:
                f.write(f"TELEGRAM_BOT_TOKEN={TG_TOKEN}\nTELEGRAM_ALLOWED_USERS=111,222\n")
        json.dump({"lang": "es"}, open(os.path.join(wd[s], ".prefs.json"), "w"))
    state = os.path.join(tmp, "state")
    keyfile, known = os.path.join(tmp, "k"), os.path.join(tmp, "kh")
    cfg_raw = {"image": "img:t", "apply": "direct", "state_dir": state, "types": {},
               "background": {"host": "workers", "key": keyfile, "known_hosts": known},
               "people": {"ana": {"local_workdir": wd["ana"], "bot_api": bot_api},
                          "eva": {"local_workdir": wd["eva"], "bot_api": bot_api, "avisos": {"tareas": "cada"}},
                          "web": {"local_workdir": wd["web"], "bot_api": bot_api}}}
    cfgfile = os.path.join(tmp, "workers.json")
    json.dump(cfg_raw, open(cfgfile, "w"))
    os.environ["WORKERS_CONFIG"] = cfgfile

    # --- config ------------------------------------------------------------------------------------------------------------------------
    ok(worker.validate(cfg_raw) == [], "config: the background block is valid", worker.validate(cfg_raw))
    bad = json.loads(json.dumps(cfg_raw))
    bad["background"] = {"host": "bad host!", "user": "Root", "key": "relative/key", "port": 0, "every_min": 99, "x": 1}
    errs = worker.validate(bad)
    ok(all(any(w in e for e in errs) for w in ("background.host", "background.user", "background.key", "background.known_hosts", "background.port",
                                                 "background.every_min", "unknown key 'x'")), "config: a bad host, user, key, missing known_hosts, port, interval and key are refused", errs)
    bad2 = json.loads(json.dumps(cfg_raw))
    bad2["people"] = {"p": {"remote_workdir": "aibridge/stacks/p/workdir", "jobs": {}}}
    bad2["host"] = "aibridge@h"
    ok(any("background: needs at least one person with local_workdir" in e for e in worker.validate(bad2)), "config: needs a person with local_workdir")
    nobg = {k: v for k, v in cfg_raw.items() if k != "background"}
    ok(worker.validate(nobg) == [], "config: the block is optional")
    cfg = worker.load_config(cfgfile)
    ok(cfg["background"]["user"] == "bridge" and cfg["background"]["port"] == 22 and cfg["background"]["every_min"] == 1, "config: defaults user bridge, port 22, every 1 min", cfg["background"])
    ok(worker.cmd_bg_tick({"people": {}}, now=1) == 0, "no background block: nothing to do")
    import io, contextlib
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = worker.main(["schedule", "bg"])
    ok(rc == 0 and out.getvalue().strip() == "*:0/1", "schedule bg prints the timer line", out.getvalue())

    inst = open(os.path.join(HERE, "workers", "install.sh")).read()
    ok('"bg" if "background" in' in inst and 'cmd="bg-tick"' in inst and "background_bridge.py" in inst and '"$SRC/../background.py"' in inst,
       "install.sh: the bg timer only when the config has the block, and it installs background.py and background_bridge.py")

    # --- in the person's hours: one notice, one message per allowed chat ---------------------------------------------------------------
    import background as bg
    loop = Loop(spool)
    day = (2026, 12, 2)
    t = ts(*day, 14, 0)
    bg.add(wd["ana"], "research the tango of Gardel, one page", t, lang="es")
    bg.add(wd["ana"], "one more for ana", t + 1, lang="es")
    Fake.seen.clear()
    worker.cmd_bg_tick(cfg, now=t + 5, transport=loop)
    ok(not sends(), "tick 1: submitted, nothing to tell yet")
    ok(bg.alive(wd["ana"], t + 6), "the heartbeat is there (so `gateway background add` will accept)")
    R.run(spool, 4, once=True, poll=0.05)
    worker.cmd_bg_tick(cfg, now=t + 70, transport=loop)
    msgs = sends()
    ok(sorted(x["body"]["chat_id"] for x in msgs) == ["111", "222"], "tick 2 (14:01): ONE message per allowed chat", [x["body"]["chat_id"] for x in msgs])
    ok(msgs and ES["ready_count"] in msgs[0]["body"]["text"] and "b1, b2" in msgs[0]["body"]["text"] and ES["scheduled"] not in msgs[0]["body"]["text"],
       "the text says two are ready, with the ids, and is not dressed as a reminder", msgs[0]["body"]["text"] if msgs else None)
    n_before = len(sends())
    worker.cmd_bg_tick(cfg, now=t + 130, transport=loop)
    ok(len(sends()) == n_before, "tick 3: told once, never again")
    ok(bg.result_text(wd["ana"], "b1").startswith("# b1") and "RESULT" in bg.result_text(wd["ana"], "b1"), "the result is in the person's folder")

    # --- tareas: cada (eva's operator base) = one notice per task -----------------------------------------------------------------------
    for i in (1, 2):
        bg.add(wd["eva"], f"task {i} of eva", t, lang="es")
    Fake.seen.clear()
    worker.cmd_bg_tick(cfg, only="eva", now=t + 200, transport=loop)
    R.run(spool, 4, once=True, poll=0.05)
    worker.cmd_bg_tick(cfg, only="eva", now=t + 260, transport=loop)
    texts = {x["body"]["text"] for x in sends()}
    ok(len(texts) == 2 and len(sends()) == 4, "operator base `tareas: cada`: two different notices, each to both chats", [x["body"]["text"][:50] for x in sends()])

    # --- at night: held for 08:00; push siempre goes out ---------------------------------------------------------------------------------
    night = ts(*day, 3, 10)
    bg.add(wd["ana"], "night task", night, lang="es")
    bg.add(wd["ana"], "urgent task", night, lang="es", push="siempre", lote="urg")
    Fake.seen.clear()
    worker.cmd_bg_tick(cfg, only="ana", now=night + 5, transport=loop)
    R.run(spool, 4, once=True, poll=0.05)
    worker.cmd_bg_tick(cfg, only="ana", now=night + 70, transport=loop)
    texts = [x["body"]["text"] for x in sends()]
    q = json.load(open(os.path.join(wd["ana"], ".avisos-cola.json")))["items"]
    ok(len(sends()) == 2 and all("«urg»" in x for x in texts) and "b4" in texts[0] and "b3" not in texts[0],
       "night: the push-siempre lote goes out at once, and only it", texts)
    held = [it for it in q if it["kind"] == "trabajo"]
    ok(len(held) == 1 and held[0]["state"] == "esperando_horario" and held[0]["at"] == ts(*day, 8, 0) and held[0]["src"].startswith("bg:"),
       "night: the other one is held for 08:00 in the person's zone", held)
    Fake.seen.clear()
    worker.cmd_agenda_tick(cfg, only="ana", spawn=False, now=ts(*day, 8, 0))
    ok(len(sends()) == 2 and "b3" in sends()[0]["body"]["text"] and ES["sent"] in sends()[0]["body"]["text"],
       "08:00: the held notice goes out as one message per chat, marked with its times", [x["body"]["text"][:120] for x in sends()])

    # --- web only: kept for the next message ----------------------------------------------------------------------------------------------
    bg.add(wd["web"], "web task", t, lang="es")
    Fake.seen.clear()
    worker.cmd_bg_tick(cfg, only="web", now=t + 300, transport=loop)
    R.run(spool, 4, once=True, poll=0.05)
    worker.cmd_bg_tick(cfg, only="web", now=t + 360, transport=loop)
    q = json.load(open(os.path.join(wd["web"], ".avisos-cola.json")))["items"]
    ok(not sends() and len(q) == 1 and q[0]["state"] == "proximo_mensaje" and q[0]["kind"] == "trabajo", "no bot: kept for the person's next message, nothing sent", q)
    worker.cmd_bg_tick(cfg, only="web", now=t + 420, transport=loop)
    ok(len(json.load(open(os.path.join(wd["web"], ".avisos-cola.json")))["items"]) == 1, "and not queued twice")

    # --- a chat that did not get it: retried, and the one that did is not sent it again -------------------------------------------------------
    t2 = ts(*day, 15, 0)
    bg.add(wd["ana"], "task with a partial failure", t2, lang="es")
    Fake.fail_chat = "222"
    Fake.seen.clear()
    worker.cmd_bg_tick(cfg, only="ana", now=t2 + 5, transport=loop)
    R.run(spool, 4, once=True, poll=0.05)
    worker.cmd_bg_tick(cfg, only="ana", now=t2 + 70, transport=loop)
    first = [x["body"]["chat_id"] for x in sends()]
    q = [it for it in json.load(open(os.path.join(wd["ana"], ".avisos-cola.json")))["items"] if it["kind"] == "trabajo"]
    ok(sorted(first) == ["111", "222"] and len(q) == 1 and q[0]["state"] == "esperando_horario" and len(q[0]["done"]) == 1,
       "partial failure: tried both, kept for a retry with the chat that got it marked", (first, q))
    Fake.fail_chat = None
    Fake.seen.clear()
    worker.cmd_agenda_tick(cfg, only="ana", spawn=False, now=t2 + 70 + worker.avisos.RETRY_S + 1)
    ok([x["body"]["chat_id"] for x in sends()] == ["222"], "the retry goes only to the chat that missed it", [x["body"]["chat_id"] for x in sends()])

    # --- review round: the bridge's memory, a hiccup reading the bot, a folder the bridge cannot enter -----------------------------------------
    memo = json.load(open(os.path.join(state, "background-bridge.json")))
    ok(isinstance(memo.get("last_ok"), int) and isinstance(memo.get("carried"), dict) and memo["carried"].get("ana", 0) >= 1,
       "the bridge keeps its own memory (last answer, tasks carried per person) outside the people's folders", memo)
    group = {"key": "b:cafe", "ids": ["b90"], "text": "✅ test notice", "push": "siempre", "lang": "es"}
    real_ready = worker.send_ready
    try:
        worker.send_ready = lambda cfg_, stack_: (None, "read_5", {})
        before = len(json.load(open(os.path.join(wd["web"], ".avisos-cola.json")))["items"])
        got = worker.background_notify(cfg, {"stack": "web", "workdir": wd["web"]}, group, t + 500)
        ok(got is False and len(json.load(open(os.path.join(wd["web"], ".avisos-cola.json")))["items"]) == before,
           "a hiccup reading the person's bot (not 'no bot') is NOT filed as web-only: not told yet, tried again next tick", got)
        worker.send_ready = lambda cfg_, stack_: (None, "no_bot", {})
        ok(worker.background_notify(cfg, {"stack": "web", "workdir": wd["web"]}, group, t + 500) is True, "and 'no bot' still keeps it for the next message")
    finally:
        worker.send_ready = real_ready
    real_stat = os.stat
    docker_cfg = {"apply": "docker"}
    qpath, qlock = os.path.join(wd["ana"], "background", "queue.json"), os.path.join(wd["ana"], "background", ".lock")

    def deny(path, *a, **k):
        if str(path) == qpath:
            raise PermissionError(13, "denied", path)
        return real_stat(path, *a, **k)
    os.stat = deny
    try:
        ok(worker._in_process(docker_cfg, wd["ana"], qpath, qlock, False) is False,
           "docker mode: a queue the bridge's user cannot even stat (another user's 0700 folder) is read through the container, not as 'missing'")
    finally:
        os.stat = real_stat
    ok(worker._in_process(docker_cfg, wd["ana"], os.path.join(wd["ana"], "nothing-here.json"), qlock, False) is True,
       "docker mode: a file that does not exist is an empty read in this process")

    # --- events: counts only -----------------------------------------------------------------------------------------------------------------
    raw = open(os.path.join(state, "events.jsonl")).read()
    evs = events(state)
    ok(any(e["subject"].endswith("background_tick") for e in evs) and any(e["subject"].endswith("background_notice") for e in evs), "events: background_tick and background_notice", [e["subject"] for e in evs][:8])
    ok("Gardel" not in raw and "tango" not in raw and TG_TOKEN not in raw and "nocturna" not in raw, "events never hold a task text or a token")


if __name__ == "__main__":
    sys.exit(main())
