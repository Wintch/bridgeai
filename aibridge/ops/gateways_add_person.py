#!/usr/bin/env python3
"""Add a person to the operator's master gateway list from an existing one (run on the Docker host from ~/aibridge).

  python3 ops/gateways_add_person.py <new stack> --like <existing stack> [--lang <tag>] [--dry-run]

Copies only what is shared by design, listed in SHARED: the speech/GPU hosts the person may use, the cloud settings and model
order, the installation's languages and the restrictions and hardening of the copied stack. Every other entry stays with the
person it was written for: tokens and keys (escritorio, escritorios, confirmer, zabbix, maquinas), consents (allow_training,
job_decide), permissions (lugar, degraded_mcp_allow), identity and accounts (tasks, tareas, canal, web, claude, public_urls,
tts_voice, tts_voices, lang) and any key this list does not name yet. The names of the entries left out are printed: give the
new person their own where they need one. Printed values that look like secrets show only their last 4 characters. The master
(ops/gateways.json, never in git) is backed up as ops/gateways.json.bak-<date> first; nothing is written when the new
name is already there. Afterwards: python3 ops/gateways_sync.py writes stacks/<new>/gateways/gateways.json.
Test: python3 ops/gateways_add_person.py --selftest
"""
import contextlib
import copy
import datetime
import io
import json
import os
import re
import shutil
import sys
import tempfile

# The only per-stack keys another person's stack receives. A list of what IS copied, so that a key added to gateways_sync.py stays
# personal until someone decides here that it is not. Restrictions (gpu_only, local_only, degraded_guard, degraded_high_impact,
# credproxy) are copied: without them the new stack could do more than the one it was copied from.
# cloud_direct is NOT copied (nor local_last, which only means something next to it): it makes the router skip the home model and the
# consent question, so a new person would use the cloud without anyone having asked them. Each person gets it only by a decision for them.
SHARED = ("voice", "gpu", "gpu_only", "cloud_mode", "cloud_order", "aux_order", "explore_skip",
          "local_only", "subagent_spread", "subagent_pool", "reasoning_budget", "langs", "degraded_guard", "degraded_high_impact",
          "credproxy")
NAME_RE = re.compile(r"[a-z][a-z0-9]{1,19}")


def add_person(master, new, like, lang=None):
    stacks = master.get("stacks") or {}
    if new in stacks:
        raise SystemExit(f"{new} is already in the master list: nothing to do")
    if like not in stacks:
        raise SystemExit(f"{like} is not in the master list (stacks: {', '.join(stacks)})")
    entry = {k: copy.deepcopy(v) for k, v in stacks[like].items() if k in SHARED}
    if lang and lang != "auto":
        if not re.fullmatch(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})?", lang):
            raise SystemExit(f"--lang takes a language tag such as es or pt-BR, not {lang!r}")
        entry["lang"] = lang
    out = copy.deepcopy(master)
    out["stacks"][new] = entry
    return out


def masked(v):
    """The entry as printed: any token, key, password or secret value shows only its last 4 characters (a copied
    entry printed the operator's Zabbix API token in full on the terminal)."""
    if isinstance(v, dict):
        return {k: ("…" + x[-4:] if isinstance(x, str) and re.search(r"token|key|secret|password", k, re.I) and x else masked(x))
                for k, x in v.items()}
    if isinstance(v, list):
        return [masked(x) for x in v]
    return v


def main(argv):
    if "--selftest" in argv:
        return selftest()
    args = [a for a in argv if not a.startswith("--")]
    opts = {}
    i = 0
    while i < len(argv):
        if argv[i] in ("--like", "--lang"):
            opts[argv[i][2:]] = argv[i + 1]
            args = [a for a in args if a != argv[i + 1]]
            i += 1
        i += 1
    if len(args) != 1 or "like" not in opts or not NAME_RE.fullmatch(args[0]):
        print(__doc__, file=sys.stderr)
        return 2
    path = os.path.join("ops", "gateways.json")
    master = json.load(open(path))
    new = add_person(master, args[0], opts["like"], opts.get("lang"))
    shown = new["stacks"][args[0]]
    print(f"{args[0]}: " + json.dumps({k: (v if k != "cloud_order" else f"{len(v)} models") for k, v in masked(shown).items()}))
    left = sorted(k for k in master["stacks"][opts["like"]] if k not in SHARED)
    if left:
        print(f"not copied from {opts['like']} (names only): {', '.join(left)}")
    if "--dry-run" in argv:
        print("dry run: nothing written")
        return 0
    shutil.copy2(path, f"{path}.bak-{datetime.date.today():%Y%m%d}")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(new, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)
    print("written; next: python3 ops/gateways_sync.py")
    return 0


