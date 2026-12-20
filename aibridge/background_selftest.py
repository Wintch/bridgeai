#!/usr/bin/env python3
"""Offline checks for background.py (the person's queue of background tasks): add and its limits (50 waiting, 300 a day, 8000 characters),
the same task twice, the batch (lote) name, cancel, the bridge's steps (claim, submitted, finish, dropped), the notices (al_final waits
for everything without a lote, cada one by one, a lote whole, the 6 h hold), the result file, the heartbeat, a queue that cannot be read
is never replaced, a link planted in the workdir is refused, files are private, and the one-JSON-line interface (run_op, as in a
one-shot container). Run: python3 -I background_selftest.py"""
import importlib.machinery, importlib.util, json, os, stat, subprocess, sys, tempfile
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
ES, RU = (json.load(open(os.path.join(HERE, "locales", tag, "background_selftest.data.json"), encoding="utf-8")) for tag in ("es", "ru"))
loader = importlib.machinery.SourceFileLoader("bg", f"{HERE}/background.py")
spec = importlib.util.spec_from_loader("bg", loader)
bg = importlib.util.module_from_spec(spec)
loader.exec_module(bg)
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {str(detail)[:1500]}"))
    if not ok:
        fails.append(name)


def person():
    d = tempfile.mkdtemp(prefix="wd-")
    return d


T0 = 1_800_000_000          # 2027-01-15 ~08:00 UTC
wd = person()

# ---- add
r = bg.add(wd, "  research bicycle prices  ", T0, lang="es")
check("add: id b1, first in line, 1 waiting", r == {"ok": True, "id": "b1", "ahead": 0, "waiting": 1, "today": 1, "dup": False}, r)
r2 = bg.add(wd, "second task", T0 + 1, lang="es")
check("add: the second is behind the first", r2["id"] == "b2" and r2["ahead"] == 1 and r2["waiting"] == 2, r2)
r3 = bg.add(wd, "research bicycle prices", T0 + 2)
check("the same task again is that task, nothing new", r3["ok"] and r3["id"] == "b1" and r3["dup"] and bg.read(wd)["today"] == 2, r3)
check("the same prompt in another lote is a new task", bg.add(wd, "research bicycle prices", T0 + 3, lote="bikes")["id"] == "b3")
check("empty prompt refused", bg.add(wd, "   ", T0)["why"] == "empty")
check("a prompt over the limit refused, with the sizes", bg.add(wd, "x" * 8001, T0) == {"ok": False, "why": "long", "n": 8001, "max": 8000})
check("8000 characters pass", bg.add(wd, "y" * 8000, T0)["ok"])
check("bad lote names refused", all(bg.add(wd, "t", T0, lote=l)["why"] == "lote" for l in ("a b", "x/y", "", "a" * 33, "../x")))
check("bad push refused", bg.add(wd, "t", T0, push="always")["why"] == "push")
check("timeout bounds", [bg.add(wd, "t", T0, timeout=t).get("why") for t in (29, 1801, "5")] == ["timeout"] * 3 and bg.add(wd, "t-ok", T0, timeout=1800)["ok"])
q = bg.read(wd)
check("title is the first words, one line, 60 characters", q["tasks"][0]["title"] == "research bicycle prices")
check("a title option has its line breaks and double spaces cleaned", bg.add(wd, "z " * 100, T0, title="My\nlong  title")["ok"] and bg.read(wd)["tasks"][-1]["title"] == "My long title")
bg.add(wd, "word " * 40, T0 + 9)
check("a long prompt gives a title of exactly 60 characters", len(bg.read(wd)["tasks"][-1]["title"]) == 60 and bg.read(wd)["tasks"][-1]["title"].startswith("word word"), bg.read(wd)["tasks"][-1]["title"])

# ---- files are private; the queue is one JSON file
qp = os.path.join(wd, "background", "queue.json")
check("queue file 0600, folders 0700", stat.S_IMODE(os.stat(qp).st_mode) == 0o600 and stat.S_IMODE(os.stat(os.path.join(wd, "background")).st_mode) == 0o700)

