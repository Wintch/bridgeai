#!/usr/bin/env python3
"""Patch Hermes so the `transform_llm_output` hook says when the turn it fires for is a detached fork of the person's agent.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: fork_hook_origin.py <agent/turn_finalizer.py>

Why (hernik, 2026-12-04 13:00 ART): after the person's turn, Hermes ran its automatic memory review on a fork of the agent
(`build_cache_parity_fork`: `_persist_disabled = True`, `_turn_origin = "background_review"`, and the SAME session id and platform
as the person's turn). The fork's English summary went through `apply_llm_output_transform`, which fires the hook with a payload of
response_text, session_id, model, platform and turn_id only, so aibridge-jobs could not tell it from a reply to the person: it counted
a false `wrong_lang`, kept "en" as the slip to correct on the person's next turn, could acknowledge a pending job notice into a reply
nobody reads (the person never sees it), and could trip the work guard. `/btw` runs on the same kind of fork (`turn_origin`
"side_question").

The patch adds two keys to that payload: `detached` (the agent's `_persist_disabled`) and `turn_origin` ("" for a normal turn).
Only our aibridge-jobs plugin registers this hook and it takes **kwargs; a Hermes without this patch passes neither key and the plugin then
treats every turn as the person's, as before. Hermes v0.23.5 and v1.0.0 have the same two payload lines.

Write-safe: the new text is computed before the file is written, through a temp file in the same directory + os.replace.
The replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build loudly.
Re-running on an already-patched file is a no-op.
"""
import os
import sys
import tempfile

MARK = "# aibridge-patch: fork_hook_origin"

OLD = (
    '    payload = dict(response_text=final_response, session_id=agent.session_id or "", model=agent.model,\n'
    '                   platform=platform, turn_id=turn_id)  # turn_id: per-turn identity for the hook callback gate\n'
)
NEW = (
    '    payload = dict(response_text=final_response, session_id=agent.session_id or "", model=agent.model,\n'
    '                   platform=platform, turn_id=turn_id,  # turn_id: per-turn identity for the hook callback gate\n'
    '                   detached=bool(getattr(agent, "_persist_disabled", False)),  ' + MARK + '\n'
    '                   turn_origin=str(getattr(agent, "_turn_origin", None) or ""))\n'
)


def patch(src: str) -> str:
    n = src.count(OLD)
    if n != 1:
        sys.exit(f"patch failed: transform_llm_output payload: expected 1 match, found {n}")
    return src.replace(OLD, NEW, 1)


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: fork_hook_origin.py <agent/turn_finalizer.py>")
    path = sys.argv[1]
    with open(path) as f:
        src = f.read()
    if MARK in src:
        print("already patched")
        return
    out = patch(src)                      # every anchor checked before anything is written
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(out)
        os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    print("patched", path)


if __name__ == "__main__":
    main()
