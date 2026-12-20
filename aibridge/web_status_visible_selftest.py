#!/usr/bin/env python3
"""Self-test for patches/web_status_visible.py (a status note of a streamed Chat Completions turn becomes a status line in Open WebUI,
never part of the answer).

It applies api_max_request (api_server.py), api_old_images (both files) and then this patch (the Dockerfile's order) to copies of the
PINNED Hermes gateway/platforms/api_server.py and api_server_openai_routes.py (the commit in Dockerfile.hermes-agent, read with
`git show` from HERMES_SRC_REPO, default /var/lib/bridgeai-build/hermes-src, or from a tree in HERMES_SRC_TREE), checks that the names
the helper imports still exist there, then runs the REAL patched `_write_sse_chat_completion` with the api_server/gateway helpers
stubbed (`_sse_frame` is the pinned one) and reads its bytes the way Open WebUI 0.11.4 reads a stream (backend/open_webui/utils/
middleware.py:5062-5113 and 5208-5246: only `data:` lines, an `event` key goes to the event emitter, the content comes from `choices`)
and the way a strict OpenAI client does (frames with an event name skipped). With no Hermes source on this machine only the patch's
anchors are checked, on a stand-in holding them verbatim. Nothing is written outside a temp folder.
Run: python3 -I web_status_visible_selftest.py
"""
import ast
import asyncio
import atexit
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types

tmp = tempfile.mkdtemp(prefix="selftest-")
os.environ["TMPDIR"] = tempfile.tempdir = tmp
atexit.register(shutil.rmtree, tmp, True)

HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "web_status_visible.py")
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)))
    if not cond:
        fails.append(name)


def git_show(repo, commit, path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    r = subprocess.run(["git", "-C", repo, "show", f"{commit}:{path}"], capture_output=True, text=True, env=env)
    return r.stdout if r.returncode == 0 else None


def pinned():
    tree = os.environ.get("HERMES_SRC_TREE")
    if tree and os.path.isfile(os.path.join(tree, "gateway", "platforms", "api_server_openai_routes.py")):
        def read(p):
            f = os.path.join(tree, p)
            return open(f, encoding="utf-8").read() if os.path.isfile(f) else None
        return read, "tree " + tree
    m = re.search(r"--commit ([0-9a-f]{40})", open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())
    repo = os.environ.get("HERMES_SRC_REPO", "/var/lib/bridgeai-build/hermes-src")
    if not m or not os.path.isdir(repo):
        return None, "no Hermes source here"
    if git_show(repo, m.group(1), "gateway/platforms/api_server_openai_routes.py") is None:
        return None, f"commit {m.group(1)[:9]} not in {repo}"
    return (lambda p: git_show(repo, m.group(1), p)), f"pinned {m.group(1)[:9]} from {repo}"


def run(patch, *paths):
    return subprocess.run([sys.executable, "-I", patch, *paths], capture_output=True, text=True)


spec = importlib.util.spec_from_file_location("wsv", PATCH)
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)

# ---------------------------------------------------------------- the patch itself
read, where = pinned()
real = read is not None
print(("using " if real else "note: ") + where + ("" if real else ": the stand-in with the anchors is patched instead of the pinned file"))
STANDIN = ("class M:\n" + P.ANCHOR_DEF + "            self, request):\n        response = None\n"
           + P.OLD_START + "            async for delta in []:\n                if delta is None:\n                    break\n"
           + P.OLD_STATUS + "            finish_chunk = {}\n" + P.OLD_FINISH
           + "        except Exception:\n" + P.OLD_CRASH + "        return response\n\n    async def other(self):\n        pass\n")
routes = os.path.join(tmp, "api_server_openai_routes.py")
server = os.path.join(tmp, "api_server.py")
if real:
    orig_routes = read("gateway/platforms/api_server_openai_routes.py")
    open(routes, "w", encoding="utf-8").write(orig_routes)
    open(server, "w", encoding="utf-8").write(read("gateway/platforms/api_server.py"))
    r0 = run(os.path.join(HERE, "patches", "api_max_request.py"), server)
    r1 = run(os.path.join(HERE, "patches", "api_old_images.py"), server, routes)
    check("the patches the Dockerfile applies first still apply (api_max_request, api_old_images)", r0.returncode == 0 and r1.returncode == 0,
          r0.stderr + r1.stderr)
