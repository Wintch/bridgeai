#!/usr/bin/env python3
"""Offline checks of notice hours and push per type (avisos.py) and of everything on the stack's side that uses it: the rules (type
defaults, a task's own push, the window with a wrap past midnight, always open, "24:00", the daily digest once a day), time zones and
DST (a start inside a skipped hour, the hour that happens twice), the person's settings (validated, person over operator base over
defaults), the queue (one at a time under the POSIX lock, the same source added once, a lease, a retry, a cap that never drops a held
item, it survives a restart: a new process reads what an old one wrote), the ONE grouped message and its marks, `gateway avisos`
(hours, push per type, digest time, reset), `gateway aviso hora|en --push --seguimiento` (fields, the note about the hours, push nunca
on a web-only stack), jobwatch holding a finished job outside the hours, the aibridge-jobs plugin putting what waits in front of the
next answer (once), and the jobs block listing held notices. Fake clock everywhere it decides; no network.
Run: python3 -I avisos_selftest.py
"""
import contextlib, datetime, importlib.machinery, importlib.util, io, json, os, re, subprocess, sys, tempfile, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
ES, RU, EN = (json.load(open(os.path.join(HERE, "locales", tag, "avisos_selftest.data.json"), encoding="utf-8")) for tag in ("es", "ru", "en"))
FROM = "desde"      # the stored keys of the notice settings
UNTIL = "hasta"
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {str(detail)[:1500]}"))
    if not cond:
        fails.append(name)


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


av = load("avisos_t", os.path.join(HERE, "avisos.py"))
BA, MAD = "America/Argentina/Buenos_Aires", "Europe/Madrid"


def ts(y, mo, d, h, mi, tz=BA, fold=0):
    return int(datetime.datetime(y, mo, d, h, mi, tzinfo=av.zone(tz), fold=fold).timestamp())


def local(t, tz):
    return datetime.datetime.fromtimestamp(t, av.zone(tz)).strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------------------------------------------------- the rules
eff = av.effective(None, None, BA)
night, noon = ts(2026, 12, 2, 3, 10), ts(2026, 12, 2, 12, 0)
d = {k: av.decide(k, None, eff, night) for k in av.KINDS}
check("defaults at night: reminder and problem go out; follow-up and finished job wait for 08:00; news wait for the digest",
      d["recordatorio"]["action"] == "send" and d["problema"]["action"] == "send"
      and d["seguimiento"] == {"action": "hold", "at": ts(2026, 12, 2, 8, 0), "push": "horario", "state": "esperando_horario"}
      and d["trabajo"]["state"] == "esperando_horario" and d["novedades"]["state"] == "resumen" and d["novedades"]["at"] == ts(2026, 12, 2, 8, 0), d)
d = {k: av.decide(k, None, eff, noon) for k in av.KINDS}
check("defaults at noon: everything but news goes out; news wait (no push) for the digest, which is now",
      all(d[k]["action"] == "send" for k in ("recordatorio", "seguimiento", "trabajo", "problema"))
      and d["novedades"]["action"] == "hold" and d["novedades"]["at"] == noon, d)
check("a task's push wins: siempre at night goes out, nunca at noon waits for the next message, horario at night waits",
      av.decide("seguimiento", "siempre", eff, night)["action"] == "send"
      and av.decide("recordatorio", "nunca", eff, noon) == {"action": "next", "at": None, "push": "nunca", "state": "proximo_mensaje"}
      and av.decide("recordatorio", "horario", eff, night)["state"] == "esperando_horario")
check("a task cannot carry 'resumen' or junk: the type's value is used",
      av.decide("recordatorio", "resumen", eff, night)["action"] == "send" and av.decide("seguimiento", "rm -rf", eff, noon)["action"] == "send")
check("an unknown kind is treated as a problem (goes out)", av.decide("???", None, eff, night)["action"] == "send")

w = av.effective({FROM: "22:00", UNTIL: "06:00"}, None, BA)
check("a window past midnight (22:00-06:00): in at 23:00 and 05:59, out at 06:00 and noon",
      [av.in_window(ts(2026, 12, 2, h, m), w) for h, m in ((23, 0), (5, 59), (6, 0), (12, 0))] == [True, True, False, False])
check("a window past midnight: the next start after noon is 22:00 the same day", av.next_start(noon, w) == ts(2026, 12, 2, 22, 0))
w = av.effective({FROM: "00:00", UNTIL: "00:00"}, None, BA)
check("start == end: always open, nothing is held", av.in_window(night, w) and av.decide("trabajo", None, w, night)["action"] == "send")
w = av.effective({FROM: "09:00", UNTIL: "24:00"}, None, BA)
check("an end at 24:00 means midnight: in at 23:59, out at 00:30", av.in_window(ts(2026, 12, 2, 23, 59), w) and not av.in_window(ts(2026, 12, 3, 0, 30), w)
      and w[UNTIL] == "00:00" and av.window_text(w) == "09:00-24:00")

# DST: Madrid jumps 02:00 -> 03:00 on 2026-03-29 and 03:00 -> 02:00 on 2026-10-25
w = av.effective({FROM: "02:30", UNTIL: "20:00"}, None, MAD)
t = av.next_start(ts(2026, 3, 29, 1, 0, MAD), w)
check("DST forward: a start inside the skipped hour is the first moment after the jump (03:30), and that moment is inside the window",
      local(t, MAD) == "2026-03-29 03:30" and av.in_window(t, w) and t - ts(2026, 3, 29, 1, 0, MAD) == 90 * 60, local(t, MAD))
