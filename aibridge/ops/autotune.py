#!/usr/bin/env python3
"""autotune report: what each person's bot has switched on but does not use, and what that costs. Read-only.

  cd ~/aibridge && sudo -n python3 ops/autotune.py [--days 30] [--stack NAME ...] [--sleep-log PATH] [--json]
  (or, with nothing written on the host:  ssh HOST 'cd ~/aibridge && sudo -n python3 - --days 30' < ops/autotune.py)

Like a person who left a light on in a room nobody uses: per stack, every ENABLED thing next to its USE in the last N days and its
cost, with a recommendation. Nothing is changed: it only advises. Switching something off by itself is not built, and would need the person's choice.

Read per stack (the names come from ops/wake/stacks.json, so none is missed; root is needed for the stack files, they belong to root):
  persist/config.yaml       MCP servers (enabled, lazy), plugins.enabled, skills.disabled, deferred tools, fallback providers
  persist/state.db          (opened ?mode=ro) tool calls per tool, skill_view per skill NAME, gateway sub-commands named in terminal and
                            execute_code calls (only the command word is kept), person messages per day, and the newest system prompt's
                            <available_skills> block: the bytes each offered skill puts into EVERY turn
  persist/logs/agent.log*   MCP connection failures / parked servers, tools each server registered, cron runs delivered or silent,
                            plugin warnings
  persist/cron/jobs.json    each Hermes cron: schedule, state, runs, last status
  persist/.mcp-auto-disabled, persist/processes.json, workdir/jobs/*.json   servers parked at boot, background processes, watched jobs
  workdir/.paquetes.json + skill_packs.json + capabilities_index.md         packs on, their skills, and which command belongs to which skill
  workdir/.model-eval*.jsonl + gateways.json cloud_order                    listed models that never answered
  ~aibridge/.local/state/telemetry.db (ro)  wakes per reason (cron/telegram/web/always), person turns, wake seconds, RAM per container
  --sleep-log PATH          the host's sleep observer (one JSON line per minute: "motivos" kept awake by, "accion" alarm set by):
                            how many host wake-ups and awake minutes each Hermes cron and each stack's containers caused
Privacy: only names (tools, skills, crons, servers, packs, models) and counts leave this script; never message text, never a key.

Recommendation per row:
  AUTO    safe and reversible to switch off (pause a cron, a pack chosen long ago, park a failing MCP server): a candidate for the
          person's "automatico" mode; in "aconsejar" mode it is only advised
  ADVISE  probably unused, but switching it off changes what the person had or needs a human call (legacy packs, always-on, models),
          or a pack used at most RARE_USES times while costing RARE_TOKENS or more per turn
  KEEP    used, or new (enabled inside the window), or part of how the stack works
  INFO    shown for context (already paused, cost unknown)
Token figures are estimates: characters / 4, sent with every model call of a turn (prompt caching makes them cheaper, not free).
"""
import argparse, datetime as dt, glob, json, os, re, sqlite3, sys, time
from collections import Counter, defaultdict

ROOT = os.path.abspath(os.environ.get("AUTOTUNE_ROOT", os.getcwd()))
CHARS_PER_TOKEN = 4
TOOL_SCHEMA_TOKENS = 150          # rough size of one tool's schema in the tools list of every request
RARE_USES, RARE_TOKENS = 2, 100   # a pack used this few times while costing this many tokens per turn is worth a question
ORDER = {"AUTO": 0, "ADVISE": 1, "INFO": 2, "KEEP": 3}
INFRA_PLUGINS = ("aibridge-",)    # our own plugins: how the stack works, never a candidate
INFRA_CRONS = {"jobwatch"}        # polls /workdir/jobs while awake; the waker ignores it (never wakes a host)
# Crons whose work moved elsewhere: an enabled one duplicates that worker.
REPLACED_BY = {"subs_new.py": "the subtitle worker (moved off the stacks 2026-11-27)"}
PLUGIN_TOOL_PREFIX = {"homeassistant": "ha_"}
LOG_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)")
SKILL_LINE = re.compile(r"^\s*- ([A-Za-z0-9_.:-]+):")
NAMES_ONLY_LINE = re.compile(r"\[names only\]:\s*(.+)$")


# ---------------------------------------------------------------- small readers
def read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def read_json(path, default=None):
    t = read_text(path)
    if t is None:
        return default
    try:
        return json.loads(t)
    except ValueError:
        return default


