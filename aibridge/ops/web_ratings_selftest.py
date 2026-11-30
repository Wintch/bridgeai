#!/usr/bin/env python3
"""Offline checks for ops/web_ratings.py: a fake Open WebUI database (feedback, chat_message, chat), the real in-container script run
against it, fake readers instead of docker, and ops/model_scores.py over the files it writes. Run: python3 -I ops/web_ratings_selftest.py"""
import importlib.util, json, os, shutil, sqlite3, stat, subprocess, sys, tempfile, time
import atexit as _st_atexit, signal as _st_signal
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("web_ratings", os.path.join(HERE, "web_ratings.py"))
wr = importlib.util.module_from_spec(spec); spec.loader.exec_module(wr)
fails = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


SECRET = "SECRET-TEXT-never-out"
T = 1_795_000_000
tmp = tempfile.mkdtemp()


def make_db(path, wal=False):
    c = sqlite3.connect(path)
    if wal:
        c.execute("pragma journal_mode=wal")
    c.executescript("""
      create table feedback(id text primary key, user_id text, version int, type text, data json, meta json, snapshot json,
                            created_at int, updated_at int);
      create table chat(id text primary key, user_id text, title text, chat json, created_at int, updated_at int);
      create table chat_message(id text primary key, chat_id text, user_id text, role text, parent_id text, content json,
                                model_id text, created_at int, updated_at int);""")
    # chat c1 lives in chat_message: user u1 at T, answer a1 at T, user u2 at T+300, answer a2 at T+300
    for mid, role, ts in (("u1", "user", T), ("a1", "assistant", T), ("u2", "user", T + 300), ("a2", "assistant", T + 300)):
        c.execute("insert into chat_message values(?,?,?,?,?,?,?,?,?)", (mid, "c1", "p", role, None, json.dumps(SECRET), "hermes", ts, T + 900))
    # chat c2 is older: only the JSON blob (the answer b1 at T+1000, the next message at T+1200)
    blob = {"history": {"messages": {"v1": {"role": "user", "content": SECRET, "timestamp": T + 1000},
                                     "b1": {"role": "assistant", "content": SECRET, "timestamp": T + 1000},
                                     "v2": {"role": "user", "content": SECRET, "timestamp": T + 1200}}}}
    c.execute("insert into chat values(?,?,?,?,?,?)", ("c2", "p", SECRET, json.dumps(blob), T, T))
    c.execute("insert into chat values(?,?,?,?,?,?)", ("c1", "p", SECRET, json.dumps({"history": {"messages": {}}}), T, T))

    def fb(fid, rating, mid, cid, at):
        c.execute("insert into feedback values(?,?,?,?,?,?,?,?,?)",
                  (fid, "p", 0, "rating", json.dumps({"rating": rating, "model_id": "hermes", "reason": SECRET, "comment": SECRET}),
                   json.dumps({"message_id": mid, "chat_id": cid, "arena": False}), json.dumps({"chat": {"title": SECRET}}), at, at))
    fb("f1", 1, "a1", "c1", T + 100)             # 👍 on the first answer of c1
    fb("f2", -1, "b1", "c2", T + 1100)           # 👎 on the old chat's answer
    fb("f3", 1, "a2", "c1", T + 400)             # 👍 on an answer the home model gave (no cloud call in its window)
    c.execute("insert into feedback values(?,?,?,?,?,?,?,?,?)", ("f9", "p", 0, "arena", "{}", "{}", "{}", T, T))   # not a rating
    c.commit(); c.close()


def run_script(path):
    return subprocess.run([sys.executable, "-I", "-", path], input=wr.OWUI_SCRIPT, capture_output=True, text=True, timeout=60)


db = os.path.join(tmp, "webui.db")
make_db(db)
r = run_script(db)
rows = wr.parse_owui(r.stdout)
by = {x["rating"]: x for x in rows}
check("the in-container script reads every rating and nothing else", r.returncode == 0 and len(rows) == 3)
check("no text leaves SQLite (message, title, reason, comment, snapshot)", SECRET not in r.stdout and "hermes" not in r.stdout)
check("only numbers and hashes come out", all(set(x) == {"id", "msg", "rating", "at", "t0", "t1"} for x in rows)
      and all(len(x["msg"]) == 16 and len(x["id"]) == 16 for x in rows))