w = av.effective(None, None, MAD)
t0 = ts(2026, 10, 24, 23, 0, MAD)
t = av.decide("seguimiento", None, w, t0)["at"]
check("DST back: held at 23:00 the night the hour repeats, it goes out at 08:00 wall clock (10 h later, not 9)",
      local(t, MAD) == "2026-10-25 08:00" and t - t0 == 10 * 3600, (local(t, MAD), (t - t0) / 3600))
w = av.effective({FROM: "01:00", UNTIL: "02:30"}, None, MAD)
check("DST back: both 02:15 (the first and the repeated) are inside a 01:00-02:30 window",
      av.in_window(ts(2026, 10, 25, 2, 15, MAD, fold=0), w) and av.in_window(ts(2026, 10, 25, 2, 15, MAD, fold=1), w))

# the daily digest
d1 = av.digest_at(ts(2026, 12, 2, 7, 30), eff, None)
d2 = av.digest_at(ts(2026, 12, 2, 9, 0), eff, None)
d3 = av.digest_at(ts(2026, 12, 2, 9, 0), eff, "2026-12-02")
d4 = av.digest_at(ts(2026, 12, 2, 23, 0), eff, None)
check("digest: before the window -> 08:00; in the window and none today -> now; already today -> tomorrow 08:00; after the window -> tomorrow",
      (d1, d2, d3, d4) == (ts(2026, 12, 2, 8, 0), ts(2026, 12, 2, 9, 0), ts(2026, 12, 3, 8, 0), ts(2026, 12, 3, 8, 0)), (d1, d2, d3, d4))
w = av.effective({"resumen": "12:00"}, None, BA)
check("digest at 12:00: at 09:00 it waits for 12:00, at 13:00 (none today) it is now",
      av.digest_at(ts(2026, 12, 2, 9, 0), w) == ts(2026, 12, 2, 12, 0) and av.digest_at(ts(2026, 12, 2, 13, 0), w) == ts(2026, 12, 2, 13, 0))

# ------------------------------------------------------------------------------------------------------------- the settings
c, errs = av.clean({FROM: "8", UNTIL: "21.30", "resumen": "25:00", "push": {"novedades": "nunca", "trabajo": "maybe", "x": "siempre"},
                    "tz": "Nowhere/City", "extra": 1})
check("clean: times normalized, bad values reported and left out, unknown keys ignored",
      c == {FROM: "08:00", UNTIL: "21:30", "push": {"novedades": "nunca"}} and len(errs) == 4, (c, errs))
e = av.effective({FROM: "09:00", "push": {"trabajo": "siempre"}}, {FROM: "07:00", UNTIL: "23:00", "push": {"trabajo": "nunca", "novedades": "horario"}, "tz": MAD}, BA)
check("effective: the person over the operator's base over the defaults",
      (e[FROM], e[UNTIL], e["push"]["trabajo"], e["push"]["novedades"], e["push"]["seguimiento"], e["tz"]) == ("09:00", "23:00", "siempre", "horario", "horario", MAD), e)
wd = tempfile.mkdtemp(prefix="avisos-wd-")
open(os.path.join(wd, av.SETTINGS), "w").write("{not json")
check("a broken settings file is ignored as a whole (defaults)", av.load(wd, None, BA)[FROM] == "08:00")
open(os.path.join(wd, av.SETTINGS), "w").write(json.dumps({FROM: "10:00", "pad": "x" * 5000}))
check("a settings file over 4 KB is ignored", av.load(wd, None, BA)[FROM] == "08:00")
os.unlink(os.path.join(wd, av.SETTINGS))
other = os.path.join(wd, "elsewhere.json")
json.dump({FROM: "10:00"}, open(other, "w"))
os.symlink(other, os.path.join(wd, av.SETTINGS))
check("a settings file that is a link is ignored", av.load(wd, None, BA)[FROM] == "08:00")
os.unlink(os.path.join(wd, av.SETTINGS))
av.save_person(wd, {FROM: "9:00", "push": {"novedades": "nunca"}}, now=123)
st = os.stat(os.path.join(wd, av.SETTINGS))
check("save_person: validated, 0600, read back", oct(st.st_mode & 0o777) == "0o600" and av.load(wd, None, BA)[FROM] == "09:00"
      and json.load(open(os.path.join(wd, av.SETTINGS)))["updated"] == 123)
try:
    av.save_person(wd, {FROM: "99"})
    check("save_person refuses a bad value", False)
except ValueError:
    check("save_person refuses a bad value", True)

