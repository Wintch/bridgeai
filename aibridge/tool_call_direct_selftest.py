#!/usr/bin/env python3
"""Self-test for patches/tool_call_direct.py (a tool_call bridge call naming a directly listed tool runs as a direct call).

It applies degraded_tool_guard and then this patch to a copy of the PINNED Hermes agent/tool_executor.py (the commit in
Dockerfile.hermes-agent, read with `git show` from HERMES_SRC_REPO, default /mnt/nvme/bridgeai-build/hermes-src, or from a tree in
HERMES_SRC_TREE), or to a stand-in holding the anchors verbatim when no Hermes source is on this machine. Then it runs the REAL patched
`_parse_tool_call` / `_unwrap_tool_search_call` (and, with the pinned file, the real `_dispatch_authorized_once`) taken out of the patched
file, against the REAL `resolve_underlying_call` and `normalize_tool_call_entries` taken out of the pinned tools/ files, with Hermes's
other helpers stubbed. Nothing is written outside a temp folder. Run: python3 -I tool_call_direct_selftest.py
"""
import __future__
import ast
import atexit
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
from dataclasses import dataclass
from typing import Any, Optional

tmp = tempfile.mkdtemp(prefix="selftest-")
os.environ["TMPDIR"] = tempfile.tempdir = tmp
atexit.register(shutil.rmtree, tmp, True)

HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "tool_call_direct.py")
DEGRADED = os.path.join(HERE, "patches", "degraded_tool_guard.py")
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        fails.append(name)


# The anchors of this patch and of degraded_tool_guard, verbatim from agent/tool_executor.py at the pinned commit.
STANDIN_EXECUTOR = '''from __future__ import annotations
import json
import logging
import os
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)


def _tool_search_scoped_names(agent) -> frozenset:
    return frozenset()


def _canonical_tool_name(function_name: str) -> str:
    from model_tools import _LEGACY_TOOL_ALIASES as _lta

    return _lta.get(function_name, function_name)


def _unwrap_tool_search_call(
    agent, function_name: str, function_args: dict, *, flatten_probe: bool = False
) -> tuple[str, dict, Optional[str]]:
    scope_block: Optional[str] = None
    try:
        from tools import tool_search as _ts
        if function_name != _ts.TOOL_CALL_NAME:
            return function_name, function_args, None
        underlying, underlying_args, err = _ts.resolve_underlying_call(function_args)
        if err or not underlying:
            return function_name, function_args, None
        if underlying == _ts.CONNECTOR_BATCH_SENTINEL:
            return function_name, function_args, None
        if underlying not in _tool_search_scoped_names(agent):
            return function_name, function_args, _ts.scope_block_reason(underlying)
        scope_block = _ts.validate_deferred_call_args(underlying, underlying_args)
        if scope_block is None:
            return underlying, underlying_args, None
    except Exception:
        pass
    return function_name, function_args, scope_block


@dataclass
class _ParsedCall:
    tool_call: Any
    name: str
    args: dict
    middleware_trace: list
    parse_error: Optional[str]
    scope_block: Optional[str]


def _parse_tool_call(agent, tool_call, *, flatten_probe: bool = False) -> _ParsedCall:
    name = _canonical_tool_name(tool_call.function.name)
    args, parse_error = _parse_tool_arguments(tool_call.function.arguments)
    scope_block = None
    if parse_error is None:
        name, args, scope_block = _unwrap_tool_search_call(agent, name, args, flatten_probe=flatten_probe)
    return _ParsedCall(tool_call, name, args, [], parse_error, scope_block)


def _parse_tool_arguments(raw_arguments: Any) -> tuple[dict, Optional[str]]:
    try:
        arguments = json.loads(raw_arguments)
    except (json.JSONDecodeError, TypeError):
        arguments = None
    if isinstance(arguments, dict):
        return arguments, None
    return {}, json.dumps({"error": "Invalid tool arguments"})


def _dispatch_authorized_once(agent, state, ref, *, execute, scope_block, display_index, begin_execution, authorization_gate):
    block_message = None
    if block_message is None:
        block_error_type = "plugin_block"
        resolve = lambda: _pre_tool_block(agent, ref)
        block_message, ref.args = resolve() if authorization_gate is None else authorization_gate.run(resolve)
        state.args = ref.args
    block_body = None if block_message is None else {"error": block_message}
    return execute(ref.args)


def _run_agent_tool_execution_middleware():
    pass
'''

