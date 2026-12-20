#!/usr/bin/env python3
"""Self-test for patches/code_running_notice.py (one "the code is still running" note to the person before the execute_code limit,
and a person_note on a result cut by the limit).

It applies degraded_tool_guard, tool_call_direct and then this patch (the Dockerfile's order, same file) to a copy of the PINNED Hermes
agent/tool_executor.py (the commit in Dockerfile.hermes-agent, read with `git show` from HERMES_SRC_REPO, default
/var/lib/bridgeai-build/hermes-src, or from a tree in HERMES_SRC_TREE), or this patch alone to a stand-in holding the anchors verbatim
when no Hermes source is on this machine. With the pinned source it also checks that the names the timer imports still exist there
(tools/code_execution_tool.py DEFAULT_TIMEOUT and _load_config, agent/i18n.py get_language, tools/interrupt.py is_thread_interrupted,
agent/status_output.py _emit_status_kind). Then it runs the REAL patched `_run_with_activity_heartbeat` and the helpers taken out of the
patched file, with Hermes's modules stubbed and a short threshold. Nothing is written outside a temp folder.
Run: python3 -I code_running_notice_selftest.py
"""
import ast
import atexit
import contextvars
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
import types

tmp = tempfile.mkdtemp(prefix="selftest-")
os.environ["TMPDIR"] = tempfile.tempdir = tmp
atexit.register(shutil.rmtree, tmp, True)

HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "code_running_notice.py")
BEFORE = [os.path.join(HERE, "patches", n) for n in ("degraded_tool_guard.py", "tool_call_direct.py")]
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        fails.append(name)


# The anchors of this patch, verbatim from agent/tool_executor.py at the pinned commit (docstrings shortened).
STANDIN = '''from __future__ import annotations
import json
import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

# Must stay far below the gateway turn-inactivity timeout (default 1800s) so a silent tool never looks idle.
_TOOL_ACTIVITY_HEARTBEAT_INTERVAL_S = 30.0


def _run_tool_activity_heartbeat(
    agent,
    stop_event: threading.Event,
    label: str,
    interval: float = _TOOL_ACTIVITY_HEARTBEAT_INTERVAL_S,
    worker_tid: int | None = None,
) -> None:
    """Daemon thread stamping ``agent._touch_activity``."""
    from tools.interrupt import is_thread_interrupted

    try:
        while not stop_event.wait(interval):
            if is_thread_interrupted(worker_tid):
                return
            agent._touch_activity(label)
    except Exception:
        pass  # a heartbeat must never break the agent loop


def _run_with_activity_heartbeat(agent, function_name: str, fn):
    """Run ``fn()`` under the activity heartbeat; covers both executor paths."""
    stop = threading.Event()
    thread = threading.Thread(
        target=_run_tool_activity_heartbeat,
        args=(agent, stop, f"tool running: {function_name}"),
        kwargs={"interval": _TOOL_ACTIVITY_HEARTBEAT_INTERVAL_S, "worker_tid": threading.current_thread().ident},
        daemon=True,
        name=f"tool-activity-hb-{function_name[:24]}",
    )
    thread.start()
    try:
        return fn()
    finally:
        stop.set()
        thread.join(timeout=2.0)


_PRUNED_TOOL_ARGUMENTS_ERROR = "suspected_pruned_tool_arguments"
'''


