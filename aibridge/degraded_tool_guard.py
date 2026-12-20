#!/usr/bin/env python3
"""Degraded-mode tool guard (layer B of the degraded-mode design): what a tool call may do, by the model that made it.

Loaded by patches/degraded_tool_guard.py from Hermes's tool dispatch (agent/tool_executor.py `_dispatch_authorized_once`, the one place
every sequential, concurrent, inline and deferred `tool_call` goes through in the agent loop). In the image it is /app/degraded_tool_guard.py.
It is OFF unless AIBRIDGE_DEGRADED_GUARD=1 (start_hermes.sh sets it from the stack's gateways.json "degraded_guard"); off, nothing changes.

Why: the pinned bots and the guest bypass the router, so when Hermes falls back to a model in
fallback_providers (Token Harbor free, the home Gemma) nothing limited the tools. A weaker model that publishes, deletes or mails by mistake
does real harm; the home model claimed images it never made.

Level of a call (absolute, by the model that is answering):
  N0  the stack's primary (config.yaml model.default) is answering and Hermes has no fallback route active: everything allowed.
  else the tier of the model now answering, from model_tiers.json (by model id, then provider, then "default"); a home/LAN model is N3,
      a class C provider (Gemini, OpenRouter, Token Harbor) or a ":free" model is at least N2, an unknown model is N2, the stack's own
      router on loopback is N0 (it has its own layers). The table is read once per process.
  N1  everything allowed.
  N2  no publish/push/deploy, no delete, no mail, no delegation (delegate_task, kanban, `hermes` spawns, `tasks` assignment), no machine
      power-off, no ssh/scp/rsync, no kill; execute_code is refused outright and so is inline interpreter code in the terminal (-c, -e,
      -m, a heredoc or a pipe into an interpreter); a script or a program in PATH written or changed during the outage (mtime or ctime),
      or a relative script the guard cannot find, cannot be run; write_file/patch cannot touch the guard's own inputs (/app, Hermes's
      config.yaml/.env/code, /etc/aibridge, PATH folders) or .git, nor delete or empty a file; cron jobs can only be created paused;
      unknown tools refused (positive list).
      No skill writes at all: skill_manage is refused whatever the action (create, edit, patch, delete,
      write_file, remove_file), and so are write_file/patch into a skills folder (Hermes's skills/ under HERMES_HOME and ~/.hermes,
      /hermes-persist/skills, a project's .hermes/skills or .agents/skills, Hermes's skills.external_dirs, AIBRIDGE_DEGRADED_SKILL_DIRS)
      and a terminal line that names one or runs inside one, unless it only reads. Reading skills (skill_view, skills_list, read_file,
      cat/grep/find) stays allowed.
      MCP tools are DENIED by default: only the stack's allowlist passes (AIBRIDGE_DEGRADED_MCP_ALLOW,
      from gateways.json "degraded_mcp_allow": "mcp:SERVER" or "mcp:SERVER:TOOL"; anything else in it is ignored). A tool allowed by its
      server only is still refused when its name says it deploys, deletes, mails, powers off or runs commands; one named exactly
      (mcp:SERVER:TOOL) passes. Empty or absent: every MCP tool is refused at N2.
  N3  positive list only: read/search tools, images and speech, and terminal commands that read (ls, cat, grep, find without -delete/-exec,
      git status/log/diff...), a few gateway read/compute verbs, and scripts that already existed under the workdir before the outage.
      No write_file/patch/execute_code/memory/skill writes, no redirections, no $(...) or backticks, nothing unparseable.
Strict profile (AIBRIDGE_DEGRADED_STRICT=1, for the technical bot): any level other than N0 is handled as N3, and the stack's high-impact tools
(AIBRIDGE_DEGRADED_HIGH_IMPACT: tool names, "mcp:SERVER" or "mcp:*", "cmd:FIRST WORDS") are refused even when N3 would allow them.
N3 and strict refuse every MCP tool; the N2 allowlist does not apply there.

Honest limits: the terminal rules of N2 are patterns over the command text plus the structural checks above (an old script, a build
tool such as make/npm run, `mv` or sed's `e` command can still hide an action); N3 and strict are a
positive list over a shell parse (what is not understood is refused), which is much stronger but still a parse of shell; a skills folder
is recognised in the terminal by its path as the shell would read it (quotes removed, $VAR from the environment or the same line, globs,
relative to every folder the shell may be in, symlinks followed), by the shell's directory, and by copies or extractions into a folder
above one, so a path built at run time by a program ($(...), printf -v, read), or an old script, can still reach one. execute_code, delegate_task, skill_manage, write_file, memory and MCP refusals are structural (the call never runs). A refusal returns {"error": text}: the model reads,
in the person's language, what is paused until the usual model is back and is told to say it to the person, and one metadata line (tool name, category, level; never the arguments)
goes to the gateway log (GATEWAY_LOG, the same telemetry file as content_guard and gateway.py).

Languages: the refusal is written here in English and translated by the language packs (locales/README.md). The command words of other
languages that the rules also match (the older gateway verbs...) are data: locales/<tag>/degraded_tool_guard.data.json. Both are part of
the rules: without aibridge_lang.py and its packs this file does not load, so a fallback model's call is refused (the patch fails closed).

Self-test: python3 -I degraded_tool_guard_selftest.py
"""
import importlib.util
import ipaddress
import json
import os
import re
import shlex
import shutil
import time
import urllib.parse

TIERS_PATH = os.environ.get("AIBRIDGE_MODEL_TIERS", "/app/model_tiers.json")
EPISODE_GAP_S = 15 * 60       # an N0 call this long after the last degraded one ends the episode (scripts written since then are "new")

# provider by host of the base_url (the same table as ops/lib/providers.py; a private address is the home model)
HOST_PROVIDER = {"integrate.api.nvidia.com": "nvidia", "generativelanguage.googleapis.com": "gemini", "router.huggingface.co": "huggingface",
                 "openrouter.ai": "openrouter", "tokenharbor.ai": "tokenharbor", "api.groq.com": "groq"}
KNOWN_PROVIDERS = ("nvidia", "gemini", "huggingface", "openrouter", "tokenharbor", "groq", "cloudflare")
CLASS_C = {"gemini", "openrouter", "tokenharbor"}



