#!/usr/bin/env python3
"""Self-test for patches/hygiene_api_history.py (hygiene does not size a transcript an API turn does not send; a turn without a usage
reading keeps the stored token count).

It applies the patch to copies of the PINNED Hermes gateway files (the commit in Dockerfile.hermes-agent, read with `git show` from
HERMES_SRC_REPO, default /mnt/nvme/bridgeai-build/hermes-src, or from a tree in HERMES_SRC_TREE), or to stand-ins holding the anchors
verbatim when no Hermes source is on this machine; alone, after patches/hygiene_estimate.py and before it. Then it runs the REAL patched
`_hmwa_hygiene_plan` and `_hmwa_persist_turn_transcript` and the real `SessionStore.update_session` (taken out of the files, with Hermes's
helpers stubbed) and checks what they decide and store. Nothing is written outside a temp folder.
Run: python3 -I hygiene_api_history_selftest.py
"""
import ast
import asyncio
import atexit
import contextvars
import dataclasses
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import types

HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "hygiene_api_history.py")
P32 = os.path.join(HERE, "patches", "hygiene_estimate.py")
MARK = "aibridge-patch: hygiene_api_history"
fails, count = [], 0


def check(name, cond, detail=""):
    global count
    count += 1
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[:400]))
    if not cond:
        fails.append(name)


tmp = tempfile.mkdtemp(prefix="hygapi-")
atexit.register(shutil.rmtree, tmp, True)

# ---------------------------------------------------------------- stand-ins (the anchors, verbatim), used only without a Hermes source
STANDIN = {
    "gateway/run_turn_hygiene.py": '''"""Stand-in of Hermes's gateway/run_turn_hygiene.py."""
import dataclasses
import logging
import time
from contextlib import suppress

logger = logging.getLogger("gateway.run")


class GatewayTurnHygieneMixin:
    async def _hmwa_hygiene_plan(self, hs, history, session_entry, session_key):
        from agent.model_metadata import estimate_messages_tokens_rough, get_model_context_length_async
        _hyg_context_length = await get_model_context_length_async(
            hs.model, base_url=hs.base_url or "", api_key=hs.api_key or "",
            config_context_length=hs.config_context_length, provider=hs.provider or "",
        )
        _compress_token_threshold = int(_hyg_context_length * hs.threshold_pct)
        _warn_token_threshold = int(_hyg_context_length * 0.95)
        _msg_count = len(history)
        from agent.image_token_cost import image_cost_context, learned_image_token_cost
        _anchored = None
        with image_cost_context(learned_image_token_cost(hs.model, hs.base_url)):
            if session_entry.last_prompt_tokens <= 0:
                from agent.usage_anchor import persisted_anchor_tokens
                _store = getattr(self, "persistence", None)
                _anchored = persisted_anchor_tokens(_store, session_entry.session_id, history, persistence=_store)
            if session_entry.last_prompt_tokens > 0:
                _approx_tokens, _token_source = session_entry.last_prompt_tokens, "actual"
            elif _anchored is not None:
                _approx_tokens, _token_source = _anchored, "anchored"
            else:
                _approx_tokens, _token_source = estimate_messages_tokens_rough(history), "estimated"

        _needs_compress = _approx_tokens >= _compress_token_threshold or _msg_count >= hs.hard_msg_limit

        if _needs_compress and await self._session_has_compression_in_flight(session_key):
            _needs_compress = False

        if _needs_compress:
            logger.info(
                "Session hygiene: %s messages, ~%s tokens (%s) — auto-compressing "
                "(threshold: %s%% of %s = %s tokens)",
                _msg_count, f"{_approx_tokens:,}", _token_source,
                int(hs.threshold_pct * 100), f"{_hyg_context_length:,}", f"{_compress_token_threshold:,}",
            )
        return self._HygienePlan(_needs_compress, _approx_tokens, _msg_count, _warn_token_threshold)

    async def _hmwa_hygiene_wait_for_summary(self, attempt, hs, session_entry):
        pass
''',
    "gateway/run_turn_persistence.py": '''"""Stand-in of Hermes's gateway/run_turn_persistence.py."""
import logging
import time
from gateway.config import Platform

logger = logging.getLogger("gateway.run")


class GatewayTurnPersistenceMixin:
    async def _hmwa_persist_turn_transcript(
        self, *, event, source, session_entry, session_key, agent_result, agent_messages,
        prepared, response, agent_failed_early, hidden_reasoning_incomplete, is_context_overflow_failure,
    ):
        store = self.async_session_store
        sid = session_entry.session_id
        if is_context_overflow_failure:
            pass
        elif agent_failed_early or hidden_reasoning_incomplete:
            await store.append_to_transcript(sid, {"role": "user"})
        else:
            for msg in agent_messages[agent_result.get("history_offset", 0):]:
                await store.append_to_transcript(sid, msg)

        # The agent persists token counts/model itself; keep only last_prompt_tokens for hygiene.
        await store.update_session(
            session_entry.session_key, last_prompt_tokens=agent_result.get("last_prompt_tokens", 0),
            touch_activity=not bool(getattr(event, "internal", False)),
        )
        await self._refresh_agent_cache_message_count(session_key, sid)

    async def _hmwa_retain_content_policy_refused_turn(self, sid, session_key, boundary_row_id=None):
        pass
''',
    "gateway/session.py": '''"""Stand-in of Hermes's gateway/session.py."""
class SessionStore:
    def update_session(
        self, session_key: str, last_prompt_tokens: int | None = None, touch_activity: bool = True,
    ) -> None:
        with self._lock:
            entry = self._entry_locked(session_key)
            if entry is None:
                return
            if touch_activity:
                entry.updated_at = _now()
            if last_prompt_tokens is not None:
                entry.last_prompt_tokens = last_prompt_tokens
        self._save_entry(session_key)
''',
    "gateway/session_api_turn.py": "from contextvars import ContextVar\n"
                                   "api_execution: ContextVar[dict | None] = ContextVar('api_execution', default=None)\n",
    "gateway/run_turn_runner.py": "class R:\n    def _load_turn_history(self, agent, reused_cached_agent):\n"
                                  "        api = api_execution.get()\n"
                                  "        if api is not None and api['history'] is not None:\n"
                                  "            from gateway.run import _collect_history_media_paths\n"
                                  "            history = api['history']\n"
                                  "            return history\n",
}
FILES = tuple(STANDIN)


