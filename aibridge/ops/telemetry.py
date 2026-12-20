#!/usr/bin/env python3
"""How bridgeai is actually used, without personal data: what to improve next, and problems nobody reports.

  telemetry.py collect         every 5 min (telemetry.timer): new turns, API errors, wakes, host; instant alerts
  telemetry.py report daily    daily summary to the ops bot (telemetry-report.timer)
  telemetry.py report weekly   "what to improve" ranking (the daily run sends it on Mondays)
  telemetry.py report daily --print   print instead of sending
  telemetry.py report subagents [--days N] [--print]   delegate_task subagents per stack: how many, duration, failed share, children's
                               calls and tokens, CPU-seconds over their intervals (an upper bound)
  telemetry.py report tools [--days N] [--print]   tools per stack ranked by total seconds, then calls (terminal split by program)

What is collected (~/.local/state/telemetry.db, on this host only):
  turns   stack, time, channel (telegram/web/cron), seconds to the final answer, tool calls, tool errors, failed
          (Hermes marked it failed_turn, or no answer at all), empty answer, model, a short hash of the session id
  errors  stack, time, provider, model, HTTP code of failed model API calls (agent.log)
  unsent  stack, time and size of a Telegram reply that was ready and never handed to Telegram (gateway.log; alerts tele:<stack>:unsent)
  wakes   stack, time, reason, seconds, outcome, first boot on a new image (waker journal)
  host    available RAM, swap used, disk use
  gw      every gateway call (gateway.py): which gateway, host, seconds, GPU/CPU seconds, MB in/out, fallback, error, the job's recipe and
          predicted seconds, cold start, GPU power limit; on the router's home-model lines its prompt tokens and speeds
  stage_samples  every timed sample of a stage in ops/stage_expect.json once, with the background that took it out (slow_stages: a
          slow median or one far-off run alerts the ops bot as slow:<stage>:<group>; the weekly report compares the medians with E)
  gwhost  each gateway host (ops/gateways.json) up or down, every run
  delegations  one row per delegate_task delegation (bots hand long tasks to background subagents in their container):
          hashed delegation id and parent session (the same hash as turns.session), started, ended (when it left "running", or
          disappeared: status gone), task count, final status per task as counts (ok/failed/interrupted/timeout/running/other),
          duration, the children's model API calls, tool calls and tokens (from Hermes's result ledger, else the children's own
          session counters), model, provider, build. Captured on every collect while Hermes's manifests and ledger rows exist (Hermes
          prunes them), then reconciled.
  res     every collect, one row per running stack container (brain, webui, voice, web, telegram-bot-api): CPU seconds since its
          previous row and memory now/peak from the host's cgroup v2 files (no docker exec), pids, and on the brain row the
          subagents running now. Attributes CPU/RAM per stack per 5 min and over a subagent's interval.
  diag    every collect, per stack and session kind: the INCREASE of Hermes's per-session counters (model calls, tool calls, fresh
          input, output, cache read/write and reasoning tokens, estimated cost; sess_seen keeps the last seen values per session) and the
          compactions; the largest average prompt of one session's calls in the window
  web ratings  every collect, the web chat's 👍/👎 of stacks whose web ran: written as model verdicts by ops/web_ratings.py
          (ops/web-ratings/<stack>.jsonl, counts and hashes), not into this database
  tooluse every collect: calls, seconds and errors per tool name (terminal: the program, the script basename or the gateway
          subcommand, never an argument), counted on the messages after the last message id seen
Turns carry a kind: person, subagent (a delegate_task child's own session, source 'subagent') or cron. Reports and alerts about
people leave the subagent turns out.
What is NOT: message text, tool output, titles, chat or user ids, names. The text never leaves SQLite: the queries
below compute booleans (empty answer, tool error) inside the database and only those come out.

Stack data is read from inside the container (`docker exec`, live db with its WAL) when it runs, else from its
persisted copy through a throwaway read-only container (the files are root 0600). Turns, delegations and the running subagents
come from the same exec. A goal, a transcript or a tool output is never read out: the in-container script prints hashes, counts,
timestamps and fixed words only.

Zabbix (optional, off unless STACKS_ZBX_HOST and STACKS_ZBX_SERVER (or ZBX_SERVER) are set in ops/ops.env or the environment):
each collect pushes per stack awake (0/1), running subagents, CPU % of one core over the last interval and memory MB, plus the
people's diagnostics of the last hour (context per call, cache %, compactions, tokens, calls/tools per turn, waits, turns, cost), to the
trapper host made by `ops/zabbix/provision.py stacks-host` (template ops/zabbix/template_bridgeai_stacks.yaml).
"""
import argparse, datetime as dt, io, json, math, os, re, sqlite3, statistics, subprocess, sys, tarfile, time, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "lib"))
import notify  # noqa: E402

DB = os.path.expanduser("~/.local/state/telemetry.db")
STACKS = os.path.join(HERE, "wake", "stacks.json")
BACKUPS = os.path.expanduser("~/backups")
FIRST_LOOKBACK_S = 7 * 86400
SLOW_PLAIN_TURN_S = 60      # an answer with no tool calls should never take this long
UNANSWERED_S = 15 * 60      # a message with no answer after this long counts as a failed turn
DISK_ALERT_PCT = 85
DISK_RESOLVE_PCT = 80       # hysteresis: the disk alert resolves below this, not at 84 %
RESOLVE_CLEAN = 3           # clean samples (turns / ticks) in a row before a tele:* alert resolves
BLIND_TICKS = 3             # failed reads of a stack's data in a row before "telemetry is blind" alerts
LOOKBACK_S = 3600           # turns are stored when they close (or after 900 s): re-read this far behind the newest one
BACKUP_MAX_AGE_H = 26

# Runs INSIDE the container (python3 -I -, argv: since, state.db path, quiet seconds, delegation live root). Prints one JSON line per
# closed turn whose user message is newer than `since` (with its kind: person, subagent or cron), one {"rec": "deleg"} line per
# delegate_task delegation it can see (live manifests and Hermes's async_delegations ledger) and one {"rec": "live"} line with the
# subagents running right now. Only hashes, counts, timestamps, fixed status words and model/provider names leave: never a goal,
# a transcript line, a summary or a tool output (the transcripts are not even opened, only their mtime is read).
TURNS_SCRIPT = r'''
import glob, hashlib, json, os, re, sqlite3, sys, time
since, path = float(sys.argv[1]), sys.argv[2]
quiet = float(sys.argv[3]) if len(sys.argv) > 3 else 900
live_root = sys.argv[4] if len(sys.argv) > 4 else "/root/.hermes/cache/delegation/live"
uri = "file:%s?mode=ro" % path + ("&immutable=1" if path.startswith("/p/") else "")
db = sqlite3.connect(uri, uri=True, timeout=10)
def h8(x):
    return hashlib.sha1(x.encode()).hexdigest()[:8] if x else None
try:   # a delegate_task child: source 'subagent', or a compression continuation that kept its _delegate_from marker
    sess = db.execute("select id, source, billing_provider, model, case when source='subagent' or "
                      "instr(coalesce(model_config,''),'_delegate_from')>0 then 1 else 0 end from sessions").fetchall()
except sqlite3.OperationalError:
    sess = [r + (int(r[1] == "subagent"),) for r in db.execute("select id, source, billing_provider, model from sessions")]
meta = {sid: (src or "", (prov or "") + "/" + (model or ""), "subagent" if sub else "cron" if src == "cron" else "person")
        for sid, src, prov, model, sub in sess}
rows = db.execute("""
  select session_id, role, timestamp, finish_reason, display_kind,
         case when role='assistant' and tool_calls is null and (content is null or length(trim(content))=0) then 1 else 0 end,
         case when role='tool' and (content like '{"error"%' or content like 'Error%' or content like '%"success": false%')
              then 1 else 0 end,
         case when role='user' and (display_kind in ('steer','internal_notification') or content like '[CONTEXT COMPACTION%'
              or content like '[OUT-OF-BAND USER MESSAGE%' or content like '[STILL IN PROGRESS%'
              or instr(substr(content, 1, 60), '] [OUT-OF-BAND USER MESSAGE') > 1) then 1 else 0 end,
         case when content like '[CONTEXT COMPACTION%' then 1 else 0 end,
         case when role='assistant' and tool_calls is null and length(trim(coalesce(content,'')))>0 then 1 else 0 end
  from messages
  where session_id in (select distinct session_id from messages where role='user' and timestamp > ?)
  order by session_id, timestamp, id""", (since,)).fetchall()
now = time.time()
def is_final(m):
    # The answer: finish_reason "stop", or (web chat turns, which Hermes stores without a finish_reason) text with no tool call.
    return m[1] == "assistant" and (m[3] == "stop" or (m[3] is None and m[9]))
def emit(sid, turn, closed):
    u = turn[0]
    if u[2] <= since or not (closed or now - u[2] > 900):
        return
    final = [m for m in turn[1:] if is_final(m)]
    failed = any(m[4] == "failed_turn" for m in turn) or not final
    src, model, kind = meta.get(sid, ("", "/", "person"))
    print(json.dumps({"ts": u[2], "session": h8(sid), "source": src, "kind": kind,
                      "model": model, "seconds": round(final[-1][2] - u[2], 1) if final else None,
                      "tools": sum(1 for m in turn if m[1] == "tool"), "tool_errors": sum(m[6] for m in turn),
                      "calls": sum(1 for m in turn if m[1] == "assistant"),
                      "failed": int(failed), "empty": int(bool(final) and final[-1][5] == 1)}))
# A compaction re-inserts the person's active request next to its summary (same second): that copy is not a new message.
comp = {}
for r in rows:
    if r[8]: comp.setdefault(r[0], []).append(r[2])
def continues(r):
    return r[7] or any(abs(r[2] - t) <= 2 for t in comp.get(r[0], ()))
cur, turn = None, []
for r in rows:
    if r[0] != cur:
        if turn: emit(cur, turn, any(is_final(m) for m in turn[1:]))
        cur, turn = r[0], []
    if r[1] == "user" and turn and continues(r) and not any(is_final(m) for m in turn[1:]):
        # Not a new turn: a context compaction summary, a message the person sent mid-turn (steer) or a background
        # notification continues the running turn (each was counted as a failed turn: 9 of 12 on one stack in a day).
        turn.append(r)
        continue
    if r[1] == "user":
        # A burst (several messages before any answer) is ONE turn: Hermes answers them together. Measured
        # on one stack, 35 of 58 "unanswered" Telegram messages were followed within 30 s by another one.
        if turn and turn[0][1] == "user" and len(turn) == 1 and r[2] - turn[0][2] < 900:
            continue
        if turn and turn[0][1] == "user": emit(cur, turn, True)
        turn = [r]
    elif turn:
        turn.append(r)
if turn: emit(cur, turn, any(is_final(m) for m in turn[1:]))
# ---- delegate_task subagents: counts only
WORD, NAME, LIVE_ID = re.compile(r"[a-z_]{1,24}"), re.compile(r"[\w.:/@+-]{1,80}"), re.compile(r"/live/([^/]+)/task-\d+\.log$")
def word(s):
    s = str(s or "").lower()
    return s if WORD.fullmatch(s) else "other"
def name(s):
    return s if isinstance(s, str) and NAME.fullmatch(s) else None
def num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) else 0
def local_ts(s):   # the manifest's times are the container's local time, second resolution
    try:
        return time.mktime(time.strptime(str(s), "%Y-%m-%d %H:%M:%S"))
    except (ValueError, OverflowError):
        return None
def js(x):
    try:
        v = json.loads(x) if x else {}
    except ValueError:
        v = {}
    return v if isinstance(v, dict) else {}
D, live = {}, 0
def rec(key):
    return D.setdefault(key, {"parent": None, "started": None, "ended": None, "aend": None, "tasks": 0, "mst": {}, "rst": {}, "api": 0,
                              "tools": 0, "tin": 0, "tout": 0, "model": None, "provider": None, "live": 0, "units": 0, "done": 0,
                              "utasks": 0})
for m in glob.glob(os.path.join(live_root, "*", "manifest.json")):
    try:
        d = json.load(open(m, encoding="utf-8-sig"))
    except (OSError, ValueError):
        continue
    if not isinstance(d, dict):
        continue
    r = rec(os.path.basename(os.path.dirname(m)))
    r["started"], r["ended"] = local_ts(d.get("started")), local_ts(d.get("completed")) if d.get("completed") else None
    tasks = [t for t in d.get("tasks") or [] if isinstance(t, dict)]
    r["tasks"] = max(int(num(d.get("task_count"))), len(tasks))
    r["model"], r["provider"] = name(d.get("model")), name(d.get("provider"))
    for t in tasks:
        s = word(t.get("status"))
        r["mst"][s] = r["mst"].get(s, 0) + 1
        r["model"] = r["model"] or name(t.get("model"))
        if s == "running":   # the waker's rule: running AND its live transcript moved in the last `quiet` seconds
            try:
                if now - os.path.getmtime(str(t.get("log") or "")) < quiet:
                    r["live"] += 1
            except OSError:
                pass
    live += r["live"]
try:
    arows = db.execute("select delegation_id, parent_session_id, dispatched_at, completed_at, state, result_json, task_json "
                       "from async_delegations where dispatched_at > ? or state='running'", (now - 8 * 86400,)).fetchall()
except sqlite3.Error:
    arows = []
for did, parent, disp, comp, state, rj, tj in arows:
    res, task = js(rj), js(tj)
    paths = [p for p in list(res.get("live_transcripts") or []) + list(task.get("task_transcripts") or []) if isinstance(p, str)]
    # one unit of a batch keeps the live directory's id; the others are grouped under it through their transcript paths
    r = rec(next((x.group(1) for x in map(LIVE_ID.search, paths) if x), did))
    r["units"] += 1
    r["parent"] = r["parent"] or parent
    if isinstance(disp, (int, float)):
        r["started"] = disp if r["started"] is None else min(r["started"], disp)
    if state != "running" and isinstance(comp, (int, float)):
        r["done"] += 1
        r["aend"] = max(r["aend"] or 0, comp)
    goals = task.get("goals")
    r["utasks"] += len(goals) if isinstance(goals, list) and goals else 1   # a batch's units split its tasks between them
    r["model"] = r["model"] or name(task.get("model"))
    for x in res.get("results") or []:
        if not isinstance(x, dict):
            continue
        s = word(x.get("status"))
        r["rst"][s] = r["rst"].get(s, 0) + 1
        r["api"] += int(num(x.get("api_calls")))
        r["tools"] += len(x["tool_trace"]) if isinstance(x.get("tool_trace"), list) else 0
        tok = x.get("tokens") if isinstance(x.get("tokens"), dict) else {}
        r["tin"] += int(num(tok.get("input")))
        r["tout"] += int(num(tok.get("output")))
        r["model"] = r["model"] or name(x.get("model"))
for key, r in D.items():
    r["tasks"] = max(r["tasks"], r["utasks"])
    if r["units"] and r["done"] == r["units"]:
        r["ended"] = max(r["ended"] or 0, r["aend"] or 0) or None
    elif r["units"]:
        r["ended"] = None   # the ledger says a unit still runs
    if r["started"] and not r["parent"]:
        # a manifest alone names no parent: its children are subagent sessions created at dispatch, all with one parent
        try:
            ps = {p for p, in db.execute("select parent_session_id from sessions where source='subagent' and started_at between ? and ?",
                                          (r["started"] - 5, r["started"] + 30))}
            if len(ps) == 1:
                r["parent"] = ps.pop()
        except sqlite3.Error:
            pass
    if r["started"] and r["parent"] and not r["rst"]:
        # no result yet (still running, or the ledger row is gone): the children's own counters in state.db
        try:
            k = db.execute("select count(*), sum(api_call_count), sum(tool_call_count), sum(input_tokens), sum(output_tokens) from sessions "
                           "where source='subagent' and parent_session_id=? and started_at between ? and ?",
                           (r["parent"], r["started"] - 5, (r["ended"] or now) + 5)).fetchone()
            if k and k[0]:
                r["api"], r["tools"], r["tin"], r["tout"] = (int(num(v)) for v in k[1:])
        except sqlite3.Error:
            pass
    st = r["rst"] or r["mst"] or {"running" if r["ended"] is None else "other": r["tasks"]}
    print(json.dumps({"rec": "deleg", "id": h8(key), "parent": h8(r["parent"]), "started": r["started"], "ended": r["ended"],
                      "tasks": r["tasks"], "st": st, "api": r["api"], "tools": r["tools"], "tin": r["tin"], "tout": r["tout"],
                      "model": r["model"], "provider": r["provider"], "live": r["live"]}))
# ---- diagnostics (argv[5], the last message id already counted; -1 = first look, only the current id): numbers, tool names and
# program names only. Session counters are printed as they are (cumulative per session: the host keeps the last seen ones and
# stores the increase); compactions and tool calls are counted on the messages after that id, so a re-read never counts twice.
TOOL, PROG = re.compile(r"[\w.:-]{1,60}"), re.compile(r"[A-Za-z0-9._+-]{1,40}")
WRAP = {"sudo", "env", "nohup", "time", "exec", "nice", "command", "builtin", "stdbuf"}
INTERP = re.compile(r"(python[\d.]*|node|bash|sh|zsh|dash|deno|bun|ruby|perl|php)")
def prog(cmd):
    """The program a terminal command runs: first word after any setup step (`cd`, `mkdir`, `export`, `source`, `set` ... &&), env
    assignments and wrappers (sudo, timeout N, nohup...); for an interpreter the
    script's basename (or -c / -m module / -); for `gateway` its subcommand. Never an argument, a path or a value."""
    if not isinstance(cmd, str):
        return "other"
    s = cmd.strip().lstrip("( ")
    while True:
        m = re.match(r"(cd|mkdir|export|source|\.|set|umask)(\s+[^;&|\n]*)?\s*(&&|;|\n)\s*", s)
        if not m:
            break
        s = s[m.end():]
    w = re.split(r"&&|\|\||[|;\n<>()]", s, maxsplit=1)[0].split()
    while w and (re.fullmatch(r"\w+=\S*", w[0]) or w[0] in WRAP or w[0] == "timeout"):
        w = w[2:] if w[0] == "timeout" and len(w) > 1 and re.fullmatch(r"[\d.]+[smhd]?", w[1]) else w[1:]
    if not w:
        return "other"
    first = os.path.basename(w[0].strip("'\""))
    if not PROG.fullmatch(first):
        return "other"
    out = [first]
    if INTERP.fullmatch(first):
        rest = iter(w[1:])
        for a in rest:
            a = a.strip("'\"")
            if a in ("-c", "-lc", "-ic", "-e", "--eval") or a == "-":
                out.append(a); break
            if a == "-m":
                mod = next(rest, "").strip("'\"")
                out += ["-m", mod if PROG.fullmatch(mod) else "other"]; break
            if a.startswith("-"):
                continue
            b = os.path.basename(a)
            out.append(b if PROG.fullmatch(b) else "other"); break
    elif first == "gateway" and len(w) > 1:
        sub = w[1].strip("'\"")
        out.append(sub if re.fullmatch(r"[a-z0-9_-]{1,30}", sub) else "other")
    return " ".join(out)
last_id = int(sys.argv[5]) if len(sys.argv) > 5 else None
if last_id is not None:
    try:
        for r in db.execute("select id, started_at, api_call_count, tool_call_count, input_tokens, output_tokens, cache_read_tokens, "
                            "cache_write_tokens, reasoning_tokens, estimated_cost_usd from sessions where started_at > ? or id in "
                            "(select distinct session_id from messages where timestamp > ?)", (since, since)):
            print(json.dumps({"rec": "sess", "s": h8(r[0]), "kind": meta.get(r[0], ("", "", "person"))[2], "start": r[1],
                              "c": [num(x) for x in r[2:]]}))
    except sqlite3.Error:
        pass
    try:
        top = db.execute("select coalesce(max(id), 0) from messages").fetchone()[0]
        start = top if last_id < 0 else (last_id if last_id <= top else 0)   # above the top: a new state.db, count it from its start
        comp, tools = {}, {}
        for sid, n in db.execute("select session_id, count(*) from messages where id > ? and timestamp > ? and role='user' and "
                                 "content like '[CONTEXT COMPACTION%' group by 1", (start, since)):
            k = meta.get(sid, ("", "", "person"))[2]
            comp[k] = comp.get(k, 0) + n
        trows = db.execute("""select id, session_id, timestamp, tool_name, tool_call_id,
                                     case when content like '{"error"%' or content like 'Error%' or content like '%"success": false%'
                                          then 1 else 0 end
                              from messages where id > ? and timestamp > ? and role='tool' order by id""", (start, since)).fetchall()
        for mid, sid, ts, tname, cid, err in trows:
            calls = db.execute("select id, timestamp, tool_calls from messages where session_id=? and role='assistant' and "
                               "tool_calls is not null and id < ? order by id desc limit 3", (sid, mid)).fetchall()
            a, fn = (calls[0] if calls else None), {}
            for c in calls:
                try:
                    lst = json.loads(c[2]) or []
                except (ValueError, TypeError):
                    lst = []
                hit = [x for x in lst if isinstance(x, dict) and cid and cid in (x.get("id"), x.get("call_id"))]
                if hit:
                    a, fn = c, hit[0].get("function") if isinstance(hit[0].get("function"), dict) else {}
                    break
            secs = 0.0
            if a and isinstance(ts, (int, float)):
                # one model answer can ask for several tools, run one after the other: each one's time starts at the previous result
                pt = db.execute("select max(timestamp) from messages where session_id=? and role='tool' and id > ? and id < ?",
                                (sid, a[0], mid)).fetchone()[0]
                secs = max(0.0, ts - max(a[1] or 0, pt or 0))
            name_ = tname or fn.get("name")
            name_ = name_ if isinstance(name_, str) and TOOL.fullmatch(name_) else "other"
            p = None
            if name_ == "terminal":
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (ValueError, TypeError):
                    args = {}
                p = prog(args.get("command") if isinstance(args, dict) else None)
            key = (meta.get(sid, ("", "", "person"))[2], name_, p)
            t = tools.setdefault(key, [0, 0.0, 0])
            t[0] += 1; t[1] += secs; t[2] += err
        print(json.dumps({"rec": "msgs", "top": top, "comp": comp,
                          "tools": [[k[0], k[1], k[2], v[0], round(v[1], 1), v[2]] for k, v in sorted(tools.items(), key=str)]}))
    except sqlite3.Error:
        pass
print(json.dumps({"rec": "live", "running": live}))
'''