# ------------------------------------------------------------------------------------------------------------- the queue
q = tempfile.mkdtemp(prefix="avisos-q-")
now = ts(2026, 12, 2, 3, 10)
i1 = av.put(q, av.make_item("seguimiento", "esperando_horario", "one", at=ts(2026, 12, 2, 8, 0), label="render", src="agenda:a1:1", tz=BA, now=now), now)
i1b = av.put(q, av.make_item("seguimiento", "esperando_horario", "one again", at=ts(2026, 12, 2, 8, 0), src="agenda:a1:1", now=now), now)
i2 = av.put(q, av.make_item("trabajo", "esperando_horario", "✅ Render finished", at=ts(2026, 12, 2, 8, 0), checked=now + 600, src="jw:1", tz=BA, now=now), now)
i3 = av.put(q, av.make_item("recordatorio", "proximo_mensaje", "look at the list", src="agenda:a4:1", now=now), now)
d = av.read_queue(q)
check("put: ids q1.., the same source added once (a retried run adds nothing)", (i1, i1b, i2, i3) == ("q1", "q1", "q2", "q3") and len(d["items"]) == 3, d)
check("put: 0600, the next-message item has no time", oct(os.stat(os.path.join(q, av.QUEUE)).st_mode & 0o777) == "0o600" and d["items"][2]["at"] is None)
check("next_at: the earliest held time (the next-message item never counts)", av.next_at(d, now) == ts(2026, 12, 2, 8, 0))
check("take before the time: nothing", av.take(q, ts(2026, 12, 2, 7, 59)) == [])
got = av.take(q, ts(2026, 12, 2, 8, 0))
check("take at the window start: both held items, leased", [x["id"] for x in got] == ["q1", "q2"] and all(x["lease"] for x in av.read_queue(q)["items"][:2]))
check("take again while leased: nothing (no second tick sends them)", av.take(q, ts(2026, 12, 2, 8, 1)) == [])
check("pop_next leaves leased items alone", [x["id"] for x in av.pop_next(q, ts(2026, 12, 2, 8, 1))] == ["q3"] and len(av.read_queue(q)["items"]) == 2)
r = av.finish(q, ["q1", "q2"], False, ts(2026, 12, 2, 8, 1), done=["abc"])
d = av.read_queue(q)
check("finish not ok: kept, lease cleared, tried again after RETRY_S, the chats already sent remembered",
      r["retry_at"] == ts(2026, 12, 2, 8, 1) + av.RETRY_S and all(x["lease"] is None and x["tries"] == 1 and x["done"] == ["abc"] for x in d["items"]), (r, d))
r = av.finish(q, ["q1", "q2"], True, ts(2026, 12, 2, 8, 6))
check("finish ok: they leave the queue", r["removed"] == 2 and av.read_queue(q)["items"] == [])
av.put(q, av.make_item("trabajo", "esperando_horario", "x", at=now, src="lease", now=now), now)
av.take(q, now)
check("an expired lease (a runner that died): taken again after LEASE_S", av.take(q, now + 60) == [] and len(av.take(q, now + av.LEASE_S + 1)) == 1)
av.mutate(q, lambda dd: (dd["items"].clear(), True))
av.put(q, av.make_item("novedades", "resumen", "news", at=now, src="n1", tz=MAD, now=now), now)
av.finish(q, [x["id"] for x in av.take(q, now)], True, ts(2026, 12, 2, 23, 30))
check("a digest sent at 23:30 in Buenos Aires is 03:30 the next day in Madrid: digest_last is the person's local date",
      av.read_queue(q)["digest_last"] == "2026-12-03", av.read_queue(q)["digest_last"])

# the cap: next-message items go first, a held one is never dropped
q2 = tempfile.mkdtemp(prefix="avisos-cap-")
av.put(q2, av.make_item("seguimiento", "esperando_horario", "HELD", at=now, src="held", now=now), now)
for k in range(av.QUEUE_MAX + 5):
    av.put(q2, av.make_item("novedades", "proximo_mensaje", f"n{k}", src=f"n{k}", now=now), now)
d = av.read_queue(q2)
check("the cap: at most QUEUE_MAX, the oldest next-message items go, the held one stays",
      len(d["items"]) == av.QUEUE_MAX and d["items"][0]["text"] == "HELD" and d["items"][1]["text"] == "n6", (len(d["items"]), d["items"][1]["text"]))

# the lock: a writer waits for another process holding .avisos-cola.lock
q3 = tempfile.mkdtemp(prefix="avisos-lock-")
holder = subprocess.Popen([sys.executable, "-c", "import fcntl,os,sys,time\nfd=os.open(sys.argv[1],os.O_CREAT|os.O_RDWR,0o600)\n"
                           "fcntl.lockf(fd,fcntl.LOCK_EX)\nprint('held',flush=True)\ntime.sleep(1.2)", os.path.join(q3, av.QLOCK)],
                          stdout=subprocess.PIPE, text=True)
holder.stdout.readline()
t1 = time.time()
av.put(q3, av.make_item("trabajo", "esperando_horario", "x", at=now, src="lk", now=now), now)
holder.wait()
check("the queue write waits for another process's POSIX lock", time.time() - t1 >= 0.9, time.time() - t1)

# a restart: what one process wrote, another (the CLI, as the one-shot container runs it) reads and takes
q4 = tempfile.mkdtemp(prefix="avisos-cli-")
item = av.make_item("seguimiento", "esperando_horario", "SURVIVES", at=ts(2026, 12, 2, 8, 0), label="render", src="agenda:a7:1", tz=BA, now=now)
r1 = subprocess.run([sys.executable, "-I", "-", "put", q4, json.dumps(item), str(now)], input=open(os.path.join(HERE, "avisos.py")).read(),
                    capture_output=True, text=True)
r2 = subprocess.run([sys.executable, "-I", "-", "peek", q4, str(now)], input=open(os.path.join(HERE, "avisos.py")).read(), capture_output=True, text=True)
r3 = subprocess.run([sys.executable, "-I", "-", "take", q4, str(ts(2026, 12, 2, 8, 0))], input=open(os.path.join(HERE, "avisos.py")).read(),
                    capture_output=True, text=True)