a1 = next(x for x in rows if x["at"] == T + 100)
b1 = next(x for x in rows if x["at"] == T + 1100)
check("chat_message gives the answer's start and the next message", (a1["t0"], a1["t1"]) == (T, T + 300) and a1["rating"] == 1)
check("an older chat is read from its JSON inside SQLite", (b1["t0"], b1["t1"]) == (T + 1000, T + 1200) and b1["rating"] == -1)

# a WAL database in a folder that cannot be written (the persisted copy mounted read-only) is still read
ro = os.path.join(tmp, "ro"); os.makedirs(ro)
make_db(os.path.join(ro, "webui.db"), wal=True)
os.chmod(ro, stat.S_IRUSR | stat.S_IXUSR)
r2 = run_script(os.path.join(ro, "webui.db"))
os.chmod(ro, stat.S_IRWXU)
check("a WAL database on a read-only mount is read (immutable fallback)", r2.returncode == 0 and len(wr.parse_owui(r2.stdout)) == 3)
empty = os.path.join(tmp, "empty.db"); sqlite3.connect(empty).close()
r3 = run_script(empty)
check("a database without the feedback table prints nothing and does not fail", r3.returncode == 0 and r3.stdout.strip() == "")

# the stack's workdir: sharing level and evaluation log
calls = [{"ts": T - 30, "model": "M-before", "result": "ok", "mode": "best", "session": "s0aaaaaa"},      # the turn before
         {"ts": T + 20, "model": "M-first", "result": "ok", "mode": "best", "session": "s1aaaaaaXX"},   # a tool call of the turn
         {"ts": T + 25, "model": "M-aux", "result": "ok", "aux": True},
         {"ts": T + 26, "model": "M-sub", "result": "ok", "sub": "abc"},
         {"ts": T + 27, "model": "M-vision", "result": "ok", "mode": "vision"},
         {"ts": T + 28, "model": "M-fail", "result": "HTTP 500"},
         {"ts": T + 40, "model": "M-answer", "result": "ok", "mode": "best", "session": "s1aaaaaaXX"},  # the answer
         {"ts": T + 50, "model": "M-old-vote", "feedback": 1},
         {"ts": T + 1010, "model": "M-b", "result": "ok", "mode": "explore", "session": "s2bbbbbb"},
         {"ts": T + 1300, "model": "M-next-turn", "result": "ok"}]


def workdir_text(level=None):
    head = json.dumps({"level": level, "ts": 1}) if level else ""
    return head + "\n#EVAL\n" + "\n".join(json.dumps(x) for x in calls) + "\nnot json\n"


lvl, parsed = wr.parse_workdir(workdir_text())
check("no sharing file means 'uso'", lvl == "uso")
check("only the person's answered cloud calls are candidates", [e["model"] for e in parsed] == ["M-before", "M-first", "M-answer", "M-b", "M-next-turn"])
check("the rated answer is the last cloud call of its turn", wr.answer_of(parsed, T, T + 300)["model"] == "M-answer")
check("a turn with no cloud call before its rating (home model) has no match", wr.answer_of(parsed, T + 300, None, T + 400) is None)
check("without a next message the rating time ends the window", wr.answer_of(parsed, T + 1000, None, T + 1100)["model"] == "M-b")
check("the window ends at the next message", wr.answer_of(parsed, T + 1000, T + 1200)["model"] == "M-b")

out = os.path.join(tmp, "out")
stack = {"name": "demo", "web": ["stack-demo-open-webui"], "brain": "stack-demo-hermes"}
state = {"owui": r.stdout, "workdir": workdir_text(), "wd_reads": 0}


def owui(s):
    return state["owui"]


def workdir(s):
    state["wd_reads"] += 1
    return state["workdir"]


def lines():
    try:
        return [json.loads(x) for x in open(os.path.join(out, "demo.jsonl"))]
    except OSError:
        return []


msg = wr.collect_stack(stack, out, owui, workdir, now=T + 5000)
got = {x["msg"]: x for x in lines()}
ka, kb = "web:" + a1["msg"], "web:" + b1["msg"]
check("first run: one line per rating", len(lines()) == 3 and "3 new vote line(s), 2 matched" in (msg or ""))
check("the 👍 counts for the model that answered", got[ka]["model"] == "M-answer" and got[ka]["feedback"] == 1 and got[ka]["session"] == "s1aaaaaa")
check("the old chat's 👎 counts for its model", got[kb]["model"] == "M-b" and got[kb]["feedback"] == -1 and got[kb]["mode"] == "explore")
unm = [x for x in lines() if x["model"] is None]
check("a home-model answer is kept as unmatched (model null)", len(unm) == 1 and unm[0]["feedback"] == 1)
check("lines are the router's format plus src", all(x["src"] == "web" and x["msg"].startswith("web:") and "ts" in x for x in lines()))
check("the output holds no text", SECRET not in open(os.path.join(out, "demo.jsonl")).read())