STANDIN_RESOLVE = '''def resolve_underlying_call(args, session_tool_names=None):
    entries, err = normalize_tool_call_entries(args)
    if err:
        return None, {}, err
    if len(entries) > 1 and any(not is_connector_name(e["name"]) for e in entries):
        return None, {}, local_batch_error(entries)
    if is_connector_name(entries[0]["name"]):
        return CONNECTOR_BATCH_SENTINEL, {"calls": entries}, None
    name = entries[0]["name"]
    raw_args = entries[0]["arguments"]
    unavailable = session_unavailable_error(name, session_tool_names)
    if unavailable:
        return None, {}, unavailable
    if not is_deferrable_tool_name(name, load_config_readonly().effective_defer_tools):
        return None, {}, not_deferrable_error(name, session_tool_names)
    return name, raw_args, None
'''

STANDIN_NORMALIZE = '''def normalize_tool_call_entries(args):
    raw_calls = args.get("calls")
    if raw_calls is None:
        if not str(args.get("name") or "").strip():
            return [], "tool_call requires 'calls' (an array of {name, arguments})"
        raw_calls = [{"name": args.get("name"), "arguments": args.get("arguments")}]
    if isinstance(raw_calls, str):
        try:
            raw_calls = json.loads(raw_calls)
        except json.JSONDecodeError as e:
            return [], f"tool_call 'calls' is not valid JSON: {e}"
    if isinstance(raw_calls, dict):
        raw_calls = [raw_calls]
    if not isinstance(raw_calls, list) or not raw_calls:
        return [], "tool_call 'calls' must be a non-empty array of {name, arguments}"
    entries = []
    for position, raw in enumerate(raw_calls):
        if not isinstance(raw, dict):
            return [], f"tool_call calls[{position}] must be an object with 'name' and 'arguments'"
        name = str(raw.get("name") or "").strip()
        if not name:
            return [], f"tool_call calls[{position}] requires a 'name'"
        if name in BRIDGE_TOOL_NAMES:
            return [], f"tool_call cannot invoke '{name}' (it is itself a bridge tool)"
        raw_args = raw.get("arguments")
        if raw_args is None or (isinstance(raw_args, str) and not raw_args.strip()):
            raw_args = {}
        if isinstance(raw_args, str):
            try:
                raw_args = json.loads(raw_args)
            except json.JSONDecodeError as e:
                return [], f"tool_call calls[{position}].arguments is not valid JSON: {e}"
        if not isinstance(raw_args, dict):
            return [], f"tool_call calls[{position}].arguments must be an object"
        entries.append({"name": name, "arguments": raw_args})
    return entries, None


def local_batch_error(entries):
    return f"tool_call takes exactly one entry for local tools; you sent {len(entries)}."
'''


