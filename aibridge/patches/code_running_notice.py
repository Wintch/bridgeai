#!/usr/bin/env python3
"""Patch Hermes so a person is told, BEFORE the limit, that an execute_code run is still going, and so a run cut by the limit
is reported to the model as cut.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: code_running_notice.py <path to agent/tool_executor.py>

Why (operator decision): an `execute_code` cell ran into its 300 s limit (code_execution.timeout), the kernel was
killed, and the reply came 431 s after the message with nothing said to the person meanwhile (Telegram). Hermes's own
"⏳ Working — N min" heartbeat (gateway/run_turn.py, HERMES_AGENT_NOTIFY_INTERVAL, default 180 s) is generic and only on chat
platforms; it does not say that the code can take up to the limit.

What it does, in `_run_with_activity_heartbeat` (agent/tool_executor.py: the one wrapper both executors, sequential and concurrent,
run every tool through, in the tool's worker thread):
  1. For `execute_code` only, a timer starts with the call. When the run is still going after CODE_NOTICE_S (75 s; the environment
     variable AIBRIDGE_CODE_NOTICE_S changes it, 0 turns it off) it sends ONE short line through the agent's status callback
     (`_emit_status_kind("lifecycle", ...)`, the path Hermes uses for its own lifecycle notes): "⏳ The code is still running (over
     1 min so far). It can take up to 5 min; ...", in the stack's display.language (the person's /settings language, set by
     start_hermes.sh; translated by the language packs, English when there is none). The limit is the stack's own
     code_execution.timeout. Nothing is sent when the call ended, was interrupted (/stop: the worker's interrupt bit), while an
     approval card of the session waits for the person (the card is the message they have; the code is waiting on them, not
     running), or when there is no limit or it is not above the threshold. The timer runs in a copy of the worker's
     context, so the language and the turn's scope are the call's own; any error in it is swallowed (a notice must never break a tool).
     Where it shows: Telegram (and other chat platforms) as a status bubble of this turn (gateway _status_callback_sync: only while
     the turn is current, never to a bot peer). The API front sends it as a `hermes.status` SSE event of a streamed reply, and
     patches/web_status_visible.py adds the frame Open WebUI shows as a status line. A non-streamed API call gets nothing.
  2. When an `execute_code` result says status "timeout" (session kernel or remote backend), a `person_note` field is added for the
     model: the run was STOPPED at the limit and did not finish; say so plainly, do not present partial output as the result, and use
     a background terminal job for longer work. Hermes's own "⏰ Cell timed out after 300s; ..." output stays as it is.

The anchor must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build loudly. The new
text is compiled before the file is written, and the write goes through a temp file in the same folder. Re-running is a no-op.
"""
import os
import sys
import tempfile

MARK = "# aibridge-patch: code_running_notice"

CODE_NOTICE_S = 75.0   # seconds of an execute_code run before the person is told it is still running (the limit is 300 s by default)

# The text the patched Hermes sends is marked here for the language packs (locales/README.md); it translates it at run time, in
# display.language. {after} and {limit} are whole minutes.
L = type("Marks", (), {"mark": staticmethod(lambda text: text)})
NOTICE = L.mark("⏳ The code is still running (over {after} min so far). It can take up to {limit} min; if it reaches that limit it is "
                "stopped and I will tell you.")

TIMEOUT_NOTE = ("This run was STOPPED at the execute_code time limit and did not finish. Say so plainly in your reply to the person: "
                "that the code was cut at the limit, and how far it got. Do not present partial output as the finished result. For "
                "work that needs longer, run it as a background terminal job (background=true, notify_on_complete=true) or split it.")

ANCHOR_DEF = "\ndef _run_with_activity_heartbeat(agent, function_name: str, fn):\n"

OLD_RUN = """    thread.start()
    try:
        return fn()
    finally:
        stop.set()
        thread.join(timeout=2.0)
"""

NEW_RUN = """    thread.start()
    _code_timer = _aibridge_code_notice_timer(agent, function_name)  """ + MARK + """
    try:
        _result = fn()
        if function_name == "execute_code":
            _result = _aibridge_code_timeout_note(_result)
        return _result
    finally:
        if _code_timer is not None:
            _code_timer.cancel()
        stop.set()
        thread.join(timeout=2.0)
"""