def mini_yaml(text):
    """The block-style subset of YAML a Hermes config.yaml uses (mappings, lists of scalars or of mappings, inline [] {} and short
    inline lists). Used only when PyYAML is missing; multi-line strings are skipped, which is fine for the keys read here."""
    lines = []
    for raw in text.splitlines():
        s = raw.split(" #", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if s.strip():
            lines.append((len(s) - len(s.lstrip()), s.strip()))

    def scalar(v):
        v = v.strip()
        if v in ("[]",):
            return []
        if v in ("{}",):
            return {}
        if v.startswith("[") and v.endswith("]"):
            return [scalar(x) for x in v[1:-1].split(",") if x.strip()]
        if len(v) > 1 and v[0] == v[-1] and v[0] in "'\"":
            return v[1:-1]
        low = v.lower()
        if low in ("true", "false"):
            return low == "true"
        if low in ("null", "~", ""):
            return None
        try:
            return float(v) if "." in v else int(v)
        except ValueError:
            return v

    def block(i, ind):
        if i < len(lines) and lines[i][1].startswith("- "):
            out = []
            while i < len(lines) and lines[i][0] == ind and lines[i][1].startswith("- "):
                body = lines[i][1][2:]
                if re.match(r"^[\w.-]+:(\s|$)", body):          # a list item that is a mapping
                    k, _, v = body.partition(":")
                    item = {k.strip(): scalar(v)} if v.strip() else {}
                    i += 1
                    if not v.strip() and i < len(lines) and lines[i][0] > ind + 2:
                        item[k.strip()], i = block(i, lines[i][0])
                    while i < len(lines) and lines[i][0] == ind + 2 and not lines[i][1].startswith("- "):
                        sub, i = block(i, ind + 2)
                        item.update(sub if isinstance(sub, dict) else {})
                    out.append(item)
                else:
                    out.append(scalar(body))
                    i += 1
            return out, i
        out = {}
        while i < len(lines) and lines[i][0] == ind and not lines[i][1].startswith("- "):
            k, sep, v = lines[i][1].partition(":")
            if not sep:
                i += 1
                continue
            i += 1
            if v.strip() and v.strip() not in ("|", ">", "|-", ">-"):
                out[k.strip().strip("'\"")] = scalar(v)
            elif i < len(lines) and (lines[i][0] > ind or (lines[i][0] == ind and lines[i][1].startswith("- "))):
                out[k.strip().strip("'\"")], i = block(i, lines[i][0])
            else:
                out[k.strip().strip("'\"")] = None
        return out, i

    if not lines:
        return {}
    return block(0, lines[0][0])[0]


def load_config(path):
    text = read_text(path)
    if text is None:
        return None
    try:
        import yaml
        d = yaml.safe_load(text)
    except ImportError:
        d = mini_yaml(text)
    except Exception:            # a broken file: the regex-free fallback still gets most keys
        d = mini_yaml(text)
    return d if isinstance(d, dict) else {}


def dig(d, *keys, default=None):
    for k in keys:
        if not isinstance(d, dict):
            return default
        d = d.get(k)
    return default if d is None else d


def iso_ts(s):
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return (t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)).timestamp()
    except ValueError:
        return None


def day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else "?"


def tok(chars):
    return int(round((chars or 0) / CHARS_PER_TOKEN))


# ---------------------------------------------------------------- stacks
def stack_paths(root, s):
    name = s["name"]
    if s.get("persist_dir"):
        base = os.path.dirname(s["persist_dir"].rstrip("/"))
        persist, workdir, gw = s["persist_dir"], s.get("workdir") or os.path.join(base, "workdir"), os.path.join(base, "gateways", "gateways.json")
    elif s.get("brain") == "aibridge-hermes-agent":          # the first, main stack keeps the old layout
        persist, workdir = os.path.join(root, "hermes-config"), s.get("workdir") or os.path.join(root, "user1-workdir")
        gw = os.path.join(root, f"gateways-{name}", "gateways.json")
    else:
        base = os.path.join(root, "stacks", name)
        persist, workdir, gw = os.path.join(base, "persist"), s.get("workdir") or os.path.join(base, "workdir"), os.path.join(base, "gateways", "gateways.json")
    return {"persist": persist, "workdir": workdir, "gateways": gw}


def load_stacks(root):
    d = read_json(os.path.join(root, "ops", "wake", "stacks.json"))
    if not isinstance(d, dict) or not isinstance(d.get("stacks"), list):
        sys.exit("autotune: cannot read ops/wake/stacks.json (run from ~/aibridge, or set AUTOTUNE_ROOT)")
    return d["stacks"]


# ---------------------------------------------------------------- catalog: packs, skills, commands
def load_catalog(root):
    cat = read_json(os.path.join(root, "skill_packs.json"), {}) or {}
    skill_pack = {}
    for pname, p in (cat.get("packs") or {}).items():
        for sk in p.get("skills", []):
            skill_pack.setdefault(sk, []).append(pname)
    base = set(dig(cat, "base", "skills", default=[]))
    return cat, skill_pack, base


# English is the canonical gateway verb; the older names stay accepted (gateway.py VERB_EN, the same pairs)
OLDER_VERBS = {"desktop": "escritorio", "place": "lugar", "machine": "maquina", "notice": "aviso", "notices": "avisos", "tasks": "tareas",
               "map": "mapa", "data": "dato", "services": "servicios", "download": "bajar", "links": "enlaces", "idle": "ocio",
               "channel": "canal", "electricity": "electricidad", "vehicles": "vehiculos", "models": "modelos", "background": "fondo"}


