#!/usr/bin/env python3
"""
tts (piper, CPU) -- OpenAI-compatible TTS wrapper: POST /v1/audio/speech
{"input": "...", "voice": "auto", "response_format": "wav|mp3|opus"} -> audio bytes.
voice "auto" (also any unknown name, e.g. OpenAI's "alloy"): the language of the text picks the voice, VOICE_ES /
VOICE_EN / VOICE_RU (Cyrillic -> ru; otherwise Spanish vs English by common words). The X-Voice response header says
which one was used.
Stdlib HTTP server, same convention as upscaler/. LAN-only, no auth.
"""
import importlib.util
import io
import json
import re
import os
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import soundfile as sf
from piper import PiperVoice

HERE = os.path.dirname(os.path.abspath(__file__))
# Where the language module and its packs are looked for: next to this file, in the repository, else where the image puts them.
LANG_PLACES = (HERE, os.path.join(HERE, "..", "aibridge"), "/usr/local/share/aibridge")


class _English:
    """Stands in for aibridge_lang where it is not installed: no words of other languages, and English."""
    data = staticmethod(lambda area, code: {})
    choose = staticmethod(lambda *wanted, langs=None: "en")


def _lang_module(places=LANG_PLACES):
    """aibridge_lang.py with its locales/ folder, or the English stand-in."""
    for folder in places:
        path = os.path.join(folder, "aibridge_lang.py")
        if os.path.isfile(path):
            try:
                spec = importlib.util.spec_from_file_location("aibridge_lang", path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                return module
            except Exception as exc:      # a broken install must not stop the service
                print(f"tts: cannot load {path} ({type(exc).__name__}): English only", flush=True)
    return _English()


L = _lang_module()
PORT = int(os.environ.get("PORT", "5002"))
DEFAULT_VOICE = os.environ.get("DEFAULT_VOICE", "es_MX-claude-high")
VOICES = {"es": os.environ.get("VOICE_ES", DEFAULT_VOICE), "en": os.environ.get("VOICE_EN", "en_US-lessac-medium"),
          "ru": os.environ.get("VOICE_RU", "ru_RU-irina-medium")}
# What tells Spanish from English: its common words and letters (locales/<tag>/tts.data.json); the English words are these.
ES = L.data("tts", "es")
ES_WORDS = set(ES.get("common_words", "").split())
EN_WORDS = set("the a an of and to in is it that for on with as are was be this you not have at but or from by "
               "what how can will your".split())
WORD = ES.get("word_pattern", "[a-z]+")


def detect_lang(text):
    letters = [c for c in text if c.isalpha()]
    if letters and sum("\u0400" <= c <= "\u04ff" for c in letters) / len(letters) > 0.3:
        return "ru"
    low = text.lower()
    words = re.findall(WORD, low)
    es, en = sum(w in ES_WORDS for w in words), sum(w in EN_WORDS for w in words)
    if en > es:
        return "en"
    if es or any(c in low for c in ES.get("letters", "")):      # Spanish words, or letters English does not have
        return "es"
    return L.choose().split("-")[0]      # no clue: the installation's first language ($AIBRIDGE_LANGS), else English
_voices = {}
_lock = __import__("threading").Lock()
SR = 22050


def voice_for(name):
    if name not in _voices:
        _voices[name] = PiperVoice.load(f"/models/{name}.onnx")
    return _voices[name]


def synth(text, voice, speed):
    global SR
    v = voice_for(voice)
    SR = v.config.sample_rate
    with _lock:
        chunks = [np.frombuffer(c.audio_int16_bytes, dtype=np.int16).astype(np.float32) / 32768 for c in v.synthesize(text)]
    return np.concatenate(chunks)

def encode(audio, fmt):
    buf = io.BytesIO()
    sf.write(buf, audio, SR, format="WAV", subtype="PCM_16")
    wav = buf.getvalue()
    if fmt == "wav":
        return wav, "audio/wav"
    args = {"mp3": ["-f", "mp3"], "opus": ["-c:a", "libopus", "-f", "ogg"]}[fmt]
    out = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", *args, "pipe:1"], input=wav, capture_output=True, check=True).stdout
    return out, {"mp3": "audio/mpeg", "opus": "audio/ogg"}[fmt]


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body=b"", ctype="text/plain", voice=None):
        self.send_response(code)
        if voice:
            self.send_header("X-Voice", voice)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":
            return self._send(200, b"ok")
        self._send(404)

    def do_POST(self):
        if self.path != "/v1/audio/speech":
            return self._send(404)
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            text = req["input"]
        except Exception:
            return self._send(400, b"invalid request")
        voice = req.get("voice", "auto")
        # Only a plain model name may pick a file under /models; anything else ("auto", OpenAI names, paths) goes by language.
        if not (isinstance(voice, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", voice) and ".." not in voice
                and os.path.exists(f"/models/{voice}.onnx")):  # "auto" or OpenAI names (alloy...) -> by language
            voice = VOICES.get(detect_lang(text), VOICES["en"])
        fmt = req.get("response_format", "mp3")
        if fmt not in ("wav", "mp3", "opus"):
            return self._send(400, b"unsupported response_format")
        try:
            body, ctype = encode(synth(text, voice, float(req.get("speed", 1.0))), fmt)
        except Exception as e:
            return self._send(500, str(e).encode())
        self._send(200, body, ctype, voice)


if __name__ == "__main__":
    synth("hello", DEFAULT_VOICE, 1.0)  # warm up
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