def selftest():
    m = {"hosts": ["h1"], "stacks": {"a": {"voice": ["h1"], "gpu": ["h1"], "tts_voice": "a-es", "tts_voices": ["a-es"],
                                         "cloud_direct": True, "cloud_order": ["x", "y"], "claude": [{"name": "c"}],
                                         "web": {"repo": "r"}, "lang": "ru", "zabbix": {"url": "u", "token": "SECRETTOKEN1234"},
                                         "maquinas": {"url": "u", "key": "SECRETKEY5678", "machines": {"pc": "m"}}}}}
    n = add_person(m, "b", "a")
    e = n["stacks"]["b"]
    ok = [e == {"voice": ["h1"], "gpu": ["h1"], "cloud_order": ["x", "y"]},   # cloud_direct stays behind: the new person is asked first
          n["stacks"]["a"] == m["stacks"]["a"], "b" not in m["stacks"],
          add_person(m, "b", "a", "ru")["stacks"]["b"]["lang"] == "ru",
          add_person(m, "b", "a", "es")["stacks"]["b"]["lang"] == "es",   # written even for Spanish: the default is English
          "lang" not in add_person(m, "b", "a", "auto")["stacks"]["b"],
          "maquinas" not in e]   # one person's machine-provider key never reaches another person's stack
    ok.append(masked({"zabbix": {"token": "SECRETTOKEN1234", "url": "u"}, "api_key": "abcd9876", "gpu": ["h1"]})
              == {"zabbix": {"token": "…1234", "url": "u"}, "api_key": "…9876", "gpu": ["h1"]})
    e["cloud_order"].append("z")
    ok.append(m["stacks"]["a"]["cloud_order"] == ["x", "y"])
    # every other per-stack key gateways_sync.py reads that is a credential, consent, permission or identity, one check each
    theirs = {"confirmer": {"token": "CONFIRMTOKEN000001", "person": "owner"}, "escritorio": {"host": "h1", "token": "PLACETOKEN01"},
              "escritorios": [{"host": "h1", "token": "PLACETOKEN02", "name": "work"}], "allow_training": True,
              "job_decide": {"enabled": True}, "tasks": {"url": "u", "repo": "o/r", "me": "bot-a", "accept_from": ["bot-z"]},
              "tareas": {"url": "u", "repo": "o/r", "me": "bot-a"}, "lugar": ["h1"], "degraded_mcp_allow": ["mcp:files"],
              "public_urls": {"http://old.example:1": "https://a.example"}, "claude": [{"name": "c"}], "web": {"repo": "r"},
              "canal": {"chat": "@ChannelName", "title": "t"}, "tts_voice": "a-es", "tts_voices": ["a-es"], "lang": "ru",
              "zabbix": {"token": "t"}, "maquinas": {"key": "k"}, "a_key_added_later": {"token": "t"},
              "cloud_direct": True, "local_last": True}   # the consent question is skipped for them, not for the person copied from them
    shared = {"voice": ["h1"], "gpu": ["h1"], "gpu_only": {"h1": ["llm"]}, "cloud_mode": "explore",
              "cloud_order": ["x"], "aux_order": [], "explore_skip": ["y"], "local_only": True,
              "subagent_spread": True, "subagent_pool": ["x"], "reasoning_budget": 0, "langs": ["en"], "degraded_guard": "strict",
              "degraded_high_impact": ["mcp:*"], "credproxy": True}
    got = add_person({"stacks": {"a": {**theirs, **shared}}}, "b", "a")["stacks"]["b"]
    for key in theirs:
        ok.append(key not in got)
    ok.append(got == shared)   # what is shared by design, restrictions included, arrives unchanged
    with tempfile.TemporaryDirectory() as d:   # the run itself: only names of what stayed behind are printed, and nothing of it is written
        os.mkdir(os.path.join(d, "ops"))
        with open(os.path.join(d, "ops", "gateways.json"), "w") as f:
            json.dump({"stacks": {"a": {**theirs, **shared}}}, f)
        here, out = os.getcwd(), io.StringIO()
        try:
            os.chdir(d)
            with contextlib.redirect_stdout(out):
                rc = main(["bo", "--like", "a"])
            with open(os.path.join("ops", "gateways.json")) as f:
                written = json.load(f)["stacks"]["bo"]
        finally:
            os.chdir(here)
        ok.append(rc == 0 and written == shared and "not copied from a" in out.getvalue() and "lugar" in out.getvalue())
        ok.append(not any(v in out.getvalue() for v in ("CONFIRMTOKEN000001", "PLACETOKEN01", "PLACETOKEN02", "bot-z")))
    for bad in (lambda: add_person(m, "a", "a"), lambda: add_person(m, "c", "zzz"), lambda: add_person(m, "c", "a", "es; rm")):
        try:
            bad()
            ok.append(False)
        except SystemExit:
            ok.append(True)
    print("selftest:", "all passed" if all(ok) else f"FAILED {ok}")
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
