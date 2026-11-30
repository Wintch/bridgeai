#!/usr/bin/env python3
"""Patch Hermes so the API server's request cap is set by AIBRIDGE_API_MAX_REQUEST_MB (default 32) instead of a fixed 10 MB.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: api_max_request.py <path to gateway/platforms/api_server.py>

Why: the web chat (Open WebUI) sends an attached image inside the chat request as base64 (a third larger) together with the
whole conversation. A 7.2 MB photo became a 9.6 MB body plus the history and the API server answered "Request body too large"
(413) three times, although the file was already on disk under /openwebui-uploads. One constant feeds both the early
Content-Length check and aiohttp's client_max_size, so replacing that line is enough. A value that is not a number, or below 1, falls
back to the default.

The 413 itself is in the person's language and says what to do (2026-11-30: a web chat with 12 photos lost 11 messages behind an
English "Request body too large."; Open WebUI shows the error's message as is). The language is the person's /idioma pick
(/workdir/.prefs.json "lang"), else the stack's "lang" in gateways.json, else Spanish. Both places the middleware answers 413 (the
Content-Length check and aiohttp's own cap on a chunked body) use it.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build loudly.
Re-running on an already-patched file is a no-op.
"""
import sys

MARK = "# aibridge-patch: api_max_request"

OLD = "MAX_REQUEST_BYTES = 10_000_000  # 10 MB — accommodates long agent conversations with tool calls\n"

NEW = MARK + '''
def _aibridge_max_request_bytes():
    try:
        mb = float(os.environ.get("AIBRIDGE_API_MAX_REQUEST_MB", "32"))
    except ValueError:
        mb = 32.0
    return int((mb if mb >= 1 else 32.0) * 1_000_000)


MAX_REQUEST_BYTES = _aibridge_max_request_bytes()

_AIBRIDGE_TOO_LARGE = {
    "es": "Este mensaje no me llegó: el chat ya tiene demasiadas fotos o archivos para mandarlos juntos. Abrí un chat nuevo y "
          "escribime ahí (tus archivos quedan guardados); si son varias fotos, mandalas de a pocas.",
    "ru": "Это сообщение до меня не дошло: в этом чате уже слишком много фото или файлов, чтобы отправить их вместе. Откройте "
          "новый чат и напишите там (ваши файлы сохранятся); если фото много, отправляйте их по несколько.",
    "en": "This message did not reach me: this chat already has too many photos or files to send together. Open a new chat and "
          "write there (your files are kept); if there are many photos, send a few at a time.",
}


def _aibridge_lang() -> str:
    """The person's language for a message Hermes itself writes: /idioma (prefs "lang"), else the stack's "lang", else es."""
    for path in (os.environ.get("AIBRIDGE_PREFS", "/workdir/.prefs.json"),
                 os.environ.get("GATEWAYS_CONFIG", "/etc/aibridge/gateways.json")):
        try:
            with open(path, encoding="utf-8") as f:
                v = json.load(f).get("lang")
        except (OSError, ValueError, AttributeError):
            continue
        if v in _AIBRIDGE_TOO_LARGE:
            return v
    return "es"


def _aibridge_too_large_response():
    """The 413 the web chat shows the person: their language, and what to do about it."""
    return _error_response(_AIBRIDGE_TOO_LARGE[_aibridge_lang()], 413, code="body_too_large")
'''

OLD_413 = '_error_response("Request body too large.", 413, code="body_too_large")'
NEW_413 = "_aibridge_too_large_response()"


def main(path: str) -> None:
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("already patched, nothing to do")
        return
    n = src.count(OLD)
    if n != 1:
        sys.exit(f"patch failed: MAX_REQUEST_BYTES line: expected 1 match, found {n}")
    m = src.count(OLD_413)
    if m != 2:
        sys.exit(f"patch failed: the 413 answers: expected 2 matches, found {m}")
    open(path, "w", encoding="utf-8").write(src.replace(OLD, NEW, 1).replace(OLD_413, NEW_413))
    print("patched:", path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
