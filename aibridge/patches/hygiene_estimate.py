#!/usr/bin/env python3
"""Patch Hermes so the gateway's session hygiene does not compress a conversation on a rough guess of its size.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: hygiene_estimate.py <path to gateway/run_turn_hygiene.py>

Why: before each turn `_hmwa_hygiene_plan` sizes the transcript from the provider-reported prompt count ("actual"), else the anchor stored
on the session ("anchored"), and only when both are missing from `estimate_messages_tokens_rough(history)` ("estimated"). It compresses at
0.85 x context_length (fixed in the code, no config key). The rough estimate charges every old reasoning block and every tool result in
full, so on a long conversation it runs several times above the real prompt: a session of a 128k-context model was compressed at far less
than its real size. Unlike the agent loop (which uses `charge_stale_thinking=False`, prefers the anchor and waits for one request to show
real usage before it compresses), the hygiene path has no such wait, and a compression there happens while the person waits.

What changes, only for the "estimated" source:
1. the estimate is taken with `charge_stale_thinking=False` (stale reasoning does not travel on the wire, as the agent loop assumes);
2. it compresses on that estimate only when the estimate itself reaches the FULL context_length, not 0.85 x. Below that, the agent's own
   preflight and its overflow handling decide, with real numbers.
Unchanged: the 0.85 x threshold for "actual" and "anchored" counts, the hard message-count limit (hygiene_hard_message_limit), the failure
cooldown and the in-flight check. The log line states the threshold really used.

Risk: a very long conversation with no real count (no usage reported yet, no anchor) is no longer compressed by hygiene until its
estimate reaches the whole window; the agent loop's own compression covers it from the first request that reports usage.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build loudly.
The new text is compiled before the file is written, and the write goes through a temp file in the same folder. Re-running is a no-op.
"""
import os
import sys
import tempfile

MARK = "# aibridge-patch: hygiene_estimate"

OLD_ESTIMATE = '                _approx_tokens, _token_source = estimate_messages_tokens_rough(history), "estimated"\n'
NEW_ESTIMATE = (
    '                _approx_tokens, _token_source = estimate_messages_tokens_rough(history, charge_stale_thinking=False), "estimated"  '
    + MARK + "\n"
)

OLD_DECIDE = "        _needs_compress = _approx_tokens >= _compress_token_threshold or _msg_count >= hs.hard_msg_limit\n"
NEW_DECIDE = (
    "        _aibridge_pct = hs.threshold_pct  " + MARK + "\n"
    '        if _token_source == "estimated":\n'
    "            # a guess compresses only when it alone fills the window; real counts keep the 0.85 threshold\n"
    "            _compress_token_threshold, _aibridge_pct = _hyg_context_length, 1.0\n"
    + OLD_DECIDE
)

OLD_LOG = '                int(hs.threshold_pct * 100), f"{_hyg_context_length:,}", f"{_compress_token_threshold:,}",\n'
NEW_LOG = '                int(_aibridge_pct * 100), f"{_hyg_context_length:,}", f"{_compress_token_threshold:,}",\n'

STEPS = (
    (OLD_ESTIMATE, NEW_ESTIMATE, "rough-estimate line of _hmwa_hygiene_plan"),
    (OLD_DECIDE, NEW_DECIDE, "needs-compress decision of _hmwa_hygiene_plan"),
    (OLD_LOG, NEW_LOG, "hygiene log line"),
)


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


def main(path: str) -> None:
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("hygiene_estimate: already applied")
        return
    if "def _hmwa_hygiene_plan(" not in src:
        sys.exit("patch failed: _hmwa_hygiene_plan is no longer in gateway/run_turn_hygiene.py")
    new = src
    for old, repl, what in STEPS:
        new = replace_once(new, old, repl, what)
    start = new.index("def _hmwa_hygiene_plan(")
    end = new.index("\n    async def ", start + 10)
    if not (start < new.index(MARK) < new.index("_aibridge_pct = hs.threshold_pct") < end):
        sys.exit("patch failed: the edits are no longer inside _hmwa_hygiene_plan")
    compile(new, path, "exec")
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".run_turn_hygiene.", suffix=".tmp")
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
    print("hygiene_estimate: applied")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: hygiene_estimate.py <gateway/run_turn_hygiene.py>")
    main(sys.argv[1])
