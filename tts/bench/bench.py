#!/usr/bin/env python3
"""Benchmark an OpenAI-compatible TTS endpoint: latency + real-time factor, saves wavs for listening.
usage: bench.py <name> <base_url> <voice_es> <voice_en> [fmt]
Set VOICE_RU=<voice> to add Russian cases (the ones that decide the voice for the Russian-speaking users). The Spanish and Russian
sentences are in the language packs (aibridge/locales)."""
import importlib.util, json, os, subprocess, sys, time, urllib.request, pathlib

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
PHRASES = "tts.bench.bench"        # locales/<tag>/tts.bench.bench.data.json
ES, RU = (L.data(PHRASES, "es"), L.data(PHRASES, "ru")) if L else ({}, {})

name, base, ves, ven = sys.argv[1:5]
fmt = sys.argv[5] if len(sys.argv) > 5 else "wav"
out = pathlib.Path(__file__).parent / "out" / name
out.mkdir(parents=True, exist_ok=True)
CASES = [(f"es_{key}", ves, ES[key]) for key in ("short", "mid", "long") if ES.get(key)]
CASES += [("en_mid", ven, "I finished rendering the video and uploaded it to the shared folder. Let me know if you want me to check it first.")]

if os.environ.get("VOICE_RU"):
    CASES += [(f"ru_{key}", os.environ["VOICE_RU"], RU[key]) for key in ("short", "mid") if RU.get(key)]

def dur(path):
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)]))

def call(text, voice):
    req = urllib.request.Request(base + "/v1/audio/speech", json.dumps({"input": text, "voice": voice, "response_format": fmt}).encode(), {"Content-Type": "application/json"})
    t = time.time()
    with urllib.request.urlopen(req, timeout=600) as r:
        first = r.read(1); ttfb = time.time() - t
        body = first + r.read()
    return body, ttfb, time.time() - t

call(CASES[0][2], ves)  # warm-up, excluded
print(f"{'case':10} {'ttfb':>6} {'total':>6} {'audio':>6} {'RTF':>5}")
for cid, voice, text in CASES:
    runs = []
    for i in range(3):
        body, ttfb, total = call(text, voice)
        runs.append((ttfb, total))
    p = out / f"{cid}.{fmt}"; p.write_bytes(body)
    d = dur(p); tot = sorted(r[1] for r in runs)[1]; tt = sorted(r[0] for r in runs)[1]
    print(f"{cid:10} {tt:6.2f} {tot:6.2f} {d:6.2f} {tot/d:5.2f}")
