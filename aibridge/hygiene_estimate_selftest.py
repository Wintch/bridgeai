#!/usr/bin/env python3
"""Self-test for patches/hygiene_estimate.py (session hygiene must not compress on a rough guess of the size).

It applies the patch to a copy of the PINNED Hermes gateway/run_turn_hygiene.py (the commit in Dockerfile.hermes-agent, read with `git show`
from HERMES_SRC_REPO, default /mnt/nvme/bridgeai-build/hermes-src, or from a tree in HERMES_SRC_TREE), or to a stand-in holding the anchors
verbatim when no Hermes source is on this machine. Then it runs the REAL patched `_hmwa_hygiene_plan` (taken out of the patched file, with
Hermes's helpers stubbed; the token estimator is a stand-in that counts characters/4 and honours `charge_stale_thinking` like Hermes's) and
checks when it asks for a compression. Nothing is written outside a temp folder. Run: python3 -I hygiene_estimate_selftest.py
"""
import ast
import asyncio
import atexit
import dataclasses
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "hygiene_estimate.py")
fails, count = [], 0


def check(name, cond, detail=""):
    global count
    count += 1
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[:400]))
    if not cond:
        fails.append(name)


tmp = tempfile.mkdtemp(prefix="hygest-")
atexit.register(shutil.rmtree, tmp, True)

STANDIN = '''"""Stand-in of Hermes's gateway/run_turn_hygiene.py: the patch's anchors, verbatim."""
import dataclasses
import logging
import time
from contextlib import suppress

logger = logging.getLogger("gateway.run")


class GatewayTurnHygieneMixin:
    @dataclasses.dataclass
    class _HygienePlan:
        needs_compress: bool
        approx_tokens: int
        msg_count: int
        warn_token_threshold: int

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

        if _needs_compress:
            _store = getattr(self, "persistence", None)
            if _store is not None:
                _needs_compress = False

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
'''