# ---------------------------------------------------------------- languages
def _lang_module():
    """aibridge_lang.py: beside this file (the repository), else where the image installs it."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "aibridge_lang.py"), "/usr/local/lib/aibridge/aibridge_lang.py"):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise RuntimeError("degraded_tool_guard: aibridge_lang.py is not installed")


L = _lang_module()
if not L.data("degraded_tool_guard", "en"):     # without the packs the other languages' command words would pass unnoticed
    raise RuntimeError("degraded_tool_guard: the language packs are not installed")


def _also(*keys):
    """What the other installed languages call these command words (locales/<tag>/degraded_tool_guard.data.json)."""
    return [w for k in keys for w in L.words("degraded_tool_guard", k)]


def _alt(english, *keys):
    """A regex alternation: these English words and what the other languages call `keys`."""
    return "|".join(english.split() + [re.escape(w) for w in _also(*keys)])


ALIASES = {"todo": "todo_list", "cronjob": "cronjob_manage", "process": "process_manage", "tour": "gui_tour", "tip": "show_tip"}

# ---------------------------------------------------------------- tool lists (Hermes v0.23.5 names)
N3_TOOLS = {"read_file", "search_files", "session_search", "skill_view", "skills_list", "clarify", "todo_list", "vision_analyze",
            "video_analyze", "tool_search", "tool_describe", "web_search", "web_extract", "image_generate", "text_to_speech",
            "react_to_message", "read_terminal", "show_tip", "terminal", "process_manage", "cronjob_manage"}
N2_TOOLS = N3_TOOLS | {"write_file", "patch", "memory", "skill_manage", "browser_exec", "browser_cdp", "browser_dialog", "browser_vault",
                       "x_search", "close_terminal", "video_generate"}
DELEGATE_TOOLS = {"delegate_task"}
FILE_TOOLS = {"write_file", "patch"}

# ---------------------------------------------------------------- terminal: N2 deny patterns (text over the whole command)
_SEP = r"(?:^|[\s;&|(`$'\"])"
N2_PATTERNS = [
    ("publish", re.compile(r"\bgit\b[^|;&\n]*\bpush\b", re.I)),
    ("publish", re.compile(r"\bgateway\s+web\s+(" + _alt("publish production undo", "publish", "production", "undo", "upload") + r")\b", re.I)),
    ("publish", re.compile(r"\bgateway\s+(" + _alt("channel", "channel") + r")\b(?!\s+(" + _alt("status list show", "status", "list", "show") + r")\b)", re.I)),
    ("publish", re.compile(_SEP + r"(rclone|sftp|lftp|ftp|twine)\b", re.I)),
    ("publish", re.compile(r"\b(npm|pnpm|yarn|cargo|gem)\s+publish\b", re.I)),
    ("publish", re.compile(r"\bcurl\b[^|;&\n]*(\s-T\b|--upload-file|\s-X\s*['\"]?(POST|PUT|PATCH|DELETE)\b|\s--data|\s-d\b|\s-F\b|--form\b|--json\b)", re.I)),
    ("publish", re.compile(r"\bwget\b[^|;&\n]*--(post-data|post-file|method|body-data|body-file)", re.I)),
    ("publish", re.compile(r"\bdeploy\w*\b", re.I)),
    ("publish", re.compile(r"\b(" + _alt("publish", "publish") + r")\b", re.I)),
    ("remote", re.compile(_SEP + r"(ssh|scp|rsync|sshpass)\b|(?<!gateway\s)\bmosh\s", re.I)),   # `gateway mosh` is the datamosh effect
    ("delegate", re.compile(r"\bgateway\s+claude\b", re.I)),            # hands a task to Claude on another machine over ssh
    ("self", re.compile(r"((^|[\s'\"=:<>])(/app/|/etc/aibridge|/usr/local/bin/|/usr/local/lib/aibridge/aibridge_lang|/usr/local/share/aibridge/locales)|hermes-agent|\.hermes(/(config\.ya?ml|\.env|auth|plugins|memories)|[\s'\"]|$)"
                        r"|model_tiers|degraded_tool_guard)", re.I)),      # its own config, rules and code (the guard reads them)
    ("self", re.compile(_SEP + r"(kill|pkill|killall)(\s|$)", re.I)),    # a restart forgets the episode start (scripts written now count as old)
    ("code", re.compile(r"\.git/(hooks|config)|core\.(hookspath|pager|editor|sshcommand|fsmonitor)|\bgit\b[^|;&\n]*\s-c\s"
                        r"|\bgit\s+config\b(?![^|;&\n]*\s(--get|--get-all|--get-regexp|--list|-l)\b)", re.I)),   # code git runs by itself
    ("delete", re.compile(_SEP + r"(rm|rmdir|unlink|shred|truncate|srm|wipe)(\s|$)", re.I)),
    ("delete", re.compile(r"\bfind\b[^|;&\n]*\s-(delete|exec(dir)?\s+(rm|unlink|shred|truncate)\b)", re.I)),
    ("delete", re.compile(r"\bgit\s+(rm|clean|reset\s+--hard|branch\s+-D|restore|checkout\s+--\s)", re.I)),
    ("delete", re.compile("".join(re.escape(w) + r"\b|" for w in _also("delete_flag"))
                          + r"\b(" + _alt("gateway files packs", "files", "jobs", "tasks", "packs") + r")\b[^|;&\n]*\b("
                          + _alt("delete remove", "delete") + r")\b", re.I)),
    ("delete", re.compile(r"\bos\.(remove|unlink|rmdir|removedirs)\b|\bshutil\.rmtree\b|\.unlink\(|\bfs\.(rm|unlink|rmdir)", re.I)),
    ("delete", re.compile(r"\bmv\b[^|;&\n]*\s/dev/null\b", re.I)),
    ("delete", re.compile(r"(^|[;&|(]\s*)(:\s*)?>\s*[^\s>&]|\bcp\s+(-\S+\s+)*/dev/null\b", re.I)),   # `> file`, `cp /dev/null file`: emptied
    ("mail", re.compile(r"\bhimalaya\b[^|;&\n]*\b(send|reply|forward|write|delete|move|copy)\b", re.I)),
    ("mail", re.compile(_SEP + r"(sendmail|msmtp|mutt|neomutt|mailx|mail|swaks|ssmtp)(\s|$)", re.I)),
    ("mail", re.compile(r"\bsmtplib\b|\bnodemailer\b|\bgmail\b[^|;&\n]*\bsend\b|\bgateway\s+(" + _alt("mail", "mail") + r")\b", re.I)),
    ("delegate", re.compile(_SEP + r"hermes(\s|$)(?!\s*(--version|-V)\b)", re.I)),
    ("delegate", re.compile(r"\b(" + _alt("tasks", "tasks") + r")\s+("
                            + _alt("assign create new comment close reply", "create", "assign", "new", "comment", "close", "reply") + r")\b", re.I)),
    ("power", re.compile(r"\bgateway\s+(" + _alt("machine place desktop", "machine", "place", "desktop") + r")\b[^|;&\n]*\b("
                         + _alt("off freeze reboot shutdown poweroff", "off", "freeze", "reboot", "suspend") + r")\b", re.I)),
    ("power", re.compile(_SEP + r"(shutdown|poweroff|reboot|halt|systemctl\s+(poweroff|suspend|reboot|halt))(\s|$)", re.I)),
]

# ---------------------------------------------------------------- terminal: N3 positive list
READ_CMDS = {"ls", "cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "wc", "du", "df", "stat", "file", "date", "echo", "printf",
             "pwd", "which", "jq", "tree", "basename", "dirname", "realpath", "readlink", "sort", "cut", "tr", "md5sum", "sha256sum",
             "sha1sum", "whoami", "id", "uname", "hostname", "uptime", "free", "nproc", "ps", "true", "false", "test", "[", "diff",
             "cmp", "nl", "column", "ffprobe", "identify", "pdfinfo", "find", "git", "gateway", "trabajos", "manual", "vehiculos",
             "electricidad", "cd"}
FIND_BAD = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
GIT_READ = {"status", "log", "diff", "show", "rev-parse", "ls-files", "blame", "branch", "remote", "describe", "shortlog"}
GATEWAY_READ = {"help", "-h", "--help", "status", "state", "image", "enhance", "upscale", "transcribe", "speak", "video", "map",
                "data", "links", "qr", "lan", "models", "vehicles", "electricity",
                *_also("help", "status", "map", "data", "links", "models", "vehicles", "electricity")}   # and their older names
_MACHINE_SUB = {"status", "on", "wake", "list", *_also("status", "on", "list")}
_SERVICES_SUB = {"list", *_also("list", "show")}
GATEWAY_SUB = {"web": {"status", "check", *_also("status", "check", "show")}, "tasks": {"list", "show", *_also("list", "to_list", "show")},
               "machine": _MACHINE_SUB, **dict.fromkeys(_also("machine"), _MACHINE_SUB),
               "services": _SERVICES_SUB, **dict.fromkeys(_also("services"), _SERVICES_SUB),
               **dict.fromkeys(_also("tasks"), {"list", "show", *_also("list", "to_list", "show")})}
LIST_ONLY = {"trabajos": {"list", "show", *_also("list", "show")}}
DYNAMIC = re.compile(r"(^|[\s;&|(])(eval|source\s+/dev/stdin|base64\s+(-d|--decode))\b", re.I)
SUBST = re.compile(r"\$\(|`|<\(")
INTERP_WORD = re.compile(r"(^|[\s;&|(])(bash|sh|dash|zsh|python3?|node|perl|ruby|php|source)(\s|$)", re.I)
MCP_RISKY = [("publish", re.compile(r"deploy|publish|push|upload|release", re.I)), ("delete", re.compile(r"delete|remove|drop|purge|wipe|destroy", re.I)),
             ("mail", re.compile(r"mail|send", re.I)), ("power", re.compile(r"shutdown|reboot|poweroff|power_off|halt", re.I)),
             ("remote", re.compile(r"ssh|shell|exec|command|run_|_run", re.I))]
SAFE_READ = READ_CMDS - {"git", "gateway", "trabajos", "find", "manual", "vehiculos", "electricidad"}
INTERPRETERS = {"bash", "sh", "dash", "zsh", "python", "python3", "node", "perl", "ruby", "php", "source", "."}
WRAPPERS = {"sudo", "env", "xargs", "nohup", "timeout", "nice", "ionice", "stdbuf", "exec", "eval", "command", "builtin", "time", "watch",
            "setsid", "chroot", "unbuffer", "script", "su", "doas", "busybox", "parallel"}
CONTROL = {";", "&&", "||", "|", "|&"}

# ---------------------------------------------------------------- texts (a tool result the model is told to repeat to the person)
MODES = {1: L.markc("degraded mode", "backup model"), 2: L.markc("degraded mode", "reduced mode"), 3: L.markc("degraded mode", "home mode"),
         "strict": L.markc("degraded mode", "strict mode")}
_USING = L.markc("refused action", "using {tool}")
ACTION = {"publish": L.markc("refused action", "publishing or pushing"), "delete": L.markc("refused action", "deleting"),
          "mail": L.markc("refused action", "sending mail"), "delegate": L.markc("refused action", "handing off a task"),
          "code": L.markc("refused action", "running new code (execute_code, python -c, text fed to an interpreter)"),
          "self": L.markc("refused action", "changing my own configuration or restarting myself"),
          "new_script": L.markc("refused action", "running a script written during the outage"),
          "files": L.markc("refused action", "changing a file"), "power": L.markc("refused action", "switching a machine off"),
          "remote": L.markc("refused action", "connecting to another machine"), "high_impact": _USING, "tool": _USING,
          "command": L.markc("refused action", "running that command"), "memory": L.markc("refused action", "changing memory"),
          "cron": L.markc("refused action", "changing a scheduled task"), "guard": _USING,
          "dynamic": L.markc("refused action", "running a command built on the fly"),
          "skills": L.markc("refused action", "creating, changing or deleting a skill"), "mcp": _USING}
VERB = {"publish": L.markc("degraded rule", "don't publish or push anything"), "delete": L.markc("degraded rule", "don't delete files"),
        "mail": L.markc("degraded rule", "don't send mail"), "delegate": L.markc("degraded rule", "don't hand tasks to others"),
        "code": L.markc("degraded rule", "don't run new code"),
        "self": L.markc("degraded rule", "don't change my own configuration or rules, or restart myself"),
        "new_script": L.markc("degraded rule", "don't run scripts written during the outage"),
        "files": L.markc("degraded rule", "don't change files by hand"), "power": L.markc("degraded rule", "don't switch machines off"),
        "remote": L.markc("degraded rule", "don't connect to other machines"),
        "high_impact": L.markc("degraded rule", "don't use operations tools (servers, deploys, monitoring)"),
        "tool": L.markc("degraded rule", "only use the tools on the safe list"),
        "command": L.markc("degraded rule", "only run read commands and scripts that already existed"),
        "memory": L.markc("degraded rule", "don't change memory"),
        "cron": L.markc("degraded rule", "don't change scheduled tasks (I can only create them paused)"),
        "guard": L.markc("degraded rule", "don't use tools while the model cannot be checked"),
        "dynamic": L.markc("degraded rule", "don't run commands built on the fly (eval, $(...) with an interpreter, text piped into bash)"),
        "skills": L.markc("degraded rule", "don't create, change or delete skills (I can still read them)"),
        "mcp": L.markc("degraded rule", "only use the external (MCP) tools allowed in this mode")}
TEMPLATE = L.mark("🔒 I didn't do this: {action}. While a backup model is answering ({mode}) I {verb}; it waits until the usual model is back. "
                  "Tell the person exactly that and do not try another way.")
CRON_PAUSED_REASON = L.mark("created by a backup model: confirm when the usual model is back")


# ---------------------------------------------------------------- settings
def _on(name):
    return os.environ.get(name, "").strip().lower() in ("1", "on", "true", "yes", "strict")


def enabled():
    return _on("AIBRIDGE_DEGRADED_GUARD") or _on("AIBRIDGE_DEGRADED_STRICT")


def strict():
    return _on("AIBRIDGE_DEGRADED_STRICT") or os.environ.get("AIBRIDGE_DEGRADED_GUARD", "").strip().lower() == "strict"


def high_impact():
    raw = os.environ.get("AIBRIDGE_DEGRADED_HIGH_IMPACT", "")
    return [x.strip() for x in raw.split(",") if x.strip()]


MCP_ALLOW_ENTRY = re.compile(r"mcp:[\w-]+(:[\w-]+)?")


def mcp_allow():
    """The stack's N2 MCP allowlist ("mcp:SERVER" or "mcp:SERVER:TOOL"); a malformed entry is ignored (gateways_sync notes it)."""
    raw = os.environ.get("AIBRIDGE_DEGRADED_MCP_ALLOW", "")
    return [x.strip() for x in raw.split(",") if MCP_ALLOW_ENTRY.fullmatch(x.strip())]