HELPER = '''
''' + MARK + '''
_AIBRIDGE_CODE_NOTICE_S = ''' + repr(CODE_NOTICE_S) + '''
_AIBRIDGE_CODE_NOTICE = ''' + repr(NOTICE) + '''
_AIBRIDGE_CODE_TIMEOUT_NOTE = ''' + repr(TIMEOUT_NOTE) + '''


def _aibridge_code_notice_timer(agent, function_name: str):
    """For execute_code: a started timer that tells the person ONCE that the code is still running, or None."""
    if function_name != "execute_code":
        return None
    try:
        after = float(os.environ.get("AIBRIDGE_CODE_NOTICE_S", _AIBRIDGE_CODE_NOTICE_S))
    except (TypeError, ValueError):
        after = _AIBRIDGE_CODE_NOTICE_S
    if not after > 0:
        return None
    import contextvars
    worker_tid = threading.current_thread().ident
    ctx = contextvars.copy_context()

    def _fire():
        try:
            from tools.interrupt import is_thread_interrupted
            if is_thread_interrupted(worker_tid):
                return
            try:
                # The code waits on the person's approval card (a command inside it needs their OK): the card already told
                # them; "still running" would be wrong (seen on a stack 2026-12-02: the cell sat on an unanswered card).
                from tools.approval_context import get_current_session_key
                from tools.approval import has_blocking_approval
                sk = get_current_session_key(default="")
                if sk and has_blocking_approval(sk):
                    return
            except Exception:
                pass
            try:
                from tools.code_execution_tool import DEFAULT_TIMEOUT, _load_config
                limit = float(_load_config().get("timeout", DEFAULT_TIMEOUT) or 0)
            except Exception:
                limit = 300.0
            if not limit > after:
                return   # no limit, or one that is not above the threshold: nothing worth saying
            minutes = {"after": max(1, int(after // 60)), "limit": max(1, int(round(limit / 60)))}
            try:
                from agent.i18n import get_language
                import importlib.util
                spec = importlib.util.spec_from_file_location("aibridge_lang", os.environ.get("AIBRIDGE_LANG_MODULE") or "/usr/local/lib/aibridge/aibridge_lang.py")
                L = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(L)
                text = L.tr(_AIBRIDGE_CODE_NOTICE, L.choose(str(get_language() or "en")), **minutes)
            except Exception:
                text = _AIBRIDGE_CODE_NOTICE.format(**minutes)   # no language packs: the English text
            agent._emit_status_kind("lifecycle", text, origin="aibridge_code_notice")
        except Exception:
            pass   # a notice must never break the tool

    timer = threading.Timer(after, lambda: ctx.run(_fire))
    timer.daemon = True
    timer.name = "aibridge-code-notice"
    timer.start()
    return timer


def _aibridge_code_timeout_note(result):
    """An execute_code result cut by the time limit, with a person_note for the model; anything else unchanged."""
    if not isinstance(result, str) or '"timeout"' not in result:
        return result
    try:
        data = json.loads(result)
    except Exception:
        return result
    if not isinstance(data, dict) or data.get("status") != "timeout" or "person_note" in data:
        return result
    data["person_note"] = _AIBRIDGE_CODE_TIMEOUT_NOTE
    return json.dumps(data, ensure_ascii=False)

'''


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


def main(path: str) -> None:
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("code_running_notice: already applied")
        return
    for name in ("import json\n", "import os\n", "import threading\n"):
        if name not in src:
            sys.exit(f"patch failed: agent/tool_executor.py no longer has {name.strip()!r}")
    new = replace_once(src, ANCHOR_DEF, "\n" + HELPER + ANCHOR_DEF, "_run_with_activity_heartbeat definition")
    start = new.index(ANCHOR_DEF)
    end = new.find("\ndef ", start + len(ANCHOR_DEF))
    end = len(new) if end < 0 else end
    body = new[start:end]
    if body.count(OLD_RUN) != 1:
        sys.exit("patch failed: run block of _run_with_activity_heartbeat: expected 1 match, found " + str(body.count(OLD_RUN)))
    new = new[:start] + body.replace(OLD_RUN, NEW_RUN, 1) + new[end:]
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
    print("code_running_notice: applied")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
