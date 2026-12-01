#!/usr/bin/env python3
"""Self-test for patches/skills_index_lean.py on a stand-in of Hermes's agent/prompt_builder.py (_render_skills_index of the pinned
commit a428f53, verbatim). The real file is checked at image build time (the patch aborts unless each anchor matches once). With HERMES_SRC
set to a Hermes checkout, the patch is also applied to a copy of its agent/prompt_builder.py. Run: python3 -I skills_index_lean_selftest.py
"""
import os
import re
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
PATCH = os.path.join(HERE, "patches", "skills_index_lean.py")
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[:600]))
    if not cond:
        fails.append(name)


# Stand-in: the module head the function needs, then the function itself as it is at a428f53.
STANDIN = """import os


def _helper_above():
    return None


""" + r'''def _render_skills_index(
    skills_by_category: dict[str, list[tuple[str, str]]],
    compact_categories: frozenset[str] | None, available_tools: set[str] | None, unloadable: list[str] = (),
) -> str:
    """Render the ## Skills block; "" when there is nothing to list. *unloadable* names (different skills
    sharing a name AND relative path within one tier — one root or several) get a rename note instead of a row skill_view would refuse."""
    if not skills_by_category:
        return ""
    # Demoted categories collapse to one names-only line. NEVER drop entries — agent-created skills are the
    # model's project memory and it won't rediscover them via skills_list. Nested categories follow their parent.
    demoted = frozenset(cat for cat in skills_by_category if cat.split("/", 1)[0] in (compact_categories or frozenset()))
    hidden_note = (
        "\n(Categories marked [names only] are outside the current coding "
        "context, so their descriptions are omitted — the skills work "
        "normally and load with skill_view(name) as usual.)"
    ) if demoted else ""
    if unloadable:
        hidden_note += (f"\n(A copy of {', '.join(unloadable)} is not listed: it shares both its name and its path "
                        "with a different skill in the same skills directory tier (e.g. another external_dirs entry), "
                        "so skill_view cannot load it — rename one.)")
    # Don't name web_search when the session has no web tools (dangling reference).
    _basic_tools = "terminal" if available_tools is not None and "web_search" not in available_tools else "web_search or terminal"
    index_lines = []
    for category in sorted(skills_by_category):
        entries = skills_by_category[category]
        if category in demoted:
            index_lines.append(f"  {category} [names only]: {', '.join(sorted({n for n, _ in entries}))}")
            continue
        rows: dict[str, str] = {}
        for name, desc in sorted(entries, key=lambda x: x[0]):  # stable: first entry per name wins
            rows.setdefault(name, desc)
        # A one-skill category is a single top-level row: its header would only repeat what the row
        # says (a skill at the top of the tree is its own category, so the name printed twice).
        indent = "  " if len(rows) == 1 else "    "
        if len(rows) > 1:
            index_lines.append(f"  {category}:")
        index_lines.extend(f"{indent}- {name}: {desc}" if desc else f"{indent}- {name}" for name, desc in rows.items())
    from agent.oneshot_footprint import ONESHOT_SKILLS_LOAD_GUIDANCE, is_single_query_session
    if is_single_query_session():
        return (
            ONESHOT_SKILLS_LOAD_GUIDANCE
            + "\n<available_skills>\n" + "\n".join(index_lines) + "\n</available_skills>"
            + hidden_note
        )
    return (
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

''' + """

def _oneshot_prompt_variant() -> bool:
    return False
"""

# agent.oneshot_footprint stand-in: the oneshot header and the switch
ONESHOT = "ONESHOT HEADER: load a skill only when the task needs it.\n"
fake_agent = types.ModuleType("agent")
fake_of = types.ModuleType("agent.oneshot_footprint")
fake_of.ONESHOT_SKILLS_LOAD_GUIDANCE = ONESHOT
fake_of.is_single_query_session = lambda: fake_of.oneshot
fake_of.oneshot = False
sys.modules["agent"], sys.modules["agent.oneshot_footprint"] = fake_agent, fake_of