def load_command_map(root):
    """command -> skill from capabilities_index.md lines `- intent -> `cmd ...; cmd2` | skill`. Commands are `gateway X` or a bare tool word."""
    out = {}
    for line in (read_text(os.path.join(root, "capabilities_index.md")) or "").splitlines():
        m = re.match(r"^- .*?->\s*`([^`]+)`\s*(?:\|\s*([\w-]+))?", line)
        if not m or not m.group(2):
            continue
        for part in re.split(r";", m.group(1)):
            part = part.strip()
            g = re.match(r"^gateway\s+([a-z][\w-]*)", part)
            w = re.match(r"^([a-z][a-z0-9]*(?:-[a-z0-9]+)+|[a-z]{4,})\b", part)
            if g:
                out.setdefault(f"gateway {g.group(1)}", m.group(2))
            elif w and w.group(1) not in ("gateway", "never", "only", "else", "same", "find"):
                out.setdefault(w.group(1), m.group(2))
    for en, old in OLDER_VERBS.items():          # a bot's history still has the older (Spanish) verb names: the same skill
        if f"gateway {en}" in out:
            out.setdefault(f"gateway {old}", out[f"gateway {en}"])
    return out


# ---------------------------------------------------------------- state.db
def read_state(path, since, commands):
    rep = {"ok": False, "tools": Counter(), "skill_views": Counter(), "skill_manage": Counter(), "commands": Counter(),
           "person_msgs": 0, "person_days": 0, "sessions": Counter(), "prompt_chars": 0, "skills_index": {}, "caps_index_chars": 0,
           "prompt_at": None}
    if not os.path.exists(path):
        return rep
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return rep
    try:
        cur = con.cursor()
        for name, n in cur.execute("SELECT tool_name, COUNT(*) FROM messages WHERE role='tool' AND timestamp>=? GROUP BY tool_name", (since,)):
            if name:
                rep["tools"][name] = n
        cmd_res = [(c, re.compile(r"(?<![\w/.-])" + re.escape(c).replace(r"\ ", r"\s+") + r"(?![\w-])")) for c in commands]
        for (calls,) in cur.execute("SELECT tool_calls FROM messages WHERE role='assistant' AND timestamp>=? AND tool_calls IS NOT NULL "
                                    "AND tool_calls!='' AND tool_calls!='[]'", (since,)):
            try:
                tcs = json.loads(calls)
            except ValueError:
                continue
            for tc in tcs if isinstance(tcs, list) else []:
                fn = (tc or {}).get("function") or {}
                fname, args = fn.get("name"), fn.get("arguments")
                try:
                    a = json.loads(args) if isinstance(args, str) else (args or {})
                except ValueError:
                    a = {}
                if not isinstance(a, dict):
                    continue
                if fname in ("skill_view", "skill_manage") and isinstance(a.get("name"), str):
                    rep["skill_views" if fname == "skill_view" else "skill_manage"][a["name"].split("/")[-1][:60]] += 1
                elif fname in ("terminal", "execute_code"):
                    code = a.get("command") or a.get("code") or ""
                    if isinstance(code, str):
                        for c, rx in cmd_res:      # only the command word is kept, never the text around it
                            if rx.search(code):
                                rep["commands"][c] += 1
        days = set()
        for (ts,) in cur.execute("SELECT timestamp FROM messages WHERE role='user' AND timestamp>=?", (since,)):
            rep["person_msgs"] += 1
            days.add(day(ts))
        rep["person_days"] = len(days)
        for src, n in cur.execute("SELECT source, COUNT(*) FROM sessions WHERE started_at>=? GROUP BY source", (since,)):
            rep["sessions"][src or "?"] = n
        row = None
        try:
            row = cur.execute("SELECT s.started_at, p.prompt FROM sessions s JOIN system_prompts p ON p.hash=s.system_prompt_hash "
                              "ORDER BY s.started_at DESC LIMIT 1").fetchone()
        except sqlite3.Error:
            pass
        if not row:
            row = cur.execute("SELECT started_at, system_prompt FROM sessions WHERE system_prompt IS NOT NULL AND system_prompt!='' "
                              "ORDER BY started_at DESC LIMIT 1").fetchone()
        if row and row[1]:
            rep["prompt_at"], prompt = row[0], row[1]
            rep["prompt_chars"] = len(prompt)
            rep["skills_index"] = skills_index(prompt)
            rep["caps_index_chars"] = caps_index_chars(prompt)
        rep["ok"] = True
    except sqlite3.Error as e:
        rep["error"] = str(e)[:120]
    finally:
        con.close()
    return rep


def skills_index(prompt):
    """skill name -> characters of its line in the <available_skills> block (what it costs in every turn). A "[names only]: a, b" line
    (patches/skills_index_lean.py, Hermes's focus mode) costs each name its own length plus the ", " after it."""
    a, b = prompt.find("<available_skills>"), prompt.find("</available_skills>")
    if a < 0 or b < a:
        return {}
    out = {}
    for line in prompt[a:b].splitlines():
        m = SKILL_LINE.match(line)
        if m:
            out[m.group(1)] = len(line) + 1
            continue
        n = NAMES_ONLY_LINE.search(line)
        if n:
            for name in filter(None, (x.strip() for x in n.group(1).split(","))):
                out.setdefault(name, len(name) + 2)
    return out


def caps_index_chars(prompt):
    a = prompt.find("## Capabilities index")
    if a < 0:
        return 0
    m = re.search(r"^## (?!#)", prompt[a + 3:], re.M)
    return (m.start() + 3) if m else len(prompt) - a