# ---- the limit of 50 waiting
wd2 = person()
for i in range(50):
    assert bg.add(wd2, f"task {i}", T0 + i)["ok"]
r = bg.add(wd2, "one more", T0 + 60)
check("the 51st waiting task is refused", r == {"ok": False, "why": "limit_queue", "n": 50, "max": 50}, r)
bg.claim(wd2, "b1", "w" + "0" * 16, T0 + 61)
bg.submitted(wd2, "b1")
check("a running task still counts as waiting", bg.add(wd2, "one more", T0 + 62)["why"] == "limit_queue")
bg.finish(wd2, "b1", "ok", 3.2, "done", T0 + 70)
check("when one finishes there is room again", bg.add(wd2, "one more", T0 + 71)["ok"])

# ---- the limit of 300 a day, in the person's day (zone), and the new day resets it
wd3 = person()
n_ok = 0
for i in range(300):
    r = bg.add(wd3, f"t{i}", T0, tz="America/Argentina/Buenos_Aires")
    n_ok += r["ok"]
    if i % 40 == 39:                                 # keep the queue below 50: finish what waits
        for t in bg.read(wd3)["tasks"]:
            if t["state"] == "queued":
                bg.cancel(wd3, t["id"], T0)
r = bg.add(wd3, "the 301st", T0)
check("300 a day are accepted and the 301st is refused", n_ok == 300 and r == {"ok": False, "why": "limit_day", "n": 300, "max": 300}, (n_ok, r))
check("the next local day starts again", bg.add(wd3, "the 301st", T0 + 86400)["ok"])
# the day is the person's: 02:30 UTC and 03:30 UTC are the same day in UTC-3 only until 03:00 UTC
wd4 = person()
bg.add(wd4, "a", 1_800_000_000 - (1_800_000_000 % 86400) + 2 * 3600, tz="America/Argentina/Buenos_Aires")
bg.add(wd4, "b", 1_800_000_000 - (1_800_000_000 % 86400) + 4 * 3600, tz="America/Argentina/Buenos_Aires")
check("the day follows the person's zone (UTC-3 midnight = 03:00 UTC)", bg.read(wd4)["today"] == 1, bg.read(wd4))

# ---- the bridge's steps
wd = person()
for p in ("one", "two", "three"):
    bg.add(wd, p, T0)
v = bg.view(wd)
check("view: the three waiting, with their prompts", [t["id"] for t in v["tasks"]] == ["b1", "b2", "b3"] and v["tasks"][0]["prompt"] == "one" and v["drop"] == [], v)
check("claim needs a well-formed worker id", not bg.claim(wd, "b1", "../etc", T0) and not bg.claim(wd, "b1", "w123", T0))
rid = "w" + "ab" * 8
check("claim: queued -> sent", bg.claim(wd, "b1", rid, T0 + 5) and bg.read(wd)["tasks"][0]["state"] == "sent" and bg.read(wd)["tasks"][0]["submitted"] is False)
check("claim twice does nothing", not bg.claim(wd, "b1", "w" + "cd" * 8, T0 + 6) and bg.read(wd)["tasks"][0]["remote"] == rid)
check("submitted marks it", bg.submitted(wd, "b1") and bg.read(wd)["tasks"][0]["submitted"] is True)
check("finish ok: done, result file written, prompt dropped", bg.finish(wd, "b1", "ok", 12.34, "long result", T0 + 30) == "done"
      and bg.read(wd)["tasks"][0]["prompt"] == "" and bg.read(wd)["tasks"][0]["secs"] == 12.3)
