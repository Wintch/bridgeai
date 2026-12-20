#!/usr/bin/env python3
"""Offline checks for `gateway aviso` (a promise to write later, backed by a real watcher): the kinds hora/en (a one-shot agenda
recordatorio with its due time), fin (pid, file, ledger job) and llegada (the live location track), lista and borrar; the refusals
(no Telegram, no agenda runner, a runner that cannot deliver through this bot, no jobwatch, no live location, bad times); the jobs block that lists every live aviso; jobwatch
reporting each kind in the person's language; and the metadata-only log line. Fake HERMES_HOME, workdir, jobs dir, track and ledger;
no network. Run: python3 -I gateway_aviso_selftest.py"""
import contextlib, datetime, importlib.machinery, importlib.util, io, json, os, subprocess, sys, tempfile, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
W, JOBS, HH, TRACK = f"{tmp}/workdir", f"{tmp}/workdir/jobs", f"{tmp}/hermes", f"{tmp}/workdir/.location-track.jsonl"
os.environ.update(GATEWAYS_CONFIG=f"{tmp}/gw.json", AIBRIDGE_PREFS=f"{tmp}/prefs.json", GATEWAY_LOG=f"{tmp}/log", GATEWAY_WORKDIR=W,
                  HERMES_TZ="America/Argentina/Buenos_Aires", AGENDA_FILE=f"{W}/.agenda.json", AIBRIDGE_JOBS_DIR=JOBS, JOBWATCH_DIR=JOBS,
                  HERMES_HOME=HH, AIBRIDGE_LOCATION_TRACK=TRACK, TRABAJOS_DIR=f"{W}/.trabajos", TRABAJOS_MODULE=f"{HERE}/trabajos.py")
os.environ.pop("TELEGRAM_BOT_TOKEN", None)
os.makedirs(f"{HH}/cron")
os.makedirs(W)
json.dump({}, open(f"{tmp}/gw.json", "w"))
json.dump({"desde": "00:00",
           "hasta": "00:00"}, open(f"{W}/.avisos.json", "w"))   # notice hours always open: these checks do not depend on the clock


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


gw = load("gw", f"{HERE}/gateway.py")
tr = load("tr_t", f"{HERE}/trabajos.py")
jw = load("jw_t", f"{HERE}/jobwatch.py")
AG = f"{W}/.agenda.json"
ES, RU = (gw.L.data("gateway_aviso_selftest", code) for code in ("es", "ru"))   # what is typed and expected, per language

fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {str(detail)[:1500]}"))
    if not ok:
        fails.append(name)


def lang(code):
    json.dump({"lang": code}, open(f"{tmp}/prefs.json", "w"))


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = gw.cmd_aviso(list(argv))
    return rc, out.getvalue().strip()


def entries():
    try:
        return json.load(open(AG))["entries"]
    except OSError:
        return []


def files():
    return sorted(n for n in os.listdir(JOBS) if n.endswith(".json")) if os.path.isdir(JOBS) else []


def job(name):
    return json.load(open(os.path.join(JOBS, name)))


def pin(lat, lon, t=None):
    with open(TRACK, "a") as f:
        f.write(json.dumps({"t": t or time.time(), "time": "x", "lat": lat, "lon": lon, "acc_m": 10, "heading": None, "live": 900, "msg": 1}) + "\n")


def watch():
    """One jobwatch pass, files aged past its 3-second guard; its stdout (what Telegram would get)."""
    for n in files():
        p = os.path.join(JOBS, n)
        os.utime(p, (time.time() - 10, time.time() - 10))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        jw.main()
    return out.getvalue().strip()


lang("es")
tz = gw.aviso_tz()[1]

# --- no Telegram: nothing can write on its own -----------------------------------------------------------------------------
rc, out = run("en", "20m", "take out the pizza")
check("no Telegram: refused (exit 3), says so, tells the model not to promise, writes nothing",
      rc == 3 and "Telegram" in out and "Do not promise" in out and not os.path.exists(AG) and not files(), out)
rc, out = run("lista")
check("lista with nothing: says nothing will write on its own", rc == 0 and out.startswith(ES["none_active"]), out)
open(f"{HH}/.env", "w").write("TELEGRAM_BOT_TOKEN=123:abc\n")