check("restart: one process puts (CLI on stdin, as in the container), another peeks and takes it at 08:00",
      json.loads(r1.stdout) == {"id": "q1"} and json.loads(r2.stdout)["next_at"] == ts(2026, 12, 2, 8, 0)
      and [x["text"] for x in json.loads(r3.stdout)["items"]] == ["SURVIVES"], (r1.stdout, r2.stdout, r3.stdout[:200]))
r4 = subprocess.run([sys.executable, "-I", "-", "settings", q4, json.dumps({FROM: "07:00", "tz": MAD})], input=open(os.path.join(HERE, "avisos.py")).read(),
                    capture_output=True, text=True)
check("settings op: the base given by the runner is applied", json.loads(r4.stdout)["settings"][FROM] == "07:00"
      and json.loads(r4.stdout)["settings"]["tz"] == MAD, r4.stdout)
# the one-shot container runs the source on stdin inside the person's folder: a module planted there is never loaded
q6 = tempfile.mkdtemp(prefix="avisos-cwd-")
open(os.path.join(q6, "aibridge_lang.py"), "w").write("open('loaded', 'w')\n")
r6 = subprocess.run([sys.executable, "-", "settings", q6], input=open(os.path.join(HERE, "avisos.py")).read(), cwd=q6, capture_output=True, text=True)
check("run from stdin in the person's folder: an aibridge_lang.py planted there is not loaded",
      r6.returncode == 0 and not os.path.exists(os.path.join(q6, "loaded")), (r6.returncode, r6.stderr[-300:]))
check("an unknown op exits 2 and prints nothing", subprocess.run([sys.executable, "-I", "-", "rm", q4], input=open(os.path.join(HERE, "avisos.py")).read(),
                                                               capture_output=True, text=True).returncode == 2)

# ------------------------------------------------------------------------------------------------------------- adversarial (review)
# a held item due while outside the hours (runner down all day, retries past the end, hours changed since) is not pushed at night
qa = tempfile.mkdtemp(prefix="avisos-adv-")
eff_ba = av.effective(None, None, BA)
av.put(qa, av.make_item("trabajo", "esperando_horario", "render ready", at=ts(2026, 12, 2, 8, 0), src="adv1", tz=BA, now=now), now)
got = av.take(qa, ts(2026, 12, 2, 23, 30), eff_ba)
d = av.read_queue(qa)
check("take outside the hours (runner back at 23:30): nothing pushed, the item moves to tomorrow's window start, still queued",
      got == [] and len(d["items"]) == 1 and d["items"][0]["at"] == ts(2026, 12, 3, 8, 0) and d["items"][0]["lease"] is None, (got, d))
got = av.take(qa, ts(2026, 12, 3, 8, 0), eff_ba)
check("... and it goes out at the next window start", [x["text"] for x in got] == ["render ready"], got)
av.finish(qa, [x["id"] for x in got], False, ts(2026, 12, 3, 21, 58))
check("a retry that falls past the end of the hours waits for the next start", av.take(qa, ts(2026, 12, 3, 22, 3), eff_ba) == []
      and av.read_queue(qa)["items"][0]["at"] == ts(2026, 12, 4, 8, 0))
later = av.effective({FROM: "10:00"}, None, BA)
check("hours moved later after the item was held: not sent at the old start", av.take(qa, ts(2026, 12, 4, 8, 0), later) == []
      and av.read_queue(qa)["items"][0]["at"] == ts(2026, 12, 4, 10, 0))
r5 = subprocess.run([sys.executable, "-I", "-", "take", qa, str(ts(2026, 12, 4, 10, 0)), json.dumps({FROM: "11:00", "tz": BA})],
                    input=open(os.path.join(HERE, "avisos.py")).read(), capture_output=True, text=True)
check("take op with the runner's base applies the hours too (base 11:00: nothing at 10:00)", json.loads(r5.stdout)["items"] == [], r5.stdout)

qz = tempfile.mkdtemp(prefix="avisos-tz-")
av.put(qz, av.make_item("seguimiento", "esperando_horario", "MADRID", at=ts(2026, 12, 2, 8, 0, MAD), src="z1", tz=MAD, now=now), now)
late_mad = ts(2026, 12, 2, 23, 30, MAD)                                  # 19:30 in Buenos Aires: inside the built-in zone's hours
r6 = subprocess.run([sys.executable, "-I", "-", "take", qz, str(late_mad), json.dumps({})], input=open(os.path.join(HERE, "avisos.py")).read(),
                    capture_output=True, text=True)
check("take op with no zone from the operator: the items' own zone decides (23:30 in Madrid is outside the hours, not 19:30 BA)",
      json.loads(r6.stdout)["items"] == [] and av.read_queue(qz)["items"][0]["at"] == ts(2026, 12, 3, 8, 0, MAD), r6.stdout)

# a problem notice is never held by a task's own quieter push
check("a task's 'horario'/'nunca' does not hold its failure; the person's own setting for problems still does",
      av.decide("problema", "horario", eff_ba, night)["action"] == "send" and av.decide("problema", "nunca", eff_ba, night)["action"] == "send"
      and av.decide("problema", None, av.effective({"push": {"problema": "horario"}}, None, BA), night)["action"] == "hold")