def pinned_source():
    """(text, where) of the pinned gateway/run_turn_hygiene.py, or (None, why)."""
    tree = os.environ.get("HERMES_SRC_TREE")
    if tree and os.path.isfile(os.path.join(tree, "gateway", "run_turn_hygiene.py")):
        return open(os.path.join(tree, "gateway", "run_turn_hygiene.py"), encoding="utf-8").read(), "tree " + tree
    m = re.search(r"--commit ([0-9a-f]{40})", open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())
    repo = os.environ.get("HERMES_SRC_REPO", "/mnt/nvme/bridgeai-build/hermes-src")
    if not m or not os.path.isdir(repo):
        return None, "no Hermes source here"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(["git", "-C", repo, "show", f"{m.group(1)}:gateway/run_turn_hygiene.py"], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        return None, f"commit {m.group(1)[:9]} not in {repo}"
    return r.stdout, f"pinned {m.group(1)[:9]} from {repo}"


src, where = pinned_source()
real = src is not None
if not real:
    print(f"note: {where}: the stand-in with the anchors is patched instead of the pinned file")
    src = STANDIN
path = os.path.join(tmp, "run_turn_hygiene.py")
open(path, "w", encoding="utf-8").write(src)

# ---------------------------------------------------------------- the patch itself
r = subprocess.run([sys.executable, "-I", PATCH, path], capture_output=True, text=True)
check(f"the patch applies to the {'pinned file (' + where + ')' if real else 'stand-in'}", r.returncode == 0 and "applied" in r.stdout, r.stdout + r.stderr)
patched = open(path, encoding="utf-8").read()
check("the three edits are there, once each", patched.count("aibridge-patch: hygiene_estimate") == 2 and "charge_stale_thinking=False" in patched
      and "int(_aibridge_pct * 100)" in patched)
again = subprocess.run([sys.executable, "-I", PATCH, path], capture_output=True, text=True)
check("applying it twice makes no second edit", again.returncode == 0 and "already applied" in again.stdout and open(path, encoding="utf-8").read() == patched, again.stdout)
check("the patched module compiles", compile(patched, path, "exec") is not None)
check("no temp file is left beside the patched file", os.listdir(tmp) == ["run_turn_hygiene.py"], os.listdir(tmp))

# a changed upstream line fails loudly and leaves the file as it was
for label, old in (("rough-estimate line", "estimate_messages_tokens_rough(history), \"estimated\""),
                   ("needs-compress line", "_needs_compress = _approx_tokens >= _compress_token_threshold"),
                   ("log line", "int(hs.threshold_pct * 100)")):
    bad = os.path.join(tmp, "bad.py")
    text = src.replace(old, "XX" + old[2:])
    open(bad, "w", encoding="utf-8").write(text)
    r = subprocess.run([sys.executable, "-I", PATCH, bad], capture_output=True, text=True)
    check(f"a Hermes without the {label} fails the build loudly, file untouched",
          r.returncode != 0 and "patch failed" in (r.stdout + r.stderr) and "expected 1 match, found 0" in (r.stdout + r.stderr)
          and open(bad, encoding="utf-8").read() == text, r.stderr)
dup = os.path.join(tmp, "dup.py")
open(dup, "w", encoding="utf-8").write(src + "\n" + "\n".join(l for l in src.splitlines() if "int(hs.threshold_pct * 100)" in l) + "\n")
r = subprocess.run([sys.executable, "-I", PATCH, dup], capture_output=True, text=True)
check("two matches fail too", r.returncode != 0 and "found 2" in (r.stdout + r.stderr), r.stderr)
nofn = os.path.join(tmp, "nofn.py")
open(nofn, "w", encoding="utf-8").write("import os\n")
r = subprocess.run([sys.executable, "-I", PATCH, nofn], capture_output=True, text=True)
check("a file without the function fails", r.returncode != 0 and "patch failed" in (r.stdout + r.stderr), r.stderr)

# ---------------------------------------------------------------- run the real patched function with stubs
tree = ast.parse(patched)
fn = next(n for c in tree.body if isinstance(c, ast.ClassDef) for n in c.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "_hmwa_hygiene_plan")
fn_src = "import time\nfrom contextlib import suppress\nlogger = LOGGER\n" + "\n".join(
    l[4:] if l.startswith("    ") else l for l in ast.get_source_segment(patched, fn, padded=True).splitlines())

CTX = 128_000
CHARS_PER_TOKEN = 4


def tok(text):
    return (len(str(text)) + 3) // CHARS_PER_TOKEN


def estimate_messages_tokens_rough(messages, *, charge_stale_thinking=True):
    """Stand-in with Hermes's contract: stale reasoning (every assistant message but the newest) is counted only when charged."""
    newest = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].get("role") == "assistant"), -1)
    total = 0
    for i, m in enumerate(messages):
        total += tok(m.get("content") or "")
        if charge_stale_thinking or i == newest:
            total += tok(m.get("reasoning") or "")
    return total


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
logger = logging.getLogger("hygest-test")
logger.setLevel(logging.INFO)
logger.addHandler(handler)
logger.propagate = False

anchor_value = [None]
for name, attrs in {
        "agent": {},
        "agent.model_metadata": {"estimate_messages_tokens_rough": estimate_messages_tokens_rough,
                                 "get_model_context_length_async": get_model_context_length_async},
        "agent.image_token_cost": {"image_cost_context": lambda c: __import__("contextlib").nullcontext(),
                                   "learned_image_token_cost": lambda m, b: 0},
        "agent.usage_anchor": {"persisted_anchor_tokens": lambda *a, **k: anchor_value[0]}}.items():
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod

ns = {"LOGGER": logger}
exec(compile(fn_src, "patched_plan", "exec"), ns)
plan_fn = ns["_hmwa_hygiene_plan"]


class Host:
    persistence = None
    _HygienePlan = Plan

    async def _session_has_compression_in_flight(self, key):
        return False


def plan(history, last_prompt_tokens=0, anchored=None, hard_limit=5000, pct=0.85):
    anchor_value[0] = anchored
    hs = types.SimpleNamespace(model="m", base_url="", api_key="", config_context_length=None, provider="", threshold_pct=pct, hard_msg_limit=hard_limit)
    entry = types.SimpleNamespace(last_prompt_tokens=last_prompt_tokens, session_id="s")
    handler.lines.clear()
    return asyncio.run(plan_fn(Host(), hs, history, entry, "k"))


