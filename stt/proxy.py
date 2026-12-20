#!/usr/bin/env python3
"""
voice-proxy -- OpenAI-compatible speech to text AND text to speech in front of the home hosts, for Open WebUI's voice mode.

  POST /v1/audio/transcriptions   multipart: file, [language], [model, ignored]  ->  {"text": "..."} (X-Host says which host)
  POST /v1/audio/speech           json: input, [voice], [response_format]        ->  audio bytes (X-Voice says which voice)
  GET  /healthz

Open WebUI used to send the web user's audio straight to Groq (cloud, one key, no fallback: a dead key meant a 401 and
no voice). This tries the same hosts as `gateway transcribe`, in the order of the "stt" list of
/etc/aibridge/gateways.json (GPU first, the CPU container last), and never leaves home. No cloud step by design.
Speech: the "tts" hosts of the same file (GPU hosts). Speech NEVER runs on the VM's CPU: there is
no local Piper and no CPU Whisper any more, and a host flagged "slow" in the file is ignored. the local Piper took
~25 s for a Russian answer and its memory limit killed it, so the voice call "stayed thinking"; the GPU hosts answer in ~1 s.
With every GPU host down the call gets a clear 502, not a slow answer from a weak CPU.
Only open-webui reaches it, over the compose network (not published). Nothing is stored.

A host that does not answer the TCP connect within CONNECT_S is skipped for DOWN_FOR_S: a guest network's firewall DROPS
packets to hosts it may not reach (a plain request hangs for its whole timeout), and a sleeping GPU box does the same.

A GPU host may keep its speech services stopped and start one only when a job needs it (its gate, gpu-host/gate). An
entry of a stack's voice file may carry "gate": {"url", "token"} and "stack" (ops/gateways_sync.py writes them only when
the stack also has that host in its "gpu" list, so it already holds the token); the main stack's file, the one its bot
reads, has them once, as top-level "gates" {host: gate} and "stack". For such a host the proxy asks the gate to start the
service of that entry's port (POST /wake, GATE_S to answer), waits for its /healthz, does the job and closes it (POST
/done, also when the job failed). A gate that does not answer or refuses changes nothing: the service is tried directly,
then the next host. All the waking of one request shares WAKE_S seconds, and each gated host gets at least WAKE_MIN_S,
enough for a cold start. A service that was woken and did not get ready is remembered for 10 x DOWN_FOR_S: while another
host is left to go to, it is asked once instead of waited for, and used as soon as it answers. A host without a gate is
used as it is. The token is never logged or returned.

One-language people (one speaks only Russian, another only Spanish): STT_LANG fixes the language of every
transcription (no auto-detection to get wrong on a short clip) and TTS_VOICE the voice (a name the hosts know; a host
that lacks it picks a voice by the text's language). Both empty = auto, as for someone who uses all three languages.

Env: GATEWAYS_CONFIG (/etc/aibridge/gateways.json), PORT (8650), MAX_MB (100), CONNECT_S (3), DOWN_FOR_S (30),
FAST_S (60), TTS_S (40), WAKE_S (40), WAKE_MIN_S (20), GATE_S (30), STT_LANG (es|ru|en|empty), TTS_VOICE (e.g. ru_RU-ruslan-medium, or
empty).
"""
import http.client, json, os, re, time
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

CONF = os.environ.get("GATEWAYS_CONFIG", "/etc/aibridge/gateways.json")
PORT = int(os.environ.get("PORT", "8650"))
MAX_BYTES = int(os.environ.get("MAX_MB", "100")) * 1048576
CONNECT_S, DOWN_FOR_S = float(os.environ.get("CONNECT_S", "3")), int(os.environ.get("DOWN_FOR_S", "30"))
FAST_S, TTS_S = int(os.environ.get("FAST_S", "60")), int(os.environ.get("TTS_S", "40"))
WAKE_S, WAKE_MIN_S = float(os.environ.get("WAKE_S", "40")), float(os.environ.get("WAKE_MIN_S", "20"))   # a cold stt takes ~13 s, a GPU voice ~35 s
GATE_S = float(os.environ.get("GATE_S", "30"))   # for the answer to /wake (docker start); given up sooner, its lease is lost and stays open
POLL_S = 0.5   # between two /healthz asks while a woken service loads
LANGS = ("es", "ru", "en")
STT_LANG = os.environ.get("STT_LANG", "").strip().lower()
TTS_VOICE = os.environ.get("TTS_VOICE", "").strip()
_down = {}   # host or gate url -> time.time() until which it is skipped
_unready = {}   # service url -> time.time() until which it is not waited for: woken and waited for, it did not get ready


def hosts(kind):
    """The GPU hosts of this kind. A host flagged "slow" is a CPU box: ignored, whatever the file says."""
    try:
        cfg = json.load(open(CONF))
        found = [h for h in cfg.get(kind, []) if not h.get("slow")]
    except (OSError, ValueError):
        return []
    gates = cfg.get("gates")   # the main stack's file lists its gates apart from the entries (ops/gateways_sync.py build)
    if isinstance(gates, dict):
        found = [{**h, "gate": gates[h["name"]], "stack": cfg.get("stack")} if h["name"] in gates and "gate" not in h else h
                 for h in found]
    return found


