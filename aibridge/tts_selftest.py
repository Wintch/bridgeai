#!/usr/bin/env python3
"""Offline checks of how the TTS services (../tts) tell a text's language. Run: python3 -I tts_selftest.py

The servers are loaded with stand-ins for their model libraries: nothing is downloaded and no model runs. The Spanish and Russian
sentences are in the language packs (locales/<tag>/tts_selftest.data.json).
"""
import importlib.util, json, os, sys, types

HERE = os.path.dirname(os.path.abspath(__file__))
TTS = os.path.join(HERE, "..", "tts")
for var in ("AIBRIDGE_LOCALES_DIR", "AIBRIDGE_LANGS"):
    os.environ.pop(var, None)
fails = []


def check(name, got, want):
    ok = got == want
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  got={got!r} want={want!r}"))
    if not ok:
        fails.append(name)


def words(code):
    with open(os.path.join(HERE, "locales", code, "tts_selftest.data.json"), encoding="utf-8") as f:
        return json.load(f)


class Any:
    """Whatever a model library is asked for: enough to import a server."""
    sr = sample_rate = 24000

    def __init__(self, *a, **k):
        self.spoken = []

    def __getattr__(self, name):
        return lambda *a, **k: Any()

    def generate_custom_voice(self, text, language, speaker):
        self.spoken.append(language)
        return [[0.0]], 24000


def stand_in(name, **attrs):
    module = types.ModuleType(name)
    module.__getattr__ = lambda attr: Any()
    module.__dict__.update(attrs)
    sys.modules[name] = module


for name in ("numpy", "soundfile", "torch", "piper", "chatterbox", "chatterbox.mtl_tts", "sentence_split", "huggingface_hub", "cosyvoice",
             "cosyvoice.cli", "cosyvoice.cli.cosyvoice", "qwen_tts"):
    stand_in(name)
stand_in("piper", PiperVoice=Any)
stand_in("chatterbox.mtl_tts", ChatterboxMultilingualTTS=type("T", (), {"from_pretrained": staticmethod(lambda **k: Any())}))
stand_in("sentence_split", split_sentences=lambda text: [text])
stand_in("huggingface_hub", snapshot_download=lambda repo: "")
stand_in("cosyvoice.cli.cosyvoice", AutoModel=Any)
stand_in("qwen_tts", Qwen3TTSModel=type("Q", (), {"from_pretrained": staticmethod(lambda *a, **k: Any())}))
sys.modules["torch"].inference_mode = lambda: __import__("contextlib").nullcontext()
sys.modules["numpy"].asarray = lambda x, **k: x
sys.modules["numpy"].float32 = float


def server(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(TTS, name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


EN, ES, RU = words("en"), words("es"), words("ru")
piper, chatterbox, cosyvoice, qwen = (server(f"server_{n}") for n in ("piper", "chatterbox", "cosyvoice", "qwen"))
for name, detect in (("piper", piper.detect_lang), ("chatterbox", chatterbox.language_of)):
    check(f"{name}: Spanish by its common words, with or without accents", [detect(t) for t in ES["spanish"]], ["es"] * len(ES["spanish"]))
    check(f"{name}: Spanish by its letters alone", detect(ES["accented"]), "es")
    check(f"{name}: Russian by its script", [detect(t) for t in RU["russian"]], ["ru"] * len(RU["russian"]))
    check(f"{name}: English by its common words", [detect(t) for t in EN["english"]], ["en"] * len(EN["english"]))
    check(f"{name}: no clue and no installation language: English", detect(EN["no_clue"]), "en")
    os.environ["AIBRIDGE_LANGS"] = "es,ru"
    check(f"{name}: no clue: the installation's first language", detect(EN["no_clue"]), "es")
    os.environ.pop("AIBRIDGE_LANGS")
check("chatterbox: a language asked for wins", chatterbox.language_of(EN["english"][0], "ru"), "ru")
check("cosyvoice: Spanish by its letters, Russian by its script, else English",
      [cosyvoice.language_of(ES["accented"]), cosyvoice.language_of(RU["russian"][0]), cosyvoice.language_of(EN["english"][0])], ["es", "ru", "en"])
for text in (ES["accented"], RU["russian"][0], EN["english"][0]):
    qwen.synth(text, "x", 1.0)
check("qwen: the same three, by the names its model takes", qwen.model.spoken[-3:], ["Spanish", "Russian", "English"])

print("\n%s" % ("all passed" if not fails else "FAILED: " + ", ".join(fails)))
sys.exit(1 if fails else 0)