# a digest time outside the hours (an operator base, or hours changed later) never pushes at night
wb = av.effective({FROM: "09:00", UNTIL: "21:00"}, {"resumen": "23:00"}, BA)
check("a digest time outside the hours falls back to the window start", av.digest_at(ts(2026, 12, 2, 22, 0), wb) == ts(2026, 12, 3, 9, 0),
      local(av.digest_at(ts(2026, 12, 2, 22, 0), wb), BA))

# a queue file that cannot be read is never replaced by an empty one
qb = tempfile.mkdtemp(prefix="avisos-bad-")
av.put(qb, av.make_item("seguimiento", "esperando_horario", "NOT LOST", at=ts(2026, 12, 2, 8, 0), src="b1", now=now), now)
raw = open(os.path.join(qb, av.QUEUE), encoding="utf-8").read()
open(os.path.join(qb, av.QUEUE), "w", encoding="utf-8").write(raw[:-5])          # a damaged file
try:
    av.put(qb, av.make_item("trabajo", "esperando_horario", "otro", at=now, src="b2", now=now), now)
    refused = False
except OSError:
    refused = True
check("a damaged queue: put refuses (the caller pushes at once) and the file is left as it was for the operator",
      refused and open(os.path.join(qb, av.QUEUE), encoding="utf-8").read() == raw[:-5])
check("a damaged queue: pop_next and peek report nothing and raise nothing; the CLI peek flags it",
      av.pop_next(qb, now) == [] and json.loads(subprocess.run([sys.executable, "-I", "-", "peek", qb, str(now)],
                                                               input=open(os.path.join(HERE, "avisos.py")).read(), capture_output=True,
                                                               text=True).stdout)["unreadable"] is True)
qc = tempfile.mkdtemp(prefix="avisos-link-")
os.symlink(os.path.join(qa, av.QUEUE), os.path.join(qc, av.QUEUE))
try:
    av.put(qc, av.make_item("trabajo", "esperando_horario", "x", at=now, src="c1", now=now), now)
    linked = False
except OSError:
    linked = True
check("a queue that is a link: never followed nor replaced", linked and os.path.islink(os.path.join(qc, av.QUEUE)))
qd = tempfile.mkdtemp(prefix="avisos-lklink-")
target = os.path.join(qd, "not-a-lock")
os.symlink(target, os.path.join(qd, av.QLOCK))
try:
    av.put(qd, av.make_item("trabajo", "esperando_horario", "x", at=now, src="d1", now=now), now)
except OSError:
    pass
check("a lock file that is a link: not followed (nothing created at its target)", not os.path.exists(target))

# the stack's side can write the queue and .prefs.json: odd values never crash the runner, the plugin or the CLI
qf = tempfile.mkdtemp(prefix="avisos-fuzz-")
json.dump({"v": 1, "next": "x", "digest_last": [1], "items": [
    {"id": "q1", "kind": "trabajo", "state": "esperando_horario", "text": "T", "at": 1, "checked": "03:10", "label": 5, "lang": [1],
     "tz": "../x", "lease": 10 ** 30, "tries": "a", "done": "zz", "push": {}},
    {"id": "q2", "kind": ["x"], "state": "resumen", "text": "U"}, "junk", None,
    {"id": "q4", "kind": "novedades", "state": "resumen", "text": "W", "at": 2, "checked": 10 ** 40, "done": [[1], {"a": 1}, "ok"]}]},
          open(os.path.join(qf, av.QUEUE), "w"))
json.dump({"lang": ["es"]}, open(os.path.join(qf, ".prefs.json"), "w"))
try:
    tk = av.take(qf, now)
    txt = av.render(tk, av.lang_of(qf), now, None) + av.render(tk, "ru", now, None, mode="next")
    av.finish(qf, [x["id"] for x in tk], False, now, done=["a"])
    fz = (len(tk), [x["text"] for x in av.pop_next(qf, now + 3600)], av.run_op("peek", qf, [str(now)])["count"])
except Exception as exc:
    fz = repr(exc)
check("odd field values in the queue and .prefs.json: coerced, the valid items still go out, nothing raises", fz == (2, ["T", "W"], 0), fz)

# the cap: news go before a reminder or a problem that waits for the next message
q5 = tempfile.mkdtemp(prefix="avisos-cap2-")
av.put(q5, av.make_item("problema", "proximo_mensaje", "PROBLEM", src="p", now=now), now)
av.put(q5, av.make_item("recordatorio", "proximo_mensaje", "REMINDER", src="r", now=now), now)
for k in range(av.QUEUE_MAX + 3):
    av.put(q5, av.make_item("novedades", "proximo_mensaje", f"n{k}", src=f"n{k}", now=now), now)
d = av.read_queue(q5)
check("the cap drops the oldest news first: a problem and a reminder waiting for the next message stay",
      len(d["items"]) == av.QUEUE_MAX and [x["text"] for x in d["items"][:2]] == ["PROBLEM", "REMINDER"], [x["text"] for x in d["items"][:3]])

# ------------------------------------------------------------------------------------------------------------- the text
at8 = ts(2026, 12, 2, 8, 0)
one = av.render([{"id": "q1", "kind": "seguimiento", "text": "did the render finish?", "label": "render", "hm": "", "checked": ts(2026, 12, 2, 3, 10)}], "es", at8, BA)
check("one held item: '🕖 Scheduled · <label> · checked 03:10 · sent 08:00' (in Spanish here) then the text",
      one == ES["one_marks"] + "\n\ndid the render finish?", one)
