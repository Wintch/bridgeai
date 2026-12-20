#!/usr/bin/env python3
"""Real-code check for the aibridge-jobs work guard: Hermes gives post_tool_call and transform_llm_output the SAME turn_id, so a work tool
call is found when the turn's reply is checked (the session id is only the fallback).
Usage: python3 -I work_guard_turnid_realcode_test.py <hermes tree>   (the pinned source, or the patched tree in the image)
  - model_tools._emit_post_tool_call_hook is called for real (the lifecycle module stubbed) and its kwargs go to the plugin's post_tool_call;
  - the turn id's path is read from the source: turn_context binds agent._current_turn_id and hands it to pre_llm_call, the tool
    executor passes agent._current_turn_id to handle_function_call, and the finalizer's transform payload carries turn_id."""
import importlib.util, os, re, sys, tempfile, types
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

if len(sys.argv) != 2 or not os.path.isfile(os.path.join(sys.argv[1], "model_tools.py")):
    sys.exit("usage: work_guard_turnid_realcode_test.py <hermes tree>")
TREE = os.path.abspath(sys.argv[1])
HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp()
for k, v in {"TRABAJOS_DIR": "ledger", "GATEWAY_LOG": "gateway-log.jsonl", "AIBRIDGE_PREFS": "prefs.json", "AIBRIDGE_JOBS_DIR": "jobs",
             "AGENDA_FILE": "agenda.json", "ROUTER_EARLY_SIGNALS": "signals.jsonl", "ROUTER_CONSENT_FILE": "consent.json", "GATEWAYS_CONFIG": "gw.json",
             "HERMES_HOME": "hermes", "HOME": "home"}.items():
    os.environ[k] = os.path.join(TMP, v)
os.environ["TRABAJOS_MODULE"] = os.path.join(HERE, "trabajos.py")
os.environ["AIBRIDGE_ROUTER_MODULE"] = os.path.join(HERE, "router.py")
os.environ["AIBRIDGE_LANG_GUARD"] = "0"
fails = []


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        fails.append(name)


def src(rel):
    with open(os.path.join(TREE, rel), encoding="utf-8") as f:
        return f.read()


# --- the turn id's path through the source
tc, te, tf = src("agent/turn_context.py"), src("agent/tool_executor.py"), src("agent/turn_finalizer.py")
check("turn_context binds the turn id on the agent", "agent._current_turn_id = turn_id" in tc)
check("turn_context hands that turn id to pre_llm_call", re.search(r'"pre_llm_call",[^)]*?turn_id=turn_id', tc, re.S) is not None)
check("the tool executor passes agent._current_turn_id to the tool call", re.search(r'turn_id=getattr\(agent, "_current_turn_id", ""\)', te) is not None)
check("the finalizer's transform payload carries turn_id", re.search(r"payload = dict\(response_text=final_response,[^)]*turn_id=turn_id\)", tf, re.S) is not None)
check("the finalizer's turn id is the agent's current one", re.search(r'turn_id = .*getattr\(agent, "_current_turn_id", ""\)', tf) is not None)

# --- the real post_tool_call emitter, with the lifecycle stubbed
sys.path.insert(0, TREE)
import model_tools  # noqa: E402
seen = []
life = types.ModuleType("hermes_cli.lifecycle")
life.has_hook = lambda name: True
life.invoke_hook = lambda name, **kw: seen.append((name, kw)) or []
sys.modules["hermes_cli.lifecycle"] = life
model_tools._emit_post_tool_call_hook(function_name="terminal", function_args={"command": "gateway image 'cats' /workdir/g.png"}, result="{}",
                                      session_id="S1", turn_id="T1", tool_call_id="c1")
kw = seen[-1][1] if seen else {}
check("post_tool_call gets tool_name, args and turn_id", (seen[-1][0] if seen else None, kw.get("tool_name"), kw.get("turn_id")) == ("post_tool_call", "terminal", "T1"), kw)

# --- those kwargs through the plugin: the guard sees the work of that turn
spec = importlib.util.spec_from_file_location("jobs_plugin", os.path.join(HERE, "hermes_plugins", "aibridge-jobs", "__init__.py"))
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
ES = p.L.data("work_guard_selftest", "es")
CLAIM = ES["incident"]
p.pre_llm_call(session_id="S1", platform="telegram", user_message=ES["hello"], turn_id="T1")
p.post_tool_call(**kw)
check("same turn: the plugin finds the work call, no line", p.transform_llm_output(response_text=CLAIM, session_id="S1", platform="telegram", turn_id="T1", model="m") is None)
p.pre_llm_call(session_id="S1", platform="telegram", user_message=ES["and_another"], turn_id="T2")
got = p.transform_llm_output(response_text=CLAIM, session_id="S1", platform="telegram", turn_id="T2", model="m")
check("next turn with no work call: the line", isinstance(got, str) and got.endswith(p.WORK_GUARD_TEXT["none"]["es"]), got)
print()
if fails:
    print(f"{len(fails)} FAILED: {fails}")
    sys.exit(1)
print("work_guard_turnid_realcode_test: all ok")