def post(url, path, data, ctype, read_s, headers=None):
    """(status, headers, body) of one POST. Raises OSError on a connect failure or timeout, quickly for a dropped host."""
    u = urlparse(url)
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=CONNECT_S)
    try:
        conn.connect()
        conn.sock.settimeout(read_s)
        conn.request("POST", (u.path.rstrip("/") + path), body=data, headers={"Content-Type": ctype, **(headers or {})})
        r = conn.getresponse()
        return r.status, r, r.read()
    finally:
        conn.close()


# What talking to a gate or to a service being started can raise. Only the class name of one is ever shown: the text of a
# ValueError about a bad header quotes the token.
NET_ERRORS = (OSError, ValueError, http.client.HTTPException)


def gate_of(h):
    """(url, token) of the entry's gate, or None: that host is used as it is."""
    g = h.get("gate")
    ok = isinstance(g, dict) and isinstance(g.get("url"), str) and isinstance(g.get("token"), str) and g["token"]
    return (g["url"], g["token"]) if ok else None


def gate_post(gate, path, body, read_s):
    """(status, JSON object) of one POST to a gate; raises one of NET_ERRORS when it does not answer."""
    status, _, raw = post(gate[0], path, json.dumps(body).encode(), "application/json", read_s, {"Authorization": f"Bearer {gate[1]}"})
    try:
        d = json.loads(raw)
    except ValueError:
        d = {}
    return status, d if isinstance(d, dict) else {}


def gate_wake(h):
    """Ask the entry's gate to start the service on the entry's own port (the only port this proxy ever wakes).
    (lease, None) when it did or the service already runs, else (None, why); why is None for an entry without a gate."""
    gate = gate_of(h)
    if not gate:
        return None, None
    if _down.get(gate[0], 0) > time.time():
        return None, "gate skipped, down"
    try:
        body = {"port": urlparse(h["url"]).port or 80, "stack": h.get("stack") or "voice", "mode": "interactive"}
        status, d = gate_post(gate, "/wake", body, GATE_S)
    except NET_ERRORS as e:
        if isinstance(e, TimeoutError):                     # an asleep or filtered host: do not wait for it again for a while.
            _down[gate[0]] = time.time() + DOWN_FOR_S       # Anything else fails at once, and must not stop the next wake
        return None, f"gate {type(e).__name__}"
    lease = d.get("lease")
    if status in (200, 202) and isinstance(lease, str) and lease:
        return lease, None
    why = d.get("why")                                      # a fixed word of the gate ("vr", "busy", "vram"...)
    return None, f"gate HTTP {status}" + (f" {why}" if isinstance(why, str) and re.fullmatch(r"[a-z_]{1,20}", why) else "")


def gate_done(h, lease):
    """The job is over, well or badly. The gate counts wakes against dones: every granted wake is closed exactly once."""
    try:
        gate_post(gate_of(h), "/done", {"lease": lease}, CONNECT_S)
    except NET_ERRORS as e:
        print(f"{h['name']}: the gate did not take the done ({type(e).__name__})", flush=True)


def wait_ready(url, end):
    """True once GET /healthz of the service answers 200, False when it has not by `end`."""
    u = urlparse(url)
    while True:
        conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=max(0.2, min(CONNECT_S, end - time.time())))
        try:
            conn.request("GET", u.path.rstrip("/") + "/healthz")
            if conn.getresponse().status == 200:
                return True
        except NET_ERRORS:
            pass                                            # still starting: nothing listens yet
        finally:
            conn.close()
        if time.time() + POLL_S >= end:
            return False
        time.sleep(POLL_S)


def try_hosts(cands, path, data, ctype):
    """First (name, headers, body) answering 200 among cands [(host entry, read_s)]; RuntimeError listing why the rest failed."""
    down = []
    deadline = time.time() + WAKE_S                         # one budget for all the waking of this request
    for i, (h, limit) in enumerate(cands):
        name, url = h["name"], h["url"]
        lease, why = gate_wake(h)
        note = f" ({why})" if why else ""
        try:
            # "down" never blocks a service the gate has just started: it was only stopped
            if lease is None and _down.get(url, 0) > time.time():
                down.append(f"{name}: skipped, down{note}")
                continue
            if lease is not None:
                # one that did not get ready lately is asked only once while there is another host to go to
                patient = _unready.get(url, 0) <= time.time() or all(_down.get(o["url"], 0) > time.time() for o, _ in cands[i + 1:])
                if not wait_ready(url, max(deadline, time.time() + WAKE_MIN_S) if patient else time.time() + POLL_S):
                    if patient:
                        _unready[url] = time.time() + 10 * DOWN_FOR_S
                    down.append(f"{name}: not ready in time")
                    continue
                _unready.pop(url, None)
            status, r, body = post(url, path, data, ctype, limit)
            if status == 200:
                _down.pop(url, None)
                if down or why:
                    print(f"{path} answered by {name}{note}" + (": " + "; ".join(down) if down else ""), flush=True)
                return name, r, body
            down.append(f"{name}: HTTP {status}{note}")    # busy (429) or bad audio: the host is up, try the next
        except OSError as e:
            _down[url] = time.time() + DOWN_FOR_S           # no connect or no answer in time: skip it for a while
            down.append(f"{name}: {type(e).__name__}{note}")
        finally:
            if lease is not None:
                gate_done(h, lease)
    raise RuntimeError("no host answered (" + "; ".join(down or ["none configured"]) + ")")


