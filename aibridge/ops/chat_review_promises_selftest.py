#!/usr/bin/env python3
"""Offline checks that ops/chat_review.py counts promises to write later ("te aviso", "напишу", "I'll let you know") in the bot's
messages, split by whether the same turn created something that keeps them (gateway aviso, agenda add, /workdir/jobs,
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
check("es: te aviso / te avisaré / te voy a avisar", [P("Dale, te aviso."), P("Te avisaré mañana"), P("te voy a avisar")], [["te aviso"]] * 3)
check("es: 'aviso cuando' without 'te' is its own phrase; with 'te' it is not counted twice", [P("Aviso cuando termine"), P("te aviso cuando llegues")],
      [["aviso cuando"], ["te aviso"]])
check("es: te escribo / te mando only with a word of later", [P("te escribo a las 18"), P("te mando el resumen cuando termine"), P("Te mando el archivo:"),
                                                              P("te escribo el código abajo")], [["te escribo"], ["te mando"], [], []])
check("ru: напишу, сообщу, дам знать", [P("Хорошо, напишу как будет готово"), P("Сообщу, когда закончится"), P("Дам знать.")],
      [["напишу"], ["сообщу"], ["дам знать"]])
check("en: I'll let you know, I will ping you", [P("OK, I'll let you know."), P("I will ping you when it is done"), P("I’ll message you later")],
      [["I'll let you know"], ["I'll ping you"], ["I'll ping you"]])
check("plain answers are no promise", [P("El clima hoy: 24 grados."), P("Aviso: el archivo es grande"), P("Here is the list")], [[], [], []])


def call(name, **args):
    return json.dumps([{"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}])


B = cr.backs
check("backed: gateway aviso with a kind", [B(call("terminal", command='gateway aviso llegada "Plaza" --radio 800')),
                                            B(call("terminal", command="gateway aviso en 20m 'pizza'")), B(call("terminal", command="gateway avisar fin x --pid 3"))],
      [True, True, True])
check("not backed: gateway aviso lista / borrar", [B(call("terminal", command="gateway aviso lista")), B(call("terminal", command="gateway aviso borrar v1"))], [False, False])
check("backed: agenda add, a job file, notify_on_complete, delegate_task",
      [B(call("terminal", command='gateway agenda add recordatorio "0 9 * * *" --param text=x')), B(call("write_file", path="/workdir/jobs/render-1.json")),
       B(call("terminal", command="ffmpeg -i a b", background=True, notify_on_complete=True)), B(call("delegate_task", goal="x"))], [True] * 4)
check("not backed: a background command without the notice, other tools", [B(call("terminal", command="ffmpeg -i a b", background=True)), B(call("web_search", q="x"))],
      [False, False])

# End to end: turns split at the person's messages; a promise with an aviso in its turn is backed, one in the next turn is not.
tmp = tempfile.mkdtemp()
db, w = f"{tmp}/state.db", f"{tmp}/w"
os.makedirs(w)
c = sqlite3.connect(db)
c.execute("create table messages (id integer primary key, session_id text, role text, content text, tool_calls text, timestamp real, active integer default 1)")
now = time.time()
rows = [("user", "avisame cuando llegue a Plaza SECRETO", None),
        ("assistant", "", call("terminal", command='gateway aviso llegada "Plaza SECRETO" --radio 800')),
        ("tool", json.dumps({"output": "✅ Aviso v1", "exit_code": 0}), None),
        ("assistant", "Listo, te aviso cuando estés cerca (aviso v1).", None),
        ("user", "y a las 18 recordame algo SECRETO", None),
        ("assistant", "Dale, te escribo a las 18 con eso.", None),
        ("user", "gracias", None),
        ("assistant", "Хорошо, напишу когда будет готово SECRETO.", None),
        ("assistant", "", call("terminal", command="gateway aviso fin 'x' --pid 4")),
        ("user", "ok", None),
        ("assistant", "De nada.", None)]
for i, (role, content, tc) in enumerate(rows):
    c.execute("insert into messages (session_id, role, content, tool_calls, timestamp) values ('s1',?,?,?,?)", (role, content, tc, now - 100 + i))
c.commit(); c.close()
r = subprocess.run([sys.executable, "-I", f"{HERE}/chat_review.py", "--db", db, "--workdir", w, "--hours", "1"], capture_output=True, text=True)
out = r.stdout + r.stderr
check("summary: 2 promises backed (the aviso came before or after the words, in the same turn)", "promises to write later: backed: 2" in out)
check("summary: 1 promise not backed (no aviso in its turn)", "promises to write later: NOT backed: 1" in out)
check("summary: the unbacked ones by phrase", "promises NOT backed, by phrase: te escribo 1" in out)
check("structure mode shows no text", "SECRETO" not in out)
print("\n".join(fails) or "chat_review_promises_selftest: all ok")
sys.exit(1 if fails else 0)
