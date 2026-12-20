#!/usr/bin/env python3
"""Selftest for patches/reply_drop_log.py: every path on which a finished reply is not sent says so at INFO, without its text.

The patch runs on the pinned Hermes files (read with `git show` from HERMES_SRC_REPO, default /var/lib/bridgeai-build/hermes-src, or
from a tree in HERMES_SRC_TREE), or on a stand-in holding the functions and anchors verbatim when no Hermes source is on this machine.
The behaviour is tested on the functions taken out of the files before and after the patch: unpatched, the path leaves no INFO line;
patched, it does, and the line never holds the reply's text.

Run from anywhere:  python3 -I reply_drop_log_selftest.py
"""
import __future__
import ast, asyncio, contextlib, dataclasses, os, re, subprocess, sys, tempfile, types
from contextvars import ContextVar
from pathlib import Path
import atexit as _a, shutil as _s, signal as _g
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_a.register(_s.rmtree, tempfile.tempdir, True)
_g.signal(_g.SIGTERM, lambda *_: sys.exit(143))
HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "reply_drop_log.py")
FILES = ["gateway/run_turn_persistence.py", "gateway/run_turn.py", "gateway/platforms/base.py", "gateway/session_ingress.py"]
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[-300:]), flush=True)
    if not cond:
        fails.append(name)


STANDIN = {
    FILES[0]: '''class M:
    async def _hmwa_deliver_turn_response(
        self, event, source, session_entry, session_key, run_generation,
        agent_result, agent_messages, response, _footer_line, _intentional_silence,
    ):
        if diagnostic_wake_muted(event):
            return None
        if agent_result.get("already_sent") and not agent_result.get("failed"):
            with suppress(Exception):
                event._streamed_final_response = str(response or "")
            return None
        return response
''',
    FILES[1]: '''class M:
    async def _run_agent_deliver_first_response(
        self, turn_ctx, adapter, response, result, stream_task,
    ) -> None:
        if turn_ctx.mute_notification_reply:
            return
        await adapter.send(response["final_response"])

    async def _run_agent_queued_followup(
        self, turn_ctx, adapter, pending, pending_event, response, result, stream_task,
    ):
        session_key, history = turn_ctx.session_key, turn_ctx.history
        if not result.get("interrupted"):
            await self._run_agent_deliver_first_response(turn_ctx, adapter, response, result, stream_task)

        updated_history = result.get("messages", history)
        return result
''',
    FILES[2]: '''class M:
    async def _process_message_background(self, event, session_key):
        interrupt_event = asyncio.Event()
        try:
            response = await self._message_handler(event)
            with self._media_delivery_scope(event.source):
                if diagnostic_wake_muted(event):
                    response = None
            if not response:
                logger.debug("[%s] Handler returned empty/None response for %s", self.name, event.source.chat_id)
            else:
                text_content = response
                _tts_paths, _tts_requested_path = [], None
                if self._wants_auto_tts(event, session_key, interrupt_event, text_content, []):
                    _tts_paths, _tts_requested_path = await self._synthesize_auto_tts(text_content, event.source)
                _tts_caption_delivered = False
                for _tts_index, _tts_path in enumerate(_tts_paths):
                    _tts_caption_delivered |= await self._play_tts_file(event, text_content, _tts_path, True, None, None)
                if not _tts_paths and _tts_requested_path is not None:
                    with contextlib.suppress(OSError):
                        os.remove(_tts_requested_path)
                if text_content and not _tts_caption_delivered:
                    await self._send_final_text(event, session_key, text_content, None, False, 0, None)
        except asyncio.CancelledError:
            expected = asyncio.current_task() in self._expected_cancelled_tasks
            raise
''',
    FILES[3]: '''async def execute_admission(authority, ref, row):
    try:
        if True:
            if not is_api and response:
                adapter = authority.runner._adapter_for_source(event.source)
                if adapter is not None:
                    delivery = (adapter, event, live.route, response, home)
                    if native:
                        waiter_replies(authority)[row['admission_id']] = delivery
                    else:
                        authority.pending_deliveries[row['admission_id']] = delivery
            handed = True
    finally:
        pass


async def dispatch_shared_busy(adapter, event, session_key, *, durable=False):
    accepted = asyncio.get_running_loop().create_future()

    async def observe():
        delivered = False
        try:
            response = await adapter._message_handler(event)
            delivery_event = event
            delivered = await deliver_response(adapter, delivery_event, session_key, response)
        except Exception as exc:
            logger.error('[%s] Queued busy follow-up failed: %s', adapter.name, exc, exc_info=True)

    token = busy_acceptance.set(accepted)
    try:
        task = asyncio.create_task(observe())
    finally:
        busy_acceptance.reset(token)
    adapter._background_tasks.add(task)
    await asyncio.wait({accepted, task}, return_when=asyncio.FIRST_COMPLETED)
''',
}