items = [{"id": "q1", "kind": "seguimiento", "text": "one", "label": "render", "checked": ts(2026, 12, 2, 3, 10)},
         {"id": "q2", "kind": "trabajo", "text": "✅ Video ready", "label": "", "checked": ts(2026, 12, 1, 23, 50)},
         {"id": "q3", "kind": "novedades", "text": "the magazine of the day", "label": "magazine", "hm": "07:30", "checked": ts(2026, 12, 2, 7, 31)}]
grp = av.render(items, "es", at8, BA)
check("several: ONE message, the count and the send time once on top, oldest first, each with its mark (a day before: dd/mm)",
      grp.startswith(ES["group_top"] + "\n\n• ✅ Video ready " + ES["group_day_before"]) and ES["group_checked"] + "\none" in grp
      and ES["group_ready"] + "\nthe magazine of the day" in grp, grp)
check("ru and en marks", RU["marks"] in av.render(items[:1], "ru", at8, BA)
      and "checked 03:10 · sent 08:00" in av.render(items[:1], "en", at8, BA))
nxt = av.render(items[:2], "es", at8, BA, mode="next")
check("next-message mode: no send time, its own top line", nxt.startswith(ES["next_top"]) and ES["sent"] not in nxt, nxt)

# ------------------------------------------------------------------------------------------------------------- gateway
tmp = tempfile.mkdtemp(prefix="avisos-gw-")
W, HH = f"{tmp}/workdir", f"{tmp}/hermes"
os.makedirs(W)
os.makedirs(f"{HH}/cron")
os.environ.update(GATEWAYS_CONFIG=f"{tmp}/gw.json", AIBRIDGE_PREFS=f"{W}/.prefs.json", GATEWAY_LOG=f"{tmp}/log", GATEWAY_WORKDIR=W,
                  HERMES_TZ=BA, AGENDA_FILE=f"{W}/.agenda.json", AIBRIDGE_JOBS_DIR=f"{W}/jobs", HERMES_HOME=HH,
                  TRABAJOS_DIR=f"{W}/.trabajos", TRABAJOS_MODULE=f"{HERE}/trabajos.py", AVISOS_MODULE=f"{HERE}/avisos.py")
os.environ.pop("TELEGRAM_BOT_TOKEN", None)
json.dump({}, open(f"{tmp}/gw.json", "w"))
json.dump({"lang": "es"}, open(f"{W}/.prefs.json", "w"))
gw = load("gw_avisos_t", os.path.join(HERE, "gateway.py"))


