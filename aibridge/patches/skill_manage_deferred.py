#!/usr/bin/env python3
"""Patch Hermes so skill_manage keeps working when it is deferred behind tool_search (start_hermes.sh tools.tool_search.defer).

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: skill_manage_deferred.py <path to agent/background_review.py> <path to agent/system_prompt.py>

Why (prefix shrink, 2026-12-01, operator approved): skill_manage's schema is ~3.5k chars on every model call, and it was called once in
3 days. Deferred, the model still calls it by name (Hermes reroutes the call through tool_call). Three places of Hermes did not expect that:
  1. The background review (after a turn: save memory, create or patch skills) allows only the tools its toolsets give AFTER deferral.
     With skill_manage deferred that list has tool_search/tool_describe/tool_call instead, and the review's skill_manage call (unwrapped
     before the check) was denied: the self-improvement review would stop with no error. The list is now the union of the lists before
     and after deferral: today's list (skill_manage, skill_view, skills_list) plus the read-only tool_search/tool_describe, so the review
     can still read skill_manage's schema.
  2. The review's summary for the chat looks for skill_manage calls by name; a call made through tool_call is now read as the tool inside.
  3. The memory guidance of the system prompt would say "skill writing is unavailable". It now counts a deferred skill_manage as available.
Nothing changes while skill_manage is not deferred.
Left as it is, on purpose: Hermes's one-line SKILLS_GUIDANCE ("record it with skill_manage for future reuse", system_prompt.py) is
added only when skill_manage is in the tools array, so it leaves the prompt with the deferral. The approved plan drops the in-turn
skill_manage nudges; the background review still records workflows after a turn, and the memory guidance and the SOUL still say a
lesson goes in a skill.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build
loudly. Re-running on an already-patched file is a no-op. Both new texts are computed before either file is written.
"""
import os
import sys

MARK = "# aibridge-patch: skill_manage_deferred"


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


def patch_review(path: str):
    """New text for agent/background_review.py, or None when it already carries the patch."""
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        return None
    src = replace_once(
        src,
        '    whitelist = {t["function"]["name"] for t in get_tool_definitions(enabled_toolsets=review_toolsets, quiet_mode=True)}\n',
        '    # Before and after deferral: a deferred skill_manage stays allowed, and so do tool_search/tool_describe.  ' + MARK + '\n'
        '    whitelist = {t["function"]["name"] for t in get_tool_definitions(enabled_toolsets=review_toolsets, quiet_mode=True)}\n'
        '    whitelist |= {t["function"]["name"] for t in get_tool_definitions(enabled_toolsets=review_toolsets, quiet_mode=True,\n'
        '                                                                      skip_tool_search_assembly=True)}\n',
        "review whitelist")
    src = replace_once(
        src,
        '            fn_name = fn.get("name", "")\n',
        '            fn_name = fn.get("name", "")\n'
        '            if fn_name == "tool_call":  ' + MARK + ' (a deferred tool is called through tool_call)\n'
        '                try:\n'
        '                    from tools.tool_search import resolve_underlying_call as _ruc\n'
        '                    _a = fn.get("arguments", "{}")\n'
        '                    _n, _args, _err = _ruc(json.loads(_a) if isinstance(_a, str) else (_a or {}))\n'
        '                    if not _err and _n in notify_tools:\n'
        '                        fn, fn_name = {"name": _n, "arguments": json.dumps(_args)}, _n\n'
        '                except Exception:\n'
        '                    pass\n',
        "review call details")
    return src


def patch_prompt(path: str):
    """New text for agent/system_prompt.py, or None when it already carries the patch."""
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        return None
    src = replace_once(
        src,
        "def _tool_guidance_block(agent: Any) -> Optional[str]:\n",
        "def _aibridge_skill_manage_deferred(agent: Any) -> bool:  " + MARK + "\n"
        '    """skill_manage deferred behind tool_search is still callable (by its name, or through tool_call)."""\n'
        "    try:\n"
        "        from agent.tool_executor import _tool_search_scoped_names\n"
        '        return "tool_call" in (agent.valid_tool_names or ()) and "skill_manage" in _tool_search_scoped_names(agent)\n'
        "    except Exception:\n"
        "        return False\n"
        "\n"
        "\n"
        "def _tool_guidance_block(agent: Any) -> Optional[str]:\n",
        "_tool_guidance_block definition")
    src = replace_once(
        src,
        '            skill_manage_available="skill_manage" in names,\n',
        '            skill_manage_available="skill_manage" in names or _aibridge_skill_manage_deferred(agent),\n',
        "memory guidance skill_manage_available")
    return src


def write_atomic(path: str, data: str) -> None:
    """Write via a temp file in the same directory + os.replace, so a crash never leaves a half-written target."""
    tmp = path + ".tmp-skill_manage_deferred"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data)
        os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main(review_path: str, prompt_path: str) -> None:
    new_review, new_prompt = patch_review(review_path), patch_prompt(prompt_path)
    if new_review is None and new_prompt is None:
        print("already patched, nothing to do")
        return
    for path, text in ((review_path, new_review), (prompt_path, new_prompt)):
        if text is not None:
            write_atomic(path, text)
            print("patched", path)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