def pinned_sources():
    """({relpath: text}, where) of the pinned files, or (None, why)."""
    tree = os.environ.get("HERMES_SRC_TREE")
    if tree and all(os.path.isfile(os.path.join(tree, f)) for f in FILES):
        return {f: open(os.path.join(tree, f), encoding="utf-8").read() for f in FILES}, "tree " + tree
    m = re.search(r"--commit ([0-9a-f]{40})", open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())
    repo = os.environ.get("HERMES_SRC_REPO", "/mnt/nvme/bridgeai-build/hermes-src")
    if not m or not os.path.isdir(repo):
        return None, "no Hermes source here"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = {}
    for f in FILES:
        r = subprocess.run(["git", "-C", repo, "show", f"{m.group(1)}:{f}"], capture_output=True, text=True, env=env)
        if r.returncode != 0:
            return None, f"commit {m.group(1)[:9]} or {f} not in {repo}"
        out[f] = r.stdout
    return out, f"pinned {m.group(1)[:9]} from {repo}"


src, where = pinned_sources()
real = src is not None
if not real:
    print(f"note: {where}: stand-ins with the anchors are patched instead of the pinned files")
    src = dict(STANDIN)


def tree_copy(name, files=None):
    """A gateway folder under tmp/name with the given texts; returns (hygiene path, persistence path)."""
    gw = os.path.join(tmp, name, "gateway")
    os.makedirs(gw, exist_ok=True)
    for f, text in (files or src).items():
        open(os.path.join(tmp, name, f), "w", encoding="utf-8").write(text)
    return os.path.join(gw, "run_turn_hygiene.py"), os.path.join(gw, "run_turn_persistence.py")