BG_MODEL = "local-only"     # model name Hermes's background tasks send to the router (start_hermes.sh)
FAIL_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d).*API call failed.*?provider=(\S+) .*?model=(\S+)(?: .*?summary=HTTP (\d{3}))?")
WAKE_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) \[(\S+)\] (ready after ([\d.]+)s \((\w+)\)|boot did not finish|"
                     r"wake \((\w+)\) gave up: no memory|evicted by the RAM guard)")


def wake_row(line):
    """(stack, ts, reason, seconds, outcome, first_boot) of one waker journal line, or None. first_boot: the waker's "first on this image"
    suffix (the first boot on a new image runs every config set once), only known on "ready" lines."""
    m = WAKE_RE.match(line)
    if not m:
        return None
    ts, name, what = epoch(m.group(1)), m.group(2), m.group(3)
    if what.startswith("ready"):
        return (name, ts, m.group(5), float(m.group(4)), "ok", int(line.rstrip().endswith(" first on this image")))
    if what.startswith("boot"):
        return (name, ts, "", None, "timeout", None)
    if what.startswith("wake"):
        return (name, ts, m.group(6), None, "no_memory", None)
    return (name, ts, "", None, "evicted", None)


def sh(*args, inp=None, timeout=120):
    return subprocess.run(args, input=inp, capture_output=True, text=True, timeout=timeout)


def db():
    os.makedirs(os.path.dirname(DB), exist_ok=True)
    c = sqlite3.connect(DB)
    c.executescript("""
      create table if not exists turns(stack, ts real, session, source, model, seconds real, tools int, tool_errors int,
                                       failed int, empty int, unique(stack, ts, session));
      create table if not exists errors(stack, ts real, provider, model, code, unique(stack, ts, provider, model, code));
      create table if not exists wakes(stack, ts real, reason, seconds real, outcome, unique(stack, ts, outcome));
      create table if not exists host(ts real, mem_avail_mb int, swap_used_mb int, disk_pct int);
      create table if not exists meta(k primary key, v);
      create table if not exists gw(stack, ts real, gateway, host, ok int, fallback int, seconds real, gpu_seconds real,
                                    cpu_seconds real, mb_in real, mb_out real, error, down, unique(stack, ts, gateway));
      create table if not exists gwhost(ts real, host, up int);
      create table if not exists unsent(stack, ts real, chars int, found real, unique(stack, ts, chars));
      create table if not exists awake(ts real, brains int, webs int);
      create table if not exists delegations(stack, deleg, parent, started real, ended real, last_seen real, status, tasks int,
                                             ok int, failed int, interrupted int, timeout int, running int, other int, duration real,
                                             api_calls int, tool_calls int, tokens_in int, tokens_out int, model, provider, image,
                                             unique(stack, deleg));
      create table if not exists res(ts real, stack, role, cid, secs real, cpu_usec int, cpu_s real, mem_mb real, peak_mb real,
                                     pids int, subagents int);
      create index if not exists res_stack_ts on res(stack, ts);
      create table if not exists sess_seen(stack, session, kind, started real, api int, tools int, tin int, tout int, cr int, cw int,
                                           rs int, cost real, last_seen real, primary key(stack, session));
      create table if not exists diag(ts real, stack, kind, sessions int, api int, tools int, tin int, tout int, cr int, cw int, rs int,
                                      cost real, prompt_max real, compactions int);
      create index if not exists diag_stack_ts on diag(stack, ts);
      create table if not exists tooluse(ts real, stack, kind, tool, prog, calls int, seconds real, errors int);
      create index if not exists tooluse_stack_ts on tooluse(stack, ts);
      create table if not exists stage_samples(stage, grp, ts real, value real, excluded, unique(stage, grp, ts));
      create index if not exists host_ts on host(ts);
      create index if not exists gw_host_ts on gw(host, ts);""")
    ensure_turns_unique(c)
    add_columns(c, "gw", GW_NEW_COLS)
    add_columns(c, "wakes", (("first_boot", "int"),))
    cols = [r[1] for r in c.execute("pragma table_info(turns)")]
    if "image" not in cols:
        c.execute("alter table turns add column image")   # the build each turn ran on (rollout by build), NULL in older rows
        c.commit()
    if "calls" not in cols:
        c.execute("alter table turns add column calls int")   # model answers (assistant messages) in the turn; NULL in older rows
        c.commit()
    if "kind" not in cols:
        # person | subagent | cron (delegate_task children are sessions of their own in state.db, source 'subagent', and
        # their kickoff opened "turns" that counted as the person's). Older rows are classified by their source.
        c.execute("alter table turns add column kind")
        c.execute("update turns set kind = case source when 'subagent' then 'subagent' when 'cron' then 'cron' else 'person' end")
        c.commit()
    return c


# gw columns for the stage checks (slow_stages): NULL in older rows. recipe and predicted_s come from the job's log line;
# cold: 1 when the GPU host or service was started for this job, 0 when the gateway knows it was not; limit_w: the GPU power limit of the
# run; prompt_n, pp_tps, tg_tps, llm: the home model's own timings and host on the router's `local` lines.
GW_NEW_COLS = (("recipe", ""), ("predicted_s", "real"), ("cold", "int"), ("limit_w", "real"), ("prompt_n", "int"), ("pp_tps", "real"),
               ("tg_tps", "real"), ("llm", ""))


def add_columns(c, table, cols):
    have = {r[1] for r in c.execute(f"pragma table_info({table})")}
    for name, typ in cols:
        if name not in have:
            c.execute(f"alter table {table} add column {name} {typ}".rstrip())
    c.commit()


PERSON = "coalesce(kind, 'person') != 'subagent'"   # turns that count as people's (and cron's): never a subagent's own turns


def booted_image(name):
    """The image id the stack last booted (ops/wake/<name>.booted_image, written by ops/recreate_hermes.sh), shortened; None if unknown.
    A turn is tagged with the image of the stack at collection time: collection runs every 5 min while the stack is awake, and an
    update recreates a stack only when it is idle, so a turn and its image agree."""
    try:
        with open(os.path.join(HERE, "wake", f"{name}.booted_image"), encoding="ascii", errors="replace") as f:
            v = f.read(200).strip()
    except OSError:
        return None
    v = v.split(":", 1)[-1]
    return v[:12] if re.fullmatch(r"[0-9a-f]{12,64}", v) else None


def ensure_turns_unique(c):
    """The turns watermark re-reads an hour of turns and relies on unique(stack, ts, session) to ignore the repeats."""
    for _, name, unique, *_ in c.execute("pragma index_list(turns)").fetchall():
        cols = [r[2] for r in c.execute(f"pragma index_info({name})")]
        if unique and cols == ["stack", "ts", "session"]:
            return
    c.execute("delete from turns where rowid not in (select min(rowid) from turns group by stack, ts, session)")
    c.execute("create unique index if not exists turns_uniq on turns(stack, ts, session)")
    c.commit()


def meta_get(c, k, default=None):
    r = c.execute("select v from meta where k=?", (k,)).fetchone()
    return r[0] if r else default


def meta_set(c, k, v):
    c.execute("insert into meta(k, v) values(?, ?) on conflict(k) do update set v=excluded.v", (k, v))


def epoch(s):
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()


def inspect(name, fmt):
    r = sh("docker", "inspect", "-f", fmt, name)
    return r.stdout.strip() if r.returncode == 0 else ""


def ran_since(brain, t):
    """True if the brain is running, or stopped after t (it ran since our last look)."""
    if inspect(brain, "{{.State.Running}}") == "true":
        return True
    fin = inspect(brain, "{{.State.FinishedAt}}")[:19]
    if fin.startswith("0001"):   # recreated and never started since: its data is still the persisted copy
        return True
    try:
        return epoch(fin.replace("T", " ")) > t
    except ValueError:
        return True


SUBAGENT_QUIET_S = 900   # a subagent counts as running while its live transcript moved this recently (waker.SUBAGENT_QUIET_S)
LIVE_ROOT = "/root/.hermes/cache/delegation/live"   # Hermes's delegation manifests, in the container's cache (pruned, lost on recreate)


