#!/usr/bin/env python3
"""Selftest for patches/steer_row_anchor.py: a message steered into a running turn is never overwritten by that turn's own request.

The patch runs on the pinned Hermes files (read with `git show` from HERMES_SRC_REPO, default /var/lib/bridgeai-build/hermes-src, or
from a tree in HERMES_SRC_TREE), or on a stand-in holding the functions and anchors verbatim when no Hermes source is on this machine.
The behaviour is tested on the functions taken out of the file before and after the patch: unpatched, the steered row receives the
earlier request's text and time (the bug); patched, it does not.

Run from anywhere:  python3 -I steer_row_anchor_selftest.py
"""
import __future__
import ast, copy, os, re, subprocess, sys, tempfile, types
import atexit as _a, shutil as _s, signal as _g
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_a.register(_s.rmtree, tempfile.tempdir, True)
_g.signal(_g.SIGTERM, lambda *_: sys.exit(143))
HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "steer_row_anchor.py")
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[-300:]), flush=True)
    if not cond:
        fails.append(name)


STANDIN = {
    "agent/turn_context.py": '''from __future__ import annotations


def reanchor_current_turn_user_idx(messages: list[Any], user_message: Any) -> int:
    """Locate this turn's user message after compaction rebuilt ``messages``."""
    from session_rules.turns import user_originated_turn_view

    fallback = -1
    for i in range(len(messages) - 1, -1, -1):
        msg = messages[i]
        if not (isinstance(msg, dict) and msg.get("role") == "user"):
            continue
        # Typed synthetic current events keep their persistence anchor when raw
        # content is unchanged; not eligible for the human-only fallback below.
        if msg.get("content") == user_message:
            return i
        live_view = user_originated_turn_view(msg)
        if live_view is None:
            continue
        if live_view.get("content") == user_message:
            return i
        # Prefer a real human turn over a synthetic handoff / continuation marker
        # when the exact content was rewritten by merge-into-tail.
        if fallback < 0:
            fallback = i
    return fallback
''',
    "agent/session_persistence.py": '''from __future__ import annotations


def _override_replaces_content(msg: dict, content: Any, override: Any) -> bool:
    return (
        override is not None
        and not msg.get(COMPRESSED_SUMMARY_METADATA_KEY)
        and (not isinstance(content, list) or isinstance(override, list))
    )


def _content_with_turn_override(msg: dict, content: Any, override: Any) -> Any:
    prefix = msg.get(MERGED_TURN_PREFIX)
    if isinstance(content, str) and isinstance(override, str) and isinstance(prefix, str):
        if content == prefix or content.startswith(prefix + "\\n\\n"):
            return prefix + "\\n\\n" + override if override else prefix
    return override


def durable_user_row_content(agent, msg: dict, content: Any, api_content: Any) -> tuple[Any, Any]:
    override = getattr(agent, "_persist_user_message_override", None)
    if _override_replaces_content(msg, content, override):
        if api_content is None and isinstance(content, str) and content != override:
            api_content = content
        content = _content_with_turn_override(msg, content, override)
    return content, api_content


def _db_flush_row(agent, msg: dict, is_current_turn_user: bool) -> dict[str, Any]:
    role = msg.get("role", "unknown")
    content = msg.get("content")
    api_content = msg.get("api_content") if isinstance(msg.get("api_content"), str) else None
    timestamp = msg.get("timestamp")
    if is_current_turn_user and role == "user":
        content, api_content = durable_user_row_content(agent, msg, content, api_content)
        ov_timestamp = getattr(agent, "_persist_user_message_timestamp", None)
        timestamp = timestamp if ov_timestamp is None else ov_timestamp
    if api_content == content:
        api_content = None
    row = {"role": role, "content": content, "timestamp": timestamp, "api_content": api_content,
           "display_kind": msg.get("display_kind"), "platform_message_id": msg.get("platform_message_id")}
    return row


class SessionPersistenceMixin:
    def _apply_persist_user_message_override(self, messages: list[dict]) -> None:
        idx = getattr(self, "_persist_user_message_idx", None)
        override = getattr(self, "_persist_user_message_override", None)
        timestamp = getattr(self, "_persist_user_message_timestamp", None)
        platform_id = getattr(self, "_persist_user_message_platform_id", None)
        if idx is None or (override is None and timestamp is None and platform_id is None):
            return
        msg = messages[idx] if 0 <= idx < len(messages) else None
        if not (isinstance(msg, dict) and msg.get("role") == "user"):
            return
        if _override_replaces_content(msg, msg.get("content"), override):
            msg["content"] = _content_with_turn_override(msg, msg.get("content"), override)
        if timestamp is not None:
            msg["timestamp"] = timestamp
        if platform_id is not None:
            msg["platform_message_id"] = platform_id
''',
    "agent/context_compressor.py": '''from typing import Any

_INFLIGHT_TASK_REPLAY_HEADER = (
    "[STILL IN PROGRESS — this is the active request, restated after the "
    "compaction boundary because it was not finished yet. Continue it; do not "
    "start over.]"
)


def _restated_request_text(content: Any) -> str:
    text = _content_text_for_contains(content).strip()
    if _INFLIGHT_TASK_REPLAY_HEADER in text:
        text = text.rsplit(_INFLIGHT_TASK_REPLAY_HEADER, 1)[1].strip()
    return text
''',
    "agent/prompt_builder.py": 'X = 1\nSTEER_DISPLAY_KIND = "steer"\n',
    "session_rules/turns.py": '''from typing import Any, Optional


def _part_text(item: Any) -> Optional[str]:
    return item if isinstance(item, str) else item.get("text") if isinstance(item, dict) else None


def _content_text_for_contains(content: Any) -> str:
    if isinstance(content, list):
        return "\\n".join(t for t in map(_part_text, content) if isinstance(t, str) and t)
    return "" if content is None else content if isinstance(content, str) else str(content)
''',
}