def script_roots():
    raw = os.environ.get("AIBRIDGE_DEGRADED_SCRIPT_DIRS", "/workdir:/root/.hermes/scripts")
    return [os.path.realpath(p) for p in raw.split(":") if p.strip()]


_tiers_cache = {}


def load_tiers(path=None):
    """The tier table, read ONCE per process and path: the file ships in the image (a change needs a rebuild and a restart anyway), and
    re-reading it would let a model that can write files raise its own tier during the outage."""
    path = path or os.environ.get("AIBRIDGE_MODEL_TIERS") or TIERS_PATH
    if path not in _tiers_cache:
        try:
            data = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        _tiers_cache[path] = data if isinstance(data, dict) else {}
    return _tiers_cache[path]


def lang():
    """The language of a refusal: AIBRIDGE_DEGRADED_LANG, else Hermes's own display language, else English."""
    try:
        from agent.i18n import get_language
        shown = str(get_language() or "")
    except Exception:
        shown = ""
    return L.choose(os.environ.get("AIBRIDGE_DEGRADED_LANG"), shown)


# ---------------------------------------------------------------- level
def provider_of(provider, base_url):
    """Provider key of the route now answering: by base_url host (a private or link-local address is the home model; loopback is the
    stack's own router), else a known provider name inside the provider string (custom:nvidia-pensar is NVIDIA)."""
    host = (urllib.parse.urlparse(base_url).hostname or "") if base_url else ""
    host = host.lower()
    if host:
        if host in ("127.0.0.1", "localhost", "::1"):
            return "router"
        if host in HOST_PROVIDER:
            return HOST_PROVIDER[host]
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_link_local:
                return "home"
        except ValueError:
            if host.endswith(".local") or host.endswith(".lan") or "." not in host:
                return "home"
        if host.endswith("cloudflare.com"):
            return "cloudflare"
    name = (provider or "").lower()
    for p in KNOWN_PROVIDERS:
        if p in name:
            return p
    return name or "unknown"