# ---------------------------------------------------------------- agent.log
def read_agent_logs(logdir, since):
    rep = {"mcp_fail": Counter(), "mcp_parked": Counter(), "mcp_tools": {}, "cron": defaultdict(Counter), "plugin_warn": Counter(),
           "first": None, "lines": 0}
    files = sorted(glob.glob(os.path.join(logdir, "agent.log*")), key=lambda p: os.path.getmtime(p))
    since_s = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(since))
    for p in files:
        try:
            fh = open(p, "rb")
        except OSError:
            continue
        with fh:
            for raw in fh:
                line = raw.decode("utf-8", "replace")
                m = LOG_TS.match(line)
                if not m or m.group(1) < since_s:
                    continue
                rep["lines"] += 1
                if rep["first"] is None or m.group(1) < rep["first"]:
                    rep["first"] = m.group(1)
                if "mcp_tool" in line:
                    f = re.search(r"Failed to connect to MCP server '([^']+)'", line)
                    if f:
                        rep["mcp_fail"][f.group(1)] += 1
                    f = re.search(r"MCP server '([^']+)' failed initial connection.*parking", line)
                    if f:
                        rep["mcp_parked"][f.group(1)] += 1
                    f = re.search(r"MCP server '([^']+)' \(\w+\): registered (\d+) tool", line)
                    if f:
                        rep["mcp_tools"][f.group(1)] = int(f.group(2))
                elif "cron.scheduler" in line:
                    f = re.search(r"Job '([^']+)'(?: \([^)]*\))?:? ?(.*)$", line)
                    if f:
                        what = f.group(2)
                        kind = ("delivered" if "delivered to" in what else "silent" if "SILENT" in what or "silent run" in what
                                else "skipped" if "already running" in what else "failed" if re.search(r"fail|error", what, re.I) else None)
                        if kind:
                            rep["cron"][f.group(1)][kind] += 1
                elif "WARNING" in line and ("plugin" in line.lower() or "tools_config" in line):
                    f = re.search(r"(?:plugin|platform) '([^']+)'", line, re.I)
                    if f:
                        rep["plugin_warn"][f.group(1)] += 1
    return rep


# ---------------------------------------------------------------- telemetry + sleep log
def read_telemetry(path, since):
    rep = {"ok": False, "wakes": defaultdict(Counter), "wake_secs": defaultdict(list), "turns": Counter(), "gw": defaultdict(Counter),
           "mem": defaultdict(dict), "first_wake": None}
    if not path or not os.path.exists(path):
        return rep
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        c = con.cursor()
        for stack, reason, outcome, secs in c.execute("SELECT stack, reason, outcome, seconds FROM wakes WHERE ts>=?", (since,)):
            rep["wakes"][stack][(reason or "?") if outcome == "ok" else f"{reason or '?'}:{outcome}"] += 1
            if outcome == "ok" and secs:
                rep["wake_secs"][stack].append(secs)
        for stack, kind, n in c.execute("SELECT stack, kind, COUNT(*) FROM turns WHERE ts>=? GROUP BY stack, kind", (since,)):
            rep["turns"][(stack, kind or "?")] = n
        for stack, g, n in c.execute("SELECT stack, gateway, COUNT(*) FROM gw WHERE ts>=? GROUP BY stack, gateway", (since,)):
            rep["gw"][stack][g or "?"] = n
        for stack, role, avg, peak in c.execute("SELECT stack, role, AVG(mem_mb), MAX(peak_mb) FROM res WHERE ts>=? GROUP BY stack, role", (since,)):
            rep["mem"][stack][role] = (round(avg or 0), round(peak or 0))
        r = c.execute("SELECT MIN(ts) FROM wakes").fetchone()
        rep["first_wake"] = r[0] if r else None
        rep["ok"] = True
        con.close()
    except sqlite3.Error as e:
        rep["error"] = str(e)[:120]
    return rep


def read_sleep_log(path, since):
    """Host sleep observer: per 'stack:job' cron the alarms it set (host wake-ups) and the minutes it kept the host awake; per container
    the minutes a 'cerebro' (brain/web up) reason named it."""
    rep = {"ok": False, "alarms": Counter(), "awake_min": Counter(), "containers_min": Counter(), "minutes": 0, "sleeps": 0, "first": None}
    if not path or not os.path.exists(path):
        return rep
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            t = d.get("t") or 0
            if t < since:
                continue
            rep["minutes"] += 1
            rep["first"] = rep["first"] or t
            for m in d.get("motivos") or []:
                kind, _, rest = str(m).partition(":")
                if kind == "cron":
                    for job in re.findall(r"([\w.-]+:[\w.-]+)", rest):
                        rep["awake_min"][job] += 1
                elif kind == "cerebro":
                    for c in rest.split():
                        rep["containers_min"][c] += 1
            acc = str(d.get("accion") or "")
            if acc.startswith("duerme"):
                rep["sleeps"] += 1
                m = re.search(r"por (cron|timer):([\w.,:-]+)", acc)
                if m and m.group(1) == "cron":
                    for job in m.group(2).split(","):
                        rep["alarms"][job] += 1
                elif m:
                    rep["alarms"]["timer:" + m.group(2)] += 1
    rep["ok"] = True
    return rep