def pinned_sources():
    """({path: text}, where) of the pinned files, or (None, why)."""
    tree = os.environ.get("HERMES_SRC_TREE")
    if tree and all(os.path.isfile(os.path.join(tree, p)) for p in FILES):
        return {p: open(os.path.join(tree, p), encoding="utf-8").read() for p in FILES}, "tree " + tree
    m = re.search(r"--commit ([0-9a-f]{40})", open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())
    repo = os.environ.get("HERMES_SRC_REPO", "/var/lib/bridgeai-build/hermes-src")
    if not m or not os.path.isdir(repo):
        return None, "no Hermes source here"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = {}
    for p in FILES:
        r = subprocess.run(["git", "-C", repo, "show", f"{m.group(1)}:{p}"], capture_output=True, text=True, env=env)
        if r.returncode != 0:
            return None, f"commit {m.group(1)[:9]} not in {repo}"
        out[p] = r.stdout
    return out, f"pinned {m.group(1)[:9]} from {repo}"


def write_tree(files):
    root = tempfile.mkdtemp()
    for rel, text in files.items():
        os.makedirs(os.path.join(root, os.path.dirname(rel)), exist_ok=True)
        open(os.path.join(root, rel), "w", encoding="utf-8").write(text)
    return root


def run_patch(root):
    return subprocess.run([sys.executable, "-I", PATCH] + [os.path.join(root, p) for p in FILES], capture_output=True, text=True)


def read(root, rel):
    return open(os.path.join(root, rel), encoding="utf-8").read()


sources, where = pinned_sources()
if sources is None:
    print(f"note: {where}: the stand-in with the anchors is patched instead of the pinned files")
    sources = STANDIN
pinned = sources is not STANDIN

# ---------------------------------------------------------------- the patch itself
root = write_tree(sources)
r1 = run_patch(root)
check(f"the patch applies ({'pinned files, ' + where if pinned else 'stand-in'})", r1.returncode == 0 and r1.stdout.count("patched:") == 4,
      r1.stdout + r1.stderr)
patched = {p: read(root, p) for p in FILES}
for p in FILES:
    check(f"the patched {p} compiles", compile(patched[p], p, "exec") is not None)
r2 = run_patch(root)
check("a second run is a no-op", r2.returncode == 0 and r2.stdout.count("already patched") == 4
      and all(read(root, p) == patched[p] for p in FILES), r2.stdout + r2.stderr)
for rel, old in zip(FILES, ('return None\n', 'mute_notification_reply:\n', '_expected_cancelled_tasks\n', 'handed = True\n')):
    bad = dict(sources)
    bad[rel] = bad[rel].replace(old, "changed_" + old)
    broot = write_tree(bad)
    r = run_patch(broot)
    check(f"it aborts and writes nothing when Hermes changed {rel}",
          old in sources[rel] and r.returncode != 0 and all(read(broot, p) == bad[p] for p in FILES), r.stdout + r.stderr)