def git_show(repo, commit, path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(["git", "-C", repo, "show", f"{commit}:{path}"], capture_output=True, text=True, env=env)
    return r.stdout if r.returncode == 0 else None


def pinned():
    """(read(path) -> text or None, where) for the pinned Hermes source, or (None, why)."""
    tree = os.environ.get("HERMES_SRC_TREE")
    if tree and os.path.isfile(os.path.join(tree, "agent", "tool_executor.py")):
        def read(p):
            f = os.path.join(tree, p)
            return open(f, encoding="utf-8").read() if os.path.isfile(f) else None
        return read, "tree " + tree
    m = re.search(r"--commit ([0-9a-f]{40})", open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())
    repo = os.environ.get("HERMES_SRC_REPO", "/var/lib/bridgeai-build/hermes-src")
    if not m or not os.path.isdir(repo):
        return None, "no Hermes source here"
    if git_show(repo, m.group(1), "agent/tool_executor.py") is None:
        return None, f"commit {m.group(1)[:9]} not in {repo}"
    return (lambda p: git_show(repo, m.group(1), p)), f"pinned {m.group(1)[:9]} from {repo}"


def run(path):
    return subprocess.run([sys.executable, PATCH, path], capture_output=True, text=True)


# ---------------------------------------------------------------- the patch itself
read, where = pinned()
real = read is not None
src = read("agent/tool_executor.py") if real else STANDIN
if not real:
    print(f"note: {where}: the stand-in with the anchors is patched instead of the pinned file")
path = os.path.join(tmp, "tool_executor.py")
open(path, "w", encoding="utf-8").write(src)
if real:
    for p in BEFORE:   # the patches that the Dockerfile applies to this file first
        r = subprocess.run([sys.executable, p, path], capture_output=True, text=True)
        check(f"{os.path.basename(p)} applies first", r.returncode == 0, r.stdout + r.stderr)
r = run(path)
check(f"the patch applies to the {'pinned file (' + where + ')' if real else 'stand-in'}",
      r.returncode == 0 and "code_running_notice: applied" in r.stdout, r.stdout + r.stderr)
patched = open(path, encoding="utf-8").read()
compile(patched, path, "exec")
again = run(path)
check("running it again is a no-op", again.returncode == 0 and "already applied" in again.stdout and open(path).read() == patched, again.stdout)

moved = os.path.join(tmp, "moved.py")
open(moved, "w").write(STANDIN.replace("        return fn()\n", "        return fn() or None\n"))
r = run(moved)
check("aborts, writing nothing, when the run block moved",
      r.returncode != 0 and "expected 1 match" in r.stderr and "code_running_notice" not in open(moved).read(), r.stdout + r.stderr)
gone = os.path.join(tmp, "gone.py")
open(gone, "w").write(STANDIN.replace("def _run_with_activity_heartbeat(", "def _run_with_heartbeat("))
r = run(gone)
check("aborts when _run_with_activity_heartbeat is gone", r.returncode != 0 and "expected 1 match" in r.stderr, r.stderr)
noimp = os.path.join(tmp, "noimp.py")
open(noimp, "w").write(STANDIN.replace("import threading\n", ""))
r = run(noimp)
check("aborts when the module no longer imports threading", r.returncode != 0 and "threading" in r.stderr, r.stderr)

tree_ = ast.parse(patched)
fn_src = {n.name: ast.get_source_segment(patched, n) for n in tree_.body if isinstance(n, ast.FunctionDef)}
body = fn_src["_run_with_activity_heartbeat"]
check("the timer starts after the heartbeat thread and is cancelled in the finally",
      body.index("thread.start()") < body.index("_aibridge_code_notice_timer(") < body.index("finally:") < body.index("_code_timer.cancel()"))

if real:   # the names the timer imports at run time must exist in the pinned tree
    for p, names in (("tools/code_execution_tool.py", ("DEFAULT_TIMEOUT = ", "def _load_config(")),
                     ("agent/i18n.py", ("def get_language(",)),
                     ("tools/interrupt.py", ("def is_thread_interrupted(",)),
                     ("tools/approval_context.py", ("def get_current_session_key(default: str = ",)),
                     ("tools/approval.py", ("def has_blocking_approval(session_key: str) -> bool:",)),
                     ("agent/status_output.py", ("def _emit_status_kind(self, kind: str, message: str, *, origin: str)",))):
        text = read(p) or ""
        check(f"pinned {p} has {', '.join(n.split('(')[0].replace('def ', '').strip(' =') for n in names)}", all(n in text for n in names))
    m = re.search(r"^DEFAULT_TIMEOUT = (\d+)", read("tools/code_execution_tool.py") or "", re.M)
    spec_mod = types.ModuleType("crn")
    exec(open(PATCH, encoding="utf-8").read().split("\ndef replace_once")[0], spec_mod.__dict__)
    check("the threshold sits well before the pinned default limit",
          m is not None and 60 <= spec_mod.CODE_NOTICE_S <= 90 and spec_mod.CODE_NOTICE_S < int(m.group(1)) / 2, m and m.group(1))

# ---------------------------------------------------------------- the patched code, run
LANG_MODULE = os.environ["AIBRIDGE_LANG_MODULE"] = os.path.join(HERE, "aibridge_lang.py")
os.environ.pop("AIBRIDGE_LOCALES_DIR", None)
os.environ.pop("AIBRIDGE_LANGS", None)
spec = importlib.util.spec_from_file_location("aibridge_lang", LANG_MODULE)
L = importlib.util.module_from_spec(spec)
spec.loader.exec_module(L)
ES, RU = (L.data("code_running_notice_selftest", c) for c in ("es", "ru"))   # what is expected in a language that is not English
LANG = contextvars.ContextVar("lang", default="es")
state = {"interrupted": False, "limit": 300, "card": False}


def stub(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    parent, _, child = name.rpartition(".")
    if parent:
        if parent not in sys.modules:
            stub(parent)
        setattr(sys.modules[parent], child, mod)


stub("tools.interrupt", is_thread_interrupted=lambda tid: state["interrupted"] and tid is not None)
stub("tools.code_execution_tool", DEFAULT_TIMEOUT=300, _load_config=lambda: {"timeout": state["limit"]})
stub("agent.i18n", get_language=lambda: LANG.get())
stub("tools.approval_context", get_current_session_key=lambda default="default": "agent:main:telegram:dm:1")
stub("tools.approval", has_blocking_approval=lambda sk: state["card"] and sk == "agent:main:telegram:dm:1")

ns = {"json": json, "os": os, "threading": threading, "time": time}
wanted = ("_run_tool_activity_heartbeat", "_run_with_activity_heartbeat", "_aibridge_code_notice_timer", "_aibridge_code_timeout_note")
for node in tree_.body:
    if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and (t.id.startswith("_AIBRIDGE_CODE") or t.id == "_TOOL_ACTIVITY_HEARTBEAT_INTERVAL_S")
                                            for t in node.targets):
        exec(compile(ast.Module([node], []), "patched", "exec"), ns)
    elif isinstance(node, ast.FunctionDef) and node.name in wanted:
        exec(compile(ast.Module([node], []), "patched", "exec"), ns)
check("the helpers and the wrapper come out of the patched file", all(n in ns for n in wanted))


class Agent:
    def __init__(self, boom=False):
        self.notes, self.boom = [], boom

    def _touch_activity(self, label):
        pass

    def _emit_status_kind(self, kind, message, *, origin):
        if self.boom:
            raise RuntimeError("status sink down")
        self.notes.append((kind, message, origin))


def call(name, secs, threshold, agent=None, result='{"status": "success", "output": "done"}'):
    os.environ["AIBRIDGE_CODE_NOTICE_S"] = str(threshold)
    agent = agent or Agent()
    out = ns["_run_with_activity_heartbeat"](agent, name, lambda: (time.sleep(secs), result)[1])
    try:
        wait = max(0.0, float(threshold))
    except ValueError:
        wait = 0.0
    time.sleep(wait + 0.15)   # a timer that was not cancelled would fire by now
    return agent, out


a, out = call("execute_code", 0.5, 0.1)
check("a long execute_code run sends ONE note, on the lifecycle status path", len(a.notes) == 1 and a.notes[0][0] == "lifecycle", a.notes)
check("the note is in the person's language and names the limit",
      a.notes and a.notes[0][1].startswith(ES["running"]) and ES["limit_5"] in a.notes[0][1], a.notes)
check("the result passes through unchanged", out == '{"status": "success", "output": "done"}', out)
a, _ = call("execute_code", 0.02, 0.2)
check("a quick run sends nothing (the timer is cancelled)", a.notes == [], a.notes)
a, _ = call("terminal", 0.4, 0.1)
check("another tool sends nothing", a.notes == [], a.notes)
a, _ = call("execute_code", 0.4, 0)
check("AIBRIDGE_CODE_NOTICE_S=0 turns it off", a.notes == [], a.notes)
a, _ = call("execute_code", 0.4, "x")
check("a bad AIBRIDGE_CODE_NOTICE_S falls back to the default (no note within this short run)", a.notes == [], a.notes)

tok = LANG.set("ru")
a, _ = call("execute_code", 0.4, 0.1)
check("Russian when display.language is ru (read in the caller's context)", a.notes and a.notes[0][1].startswith(RU["running"]), a.notes)
LANG.reset(tok)
tok = LANG.set("de-DE")
a, _ = call("execute_code", 0.4, 0.1)
check("English for a language without a text", a.notes and a.notes[0][1].startswith("⏳ The code is still running") and "up to 5 min" in a.notes[0][1], a.notes)
LANG.reset(tok)

state["interrupted"] = True
a, _ = call("execute_code", 0.4, 0.1)
check("nothing after /stop (the worker's interrupt bit)", a.notes == [], a.notes)
state["interrupted"] = False
state["limit"] = 0.05
a, _ = call("execute_code", 0.4, 0.1)
check("nothing when the limit is not above the threshold", a.notes == [], a.notes)
state["limit"] = 0
a, _ = call("execute_code", 0.4, 0.1)
check("nothing when there is no limit", a.notes == [], a.notes)
state["limit"] = 300
state["card"] = True
a, _ = call("execute_code", 0.4, 0.1)
check("nothing while an approval card of the session waits for the person", a.notes == [], a.notes)
state["card"] = False
state["limit"] = 600
a, _ = call("execute_code", 0.4, 0.1)
check("the limit is the stack's own code_execution.timeout", a.notes and ES["limit_10"] in a.notes[0][1], a.notes)
os.environ["AIBRIDGE_LANG_MODULE"] = os.path.join(tmp, "no_aibridge_lang.py")
a, _ = call("execute_code", 0.4, 0.1)
check("without the language packs the note still goes, in English",
      a.notes and a.notes[0][1].startswith("⏳ The code is still running") and "up to 10 min" in a.notes[0][1], a.notes)
os.environ["AIBRIDGE_LANG_MODULE"] = LANG_MODULE
state["limit"] = 300
a, out = call("execute_code", 0.4, 0.1, agent=Agent(boom=True))
check("a failing status sink never breaks the tool", out == '{"status": "success", "output": "done"}', out)

TIMED = json.dumps({"status": "timeout", "output": "⏰ Cell timed out after 300s; the session kernel was killed", "exit_code": -1,
                    "error": "Cell timed out after 300s"})
_, out = call("execute_code", 0.0, 5, result=TIMED)
d = json.loads(out)
check("a result cut by the limit carries the person_note", d.get("status") == "timeout" and "STOPPED" in d.get("person_note", "")
      and d["output"] == json.loads(TIMED)["output"], out)
note = ns["_aibridge_code_timeout_note"]
check("the note is added once", note(out) == out)
_, out = call("terminal", 0.0, 5, result=TIMED)
check("another tool's timeout result is left alone", out == TIMED, out)
for other in ('{"status": "error", "error": "timeout in the user\'s code"}', "not json \"timeout\"", "", None, {"status": "timeout"}):
    check(f"left alone: {str(other)[:40]!r}", note(other) == other)

print(f"\n{len(fails)} failure(s)" if fails else "\nall passed")
sys.exit(1 if fails else 0)
