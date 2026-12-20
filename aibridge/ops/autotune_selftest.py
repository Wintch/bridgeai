#!/usr/bin/env python3
"""Offline checks for ops/autotune.py on fake stacks (config.yaml, jobs.json, a small state.db, agent.log, telemetry db, sleep log):
each recommendation rule, the host section, that the run writes nothing, and that no message text ever reaches the output.
Run: python3 -I ops/autotune_selftest.py"""
import hashlib, importlib.util, json, os, sqlite3, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "autotune.py")
FAIL = []
SECRET = "ZEBRAQUARTZ"          # message text that must never be printed
NOW = time.time()
OLD = NOW - 60 * 86400          # before the 30-day window
RECENT = NOW - 3 * 86400


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f"  {detail}"))
    if not ok:
        FAIL.append(name)


def w(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(data if isinstance(data, str) else json.dumps(data))


def iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(ts))


def logts(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S,000", time.gmtime(ts))


CONFIG = """# Hermes config (fake)
model:
  default: x   # a comment
plugins:
  enabled:
    - aibridge-controls
    - homeassistant
  disabled: []
skills:
  disabled:
    - retired-one
mcp_servers:
  srv-dead:
    command: ssh
    args:
      - -o
      - ConnectTimeout=3
      - deadhost
    enabled: true
    lazy: true
  srv-used:
    command: ssh
    args: [usedhost]
    enabled: true
  srv-off:
    command: ssh
    enabled: false
tools:
  tool_search:
    defer:
      - computer_use
      - todo_list
fallback_providers: []
"""

PROMPT = ("You are a bot.\n## Capabilities index (generated)\n### Look up\n- foo -> `gateway foo`\n## This bot now\nstuff\n## Skills\n"
          "<available_skills>\n  creative:\n    - sk-used: Used skill description here.\n    - sk-unused: An unused pack skill with a long "
          "description that costs tokens.\n    - sk-new: New pack skill.\n  - loose-unused: Agent-made skill nobody loads anymore.\n"
          "  - loose-used: Agent-made skill that is used.\n  - base-a: Base skill.\n</available_skills>\nend")


def make_state(path, user_ts, extra_tools=()):
    con = sqlite3.connect(path)
    con.executescript("""
      CREATE TABLE sessions(id TEXT PRIMARY KEY, source TEXT, started_at REAL, system_prompt TEXT, system_prompt_hash TEXT);
      CREATE TABLE system_prompts(hash TEXT PRIMARY KEY, prompt TEXT);
      CREATE TABLE messages(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, content TEXT, tool_calls TEXT,
                            tool_name TEXT, timestamp REAL);""")
    con.execute("INSERT INTO system_prompts VALUES('h1', ?)", (PROMPT,))
    con.execute("INSERT INTO sessions VALUES('s1', 'telegram', ?, NULL, 'h1')", (RECENT,))
    con.execute("INSERT INTO sessions VALUES('s0', 'telegram', ?, NULL, NULL)", (OLD,))
    for ts in user_ts:
        con.execute("INSERT INTO messages(session_id, role, content, timestamp) VALUES('s1','user',?,?)", (f"{SECRET} hello", ts))

    def call(name, args, ts=RECENT):
        tc = json.dumps([{"id": "c", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}])
        con.execute("INSERT INTO messages(session_id, role, content, tool_calls, timestamp) VALUES('s1','assistant',?,?,?)",
                    (SECRET, tc, ts))
        con.execute("INSERT INTO messages(session_id, role, content, tool_name, timestamp) VALUES('s1','tool',?,?,?)",
                    (f"{SECRET} result", name, ts))
    call("skill_view", {"name": "sk-used"})
    call("skill_view", {"name": "loose-used"})
    call("skill_view", {"name": "sk-unused"}, ts=OLD)                   # outside the window: does not count
    call("terminal", {"command": f"cd /workdir && gateway foo --x '{SECRET}'"})
    call("terminal", {"command": f"echo {SECRET} gatewayfoo"})           # not the command
    call("mcp__srv_used__do", {"q": SECRET})
    for t in extra_tools:
        call(t, {})
    con.commit()
    con.close()


def make_root(root):
    w(f"{root}/ops/wake/stacks.json", {"stacks": [
        {"name": "main", "brain": "aibridge-hermes-agent", "front": "aibridge-web", "web": ["aibridge-open-webui", "aibridge-voice-proxy"],
         "always": True, "warm": True, "est_brain_mb": 700},
        {"name": "two", "brain": "stack-two-hermes", "front": "stack-two-web", "web": ["stack-two-open-webui"], "ocio": True},
        {"name": "three", "brain": "stack-three-hermes", "web": []},
        {"name": "ghost", "brain": "stack-ghost-hermes"}]})
    w(f"{root}/skill_packs.json", {"base": {"skills": ["base-a"]}, "renamed": {"oldname": "p_used"}, "packs": {
        "p_used": {"skills": ["sk-used"]}, "p_unused": {"skills": ["sk-unused"]}, "p_new": {"skills": ["sk-new"]},
        "p_gated": {"skills": ["sk-gated"], "gateway_config": "lugares"}}})
    w(f"{root}/capabilities_index.md", "## Capabilities index\n- foo things -> `gateway foo ARG; foo-tool` | sk-used\n- other -> `gateway bar`\n")

    # main: legacy packs (no choice file), MCP, plugins, crons, always-on with few turns
    p, wd = f"{root}/hermes-config", f"{root}/user1-workdir"
    w(f"{p}/config.yaml", CONFIG)
    make_state(f"{p}/state.db", [RECENT, RECENT + 60])
    w(f"{p}/.mcp-auto-disabled", "")
    w(f"{p}/logs/agent.log", "\n".join([
        f"{logts(OLD)} WARNING tools.mcp_tool: Failed to connect to MCP server 'srv-used' (command=ssh): Connection closed",
        f"{logts(RECENT)} INFO tools.mcp_tool: MCP server 'srv-dead' (stdio): registered 20 tool(s): a, b",
        f"{logts(RECENT)} WARNING tools.mcp_tool: Failed to connect to MCP server 'srv-dead' (command=ssh): Connection closed",
        f"{logts(RECENT)} WARNING tools.mcp_tool: MCP server 'srv-dead' failed initial connection after 3 attempts, parking until x",
        f"{logts(RECENT)} INFO cron.scheduler: Job 'wakey': agent returned [SILENT] — skipping delivery",
        f"{logts(RECENT)} INFO cron.scheduler: Job 'digest': delivered to telegram:1 via live adapter",
        f"{logts(RECENT)} WARNING [x] hermes_cli.tools_config: platform 'homeassistant' has no valid toolsets configured",
        f"binary \x00 junk {SECRET}"]) + "\n")
    w(f"{p}/cron/jobs.json", {"jobs": [
        {"id": "a1", "name": "jobwatch", "enabled": True, "state": "scheduled", "schedule_display": "every 5m", "last_run_at": iso(RECENT)},
        {"id": "a2", "name": "subs-nuevos", "script": "subs_new.py", "enabled": True, "state": "scheduled", "schedule_display": "every 180m",
         "last_run_at": iso(RECENT), "prompt": SECRET},
        {"id": "a3", "name": "broken", "enabled": True, "state": "scheduled", "failure_streak": 4, "last_run_at": iso(RECENT)},
        {"id": "a4", "name": "wakey", "enabled": True, "state": "scheduled", "schedule_display": "30 4 * * *", "last_run_at": iso(RECENT)},
        {"id": "a5", "name": "digest", "enabled": True, "state": "scheduled", "last_run_at": iso(RECENT)},
        {"id": "a6", "name": "stale", "enabled": True, "state": "scheduled", "last_run_at": iso(OLD)},
        {"id": "a7", "name": "napping", "enabled": False, "state": "paused", "paused_at": iso(RECENT)}]})
    w(f"{root}/gateways-main/gateways.json", {"cloud_order": ["M good", "M broken", "M never"],
                                               "escritorios": [{"name": "deskA", "url": "http://x", "token": SECRET}]})
    w(f"{wd}/.model-eval.jsonl", "\n".join(json.dumps(e) for e in [
        {"ts": RECENT, "model": "M good", "result": "ok"}, {"ts": RECENT, "model": "M broken", "result": "HTTP 500"},
        {"ts": RECENT, "model": "M broken", "result": "HTTP 429"}, {"ts": OLD, "model": "M never", "result": "ok"},
        {"ts": RECENT, "model": "M never", "feedback": 1}]) + "\n")
    w(f"{wd}/jobs/old.json", "{}")
    os.utime(f"{wd}/jobs/old.json", (OLD, OLD))
    w(f"{wd}/jobs/new.json", "{}")

    # two: packs chosen long ago -> p_unused is AUTO; ocio flag never used
    p2, wd2 = f"{root}/stacks/two/persist", f"{root}/stacks/two/workdir"
    w(f"{p2}/config.yaml", "plugins:\n  enabled: [aibridge-jobs]\n")
    make_state(f"{p2}/state.db", [RECENT] * 3)
    w(f"{wd2}/.paquetes.json", {"packs": ["oldname", "p_unused"], "ts": OLD})
    # three: packs chosen inside the window -> too new to judge
    p3, wd3 = f"{root}/stacks/three/persist", f"{root}/stacks/three/workdir"
    w(f"{p3}/config.yaml", "plugins: {}\n")
    make_state(f"{p3}/state.db", [])
    w(f"{wd3}/.paquetes.json", {"packs": ["p_unused", "p_new", "p_gated"], "ts": RECENT})
    w(f"{root}/stacks/three/gateways/gateways.json", {"cloud_order": ["M a", "M b"]})
    w(f"{wd3}/.model-eval.jsonl", json.dumps({"ts": RECENT, "model": "M v", "mode": "vision", "result": "ok"}) + "\n")

    tel = f"{root}/telemetry.db"
    con = sqlite3.connect(tel)
    con.executescript("""CREATE TABLE wakes(stack, ts real, reason, seconds real, outcome);
      CREATE TABLE turns(stack, ts real, session, source, model, seconds real, tools int, tool_errors int, failed int, empty int, image, kind, calls int);
      CREATE TABLE gw(stack, ts real, gateway, host, ok int, fallback int, seconds real);
      CREATE TABLE res(ts real, stack, role, cid, secs real, cpu_usec int, cpu_s real, mem_mb real, peak_mb real, pids int, subagents int);""")
    for i in range(4):
        con.execute("INSERT INTO wakes VALUES('main', ?, 'cron', 20, 'ok')", (RECENT + i,))
    con.execute("INSERT INTO wakes VALUES('main', ?, 'cron', 20, 'ok')", (OLD,))
    con.execute("INSERT INTO wakes VALUES('two', ?, 'telegram', 30, 'ok')", (RECENT,))
    for i in range(5):
        con.execute("INSERT INTO turns(stack, ts, session, kind) VALUES('main', ?, 's', 'person')", (RECENT + i,))
    con.execute("INSERT INTO res(ts, stack, role, mem_mb, peak_mb) VALUES(?, 'main', 'brain', 1500, 3000)", (RECENT,))
    con.commit()
    con.close()
    sl = f"{root}/sleep.jsonl"
    w(sl, "\n".join(json.dumps(d) for d in [
        {"t": OLD, "motivos": ["cron:main:wakey"], "accion": "duerme: alarma 04:29 por cron:main:wakey"},
        {"t": RECENT, "motivos": ["cron:main:wakey"]}, {"t": RECENT + 60, "motivos": ["cron:main:wakey", "cerebro:aibridge-open-webui"]},
        {"t": RECENT + 120, "motivos": [], "accion": "duerme: alarma 04:29 por cron:main:wakey,main:subs-nuevos"},
        {"t": RECENT + 180, "motivos": [], "accion": "duerme: alarma 06:00 por timer:backup-stacks"}, "not json"]) + "\n")
    return tel, sl


def snapshot(root):
    out = {}
    for d, _, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            out[p] = (hashlib.sha256(open(p, "rb").read()).hexdigest(), os.path.getmtime(p))
    return out


def run(root, *args):
    env = {"PATH": os.environ["PATH"], "AUTOTUNE_ROOT": root}
    r = subprocess.run([sys.executable, "-I", SCRIPT, *args], capture_output=True, text=True, cwd=root, env=env)
    return r.returncode, r.stdout, r.stderr


with tempfile.TemporaryDirectory() as root:
    tel, sl = make_root(root)
    before = snapshot(root)
    rc, out, err = run(root, "--days", "30", "--telemetry", tel, "--sleep-log", sl, "--json")
    check("--json run exits 0", rc == 0, err[-800:])
    rep = json.loads(out) if rc == 0 else {"stacks": {}, "host": {}}
    rc2, text, err2 = run(root, "--days", "30", "--telemetry", tel, "--sleep-log", sl)
    check("text run exits 0", rc2 == 0, err2[-800:])
    check("nothing under the stacks was written or touched (read-only)", snapshot(root) == before)
    check("no message text, cron prompt or token in the output", SECRET not in out and SECRET not in text)

    def item(stack, name):
        for r in rep["stacks"].get(stack, {}).get("items", []):
            if r["item"] == name:
                return r
        return None

    def rec(stack, name):
        r = item(stack, name)
        return r and r["rec"]

    m = rep["stacks"].get("main", {})
    s = m.get("summary", {})
    check("person turns come from telemetry when it has them", s.get("person_turns") == 5, s)
    check("skills index measured from the newest system prompt", s.get("skills_offered") == 6 and s.get("skills_index_tokens", 0) > 20, s)
    check("capabilities index measured", s.get("caps_index_tokens", 0) > 5, s)
    check("MCP: never called + failed connects in the window -> AUTO (park)", rec("main", "mcp srv-dead") == "AUTO", item("main", "mcp srv-dead"))
    d = item("main", "mcp srv-dead") or {}
    check("MCP: failures counted only inside the window, tool count read", d.get("failures") == 1 and d.get("parked") == 1 and "20 tool" in d.get("cost", ""), d)
    check("MCP: a called server is KEEP (old failure ignored)", rec("main", "mcp srv-used") == "KEEP" and item("main", "mcp srv-used")["failures"] == 0)
    check("MCP: a disabled server is INFO", rec("main", "mcp srv-off") == "INFO")
    check("legacy packs (no choice file) unused -> ADVISE, never AUTO", rec("main", "p_unused") == "ADVISE" and rec("main", "p_new") == "ADVISE")
    check("a pack used via skill_view or its gateway command -> KEEP", rec("main", "p_used") == "KEEP" and item("main", "p_used")["uses"] == 2,
          item("main", "p_used"))
    check("a gateway_config pack is absent where the stack lacks that block", item("main", "p_gated") is None)
    loose = item("main", "1 skills outside packs") or {}
    check("unused skills outside packs -> ADVISE with names", loose.get("rec") == "ADVISE" and loose.get("names") == ["loose-unused"], loose)
    check("a used skill outside packs is KEEP", rec("main", "loose-used") == "KEEP")
    check("plugin: our own plugins are not listed; an unused misconfigured one is ADVISE",
          item("main", "plugin aibridge-controls") is None and rec("main", "plugin homeassistant") == "ADVISE"
          and "misconfigured" in item("main", "plugin homeassistant")["why"])
    check("cron: jobwatch is KEEP", rec("main", "cron jobwatch") == "KEEP")
    check("cron: duplicates a worker -> AUTO", rec("main", "cron subs-nuevos") == "AUTO" and "worker" in item("main", "cron subs-nuevos")["why"])
    check("cron: failing streak -> AUTO", rec("main", "cron broken") == "AUTO")
    wk = item("main", "cron wakey") or {}
    check("cron: wakes the host, delivered nothing -> AUTO with window-only counts", wk.get("rec") == "AUTO" and wk.get("alarms") == 1
          and wk.get("awake_min") == 2, wk)
    check("cron: delivered output -> KEEP", rec("main", "cron digest") == "KEEP")
    check("cron: no run inside the window -> ADVISE", rec("main", "cron stale") == "ADVISE")
    check("cron: paused -> INFO", rec("main", "cron napping") == "INFO")
    check("always-on with few turns/day -> ADVISE, warm too", rec("main", "always-on") == "ADVISE" and rec("main", "warm") == "ADVISE")
    check("always-on cost names the host minutes its containers held", "1 min" in (item("main", "always-on") or {}).get("cost", ""),
          item("main", "always-on"))
    check("desktop assigned and never opened -> ADVISE", rec("main", "desktop/place deskA") == "ADVISE")
    nv = item("main", "1 models never reached") or {}
    check("models: every try failed -> ADVISE; never reached -> one INFO row; answered -> no row",
          rec("main", "model M broken") == "ADVISE" and nv.get("rec") == "INFO" and nv.get("names") == ["M never"]
          and item("main", "model M good") is None, nv)
    check("models: no chat call in the eval log -> one INFO row, no per-model verdicts",
          rec("three", "cloud_order") == "INFO" and not any(r["item"].startswith("model ") for r in rep["stacks"]["three"]["items"]))
    check("host: skills in no pack offered on most stacks and never loaded anywhere are named once",
          rep["host"].get("skills_outside_packs") == {"stacks_seen": 3, "unused_everywhere": {"loose-unused": 3}},
          rep["host"].get("skills_outside_packs"))
    check("old watched job files -> ADVISE with count 1", (item("main", "watched jobs") or {}).get("uses") == 1)
    tools = item("main", "tool calls") or {}
    check("deferred tools never called are listed", "computer_use" in tools.get("why", "") and "todo_list" in tools.get("why", ""), tools)

    check("chosen long ago, unused -> AUTO; renamed pack name maps to the new one",
          rec("two", "p_unused") == "AUTO" and rec("two", "p_used") == "KEEP")
    check("packs that are off are not listed", item("two", "p_new") is None)
    check("person turns fall back to state.db when telemetry has none", rep["stacks"]["two"]["summary"]["person_turns"] == 3)
    check("ocio flag with no idle-time work -> ADVISE", rec("two", "ocio (idle-time work)") == "ADVISE")
    check("packs chosen inside the window -> KEEP (too new)", rec("three", "p_unused") == "KEEP" and rec("three", "p_new") == "KEEP")
    check("a stack with no readable files says so instead of failing", rec("ghost", "stack files") == "INFO")

    h = rep.get("host", {})
    check("host: stack wakes by cron from telemetry, window only", h.get("stack_wakes_by_cron") == {"main": 4}, h)
    check("host: alarms per cron and timer from the sleep log",
          h.get("alarms_by", {}).get("main:wakey") == 1 and h["alarms_by"].get("main:subs-nuevos") == 1
          and h["alarms_by"].get("timer:backup-stacks") == 1 and h.get("host_sleeps") == 2, h)
    check("text report has a block per stack and the host", all(f"=== {n}" in text for n in ("main", "two", "three", "host")))
    rc3, out3, _ = run(root, "--stack", "two", "--json", "--telemetry", tel)
    check("--stack limits the report", rc3 == 0 and list(json.loads(out3)["stacks"]) == ["two"])

    spec = importlib.util.spec_from_file_location("at", SCRIPT)
    at = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(at)
    my = at.mini_yaml(CONFIG)
    check("mini_yaml (no PyYAML) reads the keys the report needs",
          my["plugins"]["enabled"] == ["aibridge-controls", "homeassistant"] and my["mcp_servers"]["srv-dead"]["enabled"] is True
          and my["mcp_servers"]["srv-dead"]["lazy"] is True and my["mcp_servers"]["srv-off"]["enabled"] is False
          and my["mcp_servers"]["srv-used"]["args"] == ["usedhost"] and my["tools"]["tool_search"]["defer"] == ["computer_use", "todo_list"]
          and my["fallback_providers"] == [] and my["model"]["default"] == "x", my)
    check("command map: gateway sub-commands and bare tools map to their skill, unmapped ones are left out",
          at.load_command_map(root) == {"gateway foo": "sk-used", "foo-tool": "sk-used"}, at.load_command_map(root))
    _real_read = at.read_text
    at.read_text = lambda p: "- game PC -> `gateway place run NAME; gateway desktop open` | lugar\n"
    try:
        cm = at.load_command_map(root)
    finally:
        at.read_text = _real_read
    check("command map: an English gateway verb also maps its older Spanish name (a bot's history has both)",
          cm.get("gateway place") == cm.get("gateway lugar") == "lugar" and cm.get("gateway escritorio") == "lugar", cm)
    lean = at.skills_index("<available_skills>\n  - base-a: Base skill.\n  media [names only]: x-one, y-two\n  [names only]: maps, job-search\n</available_skills>")
    check("skills index: names-only lines count each name (patches/skills_index_lean.py, focus mode)",
          lean == {"base-a": 24, "x-one": 7, "y-two": 7, "maps": 6, "job-search": 12}, lean)

print("\nFAILED: " + ", ".join(FAIL) if FAIL else "\nall ok")
sys.exit(1 if FAIL else 0)
