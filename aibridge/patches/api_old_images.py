#!/usr/bin/env python3
"""Patch Hermes so an image already sent earlier in a web chat never travels again: only the LAST user message keeps its inline
images; every earlier one becomes one short text line that names its file under /openwebui-uploads.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit, AFTER patches/api_max_request.py (it
anchors on that patch's MAX_REQUEST_BYTES line and reuses its translated 413).
Usage: api_old_images.py <gateway/platforms/api_server.py> <gateway/platforms/api_server_openai_routes.py>

Why: Open WebUI resends EVERY image of a chat, as base64, inside EVERY request (convert_url_images_to_base64 walks all messages).
A chat with 12 photos (83 MB of files, ~111 MB of base64) passed the 96 MB request cap, so each new message of that chat was
answered 413 before it reached the agent: 11 messages lost (2026-11-30). Raising the cap only moves the wall, and every old photo is
also re-sent to the model each turn.

Why here and not elsewhere: Open WebUI talks to this API server directly (OPENAI_API_BASE_URL=http://hermes:8642/v1, no router and
no nginx on that path), the same on cloud-direct, pinned and routed stacks; the router only sees Hermes's calls to the model, after
this. An Open WebUI filter would have to be installed into every stack's database by hand and runs where we cannot test it at
build time; nginx cannot rewrite a JSON body. This file is in the image, so every stack and guest gets it with the next image,
and the build fails loudly if Hermes changes the code it hooks.

What changes:
  1. the body-limit middleware lets POST .../v1/chat/completions arrive up to a TRANSPORT cap (AIBRIDGE_API_MAX_TRANSPORT_MB,
     default 256, never below the request cap); every other route keeps the request cap, also for a chunked body
     (aiohttp's per-request client_max_size);
  2. the Chat Completions handler, right after parsing, replaces each data: image of every message except the last user message
     with "[image sent earlier in this chat, not repeated here; the file is /openwebui-uploads/<id>_<name>]" (the file is found
     by size + sha256: Open WebUI builds the data URL from that very file), then applies the request cap (AIBRIDGE_API_MAX_REQUEST_MB)
     to what is left, with the person's-language 413 of api_max_request.py;
  3. the conversation fingerprint Open WebUI sessions are keyed by (system prompt + first user message) is computed from the first
     message as it came, so dropping its image does not start a new Hermes session.
http(s) image links and every text stay as they are. Logged: how many images and MB were dropped (counts only).

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build
loudly. Re-running on an already-patched file is a no-op.
"""
import sys

MARK = "# aibridge-patch: api_old_images"

# --- api_server.py ---------------------------------------------------------------------------------------------------------------
ANCHOR = "MAX_REQUEST_BYTES = _aibridge_max_request_bytes()\n"

HELPERS = ANCHOR + "\n\n" + MARK + '''
def _aibridge_transport_bytes() -> int:
    try:
        mb = float(os.environ.get("AIBRIDGE_API_MAX_TRANSPORT_MB", "256"))
    except ValueError:
        mb = 256.0
    return max(int(mb * 1_000_000), MAX_REQUEST_BYTES)


_AIBRIDGE_TRANSPORT_BYTES = _aibridge_transport_bytes()
_AIBRIDGE_UPLOADS = os.environ.get("AIBRIDGE_OWUI_UPLOADS", "/openwebui-uploads")
_aibridge_upload_sha: dict = {}          # path -> (size, mtime_ns, sha256 hex) of files already hashed


def _aibridge_body_cap(request) -> int:
    """Chat Completions may arrive up to the transport cap: its old images are dropped before the request cap applies."""
    if request.method == "POST" and request.path.rstrip("/").endswith("/v1/chat/completions"):
        return _AIBRIDGE_TRANSPORT_BYTES
    return MAX_REQUEST_BYTES


def _aibridge_upload_of(data: bytes):
    """The /openwebui-uploads file whose bytes are exactly `data` (Open WebUI reads that file to build the data URL), or None.
    Only files of the same size are hashed, each once per (size, mtime)."""
    try:
        entries = list(os.scandir(_AIBRIDGE_UPLOADS))
    except OSError:
        return None
    if len(_aibridge_upload_sha) > 4000:
        _aibridge_upload_sha.clear()
    digest = None
    for e in entries:
        try:
            if not e.is_file(follow_symlinks=False):
                continue
            st = e.stat(follow_symlinks=False)
        except OSError:
            continue
        if st.st_size != len(data):
            continue
        if digest is None:
            digest = hashlib.sha256(data).hexdigest()
        known = _aibridge_upload_sha.get(e.path)
        if known is None or known[:2] != (st.st_size, st.st_mtime_ns):
            try:
                with open(e.path, "rb") as f:
                    known = (st.st_size, st.st_mtime_ns, hashlib.sha256(f.read()).hexdigest())
            except OSError:
                continue
            _aibridge_upload_sha[e.path] = known
        if known[2] == digest:
            return e.path
    return None


def _aibridge_inline_image(part):
    """The data: URL of an inline image part, else None (text, http(s) links, anything odd)."""
    if not isinstance(part, dict) or str(part.get("type") or "").strip().lower() not in ("image_url", "input_image"):
        return None
    ref = part.get("image_url")
    url = ref.get("url") if isinstance(ref, dict) else ref
    if isinstance(url, str) and url.strip()[:11].lower() == "data:image/":
        return url
    return None


def _aibridge_drop_old_images(body):
    """Keep inline images only in the LAST user message; each earlier one becomes a short text line naming its file.
    Returns (bytes dropped, images dropped, the first user message's content as Hermes fingerprinted it before, or None when the
    first message was not changed)."""
    import base64
    msgs = body.get("messages") if isinstance(body, dict) else None
    if not isinstance(msgs, list):
        return 0, 0, None
    users = [i for i, m in enumerate(msgs) if isinstance(m, dict) and m.get("role") == "user"]
    if not users:
        return 0, 0, None
    first, last = users[0], users[-1]
    dropped = count = 0
    first_before = None
    for i, m in enumerate(msgs):
        if i == last or not isinstance(m, dict) or not isinstance(m.get("content"), list):
            continue
        if not any(_aibridge_inline_image(p) for p in m["content"]):
            continue
        if i == first:
            try:
                first_before = _normalize_multimodal_content(m["content"])
            except ValueError:
                continue                 # Hermes answers it with its own 400; leave it exactly as it came
        parts = []
        for part in m["content"]:
            url = _aibridge_inline_image(part)
            if url is None:
                parts.append(part)
                continue
            try:
                where = _aibridge_upload_of(base64.b64decode(url.split(",", 1)[1]))
            except Exception:
                where = None
            text = ("[image sent earlier in this chat, not repeated here; the file is " + where + "]" if where
                    else "[image sent earlier in this chat, not repeated here]")
            parts.append({"type": "text", "text": text})
            dropped += len(url) - len(text)
            count += 1
        m["content"] = parts
    return dropped, count, first_before
'''

