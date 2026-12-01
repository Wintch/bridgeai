#!/usr/bin/env python3
"""Self-test for patches/skill_manage_deferred.py on stand-ins of Hermes's agent/background_review.py (_collect_review_call_details and
_review_tool_whitelist of the pinned commit a428f53, verbatim) and agent/system_prompt.py (the memory-guidance call, its anchor lines
verbatim). The real files are checked at image build time (the patch aborts unless each anchor matches once). With HERMES_SRC set to a
Hermes checkout, the patch is also applied to copies of the real files. Run: python3 -I skill_manage_deferred_selftest.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import atexit as _st_atexit, shutil as _st_shutil, signal as _st_signal, sys as _st_sys   # all of this test's temp files go into one folder, removed on every exit path
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp(prefix="selftest-")
_st_atexit.register(_st_shutil.rmtree, tempfile.tempdir, True)
_st_signal.signal(_st_signal.SIGTERM, lambda *_: _st_sys.exit(143))

HERE = os.path.dirname(os.path.abspath(__file__))
PATCH = os.path.join(HERE, "patches", "skill_manage_deferred.py")
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[:600]))
    if not cond:
        fails.append(name)


REVIEW = """import json
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

_CALL_DETAIL_DEFAULTS = (
    ("action", "?"), ("target", "memory"), ("content", ""), ("old_text", ""), ("name", ""),
    ("old_string", ""), ("new_string", ""),
)


def _background_review_task_config(task_cfg):
    return task_cfg or {}


""" + '''def _collect_review_call_details(review_messages: list[dict]) -> tuple[set, dict]:
    """Map review-agent tool_call ids -> parsed call arguments for notify tools. Result JSON only
    says "Entry added"; the call arguments carry action, target and content previews. Restricting
    to notify tools keeps helper tools from surfacing as memory work just because they succeeded."""
    notify_tools = {"memory", "skill_manage"}
    all_tool_call_ids: set = set()
    call_details: dict = {}
    for msg in review_messages or []:
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        for tc in msg.get("tool_calls", []) or []:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function", {}) or {}
            fn_name = fn.get("name", "")
            tcid = tc.get("id")
            if tcid:
                all_tool_call_ids.add(tcid)
            if fn_name not in notify_tools or not tcid:
                continue
            try:
                args = json.loads(fn.get("arguments", "{}"))
            except (json.JSONDecodeError, TypeError):
                args = {}
            call_details[tcid] = {
                "tool": fn_name, "operations": args.get("operations") or [],
                **{k: args.get(k, default) for k, default in _CALL_DETAIL_DEFAULTS},
            }
    return all_tool_call_ids, call_details
''' + "\n\n" + '''def _review_tool_whitelist(
    review_agent: Any, task_cfg: Optional[dict[str, Any]], review_memory: bool = False,
) -> tuple[set, set]:
    """``(whitelist, configured_extra_tools)`` for the review fork — DISPATCH-side only, so the
    advertised ``tools[]`` stays byte-identical to the parent's (prompt-cache parity)."""
    from model_tools import get_tool_definitions
    # Gate the built-in memory tool on BOTH the profile's memory flags and the trigger that fired
    # (#105921): a skill-nudge review never gets the memory tool, so an unattended fork cannot
    # act on the memory tool's "consolidate now" hint and delete entries no one reviewed.
    memory_on = review_agent._memory_enabled or review_agent._user_profile_enabled
    review_toolsets = ["memory", "skills"] if memory_on and review_memory else ["skills"]
    whitelist = {t["function"]["name"] for t in get_tool_definitions(enabled_toolsets=review_toolsets, quiet_mode=True)}
    # Read-only file tools: denying read_file/search_files caused a per-review denial storm that
    # starved the loop (read_file also registers the read with the read-before-write guard).
    # Write tools stay denied — autonomous maintenance goes through skill_manage's validation.
    whitelist |= {"read_file", "search_files"}
    # ``extra_tools`` admits named parent tools (e.g. a human-gated proposal tool). The whitelist
    # can only admit, never advertise: a listed tool must already exist in the inherited schema.
    # Read-only file tools are whitelisted too (#61521, #39996): the model naturally reaches for
    # read_file/search_files to inspect a skill before patching it. Denying them caused a per-review denial
    # storm (~142 denials + ~204 read-before-write refusals over 2 days on one deployment) that starved the
    # self-improvement loop — the model never loaded SKILL.md the way the read-before-write guard requires,
    # so almost no patch landed. This is a DISPATCH-side change only: the advertised ``tools[]`` stays
    # byte-identical to the parent's, so prompt-cache parity is untouched. read_file registers the read with
    # the read-before-write guard (tools/file_tools.py), so a read_file → skill_manage(patch) sequence now
    # succeeds. Write tools (write_file/patch/terminal) stay denied — autonomous maintenance must go through
    # skill_manage's validation, and the deny message below names that substitute so one denial redirects
    # the model instead of a storm.
    # Profile-configured opt-in tools (#44672, salvage #82146 by @BrinShadewater):
    # ``auxiliary.background_review.extra_tools`` admits named parent tools to the review whitelist — e.g. a
    # human-gated proposal tool or a memory-provider write surface. Read from task_cfg (the
    # auxiliary.background_review block already loaded for this spawn) so no extra config I/O happens per
    # review.
    configured_extra_tools: set = set()
    try:
        extra_raw = _background_review_task_config(task_cfg).get("extra_tools", [])
        if isinstance(extra_raw, list):
            configured_extra_tools = {name.strip() for name in extra_raw if isinstance(name, str) and name.strip()}
    except Exception:
        logger.debug("background_review extra_tools parse failed", exc_info=True)
    return whitelist | configured_extra_tools, configured_extra_tools
