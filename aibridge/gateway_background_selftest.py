#!/usr/bin/env python3
"""Offline checks for `gateway background` (a long task left for later: queued at once, told when done) and `gateway notices tasks`:
refused while the bridge heartbeat is stale, the immediate answer with the id and the place in line, what the person is promised (once
at the end, each, the lote, nothing on a web-only chat), the same task twice, the limits' messages, list / show (paged) / cancel, the
three languages, the older Spanish names, one gateway log line per call that never holds the task text, and the setting `tareas` in
.avisos.json (shown, set in several words, refused when wrong). No network, no bridge. Run: python3 -I gateway_background_selftest.py"""
import contextlib, importlib.machinery, importlib.util, io, json, os, sys, tempfile, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
tmp = tempfile.mkdtemp()
W, HH = f"{tmp}/workdir", f"{tmp}/hermes"
os.environ.update(GATEWAYS_CONFIG=f"{tmp}/gw.json", AIBRIDGE_PREFS=f"{tmp}/prefs.json", GATEWAY_LOG=f"{tmp}/log", GATEWAY_WORKDIR=W,
                  HERMES_TZ="America/Argentina/Buenos_Aires", HERMES_HOME=HH, BACKGROUND_MODULE=f"{HERE}/background.py", AVISOS_MODULE=f"{HERE}/avisos.py")
os.environ.pop("TELEGRAM_BOT_TOKEN", None)
os.makedirs(HH)
os.makedirs(W)
json.dump({}, open(f"{tmp}/gw.json", "w"))


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


gw = load("gw", f"{HERE}/gateway.py")
bg = gw.background_mod()
ES, RU = (gw.L.data("gateway_background_selftest", code) for code in ("es", "ru"))   # what is typed and expected, per language

fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {str(detail)[:1500]}"))
    if not ok:
        fails.append(name)


def lang(code):
    json.dump({"lang": code}, open(f"{tmp}/prefs.json", "w"))