OLD_MW = '''        """Reject overly large request bodies early based on Content-Length."""
        if request.method in {"POST", "PUT", "PATCH"}:
            cl = request.headers.get("Content-Length")
            if cl is not None:
                try:
                    if int(cl) > MAX_REQUEST_BYTES:
'''
NEW_MW = '''        """Reject overly large request bodies early based on Content-Length."""
        ''' + MARK + '''
        _cap = _aibridge_body_cap(request)
        with suppress(Exception):
            request._client_max_size = _cap      # aiohttp's own read cap for a chunked body; the app-wide one is the transport cap
        if request.method in {"POST", "PUT", "PATCH"}:
            cl = request.headers.get("Content-Length")
            if cl is not None:
                try:
                    if int(cl) > _cap:
'''

OLD_APP = "self._app = web.Application(middlewares=mws, client_max_size=MAX_REQUEST_BYTES)"
NEW_APP = "self._app = web.Application(middlewares=mws, client_max_size=_AIBRIDGE_TRANSPORT_BYTES)  " + MARK

# --- api_server_openai_routes.py: the Chat Completions handler -------------------------------------------------------------------
OLD_BODY = '''        try:
            body = await request.json()
        except Exception:
            return _error_response("Invalid JSON in request body", 400)
        from gateway.platforms.api_server import _request_relay_metadata
'''
NEW_BODY = '''        try:
            body = await request.json()
        except Exception:
            return _error_response("Invalid JSON in request body", 400)
        ''' + MARK + '''
        from gateway.platforms.api_server import MAX_REQUEST_BYTES, _aibridge_drop_old_images, _aibridge_too_large_response
        _aibridge_dropped, _aibridge_n, _aibridge_first_user = _aibridge_drop_old_images(body)
        _aibridge_size = len(await request.read()) - _aibridge_dropped     # aiohttp keeps the bytes it parsed: no second read
        with suppress(Exception):
            request._read_bytes = None   # the raw body (up to the transport cap) is not needed again; do not hold it for the whole turn
        if _aibridge_n:
            logger.info("aibridge: %d earlier inline image(s) not resent (%.1f MB); request now %.1f MB",
                        _aibridge_n, _aibridge_dropped / 1e6, _aibridge_size / 1e6)
        if _aibridge_size > MAX_REQUEST_BYTES:
            return _aibridge_too_large_response()
        from gateway.platforms.api_server import _request_relay_metadata
'''

OLD_FP = '''            first_user = next(
                (cm.get("content", "") for cm in conversation_messages if cm.get("role") == "user"), "")
'''
NEW_FP = '''            first_user = _aibridge_first_user if _aibridge_first_user is not None else next(  ''' + MARK + '''
                (cm.get("content", "") for cm in conversation_messages if cm.get("role") == "user"), "")
'''


def _apply(path, pairs):
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("already patched, nothing to do:", path)
        return
    for name, old, new in pairs:
        n = src.count(old)
        if n != 1:
            sys.exit(f"patch failed: {name}: expected 1 match, found {n}")
        src = src.replace(old, new, 1)
    open(path, "w", encoding="utf-8").write(src)
    print("patched:", path)


def main(server: str, routes: str) -> None:
    _apply(server, [("MAX_REQUEST_BYTES line of api_max_request.py (apply that patch first)", ANCHOR, HELPERS),
                    ("body-limit middleware", OLD_MW, NEW_MW), ("application client_max_size", OLD_APP, NEW_APP)])
    _apply(routes, [("chat completions body parse", OLD_BODY, NEW_BODY), ("conversation fingerprint", OLD_FP, NEW_FP)])


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