droot = write_tree({**sources, FILES[2]: sources[FILES[2]] + "\n# aibridge-patch: delivery_log\n"})
r = run_patch(droot)
check("with delivery_log's line there, the voice caption gets no second one (the other lines stay)",
      r.returncode == 0 and "went as the voice caption" not in read(droot, FILES[2])
      and "Reply task cancelled for session" in read(droot, FILES[2]), r.stdout + r.stderr)
dockerfile = open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read()
run_line = re.search(r"RUN python3 /tmp/reply_drop_log\.py((?:\s*\\?\s*\S+\.py){4})", dockerfile)
check("the Dockerfile applies it to the four files, in order",
      run_line is not None and [a.split("hermes-agent/")[1] for a in re.findall(r"\S+\.py", run_line.group(1))] == FILES)
check("the Dockerfile applies it after the other patches of base.py",
      run_line is not None and dockerfile.index("RUN python3 /tmp/reply_drop_log.py") > dockerfile.index("RUN python3 /tmp/media_caption.py"))

# ---------------------------------------------------------------- behaviour, before and after
SECRET = "the text of the reply nobody must log"
SID = "s-1"


class Log:
    def __init__(self):
        self.rows = []

    def _add(self, level, msg, *args, **kw):
        self.rows.append((level, msg % args if args else msg))

    def info(self, *a, **kw): self._add("info", *a)
    def debug(self, *a, **kw): self._add("debug", *a)
    def warning(self, *a, **kw): self._add("warning", *a)
    def error(self, *a, **kw): self._add("error", *a)

    def infos(self):
        return [m for level, m in self.rows if level == "info"]


def pick(source, name, ns):
    """Compile the function or method ``name`` of ``source`` into ``ns`` and return it."""
    tree = ast.parse(source)
    nodes = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name]
    if len(nodes) != 1:
        raise SystemExit(f"selftest: {name}: expected one definition, found {len(nodes)}: review this test")
    exec(compile(ast.Module(body=nodes, type_ignores=[]), name, "exec", flags=__future__.annotations.compiler_flag), ns)
    return ns[name]


def stub_modules():
    """The modules the extracted functions import inside their bodies."""
    def module(name, **attrs):
        mod = sys.modules[name] = types.ModuleType(name)
        mod.__dict__.update(attrs)
    for name in ("gateway", "gateway.platforms", "hermes_cli"):
        module(name)
    module("gateway.run", _preserve_queued_followup_history_offset=lambda a, b: b)
    module("gateway.platforms.base_session_command", guard_under_commands=lambda guard: guard)
    module("hermes_cli.config_backend", ConfigBackendUnavailable=type("ConfigBackendUnavailable", (Exception,), {}))


class Fake:
    """An object whose unlisted methods do nothing (async unless named in ``sync``)."""
    sync = ("_start_typing_refresh", "_wants_auto_tts", "_requeue_backoff_delay", "_clear_session_guard", "_spawn_drain_task",
            "_finish_session_task", "pause_typing_for_chat", "_streaming_tts_turn_key", "_session_key_for_source")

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


source = types.SimpleNamespace(chat_id="c-1", platform="telegram")


def persistence(files, muted, already_sent, response):
    log = Log()
    ns = {"logger": log, "suppress": contextlib.suppress, "diagnostic_wake_muted": lambda event: muted,
          "_mark_notify_metadata": lambda m: m, "Any": object}
    fn = pick(files[FILES[0]], "_hmwa_deliver_turn_response", ns)
    me = Fake(sync=Fake.sync + ("_should_send_voice_reply", "_delivery_adapter_for", "_event_thread_metadata"))
    out = asyncio.run(fn(me, types.SimpleNamespace(), source, types.SimpleNamespace(session_id=SID), SID, 1,
                         {"already_sent": already_sent}, [], response, "", False))
    return out, log


