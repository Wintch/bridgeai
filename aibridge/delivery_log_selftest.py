#!/usr/bin/env python3
"""Selftest for patches/delivery_log.py: it applies once (and on the pinned Hermes base.py when HERMES_SRC points at a checkout), aborts
when Hermes changes, the image build runs it, and a reply sent as a caption or as files only leaves a line the unsent-reply detector
(ops/telemetry.py) accepts.

Run from anywhere:  python3 -I delivery_log_selftest.py     (HERMES_SRC=<hermes checkout> adds the real-code check)
"""
import asyncio, importlib.util, logging, os, shutil, subprocess, sys, tempfile
import atexit as _a, shutil as _s, signal as _g
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_a.register(_s.rmtree, tempfile.tempdir, True)
_g.signal(_g.SIGTERM, lambda *_: sys.exit(143))
HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "delivery_log.py")
ok = True


def chk(what, cond, detail=""):
    global ok
    ok &= bool(cond)
    print(("ok   " if cond else "FAIL ") + what + ("" if cond or not detail else f"  got={str(detail)[-200:]!r}"), flush=True)


STANDIN = '''# a stand-in of gateway/platforms/base.py: the same anchors the patch needs
import logging
logger = logging.getLogger("gateway.platforms.base")


class Adapter:
    name = "Telegram"

    async def reply(self, event, text_content, _tts_caption_delivered=False, _media_caption_delivered=False):
        if True:
            if True:
                if text_content and not _tts_caption_delivered and not _media_caption_delivered:
                    await self._send_final_text(
                        event, text_content)

    async def _send_final_text(self, event, text_content):
        logger.info("[%s] Sending response (%d chars) to %s", self.name, len(text_content), event.source.chat_id)

    async def _deliver_attachments(self, event, extracted):
        images, media_files, local_files = extracted.images, extracted.media_files, extracted.local_files
        if images:
            pass
'''
tmp = tempfile.mkdtemp()
path = os.path.join(tmp, "base.py"); open(path, "w").write(STANDIN)
run = lambda p: subprocess.run([sys.executable, "-I", PATCH, p], capture_output=True, text=True)
r = run(path)
chk("the patch applies to a stand-in", r.returncode == 0 and "patched" in r.stdout, r.stdout + r.stderr)
r = run(path)
chk("applying it again is a no-op", r.returncode == 0 and "already patched" in r.stdout, r.stdout + r.stderr)
# with media_caption's own line in the file, a media caption gets no second one
p3 = os.path.join(tmp, "captioned.py")
open(p3, "w").write(STANDIN + '\n# logger.info("[%s] Sending response (%d chars) as a media caption to %s")\n')
r = run(p3)
chk("where media_caption logs its line, the new one is for the voice caption only", r.returncode == 0
    and "if _tts_caption_delivered:" in open(p3).read() and "or _media_caption_delivered:" not in open(p3).read(), r.stdout + r.stderr)
for name, bad in (("no text send", STANDIN.replace("await self._send_final_text(", "await self._other(")),
                  ("two attachment anchors", STANDIN + STANDIN[STANDIN.index("    async def _deliver_attachments"):])):
    p2 = os.path.join(tmp, "bad.py"); open(p2, "w").write(bad)
    r = run(p2)
    chk(f"it aborts when Hermes changed: {name}", r.returncode != 0 and open(p2).read() == bad, r.stderr)
chk("the image build applies it, after media_caption", (lambda d: 0 <= d.find("RUN python3 /tmp/media_caption.py") < d.find(
    "RUN python3 /tmp/delivery_log.py /root/.hermes/hermes-agent/gateway/platforms/base.py"))(open(os.path.join(HERE, "Dockerfile.hermes-agent")).read()))

SRC = os.environ.get("HERMES_SRC")
if SRC and os.path.isfile(f"{SRC}/gateway/platforms/base.py"):
    real = f"{tmp}/real.py"; shutil.copy(f"{SRC}/gateway/platforms/base.py", real)
    r = run(real)
    chk("it applies and compiles on the pinned Hermes base.py", r.returncode == 0 and
        subprocess.run([sys.executable, "-m", "py_compile", real]).returncode == 0, r.stdout + r.stderr)

# ---- the lines it adds are the ones the detector reads
lines = []


class Keep(logging.Handler):
    def emit(self, record):
        lines.append(record.getMessage())


spec = importlib.util.spec_from_file_location("base_standin", path); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
mod.logger.addHandler(Keep()); mod.logger.setLevel(logging.INFO)
spec = importlib.util.spec_from_file_location("tel", os.path.join(HERE, "ops", "telemetry.py"))
tel = importlib.util.module_from_spec(spec); spec.loader.exec_module(tel)


class O:
    def __init__(self, **kw):
        self.__dict__.update(kw)


event = O(source=O(chat_id="7"))
a = mod.Adapter()
for what, coro in (("a voice or media caption", a.reply(event, "text", _media_caption_delivered=True)),
                   ("files with no text", a._deliver_attachments(event, O(text_content="", images=[], media_files=[("f", False)], local_files=[])))):
    del lines[:]
    asyncio.run(coro)
    m = tel.SENT_RE.match(lines[0]) if len(lines) == 1 else None
    chk(f"{what}: one line the detector counts as sent to that chat", m and m.group(1) == "7", lines)
del lines[:]
asyncio.run(a._deliver_attachments(event, O(text_content="with text", images=["i"], media_files=[], local_files=[])))
chk("text and files: the text send's line is the only one, nothing added here", lines == [], lines)

print("all ok" if ok else "FAILED")
sys.exit(0 if ok else 1)