# --- hora / en: a one-shot recordatorio in the agenda ---------------------------------------------------------------------
rc, out = run("en", "20m", "take out the pizza")
check("no agenda runner: refused (exit 3), nothing saved", rc == 3 and "administrador" in out and not entries(), out)
open(f"{W}/.agenda-runner", "w").write(str(int(time.time())))
# the runner says it cannot deliver through this bot (workers/worker.py send_state -> .agenda-send): refused at once, nothing saved
SEND = f"{W}/.agenda-send"
for state in ("no_bot", "no_route"):
    json.dump({"ts": int(time.time()), "send": state}, open(SEND, "w"))
    rc, out = run("en", "20m", "take out the pizza")
    check(f"runner cannot deliver ({state}): refused (exit 3), says so, tells the model not to promise, nothing saved",
          rc == 3 and ES["cannot_write"] in out and "Do not promise" in out and not entries(), out)
lang("ru")
rc, out = run("hora", "10:00", "x")
check("the refusal in the person's language (ru)", rc == 3 and RU["through_bot"] in out, out)
lang("es")
json.dump({"ts": int(time.time()) - 4 * 3600, "send": "no_bot"}, open(SEND, "w"))
check("a check older than the runner's mark limit is not known: not a refusal", gw.agenda_runner_send() is None and gw.agenda_can_deliver())
os.remove(SEND)
check("no .agenda-send (an older runner): not a refusal", gw.agenda_runner_send() is None and gw.agenda_can_deliver())
open(SEND, "w").write("{bad")
check("an unreadable .agenda-send: not a refusal", gw.agenda_can_deliver())
json.dump({"ts": int(time.time()), "send": "ok"}, open(SEND, "w"))
check("ok: delivered", gw.agenda_runner_send() == "ok" and gw.agenda_can_deliver())
t0 = time.time()
rc, out = run("en", "20", "min", "take out the pizza")
e = entries()[-1] if entries() else {}
check("en 20 min: an agenda recordatorio, once, via aviso, with its text and id a1", rc == 0 and out.startswith(ES["notice_a1"]) and e.get("type") == "recordatorio"
      and e.get("once") is True and e.get("via") == "aviso" and e.get("params") == {"text": "take out the pizza"} and not e.get("paused"), (out, e))
check("its due time is 20 min ahead, on a whole minute", 1200 <= e.get("due", 0) - t0 <= 1260 and e["due"] % 60 == 0, e.get("due"))
dl = datetime.datetime.fromtimestamp(e["due"], tz)
check("its schedule is that minute, hour, day and month (the runner fires it once)", e.get("schedule") == f"{dl.minute} {dl.hour} {dl.day} {dl.month} *", e.get("schedule"))
rc, out = run("en", "20m", "take out the pizza")
check("the same again is not repeated", rc == 0 and "a1" in out and len(entries()) == 1, out)
check("spans: 2h, 1h30, 90min, 1:30, 5", [gw.aviso_span([x])[0] for x in ("2h", "1h30", "90min", "1:30", "5")] == [120, 90, 90, 90, 5])
check("bad spans are refused", all(gw.aviso_span([x])[0] is None for x in ("", "0", "abc", "-5", "2x")))