res = bg.result_text(wd, "b1")
check("result file: header with id, title, status and seconds; then the output", res.startswith("# b1 · one\nstatus: ok · 12.3 s\n\nlong result"), res)
rp = os.path.join(wd, "background", "res", "b1.md")
check("result file is private", stat.S_IMODE(os.stat(rp).st_mode) == 0o600)
check("finishing again changes nothing", bg.finish(wd, "b1", "failed", 1, "other", T0 + 40) == "skipped" and "long result" in bg.result_text(wd, "b1"))
check("finish of an unknown task is skipped", bg.finish(wd, "b99", "ok", 1, "x", T0) == "skipped")
check("a strange status is a failure", (bg.claim(wd, "b2", "w" + "11" * 8, T0), bg.finish(wd, "b2", "weird", 1, "x", T0 + 50))[1] == "failed" and bg.read(wd)["tasks"][1]["status"] == "failed")
check("output is capped at 20000 characters (the end is kept)", (bg.claim(wd, "b3", "w" + "22" * 8, T0), bg.finish(wd, "b3", "ok", 1, "a" * 30000 + "END", T0 + 60))[1] == "done"
      and len(bg.result_text(wd, "b3")) < 20200 and bg.result_text(wd, "b3").rstrip().endswith("END"))

# ---- cancel
wd = person()
for p in ("a", "b", "c"):
    bg.add(wd, p, T0)
bg.claim(wd, "b2", "w" + "33" * 8, T0)
bg.submitted(wd, "b2")
check("cancel a queued task", bg.cancel(wd, "b1", T0 + 1) == "cancelled" and bg.read(wd)["tasks"][0]["state"] == "cancelled" and not bg.read(wd)["tasks"][0]["drop"])
check("cancel a sent task keeps `drop` for the bridge", bg.cancel(wd, "b2", T0 + 2) == "cancelled" and bg.view(wd)["drop"] == ["w" + "33" * 8])
check("the result of a cancelled task is not taken", bg.finish(wd, "b2", "ok", 1, "x", T0 + 3) == "skipped" and bg.result_text(wd, "b2") is None)
check("dropped clears `drop`", bg.dropped(wd, ["w" + "33" * 8]) == 1 and bg.view(wd)["drop"] == [])
check("cancel: unknown and already finished", bg.cancel(wd, "b77") == "unknown" and (bg.claim(wd, "b3", "w" + "44" * 8, T0), bg.finish(wd, "b3", "ok", 1, "x", T0), bg.cancel(wd, "b3"))[2] == "finished")
check("a cancelled task is never announced (only the finished b3 is)", [x["ids"] for x in bg.notices(wd, T0 + 10)] == [["b3"]])

# ---- notices: al_final (default), cada, lote, the hold
wd = person()
check("default mode is al_final", bg.mode(wd) == "al_final")
for p in ("one", "two", "three"):
    bg.add(wd, p, T0, lang="es")
for i, tid in enumerate(("b1", "b2", "b3")):
    bg.claim(wd, tid, "w" + f"{i}{i}" * 8, T0)
bg.finish(wd, "b1", "ok", 5, "res one", T0 + 10)
check("al_final: one finished, two still running: silence", bg.notices(wd, T0 + 11) == [])
bg.finish(wd, "b2", "timeout", 300, "", T0 + 20)
check("al_final: still one running: silence", bg.notices(wd, T0 + 21) == [])
bg.finish(wd, "b3", "ok", 5, "res three", T0 + 30)
n = bg.notices(wd, T0 + 31)
check("al_final: all done -> ONE notice with the three ids, 2 ready and 1 with problems", len(n) == 1 and n[0]["ids"] == ["b1", "b2", "b3"]
      and ES["group_count"] in n[0]["text"] and "b1, b2, b3" in n[0]["text"] and n[0]["push"] is None, n)
check("the notice does not leak the results", "res one" not in n[0]["text"] and "one" not in n[0]["text"].replace("b1, b2, b3", ""), n[0]["text"])
check("asking twice before marking gives the same notice (marking is separate)", bg.notices(wd, T0 + 32) == n)
bg.notified(wd, n[0]["ids"])
check("after notified: nothing more", bg.notices(wd, T0 + 40) == [])

