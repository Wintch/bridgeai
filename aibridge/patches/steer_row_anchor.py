#!/usr/bin/env python3
"""Patch Hermes so a message steered into a running turn is never overwritten by that turn's own request.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: steer_row_anchor.py <path to agent/turn_context.py> <path to agent/session_persistence.py>

Why: a steered message is stored as its own user row (display_kind "steer"). Hermes tracks "this turn's user row" by index, to write
the clean text, timestamp and platform message id over it (the persist override). After a mid-turn compaction the turn's own request
is restated under a "[STILL IN PROGRESS ...]" header, so the exact-text search of reanchor_current_turn_user_idx no longer matches and
falls back to the newest user row, which is the steered message: the database then held the steer marker in api_content next to the
text and time of the earlier question.

How: a steer row is never the anchor and never receives the override; the restated request is recognised as this turn's row; with a
steer newer than a candidate, that candidate is the fallback only when it still holds this turn's text as whole lines (else there is
no anchor, and nothing is overwritten): as a mere substring, a short request ("yes") was found inside an older message ("yesterday"),
which then took its text. A steer counts as a request for Hermes's compaction, so with one after the summary the request is not
restated and only older messages remain.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build loudly.
Both files are checked before either is written. Re-running on an already-patched file is a no-op.
"""
import os
import shutil
import sys

MARK = "# aibridge-patch: steer_row_anchor"

CONTEXT_EDITS = (
    ("anchor search setup",
     "    from session_rules.turns import user_originated_turn_view\n"
     "\n"
     "    fallback = -1\n",
     "    from session_rules.turns import user_originated_turn_view\n"
     "    from session_rules.turns import _content_text_for_contains  " + MARK + "\n"
     "    from agent.context_compressor import _INFLIGHT_TASK_REPLAY_HEADER, _restated_request_text\n"
     "\n"
     "    want = _restated_request_text(user_message)\n"
     "    steered = False  # a mid-turn steer row is newer than the rows still to be looked at\n"
     "    fallback = -1\n"),
    ("row filter",
     '        if not (isinstance(msg, dict) and msg.get("role") == "user"):\n'
     "            continue\n"
     "        # Typed synthetic current events keep their persistence anchor when raw\n",
     '        if not (isinstance(msg, dict) and msg.get("role") == "user"):\n'
     "            continue\n"
     '        if msg.get("display_kind") == "steer":  ' + MARK + "\n"
     "            steered = True\n"
     "            continue\n"
     "        # The turn's own request, restated after a compaction, is this turn's row.\n"
     '        if want and _INFLIGHT_TASK_REPLAY_HEADER in _content_text_for_contains(msg.get("content")):\n'
     '            restated = _restated_request_text(msg.get("content"))\n'
     '            if restated == want or restated.startswith(want + "\\n\\n"):\n'
     "                return i\n"
     "        # Typed synthetic current events keep their persistence anchor when raw\n"),
    ("fallback",
     "        if fallback < 0:\n"
     "            fallback = i\n"
     "    return fallback\n",
     '        if fallback < 0 and (not steered or (want and "\\n" + want + "\\n" in "\\n" + _content_text_for_contains('
     'msg.get("content")) + "\\n")):  ' + MARK + "\n"
     "            fallback = i\n"
     "    return fallback\n"),
)

PERSISTENCE_EDITS = (
    ("flush row override",
     '    if is_current_turn_user and role == "user":\n'
     "        content, api_content = durable_user_row_content(agent, msg, content, api_content)\n",
     '    if is_current_turn_user and role == "user" and msg.get("display_kind") != "steer":  ' + MARK + "\n"
     "        content, api_content = durable_user_row_content(agent, msg, content, api_content)\n"),
    ("in-place override",
     "        msg = messages[idx] if 0 <= idx < len(messages) else None\n"
     '        if not (isinstance(msg, dict) and msg.get("role") == "user"):\n'
     "            return\n",
     "        msg = messages[idx] if 0 <= idx < len(messages) else None\n"
     '        if not (isinstance(msg, dict) and msg.get("role") == "user") or msg.get("display_kind") == "steer":  ' + MARK + "\n"
     "            return\n"),
)

# Names the patched code relies on, in the files next to the patched ones (path relative to agent/).
NEEDS = (
    ("context_compressor.py", "\n_INFLIGHT_TASK_REPLAY_HEADER = ("),
    ("context_compressor.py", "\ndef _restated_request_text(content: Any) -> str:"),
    ("prompt_builder.py", '\nSTEER_DISPLAY_KIND = "steer"\n'),
    (os.path.join("..", "session_rules", "turns.py"), "\ndef _content_text_for_contains(content: Any) -> str:"),
)


def patched_text(path, edits):
    """The new text of ``path``, or None when it is already patched."""
    with open(path, encoding="utf-8") as f:
        src = f.read()
    if MARK in src:
        return None
    for what, old, new in edits:
        n = src.count(old)
        if n != 1:
            sys.exit(f"patch failed: {path}: {what}: expected 1 match, found {n}: review patches/steer_row_anchor.py")
        src = src.replace(old, new, 1)
    return src


def write_atomic(path, text):
    """Write via a temp file in the same directory + os.replace, so a crash never leaves a half-written target."""
    tmp = path + ".aibridge-tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def main(context_path, persistence_path):
    agent_dir = os.path.dirname(os.path.abspath(context_path))
    for name, needle in NEEDS:
        try:
            with open(os.path.join(agent_dir, name), encoding="utf-8") as f:
                found = needle in f.read()
        except OSError:
            found = False
        if not found:
            sys.exit(f"patch failed: {needle.strip()!r} not found in {name}: review patches/steer_row_anchor.py")
    todo = [(context_path, patched_text(context_path, CONTEXT_EDITS)),
            (persistence_path, patched_text(persistence_path, PERSISTENCE_EDITS))]
    for path, text in todo:
        if text is None:
            print(f"{path}: already patched")
            continue
        write_atomic(path, text)
        print(f"patched: {path}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
