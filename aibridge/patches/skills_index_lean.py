#!/usr/bin/env python3
"""Patch Hermes's skills block (## Skills in the system prompt) to cost fewer tokens on every model call.

Applied at image build time (see Dockerfile.hermes-agent) against the pinned Hermes commit.
Usage: skills_index_lean.py <path to agent/prompt_builder.py>

Why (prefix shrink, 2026-12-01, operator approved): the fixed part of every request was 21-23k tokens, and the home GPU read a 22.2k-token
first turn in 49 s. Two parts of the skills block repeat what the SOUL already says:
  1. The header (~1.1k chars) told the model to load a skill when one "is even partially relevant", to "err on the side of loading" and to
     "fix it with skill_manage". Each speculative load puts a whole SKILL.md (1-10k tokens) into the conversation. It becomes one sentence:
     load a skill when it (or the capabilities index) names the task, skip the rest. Its lines on writing skills ("offer to save as a
     skill", "update it before finishing") go too: the background review patches skills after a turn, and skill_manage is deferred.
  2. A skill that has a row in the capabilities index (/app/capabilities_index.md, intent -> command | skill, part of the SOUL) is listed
     by name only, in one "[names only]: a, b, c" line at the end of the block (the format Hermes's own focus mode uses, which
     agent/skills_index_delta.py reads). Its description is not needed twice. The names are read once per process; with no index file
     the block is exactly as before. hermes-agent has no row, so its "- hermes-agent:" line (system_prompt.py looks for it) stays.
The oneshot (single query) header is not changed.

Each replacement must match exactly once; anything else aborts, so a Hermes commit bump that changes this code fails the build
loudly. Re-running on an already-patched file is a no-op.
"""
import os
import sys

MARK = "# aibridge-patch: skills_index_lean"

# The new header, also read by ops/prompt_budget.py to size the block.
HEADER = ("## Skills\n"
          "When a skill below (or the capabilities index) names the task, load it with skill_view(name) and follow it: it holds the "
          "commands and steps that work here. Skip skills that do not apply.\n")
NOTE = "\n(Skills under [names only] have their line in the capabilities index of your rules; they load with skill_view(name) as usual.)"


def replace_once(src: str, old: str, new: str, what: str) -> str:
    n = src.count(old)
    if n != 1:
        sys.exit(f"patch failed: {what}: expected 1 match, found {n}")
    return src.replace(old, new, 1)


HELPER = '''_AIBRIDGE_LEAN_NAMES = None  # aibridge-patch: skills_index_lean


def _aibridge_lean_names() -> frozenset:
    """Skills that have a row in the capabilities index (`intent -> command | skill`): listed by name only. Read once per process."""
    global _AIBRIDGE_LEAN_NAMES
    if _AIBRIDGE_LEAN_NAMES is None:
        import re as _re
        try:
            with open(os.environ.get("AIBRIDGE_CAPS_INDEX", "/app/capabilities_index.md"), encoding="utf-8") as f:
                _AIBRIDGE_LEAN_NAMES = frozenset(m.group(1) for m in _re.finditer(r"^- .* -> `.*` \\| ([a-z0-9-]+)$", f.read(), _re.M))
        except (OSError, ValueError):
            _AIBRIDGE_LEAN_NAMES = frozenset()
    return _AIBRIDGE_LEAN_NAMES


def _render_skills_index('''

OLD_HEADER = r'''    return (
        "## Skills\n"
        "Before replying, scan the skills below. If a skill matches or is even partially relevant to your "
        "task, you MUST load it with skill_view(name) and follow its instructions. Err on the side of "
        "loading — it is always better to have context you don't need than to miss critical steps, pitfalls, "
        "or established workflows. Skills contain specialized knowledge — API endpoints, tool-specific "
        "commands, and proven workflows that outperform general-purpose approaches. Load the skill "
        f"even if you think you could handle the task with basic tools like {_basic_tools}. "
        "Skills also encode the user's preferred approach, conventions, and quality standards for tasks like "
        "code review, planning, and testing — load them even for tasks you already know how to do, because "
        "the skill defines how it should be done here.\n"
        "If a skill has issues, fix it with skill_manage(action='patch').\n"
        "After difficult/iterative tasks, offer to save as a skill. If a skill you loaded was missing steps, "
        "had wrong commands, or needed pitfalls you discovered, update it before finishing.\n"
        "\n"
        "<available_skills>\n"
        + "\n".join(index_lines) + "\n"
        "</available_skills>\n\n"
        "Only proceed without loading a skill if genuinely none are relevant to the task."
        + hidden_note
    )
'''

NEW_HEADER = r'''    return (  # aibridge-patch: skills_index_lean (short header)
        "## Skills\n"
        "When a skill below (or the capabilities index) names the task, load it with skill_view(name) and follow it: it holds the "
        "commands and steps that work here. Skip skills that do not apply.\n"
        "\n"
        "<available_skills>\n"
        + "\n".join(index_lines) + "\n"
        "</available_skills>"
        + hidden_note
    )
'''

OLD_LOOP_START = '''    index_lines = []
    for category in sorted(skills_by_category):
'''
NEW_LOOP_START = '''    index_lines = []
    _lean_set, _lean_names = _aibridge_lean_names(), []  # aibridge-patch: skills_index_lean
    for category in sorted(skills_by_category):
'''

OLD_ROWS = '''        indent = "  " if len(rows) == 1 else "    "
'''
NEW_ROWS = '''        _lean_names += [n for n in rows if n in _lean_set]  # aibridge-patch: skills_index_lean (names only)
        rows = {n: d for n, d in rows.items() if n not in _lean_set}
        if not rows:
            continue
        indent = "  " if len(rows) == 1 else "    "
'''

OLD_AFTER_LOOP = '''    from agent.oneshot_footprint import ONESHOT_SKILLS_LOAD_GUIDANCE, is_single_query_session
'''
NEW_AFTER_LOOP = '''    if _lean_names:  # aibridge-patch: skills_index_lean
        index_lines.append("  [names only]: " + ", ".join(sorted(set(_lean_names))))
        hidden_note += (
            "\\n(Skills under [names only] have their line in the capabilities index of your rules; they load with skill_view(name) as usual.)")
    from agent.oneshot_footprint import ONESHOT_SKILLS_LOAD_GUIDANCE, is_single_query_session
'''


def write_atomic(path: str, data: str) -> None:
    """Write via a temp file in the same directory + os.replace, so a crash never leaves a half-written target."""
    tmp = path + ".tmp-skills_index_lean"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(data)
        os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main(path: str) -> None:
    src = open(path, encoding="utf-8").read()
    if MARK in src:
        print("already patched, nothing to do")
        return
    src = replace_once(src, "def _render_skills_index(", HELPER, "_render_skills_index definition")
    src = replace_once(src, OLD_LOOP_START, NEW_LOOP_START, "index_lines loop start")
    src = replace_once(src, OLD_ROWS, NEW_ROWS, "per-category rows indent")
    src = replace_once(src, OLD_AFTER_LOOP, NEW_AFTER_LOOP, "oneshot import after the loop")
    src = replace_once(src, OLD_HEADER, NEW_HEADER, "## Skills header")
    write_atomic(path, src)
    print("patched", path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