'''

PROMPT = """from typing import Any, Optional
import types
_pb = types.SimpleNamespace(build_memory_guidance=lambda mem, prof, *, skill_manage_available=True:
                            "SKILLS WRITABLE" if skill_manage_available else "SKILL WRITING UNAVAILABLE")


def _tool_guidance_block(agent: Any) -> Optional[str]:
    # Tool-aware behavioral guidance, injected only when the tools are loaded.
    names = agent.valid_tool_names
    memory_guidance = None
    if "memory" in names:
        memory_guidance = _pb.build_memory_guidance(
            getattr(agent, "_memory_enabled", True),
            getattr(agent, "_user_profile_enabled", True),
            skill_manage_available="skill_manage" in names,
        )
    return memory_guidance
"""

# Stand-ins of the Hermes modules the patched code imports. DEFERRED: what tools.tool_search.defer holds in this run.
DEFERRED = set()
RAW = {"skills": ["skill_manage", "skill_view", "skills_list"], "memory": ["memory"]}


def get_tool_definitions(enabled_toolsets=None, disabled_toolsets=None, quiet_mode=False, skip_tool_search_assembly=False):
    names = [n for ts in enabled_toolsets or () for n in RAW.get(ts, [])]
    if not skip_tool_search_assembly and DEFERRED & set(names):
        names = [n for n in names if n not in DEFERRED] + ["tool_call", "tool_describe", "tool_search"]
    return [{"function": {"name": n}} for n in names]


def resolve_underlying_call(args):
    calls = args.get("calls") if isinstance(args, dict) else None
    if not isinstance(calls, list) or len(calls) != 1 or not isinstance(calls[0], dict) or not calls[0].get("name"):
        return None, {}, "bad tool_call"
    return calls[0]["name"], calls[0].get("arguments") or {}, None


mt = types.ModuleType("model_tools"); mt.get_tool_definitions = get_tool_definitions
tools_pkg = types.ModuleType("tools"); ts = types.ModuleType("tools.tool_search"); ts.resolve_underlying_call = resolve_underlying_call
agent_pkg = types.ModuleType("agent"); te = types.ModuleType("agent.tool_executor")
te._tool_search_scoped_names = lambda agent: frozenset(n for n in DEFERRED if n in getattr(agent, "_raw", ()))
sys.modules.update({"model_tools": mt, "tools": tools_pkg, "tools.tool_search": ts, "agent": agent_pkg, "agent.tool_executor": te})


def load(path):
    m = types.ModuleType("m_" + os.path.basename(path).replace(".", "_"))
    exec(compile(open(path).read(), path, "exec"), m.__dict__)
    return m


d = tempfile.mkdtemp()
files = {}
for name, text in (("background_review.py", REVIEW), ("system_prompt.py", PROMPT)):
    for kind in ("orig", "new"):
        files[kind, name] = os.path.join(d, kind + "_" + name)
        open(files[kind, name], "w").write(text)
rv, sp = files["new", "background_review.py"], files["new", "system_prompt.py"]
r1 = subprocess.run([sys.executable, PATCH, rv, sp], capture_output=True, text=True)
r2 = subprocess.run([sys.executable, PATCH, rv, sp], capture_output=True, text=True)
check("the patch applies to both stand-ins", r1.returncode == 0 and r1.stdout.count("patched") == 2, r1.stdout + r1.stderr)
check("a second run is a no-op", r2.returncode == 0 and "already patched" in r2.stdout, r2.stdout + r2.stderr)
check("both patched files compile", subprocess.run([sys.executable, "-m", "py_compile", rv, sp]).returncode == 0)

old_rv, new_rv = load(files["orig", "background_review.py"]), load(rv)
old_sp, new_sp = load(files["orig", "system_prompt.py"]), load(sp)


class Review:
    _memory_enabled = True
    _user_profile_enabled = True


for deferred, what in ((set(), "nothing deferred"), ({"skill_manage"}, "skill_manage deferred")):
    DEFERRED.clear(); DEFERRED.update(deferred)
    for mem in (False, True):
        wl, _ = new_rv._review_tool_whitelist(Review(), {}, mem)
        want = {"skill_manage", "skill_view", "skills_list", "read_file", "search_files"} | ({"memory"} if mem else set())
        if deferred:
            want |= {"tool_call", "tool_describe", "tool_search"}   # the review can still read the deferred schema
        check(f"review whitelist, {what}, memory review {mem}: today's list, skill_manage allowed"
              + (", tool_search/tool_describe too" if deferred else " (unchanged)"), wl == want, sorted(wl))
DEFERRED.clear(); DEFERRED.add("skill_manage")
wl_old, _ = old_rv._review_tool_whitelist(Review(), {}, False)
check("unpatched, skill_manage deferred: the review would deny skill_manage (why the patch exists)", "skill_manage" not in wl_old, sorted(wl_old))
wl_x, _ = new_rv._review_tool_whitelist(Review(), {"extra_tools": ["proposal_tool"]}, False)
check("configured extra_tools still add to the whitelist", "proposal_tool" in wl_x and "skill_manage" in wl_x)

call = lambda i, name, args: {"id": i, "function": {"name": name, "arguments": json.dumps(args)}}
msgs = [{"role": "assistant", "tool_calls": [
    call("a", "tool_call", {"calls": [{"name": "skill_manage", "arguments": {"action": "patch", "name": "downloads"}}]}),
    call("b", "skill_manage", {"action": "create", "name": "new-one"}),
    call("c", "tool_call", {"calls": [{"name": "todo_list", "arguments": {}}]}),
    call("d", "tool_call", "not a dict"),
    {"id": "e", "function": {"name": "tool_call", "arguments": "{broken"}},
    call("f", "memory", {"action": "add", "content": "x"}),
]}]
ids, det = new_rv._collect_review_call_details(msgs)
check("review summary: a skill_manage call made through tool_call is read as skill_manage, with its arguments",
      det.get("a", {}).get("tool") == "skill_manage" and det["a"]["action"] == "patch" and det["a"]["name"] == "downloads", det)
check("review summary: direct skill_manage and memory calls as before", det.get("b", {}).get("tool") == "skill_manage" and det.get("f", {}).get("tool") == "memory")
check("review summary: other tools through tool_call and broken arguments are ignored, never an error",
      not ({"c", "d", "e"} & set(det)) and ids == {"a", "b", "c", "d", "e", "f"}, det)
check("review summary: the unpatched code missed the tool_call one", "a" not in old_rv._collect_review_call_details(msgs)[1])


class Agent:
    def __init__(self, names, raw):
        self.valid_tool_names, self._raw = set(names), set(raw)


DEFERRED.clear(); DEFERRED.add("skill_manage")
deferred_agent = Agent({"memory", "skill_view", "tool_call", "tool_search", "tool_describe"}, {"memory", "skill_manage", "skill_view"})
check("memory guidance: a deferred skill_manage still counts as available", new_sp._tool_guidance_block(deferred_agent) == "SKILLS WRITABLE")
check("unpatched: it would say skill writing is unavailable", old_sp._tool_guidance_block(deferred_agent) == "SKILL WRITING UNAVAILABLE")
DEFERRED.clear()
check("memory guidance: skill_manage in the tools as before", new_sp._tool_guidance_block(Agent({"memory", "skill_manage"}, {"memory", "skill_manage"})) == "SKILLS WRITABLE")
check("memory guidance: no skill_manage at all (not even deferred) stays unavailable",
      new_sp._tool_guidance_block(Agent({"memory", "tool_call"}, {"memory"})) == "SKILL WRITING UNAVAILABLE")
DEFERRED.add("skill_manage")
check("memory guidance: deferred but no tool_call bridge stays unavailable",
      new_sp._tool_guidance_block(Agent({"memory"}, {"memory", "skill_manage"})) == "SKILL WRITING UNAVAILABLE")
te_bad = te._tool_search_scoped_names
te._tool_search_scoped_names = lambda agent: 1 / 0
check("memory guidance: an error in the scope lookup never breaks the prompt", new_sp._tool_guidance_block(deferred_agent) == "SKILL WRITING UNAVAILABLE")
te._tool_search_scoped_names = te_bad

bad_rv = os.path.join(d, "bad_review.py")
open(bad_rv, "w").write(REVIEW.replace("quiet_mode=True)}", "quiet_mode=True) }"))
bad_sp = os.path.join(d, "bad_prompt.py")
open(bad_sp, "w").write(PROMPT)
r3 = subprocess.run([sys.executable, PATCH, bad_rv, bad_sp], capture_output=True, text=True)
check("an altered anchor fails loudly and neither file is written", r3.returncode != 0 and "expected 1 match" in (r3.stdout + r3.stderr)
      and "aibridge-patch" not in open(bad_rv).read() + open(bad_sp).read(), r3.stderr)

hs = os.environ.get("HERMES_SRC")
if hs and os.path.isfile(os.path.join(hs, "agent", "background_review.py")):
    cr, cs = os.path.join(d, "real_review.py"), os.path.join(d, "real_prompt.py")
    shutil.copy(os.path.join(hs, "agent", "background_review.py"), cr)
    shutil.copy(os.path.join(hs, "agent", "system_prompt.py"), cs)
    r = subprocess.run([sys.executable, PATCH, cr, cs], capture_output=True, text=True)
    check("HERMES_SRC: the patch applies to the real files and they compile",
          r.returncode == 0 and subprocess.run([sys.executable, "-m", "py_compile", cr, cs]).returncode == 0, r.stdout + r.stderr)
else:
    print("skip HERMES_SRC not set: the real files are checked at image build time")

print("\n".join(fails) or "skill_manage_deferred_selftest: all ok")
sys.exit(1 if fails else 0)
