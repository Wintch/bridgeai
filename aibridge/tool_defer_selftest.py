#!/usr/bin/env python3
"""The tools start_hermes.sh defers behind tool_search (tools.tool_search.defer): what must be deferred to keep the fixed prompt small,
what must never be (a tool people use, or one the model needs before it can ask), and that every name is a real Hermes tool. With HERMES_SRC
set to a Hermes checkout, each name is looked up in its tools/*.py. Run: python3 -I tool_defer_selftest.py
"""
import glob
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
fails = []


def check(name, cond, detail=""):
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else "  " + str(detail)[:400]))
    if not cond:
        fails.append(name)


sh = open(os.path.join(HERE, "start_hermes.sh"), encoding="utf-8").read()
lines = re.findall(r"^cfg_set tools\.tool_search\.defer '(.*)'$", sh, re.M)
check("start_hermes.sh sets the defer list once, on a cfg_set line of its own (the boot-config stamp hashes those)", len(lines) == 1, lines)
defer = json.loads(lines[0]) if lines else []
check("the list is a JSON list of distinct names", isinstance(defer, list) and len(defer) == len(set(defer)) and all(isinstance(n, str) for n in defer))

# Prefix shrink (2026-12-01, operator approved): rarely used, large schemas.
for name in ("delegate_task", "skill_manage", "cronjob_manage", "browser_vault", "manage_connections", "computer_use"):
    check(f"{name} is deferred", name in defer)
# Never deferred: people tap clarify's Telegram buttons (Hermes's A/B: 18/18 -> 7/18 when deferred); session_search is needed before
# "I don't know"; process_manage is the only way to read a background command in the web chat; the rest are what every turn uses.
for name in ("clarify", "session_search", "process_manage", "memory", "terminal", "skill_view", "skills_list", "browser_exec",
             "tool_search", "tool_describe", "tool_call"):
    check(f"{name} is not deferred", name not in defer)
check("no browser_vault_* name (one browser_vault tool since Hermes v0.23)", not [n for n in defer if n.startswith("browser_vault_")], defer)

# delegate_task deferred: Hermes detaches every delegation (the joined variant is chosen from the delegate_task in the tools array),
# so the background mode is set on purpose, on a cfg_set line of its own, instead of following from the deferral by accident.
if "delegate_task" in defer:
    check("delegate_task deferred: delegation.gateway_mode background is set on a cfg_set line of its own",
          re.search(r"^cfg_set delegation\.gateway_mode background$", sh, re.M) is not None)
# Skills name deferred tools through tool_call: a backend that constrains tool names to the tools array cannot emit a bare deferred name.
lt = open(os.path.join(HERE, "SKILL_long_tasks.md"), encoding="utf-8").read()
check("skill long-tasks says to call delegate_task through tool_call", '"name": "delegate_task"' in lt and "tool_call" in lt)

# skill_manage deferred needs the patch that keeps the background review able to call it, and the patch must be in the image.
dock = open(os.path.join(HERE, "Dockerfile.hermes-agent"), encoding="utf-8").read()
if "skill_manage" in defer:
    check("skill_manage deferred: patches/skill_manage_deferred.py is applied in the image",
          re.search(r"^RUN python3 /tmp/skill_manage_deferred\.py \S+/agent/background_review\.py \S+/agent/system_prompt\.py", dock, re.M) is not None)
check("the skills header patch is applied in the image after steer_answers_both (same file)",
      0 < dock.find("/tmp/steer_answers_both.py /root") < dock.find("RUN python3 /tmp/skills_index_lean.py /root/.hermes/hermes-agent/agent/prompt_builder.py"))

# The comment above the list explains each choice.
block = sh[:sh.find("cfg_set tools.tool_search.defer")]
block = block[block.rfind("\n\n"):] if "\n\n" in block else block
for word in ("clarify", "delegate_task", "skill_manage", "browser_vault", "cronjob_manage", "process_manage"):
    check(f"the comment above the list says why for {word}", word in block[-3000:])

hs = os.environ.get("HERMES_SRC")
if hs and os.path.isfile(os.path.join(hs, "toolsets.py")):
    # A tool is real when a toolset names it (toolsets.py) or a tool module registers it (name="X"); manage_connections is only the first.
    src = open(os.path.join(hs, "toolsets.py"), encoding="utf-8").read()
    src += "".join(open(p, encoding="utf-8", errors="replace").read() for p in glob.glob(os.path.join(hs, "tools", "*.py")))
    known = lambda n: re.search(r'["\']' + re.escape(n) + r'["\']', src) is not None
    unknown = [n for n in defer if not known(n)]
    check(f"HERMES_SRC: every deferred name is a real Hermes tool (unknown: {unknown or 'none'})", not unknown)
    check("HERMES_SRC: the lookup would have caught the old browser_vault_list name", not known("browser_vault_list"))
else:
    print("skip HERMES_SRC not set: the names are not looked up in Hermes's source")

print("\n".join(fails) or "tool_defer_selftest: all ok")
sys.exit(1 if fails else 0)