def git_show(rel):
    """(text, where) of a file at the pinned commit, or (None, why)."""
    tree = os.environ.get("HERMES_SRC_TREE")
    if tree and os.path.isfile(os.path.join(tree, rel)):
        return open(os.path.join(tree, rel), encoding="utf-8").read(), "tree " + tree
    m = re.search(r"--commit ([0-9a-f]{40})", open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())
    repo = os.environ.get("HERMES_SRC_REPO", "/mnt/nvme/bridgeai-build/hermes-src")
    if not m or not os.path.isdir(repo):
        return None, "no Hermes source here"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(["git", "-C", repo, "show", f"{m.group(1)}:{rel}"], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        return None, f"commit {m.group(1)[:9]} not in {repo}"
    return r.stdout, f"pinned {m.group(1)[:9]} from {repo}"


def run_patch(p, target):
    return subprocess.run([sys.executable, "-I", p, target], capture_output=True, text=True)


# ---------------------------------------------------------------- the patch itself
src, where = git_show("agent/tool_executor.py")
real = src is not None
if not real:
    print(f"note: {where}: the stand-ins with the anchors are used instead of the pinned files")
    src = STANDIN_EXECUTOR
path = os.path.join(tmp, "tool_executor.py")
open(path, "w", encoding="utf-8").write(src)
rd = run_patch(DEGRADED, path)
check("degraded_tool_guard applies first (same file, Dockerfile order)", rd.returncode == 0, rd.stdout + rd.stderr)
r1 = run_patch(PATCH, path)
check(f"the patch applies to the {'pinned file (' + where + ')' if real else 'stand-in'}", r1.returncode == 0 and "applied" in r1.stdout, r1.stdout + r1.stderr)
patched = open(path, encoding="utf-8").read()
check("the patched module compiles", compile(patched, path, "exec") is not None)
check("helper and branch are there once each", patched.count("def _aibridge_tool_call_direct(") == 1
      and patched.count("_direct = _aibridge_tool_call_direct(agent, function_args)") == 1)
check("no temp file is left beside the patched file", sorted(os.listdir(tmp)) == ["tool_executor.py"], os.listdir(tmp))
r2 = run_patch(PATCH, path)
check("a second run makes no second edit", r2.returncode == 0 and "already applied" in r2.stdout and open(path, encoding="utf-8").read() == patched)
bad = os.path.join(tmp, "bad.py")
text = src.replace("        if err or not underlying:\n            return function_name, function_args, None\n", "        if err:\n            return function_name, function_args, None\n")
open(bad, "w", encoding="utf-8").write(text)
rb = run_patch(PATCH, bad)
check("a Hermes without the failed-resolve branch fails the build loudly, file untouched",
      rb.returncode != 0 and "expected 1 match, found 0" in (rb.stdout + rb.stderr) and open(bad, encoding="utf-8").read() == text, rb.stderr)
os.remove(bad)

# ---------------------------------------------------------------- the real resolve path of tools/ (or its stand-in)
ts_src, _ = git_show("tools/tool_search.py")
val_src, _ = git_show("tools/tool_search_validation.py")


def take(source, names):
    tree = ast.parse(source)
    return [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names]


resolve_nodes = take(ts_src, {"resolve_underlying_call"}) if ts_src else take(STANDIN_RESOLVE, {"resolve_underlying_call"})
norm_nodes = (take(val_src, {"normalize_tool_call_entries", "local_batch_error"}) if val_src
              else take(STANDIN_NORMALIZE, {"normalize_tool_call_entries", "local_batch_error"}))
check("the upstream resolve and normalize functions are found", len(resolve_nodes) == 1 and len(norm_nodes) == 2)

DEFERRED = {"image_generate", "todo_list", "delegate_task"}
UPSTREAM_DIRECT_ERR = "'{}' is a directly-listed tool, not a deferred one. Call it directly instead of via tool_call."


def stub(name, **attrs):
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod
    return mod


for pkg in ("tools", "agent", "tools.connectors"):
    stub(pkg).__path__ = []
ts = stub("tools.tool_search", json=json, _ECHO_ARGS_MAX_CHARS=1500, TOOL_CALL_NAME="tool_call", BRIDGE_TOOL_NAMES=frozenset({"tool_call", "tool_search", "tool_describe"}),
          CONNECTOR_BATCH_SENTINEL="__connector_batch__", is_connector_name=lambda n: str(n).startswith("connectors__"),
          session_unavailable_error=lambda name, names: None if names is None or name in set(names) else f"'{name}' is not available",
          is_deferrable_tool_name=lambda name, defer=None: name in DEFERRED,
          not_deferrable_error=lambda name, names=None: UPSTREAM_DIRECT_ERR.format(name),
          load_config_readonly=lambda: types.SimpleNamespace(effective_defer_tools=frozenset(DEFERRED)),
          scope_block_reason=lambda name: f"'{name}' is out of scope", validate_deferred_call_args=lambda name, args: None)
sys.modules["tools"].tool_search = ts
exec(compile(ast.Module(body=norm_nodes + resolve_nodes, type_ignores=[]), "tools/tool_search.py", "exec",
             flags=__future__.annotations.compiler_flag, dont_inherit=True), ts.__dict__)
stub("model_tools", _LEGACY_TOOL_ALIASES={})

# ---------------------------------------------------------------- the real patched executor functions
wanted = {"_unwrap_tool_search_call", "_aibridge_tool_call_direct", "_parse_tool_call", "_parse_tool_arguments", "_canonical_tool_name",
          "_ParsedCall", "_dispatch_authorized_once"}
nodes = take(patched, wanted)
check("the patched functions are found in the patched file", {n.name for n in nodes} == wanted, {n.name for n in nodes})
hook_seen, approval_seen, degraded_seen, guard_seen, hosted_seen = [], [], [], [], []


@contextlib.contextmanager
def cm(*a, **k):
    yield set()


stub("tools.hosted_tool_policy", hosted_tool_refusal=lambda name: hosted_seen.append(name))
stub("agent.terminal_approval_batch", prepare_current_terminal=lambda ref: approval_seen.append(ref.name))
stub("agent.tool_progress_relay", bound_tool_progress=cm)
stub("tools.connectors.data_use", collect_data_use=cm)
stub("tools.mcp_elicitation_form", bound_form_asker=cm)
import logging  # noqa: E402

ns = {"os": os, "json": json, "logger": logging.getLogger("tcd-selftest"), "dataclass": dataclass, "Any": Any, "Optional": Optional,
      "_tool_search_scoped_names": lambda agent: frozenset(DEFERRED),
      "_context_pruned_argument_paths": lambda n, a: [], "_PRUNED_TOOL_ARGUMENTS_ERROR": "pruned", "_PRUNED_TOOL_ARGUMENTS_MESSAGE": "pruned",
      "_begin_tool_execution": lambda *a: None, "_run_with_activity_heartbeat": lambda agent, name, fn: fn(),
      "_pre_tool_block": lambda agent, ref: (hook_seen.append(ref.name), (None, ref.args))[1],
      "_aibridge_degraded": lambda agent, name, args: (degraded_seen.append(name), (None, args))[1],
      "_blocked_tool_result": lambda agent, ref, block_body, block_error_type, guardrail_decision:
          json.dumps({"blocked": block_error_type, **(block_body or {})})}
exec(compile(ast.Module(body=nodes, type_ignores=[]), path, "exec", flags=__future__.annotations.compiler_flag, dont_inherit=True), ns)


class Agent:
    def __init__(self, names):
        self.valid_tool_names = set(names)
        self._tool_guardrails = types.SimpleNamespace(
            before_call=lambda name, args: (guard_seen.append(name), types.SimpleNamespace(allows_execution=True))[1])
        self.tool_progress_callback = self.clarify_callback = None
        self._turns_since_memory = self._iters_since_skill = 0


SESSION = {"terminal", "execute_code", "browser_exec", "memory", "tool_call", "tool_search", "tool_describe"}


def tc(name, args):
    return types.SimpleNamespace(id="c1", function=types.SimpleNamespace(name=name, arguments=json.dumps(args)))


def parse(args, names=SESSION, name="tool_call"):
    pc = ns["_parse_tool_call"](Agent(names), tc(name, args))
    return pc.name, pc.args, pc.scope_block


CMD = {"command": "gateway image 'red lighthouse'"}
check("tool_call for terminal (batch shape) runs terminal with the same arguments",
      parse({"calls": [{"name": "terminal", "arguments": CMD}]}) == ("terminal", CMD, None), parse({"calls": [{"name": "terminal", "arguments": CMD}]}))
check("tool_call for terminal (legacy single shape, arguments as a JSON string) runs terminal",
      parse({"name": "terminal", "arguments": json.dumps(CMD)}) == ("terminal", CMD, None))
check("a direct terminal call is unchanged", parse(CMD, name="terminal") == ("terminal", CMD, None))
check("a deferred tool still unwraps the upstream way", parse({"calls": [{"name": "image_generate", "arguments": {"prompt": "x"}}]})
      == ("image_generate", {"prompt": "x"}, None))
# Upstream's answer is kept: these stay the wrapper, and model_tools' bridge branch returns its one-line error.
keep = {
    "a core tool this session does not list": ({"calls": [{"name": "terminal", "arguments": CMD}]}, SESSION - {"terminal"}),
    "an unknown name": ({"calls": [{"name": "termnal", "arguments": CMD}]}, SESSION),
    "two local entries": ({"calls": [{"name": "terminal", "arguments": CMD}, {"name": "execute_code", "arguments": {"code": "1"}}]}, SESSION),
    "a bridge tool inside the wrapper": ({"calls": [{"name": "tool_search", "arguments": {"query": "x"}}]}, SESSION),
    "a malformed call": ({"calls": "not json"}, SESSION),
}
for what, (args, names) in keep.items():
    got = parse(args, names)
    check(f"upstream path kept: {what}", got[0] == "tool_call" and got[2] is None, got)
r, _, err = ts.resolve_underlying_call({"calls": [{"name": "terminal", "arguments": CMD}]})
check("upstream resolve still refuses terminal with the one-line 'call it directly' error (model_tools path, untouched)",
      r is None and "Call it directly instead of via tool_call" in err, err)

# ---------------------------------------------------------------- the same guards as a direct call
for label, call in (("wrapped", tc("tool_call", {"calls": [{"name": "terminal", "arguments": CMD}]})), ("direct", tc("terminal", CMD))):
    for lst in (hook_seen, approval_seen, degraded_seen, guard_seen, hosted_seen):
        lst.clear()
    pc = ns["_parse_tool_call"](Agent(SESSION), call)
    ref = types.SimpleNamespace(name=pc.name, args=pc.args, call_id="c1", task_id="t1", trace=[])
    ran = []
    state = types.SimpleNamespace(args=pc.args, blocked=False, data_use=None)
    os.environ["AIBRIDGE_DEGRADED_GUARD"] = "1"
    ns["_dispatch_authorized_once"](Agent(SESSION), state, ref, execute=lambda a: ran.append(a) or "RAN", scope_block=pc.scope_block,
                                    display_index=None, begin_execution=None, authorization_gate=None)
    os.environ.pop("AIBRIDGE_DEGRADED_GUARD", None)
    if real:
        check(f"{label}: hosted policy, pre_tool_call hook, degraded guard, guardrails and terminal approval all see 'terminal'",
              (hosted_seen, hook_seen, degraded_seen, guard_seen, approval_seen) == (["terminal"],) * 5,
              (hosted_seen, hook_seen, degraded_seen, guard_seen, approval_seen))
    else:
        check(f"{label}: the pre_tool_call hook sees 'terminal'", hook_seen == ["terminal"], hook_seen)
    check(f"{label}: the tool runs once with the model's arguments", ran == [CMD], ran)

print("tool_call_direct selftest: " + ("FAILED: " + "; ".join(fails) if fails else "all ok"))
sys.exit(1 if fails else 0)