# skills_index_delta.index_entries of a428f53 (verbatim logic): how Hermes reads the block back every turn
_BLOCK_RE = re.compile(r"<available_skills>\n?(.*?)</available_skills>", re.DOTALL)
_NAMES_ONLY_RE = re.compile(r"\[names only\]:\s*(.+)$")


def index_entries(prompt):
    match = _BLOCK_RE.search(prompt)
    entries = {}
    for line in match.group(1).splitlines() if match else ():
        if line.strip().startswith("- ") and (name := line.strip()[2:].split(": ", 1)[0].strip()):
            entries.setdefault(name, line.rstrip())
        elif names_only := _NAMES_ONLY_RE.search(line):
            for name in filter(None, (n.strip() for n in names_only.group(1).split(","))):
                entries.setdefault(name, "")
    return entries


def load(path, index_path):
    os.environ["AIBRIDGE_CAPS_INDEX"] = index_path
    m = types.ModuleType("pb_" + str(abs(hash((path, index_path)))))
    exec(compile(open(path).read(), path, "exec"), m.__dict__)
    return m


d = tempfile.mkdtemp()
orig = os.path.join(d, "orig.py")
open(orig, "w").write(STANDIN)
p = os.path.join(d, "prompt_builder.py")
open(p, "w").write(STANDIN)
os.chmod(p, 0o644)
r1 = subprocess.run([sys.executable, PATCH, p], capture_output=True, text=True)
r2 = subprocess.run([sys.executable, PATCH, p], capture_output=True, text=True)
check("the patch applies to the stand-in", r1.returncode == 0 and "patched" in r1.stdout, r1.stdout + r1.stderr)
check("a second run is a no-op", r2.returncode == 0 and "already patched" in r2.stdout, r2.stdout + r2.stderr)
check("the patched file compiles and keeps its mode", subprocess.run([sys.executable, "-m", "py_compile", p]).returncode == 0
      and (os.stat(p).st_mode & 0o777) == 0o644)
check("no temp file is left behind", sorted(os.listdir(d)) in (["orig.py", "prompt_builder.py"], ["__pycache__", "orig.py", "prompt_builder.py"]))

idx = os.path.join(d, "capabilities_index.md")
open(idx, "w").write(open(os.path.join(HERE, "capabilities_index.md"), encoding="utf-8").read())
SKILLS = {
    "media": [("gpu-transcode", "Convert video on the GPU host"), ("davinci-resolve", "Edit with DaVinci Resolve"),
              ("video-understanding", "Ask about a video")],
    "maps": [("maps", "Places and routes")],
    "autonomous-ai-agents": [("hermes-agent", "How Hermes works")],
    "productivity": [("pdf", "Read and make PDFs"), ("job-search", "Find job offers")],
}
old = load(orig, idx)._render_skills_index(SKILLS, None, {"web_search", "terminal"})
new_mod = load(p, idx)
new = new_mod._render_skills_index(SKILLS, None, {"web_search", "terminal"})
lean = new_mod._aibridge_lean_names()
spec = types.ModuleType("patchmod")
exec(compile(open(PATCH).read(), PATCH, "exec"), spec.__dict__)

check("the unpatched stand-in has the long header (the anchor is the real text)", "Err on the side" in old and "skill_manage(action='patch')" in old)
check("patched: no 'Err on the side', no skill_manage line, no closing 'Only proceed' line",
      "Err on the side" not in new and "skill_manage" not in new and "Only proceed without" not in new, new)
