#!/usr/bin/env python3
"""Talk with the operator through the ops bot (the same bot as the alerts), so the operator answers from Telegram.

  opschat.py send TEXT        (or the text on stdin) a message to the operator's chat; long text goes in parts
  opschat.py voice FILE [CAPTION]   an audio file (ogg/opus) as a voice note, e.g. TTS samples to choose by ear
  opschat.py read [--wait S]  the operator's new messages since the last read, waiting up to S seconds for one

Only messages from OPS_CHAT_ID are read; anything else sent to the bot is skipped (and never printed).
Voice notes are transcribed with `gateway transcribe --voice` (GPU host first, Groq if none answers); the audio is
deleted right after.
Nothing else polls this bot (notify.py only sends), so getUpdates here never conflicts.
"""
import json, os, subprocess, sys, tempfile, time, urllib.parse, urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
from notify import _conf  # noqa: E402

OFFSET = os.path.expanduser("~/.local/state/opschat_offset")
MAX_AUDIO = 20 * 1024 * 1024   # Telegram bots cannot download more than this anyway
HERE = os.path.dirname(os.path.abspath(__file__))
GATEWAY = os.path.join(HERE, "..", "gateway.py")
GW_CONF = os.path.join(HERE, "..", "gateways-user50", "gateways.json")   # the operator's own STT hosts
# Behind the credential proxy the file above points at a proxy only the main stack's agent can reach: ops/gateways_sync.py then keeps
# the real entries here for this host's tools, and moves it aside when the proxy is switched off
GW_HOST_CONF = os.path.join(HERE, "..", "credproxy", "host.gateways.json")


def gateway_env():
    """The environment of the gateway run on this host: the config with addresses it can reach, the known-problems file of the bot's."""
    return dict(os.environ, GATEWAYS_CONFIG=GW_HOST_CONF if os.path.exists(GW_HOST_CONF) else GW_CONF,
                FEATURE_STATUS=os.path.join(os.path.dirname(GW_CONF), "feature-status.json"))


def api(method, net=15, **params):
    url = f"https://api.telegram.org/bot{_conf()['OPS_BOT_TOKEN']}/{method}"
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(url, data=data, timeout=net) as r:
        return json.load(r)["result"]


def send(text):
    chat = _conf()["OPS_CHAT_ID"]
    while text:
        part, text = text[:4000], text[4000:]
        api("sendMessage", chat_id=chat, text=part, disable_web_page_preview="true")


def voice(path, caption=""):
    boundary = "----ops" + str(int(time.time() * 1000))
    parts = b""
    for k, v in (("chat_id", str(_conf()["OPS_CHAT_ID"])), ("caption", caption)):
        parts += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    parts += (f'--{boundary}\r\nContent-Disposition: form-data; name="voice"; filename="voice.ogg"\r\n'
              f"Content-Type: audio/ogg\r\n\r\n").encode() + open(path, "rb").read() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{_conf()['OPS_BOT_TOKEN']}/sendVoice", data=parts,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    urllib.request.urlopen(req, timeout=60).read()


def safe_transcribe(media):
    """Never raises: one audio that cannot be processed must not block every later read."""
    if media.get("file_size", 0) > MAX_AUDIO:
        return "(audio: too large, over 20 MB)"
    try:
        return transcribe(media["file_id"])
    except Exception as e:
        return f"(audio: could not be processed: {type(e).__name__})"


def transcribe(file_id):
    token = _conf()["OPS_BOT_TOKEN"]
    info = api("getFile", file_id=file_id)
    if info.get("file_size", 0) > MAX_AUDIO:
        return "(audio: too large, over 20 MB)"
    path = info["file_path"]
    with tempfile.TemporaryDirectory() as d:
        audio, out = os.path.join(d, "voice.ogg"), os.path.join(d, "voice.txt")
        with urllib.request.urlopen(f"https://api.telegram.org/file/bot{token}/{path}", timeout=60) as r, \
                open(audio, "wb") as f:
            size = 0
            while chunk := r.read(65536):
                size += len(chunk)
                if size > MAX_AUDIO:
                    return "(audio: too large, over 20 MB)"
                f.write(chunk)
        env = dict(gateway_env(), HERMES_HOME=os.path.join(HERE, ".."),   # its .env: Groq key
                   GATEWAY_LOG=os.path.expanduser("~/.local/state/opschat-gateway.jsonl"))
        r = subprocess.run([sys.executable, GATEWAY, "transcribe", audio, "--voice", "--out", out],
                           env=env, capture_output=True, text=True, timeout=200)
        if r.returncode:
            return f"(audio: could not be transcribed: {r.stderr.strip()[-200:]})"
        return open(out).read().strip() + f"  {r.stderr.strip()}"


def read(wait):
    chat = str(_conf()["OPS_CHAT_ID"])
    try:
        offset = int(open(OFFSET).read())
    except (OSError, ValueError):
        offset = 0
    deadline = time.time() + wait
    while True:
        left = max(0, int(deadline - time.time()))
        updates = api("getUpdates", net=min(left, 50) + 15, offset=offset, timeout=min(left, 50))
        got = []
        try:
            for u in updates:
                offset = u["update_id"] + 1
                m = u.get("message") or u.get("edited_message") or {}
                if str(m.get("chat", {}).get("id")) != chat:
                    continue
                t = time.strftime("%H:%M", time.localtime(m.get("date", 0)))
                if m.get("text"):
                    got.append(f"[{t}] {m['text']}")
                elif m.get("voice") or m.get("audio"):
                    got.append(f"[{t}] (audio) {safe_transcribe(m.get('voice') or m.get('audio'))}")
                else:
                    got.append(f"[{t}] (non-text message)")
        finally:   # whatever happens above, the offset moves past what was handled
            os.makedirs(os.path.dirname(OFFSET), exist_ok=True)
            tmp = OFFSET + ".tmp"
            with open(tmp, "w") as f:
                f.write(str(offset))
            os.replace(tmp, OFFSET)
        if got or time.time() >= deadline:
            print("\n".join(got) if got else "(no new messages)")
            return 0


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("send", "read", "voice"):
        sys.exit(__doc__)
    if sys.argv[1] == "voice":
        voice(sys.argv[2], " ".join(sys.argv[3:]))
        return 0
    if sys.argv[1] == "send":
        send(" ".join(sys.argv[2:]) if len(sys.argv) > 2 else sys.stdin.read())
        return 0
    wait = int(sys.argv[sys.argv.index("--wait") + 1]) if "--wait" in sys.argv else 0
    return read(wait)


if __name__ == "__main__":
    sys.exit(main())
