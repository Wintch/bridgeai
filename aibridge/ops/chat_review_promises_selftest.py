#!/usr/bin/env python3
"""Offline checks that ops/chat_review.py counts promises to write later (the phrases of each language) in the bot's
messages, split by whether the same turn created something that keeps them (gateway notify, agenda add, desktop open, /workdir/jobs,
notify_on_complete, delegate_task), and prints counts and the fixed phrase names only, never the text.
Run: python3 -I ops/chat_review_promises_selftest.py"""
import importlib.util, json, os, sqlite3, subprocess, sys, tempfile, time
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("cr", os.path.join(HERE, "chat_review.py"))
cr = importlib.util.module_from_spec(spec); spec.loader.exec_module(cr)
fails = []


def check(name, got, want=True):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"   got {got!r}, want {want!r}"))
    if not ok: fails.append(name)


P = cr.promises_in
EN, ES, RU = (cr.L.data("ops.chat_review_promises_selftest", code) for code in ("en", "es", "ru"))   # what was said, per language
tell, when, write, send = ([name] for name in ES["names"])
check("es: three ways of saying it will let you know are one phrase", [P(t) for t in ES["will_tell"]], [tell] * 3)
check("es: 'I will tell when' without the pronoun is its own phrase; with it, not counted twice", [P(t) for t in ES["tell_when"]], [when, tell])
check("es: writing or sending counts only with a word of later", [P(t) for t in ES["later"]], [write, send, [], []])
check("ru: the three phrases", [P(t) for t in RU["will_tell"]], [[n] for n in RU["names"]])
let_know, ping = ([name] for name in EN["names"])
check("en: I'll let you know, I will ping you", [P(t) for t in EN["will_tell"]], [let_know, ping, ping])
check("plain answers are no promise", [P(t) for t in ES["plain"] + ["Here is the list"]], [[], [], []])

for said in ES["offers"] + RU["offers"] + EN["offers"]:
    check(f"an offer or a denial is no promise: {said}", P(said), [])
check("a question apart from the promise, or a tag on it, leaves the promise", [P(t) for t in ES["question_apart"]], [tell] * 3)
with_when = [ES["with_when"][0], ES["with_when"][1], RU["with_when"][0], EN["with_when"][0]]
check("'tell you' phrases with a when", [P(t) for t in with_when],
      [[name] for name in (ES["when_names"][0], ES["when_names"][0], RU["when_names"][0], EN["when_names"][0])])
plain_talk = ES["plain_talk"] + RU["plain_talk"] + EN["plain_talk"]
check("without a when, or when the person has to write first, it is plain talk", [P(t) for t in plain_talk], [[]] * 6)


