#!/usr/bin/env python3
"""Self-test for patches/voice_untranscribed_notice.py (a voice message that could not be transcribed is told to the person).

It applies the patch to a copy of the pinned Hermes gateway/run_inbound_transcription.py when a source tree is given in
HERMES_SRC_TREE, else to a stand-in holding the patched function verbatim, then runs the REAL patched function. It also checks that
the image applies the patch. Offline; nothing is written outside a temp folder. Run: python3 -I voice_untranscribed_notice_selftest.py
"""
import ast
import atexit
import os
import shutil
import subprocess
import sys
import tempfile
import types

tmp = tempfile.mkdtemp(prefix="selftest-")
os.environ["TMPDIR"] = tempfile.tempdir = tmp
atexit.register(shutil.rmtree, tmp, True)

HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "voice_untranscribed_notice.py")
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        fails.append(name)


# The function this patch changes, verbatim from gateway/run_inbound_transcription.py at the pinned commit.
STANDIN = '''class Mixin:
    @staticmethod
    def _agent_audio_path(path: str) -> str:
        return "/agent" + path

    @classmethod
    def _untranscribed_audio_note(cls, path: str) -> str:
        """One minimal neutral marker for every STT failure. Never mention "no STT provider" or setup
        steps — persisted in history they make the model keep volunteering STT-setup advice."""
        return f"[voice message could not be transcribed automatically; the audio is available at: {cls._agent_audio_path(path)}]"
'''

target = os.path.join(tmp, "run_inbound_transcription.py")
tree = os.environ.get("HERMES_SRC_TREE", "")
real = os.path.join(tree, "gateway", "run_inbound_transcription.py") if tree else ""
if real and os.path.isfile(real):
    shutil.copy(real, target)
else:
    open(target, "w", encoding="utf-8").write(STANDIN)


def patch():
    return subprocess.run([sys.executable, "-I", PATCH, target], capture_output=True, text=True)


def note():
    """Run the file's own _untranscribed_audio_note, taken out of its class (Hermes's imports are not needed)."""
    mod = ast.parse(open(target, encoding="utf-8").read())
    fn = next(n for n in ast.walk(mod) if isinstance(n, ast.FunctionDef) and n.name == "_untranscribed_audio_note")
    fn.decorator_list = []
    ns = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), target, "exec"), ns)
    return ns[fn.name](types.SimpleNamespace(_agent_audio_path=lambda p: "/agent" + p), "/c/voice.ogg")


r = patch()
check("the patch applies", r.returncode == 0, r.stderr)
text = note() if r.returncode == 0 else ""
check("the model is told it has not heard the audio", "you have NOT heard it" in text, text)
check("and to say so to the person, in their language, without guessing",
      all(w in text for w in ("in the user's language", "could not hear this audio", "never guess what the audio says")), text)
check("the audio path is still given", text.endswith("The audio is available at: /agent/c/voice.ogg]"), text)
check("no provider or setup step is named (history would keep repeating it)",
      not any(w in text.lower() for w in ("stt", "provider", "api key", "install", "configure", "groq", "whisper")), text)
before = open(target, "rb").read()
r = patch()
check("a second run is a no-op", r.returncode == 0 and "already patched" in r.stdout and open(target, "rb").read() == before, r.stdout)
open(target, "w", encoding="utf-8").write("x = 1\n")
r = patch()
check("a changed upstream fails the build loudly", r.returncode != 0 and "expected 1 match" in r.stderr, r.stderr)

docker = open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read()
check("the image applies the patch to that file",
      "COPY patches/voice_untranscribed_notice.py" in docker
      and "python3 /tmp/voice_untranscribed_notice.py /root/.hermes/hermes-agent/gateway/run_inbound_transcription.py" in docker)

print("voice_untranscribed_notice_selftest: " + ("FAILED: " + "; ".join(fails) if fails else "all ok"))
sys.exit(1 if fails else 0)