wd = person()                                       # a single task: the notice carries the start of the result
bg.add(wd, "find the cheapest flight", T0, lang="es")
bg.claim(wd, "b1", "w" + "55" * 8, T0)
bg.finish(wd, "b1", "ok", 8, "Airline A $120, Airline B $98", T0 + 9)
n = bg.notices(wd, T0 + 10)
check("single task: id, title, start of the result and how to see it", len(n) == 1 and "b1" in n[0]["text"] and ES["title_quoted"] in n[0]["text"]
      and "Airline B $98" in n[0]["text"] and ES["show_b1"] in n[0]["text"] and "status:" not in n[0]["text"], n)
bg.add(wd, "another", T0 + 20, lang="en")
bg.claim(wd, "b2", "w" + "66" * 8, T0)
bg.finish(wd, "b2", "failed", 2, "boom", T0 + 22)
n = bg.notices(wd, T0 + 23)
check("b1 done and b2 failed, both unnotified: one group of two", len(n) == 1 and n[0]["ids"] == ["b1", "b2"], n)
bg.notified(wd, ["b1"])
n = bg.notices(wd, T0 + 24)
check("single failed task text (English), no output leaked", len(n) == 1 and n[0]["text"].startswith("⚠️ I could not finish task b2") and "boom" not in n[0]["text"], n)
long_res = "x" * 900
wd = person()
bg.add(wd, "long", T0)
bg.claim(wd, "b1", "w" + "77" * 8, T0)
bg.finish(wd, "b1", "ok", 1, long_res, T0 + 1)
t = bg.notices(wd, T0 + 2)[0]["text"]
check("a long result is cut in the notice (400 characters and …)", "x" * 400 + "…" in t and "x" * 401 not in t, t)

# cada
wd = person()
json.dump({"tareas": "cada"}, open(os.path.join(wd, ".avisos.json"), "w"))
for p in ("one", "two"):
    bg.add(wd, p, T0)
bg.claim(wd, "b1", "w" + "88" * 8, T0)
bg.claim(wd, "b2", "w" + "99" * 8, T0)
bg.finish(wd, "b1", "ok", 1, "r1", T0 + 1)
n = bg.notices(wd, T0 + 2)
check("cada: the first one is told at once, the second still runs", len(n) == 1 and n[0]["ids"] == ["b1"], n)
bg.notified(wd, ["b1"])
bg.finish(wd, "b2", "ok", 1, "r2", T0 + 3)
check("cada: then the second", [x["ids"] for x in bg.notices(wd, T0 + 4)] == [["b2"]])
json.dump({"tareas": "x"}, open(os.path.join(wd, ".avisos.json"), "w"))
json.dump({"tareas": "cada"}, open(os.path.join(wd, ".avisos-base.json"), "w"))
check("a bad person value falls to the operator's base; person > base", bg.mode(wd) == "cada")
json.dump({"tareas": "al_final"}, open(os.path.join(wd, ".avisos.json"), "w"))
check("the person's value wins over the base", bg.mode(wd) == "al_final")

# lote
wd = person()
for p, l in (("l1", "trip"), ("l2", "trip"), ("loose", None)):
    bg.add(wd, p, T0, lote=l, lang="es")
for i, tid in enumerate(("b1", "b2", "b3")):
    bg.claim(wd, tid, "w" + f"{i}a" * 8, T0)
bg.finish(wd, "b3", "ok", 1, "s", T0 + 1)
n = bg.notices(wd, T0 + 2)
check("a loose task finishing alone with a lote still running: the loose one is told (nothing without a lote waits)", len(n) == 1 and n[0]["ids"] == ["b3"] and n[0]["lote"] is None, n)
bg.notified(wd, ["b3"])
bg.finish(wd, "b1", "ok", 1, "x", T0 + 3)
check("lote half done: silence", bg.notices(wd, T0 + 4) == [])
bg.finish(wd, "b2", "failed", 1, "x", T0 + 5)
n = bg.notices(wd, T0 + 6)
check("lote whole: one notice naming the lote", len(n) == 1 and n[0]["lote"] == "trip" and n[0]["ids"] == ["b1", "b2"] and ES["lote_done"] in n[0]["text"], n)

