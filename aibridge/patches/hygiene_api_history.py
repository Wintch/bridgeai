#!/usr/bin/env python3
"""Patch Hermes so session hygiene does not size a transcript the model will not receive, and a failed turn keeps the real token count.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit, after hygiene_estimate (either order gives the
same file: the two edits in run_turn_hygiene.py sit on both sides of the same upstream line).
Usage: hygiene_api_history.py <path to gateway/run_turn_hygiene.py> <path to gateway/run_turn_persistence.py>

A. API turns that carry the client's own history.
   Before each turn the gateway runs session hygiene on the STORED transcript (`load_transcript`, run_turn_prepare.py) and may compress it.
   On an API-server turn whose request carries the conversation history (`api_execution` set with a non-None `history`), the agent does
   not get that transcript: `_load_turn_history` (run_turn_runner.py) hands it the client's list instead. So the hygiene sized rows the model
   never sees (the stored transcript keeps tool rows, reasoning and every older turn; the client's list is far shorter), the usage anchor,
   captured on the client's list, never matched the stored prefix, and a compression of the stored transcript (an auxiliary model call
   while the person waits) could not shrink the request either. Seen: a stored transcript estimated at ~5x the prompt the model received.
   Change, in `_hmwa_hygiene_plan`, right after its decision: when the runner will use the client's history (the same test the runner
   makes), a compression asked for by the TOKEN count is dropped, with one log line. The hard message limit (hygiene_hard_message_limit,
   default 5000 rows) still compresses: it bounds the stored rows that every turn loads, whatever the model receives. Turns without client
   history (Telegram, other platforms, API turns that ask for the stored history) are unchanged.
   The agent loop still compresses the client's list on its own real usage, as before.

B. A turn without a usage reading no longer wipes the count.
   After every turn `_hmwa_persist_turn_transcript` stored the agent's `last_prompt_tokens` on the session entry, also when the turn
   failed, was interrupted or got no usage (0, or the key missing), which erased the last real count and sent the next hygiene to the
   anchor or the rough estimate. Now 0, a missing value or any other value that is not a reading leaves the stored count as it is
   (`update_session` already skips None). A positive reading is stored as before, and -1 too: that is the agent compressor's
   "compressed this turn, no request since" mark, and storing it keeps the reset upstream relies on (the old, larger count must not survive
   a compression). The hygiene's own compression sets the live entry to 0 directly and is not affected.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build loudly. The
contract read at run time (`api_execution` in gateway/session_api_turn.py, the runner's use of `api['history']`) is checked too. Both new
files are compiled before either is written; writes go through a temp file in the same folder. Re-running is a no-op.
"""
import os
import sys
import tempfile

MARK = "# aibridge-patch: hygiene_api_history"

# ---------------------------------------------------------------- A: gateway/run_turn_hygiene.py
OLD_DECIDE = "        _needs_compress = _approx_tokens >= _compress_token_threshold or _msg_count >= hs.hard_msg_limit\n"
NEW_DECIDE = OLD_DECIDE + (
    "        _aibridge_client_history = None  " + MARK + "\n"
    "        with suppress(Exception):\n"
    "            from gateway.session_api_turn import api_execution as _aibridge_api_execution\n"
    "            _aibridge_api = _aibridge_api_execution.get()\n"
    "            if _aibridge_api is not None and _aibridge_api.get(\"history\") is not None:\n"
    "                _aibridge_client_history = _aibridge_api[\"history\"]\n"
    "        if _aibridge_client_history is not None and _needs_compress:\n"
    "            # The runner sends the API client's own history, not this stored transcript: its token count says nothing about\n"
    "            # the request and compressing it cannot shrink it. Only the hard message limit (a bound on the stored rows) stays.\n"
    "            if _msg_count < hs.hard_msg_limit:\n"
    "                logger.info(\n"
    "                    \"Session hygiene: %s stored messages, ~%s tokens (%s) not compressed: this API turn sends the \"\n"
    "                    \"client's own history (%s messages) instead\",\n"
    "                    _msg_count, f\"{_approx_tokens:,}\", _token_source, len(_aibridge_client_history),\n"
    "                )\n"
    "                _needs_compress = False\n"
    "            else:\n"
    "                _token_source += \"; over the message limit, the API client sends its own history\"\n"
)
HYGIENE_STEPS = ((OLD_DECIDE, NEW_DECIDE, "needs-compress decision of _hmwa_hygiene_plan"),)