check("patched: the header is the patch's HEADER (prompt_budget sizes it from there)", new.startswith(spec.HEADER + "\n<available_skills>\n"), new[:300])
check("patched: the header is much shorter", len(new.split("<available_skills>")[0]) < 260 < len(old.split("<available_skills>")[0]))
check("indexed skills (a row in the capabilities index) leave their own row", not re.search(r"- (gpu-transcode|maps|job-search|video-understanding):", new), new)
check("indexed skills are on one [names only] line, sorted", "\n  [names only]: gpu-transcode, job-search, maps, video-understanding\n" in new, new)
check("the note explains [names only] once (the patch's NOTE)", new.count("[names only]") == 2 and new.endswith(spec.NOTE), new[-300:])
check("hermes-agent keeps its row (system_prompt.py looks for '- hermes-agent:')", "- hermes-agent: How Hermes works" in new)
check("a skill with no index row keeps its description", "- davinci-resolve: Edit with DaVinci Resolve" in new and "- pdf: Read and make PDFs" in new)
check("Hermes reads every skill back from the block (skills_index_delta): same names as before",
      set(index_entries(new)) == set(index_entries(old)) == {n for v in SKILLS.values() for n, _ in v}, (index_entries(new), index_entries(old)))
check("the names set holds the index's skills, not its commands", {"job-search", "maps", "downloads", "canal", "job-notify"} <= lean
      and "hermes-agent" not in lean and "gateway" not in lean and len(lean) >= 30, sorted(lean))

# no index file: the rows are the unpatched ones, no note
gone = load(p, os.path.join(d, "missing.md"))._render_skills_index(SKILLS, None, {"web_search", "terminal"})
block = lambda t: t.split("<available_skills>")[1].split("</available_skills>")[0]
check("no index file: the rows are exactly the unpatched ones, and no [names only] line or note", block(gone) == block(old) and "[names only]" not in gone)
# a category whose skills are all indexed disappears; its skills are still named
one = load(p, idx)._render_skills_index({"maps": [("maps", "x")]}, None, None)
check("only indexed skills: the block holds the one names-only line", block(one) == "\n  [names only]: maps\n", one)
# focus mode (compact_categories) still works on the rest
foc = load(p, idx)._render_skills_index(SKILLS, frozenset({"productivity"}), None)
check("Hermes's own [names only] categories still work alongside", "  productivity [names only]: job-search, pdf" in foc
      and "outside the current coding" in foc and set(index_entries(foc)) == set(index_entries(old)), foc)
# oneshot: its own header, untouched
fake_of.oneshot = True
os_old = load(orig, idx)._render_skills_index(SKILLS, None, None)
os_new = load(p, os.path.join(d, "missing.md"))._render_skills_index(SKILLS, None, None)
fake_of.oneshot = False
check("oneshot sessions keep their own header unchanged", os_old.startswith(ONESHOT) and os_new == os_old, (os_old[:200], os_new[:200]))
check("empty input still renders nothing", load(p, idx)._render_skills_index({}, None, None) == "")

bad = os.path.join(d, "other.py")
open(bad, "w").write(STANDIN.replace("Err on the side of ", "Err on the side  of "))
r3 = subprocess.run([sys.executable, PATCH, bad], capture_output=True, text=True)
check("an altered anchor fails loudly and writes nothing", r3.returncode != 0 and "expected 1 match" in (r3.stdout + r3.stderr)
      and "aibridge-patch" not in open(bad).read(), r3.stderr)

hs = os.environ.get("HERMES_SRC")
real = os.path.join(hs, "agent", "prompt_builder.py") if hs else ""
if real and os.path.isfile(real):
    cp = os.path.join(d, "real_prompt_builder.py")
    shutil.copy(real, cp)
    steer = subprocess.run([sys.executable, os.path.join(HERE, "patches", "steer_answers_both.py"), cp], capture_output=True, text=True)
    r = subprocess.run([sys.executable, PATCH, cp], capture_output=True, text=True)
    check("HERMES_SRC: the patch applies to the real prompt_builder.py after steer_answers_both and compiles",
          steer.returncode == 0 and r.returncode == 0 and subprocess.run([sys.executable, "-m", "py_compile", cp]).returncode == 0, r.stdout + r.stderr)
else:
    print("skip HERMES_SRC not set: the real prompt_builder.py is checked at image build time")

print("\n".join(fails) or "skills_index_lean_selftest: all ok")
sys.exit(1 if fails else 0)
