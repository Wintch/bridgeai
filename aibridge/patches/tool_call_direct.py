#!/usr/bin/env python3
"""Patch Hermes so a `tool_call` bridge call that names a tool already listed in the session runs that tool as a direct call.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: tool_call_direct.py <path to agent/tool_executor.py>

Why: with tool search on, rarely used tools sit behind the `tool_call` wrapper. A small local model driving the real prompt sent
`tool_call {"calls": [{"name": "terminal", ...}]}` in 2 of 4 sessions for a picture request; `terminal` is listed directly, so
`resolve_underlying_call` refused it ("'terminal' is a directly-listed tool, not a deferred one. Call it directly instead of via
tool_call.") and the step was lost. In one of those sessions the model then told the person a result it never got.

Where: `_unwrap_tool_search_call`, the one place where both executors (sequential and concurrent, via `_parse_tool_call`) peel the
wrapper so every later step sees the underlying tool. When upstream's resolve fails, this patch looks at the call once more: exactly
one entry, a local (non-connector, non-bridge) name, and that name is in the agent's own `valid_tool_names` (the tools array this
session sends to the model, the same list a direct call is checked against). Then it returns (name, arguments, no block), as the
unwrap does for a deferred tool. Everything after is the direct call's path, unchanged: the hosted-scope refusal, the plugin
pre_tool_call hooks, our degraded_tool_guard, the pruned-argument check, the guardrails, the terminal approval batch
(`prepare_current_terminal` keys on the parsed name) and the tool's own approval (tools/approval.py, inside the handler). The
transcript keeps the model's `tool_call` row and its id, as for any unwrapped call.

Anything else keeps upstream's answer: a name this session does not list (a stripped core tool, an unknown name), more than one
entry, a connector batch, a parse error. Callers outside the agent loop (execute_code RPC, the MCP bridge) still go through
model_tools' bridge branch and still get the one-line "call it directly" error; that costs a step but bypasses nothing.

The anchors must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build loudly. The
new text is compiled before the file is written, and the write goes through a temp file in the same folder. Re-running is a no-op.
"""
import os
import sys
import tempfile

MARK = "# aibridge-patch: tool_call_direct"

ANCHOR_DEF = "\ndef _unwrap_tool_search_call(\n"

HELPER = '''
def _aibridge_tool_call_direct(agent, function_args):  ''' + MARK + '''
    """(name, arguments) when a tool_call bridge call names ONE local tool that this session lists directly, else None."""
    try:
        from tools import tool_search as _ts
        entries, err = _ts.normalize_tool_call_entries(function_args if isinstance(function_args, dict) else {})
        if err or len(entries) != 1:
            return None
        name = entries[0]["name"]
        if name in _ts.BRIDGE_TOOL_NAMES or _ts.is_connector_name(name):
            return None
        if name not in (getattr(agent, "valid_tool_names", None) or ()):
            return None
        return name, entries[0]["arguments"]
    except Exception:
        return None

'''

OLD_RESOLVE = '''        underlying, underlying_args, err = _ts.resolve_underlying_call(function_args)
        if err or not underlying:
            return function_name, function_args, None
'''

NEW_RESOLVE = '''        underlying, underlying_args, err = _ts.resolve_underlying_call(function_args)
        if err or not underlying:
            _direct = _aibridge_tool_call_direct(agent, function_args)  ''' + MARK + '''
            if _direct is not None:
                return _direct[0], _direct[1], None
            return function_name, function_args, None
'''


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


def main(path: str) -> None:
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("tool_call_direct: already applied")
        return
    new = replace_once(src, ANCHOR_DEF, "\n" + HELPER + ANCHOR_DEF, "_unwrap_tool_search_call definition")
    new = replace_once(new, OLD_RESOLVE, NEW_RESOLVE, "failed-resolve branch in _unwrap_tool_search_call")
    start = new.index("def _unwrap_tool_search_call(")
    end = new.index("\ndef ", start + 10)
    if not (start < new.index("_direct = _aibridge_tool_call_direct(") < end):
        sys.exit("patch failed: the branch is no longer inside _unwrap_tool_search_call")
    compile(new, path, "exec")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".tool_executor.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new)
        os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    print("tool_call_direct: applied")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