reads = state["wd_reads"]
check("second run with nothing new: no line and no workdir read", wr.collect_stack(stack, out, owui, workdir, now=T + 6000) is None
      and len(lines()) == 3 and state["wd_reads"] == reads)

c = sqlite3.connect(db)
c.execute("update feedback set data = json_set(data, '$.rating', -1), updated_at = ? where id = 'f1'", (T + 7000,))
c.execute("delete from feedback where id = 'f2'")
c.commit(); c.close()
state["owui"] = run_script(db).stdout
wr.collect_stack(stack, out, owui, workdir, now=T + 7100)
new = lines()[3:]
check("a changed vote keeps its model (the workdir is read once, for the sharing level only)",
      any(x["msg"] == ka and x["feedback"] == -1 and x["model"] == "M-answer" and x["ts"] == T + 7000 for x in new) and state["wd_reads"] == reads + 1)
check("a rating gone from Open WebUI is a 0 for its model", any(x["msg"] == kb and x["feedback"] == 0 and x["model"] == "M-b" for x in new))
check("exactly those two lines", len(new) == 2)

state["owui"] = None
check("an unreadable Open WebUI writes nothing (no false 'taken back')", wr.collect_stack(stack, out, owui, workdir) is None and len(lines()) == 5)

# sharing level none: nothing written
state.update(owui=r.stdout, workdir=workdir_text("nada"))
out2 = os.path.join(tmp, "out2")
m = wr.collect_stack(dict(stack, name="quiet"), out2, owui, workdir, now=T + 5000)
check("level 'nada': no file, and the summary says why", not os.path.exists(os.path.join(out2, "quiet.jsonl")) and "sharing level none" in (m or ""))
check("a stack name that is not a plain name is skipped", wr.collect_stack(dict(stack, name="../x"), out2, owui, workdir) is None)
check("one failing stack does not stop the others",
      len(wr.collect_all([dict(stack, name="boom"), dict(stack, name="fine")], out2, owui=lambda s: 1 / 0 if s["name"] == "boom" else r.stdout,
                         workdir=lambda s: workdir_text())) == 2 and os.path.exists(os.path.join(out2, "fine.jsonl")))

# ops/model_scores.py adds the web votes to the same verdicts
d = tempfile.mkdtemp()
os.makedirs(os.path.join(d, "ops", "web-ratings")); os.makedirs(os.path.join(d, "stacks", "demo", "workdir"))
now = time.time()
ev = [{"ts": now - 60 * i, "model": "M-answer", "result": "ok", "s": 2.0, "ttfb": 0.5, "out": 100, "session": "x"} for i in range(3)]
open(os.path.join(d, "stacks", "demo", "workdir", ".model-eval.jsonl"), "w").write("\n".join(json.dumps(x) for x in ev) + "\n")
web = [{"ts": now - 30, "model": "M-answer", "feedback": 1, "msg": "web:a", "src": "web"},
       {"ts": now - 20, "model": "M-answer", "feedback": -1, "msg": "web:b", "src": "web"},
       {"ts": now - 10, "model": "M-answer", "feedback": 0, "msg": "web:b", "src": "web"},
       {"ts": now - 10, "model": None, "feedback": 1, "msg": "web:c", "src": "web"}]
open(os.path.join(d, "ops", "web-ratings", "demo.jsonl"), "w").write("\n".join(json.dumps(x) for x in web) + "\n")
p = subprocess.run([sys.executable, "-I", os.path.join(HERE, "model_scores.py"), "--hours", "24", "--min-calls", "1", "--json"],
                   cwd=d, capture_output=True, text=True, timeout=60)
try:
    rk = {x["model"]: x for x in json.loads(p.stdout)["ranked"]}
except ValueError:
    rk = {}
check("model_scores counts the web 👍, a taken-back 👎 and skips the unmatched", rk.get("M-answer", {}).get("up") == 1
      and rk.get("M-answer", {}).get("down") == 0 and rk.get("M-answer", {}).get("calls") == 3)

print("\n".join(fails) or "web_ratings_selftest: all ok")
sys.exit(1 if fails else 0)
