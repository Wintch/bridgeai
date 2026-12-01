#!/usr/bin/env python3
"""Patch Hermes so a tool call made by a fallback model is limited by that model's level (degraded mode, layer B).

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: degraded_tool_guard.py <path to agent/tool_executor.py>

Why: the pinned bots (disenador, marketing, novedades, tecnico) and the guest bypass the router, so when Hermes falls back to a model in
fallback_providers (Token Harbor free, the home Gemma) nothing limited what the tools could do. The rules live in /app/degraded_tool_guard.py
(the docstring there has the levels); this patch only calls it.

Where: `_dispatch_authorized_once` in agent/tool_executor.py, which Hermes documents as the one place every sequential, concurrent and
batched call reaches its executor (inline tools such as memory and delegate_task, memory providers, the context engine, the registry).
The call is already unwrapped from the tool_call bridge there (`_parse_tool_call`), and the agent in hand is the one whose model produced
the call (`agent.model`/`provider`/`base_url` are the fallback's while it answers; the next turn restores the primary). The check runs after
the hosted-scope refusal, the scope block and the plugin pre_tool_call hooks (so a hook that rewrites the arguments is checked on what will
really run) and before the pruned-argument check, the guardrails and the real dispatch. A refusal goes out as a normal blocked call
({"error": text}, error_type "aibridge_degraded", post_tool_call status "blocked").

Off unless AIBRIDGE_DEGRADED_GUARD (or AIBRIDGE_DEGRADED_STRICT) is set, read at every call: with the flag absent nothing changes.
If the rules file cannot be loaded or fails, a call made while Hermes is on a fallback route is refused (fail closed); on the primary it runs.

The anchors must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build loudly. The new
text is compiled before the file is written, and the write goes through a temp file in the same folder. Re-running is a no-op.
"""
import os
import sys
import tempfile

MARK = "# aibridge-patch: degraded_tool_guard"

ANCHOR_LOGGER = "\nlogger = logging.getLogger(__name__)\n"

HELPER = '''

_AIBRIDGE_DEGRADED_PATH = os.environ.get("AIBRIDGE_DEGRADED_GUARD_PATH", "/app/degraded_tool_guard.py")  ''' + MARK + '''
_aibridge_degraded_mod = []


def _aibridge_degraded(agent, name, args):
    """(block message or None, args) from /app/degraded_tool_guard.py; fail closed only while the agent is on a fallback route."""
    try:
        if not _aibridge_degraded_mod:
            import importlib.util
            spec = importlib.util.spec_from_file_location("aibridge_degraded_tool_guard", _AIBRIDGE_DEGRADED_PATH)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _aibridge_degraded_mod.append(mod)
        return _aibridge_degraded_mod[0].check(agent, name, args)
    except Exception:
        logger.warning("degraded_tool_guard: rules unavailable for %s", name, exc_info=True)
        if getattr(agent, "_fallback_activated", False):
            return ("🔒 No hice esto: usar " + str(name) + ". Contesta un modelo suplente y no se puede comprobar qué tiene permitido; "
                    "queda en pausa hasta que vuelva el modelo de siempre. Decíselo así a la persona."), args
        return None, args
'''

OLD_CALL = '''        block_message, ref.args = resolve() if authorization_gate is None else authorization_gate.run(resolve)
        state.args = ref.args
    block_body = None if block_message is None else {"error": block_message}
'''

NEW_CALL = '''        block_message, ref.args = resolve() if authorization_gate is None else authorization_gate.run(resolve)
        state.args = ref.args
    if block_message is None and (os.environ.get("AIBRIDGE_DEGRADED_GUARD") or os.environ.get("AIBRIDGE_DEGRADED_STRICT")):  ''' + MARK + '''
        block_message, ref.args = _aibridge_degraded(agent, ref.name, ref.args)
        state.args = ref.args
        if block_message is not None:
            block_error_type = "aibridge_degraded"
    block_body = None if block_message is None else {"error": block_message}
'''


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


def main(path: str) -> None:
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("degraded_tool_guard: already applied")
        return
    if "\nimport os\n" not in src or "\nimport logging\n" not in src:
        sys.exit("patch failed: agent/tool_executor.py no longer imports os and logging at module level")
    if "def _dispatch_authorized_once(" not in src:
        sys.exit("patch failed: _dispatch_authorized_once is no longer in agent/tool_executor.py")
    new = replace_once(src, ANCHOR_LOGGER, ANCHOR_LOGGER + HELPER, "module logger line")
    new = replace_once(new, OLD_CALL, NEW_CALL, "plugin pre-hook block in _dispatch_authorized_once")
    start = new.index("def _dispatch_authorized_once(")
    end = new.index("\ndef ", start + 10)
    if not (start < new.index("block_message, ref.args = _aibridge_degraded(") < end):
        sys.exit("patch failed: the call is no longer inside _dispatch_authorized_once")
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
    print("degraded_tool_guard: applied")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