else:
    open(routes, "w", encoding="utf-8").write(STANDIN)
before = open(routes, encoding="utf-8").read()
r = run(PATCH, routes)
check("the patch applies", r.returncode == 0 and "applied" in r.stdout, r.stdout + r.stderr)
after = open(routes, encoding="utf-8").read()
r2 = run(PATCH, routes)
check("a second run is a no-op", r2.returncode == 0 and "already applied" in r2.stdout and open(routes, encoding="utf-8").read() == after)
check("the file still compiles", subprocess.run([sys.executable, "-I", "-m", "py_compile", routes]).returncode == 0)
fn = after[after.index(P.ANCHOR_DEF):]
fn = fn[:fn.index("\n    async def ", len(P.ANCHOR_DEF))]
check("all four changes are inside _write_sse_chat_completion, nowhere else",
      fn.count(P.MARK) == 4 and after.count(P.MARK) == 5 and after.count("aibridge.status") == fn.count("aibridge.status") == 3)
check("the hermes.status frame itself is unchanged",
      'await response.write(_sse_frame(delta[1], event="hermes.status"))' in fn and before.count('event="hermes.status"') == after.count('event="hermes.status"'))
check("the closing status is written before the finish chunk and before the crash error chunk",
      fn.index("_aibridge_web_status_event(_web_last, True)") < fn.index("_sse_frame(finish_chunk)")
      and fn.rindex("_aibridge_web_status_event(_web_last, True)") < fn.index('_chunk({}, "error")'))
for name, broken in (("status branch changed", before.replace(P.OLD_STATUS, P.OLD_STATUS.replace("hermes.status", "hermes.state"))),
                     ("finish chunk changed", before.replace(P.OLD_FINISH, P.OLD_FINISH.replace("finish_chunk", "final_chunk"))),
                     ("crash path changed", before.replace(P.OLD_CRASH, P.OLD_CRASH.replace('"error"', '"failed"'))),
                     ("writer renamed", before.replace(P.ANCHOR_DEF, "    async def _write_sse_chat(\n"))):
    bad = os.path.join(tmp, "bad.py")
    open(bad, "w", encoding="utf-8").write(broken)
    rb = run(PATCH, bad)
    check(f"a changed Hermes fails the build loudly ({name})", rb.returncode != 0 and "patch failed" in (rb.stdout + rb.stderr)
          and open(bad, encoding="utf-8").read() == broken)

if not real:
    if fails:
        sys.exit(f"\n{len(fails)} FAILED")
    print("\nall passed (anchors only: no Hermes source here)")
    sys.exit(0)

# ---------------------------------------------------------------- the names the helper relies on, in the pinned source
run_src = read("gateway/run.py") or ""
warn_src = read("gateway/warning_notifications.py") or ""
def sig(src, name):
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return [a.arg for a in node.args.args]
    return None
check("gateway/run.py still has _prepare_gateway_status_message(platform, event_type, message, chat_type)",
      sig(run_src, "_prepare_gateway_status_message") == ["platform", "event_type", "message", "chat_type"])
check("'web' is not a raw-text surface there (the chat-platform filter applies)",
      re.search(r'_GATEWAY_RAW_TEXT_PLATFORMS = frozenset\(\{[^}]*\}\)', run_src) is not None
      and '"web"' not in re.search(r'_GATEWAY_RAW_TEXT_PLATFORMS = frozenset\(\{[^}]*\}\)', run_src).group(0))
check("gateway/warning_notifications.py still has warning_notifications_enabled(platform, user_config)",
      sig(warn_src, "warning_notifications_enabled") == ["platform", "user_config"])
check("the agent's status callback still reaches this writer as ('__status__', {kind, text})",
      '("__status__", {"kind": str(kind), "text": text})' in after)