def run(fn, *argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = fn(list(argv))
    return rc, out.getvalue().strip()


rc, out = run(gw.cmd_avisos)
check("gateway avisos: the defaults in the person's language (08:00-22:00, each type)",
      rc == 0 and "08:00-22:00" in out and ES["gw_reminders"] in out and ES["gw_news"] in out, out)
rc, out = run(gw.cmd_avisos, "horario", "de", "9", "a", "21:30")
saved = json.load(open(f"{W}/.avisos.json"))
check("gateway avisos horario 'de 9 a 21:30': saved validated, no zone of its own (the operator's zone for this person keeps winning)",
      rc == 0 and saved[FROM] == "09:00" and saved[UNTIL] == "21:30"
      and "tz" not in saved and av.load(W, {"tz": MAD}, BA)["tz"] == MAD and oct(os.stat(f"{W}/.avisos.json").st_mode & 0o777) == "0o600", (rc, out, saved))
rc, out = run(gw.cmd_avisos, "push", "trabajos", "siempre")
rc2, out2 = run(gw.cmd_avisos, "push", "novedades", "no")
saved = json.load(open(f"{W}/.avisos.json"))
check("gateway avisos push: words in the person's terms (trabajos -> trabajo, no -> nunca), the hours kept",
      rc == rc2 == 0 and saved["push"] == {"trabajo": "siempre", "novedades": "nunca"} and saved[FROM] == "09:00", saved)
rc, out = run(gw.cmd_avisos, "resumen", "23:00")
check("gateway avisos resumen outside the hours: refused, nothing changed", rc == 2 and ES["gw_inside"] in out
      and "resumen" not in json.load(open(f"{W}/.avisos.json")), out)
rc, out = run(gw.cmd_avisos, "push", "trabajo", "a veces")
rc2, out2 = run(gw.cmd_avisos, "push", "cosas", "siempre")
rc3, out3 = run(gw.cmd_avisos, "desde", "25:00")
check("gateway avisos: a bad value, an unknown type, a bad time are refused (exit 2)", (rc, rc2, rc3) == (2, 2, 2)
      and ES["gw_bad_value"] in out and ES["gw_unknown_kind"] in out2 and ES["gw_bad_time"] in out3, (out, out2, out3))
# the English names (canonical) give the same stored values: the stored kinds and push values stay Spanish (avisos.py KINDS/PUSH)
rc, out = run(gw.cmd_avisos, "push", "job", "always")
rc2, out2 = run(gw.cmd_avisos, "push", "follow-up", "hours")
rc3, out3 = run(gw.cmd_avisos, "push", "news", "digest")
rc4, out4 = run(gw.cmd_avisos, "push", "reminder", "never")
rc5, out5 = run(gw.cmd_avisos, "push", "problem", "always")
saved = json.load(open(f"{W}/.avisos.json"))
check("gateway notices push with the English kinds and values: stored under the older names (job -> trabajo, follow-up -> seguimiento ...)",
      (rc, rc2, rc3, rc4, rc5) == (0, 0, 0, 0, 0) and saved["push"] == {"trabajo": "siempre", "seguimiento": "horario", "novedades": "resumen",
                                                                          "recordatorio": "nunca", "problema": "siempre"}, saved)
rc, out = run(gw.cmd_avisos, "hours", "8-21")
rc2, out2 = run(gw.cmd_avisos, "show")
check("gateway notices hours / show (English sub-verbs)", rc == rc2 == 0 and json.load(open(f"{W}/.avisos.json"))[FROM] == "08:00"
      and "21:00" in out2, (out, out2))
rc, out = run(gw.cmd_avisos, "push", "cosas", "always")
rc2, out2 = run(gw.cmd_avisos, "push", "job", "a veces")
check("the refusals list the English kinds and values, not the stored Spanish ones",
      "reminder, follow-up, job, news, problem" in out and "always, hours, digest, never" in out2 and "recordatorio" not in out and "siempre" not in out2, (out, out2))
check("help shows `gateway notices` with the English kinds and values, never the older words",
      "gateway notices [show] | hours HH:MM-HH:MM" in gw.__doc__ and "push TYPE always|hours|digest|never" in gw.__doc__
      and "(reminder, follow-up, job, news,\n" in gw.__doc__ and "gateway avisos" not in gw.__doc__)
rc, out = run(gw.cmd_avisos, "horario", "24h")
check("gateway avisos horario 24h: always open", rc == 0 and json.load(open(f"{W}/.avisos.json"))[FROM] == json.load(open(f"{W}/.avisos.json"))[UNTIL])
rc, out = run(gw.cmd_avisos, "reset")
check("gateway avisos reset: the person's file is gone, the defaults are shown", rc == 0 and not os.path.exists(f"{W}/.avisos.json") and "08:00-22:00" in out)
log = [json.loads(x) for x in open(f"{tmp}/log")]
check("gateway log: metadata only (sub, rc), never a time or a value", all(set(x) <= {"ts", "cmd", "sub", "rc", "ok", "stack", "dur", "lang", "pid", "secs"}
                                                                          for x in log if x.get("cmd") == "avisos") and "21:30" not in open(f"{tmp}/log").read(),
      [x for x in log if x.get("cmd") == "avisos"][:3])

# gateway aviso hora|en with --seguimiento / --push
open(f"{W}/.agenda-runner", "w").write(str(int(time.time())))
open(f"{HH}/.env", "w").write("TELEGRAM_BOT_TOKEN=123:abc\n")
hour = datetime.datetime.now(av.zone(BA)).hour
json.dump({FROM: f"{(hour + 3) % 24:02d}:00", UNTIL: f"{(hour + 4) % 24:02d}:00"}, open(f"{W}/.avisos.json", "w"))   # the next hour is outside
rc, out = run(gw.cmd_aviso, "en", "1h", "--seguimiento", "check", "if", "it", "finished")
e = json.load(open(f"{W}/.agenda.json"))["entries"][-1]
check("aviso en --seguimiento: stored as a follow-up, the text without the flag, the note says when it really arrives",
      rc == 0 and e["tipo_aviso"] == "seguimiento" and e["params"]["text"] == "check if it finished" and ES["gw_outside"] in out
      and f"{(hour + 3) % 24:02d}:00" in out, (rc, out, e))
rc, out = run(gw.cmd_aviso, "en", "1h", "--push", "siempre", "--seguimiento", "check", "again")
e = json.load(open(f"{W}/.agenda.json"))["entries"][-1]
check("aviso --push siempre: stored, no note (it goes out at its time)", rc == 0 and e["push"] == "siempre" and ES["gw_outside_start"] not in out, (out, e))
rc, out = run(gw.cmd_aviso, "en", "1h", "drink", "water")
check("aviso without flags: a reminder the person asked (push siempre by default): no note", rc == 0 and ES["gw_outside_start"] not in out
      and json.load(open(f"{W}/.agenda.json"))["entries"][-1]["tipo_aviso"] == "recordatorio", out)
rc, out = run(gw.cmd_aviso, "en", "1h", "--push", "quizas", "x")
check("aviso --push with a bad value: refused, nothing saved", rc == 2 and ES["gw_bad_push"] in out)
os.unlink(f"{HH}/.env")
rc, out = run(gw.cmd_aviso, "en", "30m", "--push", "nunca", "look", "at", "the", "list")
rc2, out2 = run(gw.cmd_aviso, "en", "30m", "look", "again")
check("a web-only stack: --push nunca is accepted (shown with the next message), without it refused as before",
      rc == 0 and ES["gw_next_message"] in out and rc2 == 3, (out, out2))
rc, out = run(gw.cmd_agenda, "add", "recordatorio", "0 9 * * *", "--param", "text=water", "--push", "horario")
open(f"{HH}/.env", "w").write("TELEGRAM_BOT_TOKEN=123:abc\n")
rc, out = run(gw.cmd_agenda, "add", "recordatorio", "0 9 * * *", "--param", "text=water", "--push", "horario")
check("agenda add recordatorio --push horario: stored on the entry", rc == 0 and json.load(open(f"{W}/.agenda.json"))["entries"][-1].get("push") == "horario", out)

# aviso lista shows a held notice; borrar qN drops it
av.put(W, av.make_item("seguimiento", "esperando_horario", "HELDLIST render", at=ts(2026, 12, 2, 8, 0), label="render", src="gl", now=now), now)
rc, out = run(gw.cmd_aviso, "lista")
check("aviso lista: a held notice is listed with when it goes out", ES["gw_waits"] in out and "render" in out, out)
qid = av.read_queue(W)["items"][0]["id"]
rc, out = run(gw.cmd_aviso, "borrar", qid)
check("aviso borrar qN: the held notice is dropped", rc == 0 and av.read_queue(W)["items"] == [], out)

# ------------------------------------------------------------------------------------------------------------- jobwatch
os.environ.update(JOBWATCH_DIR=f"{W}/jobs", JOBWATCH_WORKDIR=W)
jw = load("jw_avisos_t", os.path.join(HERE, "jobwatch.py"))
out = io.StringIO()
with contextlib.redirect_stdout(out):
    jw.report("✅ Render finished (took 12 min).", "trabajo", {"aviso": "v1", "started": 1, "lang": "es"})
    jw.report("❌ Render failed (after 3 min).", "problema", {"aviso": "v2", "started": 1})
    jw.report("✅ Another one finished.", "trabajo", {"aviso": "v3", "started": 1, "push": "siempre"})
held = [x["text"] for x in av.read_queue(W)["items"]]
check("jobwatch outside the hours: a finished job is held for the window start; a failure and push siempre are printed now",
      held == ["✅ Render finished (took 12 min)."] and "failed" in out.getvalue() and "Another one finished" in out.getvalue()
      and "Render finished" not in out.getvalue(), (held, out.getvalue()))
os.unlink(f"{W}/.agenda-runner")
jw._AVISOS.clear()
out = io.StringIO()
with contextlib.redirect_stdout(out):
    jw.report("✅ No runner.", "trabajo", {"aviso": "v4", "started": 1})
    jw.report("✅ I will look.", "trabajo", {"aviso": "v5", "started": 1, "push": "nunca"})
held = [x["text"] for x in av.read_queue(W)["items"]]
check("jobwatch with no always-on runner: printed now (nobody would send it later); push nunca still waits for the next message",
      "No runner" in out.getvalue() and "✅ I will look." in held and "I will look" not in out.getvalue(), (held, out.getvalue()))
out = io.StringIO()
with contextlib.redirect_stdout(out):
    jw.report("📍 no kind")
check("jobwatch without a kind (the desktop notices): printed as before", "no kind" in out.getvalue())

# ------------------------------------------------------------------------------------------------------------- the plugin
os.environ["AVISOS_WORKDIR"] = W
pl = load("jobs_plugin_avisos_t", os.path.join(HERE, "hermes_plugins", "aibridge-jobs", "__init__.py"))
n_before = len(av.read_queue(W)["items"])
check("plugin: cron and subagents never take the queue", pl._held_notice("hello", "cron") == "" and pl._held_notice("hello", "subagent") == ""
      and len(av.read_queue(W)["items"]) == n_before)
res = pl.transform_llm_output(response_text="Hello, here is the answer.", session_id="s1", platform="telegram", turn_id="t1")
check("plugin: what waits goes in front of the next answer, once, and leaves the queue",
      isinstance(res, str) and res.startswith(ES["next_top"]) and "Render finished" in res and "I will look" in res
      and res.rstrip().endswith("Hello, here is the answer.") and av.read_queue(W)["items"] == [], res)
res2 = pl.transform_llm_output(response_text="Second answer.", session_id="s1", platform="telegram", turn_id="t2")
check("plugin: the next turn has nothing more", res2 is None or ES["kept"] not in res2, res2)

# ------------------------------------------------------------------------------------------------------------- the jobs block
os.environ["AVISOS_QUEUE_FILE"] = f"{W}/.avisos-cola.json"
av.put(W, av.make_item("trabajo", "esperando_horario", "JOBHELD video", at=ts(2026, 12, 2, 8, 0), src="jb", now=now), now)
tr = load("trabajos_avisos_t", os.path.join(HERE, "trabajos.py"))
lst = [a for a in tr.avisos(now) if a.get("held")]
check("the jobs block lists a held notice (it will still write): kind and time", lst and lst[0]["kind"] == "held for the person's notice hours"
      and lst[0]["until"] == ts(2026, 12, 2, 8, 0), lst)

# ------------------------------------------------------------------------------------------------------------- wiring
df = open(os.path.join(HERE, "Dockerfile.hermes-agent")).read()
inst = open(os.path.join(HERE, "workers", "install.sh")).read()
check("the image installs avisos.py where gateway, jobwatch and the plugin look; install.sh puts it beside worker.py",
      "COPY avisos.py /usr/local/lib/aibridge/avisos.py" in df and '"$SRC/../avisos.py" "$DEST/avisos.py"' in inst)
skill = open(os.path.join(HERE, "SKILL_job_notify.md")).read()
check("the skill the bot reads explains --follow-up, --push and gateway notices, with the English names only",
      "--follow-up" in skill and "--push always" in skill and "gateway notices" in skill and "gateway notice at" in skill
      and not re.search(r"gateway avisos?\b|--seguimiento|--push (siempre|horario|nunca)", skill))

print("\n" + (f"{len(fails)} FAILED: " + "; ".join(fails) if fails else "avisos_selftest: all ok"))
sys.exit(1 if fails else 0)