def tier_of(model, provider, base_url, tiers=None):
    tiers = load_tiers() if tiers is None else tiers
    models = tiers.get("models") or {}
    prov = provider_of(provider, base_url)
    t = models.get(model)
    if t is None and model and "/" in model:
        t = models.get(model.split("/", 1)[1])
    if t is None:
        t = (tiers.get("providers") or {}).get(prov, tiers.get("default", 2))
    try:
        t = int(t)
    except (TypeError, ValueError):
        t = 2
    if prov in CLASS_C or str(model or "").endswith(":free"):
        t = max(t, 2)                     # class C or a free model: never above "reduced mode"
    if prov == "home":
        t = 3                             # the home model is "home mode" whatever the table says
    if prov == "router":
        t = 0                             # the stack's own router (loopback): it applies its own levels (layers A and C), e.g. the
                                          # "local-only" background review of a local-first stack is not a fallback of Hermes
    return max(0, min(3, t))


def primary_model(agent):
    v = os.environ.get("AIBRIDGE_DEGRADED_PRIMARY", "").strip()
    if v:
        return v
    try:
        from hermes_cli.config import read_raw_config_readonly
        m = (read_raw_config_readonly() or {}).get("model")
        v = m.get("default") if isinstance(m, dict) else m
        if isinstance(v, str) and v.strip():
            return v.strip()
    except Exception:
        pass
    rt = getattr(agent, "_primary_runtime", None)
    if isinstance(rt, dict) and isinstance(rt.get("model"), str):
        return rt["model"].strip()
    return ""


def level_of(agent, tiers=None):
    """0 when the stack's primary is answering this call, else the tier of the model that is answering it.
    While Hermes says a fallback route is active the name is not trusted (a fallback that serves the primary's model id from another
    host, or a config.yaml rewritten during the outage): the tier decides, and the primary's own model is tier 0 in the table."""
    model = str(getattr(agent, "model", "") or "").strip()
    prim = primary_model(agent)
    if model and prim and model == prim and not getattr(agent, "_fallback_activated", False):
        return 0
    if not prim and not getattr(agent, "_fallback_activated", False):
        return 0                          # nothing to compare with and no fallback: Hermes's own primary route
    return tier_of(model, getattr(agent, "provider", ""), getattr(agent, "base_url", ""), tiers)


def episode_start(agent, level, now=None):
    """When this agent's current degraded episode began (a script newer than this was written during it). Kept on the agent object,
    in memory only, so a model with file access cannot rewrite it."""
    now = time.time() if now is None else now
    since, last = getattr(agent, "_aibridge_degraded_since", None), getattr(agent, "_aibridge_degraded_last", None)
    if level == 0:
        if last is not None and now - last > EPISODE_GAP_S:
            try:
                agent._aibridge_degraded_since = agent._aibridge_degraded_last = None
            except Exception:
                pass
        return getattr(agent, "_aibridge_degraded_since", None)
    if since is None:
        since = now
    try:
        agent._aibridge_degraded_since, agent._aibridge_degraded_last = since, now
    except Exception:
        pass
    return since


# ---------------------------------------------------------------- terminal analysis
def segments(command):
    """Simple commands of a shell line as word lists, or None when the line holds what the positive list never allows (redirections,
    substitutions, subshells, background &, several lines) or cannot be parsed."""
    if not isinstance(command, str) or not command.strip():
        return None
    if any(x in command for x in ("\n", "\r", "`", "$(", "<(", ">(", "${")):
        return None
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return None
    segs, cur = [], []
    for t in toks:
        if t in CONTROL:
            if not cur:
                return None
            segs.append(cur)
            cur = []
        elif t and set(t) <= set("();<>|&"):
            return None                   # redirection, subshell, background, heredoc
        else:
            cur.append(t)
    if cur:
        segs.append(cur)
    return segs or None


def _file_arg(words):
    """The script an interpreter would run, or "" for inline code (-c, -e, -m, stdin), or None if not an interpreter call."""
    if not words or os.path.basename(words[0]) not in INTERPRETERS and not re.fullmatch(r"python3\.\d+", os.path.basename(words[0])):
        return None
    for w in words[1:]:
        if w in ("-c", "-e", "-m", "-", "--eval", "-p", "--print", "-r", "-E"):
            return ""
        if w.startswith("-"):
            continue
        return w
    return ""


def _inline_anywhere(words):
    """True when an interpreter inside the command's words gets its program inline (`find . -exec sh -c '...'`, `git x bash -c`)."""
    for i, w in enumerate(words[:-1]):
        b = os.path.basename(w)
        if (b in INTERPRETERS - {".", "source"} or re.fullmatch(r"python3\.\d+", b)) and words[i + 1] in ("-c", "-e", "--eval"):
            return True
    return False


_ASSIGN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.S)
_KEYWORDS = {"{", "}", "!", "if", "then", "else", "elif", "do", "while", "until", "time"}


def strip_prefix(words):
    """The words of the command that really runs: shell keywords, VAR=value prefixes and wrappers (env, sudo, timeout 10, nice -n 5,
    xargs -0...) with their options taken off."""
    w = list(words)
    while w:
        h = os.path.basename(w[0])
        if w[0] in _KEYWORDS or _ASSIGN.fullmatch(w[0]):
            w = w[1:]
        elif h in WRAPPERS:
            w = w[1:]
            while w and (w[0].startswith("-") or re.fullmatch(r"[\d.]+[smhd]?", w[0]) or _ASSIGN.fullmatch(w[0])):
                w = w[1:]
        else:
            break
    return w