def followup(files, muted, interrupted):
    stub_modules()
    log, sent = Log(), []
    ns = {"logger": log, "asyncio": asyncio, "Any": object, "Optional": object, "TurnContext": object,
          "display_kind_for_event": lambda e: None, "register_bubble_cleanup": lambda *a: None}
    deliver = pick(files[FILES[1]], "_run_agent_deliver_first_response", ns)
    run = pick(files[FILES[1]], "_run_agent_queued_followup", ns)

    class Me(Fake):
        _MAX_INTERRUPT_DEPTH = 3
        _run_agent_deliver_first_response = deliver
        _is_goal_continuation_event = lambda self, e: True     # ends the follow-up right after the first reply's turn
        _goal_still_active_for_session = lambda self, s: False

    async def send(text):
        sent.append(text)
    turn_ctx = types.SimpleNamespace(
        source=source, session_id=SID, session_key=SID, run_generation=1, _interrupt_depth=0, history=[],
        _status_thread_metadata=None, channel_prompt=None, result_holder=[None], stream_consumer_holder=[None],
        mute_notification_reply=muted)
    event = types.SimpleNamespace(source=source, reply_expected=True, message_id="m-2")
    asyncio.run(run(Me(), turn_ctx, types.SimpleNamespace(send=send, _active_sessions={}), "next", event,
                    {"final_response": SECRET}, {"interrupted": interrupted}, None))
    return sent, log


def reply_task(files, handler_returns=SECRET, muted=False, tts=False, cancel=False):
    stub_modules()
    log, sent = Log(), []
    ns = {"logger": log, "asyncio": asyncio, "contextlib": contextlib, "os": os, "Path": Path, "MessageEvent": object,
          "diagnostic_wake_muted": lambda event: muted, "EphemeralReply": type("EphemeralReply", (), {}),
          "_thread_metadata_for_event": lambda e: {}, "typing_metadata_for_turn": lambda *a: {},
          "_reply_anchor_for_event": lambda e: None, "_mark_notify_metadata": lambda m: m,
          "Platform": types.SimpleNamespace(TELEGRAM="telegram"), "_VIDEO_EXTS": {".mp4"}, "_IMAGE_EXTS": {".png"},
          "_plain_caption": lambda t: t, "ProcessingOutcome": types.SimpleNamespace(SUCCESS=1, FAILURE=2, CANCELLED=3)}
    fn = pick(files[FILES[2]], "_process_message_background", ns)
    started = []

    async def handler(event):
        if cancel:
            started.append(True)
            await asyncio.sleep(60)
        return handler_returns

    async def extract(response, *a, **kw):
        return types.SimpleNamespace(text_content=response, media_files=[], images=[], local_files=[],
                                     force_document_attachments=False, pre_extract=response)

    async def send_text(event, key, text, *a):
        sent.append(text)

    async def synth(text, src):
        return [os.path.join(tempfile.tempdir, "voice.ogg")], None

    async def play(*a):
        return True
    me = Fake(name="Telegram", platform="telegram", _active_sessions={}, _pending_messages={}, gateway_runner=None,
              _expected_cancelled_tasks=set(), _streaming_tts_completed_turns=set(), _background_tasks=set(),
              _message_handler=handler, _extract_response_content=extract, _send_final_text=send_text,
              _media_delivery_scope=lambda s: contextlib.nullcontext(), _unwrap_ephemeral=lambda r: (r, 0),
              _wants_auto_tts=lambda *a: tts, _synthesize_auto_tts=synth, _play_tts_file=play)
    event = types.SimpleNamespace(source=source, message_type="text", metadata={})

    async def main():
        task = asyncio.create_task(fn(me, event, SID))
        if cancel:
            while not started:
                await asyncio.sleep(0)
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        return task.cancelled()
    cancelled = asyncio.run(main())
    return sent, log, cancelled