# the hold: new tasks keep arriving, the old finished one is told anyway after 6 h
wd = person()
bg.add(wd, "old one", T0)
bg.claim(wd, "b1", "w" + "bb" * 8, T0)
bg.finish(wd, "b1", "ok", 1, "r", T0 + 1)
bg.add(wd, "new one", T0 + 2)
check("al_final: a new task keeps the notice back", bg.notices(wd, T0 + 3) == [])
check("al_final: after 6 h it is told anyway, only what is done", [x["ids"] for x in bg.notices(wd, T0 + 1 + 6 * 3600)] == [["b1"]])

# push of the notice: any "siempre" wins; all "nunca" stays
wd = person()
bg.add(wd, "u", T0, push="siempre")
bg.add(wd, "v", T0, push="nunca")
for i, tid in enumerate(("b1", "b2")):
    bg.claim(wd, tid, "w" + f"{i}c" * 8, T0)
    bg.finish(wd, tid, "ok", 1, "r", T0 + 1)
check("push: a task that must always be told makes the group always", bg.notices(wd, T0 + 2)[0]["push"] == "siempre")
wd = person()
for p in ("u", "v"):
    bg.add(wd, p, T0, push="nunca")
for i, tid in enumerate(("b1", "b2")):
    bg.claim(wd, tid, "w" + f"{i}d" * 8, T0)
    bg.finish(wd, tid, "ok", 1, "r", T0 + 1)
check("push: all `never` stays never", bg.notices(wd, T0 + 2)[0]["push"] == "nunca")

# three languages
for lang, needle in (("ru", RU["done_head"]), ("en", "Done in the background"), ("es", ES["done_head"])):
    wd = person()
    bg.add(wd, "t", T0, lang=lang)
    bg.claim(wd, "b1", "w" + "ee" * 8, T0)
    bg.finish(wd, "b1", "ok", 1, "", T0 + 1)
    check(f"notice text in {lang}", needle in bg.notices(wd, T0 + 2)[0]["text"])

# ---- pruning: old finished tasks and their result files go, but one nobody was told about stays
wd = person()
bg.add(wd, "old", T0)
bg.claim(wd, "b1", "w" + "ff" * 8, T0)
bg.finish(wd, "b1", "ok", 1, "r", T0 + 1)
check("result exists", bg.result_text(wd, "b1") is not None)
bg.add(wd, "new", T0 + 15 * 86400)
check("a finished task nobody was told about stays after 14 days (its notice is still owed)", [t["id"] for t in bg.read(wd)["tasks"]] == ["b1", "b2"] and bg.result_text(wd, "b1") is not None)
bg.notified(wd, ["b1"])
bg.add(wd, "newer", T0 + 16 * 86400)
check("a finished task older than 14 days leaves the list and its result file goes", [t["id"] for t in bg.read(wd)["tasks"]] == ["b2", "b3"] and bg.result_text(wd, "b1") is None)
wd = person()
bg.add(wd, "untold", T0)
bg.claim(wd, "b1", "w" + "ab" * 8, T0)
bg.finish(wd, "b1", "ok", 1, "r", T0 + 1)
bg.add(wd, "later", T0 + 80 * 86400)
check("even an untold one goes after 4 times as long", all(t["id"] != "b1" for t in bg.read(wd)["tasks"]))

# ---- safety
wd = person()
bg.add(wd, "x", T0)
with open(os.path.join(wd, "background", "queue.json"), "w") as f:
    f.write("{not json")
try:
    bg.add(wd, "y", T0)
    ok = False
except OSError:
    ok = True
check("a queue that cannot be read is never replaced", ok and open(os.path.join(wd, "background", "queue.json")).read() == "{not json")

wd, other = person(), person()
os.symlink(other, os.path.join(wd, "background"))
try:
    bg.add(wd, "x", T0)
    ok = False
except OSError:
    ok = True