# ---------------------------------------------------------------- the real writer, stubbed around
server_src = open(server, encoding="utf-8").read()
sse_frame_src = ast.get_source_segment(server_src, next(n for n in ast.parse(server_src).body
                                                        if isinstance(n, ast.FunctionDef) and n.name == "_sse_frame"))
STATE = {"warn_on": True}
def _prepare(platform, event_type, message, chat_type="dm"):
    text = str(message or "").strip()
    return None if (not text or re.search(r"auxiliary\s+.+\s+failed", text, re.I)) else text
api = types.ModuleType("gateway.platforms.api_server")
exec("import json\nfrom typing import Any, Optional\n" + sse_frame_src, api.__dict__)
async def _abandon(*a, **k):
    return None
api.CHAT_COMPLETIONS_SSE_KEEPALIVE_SECONDS = 10.0
api._abandon_agent_task = _abandon
api._chat_usage_payload = lambda u: u
api._redact_api_error_text = lambda v, **k: str(v)
api._resolve_media_to_data_urls = lambda s: s
grun = types.ModuleType("gateway.run"); grun._prepare_gateway_status_message = _prepare
wn = types.ModuleType("gateway.warning_notifications")
wn.warning_notifications_enabled = lambda platform, user_config=None: STATE["warn_on"] and platform == "api_server"
i18n = types.ModuleType("agent.i18n"); i18n.t = lambda key, **kw: key
aio = types.ModuleType("aiohttp")   # only for the annotations of the module (no aiohttp on the test machine is needed)
aio.web = types.SimpleNamespace(Request=object, Response=object, StreamResponse=object)
for name, mod in (("aiohttp", aio),("agent", types.ModuleType("agent")), ("agent.i18n", i18n), ("gateway", types.ModuleType("gateway")),
                  ("gateway.platforms", types.ModuleType("gateway.platforms")), ("gateway.platforms.api_server", api),
                  ("gateway.run", grun), ("gateway.warning_notifications", wn)):
    sys.modules[name] = mod


def load(path, name):
    sp = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(sp)
    sp.loader.exec_module(m)
    return m

patched = load(routes, "routes_patched")
orig_path = os.path.join(tmp, "routes_orig.py")
open(orig_path, "w", encoding="utf-8").write(before)
unpatched = load(orig_path, "routes_unpatched")


class Resp:
    def __init__(self, boom=None):
        self.out, self.boom = bytearray(), boom
    async def write(self, b):
        if self.boom and self.boom.encode() in b:
            raise RuntimeError("writer crashed")
        self.out += b


def stream(mod, items, boom=None):
    async def go():
        resp = Resp(boom)
        class Self:
            _tool_progress_events = True
            async def _prepare_sse_response(self, request, session_id, key):
                return resp
        q = asyncio.Queue()
        for it in items:
            q.put_nowait(it)
        q.put_nowait(None)
        task = asyncio.get_running_loop().create_future()
        task.set_result(({"final_response": "".join(i for i in items if isinstance(i, str)), "completed": True}, None))
        await mod.OpenAICompatRoutesMixin._write_sse_chat_completion(Self(), None, "chatcmpl-test", "hermes-agent", 1700000000, q, task)
        return bytes(resp.out).decode()
    return asyncio.run(go())


def owui(raw):
    """Open WebUI 0.11.4's reading: data: lines only; 'event' -> emitter; content from choices[0].delta.content."""
    events, content = [], []
    for line in raw.split("\n"):
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            continue
        d = json.loads(data)
        if "event" in d:
            events.append(d["event"])
        choices = d.get("choices") or []
        if choices:
            c = (choices[0].get("delta") or {}).get("content")
            if c:
                content.append(c)
    return events, "".join(content)


def strict(raw):
    """A strict OpenAI client: frames with an event name are skipped; content from the rest."""
    content = []
    for frame in raw.split("\n\n"):
        lines = frame.split("\n")
        if any(l.startswith("event:") for l in lines):
            continue
        for l in lines:
            if l.startswith("data:") and l[5:].strip() != "[DONE]":
                for ch in json.loads(l[5:].strip()).get("choices") or []:
                    content.append((ch.get("delta") or {}).get("content") or "")
    return "".join(content)