def run(fn, *argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = fn(list(argv))
    return rc, out.getvalue().strip()


def bgc(*argv):
    return run(gw.cmd_background, *argv)


lang("es")
check("the module loads", bg is not None)
rc, out = bgc("add", "find cheap flights")
check("no bridge heartbeat: refused (rc 3), no promise of a notice", rc == 3 and ES["no_promise"] in out and ES["will_tell_lower"] not in out.replace(ES["no_promise"], ""), (rc, out))
check("and nothing was queued", bg.read(W)["tasks"] == [])
bg.beat(W)
open(f"{HH}/.env", "w").write("TELEGRAM_BOT_TOKEN=123:abc\n")
rc, out = bgc("add", "find cheap flights")
check("add: queued at once, id, next in line, one notice at the end (default), the chat goes on", rc == 0 and out.startswith(ES["queued_first"])
      and ES["once_when_all"] in out and ES["we_go_on"] in out, (rc, out))
rc, out = bgc("add", "make a price table", "of", "bicycles")
check("add: several words are one prompt; one task ahead", rc == 0 and "(b2)" in out and ES["one_ahead"] in out and bg.read(W)["tasks"][1]["prompt"] == "make a price table of bicycles", (rc, out))
rc, out = bgc("add", "find cheap flights")
check("the same task again: it was already queued", rc == 0 and out.startswith(ES["duplicate"]) and len(bg.read(W)["tasks"]) == 2, out)
rc, out = bgc("agregar", "with alias", "--lote", "trip")
check("the older Spanish name works; a lote promises the whole lote", rc == 0 and "(b3)" in out and ES["whole_batch"] in out, out)
rc, out = bgc("add", "no me avises", "--push", "never")
check("--push never: it says it will not write on its own", rc == 0 and ES["cannot_write"] in out and bg.read(W)["tasks"][3]["push"] == "nunca", out)
rc, out = bgc("add", "urgente", "--push", "always", "--timeout", "900", "--title", "Urgente 1")
t = bg.read(W)["tasks"][4]
check("--push always, --timeout and --title are stored", rc == 0 and t["push"] == "siempre" and t["timeout"] == 900 and t["title"] == "Urgente 1", (out, t))
check("bad options: push, timeout, lote, a flag with no value, nothing to do", [bgc("add", "x", "--push", "maybe")[0], bgc("add", "x", "--timeout", "5")[0],
      bgc("add", "x", "--lote", "a b")[0], bgc("add", "x", "--lote")[0], bgc("add")[0]] == [2] * 5)
rc, out = bgc("add", "y" * 8001)
check("a prompt that is too long says the sizes", rc == 2 and "8001" in out and "8000" in out, out)

# the setting
rc, out = run(gw.cmd_avisos, "tasks", "each")
check("gateway notices tasks each: saved, shown as one notice each", rc == 0 and ES["tasks_each_line"] in out, (rc, out))
rc, out = bgc("add", "now one for each")
check("add after that promises one notice each", ES["each_promise"] in out, out)
for words, want in (*ES["tasks_words"], (("at_end",), "al_final")):
    run(gw.cmd_avisos, "tareas", *words)
    check(f"gateway notices tasks {' '.join(words)} -> {want}", json.load(open(f"{W}/.avisos.json")).get("tareas") == want)
rc, out = run(gw.cmd_avisos, "tasks", "whenever")
check("a wrong value is refused and nothing changes", rc == 2 and ES["bad_value"] in out and json.load(open(f"{W}/.avisos.json")).get("tareas") == "al_final", out)
rc, out = run(gw.cmd_avisos, "ver")
check("notices show lists the background setting", ES["tasks_once_line"] in out, out)
check("avisos.clean knows `tareas` and refuses a bad value", gw.avisos_mod().clean({"tareas": "cada"})[0] == {"tareas": "cada"} and gw.avisos_mod().clean({"tareas": "x"})[1]
      and gw.avisos_mod().effective()["tareas"] == "al_final")

# list, show, cancel
rc, out = bgc("list")
check("list: header with the day's count and one line per task", rc == 0 and out.startswith(ES["list_head"]) and ES["queued_line"] in out
      and ES["b3_line"] in out, out)
check("no arguments = list", bgc() == bgc("list") and bgc("lista") == bgc("list"))
rc, out = bgc("show", "b1")
check("show a task that has not finished", rc == 0 and out == ES["b1_still_queued"], out)
check("show: unknown and badly written ids", [bgc("show", "b99")[0], bgc("show", "../x")[0], bgc("show")[0]] == [2, 2, 2])
bg.claim(W, "b1", "w" + "ab" * 8, time.time())
bg.finish(W, "b1", "ok", 4.0, "X" * 3500 + "FIN", time.time())
rc, out = bgc("show", "b1")
check("show a finished task: the start of the result and how to go on", rc == 0 and out.startswith("# b1 · find cheap flights") and ES["b1_more"] in out, out[-200:])
rc, out = bgc("show", "b1", "--from", "3000")
check("show --from: the rest, no 'more' line", rc == 0 and out.rstrip().endswith("FIN") and ES["continues_word"] not in out, out[-100:])
rc, out = bgc("cancel", "b2")
check("cancel a queued task", rc == 0 and out == "✅ Cancelada b2.", out)
check("show a cancelled task", bgc("show", "b2")[1] == ES["b2_cancelled"])
check("cancel: unknown, finished, no argument", [bgc("cancel", "b99")[1], bgc("cancel", "b1")[1], bgc("cancel")[0]] == [ES["not_found"], ES["already_done"], 2])
rc, out = bgc("frobnicate")
check("an unknown subcommand is a one-line hint", rc == 2 and "gateway help background" in out and len(out) < 200, out)

# limits' messages
w2 = f"{tmp}/w2"
os.makedirs(w2)
for i in range(50):
    bg.add(w2, f"t{i}", time.time())
gw.WORKDIR = w2
bg.beat(w2)
rc, out = bgc("add", "the 51st")
check("the 51st: says 50 and the maximum", rc == 2 and ES["fifty_waiting"] in out and ES["max_fifty"] in out, out)
gw.WORKDIR = W

# web only: no push
os.unlink(f"{HH}/.env")
rc, out = bgc("add", "on the web")
check("a chat without Telegram: queued, but it does not promise a notice", rc == 0 and ES["cannot_write"] in out and ES["will_tell"] not in out, out)
open(f"{HH}/.env", "w").write("TELEGRAM_BOT_TOKEN=123:abc\n")

# the person's own push setting for jobs decides what is promised (review round)
rc, out = run(gw.cmd_avisos, "push", "job", "never")
rc, out = bgc("add", "with the job push off")
check("jobs push `never` (the person's own setting): no promise to write", rc == 0 and ES["cannot_write"] in out and ES["will_tell"] not in out, out)
rc, out = run(gw.cmd_avisos, "push", "job", "digest")
rc, out = bgc("add", "with the job push as a summary")
check("jobs push `digest`: it says it goes in the daily summary, not before", rc == 0 and ES["daily_summary"] in out and ES["will_tell"] not in out, out)
rc, out = bgc("add", "but this one yes", "--push", "always")
check("a task's own --push always wins over the person's setting", rc == 0 and ES["will_tell"] in out, out)
run(gw.cmd_avisos, "push", "job", "hours")
# a stale heartbeat: list and show say the queue is waiting, not the promise of a notice
hb = os.path.join(W, "background", "bridge.json")
json.dump({"t": int(time.time()) - 3600}, open(hb, "w"))
rc, out = bgc("list")
check("list with a stale heartbeat warns that nothing is carried and no notice comes", ES["no_answer"] in out and ES["no_notices"] in out, out)
waiting_id = next(t["id"] for t in bg.read(W)["tasks"] if t["state"] == "queued")
rc, out = bgc("show", waiting_id)
check("show of a waiting task with a stale heartbeat says so too", ES["still_queued"] in out and ES["no_notices"] in out, out)
bg.beat(W)
rc, out = bgc("list")
check("with a fresh heartbeat there is no warning", ES["no_answer"] not in out, out)
check("the usage text no longer promises a fixed phrase", ES["old_fixed_phrase"] not in (gw.__doc__ or "") and "queued, I will tell you" not in (gw.__doc__ or ""))

# languages
lang("en")
check("English", bgc("add", "english one")[1].startswith("✅ Queued (b") and bgc("list")[1].startswith("Background tasks (") and bgc("cancel", "b99")[1] == "I did not find that task.")
lang("ru")
check("Russian", bgc("add", RU["task"])[1].startswith(RU["queued_head"]) and bgc("list")[1].startswith(RU["list_head"]))
rc, out = run(gw.cmd_avisos, "ver")
check("Russian notices show has the line", RU["setting_line"] in out, out)
lang("es")

# the verb, its English name and the log
check("`fondo` is the internal verb and `background` its English name", gw.VERB_EN.get("background") == "fondo" and gw.HELP_AREA.get("fondo") == "background")
check("it is in the usage text", "background" in gw.usage_areas() and "notices" in gw.usage_areas())
logtxt = open(f"{tmp}/log").read()
recs = [json.loads(x) for x in logtxt.splitlines() if '"background"' in x]
check("one log line per call with sub and rc only", recs and all(set(r) - {"t", "ts", "time", "stack"} <= {"cmd", "sub", "rc"} for r in recs), recs[:2])
check("the log never holds a task text", "vuelos baratos" not in logtxt and "bicicletas" not in logtxt and "english one" not in logtxt)

print("\n".join(fails) or "gateway_background_selftest: all ok")
sys.exit(1 if fails else 0)
