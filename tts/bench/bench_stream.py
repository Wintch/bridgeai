#!/usr/bin/env python3
"""Streaming bench for tts/server_chatterbox.py ("stream": true): time to first audio byte, per-sentence arrival, and whether the
audio keeps ahead of playback (each sentence must arrive before the previous ones finish playing).
usage: bench_stream.py <name> <base_url> [voice]   (saves the streamed wav in out/<name>/ for listening)
The Spanish and Russian sentences are in the language packs (aibridge/locales)."""
import importlib.util, json, os, pathlib, sys, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))

def _lang_module(places=(os.path.join(HERE, "..", "..", "aibridge"),)):
    """aibridge_lang.py, for the phrases of other languages (the repository's); None where the packs are not there."""
    for folder in places:
        path = os.path.join(folder, "aibridge_lang.py")
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    return None


L = _lang_module()
PHRASES = "tts.bench.bench_stream"        # locales/<tag>/tts.bench.bench_stream.data.json
ES, RU = (L.data(PHRASES, "es"), L.data(PHRASES, "ru")) if L else ({}, {})

name, base = sys.argv[1:3]
voice = sys.argv[3] if len(sys.argv) > 3 else "auto"
out = pathlib.Path(__file__).parent / "out" / name
out.mkdir(parents=True, exist_ok=True)
CASES = [(f"es_{key}", ES[key]) for key in ("3s", "long") if ES.get(key)]
CASES += [("ru_3s", RU["3s"])] if RU.get("3s") else []
CASES += [("en_3s", "I finished rendering the video. I uploaded it to the shared folder. Let me know if you want me to check it first.")]


def run(text, fmt):
    req = urllib.request.Request(base + "/v1/audio/speech", json.dumps({"input": text, "voice": voice, "stream": True, "response_format": fmt}).encode(), {"Content-Type": "application/json"})
    t = time.time()
    got, marks = b"", []
    with urllib.request.urlopen(req, timeout=600) as r:
        sr = int(r.headers["X-Sample-Rate"])
        while True:
            b = r.read(4096)
            if not b:
                break
            got += b
            marks.append((time.time() - t, len(got)))
    return got, marks, sr, time.time() - t


run(CASES[0][1], "pcm")  # warm-up
print(f"{'case':8} {'first':>6} {'total':>6} {'audio':>6} {'RTF':>5}  stalls (s waiting after playback caught up)")
for cid, text in CASES:
    got, marks, sr, total = run(text, "wav")
    body = got[44:]
    audio = len(body) / 2 / sr
    first = marks[0][0]
    # playback starts at the first bytes; it stalls when it has played everything received so far and the next bytes are not here yet
    stall, have = 0.0, 0.0
    for t_arr, n in marks:
        ends_at = first + stall + have  # wall-clock moment playback runs out of what was received before this mark
        if t_arr > ends_at and have > 0:
            stall += t_arr - ends_at
        have = (n - 44) / 2 / sr
    (out / f"{cid}.wav").write_bytes(got)
    print(f"{cid:8} {first:6.2f} {total:6.2f} {audio:6.2f} {total/audio:5.2f}  {stall:.2f}")