def parse_stack_read(text):
    """The in-container script's output as {"turns": [...], "delegs": [...], "running": n or None, "sess": [...], "msgs": {...} or None}."""
    out = {"turns": [], "delegs": [], "running": None, "sess": [], "msgs": None}
    for line in text.splitlines():
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if d.get("rec") == "deleg":
            out["delegs"].append(d)
        elif d.get("rec") == "live":
            out["running"] = d.get("running") if isinstance(d.get("running"), int) else None
        elif d.get("rec") == "sess":
            out["sess"].append(d)
        elif d.get("rec") == "msgs":
            out["msgs"] = d
        elif "ts" in d:
            out["turns"].append(d)
    return out


def stack_read(stack, since, last_id=-1):
    """Closed turns newer than `since`, the delegations, the running subagents and the diagnostics (session counters, compactions and
    tool use after message id `last_id`; -1 = first look) in ONE docker exec; None when the data could not be read (the caller counts
    those). A stopped stack is read from its persisted state.db (no live manifests there: running = 0)."""
    brain = stack["brain"]
    if inspect(brain, "{{.State.Running}}") == "true":
        # -w / and -I: /workdir is writable by the person, a json.py or sqlite3.py there must not shadow the stdlib
        r = sh("docker", "exec", "-i", "-w", "/", brain, "python3", "-I", "-", str(since), "/root/.hermes/state.db",
               str(SUBAGENT_QUIET_S), LIVE_ROOT, str(int(last_id)), inp=TURNS_SCRIPT)
    else:
        src = inspect(brain, '{{range .Mounts}}{{if eq .Destination "/hermes-persist"}}{{.Source}}{{end}}{{end}}')
        image = inspect(brain, "{{.Config.Image}}")
        if not (src and image):
            return None
        r = sh("docker", "run", "--rm", "-i", "--network", "none", "-v", f"{src}:/p:ro", "--entrypoint", "python3",
               image, "-I", "-", str(since), "/p/state.db", str(SUBAGENT_QUIET_S), "/nonexistent", str(int(last_id)),
               inp=TURNS_SCRIPT, timeout=180)
    if r.returncode != 0:
        err = r.stderr.strip().splitlines()[-1][:120] if r.stderr.strip() else str(r.returncode)
        if "unable to open database" in err:   # a brand-new stack has no state.db yet: nothing to read, not a failure
            return {"turns": [], "delegs": [], "running": 0, "sess": [], "msgs": None}
        print(f"[{stack['name']}] turns: read failed ({err})")
        return None
    return parse_stack_read(r.stdout)


def stack_turns(stack, since):
    """Closed turns newer than `since`, or None when the data could not be read."""
    d = stack_read(stack, since)
    return None if d is None else d["turns"]


STATUS_COLS = ("ok", "failed", "interrupted", "timeout", "running", "other")
STATUS_OF = {"completed": "ok", "failed": "failed", "error": "failed", "interrupted": "interrupted", "timeout": "timeout",
             "running": "running"}


def _int(x):
    return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0 else 0


def _ts(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0 else None


def _hash8(x):
    return x if isinstance(x, str) and re.fullmatch(r"[0-9a-f]{8}", x) else None


def _model(x):
    return x[:80] if isinstance(x, str) and re.fullmatch(r"[\w.:/@+-]{1,80}", x) else None


def store_delegations(c, name, delegs, now, img):
    """Upsert the delegations the container reported (counts, fixed words, hashes; the container's values are re-checked here), then
    reconcile: one still "running" here that the container no longer shows (Hermes pruned it, or the stack was recreated) ends as
    "gone" at the last time it was seen. Returns the hashes seen."""
    seen = set()
    for d in delegs:
        deleg = _hash8(d.get("id"))
        started = _ts(d.get("started"))
        if not deleg or started is None:
            continue
        seen.add(deleg)
        cnt = dict.fromkeys(STATUS_COLS, 0)
        for word, n in (d.get("st") or {}).items() if isinstance(d.get("st"), dict) else ():
            cnt[STATUS_OF.get(str(word), "other")] += _int(n)
        ended = _ts(d.get("ended"))
        status = "done" if ended else "running"
        c.execute("""insert into delegations(stack, deleg, parent, started, ended, last_seen, status, tasks, ok, failed, interrupted, timeout,
                                              running, other, duration, api_calls, tool_calls, tokens_in, tokens_out, model, provider, image)
                     values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                     on conflict(stack, deleg) do update set
                       parent=coalesce(excluded.parent, parent), started=min(started, excluded.started),
                       ended=excluded.ended,
                       last_seen=excluded.last_seen, status=excluded.status, tasks=max(tasks, excluded.tasks),
                       ok=excluded.ok, failed=excluded.failed, interrupted=excluded.interrupted, timeout=excluded.timeout,
                       running=excluded.running, other=excluded.other, duration=excluded.duration,
                       api_calls=max(api_calls, excluded.api_calls), tool_calls=max(tool_calls, excluded.tool_calls),
                       tokens_in=max(tokens_in, excluded.tokens_in), tokens_out=max(tokens_out, excluded.tokens_out),
                       model=coalesce(excluded.model, model), provider=coalesce(excluded.provider, provider),
                       image=coalesce(image, excluded.image)""",
                  (name, deleg, _hash8(d.get("parent")), started, ended, now, status, _int(d.get("tasks")), *cnt.values(),
                   round((ended or now) - started, 1), _int(d.get("api")), _int(d.get("tools")), _int(d.get("tin")), _int(d.get("tout")),
                   _model(d.get("model")), _model(d.get("provider")), img))
    gone = [r[0] for r in c.execute("select deleg from delegations where stack=? and status='running'", (name,)) if r[0] not in seen]
    for deleg in gone:
        end_gone(c, name, deleg)
    return seen


def end_gone(c, name, deleg=None):
    """A running delegation that vanished, or whose stack stopped (a sleep or an update halts the whole subagent tree): it ends at the
    last time it was seen, its running tasks counted as lost."""
    q = "update delegations set status='gone', ended=last_seen, duration=round(last_seen-started, 1) where stack=? and status='running'"
    c.execute(q + (" and deleg=?" if deleg else ""), (name, deleg) if deleg else (name,))


# ---------------- diagnostics: context, provider cache, tokens, cost, tool use (numbers and tool/program names only) ----------------
SESS_COLS = ("api", "tools", "tin", "tout", "cr", "cw", "rs", "cost")   # the order of the in-container "sess" record's counters
KINDS = ("person", "subagent", "cron")
TOOL_RE, PROG_RE = re.compile(r"[\w.:-]{1,60}"), re.compile(r"[A-Za-z0-9._+ -]{1,80}")
SESS_KEEP_S = 120 * 86400   # a session unseen this long is forgotten (a later reappearance is a baseline, never its whole history)


def _cost(x):
    return round(float(x), 6) if isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0 else 0.0


def store_diag(c, name, data, now):
    """Turn the container's diagnostics into rows. Session counters are cumulative per session (Hermes): the last seen values are kept
    per (stack, session) in sess_seen and only the increase is stored, one `diag` row per kind per collect. A session seen for the first
    time counts from 0 when it started after this stack's diagnostics began (a new conversation, or a compaction's child session); an
    older one, or any session on the very first look, only sets the baseline. Counters that went down (a replaced state.db) set a new
    baseline. Compactions and tool calls come counted on the messages after the last message id (meta diag_last_id:<stack>), so the
    one-hour re-read of the turns never counts them twice. Returns {kind: deltas} (for tests)."""
    start = meta_get(c, f"diag_start:{name}")
    first = start is None
    acc = {}

    def a(kind):
        return acc.setdefault(kind, dict.fromkeys(("sessions",) + SESS_COLS + ("compactions",), 0) | {"cost": 0.0, "pmax": None})
    for d in data.get("sess") or []:
        sid, cnt = _hash8(d.get("s")), d.get("c")
        if not sid or not isinstance(cnt, list) or len(cnt) != len(SESS_COLS):
            continue
        cur = [_int(x) for x in cnt[:-1]] + [_cost(cnt[-1])]
        kind = d.get("kind") if d.get("kind") in KINDS else "person"
        prev = c.execute("select api, tools, tin, tout, cr, cw, rs, cost from sess_seen where stack=? and session=?", (name, sid)).fetchone()
        if prev:
            delta = [x - (y or 0) for x, y in zip(cur, prev)]
            if any(v < 0 for v in delta[:-1]):
                delta = None                       # counters went down: a replaced state.db; this is the new baseline
            else:
                delta[-1] = max(0.0, round(delta[-1], 6))
        else:
            st = _ts(d.get("start"))
            delta = cur if not first and st is not None and st >= float(start) else None
        c.execute("insert into sess_seen values(?,?,?,?,?,?,?,?,?,?,?,?,?) on conflict(stack, session) do update set kind=excluded.kind, "
                  "api=excluded.api, tools=excluded.tools, tin=excluded.tin, tout=excluded.tout, cr=excluded.cr, cw=excluded.cw, "
                  "rs=excluded.rs, cost=excluded.cost, last_seen=excluded.last_seen",
                  (name, sid, kind, _ts(d.get("start")), *cur, now))
        if not delta or not any(delta):
            continue
        r = a(kind)
        r["sessions"] += 1
        for k, v in zip(SESS_COLS, delta):
            r[k] += v
        if delta[0] > 0:   # the average prompt of this session's model calls in the window: fresh input + cache read + cache write
            p = (delta[2] + delta[4] + delta[5]) / delta[0]
            r["pmax"] = p if r["pmax"] is None else max(r["pmax"], p)
    m = data.get("msgs")
    if isinstance(m, dict) and isinstance(m.get("top"), int) and not isinstance(m.get("top"), bool):
        if meta_get(c, f"diag_last_id:{name}") is not None:   # the first look only takes the current id
            for kind, n in (m.get("comp") or {}).items() if isinstance(m.get("comp"), dict) else ():
                if kind in KINDS:
                    a(kind)["compactions"] += _int(n)
            for t in m.get("tools") or []:
                if not (isinstance(t, list) and len(t) == 6):
                    continue
                kind, tool, prog, calls, secs, errs = t
                if kind not in KINDS or not (isinstance(tool, str) and TOOL_RE.fullmatch(tool)) or not _int(calls):
                    continue
                prog = prog if isinstance(prog, str) and PROG_RE.fullmatch(prog) else (None if prog is None else "other")
                c.execute("insert into tooluse values(?,?,?,?,?,?,?,?)", (now, name, kind, tool, prog, _int(calls),
                                                                         round(float(secs), 1) if _ts(secs) else 0.0, _int(errs)))
        meta_set(c, f"diag_last_id:{name}", m["top"])
    for kind, r in acc.items():
        c.execute("insert into diag values(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (now, name, kind, r["sessions"], r["api"], r["tools"], r["tin"], r["tout"], r["cr"], r["cw"], r["rs"], round(r["cost"], 6),
                   round(r["pmax"], 1) if r["pmax"] is not None else None, r["compactions"]))
    if first:
        meta_set(c, f"diag_start:{name}", now)
    c.execute("delete from sess_seen where stack=? and last_seen < ?", (name, now - SESS_KEEP_S))
    c.execute("delete from diag where stack=? and ts < ?", (name, now - 365 * 86400))
    c.execute("delete from tooluse where stack=? and ts < ?", (name, now - 365 * 86400))
    return acc


# The Zabbix items of the diagnostics (template_bridgeai_stacks.yaml: stack.<key>[{#STACK}]), in push order.
DIAG_KEYS = ("ctx_tokens_avg", "ctx_tokens_max", "compactions", "cache_pct", "out_tokens", "reasoning_tokens", "calls_per_turn",
             "tools_per_turn", "tool_errors", "wait_p50", "wait_p90", "turns", "failed", "cost_usd")


def diag_window(c, name, t0, t1, kind="person"):
    """The diagnostics of one stack over (t0, t1], people's turns only by default: {DIAG_KEYS: value or None}. None means "not known in
    this window" (no model call, no turn), never 0. Context = fresh input + cache read + cache write per model call (Hermes keeps the
    input tokens WITHOUT the cached ones); cache % = cache read of that whole prompt."""
    d = c.execute("select sum(api), sum(tin), sum(tout), sum(cr), sum(cw), sum(rs), sum(cost), max(prompt_max), sum(compactions) "
                  "from diag where stack=? and kind=? and ts>? and ts<=?", (name, kind, t0, t1)).fetchone()
    api, tin, tout, cr, cw, rs, cost, pmax, comp = (v or 0 for v in d)
    prompt = tin + cr + cw
    t = c.execute("select seconds, failed, tools, tool_errors, calls from turns where stack=? and kind=? and ts>? and ts<=?",
                  (name, kind, t0, t1)).fetchall()
    secs = [r[0] for r in t if isinstance(r[0], (int, float))]
    calls = [r[4] for r in t if isinstance(r[4], int)]
    return {"ctx_tokens_avg": round(prompt / api) if api else None, "ctx_tokens_max": round(pmax) if pmax else None,
            "compactions": comp, "cache_pct": round(100 * cr / prompt, 1) if prompt else None, "out_tokens": tout, "reasoning_tokens": rs,
            "calls_per_turn": round(sum(calls) / len(calls), 2) if calls else None,
            "tools_per_turn": round(sum(r[2] or 0 for r in t) / len(t), 2) if t else None, "tool_errors": sum(r[3] or 0 for r in t),
            "wait_p50": pct(secs, 50), "wait_p90": pct(secs, 90), "turns": len(t), "failed": sum(r[1] or 0 for r in t),
            "cost_usd": round(cost, 4)}


def fmt_secs(x):
    return "-" if x is None else (f"{x:.1f} s" if x < 10 else fmt_s(x))


def tools_report(c, days=7, now=None, top=12):
    """Per stack: the tools ranked by total seconds, then calls (every kind of session: a subagent's tools are tools too). The
    `terminal` tool is split by program (first word, or the script / -m module / gateway subcommand). Feeds the rule "used a lot and
    slow: schedule an improvement"."""
    now = now or time.time()
    t0 = now - days * 86400
    out = [f"🛠️ Tools by total time, last {days} days (calls, total, per call, failed, share of the stack's tool time)"]
    stacks = [r[0] for r in c.execute("select distinct stack from tooluse where ts>=? order by 1", (t0,))]
    for st in stacks:
        rows = c.execute("select tool, prog, sum(calls), sum(seconds), sum(errors) from tooluse where stack=? and ts>=? group by 1, 2 "
                         "order by 4 desc, 3 desc", (st, t0)).fetchall()
        total_n, total_s = sum(r[2] for r in rows), sum(r[3] or 0 for r in rows)
        out.append(f"• {st}: {total_n} tool calls, {fmt_s(total_s)} in tools")
        for tool, prog, n, s_, e in rows[:top]:
            out.append(f"   {tool}{f' ({prog})' if prog else ''}: {n}, {fmt_s(s_)}, {fmt_secs((s_ or 0) / n)} each"
                       + (f", {e} failed" if e else "") + (f", {100 * (s_ or 0) / total_s:.0f}%" if total_s else ""))
        if len(rows) > top:
            out.append(f"   … {len(rows) - top} more")
    if not stacks:
        out.append("No tool calls recorded.")
    return "\n".join(out)


def stack_errors(stack):
    r = subprocess.run(["docker", "cp", f"{stack['brain']}:/root/.hermes/logs/agent.log", "-"], capture_output=True, timeout=60)
    if r.returncode != 0:
        return []
    try:
        with tarfile.open(fileobj=io.BytesIO(r.stdout)) as t:
            text = t.extractfile(t.next()).read().decode("utf-8", "replace")
    except (tarfile.TarError, AttributeError):
        return []
    out = []
    for line in text.splitlines():
        m = FAIL_RE.search(line)
        if m:
            out.append((epoch(m.group(1)), m.group(2), m.group(3), m.group(4) or "err"))
    return out