def session(visible_tokens, reasoning_tokens=0, turns=20):
    """`turns` assistant messages: the visible text sums to `visible_tokens`, the reasoning (on each) to `reasoning_tokens`."""
    msgs = []
    for _ in range(turns):
        msgs.append({"role": "user", "content": "q"})
        msgs.append({"role": "assistant", "content": "a" * (visible_tokens * CHARS_PER_TOKEN // turns),
                     "reasoning": "r" * (reasoning_tokens * CHARS_PER_TOKEN // turns)})
    return msgs


# a session whose old reasoning is most of the old estimate: ~60k visible, ~200k reasoning (the rough estimate with stale thinking
# charged is ~260k, over the whole window; what travels is ~60k + the newest turn's reasoning)
heavy = session(60_000, reasoning_tokens=200_000)
old_style = estimate_messages_tokens_rough(heavy)
check("(setup) charging stale thinking would over-count this session past the whole window", old_style > CTX, old_style)
p = plan(heavy)
check("estimate source: stale thinking is not charged (a ~60k session is not read as 260k)", p.approx_tokens < 75_000 and p.approx_tokens < old_style / 3, p.approx_tokens)
check("estimate source: no compression of a session that really is far below the window", p.needs_compress is False and not handler.lines, handler.lines)

# the estimate itself between 85% and 100% of the window: no compression on a guess ...
big = session(int(CTX * 0.92))
p = plan(big)
check("estimate at 92% of the window does not compress (it did at 85%)", p.needs_compress is False and 0.85 * CTX < p.approx_tokens < CTX, (p.needs_compress, p.approx_tokens))
# ... and at the full window it does, with a log line that says the real threshold
huge = session(int(CTX * 1.05))
p = plan(huge)
check("estimate at the full window compresses", p.needs_compress is True and p.approx_tokens >= CTX, (p.needs_compress, p.approx_tokens))
check("the log line names the threshold used: 100% of the window", len(handler.lines) == 1 and "(estimated)" in handler.lines[0]
      and "threshold: 100% of 128,000 = 128,000 tokens" in handler.lines[0], handler.lines)
exact = [{"role": "user", "content": "x" * (CTX * CHARS_PER_TOKEN)}]
check("exactly the window compresses, one token less does not", plan(exact).needs_compress is True
      and plan([{"role": "user", "content": "x" * ((CTX - 1) * CHARS_PER_TOKEN)}]).needs_compress is False)

# real counts keep 0.85
small = session(1_000)
p = plan(small, last_prompt_tokens=int(CTX * 0.85))
check("actual count at 85% compresses", p.needs_compress is True and p.approx_tokens == int(CTX * 0.85), (p.needs_compress, p.approx_tokens))
check("actual count: the log line says 85%", len(handler.lines) == 1 and "(actual)" in handler.lines[0] and "threshold: 85% of 128,000 = 108,800 tokens" in handler.lines[0], handler.lines)
check("actual count just below 85% does not", plan(small, last_prompt_tokens=int(CTX * 0.85) - 1).needs_compress is False)
p = plan(small, anchored=int(CTX * 0.9))
check("anchored count at 90% compresses", p.needs_compress is True and "(anchored)" in handler.lines[0] and "threshold: 85%" in handler.lines[0], handler.lines)
check("anchored count at 80% does not", plan(small, anchored=int(CTX * 0.8)).needs_compress is False)
check("actual wins over the anchor", plan(small, last_prompt_tokens=10, anchored=int(CTX * 0.99)).needs_compress is False)
check("a configured threshold_pct still applies to real counts", plan(small, last_prompt_tokens=int(CTX * 0.6), pct=0.5).needs_compress is True)

# the hard message limit is unchanged, for every source
tiny = [{"role": "user", "content": "hi"}] * 60
check("hard message limit compresses on an estimate far below any threshold", plan(tiny, hard_limit=60).needs_compress is True)
check("hard message limit compresses on a small actual count", plan(tiny, last_prompt_tokens=50, hard_limit=60).needs_compress is True)
check("one message under the hard limit does not", plan(tiny, hard_limit=61).needs_compress is False)

# the cooldown and in-flight guards still run after the decision
class Busy(Host):
    async def _session_has_compression_in_flight(self, key):
        return True


anchor_value[0] = None
hs = types.SimpleNamespace(model="m", base_url="", api_key="", config_context_length=None, provider="", threshold_pct=0.85, hard_msg_limit=5000)
check("a compression already in flight still stops it", asyncio.run(plan_fn(Busy(), hs, huge, types.SimpleNamespace(last_prompt_tokens=0, session_id="s"), "k")).needs_compress is False)

sys.exit(1 if fails else (print(f"\n{count} checks ok") or 0))