def busy_followup(files):
    log = Log()
    accepted_var, commit_var = ContextVar("a", default=None), ContextVar("c", default=None)

    @dataclasses.dataclass
    class Source:
        chat_id: str = "c-1"

    @dataclasses.dataclass
    class Event:
        source: object

    async def nothing(*a, **kw):
        return None
    ns = {"logger": log, "asyncio": asyncio, "replace": dataclasses.replace, "busy_acceptance": accepted_var,
          "busy_commit": commit_var, "_move_marker": lambda a, b: None, "deliver_response": nothing,
          "settle_busy_arrival": lambda e: None, "close_observed_turn": nothing, "_run_own_post_delivery": nothing,
          "_hold_until_committed": lambda *a: None}
    fn = pick(files[FILES[3]], "dispatch_shared_busy", ns)

    async def handler(event):
        accepted_var.get().set_result(None)
        await asyncio.sleep(60)
    adapter = Fake(name="Telegram", _message_handler=handler, _background_tasks=set())

    async def main():
        await fn(adapter, Event(Source()), SID)
        task = next(iter(adapter._background_tasks))
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        return task.cancelled()
    return asyncio.run(main()), log


def said(log, *words):
    return any(all(w in m for w in words) for m in log.infos())


def path(name, before_run, after_run, words, same=lambda b, a: b[0] == a[0]):
    """``words`` is logged at INFO only after the patch, without the reply's text, and the outcome is unchanged."""
    before, after = before_run(), after_run()
    log_before, log_after = before[1], after[1]
    check(f"unpatched Hermes says nothing at INFO: {name}", not said(log_before, *words), log_before.rows)
    check(f"patched: logged at INFO with its reason: {name}", said(log_after, *words), log_after.rows)
    check(f"patched: no reply text in the log: {name}", not any(SECRET in m for _, m in log_after.rows), log_after.rows)
    check(f"patched: the outcome is unchanged: {name}", same(before, after), (before[0], after[0]))


n = f"({len(SECRET)} chars)"
path("turn handler, muted diagnostic turn", lambda: persistence(sources, True, False, SECRET),
     lambda: persistence(patched, True, False, SECRET), ("not sent", "muted", SID, n))
path("turn handler, already_sent", lambda: persistence(sources, False, True, SECRET),
     lambda: persistence(patched, False, True, SECRET), ("already_sent", SID, n))
out, log = persistence(patched, False, False, SECRET)
check("patched: a reply handed back for sending logs no such line", out == SECRET and not log.infos(), log.rows)
out, log = persistence(patched, False, True, "")
check("patched: nothing to report without a reply", out is None and not log.infos(), log.rows)

path("queued follow-up, muted turn", lambda: followup(sources, True, False), lambda: followup(patched, True, False),
     ("not sent", "muted", SID, n))
path("queued follow-up, interrupted turn", lambda: followup(sources, False, True), lambda: followup(patched, False, True),
     ("not sent", "interrupted", SID, n))

path("reply task, muted turn", lambda: reply_task(sources, muted=True), lambda: reply_task(patched, muted=True),
     ("not sent", "muted", SID))
path("reply task, empty handler result", lambda: reply_task(sources, handler_returns=None),
     lambda: reply_task(patched, handler_returns=None), ("empty/None response",))
path("reply task, reply as the voice caption", lambda: reply_task(sources, tts=True), lambda: reply_task(patched, tts=True),
     ("voice caption", SID, n))
path("reply task cancelled", lambda: reply_task(sources, cancel=True), lambda: reply_task(patched, cancel=True),
     ("cancelled", SID), same=lambda b, a: b[2] is True and a[2] is True)
sent, log, _ = reply_task(patched)
check("patched: a normal reply is sent and logs none of these", sent == [SECRET] and not log.infos(), (sent, log.rows))

path("busy follow-up task cancelled", lambda: busy_followup(sources), lambda: busy_followup(patched), ("cancelled", SID),
     same=lambda b, a: b[0] is True and a[0] is True)
check("patched: a settled reply with no adapter is logged",
      re.search(r"else:\n\s+logger\.info\('Reply not handed to delivery for admission %s: no adapter", patched[FILES[3]]) is not None
      and "Reply not handed to delivery" not in sources[FILES[3]])

print("FAILED: " + ", ".join(fails) if fails else "all ok")
sys.exit(1 if fails else 0)
