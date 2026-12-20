#!/usr/bin/env python3
"""Selftest for patches/media_caption.py: a text that rides as a photo/video caption is logged like every final, and is not lost
when that send fails.

The patch runs on the pinned gateway/platforms/base.py (read with `git show` from HERMES_SRC_REPO, default
/var/lib/bridgeai-build/hermes-src, or from a tree in HERMES_SRC_TREE), or on a stand-in holding the anchors verbatim when no Hermes
source is on this machine. The behaviour is tested on the reply task taken out of the patched file, with a fake adapter.

Run from anywhere:  python3 -I media_caption_selftest.py
"""
import __future__
import ast, asyncio, contextlib, os, re, subprocess, sys, tempfile, types
from pathlib import Path
import atexit as _a, shutil as _s, signal as _g
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_a.register(_s.rmtree, tempfile.tempdir, True)
_g.signal(_g.SIGTERM, lambda *_: sys.exit(143))
HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "media_caption.py")
REL = "gateway/platforms/base.py"
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[-300:]), flush=True)
    if not cond:
        fails.append(name)


STANDIN = '''from __future__ import annotations


@dataclass
class _ExtractedResponse:
    text_content: str


class M:
    async def _process_message_background(self, event, session_key):
        response = await self._message_handler(event)
        is_ephemeral_response = False
        extracted = await self._extract_response_content(response)
        text_content = extracted.text_content
        _final_thread_metadata = {}
        _tts_paths, _tts_caption_delivered = [], False
        delivery_attempted = False

        def _record_delivery(result):
            nonlocal delivery_attempted
            delivery_attempted = True
        for _ in (1,):
            if response:
                if text_content and not _tts_caption_delivered:
                    await self._send_final_text(
                        event, session_key, text_content, _final_thread_metadata, False, 0, _record_delivery)
                await self._deliver_attachments(
                    event, extracted, _final_thread_metadata,
                    anything_sent=delivery_attempted or _tts_caption_delivered,
                    record_delivery=_record_delivery)
'''


