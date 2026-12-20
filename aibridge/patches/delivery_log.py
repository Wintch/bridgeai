#!/usr/bin/env python3
"""Patch Hermes so every reply handed to Telegram leaves a "Sending response (...)" line in gateway.log.

Applied at image build time (see Dockerfile.hermes-agent), after the other patches of gateway/platforms/base.py (media_caption last).
Usage: delivery_log.py <path to gateway/platforms/base.py>

Why: ops/telemetry.py reports a reply that was ready and never sent ("response ready" with no "Sending response" after it). Hermes writes
that line only for the text send. A reply whose text rides a caption (auto-TTS, patches/media_caption.py) or that is only files went out
with no line at all, so it looked like a lost reply. The new lines carry what Hermes's own carries (a chat id, counts), never the text.
Where media_caption.py already logs its own "as a media caption" line, only the voice caption gets one here: one line per reply.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build loudly.
Re-running on an already-patched file is a no-op.
"""
import sys

MARK = "# aibridge-patch: delivery_log"

CAPTION_OLD = """                if text_content and not _tts_caption_delivered and not _media_caption_delivered:
                    await self._send_final_text(
"""
CAPTION_NEW = f"""                if _tts_caption_delivered or _media_caption_delivered:  {MARK}
                    logger.info("[%s] Sending response (as a caption) to %s", self.name, event.source.chat_id)
""" + CAPTION_OLD

FILES_OLD = """        images, media_files, local_files = extracted.images, extracted.media_files, extracted.local_files
        if images:
"""
FILES_NEW = f"""        images, media_files, local_files = extracted.images, extracted.media_files, extracted.local_files
        if not extracted.text_content and (images or media_files or local_files):  {MARK}
            logger.info("[%s] Sending response (files only: %d) to %s", self.name,
                        len(images) + len(media_files) + len(local_files), event.source.chat_id)
        if images:
"""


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


# media_caption.py's own line: with it, a media caption is already logged.
MEDIA_CAPTION_LINE = "Sending response (%d chars) as a media caption"


def main(path: str) -> None:
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("already patched, nothing to do")
        return
    new = CAPTION_NEW
    if MEDIA_CAPTION_LINE in src:
        new = new.replace("if _tts_caption_delivered or _media_caption_delivered:", "if _tts_caption_delivered:")
    src = replace_once(src, CAPTION_OLD, new, "reply as a caption")
    src = replace_once(src, FILES_OLD, FILES_NEW, "reply of files only")
    write_atomic(path, src)
    print("patched: delivery_log")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: delivery_log.py <path to gateway/platforms/base.py>")
    main(sys.argv[1])
