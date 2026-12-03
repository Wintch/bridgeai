#!/usr/bin/env python3
"""Patch Hermes so a status note of a streamed Chat Completions turn (for example "⏳ El código sigue corriendo…" of
code_running_notice.py) is SHOWN by the web chat (Open WebUI) while the turn runs, and kept out of the answer.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: web_status_visible.py <path to gateway/platforms/api_server_openai_routes.py>

Why: the API server sends the agent's status notes (`status_callback`: execute_code still running, provider wait, fallback switch)
only as a custom `event: hermes.status` SSE frame. Open WebUI (0.11.4, the stack's pinned image) reads only the `data:` line of each
frame and ignores the event name, and a `{"kind", "text"}` body has no `choices`, so it drops it: a web person saw nothing for minutes.

What Open WebUI does show (its source at v0.11.4): a streamed `data:` object with an `event` key is handed to the chat's event emitter
(backend/open_webui/utils/middleware.py:5112-5113) before the `choices` are read; with no `choices` the line ends there (:5226-5246),
so nothing reaches the answer text. An event `{"type": "status", "data": {"description", "done"}}` is pushed to the open tab and stored
in the message's `statusHistory` (socket/main.py:1166-1171, models/chats.py:1239-1261), a field the next request never carries
(utils/middleware.py:2221 MESSAGE_REPLAY_KEYS). The tab renders it as the status line above the reply, shimmering while done is false,
and hides the whole status block when the last status says hidden (src/lib/components/chat/Messages/ResponseMessage/StatusHistory.svelte,
ResponseMessage.svelte:697-699). Rejected: `delta.reasoning_content` (goes into the stored reply's reasoning item, mixed with the model's
own thinking) and a `<details>` block (inside the answer content itself).

What changes, ONLY in `_write_sse_chat_completion` (the streamed /v1/chat/completions writer; non-streamed calls, the Responses API and
every chat platform such as Telegram are untouched):
  1. after each `hermes.status` frame, which stays exactly as it was, one more frame `event: aibridge.status` whose data is
     `{"event": {"type": "status", "data": {"description": <note>, "done": false}}}`, when the note is one a messaging person would see:
     the gateway's own filter for chat platforms (`_prepare_gateway_status_message`, as a DM: drops auxiliary/compression noise and raw
     provider errors, redacts secrets) and, for a warning, the api_server `suppress_warning_notifications` setting. A strict OpenAI
     client ignores the unknown event name, as it already ignores hermes.status;
  2. if any such note was sent, one closing frame before the finish chunk (and before the error chunk of a crashed stream) with the
     last note, `done: true, hidden: true`: the status line goes away when the answer is complete, so a stale "still running" never
     stays above a finished reply.
AIBRIDGE_WEB_STATUS=0 turns it off. Any error in it is swallowed: a status line must never break a stream.

Each replacement must match exactly once inside `_write_sse_chat_completion`; anything else aborts, so a Hermes commit bump that changes
this code fails the build loudly. The new text is compiled before the file is written. Re-running is a no-op.
"""
import os
import sys
import tempfile

MARK = "# aibridge-patch: web_status_visible"

ANCHOR_DEF = "    async def _write_sse_chat_completion(\n"

OLD_START = """        content_sent = False
        try:
            await response.write(_sse_frame(_chunk({"role": "assistant"})))
"""
NEW_START = """        content_sent = False
        _web_last = None  """ + MARK + """
        try:
            await response.write(_sse_frame(_chunk({"role": "assistant"})))
"""

OLD_STATUS = """                elif isinstance(delta, tuple) and len(delta) == 2 and delta[0] == "__status__":
                    await response.write(_sse_frame(delta[1], event="hermes.status"))
"""
NEW_STATUS = """                elif isinstance(delta, tuple) and len(delta) == 2 and delta[0] == "__status__":
                    await response.write(_sse_frame(delta[1], event="hermes.status"))
                    _web_note = _aibridge_web_status(delta[1])  """ + MARK + """
                    if _web_note:
                        await response.write(_sse_frame(_aibridge_web_status_event(_web_note, False), event="aibridge.status"))
                        _web_last = _web_note
"""

OLD_FINISH = """            await response.write(_sse_frame(finish_chunk))
            await response.write(b"data: [DONE]\\n\\n")
"""
NEW_FINISH = """            if _web_last:  """ + MARK + """
                await response.write(_sse_frame(_aibridge_web_status_event(_web_last, True), event="aibridge.status"))
            await response.write(_sse_frame(finish_chunk))
            await response.write(b"data: [DONE]\\n\\n")
"""

OLD_CRASH = """            with suppress(Exception):
                await response.write(_sse_frame(_chunk({}, "error")))
"""
NEW_CRASH = """            with suppress(Exception):
                if _web_last:  """ + MARK + """
                    await response.write(_sse_frame(_aibridge_web_status_event(_web_last, True), event="aibridge.status"))
                await response.write(_sse_frame(_chunk({}, "error")))
"""

HELPER = '''

''' + MARK + '''
def _aibridge_web_status(payload):
    """The status line a web chat should show for one hermes.status payload ({"kind", "text"}), or None (filtered, off, or odd)."""
    try:
        import os as _os
        if _os.environ.get("AIBRIDGE_WEB_STATUS", "1").strip() == "0" or not isinstance(payload, dict):
            return None
        kind = str(payload.get("kind") or "")
        text = str(payload.get("text") or "").strip()
        if not text:
            return None
        # The filter the gateway applies before a chat platform shows a status (as a DM; "web" is not a raw-text surface).
        from gateway.run import _prepare_gateway_status_message
        shown = _prepare_gateway_status_message("web", kind, text, "dm")
        if not shown:
            return None
        if kind == "warn":
            from gateway.warning_notifications import warning_notifications_enabled
            if not warning_notifications_enabled("api_server"):
                return None
        return str(shown).strip()[:500] or None
    except Exception:
        return None


def _aibridge_web_status_event(note, done):
    """The `data:` body Open WebUI turns into a status line: an `event` key and no `choices` (nothing reaches the answer)."""
    data = {"description": note, "done": bool(done)}
    if done:
        data["hidden"] = True
    return {"event": {"type": "status", "data": data}}
'''


def main(path: str) -> None:
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("web_status_visible: already applied")
        return
    if src.count(ANCHOR_DEF) != 1:
        sys.exit(f"patch failed: _write_sse_chat_completion definition: expected 1 match, found {src.count(ANCHOR_DEF)}")
    start = src.index(ANCHOR_DEF)
    nxt = [i for i in (src.find("\n    async def ", start + len(ANCHOR_DEF)), src.find("\n    def ", start + len(ANCHOR_DEF))) if i >= 0]
    end = min(nxt) if nxt else len(src)
    body = src[start:end]
    for what, old, new in (("stream start", OLD_START, NEW_START), ("hermes.status frame", OLD_STATUS, NEW_STATUS),
                           ("finish chunk", OLD_FINISH, NEW_FINISH), ("crash error chunk", OLD_CRASH, NEW_CRASH)):
        n = body.count(old)
        if n != 1:
            sys.exit(f"patch failed: {what} of _write_sse_chat_completion: expected 1 match, found {n}")
        body = body.replace(old, new, 1)
    new_src = src[:start] + body + src[end:]
    new_src = new_src.rstrip("\n") + "\n" + HELPER
    compile(new_src, path, "exec")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".api_server_openai_routes.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new_src)
        os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    print("web_status_visible: applied")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