def read_eval(workdir, since):
    """model -> Counter(ok, fail, quota) from the router's evaluation log (metadata only)."""
    out = defaultdict(Counter)
    for p in (os.path.join(workdir, ".model-eval.1.jsonl"), os.path.join(workdir, ".model-eval.jsonl")):
        try:
            fh = open(p, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict) or "feedback" in e or not e.get("model") or (e.get("ts") or 0) < since:
                    continue
                r = str(e.get("result") or "")
                out[e["model"]]["ok" if r == "ok" else "quota" if "429" in r else "fail"] += 1
                if e.get("mode") != "vision":
                    out[""]["chat"] += 1          # chat calls seen at all: without them the model rows would mean nothing
    return out


# ---------------------------------------------------------------- analysis
def row(item, kind, uses, cost, rec, why, since=None, **extra):
    return {"item": item, "kind": kind, "since": since, "uses": uses, "cost": cost, "rec": rec, "why": why, **extra}


def analyse_stack(s, root, days, now, cat, skill_pack, base_skills, cmd_map, tel, sleep):
    since = now - days * 86400
    paths = stack_paths(root, s)
    name, persist, workdir = s["name"], paths["persist"], paths["workdir"]
    cfg = load_config(os.path.join(persist, "config.yaml"))
    st = read_state(os.path.join(persist, "state.db"), since, list(cmd_map))
    logs = read_agent_logs(os.path.join(persist, "logs"), since)
    gws = read_json(paths["gateways"], {}) or {}
    items = []
    turns = tel["turns"].get((name, "person")) if tel["ok"] else None
    if turns is None:
        turns = st["person_msgs"]
    per_day = turns / days
    summary = {"readable": cfg is not None or st["ok"], "person_turns": turns, "turns_per_day": round(per_day, 1),
               "active_days": st["person_days"], "prompt_tokens": tok(st["prompt_chars"]),
               "skills_index_tokens": tok(sum(st["skills_index"].values())), "skills_offered": len(st["skills_index"]),
               "caps_index_tokens": tok(st["caps_index_chars"]), "prompt_seen": day(st["prompt_at"]),
               "wakes": dict(tel["wakes"].get(name, {})), "log_from": logs["first"],
               "wake_avg_s": round(sum(tel["wake_secs"][name]) / len(tel["wake_secs"][name]), 1) if tel["wake_secs"].get(name) else None,
               "brain_mb": (tel["mem"].get(name) or {}).get("brain", (None,))[0]}
    if cfg is None and not st["ok"]:
        return {"summary": summary, "items": [row("stack files", "stack", None, None, "INFO", f"nothing readable under {persist} (run as root?)")]}
    cfg = cfg or {}
    index = st["skills_index"]

    def skill_uses(sk):
        return st["skill_views"].get(sk, 0) + sum(n for c, n in st["commands"].items() if cmd_map.get(c) == sk)

    # --- packs
    choice = read_json(os.path.join(workdir, ".paquetes.json"))
    chosen = set(choice["packs"]) if isinstance(choice, dict) and isinstance(choice.get("packs"), list) else None
    chosen_at = choice.get("ts") if isinstance(choice, dict) else None
    ren = cat.get("renamed") or {}
    chosen = {ren.get(p, p) for p in chosen} if chosen is not None else None
    for pname, p in (cat.get("packs") or {}).items():
        gk = p.get("gateway_config")
        if gk and not any(isinstance(gws.get(k), dict) for k in (gk if isinstance(gk, list) else [gk])):
            continue
        on = chosen is None or pname in chosen
        if not on:
            continue
        own = [sk for sk in p.get("skills", []) if sk not in base_skills]
        offered = [sk for sk in own if sk in index]
        chars = sum(index[sk] for sk in offered)
        uses = sum(skill_uses(sk) for sk in own)
        used = sorted((sk for sk in own if skill_uses(sk)), key=lambda k: -skill_uses(k))
        cost = f"{tok(chars)} tok/turn ({len(offered)} skills)" + (f", ~{tok(chars) * turns // 1000}k tok in {days} d" if turns else "")
        if uses and uses <= RARE_USES and tok(chars) >= RARE_TOKENS and not (chosen_at and chosen_at > since):
            rec, why = "ADVISE", f"rarely used ({uses}x: {', '.join(used[:3])}) for {tok(chars)} tok in every turn"
        elif uses:
            rec, why = "KEEP", "used: " + ", ".join(f"{sk} {skill_uses(sk)}" for sk in used[:4])
        elif chosen is None:
            rec, why = "ADVISE", "on because nobody chose packs yet (legacy: all on); never used in the window"
        elif chosen_at and chosen_at > since:
            rec, why = "KEEP", f"chosen {day(chosen_at)}, inside the window: too new to judge"
        elif not offered:
            rec, why = "INFO", "on, unused, but none of its skills is in the prompt (costs nothing per turn)"
        else:
            rec, why = "AUTO", "chosen, never used in the window: `paquetes off` is reversible (`paquetes on`)"
        items.append(row(pname, "pack", uses, cost, rec, why, since=day(chosen_at) if chosen_at else None, tokens=tok(chars)))

    # --- individual skills outside packs and base (agent-made or bundled): offered in every turn
    loose = [sk for sk in index if sk not in skill_pack and sk not in base_skills]
    unused = sorted((sk for sk in loose if not skill_uses(sk)), key=lambda k: -index[k])
    if unused:
        chars = sum(index[k] for k in unused)
        items.append(row(f"{len(unused)} skills outside packs", "skills", 0, f"{tok(chars)} tok/turn", "ADVISE",
                         "never loaded in the window; a skills.disabled entry each (reversible). Biggest: "
                         + ", ".join(f"{k} {tok(index[k])}" for k in unused[:8]), tokens=tok(chars), names=unused))
    used_loose = [sk for sk in loose if skill_uses(sk)]
    summary["loose_used"] = used_loose
    for sk in sorted(used_loose, key=lambda k: -skill_uses(k))[:10]:
        items.append(row(sk, "skill", skill_uses(sk), f"{tok(index[sk])} tok/turn", "KEEP", "outside packs, used"))

    # --- MCP servers
    auto_parked = set((read_text(os.path.join(persist, ".mcp-auto-disabled")) or "").split())
    for srv, conf in (dig(cfg, "mcp_servers", default={}) or {}).items():
        conf = conf if isinstance(conf, dict) else {}
        enabled = conf.get("enabled", True) is not False
        pre = "mcp__" + re.sub(r"[^\w]", "_", srv) + "__"
        calls = sum(n for t, n in st["tools"].items() if t.startswith(pre) or t.startswith("mcp_" + srv))
        fails, parked = logs["mcp_fail"].get(srv, 0), logs["mcp_parked"].get(srv, 0)
        ntools = logs["mcp_tools"].get(srv)
        cost = (f"{ntools} tool schemas (~{ntools * TOOL_SCHEMA_TOKENS // 1000}k tok/turn when connected)" if ntools else "tools unknown") + \
               (f"; {fails} failed connects, parked {parked}x" if fails or parked else "")
        state = ("enabled" if enabled else "disabled") + (", lazy" if conf.get("lazy") else "") + (", parked at boot" if srv in auto_parked else "")
        if calls:
            rec, why = "KEEP", f"{state}; called {calls}x"
        elif not enabled:
            rec, why = "INFO", f"{state}; no calls"
        elif fails or parked:
            rec, why = "AUTO", f"{state}; never called, its host refused every connect: park it (enabled: false), reversible"
        else:
            rec, why = "ADVISE", f"{state}; never called in the window"
        items.append(row(f"mcp {srv}", "mcp", calls, cost, rec, why, failures=fails, parked=parked))

    # --- plugins
    for pl in dig(cfg, "plugins", "enabled", default=[]) or []:
        if any(str(pl).startswith(x) for x in INFRA_PLUGINS):
            continue
        prefix = PLUGIN_TOOL_PREFIX.get(pl, f"{pl}_")
        calls = sum(n for t, n in st["tools"].items() if t.startswith(prefix))
        warns = logs["plugin_warn"].get(pl, 0)
        rec = "KEEP" if calls else "ADVISE"
        items.append(row(f"plugin {pl}", "plugin", calls, f"{warns} config warnings" if warns else "load at every boot", rec,
                         f"called {calls}x" if calls else "enabled, no tool call in the window" + (" and misconfigured" if warns else "")))

    # --- tools: deferred ones never called; the busiest
    never = [t for t in (dig(cfg, "tools", "tool_search", "defer", default=[]) or []) if not st["tools"].get(t)]
    top = ", ".join(f"{t} {n}" for t, n in st["tools"].most_common(6))
    items.append(row("tool calls", "tools", sum(st["tools"].values()), f"{len(st['tools'])} distinct tools", "INFO",
                     (f"top: {top}" if top else "no tool calls") + (f"; deferred never called: {', '.join(never)}" if never else "")))

    # --- crons
    jobs = read_json(os.path.join(persist, "cron", "jobs.json"))
    jobs = jobs.get("jobs", []) if isinstance(jobs, dict) else jobs if isinstance(jobs, list) else []
    for j in jobs:
        if not isinstance(j, dict):
            continue
        jn = j.get("name") or j.get("id") or "?"
        enabled = j.get("enabled", True) is not False and j.get("state") != "paused"
        runs = logs["cron"].get(jn) or logs["cron"].get(j.get("id") or "") or Counter()
        key = f"{name}:{jn}"
        alarms, awake = sleep["alarms"].get(key, 0), sleep["awake_min"].get(key, 0)
        sched = j.get("schedule_display") or dig(j, "schedule", "display", default="?")
        cost = f"{alarms} host wake-ups, {awake} min host kept awake" if (alarms or awake) else "no host wake-up seen"
        runs_s = ", ".join(f"{k} {v}" for k, v in runs.items()) or "no run in the log window"
        dup = REPLACED_BY.get(j.get("script") or "")
        last = iso_ts(j.get("last_run_at"))
        if not enabled:
            rec, why = "INFO", f"paused since {day(iso_ts(j.get('paused_at')))}; {sched}; " + runs_s
        elif jn in INFRA_CRONS:
            rec, why = "KEEP", f"{sched}; part of how the stack works (the waker ignores it)"
        elif dup:
            rec, why = "AUTO", f"{sched}; duplicates {dup}: pause it (reversible)"
        elif (j.get("failure_streak") or 0) >= 3:
            rec, why = "AUTO", f"{sched}; failing {j['failure_streak']} runs in a row: pause it (reversible)"
        elif (alarms or awake) and not runs.get("delivered"):
            rec, why = "AUTO", f"{sched}; wakes the host and delivered nothing in the window: pause it (reversible)"
        elif not last or last < since:
            rec, why = "ADVISE", f"{sched}; enabled but no run since {day(last) if last else 'ever'}"
        else:
            rec, why = "KEEP", f"{sched}; " + runs_s
        items.append(row(f"cron {jn}", "cron", (j.get("repeat") or {}).get("completed"), cost, rec, why,
                         since=day(iso_ts(j.get("created_at"))), alarms=alarms, awake_min=awake))

    # --- stack flags: always-on, warm, ocio, voice, desktops/places
    containers = [c for c in [s.get("brain"), s.get("front")] + list(s.get("web") or []) if c]
    held = max((sleep["containers_min"].get(c, 0) for c in containers), default=0)
    wk = tel["wakes"].get(name, {})
    if s.get("always"):
        rec = "ADVISE" if per_day < 2 else "KEEP"
        items.append(row("always-on", "flag", turns, f"brain ~{summary['brain_mb'] or s.get('est_brain_mb')} MB 24 h"
                         + (f"; its containers kept the host awake {held // 60} h {held % 60} min" if held else ""), rec,
                         f"{per_day:.1f} person turns/day; on-demand wakes in ~{summary['wake_avg_s'] or '?'} s" if rec == "ADVISE"
                         else f"{per_day:.1f} person turns/day"))
    if s.get("warm"):
        rec = "ADVISE" if per_day < 1 else "KEEP"
        items.append(row("warm", "flag", turns, f"~{s.get('est_brain_mb', '?')} MB kept ready", rec, f"{per_day:.1f} person turns/day"))
    if s.get("ocio"):
        n = st["commands"].get("gateway ocio", 0) + st["commands"].get("gateway idle", 0) + (tel["gw"].get(name, {}).get("ocio", 0))
        items.append(row("ocio (idle-time work)", "flag", n, "idle-time slots", "KEEP" if n else "ADVISE",
                         f"{n} idle-time calls" if n else "turned on, no idle-time work queued in the window"))
    voice = [c for c in s.get("web") or [] if "voice" in c]
    if voice:
        tts = st["tools"].get("text_to_speech", 0) + st["commands"].get("gateway speak", 0) + tel["gw"].get(name, {}).get("tts", 0)
        vmem = (tel["mem"].get(name) or {}).get("voice", (None,))[0]
        items.append(row("voice (tts + voice proxy)", "flag", tts, f"voice container ~{vmem} MB while the web is up" if vmem else "voice container with the web",
                         "KEEP" if tts else "INFO", f"{tts} spoken replies" if tts else "no spoken reply in the window (realtime calls not measured)"))
    places = [e.get("name") for e in gws.get("escritorios") or [] if isinstance(e, dict)] + list((gws.get("lugares") or {}).keys())
    if places or isinstance(gws.get("escritorio"), dict):
        n = sum(st["commands"].get(c, 0) for c in ("gateway escritorio", "gateway lugar", "gateway maquina", "gateway desktop", "gateway place", "gateway machine"))
        items.append(row("desktop/place " + (", ".join(p for p in places if p) or "escritorio"), "flag", n, "a GPU-host place kept assigned",
                         "KEEP" if n else "ADVISE", f"{n} desktop/place commands" if n else "assigned, never opened in the window"))

    # --- models in the router's order that never answered
    order = gws.get("cloud_order") or []
    ev = read_eval(workdir, since)
    if order and not ev.get("", {}).get("chat"):
        items.append(row("cloud_order", "model", None, f"{len(order)} models listed", "INFO",
                         "no chat call in the router's evaluation log in the window: model use not measured here"))
    elif order:
        never = []
        for m in order:
            c = ev.get(m, Counter())
            tried = c["fail"] + c["quota"]
            if c["ok"]:
                continue
            if tried:
                items.append(row(f"model {m}", "model", 0, f"{tried} failed tries", "ADVISE",
                                 "in cloud_order, every try failed: each one is a retry before the next model"))
            else:
                never.append(m)
        if never:
            items.append(row(f"{len(never)} models never reached", "model", 0, "none (fallbacks)", "INFO",
                             "in cloud_order after models that answered: " + ", ".join(never), names=never))
    fb = cfg.get("fallback_providers") or []
    if fb:
        items.append(row("hermes fallback_providers", "model", None, f"{len(fb)} providers", "INFO", "used only when the router fails"))

    # --- background left registered
    procs = read_json(os.path.join(persist, "processes.json"))
    if isinstance(procs, list) and procs:
        items.append(row("processes.json", "background", len(procs), "keeps the stack awake while alive", "INFO", f"{len(procs)} registered"))
    old = [p for p in glob.glob(os.path.join(workdir, "jobs", "*.json")) if os.path.getmtime(p) < since]
    if old:
        items.append(row("watched jobs", "background", len(old), "jobwatch reads them every 5 min", "ADVISE",
                         f"{len(old)} job files older than {days} d in workdir/jobs"))

    items.sort(key=lambda r: (ORDER.get(r["rec"], 9), -(r.get("tokens") or 0)))
    summary["wake_reasons"] = dict(wk)
    return {"summary": summary, "items": items}


