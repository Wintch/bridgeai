#!/usr/bin/env python3
"""Every gateway verb is in the usage text the agent reads (`gateway ayuda` prints the docstring). Review 2026-11-07: `virus`
existed for days without a line there. Run: python3 -I gateway_usage_selftest.py"""
import ast, os, re, sys

src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "gateway.py"), encoding="utf-8").read()
doc = ast.get_docstring(ast.parse(src)) or ""
m = re.search(r"cmds = \{(.*?)\}", src, re.S)
keys = re.findall(r'"([a-z_-]+)":', m.group(1)) if m else []
ALIASES = {"estado", "ayuda", "ссылки"}   # aliases of status/help/links, described once with the main verb
# an older (Spanish) verb is a hidden alias of its English name (HELP_AREA in gateway.py): the usage text shows the English one only
older = dict(re.findall(r'"([a-zа-я_-]+)": "([a-z_-]+)"', re.search(r"HELP_AREA = \{(.*?)\}", src, re.S).group(1)))
english = {en: old for old, en in older.items()}
missing = [k for k in keys if k not in ALIASES
           and not any(n and re.search(r"gateway " + re.escape(n) + r"\b", doc) for n in (k, older.get(k), english.get(k)))]
shown_old = [o for o in older if o not in ("tareas",) and re.search(r"^  gateway " + re.escape(o) + r"\b", doc, re.M)]
print(f"older Spanish verbs still shown as a usage entry: {shown_old or 'none'}")
if shown_old:
    sys.exit(1)
print(f"{len(keys)} verbs, missing from the usage text: {missing or 'none'}")
sys.exit(1 if (missing or not keys) else 0)