# ---------------- a reply that was ready and never went out (Hermes's gateway.log) ----------------
# A Telegram turn logs "response ready: platform=telegram ... response=N chars" when it has its answer and "Sending response (...)" when
# it hands it to Telegram (patches/delivery_log.py adds that line where the text rides a caption or the reply is only files). Every other
# way a reply rightly skips that send leaves a line of its own (UNSENT_WHY; ALREADY_SENT needs the earlier send it speaks of). Only times
# and sizes leave this code: no chat id, no text.
UNSENT_MIN_CHARS = 16             # above any silence marker ([SILENT], NO_REPLY, with stray punctuation)
UNSENT_BEFORE_S = 30              # a streamed answer is confirmed just before its "response ready"
UNSENT_AFTER_S = 120              # a send follows within seconds; a long reply read aloud first takes longer
UNSENT_ALERT_MAX_AGE_S = 6 * 3600 # older ones are only stored (the first read of a log, telemetry that was down)
UNSENT_QUIET_S = 86400            # the alert resolves after this long without another one
LOG_LINE_RE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ [A-Z]+(?: \[[^\]]*\])? (?:gateway|plugins|hermes_plugins)[\w.]*: (.*)$")
READY_RE = re.compile(r"^response ready: platform=telegram chat=(\S+) (?:session=(\S+) )?.*\bresponse=(\d+) chars")
SENT_RE = re.compile(r"^\[[^\]]*\] Sending response \([^)]*\)(?: as a [a-z ]+?)? to (\S+)")   # media_caption.py words its line so
UNSENT_WHY = ("Suppressing normal final send", "Suppressing intentional silence marker", "Suppressing stale response",
              "Suppressed streamed intentional-silence marker", "silence marker kept silent", "Suppressing hidden-reasoning-only",
              "suppressing intentional silence marker", "Discarding stale agent result", "Reconciled stale streamed finalize",
              "Finished streamed preview", "Edited streamed message", "Queued-lane final reconciled",
              "Reply not sent for session")            # a muted diagnostic turn (patches/reply_drop_log.py)
# "already sent" says nothing about how: a streamed answer has a line of its own above, one sent before a queued follow-up has its
# "Sending response" earlier. With neither, the reply is reported.
ALREADY_SENT = "Reply text not sent again for session"


def unsent_replies(text, since_last_line_s):
    """[(ts, chars)] of the replies in this gateway.log with no send after it (within UNSENT_AFTER_S) and no line saying why (from
    UNSENT_BEFORE_S before). A send answers one reply, the latest unanswered one before it. A line saying why belongs to the reply
    nearest to it in time (of its session, when it names one) and never moves on to another: two lines about one turn do not hide an
    older loss, and neither does the line of a short silent turn (those replies are matched too, never reported).
    since_last_line_s: how long ago the log was last written; a reply younger than the window is not judged yet (the log's clock has
    its own zone: ages are counted from its last line)."""
    ready, sends, whys, again, last = [], [], [], [], None
    for line in text.splitlines():
        m = LOG_LINE_RE.match(line)
        if not m:
            continue
        ts, msg = epoch(m.group(1)), m.group(2)
        last = ts if last is None else max(last, ts)
        r, snd = READY_RE.match(msg), SENT_RE.match(msg)
        if r:
            ready.append((ts, r.group(1), int(r.group(3)), r.group(2)))
        elif snd:
            sends.append((ts, snd.group(1)))
        elif msg.startswith(ALREADY_SENT):
            again.append((ts, msg))
        elif any(w in msg for w in UNSENT_WHY):
            whys.append((ts, msg))
    sessions = {s for *_, s in ready if s}

    def about(t, msg):
        near = [i for i, r in enumerate(ready) if -UNSENT_BEFORE_S <= t - r[0] <= UNSENT_AFTER_S]
        named = {w.rstrip(":,.") for w in msg.split()}
        named = {w for w in named if w in sessions or w.startswith("agent:")}
        return [i for i in near if ready[i][3] in named] if named else near

    answered, spare = set(), []
    for t, msg in whys:
        near = about(t, msg)
        if near:
            answered.add(min(near, key=lambda i: abs(t - ready[i][0])))
    for t, chat in sends:
        near = [i for i, r in enumerate(ready) if i not in answered and r[1] == chat and 0 <= t - r[0] <= UNSENT_AFTER_S]
        if near:
            answered.add(min(near, key=lambda i: t - ready[i][0]))
        else:
            spare.append((t, chat))
    for t, msg in again:
        near = [i for i in about(t, msg) if i not in answered]
        if near:
            i = min(near, key=lambda i: abs(t - ready[i][0]))
            if any(chat == ready[i][1] and 0 <= ready[i][0] - sent <= UNSENT_AFTER_S for sent, chat in spare):
                answered.add(i)
    return [(r[0], r[2]) for i, r in enumerate(ready)
            if r[2] > UNSENT_MIN_CHARS and i not in answered and since_last_line_s + (last - r[0]) > UNSENT_AFTER_S]


def stack_run_log(stack):
    """(text, when it was last written) of the brain's gateway.log, running or stopped; None when there is none to read."""
    r = subprocess.run(["docker", "cp", f"{stack['brain']}:/root/.hermes/logs/gateway.log", "-"], capture_output=True, timeout=60)
    if r.returncode != 0:
        return None
    try:
        with tarfile.open(fileobj=io.BytesIO(r.stdout)) as t:
            member = t.next()
            return t.extractfile(member).read().decode("utf-8", "replace"), member.mtime
    except (tarfile.TarError, AttributeError):
        return None


def check_unsent(c, stack, now, first):
    """Store each never-sent reply once; alert the operator about the new and recent ones (counts and sizes only)."""
    name = stack["name"]
    got = stack_run_log(stack)
    if got is None:
        return
    text, mtime = got
    last = max((epoch(m.group(1)) for m in map(LOG_LINE_RE.match, text.splitlines()) if m), default=None)
    new = []
    for ts, chars in unsent_replies(text, max(0.0, now - mtime)):
        if c.execute("insert or ignore into unsent values(?,?,?,?)", (name, ts, chars, now)).rowcount \
                and max(0.0, now - mtime) + (last - ts) <= UNSENT_ALERT_MAX_AGE_S:
            new.append(chars)
    if new and not first:
        notify.alert(f"tele:{name}:unsent", f"{name}: {len(new)} reply(ies) ready and never sent to Telegram (the longest {max(new)} chars). "
                                            f"Look in gateway.log after 'response ready'.", quiet=3600)
    elif not c.execute("select 1 from unsent where stack=? and found>?", (name, now - UNSENT_QUIET_S)).fetchone():
        notify.resolve(f"tele:{name}:unsent", f"{name}: no unsent reply in the last day")