def pinned_source():
    """(text, where) of the pinned file, or (None, why)."""
    tree = os.environ.get("HERMES_SRC_TREE")
    if tree and os.path.isfile(os.path.join(tree, REL)):
        return open(os.path.join(tree, REL), encoding="utf-8").read(), "tree " + tree
    m = re.search(r"--commit ([0-9a-f]{40})", open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())
    repo = os.environ.get("HERMES_SRC_REPO", "/var/lib/bridgeai-build/hermes-src")
    if not m or not os.path.isdir(repo):
        return None, "no Hermes source here"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(["git", "-C", repo, "show", f"{m.group(1)}:{REL}"], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        return None, f"commit {m.group(1)[:9]} not in {repo}"
    return r.stdout, f"pinned {m.group(1)[:9]} from {repo}"


def run_patch(text):
    path = os.path.join(tempfile.mkdtemp(), "base.py")
    open(path, "w", encoding="utf-8").write(text)
    r = subprocess.run([sys.executable, "-I", PATCH, path], capture_output=True, text=True)
    return r, path


src, where = pinned_source()
if src is None:
    print(f"note: {where}: the stand-in with the anchors is patched instead of the pinned file")
    src = STANDIN

r, path = run_patch(src)
check(f"the patch applies ({'pinned file, ' + where if src is not STANDIN else 'stand-in'})", r.returncode == 0, r.stdout + r.stderr)
patched = open(path, encoding="utf-8").read()
check("the patched file compiles", compile(patched, REL, "exec") is not None)
r2 = subprocess.run([sys.executable, "-I", PATCH, path], capture_output=True, text=True)
check("a second run is a no-op", r2.returncode == 0 and "already patched" in r2.stdout and open(path, encoding="utf-8").read() == patched)
bad = src.replace("if text_content and not _tts_caption_delivered:\n", "if text_content:\n")
r3, bad_path = run_patch(bad)
check("it aborts and writes nothing when Hermes changed", bad != src and r3.returncode != 0 and open(bad_path, encoding="utf-8").read() == bad)
check("the Dockerfile applies it",
      "RUN python3 /tmp/media_caption.py /root/.hermes/hermes-agent/gateway/platforms/base.py" in
      open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())


class Result:
    def __init__(self, success=True, error="", retry_after=None):
        self.success, self.error, self.retry_after = success, error, retry_after


class Log:
    def __init__(self):
        self.rows = []

    def _add(self, level, msg, *args, **kw):
        self.rows.append((level, msg % args if args else msg))

    def info(self, *a, **kw): self._add("info", *a)
    def debug(self, *a, **kw): self._add("debug", *a)
    def warning(self, *a, **kw): self._add("warning", *a)
    def error(self, *a, **kw): self._add("error", *a)


class Fake:
    """An object whose unlisted methods do nothing (async unless named in ``sync``)."""
    sync = ("_start_typing_refresh", "_requeue_backoff_delay", "_clear_session_guard", "_spawn_drain_task",
            "_finish_session_task", "pause_typing_for_chat", "_streaming_tts_turn_key")

    def __init__(self, **attrs):
        self.__dict__.update(attrs)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        if name in self.sync:
            return lambda *a, **kw: None

        async def nothing(*a, **kw):
            return None
        return nothing


def definitions(names):
    tree = ast.parse(patched)
    return [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]


TEXT = "a synthetic caption about a picture"
SID = "s-1"
picture = os.path.join(tempfile.tempdir, "picture.png")
open(picture, "wb").write(b"x")


def reply(result, text=TEXT, warnings=True):
    """Run the patched reply task for a reply of one picture plus ``text``; the photo send returns ``result``."""
    for name in ("gateway", "gateway.platforms", "gateway.platforms.base_session_command"):
        sys.modules[name] = types.ModuleType(name)
    sys.modules["gateway.platforms.base_session_command"].guard_under_commands = lambda guard: guard
    log, calls = Log(), []
    ns = {"logger": log, "asyncio": asyncio, "contextlib": contextlib, "os": os, "Path": Path, "re": re,
          "diagnostic_wake_muted": lambda event: False, "EphemeralReply": type("EphemeralReply", (), {}),
          "_thread_metadata_for_event": lambda e: {}, "typing_metadata_for_turn": lambda *a: {},
          "_reply_anchor_for_event": lambda e: None, "_mark_notify_metadata": lambda m: m,
          "Platform": types.SimpleNamespace(TELEGRAM="telegram"), "_VIDEO_EXTS": {".mp4"}, "_IMAGE_EXTS": {".png"},
          "ProcessingOutcome": types.SimpleNamespace(SUCCESS=1, FAILURE=2, CANCELLED=3)}
    nodes = definitions(("_plain_caption", "_process_message_background"))
    exec(compile(ast.Module(body=nodes, type_ignores=[]), REL, "exec", flags=__future__.annotations.compiler_flag), ns)

    async def handler(event):
        return text

    async def extract(response, *a, **kw):
        return types.SimpleNamespace(text_content=response, media_files=[(picture, False)], images=[], local_files=[],
                                     force_document_attachments=False, pre_extract=response)

    async def send_image_file(**kw):
        calls.append(("caption", kw["caption"]))
        return result

    async def send_text(event, key, body, *a):
        calls.append(("text", body))

    async def ledger(event, key, body, *, error):
        calls.append(("ledger", key, body, error))
        return True

    async def attachments(event, extracted, *a, **kw):
        if extracted.media_files:
            calls.append(("file",))
    me = Fake(name="Telegram", platform="telegram", _active_sessions={}, _pending_messages={}, gateway_runner=None,
              _expected_cancelled_tasks=set(), _streaming_tts_completed_turns=set(), _background_tasks=set(),
              _message_handler=handler, _extract_response_content=extract, send_image_file=send_image_file,
              _send_final_text=send_text, ledger_attempted_final=ledger, _deliver_attachments=attachments,
              warning_notifications_enabled=lambda *a, **kw: warnings, _wants_auto_tts=lambda *a: False,
              _media_delivery_scope=lambda s: contextlib.nullcontext(), _unwrap_ephemeral=lambda r: (r, 0))
    event = types.SimpleNamespace(source=types.SimpleNamespace(chat_id="c-1", platform="telegram"), message_type="text", metadata={})
    asyncio.run(ns["_process_message_background"](me, event, SID))
    errors = [m for level, m in log.rows if level == "error"]
    if errors:
        check("the reply task ran without an error", False, errors)
    return calls, log


def said(log, words):
    return any(level == "info" and words in m for level, m in log.rows)


calls, log = reply(Result(True))
check("a captioned reply goes once, as the caption", calls == [("caption", TEXT)], calls)
check("and is logged like every final, without its text",
      said(log, f"Sending response ({len(TEXT)} chars) as a media caption") and not any(TEXT in m for _, m in log.rows), log.rows)
calls, log = reply(Result(False, "Timed out"))
check("a failed captioned send keeps the text owed in the delivery ledger",
      calls == [("caption", TEXT), ("ledger", SID, TEXT, "Timed out")], calls)
check("and says so", said(log, "goes to the delivery ledger"), log.rows)
calls, log = reply(Result(False, "flood_control:60", retry_after=60.0))
check("a deferred re-upload still carries the caption: nothing is ledgered", calls == [("caption", TEXT)], calls)
calls, log = reply(Result(False, "notice"), warnings=False)
check("with warnings hidden the fallback sends the caption alone: nothing is ledgered", calls == [("caption", TEXT)], calls)
calls, log = reply(Result(False, "Not connected"))
check("when nothing could go out, text and file go apart", calls == [("caption", TEXT), ("text", TEXT), ("file",)], calls)
long = "word " * 300
calls, log = reply(Result(True), text=long)
check("a text over 1024 characters keeps the two messages", calls == [("text", long), ("file",)], [c[0] for c in calls])

print("FAILED: " + ", ".join(fails) if fails else "all ok")
sys.exit(1 if fails else 0)