def pinned_sources():
    """({path: text}, where) of the pinned files, or (None, why)."""
    tree = os.environ.get("HERMES_SRC_TREE")
    if tree and all(os.path.isfile(os.path.join(tree, p)) for p in STANDIN):
        return {p: open(os.path.join(tree, p), encoding="utf-8").read() for p in STANDIN}, "tree " + tree
    m = re.search(r"--commit ([0-9a-f]{40})", open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read())
    repo = os.environ.get("HERMES_SRC_REPO", "/var/lib/bridgeai-build/hermes-src")
    if not m or not os.path.isdir(repo):
        return None, "no Hermes source here"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    out = {}
    for p in STANDIN:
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
    return subprocess.run([sys.executable, "-I", PATCH, os.path.join(root, "agent", "turn_context.py"),
                           os.path.join(root, "agent", "session_persistence.py")], capture_output=True, text=True)


def read(root, rel):
    return open(os.path.join(root, rel), encoding="utf-8").read()


sources, where = pinned_sources()
if sources is None:
    print(f"note: {where}: the stand-in with the anchors is patched instead of the pinned files")
    sources = STANDIN

# ---------------------------------------------------------------- the patch itself
root = write_tree(sources)
r1 = run_patch(root)
check(f"the patch applies ({'pinned files, ' + where if sources is not STANDIN else 'stand-in'})", r1.returncode == 0 and r1.stdout.count("patched:") == 2,
      r1.stdout + r1.stderr)
patched = {p: read(root, p) for p in STANDIN}
for p in ("agent/turn_context.py", "agent/session_persistence.py"):
    check(f"the patched {p} compiles", compile(patched[p], p, "exec") is not None)
r2 = run_patch(root)
check("a second run is a no-op", r2.returncode == 0 and r2.stdout.count("already patched") == 2
      and all(read(root, p) == patched[p] for p in STANDIN), r2.stdout + r2.stderr)
for what, rel, old, new in (
        ("the fallback changed", "agent/turn_context.py", "    return fallback\n", "    return fallback or -1\n"),
        ("the override changed", "agent/session_persistence.py", '    if is_current_turn_user and role == "user":\n', "    if is_current_turn_user:\n"),
        ("the restatement header is gone", "agent/context_compressor.py", "_INFLIGHT_TASK_REPLAY_HEADER = (", "_OTHER_HEADER = ("),
        ("the steer kind is gone", "agent/prompt_builder.py", 'STEER_DISPLAY_KIND = "steer"\n', 'STEER_DISPLAY_KIND = "correction"\n')):
    bad = dict(sources)
    bad[rel] = bad[rel].replace(old, new)
    broot = write_tree(bad)
    r = run_patch(broot)
    check(f"it aborts and writes nothing when Hermes changed: {what}",
          old in sources[rel] and r.returncode != 0 and all(read(broot, p) == bad[p] for p in STANDIN), r.stdout + r.stderr)