NOTE = "⏳ The code is still running (over 1 min so far). It can take up to 5 min; if it reaches that limit it is stopped and I will tell you."
st = lambda kind, text: ("__status__", {"kind": kind, "text": text})

plain = ["Hello ", "world"]
check("a turn without status notes: the bytes are exactly those of the unpatched writer", stream(patched, plain) == stream(unpatched, plain))

items = ["I will run it. ", st("lifecycle", NOTE), "done"]
raw = stream(patched, items)
ev, content = owui(raw)
check("Open WebUI gets the note as a running status line, then the same note done + hidden before the end",
      ev == [{"type": "status", "data": {"description": NOTE, "done": False}},
             {"type": "status", "data": {"description": NOTE, "done": True, "hidden": True}}], ev)
check("the answer Open WebUI keeps has no trace of the note", content == "I will run it. done" and "⏳" not in content, content)
check("a strict OpenAI client sees the same answer as before the patch", strict(raw) == strict(stream(unpatched, items)) == "I will run it. done")
check("the hermes.status frame is sent as before, right before the new frame",
      'event: hermes.status\ndata: ' + json.dumps({"kind": "lifecycle", "text": NOTE}) + "\n\nevent: aibridge.status\n" in raw)
check("the closing status comes before the finish chunk and [DONE]",
      raw.index('"hidden": true') < raw.index('"finish_reason": "stop"') < raw.index("data: [DONE]"))
check("the unpatched writer gives Open WebUI nothing for the same turn", owui(stream(unpatched, items))[0] == [])

ev, _ = owui(stream(patched, ["a", st("lifecycle", "first"), "b", st("lifecycle", "second"), "c"]))
check("two notes: two running lines, the close repeats the last", [e["data"]["description"] for e in ev] == ["first", "second", "second"]
      and [e["data"]["done"] for e in ev] == [False, False, True])

ev, content = owui(stream(patched, ["x", st("lifecycle", "Auxiliary title model failed: 502"), "y"]))
check("a note the chat platforms drop (auxiliary noise) is not shown on the web either", ev == [] and content == "xy")
ev, _ = owui(stream(patched, ["x", st("lifecycle", "   ")]))
check("an empty note shows nothing", ev == [])
STATE["warn_on"] = False
ev, _ = owui(stream(patched, ["x", st("warn", "⚠️ Memory provider unavailable")]))
check("a warning with api_server warning notifications suppressed: nothing", ev == [])
STATE["warn_on"] = True
ev, _ = owui(stream(patched, ["x", st("warn", "⚠️ Memory provider unavailable")]))
check("a warning with them on: shown", [e["data"]["description"] for e in ev] == ["⚠️ Memory provider unavailable"] * 2)
long_note = "z" * 900
ev, _ = owui(stream(patched, ["x", st("lifecycle", long_note)]))
check("a very long note is cut to 500 characters", len(ev[0]["data"]["description"]) == 500)
os.environ["AIBRIDGE_WEB_STATUS"] = "0"
raw_off = stream(patched, items)
check("AIBRIDGE_WEB_STATUS=0: the bytes are those of the unpatched writer", raw_off == stream(unpatched, items))
del os.environ["AIBRIDGE_WEB_STATUS"]
saved = grun._prepare_gateway_status_message
grun._prepare_gateway_status_message = lambda *a, **k: 1 / 0
ev, content = owui(stream(patched, items))
check("an error in the filter never breaks the stream (no line, the answer intact)", ev == [] and content == "I will run it. done")
grun._prepare_gateway_status_message = saved

raw_crash = stream(patched, ["a", st("lifecycle", NOTE), "BOOM"], boom='"BOOM"')
ev, _ = owui(raw_crash)
check("a writer that crashes after a note still closes the status line before the error chunk",
      [e["data"].get("hidden") for e in ev] == [None, True] and raw_crash.index('"hidden": true') < raw_crash.index('"finish_reason": "error"'))

if fails:
    sys.exit(f"\n{len(fails)} FAILED")
print("\nall passed")