def call(name, **args):
    return json.dumps([{"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}])


B = cr.backs
check("backed: the older command name with a kind", [B(call("terminal", command=c)) for c in ES["backed"]], [True, True, True])
check("not backed: its list and delete", [B(call("terminal", command=c)) for c in ES["not_backed"]], [False, False])
check("backed: gateway notify, the English name", [B(call("terminal", command=c)) for c in EN["backed"]], [True, True, True])
check("backed: opening a desktop place (its own warnings come from jobwatch), in either language",
      [B(call("terminal", command=c)) for c in EN["desktop_backed"] + ES["desktop_backed"]], [True] * 4)
check("not backed: the status, closing or keeping of a desktop place", [B(call("terminal", command=c)) for c in EN["desktop_not_backed"] + ES["desktop_not_backed"]], [False] * 6)
check("backed: agenda add, a job file, notify_on_complete, delegate_task",
      [B(call("terminal", command=ES["agenda"])), B(call("write_file", path="/workdir/jobs/render-1.json")),
       B(call("terminal", command="ffmpeg -i a b", background=True, notify_on_complete=True)), B(call("delegate_task", goal="x"))], [True] * 4)
check("not backed: a background command without the notice, other tools", [B(call("terminal", command="ffmpeg -i a b", background=True)), B(call("web_search", q="x"))],
      [False, False])

# End to end: turns split at the person's messages; a promise with a notice created in its turn is backed, one in the next turn is not.
tmp = tempfile.mkdtemp()
db, w = f"{tmp}/state.db", f"{tmp}/w"
os.makedirs(w)
c = sqlite3.connect(db)
c.execute("create table messages (id integer primary key, session_id text, role text, content text, tool_calls text, timestamp real, active integer default 1)")
now = time.time()
rows = [("user", ES["ask"], None),
        ("assistant", "", call("terminal", command=ES["ask_command"])),
        ("tool", json.dumps({"output": ES["ask_result"], "exit_code": 0}), None),
        ("assistant", ES["promise"], None),
        ("user", ES["ask2"], None),
        ("assistant", ES["promise2"], None),
        ("user", ES["thanks"], None),
        ("assistant", RU["promise3"], None),
        ("assistant", "", call("terminal", command=ES["end_command"])),
        ("user", "ok", None),
        ("assistant", ES["welcome"], None)]
for i, (role, content, tc) in enumerate(rows):
    c.execute("insert into messages (session_id, role, content, tool_calls, timestamp) values ('s1',?,?,?,?)", (role, content, tc, now - 100 + i))
c.commit(); c.close()
r = subprocess.run([sys.executable, "-I", f"{HERE}/chat_review.py", "--db", db, "--workdir", w, "--hours", "1"], capture_output=True, text=True)
out = r.stdout + r.stderr
check("summary: 2 promises backed (the notice was created before or after the words, in the same turn)", "promises to write later: backed: 2" in out)
check("summary: 1 promise not backed (no notice created in its turn)", "promises to write later: NOT backed: 1" in out)
check("summary: the unbacked ones by phrase", f"promises NOT backed, by phrase: {write[0]} 1" in out)
check("structure mode shows no text", "SECRET" not in out)
check("the sample texts carry the marker the line above looks for", all("SECRET" in t for t in (ES["ask"], ES["ask_command"], ES["ask2"], RU["promise3"])))
r = subprocess.run([sys.executable, "-I", f"{HERE}/chat_review.py", "--db", db, "--workdir", w, "--hours", "1"], capture_output=True, text=True,
                   env=dict(os.environ, AIBRIDGE_LOCALES_DIR=f"{tmp}/no-packs"))
check("without language data the summary says the promises were not counted", (r.returncode, "were not counted" in r.stdout), (0, True))

# A job of an earlier turn that will notify backs a later promise about its end, until it has ended; nothing else does.
db2 = f"{tmp}/jobs.db"
c = sqlite3.connect(db2)
c.execute("create table messages (id integer primary key, session_id text, role text, content text, tool_calls text, timestamp real, active integer default 1)")
started = json.dumps({"output": "Background process started", "session_id": "proc_ab12", "notify_on_complete": True, "exit_code": 0})
rows = [("user", ES["download"], None),
        ("assistant", "", call("terminal", command="yt-dlp x", background=True, notify_on_complete=True)),
        ("tool", started, None),
        ("assistant", ES["started"], None),
        ("user", ES["how_going"], None),
        ("assistant", ES["still_running"], None),                              # backed by the earlier job
        ("user", ES["other_question"], None),
        ("assistant", ES["on_arrival"], None),                                 # not about the job
        ("user", "[IMPORTANT: Background process proc_ab12 completed normally (exit code 0).\nCommand: yt-dlp x]", None),
        ("assistant", ES["finished"], None),
        ("user", ES["download_another"], None),
        ("assistant", ES["on_end"], None)]                                     # nothing runs now
for i, (role, content, tc) in enumerate(rows):
    c.execute("insert into messages (session_id, role, content, tool_calls, timestamp) values ('s1',?,?,?,?)", (role, content, tc, now - 100 + i))
c.commit(); c.close()
r = subprocess.run([sys.executable, "-I", f"{HERE}/chat_review.py", "--db", db2, "--workdir", w, "--hours", "1"], capture_output=True, text=True)
out = r.stdout + r.stderr
check("a promise about a running job of an earlier turn is counted as backed by it", "backed by an earlier turn's job: 1" in out)
check("one about something else, and one after the job ended, are not backed", "promises to write later: NOT backed: 2" in out)
print("\n".join(fails) or "chat_review_promises_selftest: all ok")
sys.exit(1 if fails else 0)
