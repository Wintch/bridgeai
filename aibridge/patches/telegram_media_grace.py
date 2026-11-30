#!/usr/bin/env python3
"""Patch Hermes's Telegram adapter so a photo (or any attachment) sent a few seconds after a text joins that text's turn.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: telegram_media_grace.py <path to plugins/platforms/telegram/adapter.py>

Why (chat review 2026-11-24): a person typed a request and sent the drawing it was about 2 s later; the bot answered the text alone
("¿qué dibujo?") and the picture became a second turn. Hermes already pairs a text with the attachment that follows it
(telegram_text_photo_pairing.py: the media handler claims the text batch still waiting to flush, and the image absorbs it), but
only while that text is still pending, and a short text flushes after 0.18 s ("feels instant"). A phone needs a second or more
to upload a photo after the text, so the pairing never had a chance.

What it does: a text-only batch (no media of its own) waits at least AIBRIDGE_TG_MEDIA_GRACE_S seconds (default 3.0, clamped to
0..6; 0 turns it off) before it flushes, instead of 0.18-0.24 s. An attachment from the same person in the same chat that arrives
in that window is claimed and absorbed by Hermes's own pairing code, unchanged: one turn with the text and the file. Every
other path is as upstream: a long or split text keeps its own longer delay when that is longer, commands are not batched,
a lone text simply starts ~3 s later. The cost is those seconds on a text-only Telegram turn; the web chat is not touched.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build loudly.
Re-running on an already-patched file is a no-op.
"""
import sys

MARK = "# aibridge-patch: telegram_media_grace"

ANCHOR = "    def _text_batch_delay_for(self, pending: Optional[MessageEvent]) -> float:\n"

NEW = (
    "    def _text_batch_delay_for(self, pending: Optional[MessageEvent]) -> float:\n"
    "        " + MARK + ": a text-only batch waits a few seconds for the attachment the person may send next\n"
    "        delay = self._aibridge_text_batch_delay_upstream(pending)\n"
    "        try:\n"
    "            grace = min(max(float(os.environ.get(\"AIBRIDGE_TG_MEDIA_GRACE_S\", \"3.0\")), 0.0), 6.0)\n"
    "        except ValueError:\n"
    "            grace = 3.0\n"
    "        if (pending is not None and grace > delay and getattr(pending, \"message_type\", None) == MessageType.TEXT\n"
    "                and not getattr(pending, \"media_urls\", None)):\n"
    "            return grace\n"
    "        return delay\n"
    "\n"
    "    def _aibridge_text_batch_delay_upstream(self, pending: Optional[MessageEvent]) -> float:\n"
)


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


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
    for need in ("\nimport os\n", "MessageType", "absorb_claimed_text", "wait_text_flush"):
        if need not in src:
            sys.exit(f"patch failed: {need.strip()!r} not in the adapter (the pairing this relies on changed)")
    src = replace_once(src, ANCHOR, NEW, "_text_batch_delay_for")
    write_atomic(path, src)
    print("patched", path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