check("a `background` folder that is a link is refused (nothing written through it)", ok and os.listdir(other) == [])
wd = person()
bg.add(wd, "x", T0)
shutil_target = os.path.join(other, "stolen")
os.rename(os.path.join(wd, "background", "res"), os.path.join(wd, "background", "res.old"))
os.symlink(other, os.path.join(wd, "background", "res"))
try:
    bg.claim(wd, "b1", "w" + "12" * 8, T0)
    bg.finish(wd, "b1", "ok", 1, "x", T0)
    ok = False
except OSError:
    ok = True
check("a `res` folder that is a link is refused", ok and os.listdir(other) == [])
wd = person()
bg.add(wd, "x", T0)
os.symlink("/etc/passwd", os.path.join(wd, "background", "res", "b9.md")) if os.path.isdir(os.path.join(wd, "background", "res")) else None
check("result_text never follows a link", bg.result_text(wd, "b9") is None and bg.result_text(wd, "../../etc/passwd") is None and bg.result_text(wd, "b1;rm") is None)
raw = json.load(open(os.path.join(wd, "background", "queue.json")))
raw["tasks"] += [{"id": "../x", "state": "queued"}, {"id": "b5", "state": "weird"}, "str", {"id": "b6", "state": "queued", "prompt": 5}]
raw["tasks"][0]["timeout"] = "9999999"
raw["tasks"][0]["lote"] = "bad lote!"
json.dump(raw, open(os.path.join(wd, "background", "queue.json"), "w"))
q = bg.read(wd)
check("junk entries are dropped and odd fields are coerced", [t["id"] for t in q["tasks"]] == ["b1"] and q["tasks"][0]["timeout"] == bg.DEFAULT_TIMEOUT and q["tasks"][0]["lote"] is None, q)

# ---- review round
wd = person()
for i, l in enumerate(("trip", "trip")):
    bg.add(wd, f"step {i}", T0, lote="trip")
for i in (1, 2):
    bg.claim(wd, f"b{i}", "w" + f"{i}{i}" * 8, T0)
    bg.finish(wd, f"b{i}", "ok", 1, "r", T0 + 1)
first = bg.notices(wd, T0 + 2)
bg.notified(wd, ["b1", "b2"])
for i in (3, 4):
    bg.add(wd, f"another wave {i}", T0 + 3, lote="trip")
    bg.claim(wd, f"b{i}", "w" + f"{i}{i}" * 8, T0 + 3)
    bg.finish(wd, f"b{i}", "ok", 1, "r", T0 + 4)
second = bg.notices(wd, T0 + 5)
check("the same lote name used for a later wave is another group (its key differs: the queue must not take it for the first notice)",
      len(first) == 1 and len(second) == 1 and first[0]["key"] != second[0]["key"] and first[0]["key"].startswith("lote:trip:") and len(second[0]["key"]) <= 70, (first, second))
check("and the same group asked twice has the same key (a retried tick is idempotent)", bg.notices(wd, T0 + 6)[0]["key"] == second[0]["key"])
wd = person()
bg.add(wd, "a", T0, lang="es")
bg.add(wd, "b", T0, lang="es")
for i in (1, 2):
    bg.claim(wd, f"b{i}", "w" + f"{i}{i}" * 8, T0)
    bg.finish(wd, f"b{i}", "failed", 1, "x", T0 + 1)
txt = bg.notices(wd, T0 + 2)[0]["text"]
check("a group where nothing succeeded does not start with a check mark", txt.startswith("⚠️") and "✅" not in txt and ES["none_ready"] in txt, txt)
wd = person()
bg.add(wd, "yesterday", T0)
import time as _t
_real = _t.time
_t.time = lambda: T0 + 60
try:
    check("`list` shows today's count", bg.listing(wd)["today"] == 1)
    _t.time = lambda: T0 + 3 * 86400
    check("three days later `list` shows 0 today, not the old count", bg.listing(wd)["today"] == 0, bg.listing(wd))
finally:
    _t.time = _real
