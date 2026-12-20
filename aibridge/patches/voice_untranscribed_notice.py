#!/usr/bin/env python3
"""Patch Hermes's gateway so that a voice message that could not be transcribed is told to the person, not passed over in silence.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: voice_untranscribed_notice.py <path to gateway/run_inbound_transcription.py>

Why: when every speech-to-text attempt fails, the model gets a neutral marker ("could not be transcribed automatically") in place
of the audio. A message that also had text was answered for its text alone, and the person was never told that the audio had not
been heard, so they took the answer as covering it. The marker now says so and what to do in that reply. It stays scoped to this
one message and names no setup step or provider: the marker is kept in history, and upstream's reason for a minimal one (a model
that keeps volunteering speech-to-text setup advice) still holds.

The replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build
loudly. Re-running on an already-patched file is a no-op.
"""
import sys

MARK = "# aibridge-patch: voice_untranscribed_notice"

OLD = '''        return f"[voice message could not be transcribed automatically; the audio is available at: {cls._agent_audio_path(path)}]"'''

NEW = '''        return ("[voice message could not be transcribed automatically: you have NOT heard it. "  # aibridge-patch: voice_untranscribed_notice
                "In this reply say, in the user's language, that you could not hear this audio and ask them to send it again or "
                "type it; answer any text they wrote, and never guess what the audio says. "
                f"The audio is available at: {cls._agent_audio_path(path)}]")'''


def write_atomic(path: str, text: str) -> None:
    """Write via a temp file in the same directory + os.replace, so a crash never leaves a half-written target."""
    import os
    import shutil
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


def main(path: str) -> None:
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("already patched, nothing to do")
        return
    n = src.count(OLD)
    if n != 1:
        sys.exit(f"patch failed: untranscribed audio note: expected 1 match, found {n}")
    write_atomic(path, src.replace(OLD, NEW, 1))
    print("patched", path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