def run(script, *args):
    r = subprocess.run([sys.executable, "-I", script, *args], capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def read(p):
    return open(p, encoding="utf-8").read()


# ---------------------------------------------------------------- the patch itself
hyg, per = tree_copy("alone")
rc, out = run(PATCH, hyg, per)
label = "pinned files (" + where + ")" if real else "stand-ins"
check(f"the patch applies alone to the {label}", rc == 0 and "hygiene_api_history: applied" in out, out)
alone_hyg, alone_per = read(hyg), read(per)
check("one marker in each file", alone_hyg.count(MARK) == 1 and alone_per.count(MARK) == 1)
check("the persistence update no longer reads the turn's value with a 0 default",
      'last_prompt_tokens=agent_result.get("last_prompt_tokens", 0)' not in alone_per and "last_prompt_tokens=_aibridge_lpt," in alone_per)
check("both patched files compile", compile(alone_hyg, hyg, "exec") is not None and compile(alone_per, per, "exec") is not None)
rc, out = run(PATCH, hyg, per)
check("applying it twice makes no second edit", rc == 0 and "already applied" in out and read(hyg) == alone_hyg and read(per) == alone_per, out)
check("no temp file is left beside the patched files",
      sorted(os.listdir(os.path.dirname(hyg))) == sorted(os.path.basename(f) for f in FILES), os.listdir(os.path.dirname(hyg)))
check("the other gateway files are left as they were", all(read(os.path.join(tmp, "alone", f)) == src[f] for f in FILES[2:]))

# with patch #32, both orders: the same file, and #32's lines untouched
hyg2, per2 = tree_copy("after32")
rc32, out32 = run(P32, hyg2)
rc, out = run(PATCH, hyg2, per2)
check("after hygiene_estimate it applies", rc32 == 0 and rc == 0 and "hygiene_api_history: applied" in out, out32 + out)
both = read(hyg2)
hyg3, per3 = tree_copy("before32")
rc, out = run(PATCH, hyg3, per3)
rc32, out32 = run(P32, hyg3)
check("hygiene_estimate also applies on top of it (the build order does not matter)", rc == 0 and rc32 == 0 and "applied" in out32, out + out32)
check("both orders give the same file", read(hyg3) == both)
only32 = os.path.join(tmp, "only32.py")
open(only32, "w", encoding="utf-8").write(src["gateway/run_turn_hygiene.py"])
run(P32, only32)
lines32 = [l for l in read(only32).splitlines() if "aibridge-patch: hygiene_estimate" in l or "_aibridge_pct" in l or "charge_stale_thinking=False" in l]
check("every line of hygiene_estimate is still there, unchanged", lines32 and all(both.splitlines().count(l) == read(only32).splitlines().count(l) for l in lines32), lines32)
import importlib.util
_spec = importlib.util.spec_from_file_location("hygiene_api_history_patch", PATCH)
patch_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(patch_mod)
check("taking this patch's block out gives hygiene_estimate's file back", both.replace(patch_mod.NEW_DECIDE, patch_mod.OLD_DECIDE) == read(only32))

# a changed upstream line fails loudly and leaves both files as they were
OLD_DECIDE = "_needs_compress = _approx_tokens >= _compress_token_threshold or _msg_count >= hs.hard_msg_limit"
OLD_UPDATE = 'last_prompt_tokens=agent_result.get("last_prompt_tokens", 0),'
cases = (
    ("needs-compress line", "gateway/run_turn_hygiene.py", lambda t: t.replace(OLD_DECIDE, "XX" + OLD_DECIDE[2:]), "found 0"),
    ("needs-compress line twice", "gateway/run_turn_hygiene.py",
     lambda t: t + "\n" + "\n".join(l for l in t.splitlines() if OLD_DECIDE in l) + "\n", "found 2"),
    ("last_prompt_tokens update", "gateway/run_turn_persistence.py", lambda t: t.replace(OLD_UPDATE, OLD_UPDATE.replace(", 0)", ", None)")), "found 0"),
    ("last_prompt_tokens update twice", "gateway/run_turn_persistence.py",
     lambda t: t.replace("        await store.update_session(\n", "        await store.update_session(\n            session_entry.session_key, last_prompt_tokens=agent_result.get(\"last_prompt_tokens\", 0),\n            touch_activity=True,\n        )\n        await store.update_session(\n", 1), "found 2"),
    ("api_execution context variable", "gateway/session_api_turn.py", lambda t: t.replace("api_execution: ContextVar", "api_exec: ContextVar"), "found 0"),
    ("runner's client-history branch", "gateway/run_turn_runner.py", lambda t: t.replace("history = api['history']", "history = list(api['history'])"), "found 0"),
    ("hygiene plan method", "gateway/run_turn_hygiene.py", lambda t: t.replace("def _hmwa_hygiene_plan(", "def _other_plan("), "no longer in"),
    ("persistence method", "gateway/run_turn_persistence.py", lambda t: t.replace("def _hmwa_persist_turn_transcript(", "def _other_persist("), "no longer in"),
)
for i, (what, f, change, expect) in enumerate(cases):
    files = dict(src)
    files[f] = change(files[f])
    h, p = tree_copy(f"bad{i}", files)
    before = (read(h), read(p))
    rc, out = run(PATCH, h, p)
    check(f"a Hermes with a changed {what} fails the build loudly, both files untouched",
          rc != 0 and "patch failed" in out and expect in out and (read(h), read(p)) == before, out)
h, p = tree_copy("nofile")
os.unlink(os.path.join(os.path.dirname(h), "session_api_turn.py"))
rc, out = run(PATCH, h, p)
check("a Hermes without gateway/session_api_turn.py fails too", rc != 0 and "patch failed" in out and "found 0" in out, out)
rc, out = run(PATCH, h)
check("a missing argument prints the usage", rc != 0 and "usage:" in out, out)


# ---------------------------------------------------------------- run the real patched functions with stubs
def method(text, cls_fn, prelude):
    tree = ast.parse(text)
    fn = next(n for c in tree.body if isinstance(c, ast.ClassDef) for n in c.body
              if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == cls_fn)
    body = "\n".join(l[4:] if l.startswith("    ") else l for l in ast.get_source_segment(text, fn, padded=True).splitlines())
    ns = {}
    exec(compile(prelude + body, cls_fn, "exec"), ns)
    return ns[cls_fn]


CTX = 128_000
CHARS_PER_TOKEN = 4


def estimate_messages_tokens_rough(messages, *, charge_stale_thinking=True):
    return sum((len(str(m.get("content") or "")) + 3) // CHARS_PER_TOKEN for m in messages)


async def get_model_context_length_async(model, **kw):
    return CTX


@dataclasses.dataclass
class Plan:
    needs_compress: bool
    approx_tokens: int
    msg_count: int
    warn_token_threshold: int


class Records(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


handler = Records()
logger = logging.getLogger("hygapi-test")
logger.setLevel(logging.INFO)
logger.addHandler(handler)
logger.propagate = False

api_execution = contextvars.ContextVar("api_execution", default=None)
anchor_value = [None]
for name, attrs in {
        "agent": {}, "gateway": {},
        "agent.model_metadata": {"estimate_messages_tokens_rough": estimate_messages_tokens_rough,
                                 "get_model_context_length_async": get_model_context_length_async},
        "agent.image_token_cost": {"image_cost_context": lambda c: __import__("contextlib").nullcontext(),
                                   "learned_image_token_cost": lambda m, b: 0},
        "agent.usage_anchor": {"persisted_anchor_tokens": lambda *a, **k: anchor_value[0]},
        "gateway.session_api_turn": {"api_execution": api_execution},
        "gateway.run": {"_resolve_gateway_model": lambda: "m"}}.items():
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod

PRELUDE = "import time\nfrom contextlib import suppress\nlogger = __import__('logging').getLogger('hygapi-test')\n"
plan_both = method(both, "_hmwa_hygiene_plan", PRELUDE)
plan_alone = method(alone_hyg, "_hmwa_hygiene_plan", PRELUDE)


class Host:
    persistence = None
    _HygienePlan = Plan

    async def _session_has_compression_in_flight(self, key):
        return False


def plan(history, last_prompt_tokens=0, api=None, hard_limit=5000, fn=None):
    anchor_value[0] = None
    hs = types.SimpleNamespace(model="m", base_url="", api_key="", config_context_length=None, provider="", threshold_pct=0.85,
                               hard_msg_limit=hard_limit)
    entry = types.SimpleNamespace(last_prompt_tokens=last_prompt_tokens, session_id="s")
    handler.lines.clear()
    token = api_execution.set(api)
    try:
        return asyncio.run((fn or plan_both)(Host(), hs, history, entry, "k"))
    finally:
        api_execution.reset(token)


def msgs(tokens, n=40):
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": "a" * (tokens * CHARS_PER_TOKEN // n)} for i in range(n)]


stored_huge, stored_92 = msgs(int(CTX * 1.05)), msgs(int(CTX * 0.92))
client = msgs(30_000, n=10)
API_CLIENT = {"history": client, "settings": {}}
API_STORED = {"history": None, "settings": {}}

# a normal (Telegram) turn: unchanged, still #32's rules on the stored transcript
p = plan(stored_huge)
check("normal turn: an estimate over the whole window still compresses", p.needs_compress is True and len(handler.lines) == 1
      and "(estimated)" in handler.lines[0] and "100% of 128,000" in handler.lines[0], handler.lines)
check("normal turn: an estimate at 92% still does not (hygiene_estimate's rule)", plan(stored_92).needs_compress is False and not handler.lines)
p = plan(msgs(1000), last_prompt_tokens=int(CTX * 0.9))
check("normal turn: a real count at 90% still compresses at 85%", p.needs_compress is True and "(actual)" in handler.lines[0], handler.lines)
check("normal turn: the hard message limit still compresses", plan(msgs(10, n=60), hard_limit=60).needs_compress is True)

# an API turn that asks for the stored history (no client list): unchanged
check("API turn without client history: an estimate over the window compresses", plan(stored_huge, api=API_STORED).needs_compress is True)
check("API turn without client history: a real count at 90% compresses", plan(msgs(1000), last_prompt_tokens=int(CTX * 0.9), api=API_STORED).needs_compress is True)

# an API turn that carries the client's history: the stored transcript's tokens no longer decide
p = plan(stored_huge, api=API_CLIENT)
check("API turn with client history: a stored transcript over the window is not compressed", p.needs_compress is False, p)
check("... and one log line says why, with both sizes", len(handler.lines) == 1 and "not compressed" in handler.lines[0]
      and f"{len(stored_huge)} stored messages" in handler.lines[0] and f"({len(client)} messages)" in handler.lines[0], handler.lines)
check("... the plan still reports the stored transcript's size", p.approx_tokens >= CTX and p.msg_count == len(stored_huge), p)
check("API turn with client history: a real count at 90% does not compress either",
      plan(msgs(1000), last_prompt_tokens=int(CTX * 0.9), api=API_CLIENT).needs_compress is False)
check("API turn with client history under every threshold: no compression and no log line",
      plan(msgs(1000), api=API_CLIENT).needs_compress is False and not handler.lines)
check("API turn with an EMPTY client history list counts as client history", plan(stored_huge, api={"history": [], "settings": {}}).needs_compress is False)
p = plan(msgs(10, n=60), api=API_CLIENT, hard_limit=60)
check("API turn with client history: the hard message limit still compresses the stored rows", p.needs_compress is True
      and len(handler.lines) == 1 and "over the message limit, the API client sends its own history" in handler.lines[0], handler.lines)
check("one message under the hard limit does not", plan(msgs(10, n=60), api=API_CLIENT, hard_limit=61).needs_compress is False)


class Broken:
    def get(self, key, default=None):
        raise RuntimeError("boom")


check("an unreadable API record falls back to upstream's decision", plan(stored_huge, api=Broken()).needs_compress is True)

# without patch #32 (this patch alone) the same split holds, on upstream's 0.85 rule
check("alone: a normal turn estimated at 92% compresses (upstream 0.85)", plan(stored_92, fn=plan_alone).needs_compress is True)
check("alone: the same transcript on an API turn with client history does not", plan(stored_92, api=API_CLIENT, fn=plan_alone).needs_compress is False)
check("alone: the hard limit still compresses on that API turn", plan(msgs(10, n=60), api=API_CLIENT, hard_limit=60, fn=plan_alone).needs_compress is True)

# ---------------------------------------------------------------- persistence: the real _hmwa_persist_turn_transcript + update_session
persist = method(alone_per, "_hmwa_persist_turn_transcript",
                 "import time\nimport logging\nlogger = logging.getLogger('hygapi-test')\n"
                 "class Platform:\n    LOCAL = 'local'\n")
update_session = method(src["gateway/session.py"], "update_session", "")


class Entry:
    def __init__(self, n):
        self.session_key, self.session_id, self.last_prompt_tokens, self.updated_at = "k", "s", n, 0
        self.origin, self.display_name, self.transport_profile = None, None, None


class SyncStore:
    """SessionStore with Hermes's real update_session; the rest stubbed."""
    update_session = update_session

    def __init__(self, entry):
        self._lock, self._entries, self.saved = threading.RLock(), {"k": entry}, 0

    def _entry_locked(self, key):
        return self._entries.get(key)

    def _save_entry(self, key):
        self.saved += 1

    def _record_gateway_session_peer(self, *a, **k):
        pass


class AsyncStore:
    def __init__(self, sync):
        self.sync, self.rows = sync, []

    async def update_session(self, *a, **k):
        self.sync.update_session(*a, **k)

    async def append_to_transcript(self, sid, row, skip_db=False):
        self.rows.append(row)

    async def has_platform_message_id(self, sid, mid):
        return False


class Gateway:
    _session_db = None

    def __init__(self, store):
        self.async_session_store = store

    def _hmwa_user_transcript_entry(self, event, prepared, ts):
        return {"role": "user", "content": "q"}

    def _hmwa_failed_turn_notice(self, result):
        return "failed"

    async def _hmwa_close_failed_turn(self, sid, notice):
        pass

    async def _hmwa_retain_content_policy_refused_turn(self, *a, **k):
        pass

    async def _refresh_agent_cache_message_count(self, key, sid):
        pass


update_session.__globals__["_now"] = lambda: 1


def persist_turn(stored, result, failed=False, overflow=False, entry=None):
    entry = entry or Entry(stored)
    store = AsyncStore(SyncStore(entry))
    event = types.SimpleNamespace(internal=False, message_id=None, get_command=lambda: None)
    source = types.SimpleNamespace(platform="telegram")
    prepared = types.SimpleNamespace(history=[{"role": "user", "content": "old"}])
    asyncio.run(persist(Gateway(store), event=event, source=source, session_entry=entry, session_key="k", agent_result=result,
                        agent_messages=[{"role": "user", "content": "old"}, {"role": "assistant", "content": "a"}], prepared=prepared,
                        response="a", agent_failed_early=failed, hidden_reasoning_incomplete=False, is_context_overflow_failure=overflow))
    return entry, store


e, s = persist_turn(46_824, {"last_prompt_tokens": 51_000, "history_offset": 1})
check("a turn with a real reading stores it", e.last_prompt_tokens == 51_000 and s.sync.saved == 1 and e.updated_at == 1, vars(e))
for label, result, kw in (("0", {"last_prompt_tokens": 0}, {"failed": True}),
                          ("no value", {}, {"failed": True}),
                          ("None", {"last_prompt_tokens": None}, {"failed": True}),
                          ("-2", {"last_prompt_tokens": -2}, {"failed": True}),
                          ("True", {"last_prompt_tokens": True}, {"failed": True}),
                          ("0 after a context overflow", {"last_prompt_tokens": 0}, {"overflow": True}),
                          ("0 on a completed turn with no usage", {"last_prompt_tokens": 0, "history_offset": 1}, {})):
    e, s = persist_turn(46_824, result, **kw)
    check(f"a turn ending with {label} keeps the stored real count (and still saves the entry and its activity)",
          e.last_prompt_tokens == 46_824 and s.sync.saved == 1 and e.updated_at == 1, vars(e))
e, _ = persist_turn(46_824, {"last_prompt_tokens": -1, "history_offset": 1})
check("the agent's compression mark (-1) still resets the stored count", e.last_prompt_tokens == -1, vars(e))
e, _ = persist_turn(46_824, {"last_prompt_tokens": -1}, failed=True)
check("... also when the turn then failed", e.last_prompt_tokens == -1, vars(e))
live = Entry(46_824)
live.last_prompt_tokens = 0  # what hygiene's own compression does to the live entry (run_turn_hygiene.py)
e, _ = persist_turn(None, {"last_prompt_tokens": 0}, failed=True, entry=live)
check("hygiene's own reset to 0 survives a failed turn that brings no reading", e.last_prompt_tokens == 0, vars(e))
e, _ = persist_turn(None, {"last_prompt_tokens": 38_557, "history_offset": 1}, entry=Entry(0))
check("a fresh entry (0) takes the first real reading", e.last_prompt_tokens == 38_557, vars(e))
e, _ = persist_turn(0, {"last_prompt_tokens": 0}, failed=True)
check("a fresh entry stays 0 when the turn brings no reading", e.last_prompt_tokens == 0, vars(e))

sys.exit(1 if fails else (print(f"\n{count} checks ok") or 0))