# ---------------------------------------------------------------- B: gateway/run_turn_persistence.py
OLD_UPDATE = (
    "        await store.update_session(\n"
    "            session_entry.session_key, last_prompt_tokens=agent_result.get(\"last_prompt_tokens\", 0),\n"
)
NEW_UPDATE = (
    "        _aibridge_lpt = agent_result.get(\"last_prompt_tokens\")  " + MARK + "\n"
    "        if isinstance(_aibridge_lpt, bool) or not isinstance(_aibridge_lpt, (int, float)) or not (_aibridge_lpt > 0 or _aibridge_lpt == -1):\n"
    "            # no reading this turn (failed, interrupted, no usage): keep the last real count; -1 (compressed) still resets\n"
    "            _aibridge_lpt = None\n"
    "        await store.update_session(\n"
    "            session_entry.session_key, last_prompt_tokens=_aibridge_lpt,\n"
)
PERSIST_STEPS = ((OLD_UPDATE, NEW_UPDATE, "last_prompt_tokens update of _hmwa_persist_turn_transcript"),)

# ---------------------------------------------------------------- run-time contract read by A
CONTRACT = (
    ("session_api_turn.py", "api_execution: ContextVar[dict | None] = ContextVar('api_execution', default=None)\n",
     "the api_execution context variable"),
    ("run_turn_runner.py", "        if api is not None and api['history'] is not None:\n"
                           "            from gateway.run import _collect_history_media_paths\n"
                           "            history = api['history']\n",
     "the runner's use of the API client's history"),
)


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


def inside(new: str, fn: str, what: str) -> None:
    """The marker must sit inside method `fn` (between its def and the next method)."""
    start = new.index(f"def {fn}(")
    nxt = [i for i in (new.find("\n    async def ", start + 10), new.find("\n    def ", start + 10)) if i != -1]
    end = min(nxt) if nxt else len(new)
    if not start < new.index(MARK) < end:
        sys.exit(f"patch failed: {what}: the edit is no longer inside {fn}")


def patched(path: str, fn: str, steps) -> "str | None":
    """New text of `path`, or None when it already carries the marker."""
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        return None
    if f"def {fn}(" not in src:
        sys.exit(f"patch failed: {fn} is no longer in {os.path.basename(path)}")
    new = src
    for old, repl, what in steps:
        new = replace_once(new, old, repl, what)
    inside(new, fn, steps[0][2])
    compile(new, path, "exec")
    return new


def write(path: str, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix="." + os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(hygiene_path: str, persistence_path: str) -> None:
    gateway = os.path.dirname(os.path.abspath(hygiene_path))
    for name, text, what in CONTRACT:
        p = os.path.join(gateway, name)
        n = open(p, encoding="utf-8").read().count(text) if os.path.isfile(p) else 0
        if n != 1:
            sys.exit(f"patch failed: {what} ({name}): expected 1 match, found {n}")
    new_hygiene = patched(hygiene_path, "_hmwa_hygiene_plan", HYGIENE_STEPS)
    new_persist = patched(persistence_path, "_hmwa_persist_turn_transcript", PERSIST_STEPS)
    if new_hygiene is None and new_persist is None:
        print("hygiene_api_history: already applied")
        return
    for path, text in ((hygiene_path, new_hygiene), (persistence_path, new_persist)):
        if text is not None:
            write(path, text)
    print("hygiene_api_history: applied")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: hygiene_api_history.py <gateway/run_turn_hygiene.py> <gateway/run_turn_persistence.py>")
    main(sys.argv[1], sys.argv[2])