def transcribe(audio, lang):
    """(text, host name) from the first STT host that answers."""
    lang = STT_LANG or (lang if lang in LANGS else "auto")
    cands = [(h, FAST_S) for h in hosts("stt")]
    name, _, body = try_hosts(cands, f"/transcribe?lang={lang}", audio, "application/octet-stream")
    return json.loads(body)["text"], name


def speak(payload):
    """(audio bytes, content type, voice, host) from the first TTS host that answers."""
    cands = [(h, TTS_S) for h in hosts("tts")]
    name, r, body = try_hosts(cands, "/v1/audio/speech", payload, "application/json")
    return body, r.getheader("Content-Type", "audio/mpeg"), r.getheader("X-Voice", ""), name


def read_body(h):
    """Request body bytes, or None when empty or over MAX_BYTES. Open WebUI (aiohttp) sends it chunked, with no Content-Length."""
    if "chunked" in h.headers.get("Transfer-Encoding", "").lower():
        out = bytearray()
        while True:
            size = int(h.rfile.readline().split(b";")[0].strip() or b"0", 16)
            if size == 0:
                while h.rfile.readline().strip():   # trailer headers, up to the blank line
                    pass
                return bytes(out) or None
            out += h.rfile.read(size)
            h.rfile.readline()                      # CRLF after each chunk
            if len(out) > MAX_BYTES:
                return None
    n = int(h.headers.get("Content-Length", 0))
    return h.rfile.read(n) if 0 < n <= MAX_BYTES else None


def parse_multipart(content_type, body):
    """{field name: bytes} of a multipart/form-data body."""
    msg = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + content_type.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
    return {p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in msg.iter_parts()}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj, headers=()):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(200, {"ok": True, "stt": [h["name"] for h in hosts("stt")], "tts": [h["name"] for h in hosts("tts")],
                         "stt_lang": STT_LANG or "auto", "tts_voice": TTS_VOICE or "auto"}) \
            if urlparse(self.path).path == "/healthz" else self._send(404, {"error": {"message": "not found"}})

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/v1/audio/transcriptions", "/audio/transcriptions", "/v1/audio/speech", "/audio/speech"):
            return self._send(404, {"error": {"message": "not found"}})
        try:
            body = read_body(self)
        except ValueError:
            return self._send(400, {"error": {"message": "bad chunked body"}})
        if body is None:
            return self._send(413, {"error": {"message": "empty or too large"}})
        (self._speech if path.endswith("/speech") else self._transcription)(body)

    def _transcription(self, body):
        try:
            form = parse_multipart(self.headers.get("Content-Type", ""), body)
        except Exception:
            return self._send(400, {"error": {"message": "bad multipart body"}})
        audio = form.get("file")
        if not audio:
            return self._send(400, {"error": {"message": "no file field"}})
        lang = (form.get("language") or b"").decode("utf-8", "replace").strip().lower()[:2]
        t = time.time()
        try:
            text, host = transcribe(audio, lang)
        except RuntimeError as e:
            print(f"transcription failed: {e}", flush=True)
            return self._send(502, {"error": {"message": str(e)}})
        print(f"{host}: {len(audio) // 1024} KB in {time.time() - t:.1f}s (lang {STT_LANG or lang or 'auto'})", flush=True)
        self._send(200, {"text": text}, [("X-Host", host.encode("ascii", "replace").decode())])

    def _speech(self, body):
        t = time.time()
        try:
            req = json.loads(body)
            text = req["input"]
        except (ValueError, KeyError, TypeError):
            return self._send(400, {"error": {"message": "need json with input"}})
        req["voice"] = TTS_VOICE or "auto"   # never the voice Open WebUI has stored: it once pinned Spanish for every language
        try:
            audio, ctype, voice, host = speak(json.dumps(req).encode())
        except RuntimeError as e:
            print(f"speech failed: {e}", flush=True)
            return self._send(502, {"error": {"message": str(e)}})
        print(f"speech {host}: {len(text)} chars, {len(audio) // 1024} KB in {time.time() - t:.1f}s ({voice})", flush=True)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(audio)))
        self.end_headers()
        self.wfile.write(audio)


if __name__ == "__main__":
    print(f"voice-proxy on :{PORT}, stt {[h['name'] for h in hosts('stt')]}, tts {[h['name'] for h in hosts('tts')]} "
          f"language {STT_LANG or 'auto'}, voice {TTS_VOICE or 'auto'}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
