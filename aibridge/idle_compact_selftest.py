#!/usr/bin/env python3
"""Selftest for patches/idle_compact.py: a compaction that fails says why in the log (message and code locations), without keys or
conversation text.

The patch runs on the pinned gateway/run.py (read with `git show` from HERMES_SRC_REPO, default /var/lib/bridgeai-build/hermes-src, or
from a tree in HERMES_SRC_TREE), or on a stand-in holding the anchors when no Hermes source is on this machine. The chore it adds is
taken out of the patched file and run with a fake runner.

Run from anywhere:  python3 -I idle_compact_selftest.py
"""
import ast, asyncio, json, os, re, subprocess, sys, tempfile, threading, time, types
import atexit as _a, shutil as _s, signal as _g
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_a.register(_s.rmtree, tempfile.tempdir, True)
_g.signal(_g.SIGTERM, lambda *_: sys.exit(143))
HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "idle_compact.py")
REL = "gateway/run.py"
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[-400:]), flush=True)
    if not cond:
        fails.append(name)


STANDIN = '''"""Stand-in of gateway/run.py."""
import asyncio
import json
import logging
import os
import re
import time
logger = logging.getLogger(__name__)


def _housekeeping_memory_trim() -> None:
    pass


def _start_gateway_housekeeping(stop_event, runner=None, loop=None):
    chores = (
        (1, "gateway housekeeping memory trim", _housekeeping_memory_trim),
    )
'''


def pinned_source():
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
    path = os.path.join(tempfile.mkdtemp(), "run.py")
    open(path, "w", encoding="utf-8").write(text)
    return subprocess.run([sys.executable, "-I", PATCH, path], capture_output=True, text=True), path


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
r3, bad_path = run_patch(src.replace("def _housekeeping_memory_trim() -> None:\n", "def _memory_trim() -> None:\n"))
check("it aborts when Hermes changed", r3.returncode != 0 and "_aibridge" not in open(bad_path, encoding="utf-8").read())

# ---------------------------------------------------------------- the chore, with a compaction that fails
KEY = "x9Q2" * 9          # a key-like token, not the shape of any real provider's
CHAT = "a synthetic sentence somebody wrote in the chat"
QUOTED = "another synthetic sentence, quoted by the error message"


class Log:
    def __init__(self):
        self.lines = []

    def _add(self, msg, *args, **kw):
        self.lines.append(msg % args if args else msg)
    info = warning = error = debug = _add


def definitions():
    """The patch's own top-level definitions of the patched file, compiled on their own."""
    nodes = []
    for n in ast.parse(patched).body:
        name = getattr(n, "name", None) or (n.targets[0].id if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) else "")
        if str(name).startswith(("_aibridge", "_AIBRIDGE")):
            nodes.append(n)
    log = Log()
    ns = {"asyncio": asyncio, "json": json, "os": os, "re": re, "time": time, "logger": log}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), REL, "exec"), ns)
    return ns, log


def resolve_the_provider():
    raise ValueError(f"no credential for provider, key {KEY} was refused")


async def compression_that_fails(*a, **kw):
    try:
        resolve_the_provider()
    except ValueError as exc:
        raise RuntimeError(f"Provider could not be set up: '{QUOTED}' Error code: 400 - {{'input': '{CHAT}'}}") from exc


redactions = []


def redact(text, *, force=False, redact_url_credentials=False):
    redactions.append(force)
    return text            # stands for Hermes's redactor finding nothing: the patch's own filters must still hold


for name in ("agent", "agent.redact", "agent.conversation_compression_manual"):
    sys.modules[name] = types.ModuleType(name)
sys.modules["agent.redact"].redact_sensitive_text = redact
sys.modules["agent.conversation_compression_manual"].MIN_MESSAGES = 4
sys.modules["agent.conversation_compression_manual"].parse_compress_args = lambda raw: None


class Store:
    async def get_or_create_session(self, source):
        return types.SimpleNamespace(session_id="s-1")

    async def load_transcript(self, session_id):
        return [{"role": "user", "content": CHAT}] * 50


def run_chore(compress):
    ns, log = definitions()
    work = tempfile.mkdtemp()
    ns["_AIBRIDGE_COMPACT_REQ"], ns["_AIBRIDGE_COMPACT_DONE"] = os.path.join(work, "req.json"), os.path.join(work, "done.json")
    json.dump({"ts": 7, "min_tokens": 10, "min_messages": 40}, open(ns["_AIBRIDGE_COMPACT_REQ"], "w"))
    entry = types.SimpleNamespace(origin=types.SimpleNamespace(platform="telegram"), last_prompt_tokens=100)
    runner = types.SimpleNamespace(_running_agents={}, session_store=types.SimpleNamespace(list_sessions=lambda **kw: [entry]),
                                   async_session_store=Store(), _run_manual_compression=compress)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    ns["_aibridge_idle_compact"](runner, loop)
    deadline = time.time() + 10
    while not os.path.exists(ns["_AIBRIDGE_COMPACT_DONE"]) and time.time() < deadline:
        time.sleep(0.01)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)
    loop.close()
    return json.load(open(ns["_AIBRIDGE_COMPACT_DONE"])), "\n".join(log.lines)


done, log = run_chore(compression_that_fails)
failure = next((line for line in log.splitlines() if "idle compaction failed" in line), "")
check("the failure is logged with its message", "RuntimeError: Provider could not be set up" in failure, log)
check("and where it happened", re.search(r"\[at [^\]]*:\d+ compression_that_fails", failure) is not None, failure)
check("and the error underneath, with its own location",
      re.search(r"caused by ValueError: no credential for provider.*:\d+ resolve_the_provider", failure) is not None, failure)
check("without the key", KEY not in log and KEY[:24] not in log, log)
check("without the request body or the long quoted text", CHAT not in log and QUOTED not in log, log)
check("through Hermes's redaction, forced", redactions and all(redactions), redactions)
check("the answer to the waker still carries the class name only",
      done.get("status") == "failed" and done.get("error") == "RuntimeError" and set(done) == {"status", "error", "ts", "seconds"}, done)


async def compression_that_works(*a, **kw):
    return "compressed"


done, log = run_chore(compression_that_works)
check("a compaction that works is reported as before", done.get("status") == "compressed" and "failed" not in log, (done, log))

sys.modules["agent.redact"].redact_sensitive_text = None            # redaction not usable
done, log = run_chore(compression_that_fails)
check("without redaction the message is withheld, the location still logged",
      "message withheld" in log and "compression_that_fails" in log and KEY[:24] not in log and "Provider could not" not in log, log)

print("FAILED: " + ", ".join(fails) if fails else "all ok")
sys.exit(1 if fails else 0)