def catalog_gap(stacks):
    """Skills outside every pack that most stacks offer and none used: the catalog's job (put them in a pack, or retire them), not
    each person's."""
    offered, used, n = Counter(), set(), 0
    for st in stacks.values():
        rows = st.get("items") or []
        if not st.get("summary", {}).get("skills_offered"):
            continue
        n += 1
        used.update(st["summary"].get("loose_used") or [])
        for r in rows:
            if r["kind"] == "skills":
                offered.update(r.get("names") or [])
    common = sorted((k for k, c in offered.items() if c * 2 >= n and k not in used), key=lambda k: (-offered[k], k)) if n else []
    return {"stacks_seen": n, "unused_everywhere": {k: offered[k] for k in common}}


def host_section(tel, sleep, days):
    cron_wakes = {s: c.get("cron", 0) for s, c in tel["wakes"].items() if c.get("cron")}
    return {"stack_wakes_by_cron": cron_wakes, "sleep_log": sleep["ok"], "host_sleeps": sleep["sleeps"],
            "alarms_by": dict(sleep["alarms"].most_common()), "awake_min_by_cron": dict(sleep["awake_min"].most_common()),
            "telemetry_from": day(tel.get("first_wake")), "sleep_log_from": day(sleep.get("first"))}


# ---------------------------------------------------------------- output
def text_report(rep):
    out = [f"autotune report, last {rep['days']} days (read-only), {time.strftime('%Y-%m-%d %H:%M', time.localtime(rep['generated']))}",
           "AUTO = safe reversible off candidate, ADVISE = ask the person, KEEP = used/new/needed, INFO = context. tok = chars/4.", ""]
    for name, st in rep["stacks"].items():
        s = st["summary"]
        out.append(f"=== {name}: {s['person_turns']} person turns ({s['turns_per_day']}/day, {s['active_days']} active days); "
                   f"prompt ~{s['prompt_tokens']} tok, skills index ~{s['skills_index_tokens']} tok ({s['skills_offered']} skills), "
                   f"capabilities index ~{s['caps_index_tokens']} tok (prompt of {s['prompt_seen']}); wakes {s.get('wake_reasons') or {}}; "
                   f"wake avg {s['wake_avg_s'] or '?'} s; brain ~{s['brain_mb'] or '?'} MB")
        for r in st["items"]:
            out.append(f"  {r['rec']:6s} {r['item'][:40]:40s} {r['kind']:10s} uses {str(r['uses'] if r['uses'] is not None else '-'):>5s}  "
                       f"{(r['cost'] or '-')[:60]:60s} {r['why']}" + (f" [since {r['since']}]" if r.get("since") else ""))
        out.append("")
    h = rep["host"]
    out.append("=== host")
    out.append(f"  stack wakes caused by Hermes crons (telemetry since {h['telemetry_from']}): {h['stack_wakes_by_cron'] or 'none'}")
    if h["sleep_log"]:
        out.append(f"  host sleeps {h['host_sleeps']} (sleep log since {h['sleep_log_from']}); alarm set by: "
                   + ", ".join(f"{k} {v}" for k, v in list(h["alarms_by"].items())[:10]))
        out.append("  minutes a Hermes cron kept the host awake: " + (", ".join(f"{k} {v}" for k, v in h["awake_min_by_cron"].items()) or "none"))
    else:
        out.append("  no sleep log given (--sleep-log PATH): host wake-ups per cron not counted")
    gap = h.get("skills_outside_packs") or {}
    if gap.get("unused_everywhere"):
        out.append(f"  skills in no pack, offered on at least half of the {gap['stacks_seen']} stacks and never loaded anywhere "
                   "(catalog: put them in a pack or retire them): " + ", ".join(f"{k} ({v})" for k, v in gap["unused_everywhere"].items()))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--stack", nargs="+", metavar="NAME", help="only these stacks")
    ap.add_argument("--telemetry", default=os.environ.get("AUTOTUNE_TELEMETRY_DB") or os.path.join(os.path.dirname(ROOT), ".local", "state", "telemetry.db"))
    ap.add_argument("--sleep-log", default=os.environ.get("AUTOTUNE_SLEEP_LOG"))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    now = time.time()
    since = now - a.days * 86400
    cat, skill_pack, base = load_catalog(ROOT)
    cmd_map = load_command_map(ROOT)
    tel = read_telemetry(a.telemetry, since)
    sleep = read_sleep_log(a.sleep_log, since)
    rep = {"generated": now, "days": a.days, "stacks": {}, "telemetry": tel["ok"], "host": host_section(tel, sleep, a.days)}
    for s in load_stacks(ROOT):
        if a.stack and s["name"] not in a.stack:
            continue
        rep["stacks"][s["name"]] = analyse_stack(s, ROOT, a.days, now, cat, skill_pack, base, cmd_map, tel, sleep)
    rep["host"]["skills_outside_packs"] = catalog_gap(rep["stacks"])
    print(json.dumps(rep, indent=1, default=str) if a.json else text_report(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