check("the Dockerfile applies and compiles it",
      re.search(r"steer_row_anchor\.py \S+agent/turn_context\.py\s*\\?\s*\S+agent/session_persistence\.py",
                open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read()) is not None)

# ---------------------------------------------------------------- behaviour, before and after


def pick(source, names, ns, method_of=None):
    """Compile the named top-level functions / assignments (or methods of ``method_of``) of ``source`` into ``ns``."""
    body = ast.parse(source).body
    if method_of:
        body = next(n for n in body if isinstance(n, ast.ClassDef) and n.name == method_of).body
    found = []
    for node in body:
        name = node.name if isinstance(node, ast.FunctionDef) else (
            node.targets[0].id if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) else None)
        if name in names:
            exec(compile(ast.Module(body=[node], type_ignores=[]), name, "exec", flags=__future__.annotations.compiler_flag), ns)
            found.append(name)
    missing = set(names) - set(found)
    if missing:
        raise SystemExit(f"selftest: {sorted(missing)} not found in the source: review this test")


def load(files):
    text_ns = {}
    pick(files["session_rules/turns.py"], ["_part_text", "_content_text_for_contains"], text_ns)
    pick(files["agent/context_compressor.py"], ["_INFLIGHT_TASK_REPLAY_HEADER", "_restated_request_text"], text_ns)

    def view(msg):   # stand-in of user_originated_turn_view: a human row, a typed steer included; a handoff alone is none
        if msg.get("role") != "user" or msg.get("display_kind") not in (None, "steer", "hidden"):
            return None
        if msg.get("_compressed_summary"):
            tail = msg["content"].split(END, 1)[-1].strip() if END in msg["content"] else ""
            return {"role": "user", "content": tail} if tail else None
        return {k: v for k, v in msg.items() if k != "display_kind"}

    turns = types.ModuleType("session_rules.turns")
    turns.user_originated_turn_view, turns._content_text_for_contains = view, text_ns["_content_text_for_contains"]
    compressor = types.ModuleType("agent.context_compressor")
    compressor._INFLIGHT_TASK_REPLAY_HEADER = text_ns["_INFLIGHT_TASK_REPLAY_HEADER"]
    compressor._restated_request_text = text_ns["_restated_request_text"]
    for name, module in (("session_rules", types.ModuleType("session_rules")), ("session_rules.turns", turns),
                         ("agent", types.ModuleType("agent")), ("agent.context_compressor", compressor)):
        sys.modules[name] = module
    ns = {"Any": object, "COMPRESSED_SUMMARY_METADATA_KEY": "_compressed_summary", "MERGED_TURN_PREFIX": "_merged_turn_prefix",
          "DB_ROW_SNAPSHOT": "_db_row_snapshot", "_ROW_REASONING_KEYS": (), "sanitize_context": lambda s: s,
          "_durable_content": lambda c: c, "_summary_display_kind": lambda m: m.get("display_kind"),
          "copy_identity_fields": lambda m, r: None}
    pick(files["agent/turn_context.py"], ["reanchor_current_turn_user_idx"], ns)
    pick(files["agent/session_persistence.py"], ["_override_replaces_content", "_content_with_turn_override",
                                                 "durable_user_row_content", "_db_flush_row"], ns)
    pick(files["agent/session_persistence.py"], ["_apply_persist_user_message_override"], ns, method_of="SessionPersistenceMixin")
    ns["HEADER"] = text_ns["_INFLIGHT_TASK_REPLAY_HEADER"]
    return ns


END = "--- END OF SUMMARY ---"
ASK = "[Mon 10:00] which train goes to the lake?"
CLEAN = "which train goes to the lake?"
STEER = "[OUT-OF-BAND USER MESSAGE]\nalso check the bus\n[/OUT-OF-BAND USER MESSAGE]"


def u(content, **kw):
    return {"role": "user", "content": content, **kw}


def agent_for(idx):
    return types.SimpleNamespace(_persist_user_message_idx=idx, _persist_user_message_override=CLEAN,
                                 _persist_user_message_timestamp=100.0, _persist_user_message_platform_id="m-1")


def turn_end(ns, messages, ask=ASK):
    """Re-anchor as the loop does before a request, then write the steer row (flush and end-of-turn override) as Hermes does."""
    msgs = copy.deepcopy(messages)
    idx = ns["reanchor_current_turn_user_idx"](msgs, ask)
    agent = agent_for(idx)
    s = next(i for i, m in enumerate(msgs) if m.get("display_kind") == "steer")
    row = ns["_db_flush_row"](agent, msgs[s], idx == s)
    ns["_apply_persist_user_message_override"](agent, msgs)
    return idx, row, msgs[s]


