#!/usr/bin/env python3
"""Patch Hermes's gateway so a MEDIA directive for a file already delivered earlier in the conversation is not sent again.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit, after media_missing_notice.py.
Usage: media_resend_dedupe.py <path to gateway/platforms/base.py>

Why: a bot made a batch of pictures and, while summing up, its replies repeated the MEDIA lines of pictures it had
already sent: single replies carried up to 10 MEDIA lines, all of them already delivered.
Hermes delivers any MEDIA file of /workdir younger than its trust window, so the person got the whole batch again. Hermes already
builds the list of media delivered in the earlier turns of the session (`_history_media_paths_for_session`: MEDIA tags and image
payloads, the current turn left out, "so an echoed old tag isn't re-sent"), but `_extract_response_content` only applies it to bare local
file paths. Here it is applied to the MEDIA directives too. A person who asks for the file again ("again", "resend", "send it back",
and the same in every installed language: locales/<tag>/patches.media_resend_dedupe.data.json, read at run time) gets it: the dedupe
is skipped for that turn. Only files older than
the person's message are held back (a steer message splits a turn in the transcript, and a new picture may reuse an old name), and a
reply made only of old MEDIA lines goes out whole (a resend asked by voice or with a plain "yes" is not seen by the text check; upstream
dropped this dedupe because it swallowed asked-for resends). Suppressions are logged (counts only); nothing is added to the text.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build
loudly. Re-running on an already-patched file is a no-op.
"""
import os
import sys

L = None   # this patch hands the language packs no text of its own; the patched Hermes loads aibridge_lang.py itself (HELPER)
MARK = "# aibridge-patch: media_resend_dedupe"


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


HELPER = '''_RESEND_ASKED_WORDS = ["again", "resend", "send (it|them) back"]  # aibridge-patch: media_resend_dedupe
_RESEND_ASKED_RE = []   # the compiled words of every language, built at first use


def _resend_asked_re():  # aibridge-patch: media_resend_dedupe
    """The words that ask for a file again: English here, the other languages' in their packs (only English without them)."""
    if not _RESEND_ASKED_RE:
        words = list(_RESEND_ASKED_WORDS)
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("aibridge_lang", os.environ.get("AIBRIDGE_LANG_MODULE") or "/usr/local/lib/aibridge/aibridge_lang.py")
            L = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(L)
            words += [w for w in L.words("patches.media_resend_dedupe", "resend") if w]
            re.compile("|".join(words))
        except Exception:
            words = list(_RESEND_ASKED_WORDS)
        _RESEND_ASKED_RE.append(re.compile("(" + "|".join(words) + ")", re.IGNORECASE))
    return _RESEND_ASKED_RE[0]


def _asks_resend(event) -> bool:  # aibridge-patch: media_resend_dedupe
    """True when the person's message asks for something to be sent again: then nothing already delivered is held back."""
    text = getattr(event, "text", None) or getattr(getattr(event, "message", None), "text", None) or ""
    return bool(_resend_asked_re().search(str(text)))


'''


def write_atomic(path: str, data: str) -> None:
    """Write via a temp file in the same directory + os.replace, so a crash never leaves a half-written target."""
    tmp = path + ".tmp-media_resend_dedupe"
    with open(tmp, "w") as f:
        f.write(data)
    os.replace(tmp, path)


def main(path: str) -> None:
    src = open(path).read()
    if MARK in src:
        print("already patched, nothing to do")
        return
    if "# aibridge-patch: media_missing_notice" not in src:
        sys.exit("patch failed: media_missing_notice must be applied first (this patch sits right after its notice)")
    src = replace_once(src, "def should_send_media_as_audio(platform, ext: str, is_voice: bool = False) -> bool:",
                       HELPER + "def should_send_media_as_audio(platform, ext: str, is_voice: bool = False) -> bool:",
                       "helper insertion point")
    src = replace_once(
        src,
        """        history = (await self._bounded_history_media_paths_for_session(session_key)
                   if local_files else None)
""",
        """        history = (await self._bounded_history_media_paths_for_session(session_key)
                   if (local_files or media_files) else None)  # aibridge-patch: media_resend_dedupe (MEDIA too)
        if history and media_files and not _asks_resend(event):
            # Only a file older than this turn counts: a steer message mid-run splits the turn in the transcript,
            # and a new picture may be written over an old name; both must still be sent.
            _ts = getattr(event, "timestamp", None)
            _since = _ts.timestamp() - 2 if _ts else None
            def _older_than_turn(p):
                try:
                    return _since is not None and os.stat(p).st_mtime < _since
                except OSError:
                    return False
            _again = [p for p, _ in media_files if p in history and _older_than_turn(p)]
            # Never empty a reply: a reply that is only old MEDIA lines (an answer to "can you send it again?" said by
            # voice, or a plain "yes") goes out as it is.
            if _again and (text_content or images or local_files or len(_again) < len(media_files)):
                logger.info("[%s] Suppressing %d MEDIA path(s) already delivered in this session (echoed by the model)",
                            self.name, len(_again))
                media_files = [(p, v) for p, v in media_files if p not in _again]
""",
        "history lookup in _extract_response_content")
    write_atomic(path, src)
    print("patched", path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