later = datetime.datetime.fromtimestamp(time.time() + 3 * 3600, tz)
rc, out = run("hora", later.strftime("%H:%M"), "call the dentist")
e = entries()[-1]
check("hora HH:MM: the next time it happens, a2", rc == 0 and "a2" in out and abs(e["due"] - (int(time.time() + 3 * 3600) // 60 * 60)) <= 60, (out, e))
earlier = datetime.datetime.fromtimestamp(time.time() - 3600, tz)
rc, out = run("hora", earlier.strftime("%H:%M"), "regar")
e = entries()[-1]
check("a time already gone today is tomorrow", rc == 0 and 23 * 3600 - 120 <= e["due"] - time.time() <= 23 * 3600 + 60, (out, e.get("due")))
rc, out = run("hora", "9:30", ES["tomorrow"], "appointment")
e = entries()[-1]
d = datetime.datetime.fromtimestamp(e["due"], tz)
check("hora 9:30 tomorrow", rc == 0 and d.hour == 9 and d.minute == 30 and d.date() == (datetime.datetime.now(tz) + datetime.timedelta(days=1)).date(), (out, d))
past = datetime.datetime.now(tz) - datetime.timedelta(days=2)
rc, out = run("hora", "10:00", past.strftime("%d/%m/%Y"), "x")
check("an explicit day that has passed is refused", rc == 2 and ES["passed"] in out, out)
rc, out = run("hora", "10:00", (datetime.datetime.now(tz) + datetime.timedelta(days=45)).strftime("%d/%m/%Y"), "x")
check("more than 31 days ahead is refused", rc == 2 and "31" in out, out)
for bad in (["25:00", "x"], ["10:75", "x"], ["mediodia", "x"]):
    rc, out = run("hora", *bad)
    check(f"bad time {bad[0]} refused", rc == 2 and ES["not_valid"] in out, out)
rc, out = run("en", "10m")
check("no text: refused", rc == 2 and "texto" in out, out)
n_before = len(entries())

# --- fin: a job file read by jobwatch ----------------------------------------------------------------------------------------
proc = subprocess.Popen(["sleep", "60"])
rc, out = run("fin", "Video render", "--pid", str(proc.pid))
check("no jobwatch cron: refused (exit 3), no file", rc == 3 and "jobwatch" in out and not files(), out)
check("and it says nothing will be written and what the person can do now, not only that the administrator has to be told",
      ES["will_not_write"] in out and "/jobs" in out and "/feedback" in out and ES["tell_admin"] not in out, out)
check("the model is told not to promise a message, nor that it will tell the administrator; a timed reminder is still offered",
      "Do not promise to write later" in out and "do not say you will tell the administrator" in out and "gateway notice at HH:MM" in out, out)
json.dump({"jobs": [{"id": "j1", "name": "jobwatch", "enabled": True, "paused_at": "2026-01-01T00:00:00Z"}]}, open(f"{HH}/cron/jobs.json", "w"))
os.rename(f"{W}/.agenda-runner", f"{W}/.agenda-runner.off")
rc, out = run("llegada", "-34.6,-58.4", "--radius", "500")
check("arrival with the watcher paused: says to write when close; with no agenda either, no reminder is offered",
      rc == 3 and ES["write_when_close"] in out and "gateway notice at" not in out and not files(), out)
os.rename(f"{W}/.agenda-runner.off", f"{W}/.agenda-runner")
json.dump({"jobs": [{"id": "j1", "name": "jobwatch", "enabled": True}]}, open(f"{HH}/cron/jobs.json", "w"))
rc, out = run("fin", "Video render", "--pid", str(proc.pid))
check("fin --pid: aviso-v1.json with the pid, title, language, timeout", rc == 0 and out.startswith(ES["notice_v1"]) and files() == ["aviso-v1.json"]
      and job("aviso-v1.json") | {"started": 0} == {"aviso": "v1", "kind": "fin", "title": "Video render", "pid": proc.pid, "timeout_min": 120, "lang": "es", "started": 0}, (out, files()))
check("the job file is private (0600)", oct(os.stat(os.path.join(JOBS, "aviso-v1.json")).st_mode & 0o777) == "0o600")
rc, out = run("fin", "Video render", "--pid", str(proc.pid))
check("the same fin again is not repeated", rc == 0 and "v1" in out and files() == ["aviso-v1.json"], out)
done = subprocess.Popen(["true"])
done.wait()
rc, out = run("fin", "x", "--pid", str(done.pid))
check("a pid that already ended is refused", rc == 2 and ES["already_ended"] in out, out)
open(f"{W}/ya.mp4", "w").write("x")
rc, out = run("done", "x", "--file", f"{W}/ya.mp4")
check("a file already there is refused", rc == 2 and ES["exists"] in out, out)
for bad in ("relative/x.mp4", "/etc/passwd.new", "/workdir/../etc/x"):
    rc, out = run("fin", "x", "--archivo", bad)
    check(f"a path outside the allowed folders is refused ({bad})", rc == 2 and ES["bad_path"] in out, out)
rc, out = run("fin", "x")
check("fin with nothing to watch is refused", rc == 2 and "--pid" in out, out)
rc, out = run("fin", "x", "--pid", str(proc.pid), "--max", "99999")
check("--max beyond the cap is refused", rc == 2 and "--max" in out, out)
lg = gw.ledger()
tid = lg.start("video corto", "video", "gateway makevideo --secs 5 -- x out.mp4", now=int(time.time()))
rc, out = run("fin", "Short clip", "--trabajo", tid)
check("fin --trabajo with a running ledger job: v2", rc == 0 and "v2" in out and job("aviso-v2.json").get("trabajo") == tid, out)
rc, out = run("fin", "x", "--trabajo", "t999")
check("an unknown ledger job is refused", rc == 2 and "t999" in out, out)
tid2 = lg.start("another", "video", "gateway makevideo --secs 2 -- y out2.mp4", now=int(time.time()))
lg.finish(tid2, 0)
rc, out = run("fin", "x", "--trabajo", tid2)
check("a ledger job already finished is refused", rc == 2 and ES["already_ended"] in out, out)
rc, out = run("fin", "Salida", "--archivo", f"{W}/salida.mp4")
check("fin --archivo: v3", rc == 0 and "v3" in out and job("aviso-v3.json").get("done_file") == f"{W}/salida.mp4", out)

# --- llegada: the live location track ---------------------------------------------------------------------------------------
rc, out = run("llegada", "-34.6000,-58.4000")
check("no track: refused (exit 3), asks to share the live location", rc == 3 and ES["live_location"] in out and len(files()) == 3, out)
pin(-34.6100, -58.4000, time.time() - 3600)
rc, out = run("llegada", "-34.6000,-58.4000")
check("a track an hour old: refused too", rc == 3 and "60 min" in out, out)
pin(-34.6100, -58.4000)                                   # about 1.1 km south of the place
rc, out = run("llegada", "-34.6000,-58.4000", "--radio", "20")
check("a radius under 50 m is refused", rc == 2 and "Radio" in out, out)
rc, out = run("arrival", "-34.6000,-58.4000", "--radius", "2000")
check("already inside the radius: says so, creates nothing", rc == 0 and ES["already_at"] in out and len(files()) == 3, out)
rc, out = run("llegada", "-34.6000,-58.4000", "--radio", "300", "Get off at the next stop")
j4 = job("aviso-v4.json") if "aviso-v4.json" in files() else {}
check("llegada: v4 with the place, radius, the track time it starts after, and the text", rc == 0 and "v4" in out and "1.1 km" in out
      and j4.get("watch") == "llegada" and j4.get("radius_m") == 300 and j4.get("lat") == -34.6 and j4.get("title") == "Get off at the next stop" and j4.get("since"), (out, j4))

# --- lista, the jobs block ---------------------------------------------------------------------------------------------------
rc, out = run("lista")
check("lista: every agenda reminder and every job file, with their ids", rc == 0 and all(x in out for x in ("a1", "a2", "a3", "a4", "v1", "v2", "v3", "v4"))
      and "take out the pizza" in out and "300 m" in out, out)
blk = tr.build_context(tr._empty())
check("the jobs block lists the avisos even with an empty ledger", ES["block_word"] in blk and all(x in blk for x in ("a1 reminder at", "v1 on job end", "v4 on arrival")) and "take out the pizza" in blk, blk[-900:])
check("and tells the model that nothing else will write", "ONLY things that will write" in blk and "gateway aviso" in blk)
check("the block stays under its cap", len(blk) <= tr.CONTEXT_CAP, len(blk))
check("no avisos and no work: no block", tr.build_context(tr._empty(), notices=[]) == "")
old = dict(entries()[0])
check("a reminder long past (the runner never paused it) is not listed", not any(a["id"] == "a1" for a in tr.avisos(now=old["due"] + 7200)))

# --- borrar ---------------------------------------------------------------------------------------------------------------------
rc, out = run("borrar", "v3")
check("borrar v3 removes its file", rc == 0 and "v3" in out and "aviso-v3.json" not in files(), out)
rc, out = run("borrar", "a2")
check("borrar a2 removes that agenda reminder", rc == 0 and not any(x["id"] == "a2" for x in entries()), out)
with contextlib.redirect_stdout(io.StringIO()):
    gw.cmd_agenda(["add", "subs", "0 9 * * *"])
sid = entries()[-1]["id"]
rc, out = run("borrar", sid)
check("an agenda entry that is not a reminder is not removed here", rc == 2 and any(x["id"] == sid for x in entries()), out)
json.dump({"watch": "escritorio", "title": "Escritorio", "started": int(time.time()), "timeout_min": 1440}, open(f"{JOBS}/escritorio.json", "w"))
rc, out = run("borrar", "escritorio")
check("the desktop's watch is left to the desktop", rc == 2 and os.path.exists(f"{JOBS}/escritorio.json"), out)
os.unlink(f"{JOBS}/escritorio.json")
rc, out = run("borrar", "v77")
check("an unknown id: exit 2", rc == 2 and "v77" in out, out)
rc, out = run("fin", "Otra", "--archivo", f"{W}/otra.mp4")
check("ids are never reused after a removal (v5, not v3)", rc == 0 and "v5" in out, out)

# --- the cap on live job files --------------------------------------------------------------------------------------------------
for i in range(20):
    rc, out = run("fin", f"cap {i}", "--archivo", f"{W}/cap{i}.mp4")
    if rc:
        break
check(f"at most {gw.AVISO_MAX_FILES} job-file avisos (each keeps the stack awake)", rc == 2 and len([f for f in files() if f.startswith("aviso-")]) == gw.AVISO_MAX_FILES, out)
for f in files():
    if job(f).get("title", "").startswith("cap"):
        os.unlink(os.path.join(JOBS, f))

# --- jobwatch reports each kind once, in the person's language -------------------------------------------------------------------
check("jobwatch: nothing done yet, silence", watch() == "")
proc.kill()
proc.wait()
out = watch()
check("the pid ended: '✅ Video render finished', file gone", "✅ Video render " + ES["finished"] in out and "aviso-v1.json" not in files(), out)
lg.finish(tid, 1, reason="boom")
out = watch()
check("the ledger job failed: '❌ Short clip failed'", "❌ Short clip " + ES["failed"] in out and "aviso-v2.json" not in files(), out)
pin(-34.6050, -58.4000)                                    # ~550 m: still outside 300 m
check("a point outside the radius: silence", watch() == "" and "aviso-v4.json" in files())
pin(-34.6010, -58.4000)                                    # ~110 m
out = watch()
check("a point inside the radius: '📍 Get off at the next stop (111 m away ...)', file gone", out.startswith("📍 Get off at the next stop") and "111 m" in out and "aviso-v4.json" not in files(), out)
lang("ru")
pin(-34.6200, -58.4000)
rc, _ = run("llegada", "-34.6000,-58.4000", "--radio", "500")
nm = [f for f in files() if job(f).get("watch") == "llegada"][0]
jj = job(nm)                                               # as if 40 min went by with no new point: the track and the job moved back
lines = open(TRACK).read().splitlines()
last = json.loads(lines[-1])
last["t"] -= 2400
open(TRACK, "w").write(json.dumps(last) + "\n")
jj["started"] -= 2400
jj["since"] = last["t"]
json.dump(jj, open(os.path.join(JOBS, nm), "w"))
out = watch()
check("no new live point for 30 min: says it stopped watching (ru), file gone", RU["live"] in out and nm not in files(), out)
rc, _ = run("fin", RU["video"], "--archivo", f"{W}/ru.mp4")
nm = [f for f in files() if job(f).get("title") == RU["video"]][0]
open(f"{W}/ru.mp4", "w").write("x")
out = watch()
check("a file that appeared: done, in Russian", "✅ " + RU["video"] + ": " + RU["ready"] in out, out)
lang("es")

# --- the log line carries metadata only -----------------------------------------------------------------------------------------
logtxt = open(f"{tmp}/log").read()
recs = [json.loads(x) for x in logtxt.splitlines() if '"aviso"' in x]
check("one log line per call, sub and exit code only", recs and all(set(r) - {"ts", "t", "time", "stack"} <= {"cmd", "sub", "rc"} for r in recs), recs[:2])
check("no text, place or path in the log", not any(x in logtxt for x in ("pizza", "dentista", "Bajate", "-34.6", "salida.mp4")))

# --- usage, help ------------------------------------------------------------------------------------------------------------------
rc, out = run("volar")
check("an unknown sub: exit 2, a one-line hint naming the English verb", rc == 2 and "gateway help notice" in out, out)
for name in ("notice", "aviso"):          # English is the verb; the older Spanish name is a hidden alias with the same text
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = gw.cmd_help([name])
    check(f"gateway help {name} shows the notice usage in English names (at, in, done, arrival, list, remove, --push always|hours|never)",
          rc == 0 and "gateway notice at HH:MM [DD/MM|tomorrow]" in out.getvalue() and "[--push always|hours|never] [--follow-up]" in out.getvalue()
          and "gateway aviso" not in out.getvalue() and "siempre|horario" not in out.getvalue(), out.getvalue()[:200])
for name in ("notice", "aviso"):          # the top-level dispatch takes both
    out, real_argv = io.StringIO(), sys.argv
    sys.argv = ["gateway", name, "volar"]
    try:
        with contextlib.redirect_stdout(out):
            rc = gw.main()
    finally:
        sys.argv = real_argv
    check(f"gateway {name} reaches the notice command (an unknown sub gets its hint)", rc == 2 and "gateway help notice" in out.getvalue(), out.getvalue())
check("the areas list shows notice and notices, not aviso or avisos", "notice" in gw.usage_areas() and "notices" in gw.usage_areas()
      and "aviso" not in gw.usage_areas() and "avisos" not in gw.usage_areas())

_tz_old = os.environ.get("HERMES_TZ")
os.environ["HERMES_TZ"] = "America/Argentina/Buenos_Aires"
check("times are said in the person's zone, not the container's UTC clock",
      gw._agenda_when(1796008920) == datetime.datetime.fromtimestamp(1796008920, datetime.timezone(datetime.timedelta(hours=-3))).strftime("%d/%m %H:%M"),
      gw._agenda_when(1796008920))
os.environ.pop("HERMES_TZ") if _tz_old is None else os.environ.__setitem__("HERMES_TZ", _tz_old)

print("\n".join(fails) or "gateway_aviso_selftest: all ok")
sys.exit(1 if fails else 0)