def tts_probe(stack):
    """None if the stack's TTS is asleep, else (ok, seconds, detail). One short Spanish phrase, the web UI's voice."""
    tts = next((w for w in stack.get("web", []) if "tts" in w), None)
    if not tts or inspect(tts, "{{.State.Running}}") != "true":
        return None
    ip = inspect(tts, "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}").split()
    if not ip:
        return None
    req = urllib.request.Request(f"http://{ip[0]}:5002/v1/audio/speech",
                                 data=json.dumps({"input": "Hola, prueba de voz.", "voice": "es_MX-claude-high",
                                                  "response_format": "mp3"}).encode(),
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            n = len(r.read())
        return n > 1000, time.time() - t0, f"{n} bytes"
    except Exception as e:
        return False, time.time() - t0, type(e).__name__


GW_MASTER = os.path.join(HERE, "gateways.json")
# The router (router.py) logs one decision per turn, not a call with ok/host/error. Its routes, and how the report
# names them; only "none" (no model answered at all) is a failure. Crossweft set `router-routes` keeps this in step.
ROUTER_ROUTES = {"local": "at home", "nube": "cloud", "ask": "asked permission", "idle": "asked whether to continue", "control": "a typed control carried out by the router", "none": "no answer",
                 "colgado": "cloud model hung", "rechazo": "a model refused the request (4xx)",
                 "cupo-agotado": "free allowance used up", "gate": "the GPU gate did not give the home model",
                 "cold": "home model cold, long read estimated", "prewarm": "home model read the conversation in the background",
                 "submarino": "submarine mode: the home model could not answer",
                 "update-note": "told a person about a restart for an update",
                 "home": "a home model by name (/home/<name>/v1: model_guard's last fallback, a provider set by hand)"}
# "colgado" (a timeout), "rechazo" (a 4xx with its reason, item 89), "cupo-agotado" (a weekly allowance used up, item
# 88) and "gate" (the home model's GPU gate refused or did not answer) are notes about one backend logged next to the turn's own decision.


# Router rows stored before gw_normalize (commit eef57d6) have host NULL and ok=0: they are not failures.
GW_OK_ROW = "not (gateway='router' and host is null)"


def gw_clean(d):
    """A log record as a dict with a numeric ts and scalar fields, else None (the container's file is not trusted)."""
    if not isinstance(d, dict) or isinstance(d.get("ts"), bool) or not isinstance(d.get("ts"), (int, float)):
        return None
    d = {k: (v if isinstance(v, (str, int, float, type(None))) else None) for k, v in d.items() if k != "down"} | {
        "down": [str(x) for x in d["down"]] if isinstance(d.get("down"), list) else []}
    return d


def _num(x):
    """A finite number, else None: json.loads gives inf for Infinity or 1e400, and the log is container-writable."""
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None


def _count(x, top=10 ** 9):
    """A whole number in [0, top), else None (SQLite takes no integer past 2**63)."""
    v = _num(x)
    return int(v) if v is not None and 0 <= v < top else None


def _flag(x):
    return int(x) if x in (0, 1, True, False) else None


def gw_recipe(d):
    """The recipe of a job's line: its own field (gateway.py copies it from the work ledger), else rebuilt from the fields older lines carry
    (as trabajos.recipe_of_log). A chained video's part line is "makevideo part", never a whole job."""
    r = d.get("recipe")
    if isinstance(r, str) and r:
        return r[:60]
    g = d.get("gateway")
    if g == "makevideo":
        return "makevideo part" if d.get("part") is not None else f"makevideo s={d.get('secs') or 3}"
    if g == "gpu_wake":                              # a wake another job had already started is only its tail
        return "gpu_wake shared" if d.get("shared") else "gpu_wake"
    if g == "image" and d.get("ok"):
        ref = bool(d.get("ref"))
        return "image q=" + ("better" if ref else str(d.get("quality") or "better")) + (" ref" if ref else "")
    return g if g in ("enhance", "upscale", "transcode", "mosh") else None


def gw_normalize(d):
    """A router decision as a gw row: the route goes in `host`, ok unless no model answered."""
    if d.get("gateway") != "router":
        return d
    route = d.get("route")
    if route in ("cupo-agotado", "rechazo"):         # notes about one backend: which one and why go in `error`
        return dict(d, host=route, ok=False,
                    error=f"{d.get('host')}: " + (f"HTTP {d.get('code')} {d.get('why') or ''}".strip() if route == "rechazo"
                                                  else f"until {d.get('until')}"))
    if route == "home":                             # one call to a home model by name: its own ok, and the host and reason when it failed
        ok = d.get("ok") is True
        return dict(d, host=route, ok=ok,
                    error=None if ok else f"{d.get('host')}: {d.get('error') or '?'}")
    if route == "submarino":                        # submarine mode (local_only): home only, and home did not answer
        return dict(d, host=route, ok=False, error=f"submarine mode, home model unavailable: {d.get('reason') or '?'}")
    return dict(d, host=route, ok=route != "none",
                error=None if route != "none" else f"no model answered ({d.get('tried', 0)} clouds tried)")


# The tail of the older generation and of the live log (gateway.py/router.py rotate it past 5 MB to .gateway-log.1.jsonl):
# a bounded read every 5 minutes instead of the whole history; a cut first line is skipped as bad JSON.
READ_GWLOG = "{{ tail -c 1000000 {d}/.gateway-log.1.jsonl; tail -c 3000000 {d}/.gateway-log.jsonl; }} 2>/dev/null"


def stack_gateway_log(stack, since):
    """New lines of the stack's /workdir/.gateway-log.jsonl (root 0600 inside the container's workdir)."""
    brain = stack["brain"]
    if inspect(brain, "{{.State.Running}}") == "true":
        r = sh("docker", "exec", brain, "sh", "-c", READ_GWLOG.format(d="/workdir"))
    else:
        src = inspect(brain, '{{range .Mounts}}{{if eq .Destination "/workdir"}}{{.Source}}{{end}}{{end}}')
        if not src:
            return []
        r = sh("docker", "run", "--rm", "--network", "none", "-v", f"{src}:/w:ro", "busybox:latest",
               "sh", "-c", READ_GWLOG.format(d="/w"))
    out = []
    for line in r.stdout.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        d = gw_clean(d)
        if d and d["ts"] > since:
            out.append(gw_normalize(d))
    return out


def stack_learning(stack, since):
    """Self-improvement of one stack: {action: n} from the skills ledger (actions only, never content) since `since`,
    plus how many learned skill copies a newer image replaced (persist/skills-replaced, kept to merge by hand)."""
    brain = stack["brain"]
    cmd = ("cat /root/.hermes/skills/.curator_ledger.jsonl 2>/dev/null; echo ===; "
           "find /hermes-persist/skills-replaced -type f 2>/dev/null | wc -l")
    if inspect(brain, "{{.State.Running}}") == "true":
        r = sh("docker", "exec", brain, "sh", "-c", cmd)
    else:
        src = inspect(brain, '{{range .Mounts}}{{if eq .Destination "/hermes-persist"}}{{.Source}}{{end}}{{end}}')
        if not src:
            return {}, 0
        r = sh("docker", "run", "--rm", "--network", "none", "-v", f"{src}:/hermes-persist:ro", "busybox:latest", "sh", "-c",
               cmd.replace("/root/.hermes/skills", "/hermes-persist/skills"))
    ledger, _, rest = r.stdout.partition("===")
    actions = {}
    for line in ledger.splitlines():
        try:
            d = json.loads(line)
            if dt.datetime.fromisoformat(d.get("ts", "")).timestamp() > since:
                actions[d.get("action", "?")] = actions.get(d.get("action", "?"), 0) + 1
        except (ValueError, TypeError, AttributeError):
            continue
    try:
        replaced = int(rest.strip() or 0)
    except ValueError:
        replaced = 0
    return actions, replaced


def learning_report(stacks, t0):
    """One line: what each Hermes learned (skills created / patched, memory writes) and learned copies waiting to merge."""
    parts, waiting = [], []
    for st in stacks:
        actions, replaced = stack_learning(st, t0)
        created = actions.get("create", 0)
        changed = sum(v for k, v in actions.items() if k != "create")
        parts.append(f"{st['name']} {created} new/{changed} changes")
        if replaced:
            waiting.append(f"{st['name']} {replaced}")
    lines = ["• learned skills: " + ", ".join(parts)]
    if waiting:
        lines.append("   ⚠️ learned copies that a new image replaced (merge by hand, persist/skills-replaced; "
                     "once merged, move them to persist/skills-merged): "
                     + ", ".join(waiting))
    return lines


def probe_gateway_hosts(c, now):
    """{host: up?} for every host in the master list; recorded for availability; always_on hosts alert when down."""
    try:
        hosts = json.load(open(GW_MASTER)).get("hosts", {})
    except (OSError, ValueError):
        return {}
    state = {}
    for name, h in hosts.items():
        port = h.get("transcode") or h.get("upscale") or h.get("stt")
        if not h.get("addr"):     # reached by container name from the stacks' network, not from this host
            continue
        up = False
        if port:
            try:
                with urllib.request.urlopen(f"http://{h['addr']}:{port}/healthz", timeout=3) as r:
                    up = r.status == 200
            except Exception:
                up = False
        state[name] = up
        c.execute("insert into gwhost values(?,?,?)", (now, name, int(up)))
        if h.get("always_on"):
            if up:
                notify.resolve(f"gwhost:{name}", f"{name} ({h.get('gpu', 'GPU')}) answers again")
            else:
                notify.alert(f"gwhost:{name}", f"{name} ({h.get('gpu', 'GPU')}) does not answer and is marked as always on.")
    c.execute("delete from gwhost where ts < ?", (now - 90 * 86400,))
    return state


CLAUDE_FIX = {"auth": "the Claude session expired on that machine: run `claude auth login` there",
              "key": "the SSH key is no longer authorized on that machine",
              "unreachable": "the machine is off or not reachable over the network",
              "timeout": "Claude took longer than the limit (15 min by default)"}


def gateway_alerts(name, calls):
    for d in calls:
        g = d.get("gateway")
        if g == "transcode" and d.get("fallback"):
            down = ", ".join(d.get("down") or []) or "none configured"
            notify.alert(f"gw:{name}:transcode", f"{name}: a video was processed on the server CPU ({d.get('seconds')} s, "
                                                 f"{d.get('mb_in')} MB) because no GPU host answered ({down}).")
        elif g == "transcode" and d.get("ok"):
            notify.resolve(f"gw:{name}:transcode", f"{name}: videos go to the GPU again")
        elif g == "upscale" and not d.get("ok"):
            notify.alert(f"gw:{name}:upscale", f"{name}: an image could not be enlarged: no GPU host answered.")
        elif g == "upscale":
            notify.resolve(f"gw:{name}:upscale")
        elif g == "claude" and not d.get("ok"):
            err = d.get("error") or "other"
            notify.alert(f"gw:{name}:claude", f"{name}: Claude on {d.get('host')} failed ({err}): "
                                              f"{CLAUDE_FIX.get(err, 'see the stack log')}.")
        elif g == "claude":
            notify.resolve(f"gw:{name}:claude", f"{name}: Claude vuelve a responder")


def host_sample():
    mem = {}
    for line in open("/proc/meminfo"):
        k, v = line.split(":", 1)
        mem[k] = int(v.split()[0]) // 1024
    st = os.statvfs("/")
    disk = round(100 * (1 - st.f_bavail / st.f_blocks))
    return mem.get("MemAvailable", 0), mem.get("SwapTotal", 0) - mem.get("SwapFree", 0), disk


# ---------------- per-container resources (host cgroup files, no docker exec) ----------------
CGROUP_ROOT = "/sys/fs/cgroup"


def running_containers():
    """{container name: full id} of every running container (one `docker ps` per collect), None when docker did not answer."""
    r = sh("docker", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}", timeout=30)
    if r.returncode != 0:
        return None
    out = {}
    for line in r.stdout.splitlines():
        cid, _, name = line.partition(" ")
        if re.fullmatch(r"[0-9a-f]{64}", cid) and name:
            out[name.strip()] = cid
    return out


def stack_containers(s):
    """[(role, container name)] of one stack: brain, webui (Open WebUI), voice, web (the front), telegram-bot-api."""
    out = [("brain", s["brain"])]
    for w in s.get("web") or []:
        out.append(("voice" if "voice" in w else "webui", w))
    if s.get("front"):
        out.append(("web", s["front"]))
    if s.get("telegram_api"):
        out.append(("telegram-bot-api", s["telegram_api"]))
    return out


def cgroup_read(cid):
    """{cpu_usec, mem, peak, pids} of a container from its cgroup v2 directory (systemd driver: system.slice/docker-<id>.scope;
    cgroupfs driver: docker/<id>), or None. Readable by any user: no docker exec, nothing inside the container is touched."""
    for d in (os.path.join(CGROUP_ROOT, "system.slice", f"docker-{cid}.scope"), os.path.join(CGROUP_ROOT, "docker", cid)):
        if not os.path.isdir(d):
            continue

        def val(f):
            try:
                with open(os.path.join(d, f)) as fh:
                    return fh.read()
            except OSError:
                return ""
        cpu = re.search(r"^usage_usec (\d+)", val("cpu.stat"), re.M)
        num = lambda f: int(val(f).strip()) if val(f).strip().isdigit() else None
        if not cpu:
            return None
        return {"cpu_usec": int(cpu.group(1)), "mem": num("memory.current"), "peak": num("memory.peak"), "pids": num("pids.current")}
    return None


def sample_res(c, stacks, now, running, containers=None):
    """One `res` row per running stack container: CPU seconds used since its previous row (cgroup usage_usec delta; NULL on the very
    first sample, the whole usage when the container is new or restarted since), memory now and peak (since the container started),
    pids, and on the brain row the subagents running now. Returns {stack: totals} for the Zabbix push."""
    containers = running_containers() if containers is None else containers
    fresh = meta_get(c, "res_last") is None        # the first sample ever has nothing to compare with
    agg = {}
    for s in stacks:
        a = agg.setdefault(s["name"], {"awake": int(s["brain"] in containers), "cpu_s": 0.0, "secs": None, "mem_mb": 0.0,
                                        "subagents": running.get(s["name"]) if s["brain"] in containers else 0})
        for role, cname in stack_containers(s):
            cid = containers.get(cname)
            g = cgroup_read(cid) if cid else None
            if not g:
                continue
            prev = c.execute("select ts, cpu_usec from res where stack=? and role=? and cid=? order by ts desc limit 1",
                             (s["name"], role, cid[:12])).fetchone()
            if prev:
                secs = now - prev[0]
                cpu_s = (g["cpu_usec"] - prev[1] if g["cpu_usec"] >= prev[1] else g["cpu_usec"]) / 1e6   # lower: restarted since
            elif fresh:
                secs = cpu_s = None
            else:
                last = float(meta_get(c, "res_last"))
                secs, cpu_s = now - last, g["cpu_usec"] / 1e6     # started since the last sample
            mb = lambda v: round(v / 1048576, 1) if v is not None else None
            c.execute("insert into res values(?,?,?,?,?,?,?,?,?,?,?)",
                      (now, s["name"], role, cid[:12], round(secs, 1) if secs is not None else None, g["cpu_usec"],
                       round(cpu_s, 3) if cpu_s is not None else None, mb(g["mem"]), mb(g["peak"]), g["pids"],
                       a["subagents"] if role == "brain" else None))
            if cpu_s is not None and secs:
                a["cpu_s"] += cpu_s
                a["secs"] = max(a["secs"] or 0, secs)
            a["mem_mb"] += mb(g["mem"]) or 0
    meta_set(c, "res_last", now)
    c.execute("delete from res where ts < ?", (now - 90 * 86400,))
    return agg


# ---------------- Zabbix push (optional, off unless STACKS_ZBX_HOST and a server are set) ----------------
OPS_ENV = os.environ.get("OPS_ENV", os.path.expanduser("~/aibridge/ops/ops.env"))


def zbx_conf(env=None):
    """STACKS_ZBX_SERVER (else ZBX_SERVER), STACKS_ZBX_PORT (else ZBX_PORT, 10051) and STACKS_ZBX_HOST from ops.env and the environment."""
    conf = {}
    try:
        for line in open(OPS_ENV):
            k, sep, v = line.partition("=")
            if sep and not k.lstrip().startswith("#") and k.strip() in ("STACKS_ZBX_SERVER", "STACKS_ZBX_PORT", "STACKS_ZBX_HOST",
                                                                        "ZBX_SERVER", "ZBX_PORT"):
                conf[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    for k, v in (os.environ if env is None else env).items():
        if k.startswith(("STACKS_ZBX_", "ZBX_")):
            conf[k] = v
    return {"server": conf.get("STACKS_ZBX_SERVER") or conf.get("ZBX_SERVER", ""), "host": conf.get("STACKS_ZBX_HOST", ""),
            "port": conf.get("STACKS_ZBX_PORT") or conf.get("ZBX_PORT") or "10051"}


def zbx_values(host, agg):
    """(host, key, value) for one push: the stack discovery, then per stack awake (0/1), running subagents, CPU % of one core over the
    last interval (all its containers) and memory MB now, and the diagnostics of the last hour (a["diag"], diag_window: context, cache,
    tokens, per-turn averages, waits, cost); plus the totals. A value not known this time is left out, never sent as 0."""
    vals = [(host, "stack.discovery", json.dumps([{"{#STACK}": n} for n in sorted(agg)]))]
    for n, a in sorted(agg.items()):
        vals += [(host, f"stack.awake[{n}]", a["awake"]), (host, f"stack.mem_mb[{n}]", round(a["mem_mb"], 1))]
        if isinstance(a.get("subagents"), int):
            vals.append((host, f"stack.subagents[{n}]", a["subagents"]))
        if a.get("secs"):
            vals.append((host, f"stack.cpu_pct[{n}]", round(100 * a["cpu_s"] / a["secs"], 1)))
        diag = a.get("diag") or {}
        vals += [(host, f"stack.{k}[{n}]", diag[k]) for k in DIAG_KEYS if diag.get(k) is not None]
    vals += [(host, "stack.awake.total", sum(a["awake"] for a in agg.values())),
             (host, "stack.subagents.total", sum(a["subagents"] for a in agg.values() if isinstance(a.get("subagents"), int)))]
    return vals


def zbx_send(items, server, port=10051, timeout=5):
    """Zabbix trapper protocol over TCP, no zabbix_sender needed (the same packet as gpu-host/gate/host_control.zbx_send).
    Returns (processed, failed); raises OSError / ValueError."""
    import socket, struct
    body = json.dumps({"request": "sender data", "data": [{"host": h, "key": k, "value": str(v)} for h, k, v in items]}).encode()
    with socket.create_connection((server, int(port)), timeout=timeout) as s:
        s.sendall(b"ZBXD\x01" + struct.pack("<Q", len(body)) + body)
        buf = b""
        while len(buf) < 13:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        if len(buf) < 13 or buf[:4] != b"ZBXD":
            raise ValueError("no Zabbix header in the answer")
        size = struct.unpack("<Q", buf[5:13])[0]
        if size > 65536:
            raise ValueError("answer too large")
        while len(buf) < 13 + size:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
    info = json.loads(buf[13:13 + size].decode())
    m = re.search(r"processed: (\d+); failed: (\d+)", info.get("info", ""))
    if info.get("response") != "success" or not m:
        raise ValueError("Zabbix refused the values")
    return int(m.group(1)), int(m.group(2))


def push_stacks(agg, conf=None, send=None):
    """None when the push is off (no STACKS_ZBX_HOST or no server), else (processed, failed), or (0, -1) when Zabbix could not be
    reached. Never raises: a Zabbix that is down must not stop the collection."""
    conf = conf or zbx_conf()
    if not conf["server"] or not conf["host"]:
        return None
    try:
        return (send or zbx_send)(zbx_values(conf["host"], agg), conf["server"], conf["port"])
    except (OSError, ValueError):
        return 0, -1


def collect_stack(c, s, now, last_run, first, new_turns, running=None):
    """Read one stack's turns, delegations, API errors and gateway log into the db. Raises when its data cannot be read.
    `running` (a dict) gets {stack: subagents running now}."""
    name = s["name"]
    # Watermark: a turn is stored when it closes (or after 900 s), so a later turn of another session can close
    # first. Re-read LOOKBACK_S behind the newest stored one; unique(stack, ts, session) + rowcount drop the repeats.
    mx = c.execute("select max(ts) from turns where stack=?", (name,)).fetchone()[0]
    since = mx - LOOKBACK_S if mx else now - FIRST_LOOKBACK_S
    last_id = meta_get(c, f"diag_last_id:{name}")
    data = stack_read(s, since, -1 if last_id is None else int(last_id))
    if data is None:
        raise RuntimeError("turns read failed")
    img = booted_image(name)
    for t in data["turns"]:
        kind = t.get("kind") if t.get("kind") in ("person", "subagent", "cron") else ("cron" if t.get("source") == "cron" else "person")
        cur = c.execute("insert or ignore into turns(stack, ts, session, source, model, seconds, tools, tool_errors, failed, empty, image, kind, "
                        "calls) values(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (name, t["ts"], t["session"], t["source"], t["model"], t["seconds"], t["tools"],
                         t["tool_errors"], t["failed"], t["empty"], img, kind, _int(t["calls"]) if "calls" in t else None))
        if cur.rowcount and kind != "subagent":   # a subagent's own turns never raise the person's alerts
            new_turns.append((name, t))
    store_delegations(c, name, data["delegs"], now, img)
    store_diag(c, name, data, now)
    if running is not None:
        running[name] = data["running"]
    for ts, prov, model, code in stack_errors(s):
        c.execute("insert or ignore into errors values(?,?,?,?,?)", (name, ts, prov, model, code))
    check_unsent(c, s, now, first)
    gw_since = c.execute("select max(ts) from gw where stack=?", (name,)).fetchone()[0] or now - FIRST_LOOKBACK_S
    calls = stack_gateway_log(s, gw_since)
    for d in calls:
        c.execute("insert or ignore into gw(stack, ts, gateway, host, ok, fallback, seconds, gpu_seconds, cpu_seconds, mb_in, mb_out, error, down, "
                  "recipe, predicted_s, cold, limit_w, prompt_n, pp_tps, tg_tps, llm) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (name, d.get("ts"), d.get("gateway"), d.get("host"), int(bool(d.get("ok"))), int(bool(d.get("fallback"))),
                   d.get("seconds"), d.get("gpu_seconds"), d.get("cpu_seconds"), d.get("mb_in"), d.get("mb_out"),
                   d.get("error"), ",".join(d.get("down") or []), gw_recipe(d), _num(d.get("predicted_s")), _flag(d.get("cold")),
                   _num(d.get("limit_w")), _count(d.get("prompt_n")), _num(d.get("pp_tps")),
                   _num(d.get("tg_tps")), d.get("llm")[:40] if isinstance(d.get("llm"), str) else None))
    if not first:
        gateway_alerts(name, calls)


def blind_update(c, name, ok):
    """Count consecutive failed reads of a stack; alert after BLIND_TICKS, resolve on the first good read."""
    key = f"blind:{name}"
    if ok:
        if int(meta_get(c, key, 0) or 0):
            meta_set(c, key, 0)
        notify.resolve(f"tele:{name}:blind", f"{name}: telemetry reads the stack data again")
        return
    n = int(meta_get(c, key, 0) or 0) + 1
    meta_set(c, key, n)
    if n >= BLIND_TICKS:
        notify.alert(f"tele:{name}:blind", f"{name}: telemetry cannot read the stack data for {n} readings in a row "
                                           f"(failed or slow turns of this stack are not visible).", quiet=3600)