def untouched(row, msg):
    return (row["content"] == STEER and row["timestamp"] == 200.0 and row["api_content"] is None and row["platform_message_id"] is None
            and msg == u(STEER, display_kind="steer", timestamp=200.0))


def scenarios(header):
    history = [u("an older question", timestamp=1.0), {"role": "assistant", "content": "an older answer"}]
    carrier = u("summary of earlier work\n" + END, _compressed_summary=True, display_kind="hidden")
    tool = [{"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]}, {"role": "tool", "tool_call_id": "c1", "content": "ok"}]
    steer = u(STEER, display_kind="steer", timestamp=200.0)
    restated = u(header + "\n" + ASK)
    merged = u("summary of earlier work\n" + END + "\n\n" + header + "\n" + ASK, _compressed_summary=True, display_kind="hidden")
    parts = u([{"type": "text", "text": header + "\n"}, {"type": "text", "text": ASK}])
    return [
        ("the request restated after the handoff", history + [carrier, restated] + tool + [steer], ASK, 3),
        ("the request restated on the handoff itself", history + [merged] + tool + [steer], ASK, 2),
        ("the request restated, with parts", history + [carrier, parts] + tool + [steer], ASK, 3),
        ("no row of this turn survived the compaction", history + [carrier] + tool + [steer], ASK, -1),
        ("the request's row was folded into an earlier one", history + [u("unanswered\n\n" + ASK)] + tool + [steer], ASK, 2),
    ]


before, after = load(sources), None
for name, messages, ask, _want in scenarios(before["HEADER"]):
    idx, row, msg = turn_end(before, messages, ask)
    if "folded" not in name:
        check(f"unpatched Hermes overwrites the steered row ({name})",
              messages[idx].get("display_kind") == "steer" and row["content"] == CLEAN and row["api_content"] == STEER
              and row["timestamp"] == 100.0 and msg["content"] == CLEAN, (idx, row))

after = load(patched)
for name, messages, ask, want in scenarios(after["HEADER"]):
    idx, row, msg = turn_end(after, messages, ask)
    check(f"patched: {name}: anchor {want}", idx == want, idx)
    check(f"patched: {name}: the steered row keeps its text and time", untouched(row, msg), (row, msg))

steer = u(STEER, display_kind="steer", timestamp=200.0)
stale = [u(ASK), steer]
agent = agent_for(1)
msgs = copy.deepcopy(stale)
row = after["_db_flush_row"](agent, msgs[1], True)
after["_apply_persist_user_message_override"](agent, msgs)
check("patched: a stale index on the steered row changes nothing", untouched(row, msgs[1]), (row, msgs[1]))

anchor = after["reanchor_current_turn_user_idx"]
check("patched: the request's own row still wins over a steer after it", anchor([u(ASK), {"role": "assistant", "content": "x"}, steer], ASK) == 0)
check("patched: a restated steer is not this turn's row",
      anchor([u("older"), u(after["HEADER"] + "\n" + STEER, display_kind="steer")], ASK) == -1)
check("patched: without a steer the fallback is Hermes's", anchor([u("older"), u("rewritten by a merge")], ASK) == 1
      == before["reanchor_current_turn_user_idx"]([u("older"), u("rewritten by a merge")], ASK))
check("patched: the restated row beats an older identical message",
      anchor([u(ASK), {"role": "assistant", "content": "x"}, u(after["HEADER"] + "\n" + ASK)], ASK) == 2)
for short, older in (("yes", "yesterday we talked about the lake"), ("look", "can you look at this file?")):
    check(f"patched: \"{short}\" inside an older message is not this turn's row (it would take its text)",
          anchor([u(older), {"role": "assistant", "content": "x"}, steer], short) == -1, anchor([u(older), steer], short))
check("patched: a request with text appended to its row is still found",
      anchor([u([{"type": "text", "text": "yes"}, {"type": "text", "text": "a context part"}]), steer], "yes") == 0)
agent = agent_for(0)
msgs = [u(ASK)]
after["_apply_persist_user_message_override"](agent, msgs)
check("patched: the turn's own row still gets the clean text, time and message id",
      msgs[0] == {"role": "user", "content": CLEAN, "timestamp": 100.0, "platform_message_id": "m-1"}, msgs)

print("FAILED: " + ", ".join(fails) if fails else "all ok")
sys.exit(1 if fails else 0)
