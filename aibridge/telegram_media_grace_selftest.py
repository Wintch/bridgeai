#!/usr/bin/env python3
"""Self-test for patches/telegram_media_grace.py on a stand-in of the Telegram adapter's _text_batch_delay_for (its anchor and body
verbatim from the pinned Hermes). The real file is checked at image build time (the patch aborts unless the anchor matches once); the
pairing itself (text, then a photo 2 s later = one turn; 3.8 s later = two; another sender's photo never joins) was checked on the real
adapter in a throwaway container of the image. Run: python3 -I telegram_media_grace_selftest.py"""
import os, subprocess, sys, tempfile, types
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        fails.append(name)


STANDIN = '''
import os
from enum import Enum
from typing import Optional


class MessageType(Enum):
    TEXT = "text"
    PHOTO = "photo"


class MessageEvent:
    def __init__(self, text="", message_type=MessageType.TEXT, media_urls=None, last=0):
        self.text, self.message_type, self.media_urls, self._last_chunk_len = text, message_type, media_urls or [], last


def absorb_claimed_text(*a):
    pass


def wait_text_flush(*a):
    pass


class TelegramAdapter:
    _SPLIT_THRESHOLD = 4000
    _TEXT_BATCH_FAST_LEN = 320
    _TEXT_BATCH_FAST_DELAY_S = 0.18
    _TEXT_BATCH_SHORT_LEN = 1024
    _TEXT_BATCH_SHORT_DELAY_S = 0.24

    def __init__(self):
        self._text_batch_delay_seconds = 1.5
        self._text_batch_split_delay_seconds = 2.0

    def _text_batch_delay_for(self, pending: Optional[MessageEvent]) -> float:
        """Adaptive delay."""
        last_len = getattr(pending, "_last_chunk_len", 0) if pending else 0
        total_len = len(getattr(pending, "text", "") or "") if pending else 0
        if last_len >= self._SPLIT_THRESHOLD:
            return self._text_batch_split_delay_seconds
        if total_len <= self._TEXT_BATCH_FAST_LEN:
            return min(self._text_batch_delay_seconds, self._TEXT_BATCH_FAST_DELAY_S)
        if total_len <= self._TEXT_BATCH_SHORT_LEN:
            return min(self._text_batch_delay_seconds, self._TEXT_BATCH_SHORT_DELAY_S)
        return self._text_batch_delay_seconds
'''

d = tempfile.mkdtemp()
p = os.path.join(d, "adapter.py")
open(p, "w").write(STANDIN)
patch = os.path.join(HERE, "patches", "telegram_media_grace.py")
r1 = subprocess.run([sys.executable, patch, p], capture_output=True, text=True)
r2 = subprocess.run([sys.executable, patch, p], capture_output=True, text=True)
check("the patch applies to the stand-in", r1.returncode == 0 and "patched" in r1.stdout, r1.stdout + r1.stderr)
check("a second run is a no-op", r2.returncode == 0 and "already patched" in r2.stdout, r2.stdout + r2.stderr)
other = os.path.join(d, "other.py")
open(other, "w").write("import os\nMessageType = absorb_claimed_text = wait_text_flush = 1\n")
r3 = subprocess.run([sys.executable, patch, other], capture_output=True, text=True)
check("a file without the anchor aborts the build", r3.returncode != 0 and "patch failed" in (r3.stdout + r3.stderr))
nopair = os.path.join(d, "nopair.py")
open(nopair, "w").write(STANDIN.replace("absorb_claimed_text", "x_absorb"))
r4 = subprocess.run([sys.executable, patch, nopair], capture_output=True, text=True)
check("an adapter without Hermes's text-photo pairing aborts (the grace would only slow texts)",
      r4.returncode != 0 and "pairing" in (r4.stdout + r4.stderr), r4.stdout + r4.stderr)

m = types.ModuleType("ad")
exec(compile(open(p).read(), p, "exec"), m.__dict__)
a, E, T = m.TelegramAdapter(), m.MessageEvent, m.MessageType
os.environ.pop("AIBRIDGE_TG_MEDIA_GRACE_S", None)
check("a short text waits 3 s by default (was 0.18 s)", a._text_batch_delay_for(E("draw me something like this")) == 3.0)
check("a medium text waits 3 s (was 0.24 s)", a._text_batch_delay_for(E("x" * 600)) == 3.0)
check("a long text waits 3 s (was 1.5 s)", a._text_batch_delay_for(E("x" * 2000)) == 3.0)
os.environ["AIBRIDGE_TG_MEDIA_GRACE_S"] = "1"
check("a split chunk keeps its own longer delay", a._text_batch_delay_for(E("x" * 4000, last=4000)) == 2.0)
os.environ.pop("AIBRIDGE_TG_MEDIA_GRACE_S")
check("a batch that already carries media is not held", a._text_batch_delay_for(E("hello", media_urls=["/tmp/a.jpg"])) == 0.18)
check("a non-text batch is not held", a._text_batch_delay_for(E("hello", message_type=T.PHOTO)) == 0.18)
check("no pending batch: upstream", a._text_batch_delay_for(None) == 0.18)
for val, want in (("0", 0.18), ("4", 4.0), ("60", 6.0), ("-3", 0.18), ("abc", 3.0)):
    os.environ["AIBRIDGE_TG_MEDIA_GRACE_S"] = val
    got = a._text_batch_delay_for(E("hello"))
    check(f"AIBRIDGE_TG_MEDIA_GRACE_S={val} -> {want}", got == want, got)
os.environ.pop("AIBRIDGE_TG_MEDIA_GRACE_S")
df = open(os.path.join(HERE, "Dockerfile.hermes-agent")).read()
check("the Dockerfile applies the patch to the Telegram adapter",
      "python3 /tmp/telegram_media_grace.py /root/.hermes/hermes-agent/plugins/platforms/telegram/adapter.py" in df)

print("telegram_media_grace selftest: " + ("FAILED: " + "; ".join(fails) if fails else "all ok"))
sys.exit(1 if fails else 0)