def collect(c, stacks):
    now = time.time()
    try:
        notify.flush()   # the outbox only retries inside a real send: do it every tick
    except Exception as e:
        print(f"collect: outbox flush failed ({type(e).__name__})")
    first = meta_get(c, "last_collect") is None   # first run loads a week of history: no alerts for old things
    last_run = float(meta_get(c, "last_collect", now - FIRST_LOOKBACK_S))
    new_turns, running = [], {}
    for s in stacks:
        name = s["name"]
        try:
            if not ran_since(s["brain"], last_run - 60):
                end_gone(c, name)   # asleep the whole interval: nothing of it still runs
                continue
            collect_stack(c, s, now, last_run, first, new_turns, running)
            good = True
        except Exception as e:   # one stack (hung docker exec, odd log record) must not stop the others
            print(f"[{name}] collect failed ({type(e).__name__}: {str(e)[:120]})")
            good = False
        c.commit()
        try:
            blind_update(c, name, good)
            c.commit()
        except Exception as e:
            print(f"[{name}] blind counter failed ({type(e).__name__})")
    since_j = dt.datetime.fromtimestamp(last_run - 60, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    r = sh("journalctl", "--user", "-u", "aibridge-waker", "--since", since_j + " UTC", "--no-pager", "-o", "cat")
    for line in r.stdout.splitlines():
        row = wake_row(line)
        if row:
            c.execute("insert or ignore into wakes(stack, ts, reason, seconds, outcome, first_boot) values(?,?,?,?,?,?)", row)
    for s in stacks:
        p = tts_probe(s)
        if p is None:
            continue
        ok, secs, detail = p
        if ok:
            notify.resolve(f"tts:{s['name']}", f"{s['name']}: the voice (TTS) works again")
        elif not first:
            notify.alert(f"tts:{s['name']}", f"{s['name']}: the voice (TTS) does not answer ({detail}, {secs:.0f} s). "
                                             f"The web call mode stays mute.")
    probe_gateway_hosts(c, now)
    containers = running_containers()
    if containers is None:   # docker did not answer: no reconciliation and no resource sample this time
        print("collect: docker ps failed, no resource sample")
        containers = {s["brain"]: "" for s in stacks if inspect(s["brain"], "{{.State.Running}}") == "true"}
        containers.update({s["web"][0]: "" for s in stacks if s.get("web") and inspect(s["web"][0], "{{.State.Running}}") == "true"})
        sampled = False
    else:
        sampled = True
        for s in stacks:
            if s["brain"] not in containers:
                end_gone(c, s["name"])   # read from its persisted copy after it stopped: a stop halts every subagent it had
    brains = sum(1 for s in stacks if s["brain"] in containers)
    webs = sum(1 for s in stacks if s.get("web") and s["web"][0] in containers)
    c.execute("insert into awake values(?,?,?)", (now, brains, webs))
    try:
        if sampled:
            agg = sample_res(c, stacks, now, running, containers)
            for n, a in agg.items():
                a["diag"] = diag_window(c, n, now - 3600, now)   # the last hour, every 5 min: a smooth line per stack
            z = push_stacks(agg)
            if z and z[1]:
                print("collect: Zabbix push " + ("failed (server not reachable or refused)" if z[1] < 0 else f"{z[1]} value(s) refused"))
    except Exception as e:   # the resource sample must never stop the collection
        print(f"collect: resource sample failed ({type(e).__name__}: {str(e)[:120]})")
    try:   # the web chat's 👍/👎 into the model verdicts (ops/web_ratings.py): only stacks whose web ran since the last look can have new ones
        import web_ratings
        for line in web_ratings.collect_all([s for s in stacks if s.get("web") and ran_since(s["web"][0], last_run - 60)]):
            print(line)
    except Exception as e:
        print(f"collect: web ratings failed ({type(e).__name__}: {str(e)[:120]})")
    c.execute("delete from awake where ts < ?", (now - 90 * 86400,))
    c.execute("delete from delegations where started < ?", (now - 365 * 86400,))
    mem, swap, disk = host_sample()
    c.execute("insert into host values(?,?,?,?)", (now, mem, swap, disk))
    c.execute("delete from host where ts < ?", (now - 90 * 86400,))
    meta_set(c, "last_collect", now)
    c.commit()
    if not first:
        alerts(c, stacks, new_turns, disk)
        c.commit()
        try:   # the stage checks (ops/stage_expect.json) must never stop the collection
            slow_stages(c)
            c.commit()
        except Exception as e:
            print(f"collect: stage checks failed ({type(e).__name__}: {str(e)[:120]})")
    print(f"collect: {len(new_turns)} new turn(s), host avail={mem}MB swap={swap}MB disk={disk}%")


SRC_LABEL = {"telegram": "Telegram", "api_server": "web", "cron": "cron", "oneshot": "CLI"}


def clean_streak(c, name, kind, bad, good):
    """Consecutive clean samples for tele:<name>:<kind>: a bad one resets it, `good` more extend it. Meta counter."""
    key = f"clean:{name}:{kind}"
    n = 0 if bad else int(meta_get(c, key, 0) or 0) + good
    if bad or good:
        meta_set(c, key, n)
    return n


def alerts(c, stacks, new_turns, disk):
    by_stack = {}
    for name, t in new_turns:
        by_stack.setdefault(name, []).append(t)
    for name, turns in by_stack.items():
        failed = [t for t in turns if t["failed"]]
        empty = [t for t in turns if t["empty"]]
        slow = [t for t in turns if not t["failed"] and t["tools"] == 0 and (t["seconds"] or 0) > SLOW_PLAIN_TURN_S]
        if failed:
            where = ", ".join(sorted({SRC_LABEL.get(t["source"], t["source"]) for t in failed}))
            notify.alert(f"tele:{name}:failed", f"{name}: {len(failed)} turn(s) failed or got no answer ({where}). "
                                                f"The person received no reply.", quiet=3600)
        if empty:
            notify.alert(f"tele:{name}:empty", f"{name}: {len(empty)} empty reply(ies) (the model returned blank text).",
                         quiet=3600)
        if slow:
            worst = max(t["seconds"] for t in slow)
            notify.alert(f"tele:{name}:slow", f"{name}: {len(slow)} reply(ies) without tools took longer than "
                                              f"{SLOW_PLAIN_TURN_S} s (the worst {worst:.0f} s). Check the model/provider.")
        # Resolve only after RESOLVE_CLEAN clean turns in a row (one lucky cron turn is not "fixed")
        ok = [t for t in turns if not t["failed"] and not t["empty"]]
        if clean_streak(c, name, "failed", failed, len(ok)) >= RESOLVE_CLEAN:
            notify.resolve(f"tele:{name}:failed", f"{name}: answers well again")
        if clean_streak(c, name, "empty", empty, len(ok)) >= RESOLVE_CLEAN:
            notify.resolve(f"tele:{name}:empty")
        fast = [t for t in turns if not t["failed"] and t["tools"] == 0 and (t["seconds"] or 0) <= SLOW_PLAIN_TURN_S]
        if clean_streak(c, name, "slow", slow, len(fast)) >= RESOLVE_CLEAN:
            notify.resolve(f"tele:{name}:slow", f"{name}: simple replies are fast again")
    if disk >= DISK_ALERT_PCT:
        notify.alert("host:disk", f"Disk at {disk}% on the stacks host.")
    elif disk < DISK_RESOLVE_PCT:
        notify.resolve("host:disk", f"Disk back to {disk}%")
    for name, age in backup_ages(stacks).items():
        if age is not None and age > BACKUP_MAX_AGE_H:
            notify.alert(f"backup:{name}", f"{name}: the last backup is {age:.0f} h old.")
        elif age is not None:
            notify.resolve(f"backup:{name}", f"{name}: there is a new backup")


def backup_ages(stacks):
    """{stack: hours since its newest backup archive, or None if it is not backed up at all}."""
    ages = {}
    for s in stacks:
        newest = 0
        try:
            for f in os.listdir(BACKUPS):
                if re.fullmatch(re.escape(s["name"]) + r"-\d{8}-\d{4}\.tar\.gz", f):
                    newest = max(newest, os.path.getmtime(os.path.join(BACKUPS, f)))
        except OSError:
            pass
        ages[s["name"]] = (time.time() - newest) / 3600 if newest else None
    return ages


# ---------------- slow stages (ops/stage_expect.json) ----------------
STAGE_EXPECT = os.path.join(HERE, "stage_expect.json")
STAGE_LOOKBACK_S = 3 * 86400       # source rows re-read each tick; a row already in stage_samples is skipped before its background is read
STAGE_KEEP_S = 90 * 86400
BG_WORDS = {"B1": "cold start", "B3": "power limit not the profile's", "B4": "another job on the same GPU", "B6": "first boot on a new image",
            "B7": "the home model's other slot busy", "B8": "stacks host short of memory", "?": "background not known"}
BG_SEEN = ("B1", "B3", "B4", "B6", "B7", "B8")   # what this db can tell; any other code a stage excludes makes its samples "?" (never clean)
GPU_JOBS = ("image", "makevideo", "enhance", "upscale", "transcode", "mosh", "stt", "tts")
MAX_JOB_S = 4 * 3600               # a gw line is written at the job's end: a line up to this much later may still cover a moment
STAGE_SETTLE_S = 900               # a job or home-model call is judged once its neighbours of the last 15 min have written their lines


def stage_conf(path=None):
    try:
        with open(path or STAGE_EXPECT, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and isinstance(d.get("stages"), list) else None
    except (OSError, ValueError):
        return None


def card_of(host, hosts):
    """The graphics card of a gateways host: its `card` field, else a known card name found in its `gpu` text (case-insensitive)."""
    h = hosts.get(host) if isinstance(hosts, dict) else None
    if not isinstance(h, dict):
        return None
    if isinstance(h.get("card"), str):
        return h["card"]
    text = str(h.get("gpu") or "").lower()
    for card in CARDS:
        if card.lower() in text:
            return card
    return None


CARDS = ("RTX 3060 Ti", "GTX 1070 Ti", "GTX 1660 SUPER")


def stage_rows(c, st, since, hosts):
    """[(group, ts, value, background dict)] of one telemetry stage from the db, newer than SINCE. A gw job carries `job` (stack, host,
    gateway, end, start) and a home-model call `call` (stack, llm host, end, start), for background() to look at the other jobs."""
    src, out = st.get("source"), []
    if src == "wakes":
        for stack, ts, secs, first in c.execute("select stack, ts, seconds, first_boot from wakes where outcome='ok' and seconds is not null "
                                                "and ts>?", (since,)):
            out.append((stack, ts, secs, {"first_boot": first}))
    elif src == "turns":
        for stack, ts, secs in c.execute("select stack, ts, seconds from turns where failed=0 and tools=0 and seconds is not null and ts>? "
                                         "and coalesce(kind, 'person')='person'", (since,)):
            out.append((stack, ts, secs, {}))
    elif src == "router_local":
        for stack, llm, ts, tps, n, limit, secs in c.execute(
                "select stack, llm, ts, pp_tps, prompt_n, limit_w, seconds from gw where gateway='router' and host='local' "
                "and pp_tps is not null and llm is not null and ts>?", (since,)):
            if (n or 0) >= st.get("min_prompt_n", 0) and card_of(llm, hosts) == st.get("card"):
                out.append((llm, ts, tps, {"limit_w": limit, "call": (stack, llm, ts, ts - (secs or 0))}))
    elif src == "gw":
        rx = re.compile(st["recipe_re"]) if st.get("recipe_re") else None
        for stack, host, ts, secs, recipe, cold, limit in c.execute(
                "select stack, host, ts, seconds, recipe, cold, limit_w from gw where gateway=? and ok=1 and fallback=0 and seconds is not null "
                "and host is not null and ts>?", (st.get("gateway"), since)):
            if st.get("recipe") and recipe != st["recipe"] or rx and not rx.fullmatch(recipe or ""):
                continue
            if st.get("card") and card_of(host, hosts) != st["card"]:
                continue
            grp = f"{host} {recipe}" if st.get("per") == "recipe" else host
            out.append((grp, ts, secs, {"cold": cold, "limit_w": limit, "job": (stack, host, st.get("gateway"), ts, ts - secs)}))
    return out


def gpu_jobs(c, host, t0, t1):
    """[(stack, gateway, start, end)] of what ran on HOST, in any stack, at some moment between t0 and t1: GPU jobs, GPU wakes and the
    router's home-model calls this host answered (llm = HOST). start = end - seconds (the line is written at the end)."""
    marks = ",".join("?" * len(GPU_JOBS))
    rows = c.execute(f"select stack, gateway, ts - coalesce(seconds, 0), ts from gw where host=? and ts>? and ts<? and gateway in ({marks}, 'gpu_wake')",
                     (host, t0, t1 + MAX_JOB_S, *GPU_JOBS)).fetchall()
    rows += c.execute("select stack, 'router', ts - coalesce(seconds, 0), ts from gw where host='local' and ts>? and ts<? and gateway='router' "
                      "and llm=?", (t0, t1 + MAX_JOB_S, host)).fetchall()
    return [r for r in rows if r[2] < t1]


def job_warm(c, job, within):
    """True only when the service was surely still loaded when this job began: a job of the same kind ended on the same host less than
    WITHIN seconds before (the service's own idle exit, stage_expect.json warm_within_s), and nothing else ran or woke on that host in
    between (the gate may have swapped services). The gateway's cold flag cannot say this: a ComfyUI worker exits by itself after its
    idle time inside a running container, and the next job loads the model again while the gate answers 200."""
    stack, host, gateway, end, start = job
    if not within:
        return False
    prev = c.execute("select max(ts) from gw where host=? and gateway=? and ts<? and ts>=?", (host, gateway, start, start - within)).fetchone()[0]
    return prev is not None and all(g == gateway for _, g, _, _ in gpu_jobs(c, host, prev, start))


def others_during(c, me, host, start, end):
    """The gateways of the other jobs and home-model calls on HOST during [start, end] (a wake is not a job)."""
    return [g for s, g, _, e in gpu_jobs(c, host, start, end) if (s, e) != me and g != "gpu_wake"]


def background(st, bg, ts, c, conf):
    """The codes that take this sample out. "?" = this stage excludes something the sample's row cannot tell (an older row, or a code
    this db never sees: BG_SEEN)."""
    ex, codes = set(st.get("exclude") or []), []
    job, call = bg.get("job"), bg.get("call")
    if "B1" in ex:
        if bg.get("cold") == 1:
            codes.append("B1")
        elif job:
            codes.append(None if job_warm(c, job, (conf.get("warm_within_s") or {}).get(job[2])) else "B1")
        else:
            codes.append("?")
    if "B3" in ex and bg.get("limit_w") is not None and st.get("limit_w") and abs(bg["limit_w"] - st["limit_w"]) > 1:
        codes.append("B3")
    if "B4" in ex or "B7" in ex:
        if job:
            others = others_during(c, (job[0], job[3]), job[1], job[4], job[3])
        elif call:
            others = others_during(c, (call[0], call[2]), call[1], call[3], call[2])
        else:
            others = None
        if others is None:
            codes.append("?")
        else:
            if "B4" in ex and any(g != "router" for g in others):
                codes.append("B4")
            if "B7" in ex and "router" in others:
                codes.append("B7")
    if "B6" in ex and "first_boot" in bg:
        codes.append("?" if bg["first_boot"] is None else "B6" if bg["first_boot"] else None)
    if "B8" in ex:
        hp = conf.get("host_pressure") or {}
        w = hp.get("window_s", 600)
        r = c.execute("select max(swap_used_mb), min(mem_avail_mb) from host where ts between ? and ?", (ts - w, ts + w)).fetchone()
        if r and r[0] is not None and (r[0] > hp.get("swap_used_mb", 1e9) or r[1] < hp.get("mem_avail_mb", -1)):
            codes.append("B8")
    if ex - set(BG_SEEN):
        codes.append("?")
    return ",".join(sorted({x for x in codes if x}))


def stage_expected(c, st, grp, now):
    """E of a stage for one group: the documented value, or the learned one (frozen in meta once there are min_n clean samples, after
    learn_days since the first of them). None while it is still learning."""
    if st.get("e") is not None:
        return float(st["e"])
    key = f"stage_e:{st['id']}:{grp}"
    v = meta_get(c, key)
    if v is not None:
        return float(v)
    rows = c.execute("select ts, value from stage_samples where stage=? and grp=? and excluded='' order by ts", (st["id"], grp)).fetchall()
    days = st.get("learn_days", 0)
    if len(rows) < st.get("min_n", 3) or (days and now - rows[0][0] < days * 86400):
        return None
    span = [v for t, v in rows if t <= rows[0][0] + days * 86400] if days else [v for _, v in rows[:st.get("min_n", 3)]]
    e = statistics.median(span)
    meta_set(c, key, e)
    return e


def stage_label(st, grp):
    where = st.get("card") or st.get("where") or ""
    return f"{st.get('name', st['id'])} on {where} ({grp})" if where else f"{st.get('name', st['id'])} ({grp})"


def fmt_v(v, rate):
    return f"{v:.0f} tok/s" if rate else (f"{v:.1f} s" if v < 10 else f"{v:.0f} s")


def slow_stages(c, conf=None, hosts=None, now=None):
    """The stage checks (ops/stage_expect.json, rows with "check": "telemetry"): every new sample is stored once in stage_samples with the
    background that takes it out; per stage and group the median of the last k clean samples against max(slow_x * E, E + a), one clean
    sample past hard_x * E at once; resolved after resolve_clean clean samples in a row under the threshold. Pure SQL over this db: it
    never wakes anything. Returns the alerts raised (for tests)."""
    conf = conf or stage_conf()
    if not conf:
        return []
    if hosts is None:
        try:
            hosts = json.load(open(GW_MASTER)).get("hosts", {})
        except (OSError, ValueError, AttributeError):
            hosts = {}
    now = now or time.time()
    rule = conf.get("rule") or {}
    raised = []
    for st in conf["stages"]:
        if not isinstance(st, dict) or st.get("check") != "telemetry" or not st.get("id"):
            continue
        rate = st.get("metric") == "rate"
        new = {}
        for grp, ts, val, bg in stage_rows(c, st, now - STAGE_LOOKBACK_S, hosts):
            if (bg.get("job") or bg.get("call")) and ts > now - STAGE_SETTLE_S:
                continue                                 # a job running beside this one may not have written its line yet
            if c.execute("select 1 from stage_samples where stage=? and grp=? and ts=?", (st["id"], grp, ts)).fetchone():
                continue                                 # judged on an earlier look: its background is never read twice
            ex = background(st, bg, ts, c, conf)
            c.execute("insert or ignore into stage_samples values(?,?,?,?,?)", (st["id"], grp, ts, val, ex))
            if not ex:
                new.setdefault(grp, []).append((ts, val))
        for grp, fresh in new.items():
            e = stage_expected(c, st, grp, now)
            if e is None or e <= 0:
                continue
            hx = st["hard_x"] if "hard_x" in st else rule.get("hard_x", 3.0)    # null: no one-run alert for this stage
            if rate:
                limit, hard = e * st.get("low_x", rule.get("low_x", 0.67)), (e / hx if hx else -1.0)
                bad = lambda v: v < limit
            else:
                limit = max(st.get("slow_x", rule.get("slow_x", 1.5)) * e, e + (st.get("a") or 0))
                hard = e * hx if hx else float("inf")
                bad = lambda v: v > limit
            # the one-run alert has its own key: its quiet time never swallows the median alert that may follow
            key, key1, label = f"slow:{st['id']}:{grp}", f"slow1:{st['id']}:{grp}", stage_label(st, grp)
            quiet = rule.get("quiet_s", 6 * 3600)
            streak, worst = 0, None
            for ts, v in sorted(fresh):
                streak = clean_streak(c, f"stage:{st['id']}:{grp}", "slow", bad(v), 0 if bad(v) else 1)
                if (v < hard if rate else v > hard) and ts >= now - rule.get("hard_max_age_s", 6 * 3600):
                    worst = v if worst is None else (min if rate else max)(worst, v)
            last = c.execute("select ts, value from stage_samples where stage=? and grp=? and excluded='' order by ts desc limit ?",
                             (st["id"], grp, st.get("k", 5))).fetchall()
            total = c.execute("select count(*) from stage_samples where stage=? and grp=? and excluded=''", (st["id"], grp)).fetchone()[0]
            med = statistics.median(v for _, v in last) if last and total >= st.get("min_n", 3) else None
            if worst is not None and (med is None or not bad(med)):   # one run far off: at once (the median alert says more when it fires)
                text = (f"{label}: one run at {fmt_v(worst, rate)}, far under the {fmt_v(e, rate)} expected." if rate else
                        f"{label}: one run took {fmt_v(worst, rate)}, far over the {fmt_v(e, rate)} expected.")
                notify.alert(key1, text, quiet=quiet)
                raised.append((key1, text))
            if med is None:
                continue
            if bad(med):
                why = c.execute("select excluded, count(*) from stage_samples where stage=? and grp=? and excluded!='' and ts>=? group by 1",
                                (st["id"], grp, last[-1][0])).fetchall()
                skipped = {}
                for codes, n in why:
                    for code in codes.split(","):
                        skipped[code] = skipped.get(code, 0) + n
                tail = ("; excluded: " + ", ".join(f"{n} {BG_WORDS.get(k, k)}" for k, n in sorted(skipped.items()))) if skipped else ""
                text = f"{label}: median {fmt_v(med, rate)} (n={len(last)}) vs {fmt_v(e, rate)} expected{tail}."
                notify.alert(key, text, quiet=quiet)
                raised.append((key, text))
            elif streak >= rule.get("resolve_clean", RESOLVE_CLEAN):
                for k in (key, key1):
                    notify.resolve(k, f"{label}: back to normal (median {fmt_v(med, rate)}, {fmt_v(e, rate)} expected)")
    c.execute("delete from stage_samples where ts < ?", (now - STAGE_KEEP_S,))
    return raised


def unknown_card_hosts(c, t0, conf, hosts):
    """The gateways hosts that ran a job a card stage judges since t0 but whose card is not known (no `card` field, no card name in their
    `gpu` text): their samples are dropped, never judged."""
    gws = {st.get("gateway") for st in conf["stages"] if isinstance(st, dict) and st.get("check") == "telemetry" and st.get("card")
           and st.get("source") == "gw"}
    seen = {h for (h,) in c.execute(f"select distinct host from gw where ts>=? and gateway in ({','.join('?' * len(gws))})", (t0, *gws))} if gws else set()
    seen |= {h for (h,) in c.execute("select distinct llm from gw where ts>=? and gateway='router' and host='local' and pp_tps is not null", (t0,))}
    return sorted(h for h in seen if isinstance(h, str) and isinstance(hosts.get(h), dict) and card_of(h, hosts) is None)


def stage_report(c, t0, conf=None, hosts=None):
    """Weekly: the learned median of each judged stage next to its documented E, to update stage_expect.json from (never from one run)."""
    conf = conf or stage_conf()
    if not conf:
        return []
    if hosts is None:
        try:
            hosts = json.load(open(GW_MASTER)).get("hosts", {})
        except (OSError, ValueError, AttributeError):
            hosts = {}
    names = {st["id"]: st for st in conf["stages"] if isinstance(st, dict) and st.get("check") == "telemetry" and st.get("id")}
    lines = []
    groups = c.execute("select stage, grp, count(*) from stage_samples where ts>=? and excluded='' group by 1, 2 order by 1, 2", (t0,)).fetchall()
    for stage, grp, n in groups:
        vals = [v for (v,) in c.execute("select value from stage_samples where stage=? and grp=? and ts>=? and excluded=''", (stage, grp, t0))]
        st = names.get(stage, {"id": stage})
        rate = st.get("metric") == "rate"
        doc = st.get("e")
        if doc is None:
            learned = meta_get(c, f"stage_e:{stage}:{grp}")
            ref = f"learned E {fmt_v(float(learned), rate)}" if learned is not None else "still learning"
        else:
            ref = f"documented E {fmt_v(float(doc), rate)}"
        lines.append(f"  {stage} {grp}: median {fmt_v(statistics.median(vals), rate)} (n={n}), {ref}")
    nocard = unknown_card_hosts(c, t0, conf, hosts if isinstance(hosts, dict) else {})
    if nocard:
        lines.append(f"  not judged, card unknown (add \"card\" to the host in ops/gateways.json): {', '.join(nocard)}")
    return ["\n⏱️ Stage times (clean samples) vs expected:"] + lines if lines else []


# ---------------- reports ----------------
def pct(values, p):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]


def fmt_s(x):
    return "-" if x is None else (f"{x:.0f} s" if x < 120 else f"{x / 60:.1f} min")


def stack_lines(c, name, t0):
    rows = c.execute("select source, seconds, tools, tool_errors, failed, empty, session from turns where stack=? and ts>=? and " + PERSON,
                     (name, t0)).fetchall()
    wk = c.execute("select seconds, outcome from wakes where stack=? and ts>=?", (name, t0)).fetchall()
    # Hermes's background review/curator call the router as model "local-only" and retry 3 times when every home host is
    # off (a 503 "local model unavailable" each time, nobody waiting). Counted apart so they do not read as outages.
    er = c.execute("select provider, code, count(*) from errors where stack=? and ts>=? and model!=? group by 1,2 order by 3 desc",
                   (name, t0, BG_MODEL)).fetchall()
    bg = c.execute("select count(*) from errors where stack=? and ts>=? and model=?", (name, t0, BG_MODEL)).fetchone()[0]
    sub = c.execute("select count(*), sum(tasks), sum(failed + timeout + interrupted), sum(status='gone'), max(duration) "
                    "from delegations where stack=? and started>=?", (name, t0)).fetchone()
    if not rows and not wk and not er and not bg and not sub[0]:
        return None, {}
    secs = [r[1] for r in rows if not r[4]]
    src = {}
    for r in rows:
        src[SRC_LABEL.get(r[0], r[0] or "?")] = src.get(SRC_LABEL.get(r[0], r[0] or "?"), 0) + 1
    stats = {"turns": len(rows), "sessions": len({r[6] for r in rows}), "failed": sum(r[4] for r in rows),
             "empty": sum(r[5] for r in rows), "tool_errors": sum(r[3] for r in rows), "tools": sum(r[2] for r in rows),
             "p50": pct(secs, 50), "p95": pct(secs, 95),
             "wake_p50": pct([w[0] for w in wk if w[1] == "ok"], 50), "wakes": len(wk),
             "wake_bad": sum(1 for w in wk if w[1] in ("timeout", "no_memory")), "errors": er}
    lines = [f"• {name}: {stats['turns']} turns in {stats['sessions']} conversations ("
             + ", ".join(f"{k} {v}" for k, v in sorted(src.items())) + ")" if rows else f"• {name}: no turns"]
    if rows:
        lines.append(f"   reply p50 {fmt_s(stats['p50'])}, p95 {fmt_s(stats['p95'])}; tools {stats['tools']} "
                     f"({stats['tool_errors']} with error)")
    if stats["failed"] or stats["empty"]:
        lines.append(f"   ⚠️ {stats['failed']} failed, {stats['empty']} empty")
    if wk:
        lines.append(f"   wakes {stats['wakes']} (median {fmt_s(stats['wake_p50'])})"
                     + (f", ⚠️ {stats['wake_bad']} with a problem" if stats["wake_bad"] else ""))
    if er:
        lines.append("   API errors: " + ", ".join(f"{p} {code}×{n}" for p, code, n in er[:4]))
    if bg:
        lines.append(f"   background tasks without a home model: {bg} attempts (nobody was waiting; they retry by themselves)")
    dg = diag_window(c, name, t0, time.time())
    if dg["ctx_tokens_avg"] is not None:
        lines.append(f"   context {dg['ctx_tokens_avg']} tokens/call (max {dg['ctx_tokens_max'] or '-'}), provider cache "
                     f"{dg['cache_pct'] if dg['cache_pct'] is not None else '-'}%, {dg['compactions']} compactions, "
                     f"{dg['out_tokens']} out / {dg['reasoning_tokens']} reasoning tokens"
                     + (f", ~{dg['calls_per_turn']} model calls/turn" if dg["calls_per_turn"] is not None else "")
                     + (f", est. ${dg['cost_usd']:.2f}" if dg["cost_usd"] else ""))
    if sub[0]:
        lines.append(f"   subagents: {sub[0]} delegations, {sub[1] or 0} tasks, longest {fmt_s(sub[4])}"
                     + (f", ⚠️ {sub[2]} failed/timed out" if sub[2] else "") + (f", {sub[3]} cut by a stop" if sub[3] else ""))
    return "\n".join(lines), stats


REPORT_MAX_DAYS = 14


def report(c, stacks, kind, to_stdout):
    """The summary since the last one sent (the Docker host sends it in its awake window before suspending, at an irregular
    hour, so a fixed "last 24 h" would skip or repeat hours). The first report, or one after a long gap, covers 1 day (weekly: 7) up to
    REPORT_MAX_DAYS. The mark moves only after notify.send returned (sent, or kept in its outbox for a retry): a run stopped before that
    (SIGTERM) sends nothing and the next run covers the same span; one stopped between the send and the mark repeats that span once,
    never half of it."""
    days = 7 if kind == "weekly" else 1
    now = time.time()
    last = float(meta_get(c, f"last_report:{kind}", 0) or 0)
    t0 = last if now - REPORT_MAX_DAYS * 86400 < last < now else now - days * 86400
    hours = max(1, round((now - t0) / 3600))
    when = time.strftime("%d/%m %H:%M", time.localtime(t0))
    title = (f"📊 Weekly summary (since {when}, {hours} h)" if kind == "weekly" else f"📊 Summary since {when} ({hours} h)")
    out, all_stats = [title], {}
    for s in stacks:
        text, st = stack_lines(c, s["name"], t0)
        if int(meta_get(c, f"blind:{s['name']}", 0) or 0):
            text = (text + "\n" if text else "") + f"   ⚠️ {s['name']}: no data read (telemetry could not read this stack; the numbers may be incomplete)"
        if text:
            out.append(text)
            all_stats[s["name"]] = st
    h = c.execute("select min(mem_avail_mb), max(swap_used_mb), max(disk_pct) from host where ts>=?", (t0,)).fetchone()
    if h and h[0] is not None:
        out.append(f"• host: minimum free RAM {h[0]} MB, max swap {h[1]} MB, disk {h[2]}%")
    a = c.execute("select max(brains), avg(brains) from awake where ts>=?", (t0,)).fetchone()
    if a and a[0] is not None:
        out.append(f"• stacks awake at once: max {a[0]}, average {a[1]:.1f} (of {len(stacks)}; ~0.9 GB each)")
    out.extend(gateway_report(c, t0))
    out.extend(learning_report(stacks, t0))
    out.extend(energy_line(c, t0, now))
    out.extend(inactive_line(stacks, now))
    missing = [n for n, a in backup_ages(stacks).items() if a is None]
    if missing:
        out.append("• no backup: " + ", ".join(missing))
    if kind == "weekly":
        out.append("\n🔧 What to improve first (impact = times × people affected):")
        out.extend(ranking(c, stacks, t0) or ["  nothing stands out this week"])
        out.extend(stage_report(c, t0))
    if len(out) == 1:
        out.append("No activity.")
    text = "\n".join(out)
    if to_stdout:
        print(text)
    else:
        notify.send(text)                          # True = sent; False = kept in notify's outbox, which the next call retries
        meta_set(c, f"last_report:{kind}", now)    # either way this span is delivered: the next report starts here


def ops_env_value(key, default=""):
    """One KEY=VALUE of ops.env (the environment wins); quotes dropped."""
    if os.environ.get(key):
        return os.environ[key]
    try:
        for line in open(OPS_ENV):
            k, sep, v = line.partition("=")
            if sep and k.strip() == key and not k.lstrip().startswith("#"):
                return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return default


def sleep_saving(ts, t0, now, w_awake, w_asleep, gap=12 * 60):
    """(hours asleep, hours covered, kWh saved) of this host between t0 and now, from its 5-minute samples (a gap over `gap` s = asleep). Pure."""
    ts = [t for t in ts if t0 <= t <= now]
    if len(ts) < 2:
        return 0.0, 0.0, 0.0
    asleep = sum(b - a for a, b in zip(ts, ts[1:]) if b - a > gap) + (now - ts[-1] if now - ts[-1] > gap else 0)
    span = now - ts[0]
    return asleep / 3600, span / 3600, asleep / 3600 * (w_awake - w_asleep) / 1000


def energy_line(c, t0, now):
    """• the Docker host's sleep and the energy it saved (ENERGY_DOCKER_W="awake:asleep" in ops.env, estimates until measured with
    budgetai's meter method; ops/energy_report.py from the build machine adds the GPU host)."""
    w = ops_env_value("ENERGY_DOCKER_W", "")
    measured = bool(w)
    try:
        wa, ws = (float(x) for x in (w or "70:3").split(":", 1))
    except ValueError:
        wa, ws, measured = 70.0, 3.0, False
    ts = [r[0] for r in c.execute("select ts from host where ts>=? order by ts", (t0 - 900,))]
    h, span, kwh = sleep_saving(ts, t0, now, wa, ws)
    if span <= 0:
        return []
    return [f"• 💤 this host slept {h:.1f} h of {span:.0f} h ({100 * h / span:.0f} %): ~{kwh:.2f} kWh saved"
            + ("" if measured else f" (estimate at {wa:.0f}/{ws:.0f} W: measure it, aibridge/OBSERVABILITY.md 7.2)")]


def inactive_line(stacks, now, wake_dir=None, days=7):
    """• the stacks whose person has not written for `days` days (or never): alert, then archive (ARCHIVE_INACTIVE.md). ARCHIVE_EXEMPT in
    ops.env lists the stacks never flagged (the operator's own, business bots whose crons are their work)."""
    wake_dir = wake_dir or os.path.join(HERE, "wake")
    exempt = set(ops_env_value("ARCHIVE_EXEMPT", "").split())
    out = []
    for s in stacks:
        n = s["name"]
        if n in exempt:
            continue
        try:
            ts = json.load(open(os.path.join(wake_dir, f"{n}.state.json"))).get("human_ts")
        except (OSError, ValueError, AttributeError):
            ts = None
        if not isinstance(ts, (int, float)) or ts <= 0:
            out.append(f"{n} (no use on record)")
        elif now - ts >= days * 86400:
            out.append(f"{n} ({(now - ts) / 86400:.0f} days)")
    return [f"• {days}+ days without use: " + ", ".join(out) + " — archive by hand: ops/archive_stack.sh"] if out else []


def gateway_report(c, t0):
    """Per gateway: use, outcome, time, and what it means in practice (GPU vs CPU, share of all turn time)."""
    lines = []
    turn_total = c.execute("select sum(seconds) from turns where ts>=? and seconds is not null and " + PERSON, (t0,)).fetchone()[0] or 0
    for g, n, ok, fb, secs, p50 in c.execute(
            "select gateway, count(*), sum(ok), sum(fallback), sum(seconds), avg(seconds) from gw where ts>=? and %s group by 1" % GW_OK_ROW,
            (t0,)):
        if g == "router":
            routes = dict(c.execute("select host, count(*) from gw where gateway='router' and host is not null and ts>=? group by 1", (t0,)))
            lines.append(f"• router: {n} decisions: " + ", ".join(f"{label} {routes[r]}" for r, label in
                                                                   ROUTER_ROUTES.items() if routes.get(r)))
            if routes.get("none"):
                lines.append(f"   ⚠️ {routes['none']} turns with no model that answered")
            if routes.get("colgado"):
                lines.append(f"   ⚠️ {routes['colgado']} times a cloud model did not answer in 90 s and moved to the end of the list")
            for why, k in c.execute("select error, count(*) from gw where gateway='router' and host='rechazo' and ts>=? "
                                    "group by 1 order by 2 desc limit 3", (t0,)):
                lines.append(f"   ⚠️ refusal x{k}: {why}")
            continue
        if g == "content-guard":   # hits only (text that talked to the AI); the tool is in `host`, the patterns in `error`
            by = ", ".join(f"{h} {k}" for h, k in c.execute(
                "select host, count(*) from gw where gateway='content-guard' and ts>=? group by 1 order by 2 desc", (t0,)))
            lines.append(f"• content-guard: {n} warning(s) of text aimed at the AI ({by}); check whether any was a legitimate job ad")
            continue
        line = f"• gateway {g}: {n} calls, {ok} ok"
        if fb:
            line += f", {fb} on CPU for lack of a GPU"
        line += f", {fmt_s(secs)} in total"
        if turn_total:
            line += f" ({100 * (secs or 0) / turn_total:.0f}% of the time of all turns)"
        lines.append(line)
        if g == "tts":   # which voice engine answered: the HQ host (Chatterbox, host name ends in -hq), Piper hosts, or Edge (cloud)
            by = ", ".join(f"{h or 'edge (cloud)'} {k} (~{fmt_s(a)} each)" for h, k, a in c.execute(
                "select host, count(*), avg(seconds) from gw where gateway='tts' and ok=1 and ts>=? group by 1 order by 2 desc", (t0,)))
            lines.append(f"   answered: {by}")
            fell = c.execute("select count(*) from gw where gateway='tts' and ok=1 and ts>=? and down like '%-hq%'", (t0,)).fetchone()[0]
            if fell:
                lines.append(f"   ⚠️ {fell} reply(ies) fell back to another voice because the HQ host (Chatterbox) did not answer")
            if any(h is None for h, in c.execute("select host from gw where gateway='tts' and ok=1 and ts>=?", (t0,))):
                lines.append("   ⚠️ voice went through Edge (cloud): no home voice host answered")
        if g == "transcode":
            gpu = c.execute("select sum(seconds), sum(mb_in) from gw where gateway='transcode' and fallback=0 and ok=1 and ts>=?",
                            (t0,)).fetchone()
            cpu = c.execute("select sum(seconds), sum(mb_in) from gw where gateway='transcode' and fallback=1 and ok=1",
                            ()).fetchone()
            if gpu[0] and gpu[1] and cpu[0] and cpu[1]:
                saved = gpu[1] * (cpu[0] / cpu[1]) - gpu[0]   # same MB at the CPU's measured s/MB, minus what GPU took
                lines.append(f"   the GPU saved ~{fmt_s(max(saved, 0))} compared with doing it on CPU (measured with the real CPU cases)")
        for host, err, k in c.execute("select host, error, count(*) from gw where gateway=? and ok=0 and ts>=? and " + GW_OK_ROW + " group by 1,2",
                                      (g, t0)):
            lines.append(f"   ⚠️ {k} failures on {host or '?'}: {err}")
    for host, up, total in c.execute("select host, sum(up), count(*) from gwhost where ts>=? group by 1", (t0,)):
        lines.append(f"• host {host}: available {100 * up / total:.0f}% of the time")
    return lines


def ranking(c, stacks, t0):
    issues = {}

    def add(key, label, n, who):
        if n:
            e = issues.setdefault(key, {"label": label, "n": 0, "who": set()})
            e["n"] += n
            e["who"].add(who)
    for s in stacks:
        name = s["name"]
        r = c.execute("select sum(failed), sum(empty), sum(tool_errors), "
                      "sum(case when failed=0 and tools=0 and seconds>? then 1 else 0 end) from turns where stack=? and ts>=? and " + PERSON,
                      (SLOW_PLAIN_TURN_S, name, t0)).fetchone()
        add("failed", "failed turns or turns without an answer", r[0] or 0, name)
        add("empty", "empty replies", r[1] or 0, name)
        add("tool_errors", "tools that returned an error", r[2] or 0, name)
        add("slow", f"simple replies longer than {SLOW_PLAIN_TURN_S} s", r[3] or 0, name)
        for prov, code, n in c.execute("select provider, code, count(*) from errors where stack=? and ts>=? and model!=? "
                                       "group by 1,2", (name, t0, BG_MODEL)):
            add(f"api:{prov}:{code}", f"{code} errors from {prov}", n, name)
        for g, k in c.execute("select gateway, count(*) from gw where stack=? and ts>=? and (ok=0 or fallback=1) and " + GW_OK_ROW + " group by 1",
                              (name, t0)):
            add(f"gw:{g}", f"gateway {g} without its machine (failed or fell back to CPU)", k, name)
        w = c.execute("select sum(case when outcome in ('timeout','no_memory') then 1 else 0 end), "
                      "sum(case when outcome='ok' and seconds>30 then 1 else 0 end) from wakes where stack=? and ts>=?",
                      (name, t0)).fetchone()
        add("wake_bad", "wakes that failed (timeout or out of memory)", w[0] or 0, name)
        add("wake_slow", "wakes longer than 30 s", w[1] or 0, name)
    ranked = sorted(issues.values(), key=lambda e: e["n"] * len(e["who"]), reverse=True)
    return [f"  {i}. {e['label']}: {e['n']} ({', '.join(sorted(e['who']))})" for i, e in enumerate(ranked[:6], 1)]


def builds(c, days=14):
    """Per build (the image a stack booted): turns, failed and empty share, median seconds, stacks. Counts only, never text. The data for
    rolling out by build: a person keeps their build until their stack is updated, so builds are compared on real use."""
    t0 = time.time() - days * 86400
    rows = c.execute("select coalesce(image, '?'), stack, seconds, failed, empty from turns where ts>=? and " + PERSON, (t0,)).fetchall()
    by = {}
    for img, stack, secs, failed, empty in rows:
        b = by.setdefault(img, {"n": 0, "failed": 0, "empty": 0, "secs": [], "stacks": set()})
        b["n"] += 1; b["failed"] += bool(failed); b["empty"] += bool(empty); b["stacks"].add(stack)
        if isinstance(secs, (int, float)):
            b["secs"].append(secs)
    out = [f"builds, last {days} days (turns, failed, empty, median s, stacks):"]
    for img, b in sorted(by.items(), key=lambda kv: -kv[1]["n"]):
        sc = sorted(b["secs"]); med = sc[len(sc) // 2] if sc else 0
        out.append(f"  {img:12s} {b['n']:5d}  {100 * b['failed'] / b['n']:5.1f}%  {100 * b['empty'] / b['n']:5.1f}%  {med:6.1f}  {len(b['stacks'])}")
    return "\n".join(out if by else out + ["  no turns"])


def merge_intervals(spans):
    out = []
    for lo, hi in sorted(spans):
        if out and lo <= out[-1][1]:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return out


def subagent_cpu(c, stack, spans):
    """(CPU seconds, max brain MB) of the stack's `res` samples whose interval (ts - secs, ts] overlaps one of `spans` (merged first,
    so overlapping delegations are not counted twice). An UPPER bound: a sample counts whole, with every container of the stack and
    whatever else the stack did in that interval (the person's own turns included)."""
    cpu, peak, used = 0.0, None, set()
    for lo, hi in merge_intervals(spans):
        for rowid, cpu_s, role, mem in c.execute("select rowid, cpu_s, role, mem_mb from res where stack=? and ts>? and ts-coalesce(secs, 300)<?",
                                                 (stack, lo, hi)):
            if rowid in used:
                continue
            used.add(rowid)
            cpu += cpu_s or 0
            if role == "brain" and mem is not None:
                peak = mem if peak is None else max(peak, mem)
    return cpu, peak


def subagents_report(c, days=7, now=None):
    """Per stack: delegate_task delegations and tasks, median/max duration, failed share, children's model API calls, tool calls and
    tokens (when Hermes recorded them), and the CPU seconds of the stack over the subagents' intervals (an upper bound)."""
    now = now or time.time()
    t0 = now - days * 86400
    out = [f"🤖 Subagents (delegate_task), last {days} days"]
    stacks = [r[0] for r in c.execute("select distinct stack from delegations where started>=? order by 1", (t0,))]
    for st in stacks:
        rows = c.execute("select started, coalesce(ended, last_seen), duration, status, tasks, ok, failed, interrupted, timeout, running, "
                         "api_calls, tool_calls, tokens_in, tokens_out from delegations where stack=? and started>=?", (st, t0)).fetchall()
        durs = sorted(r[2] for r in rows if isinstance(r[2], (int, float)))
        tasks = sum(r[4] or 0 for r in rows)
        bad = sum((r[6] or 0) + (r[7] or 0) + (r[8] or 0) for r in rows)
        lost = sum((r[9] or 0) for r in rows if r[3] == "gone")
        now_running = sum((r[9] or 0) for r in rows if r[3] == "running")
        cpu, peak = subagent_cpu(c, st, [(r[0], r[1]) for r in rows if r[0] and r[1]])
        out.append(f"• {st}: {len(rows)} delegations, {tasks} tasks; duration median {fmt_s(durs[len(durs) // 2] if durs else None)}, "
                   f"max {fmt_s(durs[-1] if durs else None)}; failed {100 * bad / tasks if tasks else 0:.0f}%"
                   + (f", {lost} cut by a stop or a prune" if lost else "") + (f", {now_running} running now" if now_running else ""))
        out.append(f"   children: {sum(r[10] or 0 for r in rows)} model calls, {sum(r[11] or 0 for r in rows)} tool calls, "
                   f"{sum(r[12] or 0 for r in rows)} tokens in / {sum(r[13] or 0 for r in rows)} out")
        out.append(f"   CPU over their intervals: at most {cpu:.0f} CPU-s (upper bound: every container of the stack, whole 5-min samples)"
                   + (f"; brain RAM up to {peak:.0f} MB" if peak is not None else ""))
    if not stacks:
        out.append("No subagents.")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["collect", "report", "builds"])
    ap.add_argument("kind", nargs="?", default="daily", choices=["daily", "weekly", "subagents", "tools"])
    ap.add_argument("--print", action="store_true", help="report: print instead of sending")
    ap.add_argument("--days", type=int, default=7, help="report subagents|tools: how many days back (default 7)")
    a = ap.parse_args()
    stacks = json.load(open(STACKS))["stacks"]
    c = db()
    if a.cmd == "collect":
        collect(c, stacks)
    elif a.cmd == "builds":
        print(builds(c))
    elif a.kind == "subagents":
        text = subagents_report(c, max(1, min(a.days, 365)))
        print(text) if a.print else notify.send(text)
    elif a.kind == "tools":
        text = tools_report(c, max(1, min(a.days, 365)))
        print(text) if a.print else notify.send(text)
    else:
        report(c, stacks, a.kind, a.print)
        if a.kind == "daily" and dt.datetime.now().weekday() == 0 and not a.print:
            report(c, stacks, "weekly", False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