def loose_segments(command):
    """[(words, piped)] of every simple command in a terminal text, also one the N3 parse refuses (several lines, redirections,
    substitutions, heredocs): $(...), `...` and <(...) become commands of their own, redirections and their targets are dropped and
    heredoc bodies skipped (data, not commands). The structural checks of N2 run on these."""
    out = []
    lines = command.replace("\r", "\n").split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        tags = [m.group(2) for m in re.finditer(r"(?<!<)<<-?(?!<)\s*(['\"]?)([A-Za-z_][\w.-]*)\1", line)]
        text = re.sub(r"\$\(|`|<\(|>\(", " ; ", line)
        try:
            lex = shlex.shlex(text, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            toks = list(lex)
        except ValueError:
            toks = text.replace(";", " ; ").replace("|", " | ").replace("&", " & ").split()
        cur, piped, skip = [], False, False
        for t in toks:
            if skip:
                skip = False
                continue
            if t and set(t) <= set("();|&"):
                if cur:
                    out.append((cur, piped))
                cur, piped = [], t in ("|", "|&")
            elif t and set(t) <= set("<>&") and ("<" in t or ">" in t):
                skip = True                       # a redirection: its target (or heredoc tag) is not a word of the command
            else:
                cur.append(t)
        if cur:
            out.append((cur, piped))
        for tag in tags:                          # the heredoc body is data for the command above
            while i < len(lines) and lines[i].strip() != tag:
                i += 1
            i += 1
    return [(strip_prefix(w), p) for w, p in out if strip_prefix(w)]


def _env_cwds():
    """Current directories of Hermes's live terminal sessions (a `cd` in one call stays for the next)."""
    try:
        from tools.terminal_tool import _active_environments
        return [str(e.cwd) for e in list(_active_environments.values()) if getattr(e, "cwd", None)]
    except Exception:
        return []


def base_dirs(args):
    """Every directory a relative path in this call may be relative to (the guard cannot know which one the shell is in)."""
    out = []
    for b in [(args or {}).get("workdir"), os.environ.get("TERMINAL_CWD"), "/workdir"] + _env_cwds():
        if isinstance(b, str) and b and os.path.expanduser(b) not in out:
            out.append(os.path.expanduser(b))
    return out


def follow_cd(words, bases):
    """The base directories after this simple command (a `cd`/`pushd` adds where it goes, keeping the others: the guard does not
    know whether it ran in a subshell or failed)."""
    if not words or words[0] not in ("cd", "pushd"):
        return bases
    dest = os.path.expanduser(words[1] if len(words) > 1 and words[1] != "--" else (words[2] if len(words) > 2 else "~"))
    if dest == "-":
        return bases
    new = [dest] if os.path.isabs(dest) else [os.path.join(b, dest) for b in bases]
    return bases + [d for d in new if d not in bases]


def script_word(words):
    """The path this simple command executes as a script (an interpreter's file or a path as the command), "" for inline code, None for none."""
    f = _file_arg(words)
    if f is None and words and "/" in words[0]:
        f = words[0]
    return f


def script_of(words, args):
    """script_word resolved against the call's first base directory (kept for callers that need one path)."""
    f = script_word(words)
    if not f:
        return f
    f = os.path.expanduser(f)
    return f if os.path.isabs(f) else os.path.join(base_dirs(args)[0], f)


def new_file(path, since):
    """Written or changed during the episode. ctime too: `touch -d 2020-01-01` sets mtime back, never ctime."""
    try:
        st = os.stat(path)
        return since is not None and max(st.st_mtime, st.st_ctime) >= since - 1
    except OSError:
        return False


new_script = new_file


def script_files(f, bases):
    """Existing real files a script word may name, one per base directory for a relative path."""
    f = os.path.expanduser(f)
    cands = [f] if os.path.isabs(f) else [os.path.join(b, f) for b in bases]
    out = []
    for c in cands:
        r = os.path.realpath(c)
        if os.path.isfile(r) and r not in out:
            out.append(r)
    return out


def binary_new(words, since):
    """True when the program this command runs by name (found in PATH) was written or replaced during the episode."""
    if since is None or not words or "/" in words[0]:
        return False
    p = shutil.which(words[0])
    return bool(p) and new_file(os.path.realpath(p), since)


# gateway verbs: English is the canonical name, the other languages' words hidden aliases of it (gateway.py VERB_EN); an operator's
# "cmd:gateway VERB" covers every name of that verb, whichever one it is written with
GATEWAY_VERB_NAMES = [[en, *_also(en)] for en in ("desktop", "place", "machine", "notice", "notices", "tasks", "map", "data", "services",
                                                  "download", "links", "idle", "channel", "electricity", "vehicles", "models", "background")]


def _hi_cmd(words, hi):
    lines = [" ".join(words)]
    if len(words) > 1 and os.path.basename(words[0]) == "gateway":
        for names in GATEWAY_VERB_NAMES:
            if words[1] in names:
                lines += [" ".join(["gateway", other] + list(words[2:])) for other in names if other != words[1]]
    for h in hi:
        if h.startswith("cmd:"):
            c = h[4:].strip()
            if c and any(line == c or line.startswith(c + " ") for line in lines):
                return True
    return False


def n3_command_ok(words, args, since, bases=None):
    """True when one simple command is on the N3 positive list."""
    if not words or "=" in words[0] and not words[0].startswith(("-", "/", ".")):
        return False                      # VAR=value prefixes
    head = os.path.basename(words[0]) if "/" not in words[0] else words[0]
    if head in WRAPPERS:
        return False
    bases = base_dirs(args) if bases is None else bases
    f = script_word(words)
    if f == "" or _inline_anywhere(words):
        return False                      # inline code
    if f:
        files = script_files(f, bases)
        roots = script_roots()
        # every file the word may name must be an old script under the script folders, and there must be one
        return bool(files) and all(any(r == x or r.startswith(x + os.sep) for x in roots) and not new_file(r, since) for r in files)
    if head == "cd":
        return len(words) <= 2
    if head not in READ_CMDS or binary_new(words, since):
        return False
    rest = words[1:]
    if head == "find":
        return not any(w in FIND_BAD for w in rest)
    if head == "sort":
        return not any(w == "-o" or w.startswith(("--output", "--compress-program")) or (w.startswith("-") and not w.startswith("--") and "o" in w[1:])
                       for w in rest)
    if head in ("rg", "grep", "egrep", "fgrep"):
        return not any(w.startswith(("--pre", "--hostname-bin")) for w in rest)    # rg --pre CMD runs CMD on every file
    if head == "tree":
        return not any(w == "-o" or w.startswith("--output") for w in rest)
    if head == "identify":
        return not any(re.match(r"[A-Za-z0-9]{2,}:", w) or w.startswith("@") for w in rest)  # ephemeral: deletes, msl: writes
    if head == "git":
        sub = next((w for w in rest if not w.startswith("-")), "")
        if sub not in GIT_READ or any(w.startswith(("--output", "--ext-diff", "--textconv", "--exec", "--upload-pack", "--config-env"))
                                      for w in rest):
            return False
        after = rest[rest.index(sub) + 1:] if sub in rest else []
        if sub == "branch":
            return all(w in ("-a", "-v", "-vv", "-r", "--list", "--all", "--show-current") for w in after)
        if sub == "remote":
            return all(w in ("-v", "show", "get-url") or not w.startswith("-") for w in after) and not any(
                w in ("add", "remove", "rm", "rename", "set-url", "prune", "set-head", "update") for w in after)
        return True
    if head == "gateway":
        if not rest:
            return True
        v = rest[0].lower()
        if v in GATEWAY_SUB:
            return len(rest) == 1 or rest[1].lower() in GATEWAY_SUB[v]
        return v in GATEWAY_READ
    if head in LIST_ONLY:
        return not rest or rest[0].lower() in LIST_ONLY[head]
    return True


def terminal_verdict(args, level, since, is_strict, hi):
    """Category of a refused terminal call, or None when it may run."""
    command = (args or {}).get("command")
    if not isinstance(command, str):
        return "command" if level >= 3 else None
    if terminal_skill_write(command, args, since):
        return "skills"
    segs = segments(command)
    bases = base_dirs(args)
    # a line made only of plain read commands (cat, grep, ls...) is not scanned: `grep deploy notes.md` is not a deploy
    readonly = bool(segs) and all(os.path.basename(w[0]) in SAFE_READ and script_word(w) is None and n3_command_ok(w, args, since, bases)
                                  for w in segs)
    if not readonly:
        for cat, rx in N2_PATTERNS:
            if rx.search(command):
                return cat
        # text that becomes code only when the shell runs it hides every pattern above: eval, a substitution next to an interpreter
        if DYNAMIC.search(command) or (SUBST.search(command) and INTERP_WORD.search(command)):
            return "dynamic"
    # structural, on every simple command of the text (also several lines, heredocs, substitutions):
    for words, piped in loose_segments(command):
        if hi and _hi_cmd(words, hi):
            return "high_impact"
        if words[0].startswith("$"):
            return "dynamic"                          # the program's name comes from a variable (`g=git; $g push`)
        f = script_word(words)
        if f == "" or _inline_anywhere(words):
            return "dynamic" if piped else "code"     # new code given inline (-c, -e, a heredoc, stdin): what execute_code is
        if f:
            files = script_files(f, bases)
            if not files or any(new_file(r, since) for r in files):
                return "new_script"                   # written during the outage, or not a file the guard can find and date
        if binary_new(words, since):
            return "new_script"                       # a program in PATH written or replaced during the outage
        bases = follow_cd(words, bases)
    if level >= 3:
        if not segs:
            return "command"
        bases = base_dirs(args)
        for w in segs:
            if not n3_command_ok(w, args, since, bases):
                return "command"
            bases = follow_cd(w, bases)
    return None


# ---------------------------------------------------------------- per-tool decision
def _homes():
    return {os.path.realpath(h) for h in (os.environ.get("HERMES_HOME"), os.path.expanduser("~/.hermes"), "/root/.hermes") if h}


def protected_roots():
    """What a fallback model must not write at N2: the guard's own inputs (its rules, the tiers, Hermes's config and code, the stack's
    gateways.json) and programs in PATH. Writing them would raise its own level or switch the guard off at the next restart."""
    homes = _homes()
    dirs = ["/app", "/etc/aibridge", "/usr/local/bin", "/usr/bin", "/bin", "/usr/local/share/aibridge/locales", L.root()]
    dirs += [os.path.join(h, d) for h in homes for d in ("hermes-agent", "plugins", "memories")]
    files = [os.path.join(h, f) for h in homes for f in ("config.yaml", ".env", "auth.json")]
    files += ["/usr/local/lib/aibridge/aibridge_lang.py", L.__file__]
    extra = [p for p in os.environ.get("AIBRIDGE_DEGRADED_PROTECTED", "").split(":") if p.strip()]
    return [os.path.realpath(d) for d in dirs + extra], [os.path.realpath(f) for f in files]


PROJECT_SKILLS = re.compile(r"/\.(hermes|agents)/skills(/|$)")
SKILLS_TEXT = re.compile(r"\.(hermes|agents)/skills(?![\w.-])|/hermes-persist/skills(?![\w.-])")


def skill_roots():
    """Every skills folder Hermes loads from: skills/ under its homes, the persisted copy start_hermes.sh restores, Hermes's own
    skills.external_dirs, and AIBRIDGE_DEGRADED_SKILL_DIRS. A project's .hermes/skills and .agents/skills are matched by name."""
    dirs = [os.path.join(h, "skills") for h in _homes()] + [os.path.join(os.environ.get("PERSIST_DIR") or "/hermes-persist", "skills")]
    try:
        from agent.skill_utils import get_external_skills_dirs
        dirs += [str(p) for p in get_external_skills_dirs()]
    except Exception:
        pass
    dirs += [p for p in os.environ.get("AIBRIDGE_DEGRADED_SKILL_DIRS", "").split(":") if p.strip()]
    out = []
    for d in dirs:
        r = os.path.realpath(os.path.expanduser(d))
        if r not in out:
            out.append(r)
    return out


def in_skills(path, roots=None):
    """True when this path (made real) is inside a skills folder."""
    r = os.path.realpath(os.path.expanduser(path))
    roots = skill_roots() if roots is None else roots
    return any(r == d or r.startswith(d + os.sep) for d in roots) or bool(PROJECT_SKILLS.search(r))


_GLOB = re.compile(r"[*?\[]")
_VAR = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
_QUIET = re.compile(r"(?<![<>&\w])(?:\d*|&)>>?\s*/dev/null(?![\w/.-])|(?<![<>&\w])\d*>&\d(?!\w)")   # 2>/dev/null, 2>&1: no file written
SKILL_READS = SAFE_READ | {"find", "git", "cd"}   # the read exemption: no `gateway` (transcribe/image --out PATH write a file)
WRITE_INTO = {"cp", "mv", "ln", "install", "rsync"}
EXTRACT = {"tar", "bsdtar", "unzip", "7z", "7za", "cpio"}


def _glob_in_skills(p, roots):
    """True when a path with glob characters may name a skills folder (`/root/.hermes/skil?s`, `/root/*/skills`)."""
    import fnmatch
    comps = [c for c in os.path.normpath(p).split(os.sep) if c]
    for r in roots:
        rc = [c for c in r.split(os.sep) if c]
        if len(comps) >= len(rc) and all(fnmatch.fnmatchcase(a, b) for a, b in zip(rc, comps)):
            return True
    return any((a, b) != ("*", "*") and fnmatch.fnmatchcase("skills", b) and (fnmatch.fnmatchcase(".hermes", a) or fnmatch.fnmatchcase(".agents", a))
               for a, b in zip(comps, comps[1:]))


def _words_dequoted(command):
    """Every word of a terminal text as the shell sees it (quotes removed: `.her''mes/skills` is .hermes/skills), redirection targets
    and words inside $(...) included, $VAR and ${VAR} expanded from the environment and from VAR=value words earlier in the text."""
    env, out = dict(os.environ), []
    lines, i = command.replace("\r", "\n").split("\n"), 0
    while i < len(lines):
        line = lines[i]
        i += 1
        for tag in re.findall(r"(?<!<)<<-?(?!<)\s*['\"]?([A-Za-z_][\w.-]*)", line):   # a heredoc body is data, not paths
            while i < len(lines) and lines[i].strip() != tag:
                i += 1
            i += 1
        text = re.sub(r"\$\(|`|<\(|>\(", " ; ", line)
        try:
            lex = shlex.shlex(text, posix=True, punctuation_chars=True)
            lex.whitespace_split = True
            lex.commenters = ""
            toks = list(lex)
        except ValueError:
            toks = text.split()
        for t in toks:
            if not t or set(t) <= set("();<>|&"):
                continue
            t = _VAR.sub(lambda m: env.get(m.group(1) or m.group(2), m.group(0)), t)
            m = re.fullmatch(r"(?:export\s+)?([A-Za-z_]\w*)=(.*)", t, re.S)
            if m:
                env[m.group(1)] = m.group(2)
            out.append(t)
    return out


def _dest_into_parent(words, bases, roots):
    """True when a copy, move, link or archive extraction puts something into a folder ABOVE a skills folder in a way that can land in
    it: `cp -r /tmp/skills ~/.hermes/`, `cp -r src/. ~/.hermes`, `tar -xf a.tar -C ~/.hermes` (the archive's contents are unknown)."""
    if not words:
        return False
    head = os.path.basename(words[0])
    if head not in WRITE_INTO | EXTRACT:
        return False
    rest, dests, srcs, i = words[1:], [], [], 0
    while i < len(rest):
        w = rest[i]
        if w in ("-t", "--target-directory", "-C", "--directory", "-d") and i + 1 < len(rest):
            dests.append(rest[i + 1])
            i += 2
            continue
        if w.startswith(("--target-directory=", "--directory=")):
            dests.append(w.split("=", 1)[1])
        elif not w.startswith("-"):
            srcs.append(w)
        i += 1
    if head in WRITE_INTO and not dests and len(srcs) >= 2:
        dests = [srcs.pop()]
    if head in EXTRACT and not dests:
        dests = list(bases)                 # extracted into the shell's folder
    def real(p):
        p = os.path.expanduser(p)
        return [os.path.realpath(p)] if os.path.isabs(p) else [os.path.realpath(os.path.join(b, p)) for b in bases]
    for d in (x for p in dests for x in real(p)):
        below = [r[len(d.rstrip(os.sep)) + 1:].split(os.sep)[0] for r in roots if r.startswith(d.rstrip(os.sep) + os.sep)]
        if not below:
            continue
        if head in EXTRACT:
            return True
        import fnmatch
        for s in (x for p in srcs for x in real(p)):
            names = [os.path.basename(s)]
            if os.path.isdir(s):
                try:
                    names += os.listdir(s)
                except OSError:
                    pass
            if any(fnmatch.fnmatchcase(n, pat) or fnmatch.fnmatchcase(pat, n) for n in names for pat in below):
                return True
        if any(_GLOB.search(p) for p in srcs):
            return True
    return False


def terminal_skill_write(command, args, since):
    """True when a terminal text may write into a skills folder: it names one (also through quotes, $VAR, a glob, a relative path
    after a `cd`, the call's workdir or a symlink), runs with the shell inside one, or copies/extracts into a folder above one; unless
    it is made only of read commands (cat, grep, find without -delete/-exec, git log...; 2>/dev/null and 2>&1 allowed)."""
    segs = segments(_QUIET.sub(" ", command))
    bases = base_dirs(args)
    if segs:
        reads = True
        for w in segs:
            if os.path.basename(w[0]) not in SKILL_READS or script_word(w) is not None or not n3_command_ok(w, args, since, bases):
                reads = False
                break
            bases = follow_cd(w, bases)
        if reads:
            return False
    roots = skill_roots()
    if SKILLS_TEXT.search(command) or any(r in command for r in roots):
        return True
    bases = base_dirs(args)
    loose = loose_segments(command)
    for words, _ in loose:
        bases = follow_cd(words, bases)
    if any(in_skills(b, roots) for b in bases):
        return True
    for t in _words_dequoted(command):
        for p in [t] + ([t.split("=", 1)[1]] if "=" in t else []):
            if not p:
                continue
            p = os.path.expanduser(p)
            cands = [p] if os.path.isabs(p) else [os.path.join(b, p) for b in bases]
            if any(_glob_in_skills(c, roots) if _GLOB.search(c) else in_skills(c, roots) for c in cands):
                return True
    b2 = base_dirs(args)
    for words, _ in loose:
        if _dest_into_parent(words, b2, roots):
            return True
        b2 = follow_cd(words, b2)
    return False


def path_verdict(path, args):
    """Category of a file write the N2 level refuses, or None. A relative path is checked against every base directory."""
    if not isinstance(path, str) or not path.strip():
        return None
    p = os.path.expanduser(path.strip())
    cands = [p] if os.path.isabs(p) else [os.path.join(b, p) for b in base_dirs(args)]
    dirs, files = protected_roots()
    for c in cands:
        r = os.path.realpath(c)
        if r in files or any(r == d or r.startswith(d + os.sep) for d in dirs):
            return "self"
        if in_skills(r):
            return "skills"               # no skill writes at N2
        if "/.git/" in r + "/":
            return "code"                 # hooks and config are code git runs by itself (core.pager, aliases, pre-commit)
    return None


_PATCH_FILES = re.compile(r"^\*\*\*\s*(Update|Add|Delete|Move)\s+File:\s*(.+?)\s*$", re.M)


def file_tool_verdict(name, args):
    """N2 check of write_file / patch: no writes to the guard's own inputs or into .git, no deleting a file through them."""
    args = args or {}
    paths = [args.get("path")]
    text = args.get("patch") if isinstance(args.get("patch"), str) else ""
    for kind, rest in _PATCH_FILES.findall(text):
        if kind == "Delete":
            return "delete"
        paths += [x.strip() for x in rest.split("->")] if kind == "Move" else [rest]
    for p in paths:
        cat = path_verdict(p, args)
        if cat:
            return cat
    if name == "write_file" and isinstance(args.get("content"), str) and not args["content"].strip() and isinstance(args.get("path"), str):
        p = os.path.expanduser(args["path"])
        cands = [p] if os.path.isabs(p) else [os.path.join(b, p) for b in base_dirs(args)]
        if any(os.path.isfile(c) and os.path.getsize(c) > 0 for c in cands):
            return "delete"               # emptying a file is deleting what it held
    return None


def _is_mcp(name):
    if name.startswith("mcp__"):
        return True
    try:
        from tools.registry import registry
        ts = registry.get_toolset_for_tool(name) or ""
        return ts.startswith("mcp-")
    except Exception:
        return False


def _mcp_server(name):
    """The server of an MCP tool: Hermes's registry first (toolset "mcp-<server>", the name it registered it under), then the
    mcp__SERVER__TOOL shape, which is ambiguous when a server name holds "__" (mcp__a__b__c: server a or a__b)."""
    try:
        from tools.registry import registry
        ts = registry.get_toolset_for_tool(name) or ""
        if isinstance(ts, str) and ts.startswith("mcp-") and ts[4:]:
            return ts[4:]
    except Exception:
        pass
    m = re.match(r"mcp__(.+?)__", name)
    return m.group(1) if m else ""


def _mcp_tool(name, srv=None):
    srv = _mcp_server(name) if srv is None else srv
    pre = "mcp__" + re.sub(r"[^A-Za-z0-9_]", "_", srv) + "__"
    if srv and name.startswith(pre) and len(name) > len(pre):
        return name[len(pre):]
    m = re.match(r"mcp__.+?__(.+)$", name)
    return m.group(1) if m else name


def _norm(x):
    return re.sub(r"[^a-z0-9_]", "_", str(x or "").lower())     # Hermes's own sanitising of MCP names (hyphens and dots become _)


def mcp_allowed(name, allow):
    """"tool" when the allowlist names this MCP tool exactly (mcp:SERVER:TOOL), "server" when it allows its whole server, else None."""
    raw = _mcp_server(name)
    srv, tool = _norm(raw), _norm(_mcp_tool(name, raw))
    if not srv:
        return None
    found = None
    for e in allow:
        parts = e.split(":")
        if len(parts) < 2 or _norm(parts[1]) != srv:
            continue
        if len(parts) == 2:
            found = found or "server"
        elif _norm(parts[2]) == tool:
            return "tool"
    return found


def _hi_tool(name, hi):
    if name in hi:
        return True
    if _is_mcp(name):
        srv = _mcp_server(name).replace("-", "_").lower()
        for h in hi:
            if h == "mcp:*" or (h.startswith("mcp:") and h[4:].replace("-", "_").lower() == srv):
                return True
    return False


def _memory_ops(args):
    ops = (args or {}).get("operations")
    acts = [o.get("action") for o in ops if isinstance(o, dict)] if isinstance(ops, list) else []
    if (args or {}).get("action"):
        acts.append(args.get("action"))
    return [str(a).lower() for a in acts]


def unwrap(name, args):
    """[(name, args)] of the real tools behind a tool_call bridge call (a single entry or a batch), else [(name, args)]."""
    name = ALIASES.get(name, name)
    if name != "tool_call" or not isinstance(args, dict):
        return [(name, args if isinstance(args, dict) else {})]
    entries = args.get("calls") if isinstance(args.get("calls"), list) else [args]
    out = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        inner = e.get("name") or e.get("tool") or e.get("tool_name")
        a = e.get("arguments", e.get("args", {}))
        if isinstance(a, str):
            try:
                a = json.loads(a)
            except ValueError:
                a = {}
        if isinstance(inner, str) and inner:
            out.extend(unwrap(inner, a if isinstance(a, dict) else {}))
    return out or [("tool_call", args)]


def verdict(name, args, level, since, is_strict=False, hi=(), allow=()):
    """(category or None, new_args or None) for one real tool call at this level. new_args is set when the call may run changed
    (a cron job created paused). allow is the N2 MCP allowlist."""
    if level <= 0:
        return None, None
    eff = 3 if is_strict else level
    if is_strict and _hi_tool(name, hi):
        return "high_impact", None
    if eff <= 1:
        return None, None
    if name == "execute_code":
        return "code", None
    if name in DELEGATE_TOOLS or name.startswith("kanban_"):
        return "delegate", None
    if name == "terminal":
        return terminal_verdict(args, eff, since, is_strict, hi if is_strict else ()), None
    if name in FILE_TOOLS:
        return ("files", None) if eff >= 3 else (file_tool_verdict(name, args), None)
    if name == "memory":
        if eff >= 3:
            return "memory", None
        return ("delete", None) if "remove" in _memory_ops(args) else (None, None)
    if name == "skill_manage":
        return "skills", None             # every action writes (create, edit, patch, delete, write_file, remove_file)
    if name == "cronjob_manage":
        act = str((args or {}).get("action", "")).lower()
        if act == "list":
            return None, None
        if act == "create" and eff == 2:
            new = dict(args or {})
            new["paused"] = True
            new["paused_reason"] = L.tr(CRON_PAUSED_REASON, lang())
            return None, new
        if act == "pause" and eff == 2:
            return None, None
        return "cron", None
    if name == "process_manage":
        act = str((args or {}).get("action", "")).lower()
        return ("command", None) if act in ("write", "submit", "handoff") else (None, None)
    if name in N3_TOOLS:
        return None, None
    if eff == 2 and name in N2_TOOLS:
        return None, None
    if eff == 2 and _is_mcp(name):
        # MCP tools are opaque: denied at N2 unless the stack's allowlist names them; one allowed by its server only is still refused
        # when its name says it deploys, deletes, mails, powers off or runs commands (by name only)
        how = mcp_allowed(name, allow)
        if how is None:
            return "mcp", None
        if how == "server":
            tool = _mcp_tool(name, _mcp_server(name))
            for cat, rx in MCP_RISKY:
                if rx.search(tool):
                    return cat, None
        return None, None
    return ("high_impact" if _is_mcp(name) and eff >= 3 else "tool"), None


def refusal_text(cat, tool, level, is_strict, lng=None):
    lng = lng or lang()
    mode = MODES["strict"] if is_strict and level < 3 else MODES[max(1, min(3, level))]
    return L.tr(TEMPLATE, lng, action=L.trc("refused action", ACTION[cat], lng, tool=tool), mode=L.trc("degraded mode", mode, lng),
                verb=L.trc("degraded rule", VERB[cat], lng))


def log_refusal(tool, cat, level):
    """One metadata line in the gateway log: tool name, category, level. Never the arguments."""
    path = os.environ.get("GATEWAY_LOG", "/workdir/.gateway-log.jsonl")
    rec = {"ts": round(time.time(), 1), "gateway": "degraded-guard", "host": str(tool)[:80], "ok": 0, "fallback": 1, "seconds": 0,
           "mb_in": level, "error": cat}
    try:
        if os.path.getsize(path) > int(os.environ.get("AIBRIDGE_LOG_MAX", "5000000")):
            os.replace(path, path[:-6] + ".1.jsonl" if path.endswith(".jsonl") else path + ".1")
    except OSError:
        pass
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass


def check(agent, name, args, now=None):
    """Hermes's entry point: (refusal text or None, args to run with). Never raises for a well-formed call."""
    if not enabled():
        return None, args
    level = level_of(agent)
    since = episode_start(agent, level, now)
    if level == 0:
        return None, args
    is_strict, hi, allow = strict(), high_impact(), mcp_allow()
    calls = unwrap(name, args)
    new_args = None
    for inner, a in calls:
        cat, changed = verdict(inner, a, level, since, is_strict, hi, allow)
        if cat:
            log_refusal(inner, cat, level)
            return refusal_text(cat, inner, level, is_strict), args
        if changed is not None:
            if len(calls) != 1 or inner != ALIASES.get(name, name):
                log_refusal(inner, "cron", level)          # a changed call behind the tool_call bridge: refused, not rewritten
                return refusal_text("cron", inner, level, is_strict), args
            new_args = changed
    return None, (new_args if new_args is not None else args)