wd = person()
bg.add(wd, "x", T0)
bg.claim(wd, "b1", "w" + "ab" * 8, T0)
bg.finish(wd, "b1", "ok", 1, "contents", T0 + 1)
secret = os.path.join(person(), "secret.txt")
open(secret, "w").write("PRIVATE-KEY" * 30)
resp = os.path.join(wd, "background", "res", "b1.md")
os.unlink(resp)
os.symlink(secret, resp)
check("a result file swapped for a link to another file is never read (O_NOFOLLOW)", bg.result_text(wd, "b1") is None and "PRIVATE" not in str(bg.notices(wd, T0 + 3)), bg.notices(wd, T0 + 3))
os.unlink(resp)
os.mkfifo(resp)
check("and a named pipe in its place does not hang the reader", bg.result_text(wd, "b1") is None)
os.unlink(resp)
res_dir = os.path.join(wd, "background", "res")
os.rename(res_dir, res_dir + "-real")
os.symlink(os.path.dirname(secret), res_dir)
open(os.path.join(os.path.dirname(secret), "b1.md"), "w").write("LEAK")
check("a `res` folder swapped for a link: no result is read through it", bg.result_text(wd, "b1") is None)

# ---- heartbeat
wd = person()
check("no heartbeat: not alive", not bg.alive(wd, T0))
bg.beat(wd, T0)
check("heartbeat fresh = alive, 11 minutes later = not", bg.alive(wd, T0 + 60) and not bg.alive(wd, T0 + 11 * 60) and not bg.alive(wd, T0 - 5))

# ---- the one-JSON-line interface, as the bridge runs it in a one-shot container (source on stdin)
wd = person()
bg.add(wd, "via stdin", T0)


def op(*a):
    r = subprocess.run([sys.executable, "-I", "-", *a], input=open(f"{HERE}/background.py", "rb").read(), capture_output=True)
    return r.returncode, (json.loads(r.stdout.decode().strip().splitlines()[-1]) if r.stdout.strip() else None)


rc, out = op("view", wd)
check("run as `python3 - view WD` with the source on stdin", rc == 0 and out["tasks"][0]["id"] == "b1" and out["tasks"][0]["prompt"] == "via stdin", (rc, out))
# that one-shot container runs inside the person's folder: a module planted there is never loaded
planted = person()
open(os.path.join(planted, "aibridge_lang.py"), "w").write("open('loaded', 'w')\n")
run_ = subprocess.run([sys.executable, "-", "view", planted], input=open(f"{HERE}/background.py").read(), cwd=planted, capture_output=True, text=True)
check("run from stdin in the person's folder: an aibridge_lang.py planted there is not loaded",
      run_.returncode == 0 and not os.path.exists(os.path.join(planted, "loaded")), (run_.returncode, run_.stderr[-300:]))
rc, out = op("claim", wd, json.dumps({"id": "b1", "remote": "w" + "ab" * 8, "now": T0}))
check("claim through the interface", rc == 0 and out == {"ok": True}, (rc, out))
rc, out = op("finish", wd, json.dumps({"id": "b1", "status": "ok", "secs": 2, "output": "ready", "now": T0 + 5}))
check("finish through the interface", rc == 0 and out == {"state": "done"}, (rc, out))
rc, out = op("notices", wd, str(T0 + 6))
check("notices through the interface", rc == 0 and len(out["notices"]) == 1 and "b1" in out["notices"][0]["text"], (rc, out))
rc, out = op("notified", wd, json.dumps({"ids": ["b1"]}))
check("notified through the interface", rc == 0 and out == {"n": 1}, (rc, out))
rc, out = op("beat", wd, json.dumps({"now": T0}))
check("beat through the interface", rc == 0 and out == {"ok": True} and bg.alive(wd, T0 + 1))
check("an unknown operation exits 2 and prints nothing", op("frobnicate", wd) == (2, None))
check("a missing argument exits 2", op("view") == (2, None))

print("\n".join(fails) or "background_selftest: all ok")
sys.exit(1 if fails else 0)
