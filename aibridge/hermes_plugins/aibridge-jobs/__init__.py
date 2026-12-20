"""The work ledger in front of every model turn, and a record of background terminal commands.

Why: the only list of pending work was in the model's own words ("launching clip-a") and vanished with the conversation: a person who
changed conversation was told "I have no record". The ledger (trabajos.py, /usr/local/bin/trabajos, /workdir/.trabajos/ledger.json)
is the record; this plugin makes sure the model SEES it, on every platform: the handoff plugin only runs at /new on chat platforms,
and a person who uses the web chat (Open WebUI -> Hermes api_server) never types /new.

  pre_llm_call   returns {"context": block} when there is something to say: running jobs, the queue in order, what finished in the
                 last 6 hours (done with its files, failed with the reason, CUT = the process died without finishing). Nothing when
                 the ledger is empty, and nothing for cron or a delegated subagent. The block is at most 1500 characters, English
                 framing, labels and reasons quoted as data after control characters, newlines and key-shaped strings were taken out;
                 a piece Hermes's own context scanner (agent.prompt_builder._scan_for_threats) flags is dropped. The ledger file is
                 read directly (no subprocess) and parsed again only when its modification time changed.
                 Each running or queued job that has an estimate carries one short piece, "not before ~HH:MM (in ~N min)": a LOWER
                 bound from the ledger's own history (trabajos.eta_table, which also reads /workdir/.gateway-log.jsonl, parsed again only
                 when that file changed), local time, with "first guess" when few jobs of the kind were measured. The block tells the
                 model to say the piece as given and never invent a time.
  post_tool_call a `terminal` call with background=true that is NOT a gateway long verb (those write their own start and end)
                 becomes a running entry: the process id Hermes returned, the OS pid, a label from the first words of the command,
                 a guessed kind. When the process ends, the next turn settles it: the exit code from Hermes's process registry
                 while it still knows the process, else "ended, no detail" (a gateway job that vanished without an end record is
                 "cortado" instead).

  transform_llm_output  THE one output transform of the stack (Hermes calls only the first transform that returns a string, so a second plugin
                        with this hook would silently never run or silence this one: add any new output step HERE, in the fixed order below):
                        0. the stray-fragment scrub (see below), on every platform including cron;
                        1. the reply-language check (see below; observes only, never changes the reply);
                        2. the cut/failed-job notice in front of the turn's final answer, acknowledged once shown (see below), and
                           the held notices (avisos.py: outside the person's notice hours, the daily digest, "only with my next
                           message"): everything waiting in /workdir/.avisos-cola.json goes in front of the answer, ONE block, and
                           leaves the queue in the same locked step (the person is here: nothing to hold back; the always-on
                           runner never sends it twice);
                        3. a compaction summary the model replayed as its answer is cut (_summary_guard: the part after Hermes's end
                           marker stays, else one line asks the person to say it again), on every platform;
                        4. the private-link filter (public_links.py: a LAN, loopback or docker-name URL goes through the stack's "public_urls"
                           map or becomes a short note), on every platform including cron;
                        5. the claimed-work guard (see below): one fixed line at the end, never for cron or a subagent.

Claimed-work guard (no model call): a reply that says work is under way or on its way (router.py claims_work, the same table the router's
lan probe uses, without its "already sent" phrases: that work may be an earlier turn's) while this turn made no work tool call
(post_tool_call notes them per turn; read-only tools and a foreground terminal command that starts nothing do not count) and the job
ledger shows nothing running, nothing finished fine in the last GUARD_RECENT_DONE_S and no live "on job end" aviso, gets WORK_GUARD_TEXT
appended in the person's language (their /settings one, else the claim's own). The model's text is never
changed and the reply is never held back. Not when the reply carries a MEDIA: tag (the file goes with it), when step 2 already gave a
notice, or when the ledger cannot be read. One early-alert counter line (fake_work). Seen in use: the home model said "the 5 pictures
are being made" twice and only ran the shell's `jobs` builtin. AIBRIDGE_WORK_GUARD=0 turns it off.

Reply language (replylang.py, no model call): pre_llm_call adds one line at the end of the turn's context, the place the model reads last:
the person's chosen language ("Reply language: Spanish ..."), or, while they chose none, "only Spanish, Russian or English, never French
or any other" (a person may write in one language and ask for another: only a language outside the three is wrong). The
messaging gateway and the router already put `[reply in X]` after the message when a language is chosen; the line is skipped then. The
check in transform_llm_output reads the final reply (code, links and names left out) with a script and stopword test and, when it is in a
language other than the expected one, writes one early-alert counter line (wrong_lang, k = the language code) and puts one correction
line in the next turn's context. It never changes the reply and never calls a model: the hook cannot re-run the turn, and a rewrite
would need a translation. AIBRIDGE_LANG_GUARD=0 turns the line, the check and the correction off. The check does not run for cron.
A person who writes Spanish with voseo also gets one register line (vos forms, never tu ones); the session keeps
its last clear register (in memory) so a short "ok" does not lose it, and a message in tu forms switches it back.

Stray-fragment scrub (no model call): some cloud models leave short CJK, kana or Hangul fragments in Russian or Spanish prose ("部分 rate",
"wo한어rd"). The router's Scrub (router.py, loaded by path from /app/router.py, the repo's copy when run from a checkout; its docstring
has the rules) removes them, but only from the calls that go through the router: a stack PINNED to a provider (model_menu.py rows with the
provider's own base URL), a per-session /model pin and a fallback provider call the provider directly. Step 0 runs the same class, one pass,
on the final answer of every turn whose model is not the router's own ("local-first", "local-only": the router already cleaned those, and a
second pass is not always a no-op when two fragments sit next to each other). Off, as in the router, while the person wrote in such a script
in one of their last 4 messages: pre_llm_call (the only hook that sees the person's message) notes it per session and per turn, in a
bounded table. The answer text only: tool calls never reach this hook. Not covered: interim assistant messages (Hermes sends them before
the transform), the text a stream showed before the final edit (Telegram edits the streamed message to the cleaned one; the web chat's
chat-completions stream can only append, so Hermes adds "[Response transformed after streaming]" and the cleaned answer, as for the link
filter), and auxiliary calls (titles, compression, memory review), which have no output hook. Without router.py, or on any error, the
answer is left as it was (logged once). AIBRIDGE_SCRUB=0 turns it off.

Every hook swallows every error: a ledger problem must never break a turn or a tool call.
"""
import importlib.util
import json
import logging
import os
import re
import time

logger = logging.getLogger(__name__)


def _lang_module():
    """aibridge_lang.py: two folders up (the repo), else where the image installs it."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "..", "..", "aibridge_lang.py"), "/usr/local/lib/aibridge/aibridge_lang.py"):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise ImportError("aibridge-jobs: aibridge_lang.py is not installed")


L = _lang_module()


def _words(key):
    """What a command or a stored line may look like, in every installed language (locales/<tag>/hermes_plugins.aibridge-jobs.data.json)."""
    return L.words("hermes_plugins.aibridge-jobs", key)


SKIP_PLATFORMS = {"cron"}
NO_NOTICE_PLATFORMS = SKIP_PLATFORMS | {"subagent"}     # a delegated subagent's reply goes to the parent model, not to the person: no notice, no language check
FORK_ORIGINS = frozenset({"background_review", "side_question"})   # Hermes turn_origin of its internal forks (agent/background_review.py, agent/side_question.py)


def _is_fork(kwargs):
    """True for a turn Hermes runs on a detached fork of the person's agent (the automatic memory/skill review, /btw): it shares the person's
    session id and platform but is no turn of theirs. patches/fork_hook_origin.py adds `detached` (the fork's _persist_disabled) and `turn_origin`
    to the hook payload; a Hermes without that patch passes neither, and then every turn counts as the person's, as before."""
    try:
        return bool(kwargs.get("detached")) or str(kwargs.get("turn_origin") or "") in FORK_ORIGINS
    except Exception:
        return False
_LANG_SLIPS = {}                                      # session id -> the wrong language of its last reply, until the next turn says so
_REGISTERS = {}                                       # session id -> "vos" or "tu", the person's last clear Spanish register
LONG_VERB = re.compile(r"(?:^|[\s;&|(])gateway\s+(?:" + "|".join(_words("gateway_long_verbs")) + r")\b")   # older command names too
# The claimed-work guard (step 5). A tool that only reads does not make anything, so it does not back a "being made" claim.
READ_ONLY_TOOLS = frozenset({"web_search", "web_extract", "read_file", "search_files", "session_search", "memory", "skill_view", "skills_list",
                             "todo", "todo_list", "vision_analyze", "video_analyze", "clarify", "tool_search", "tool_describe", "read_terminal",
                             "x_search"})
READ_ONLY_PROCESS = frozenset({"list", "poll", "log", "wait"})   # process_manage actions that only look
WORK_COMMAND = re.compile(r"\btrabajos\s+(?:" + "|".join(_words("queue_verbs")) + r")\b|(?:^|[\s;&|(])gateway\s+\w")
_TURN_WORK = {}                                       # ("t", turn id) / ("s", session id) -> True when the turn made a work tool call
TURN_WORK_MAX = 400
GUARD_RECENT_DONE_S = 600                             # a job that ended fine this recently backs "I already sent it"
_GUARD_NONE = L.mark("⚠️ No job is running: I have not made it yet.")
_GUARD_PEND = L.mark("⚠️ There are queued jobs that have not started: I have not made it yet.")
WORK_GUARD_TEXT = {"none": {c: L.tr(_GUARD_NONE, c) for c in L.available()},
                   "pend": {c: L.tr(_GUARD_PEND, c) for c in L.available()}}
# the line in a reply already: in any installed language, or as it was sent before
_GUARD_SEEN = frozenset([t for v in WORK_GUARD_TEXT.values() for t in v.values()] + _words("work_guard_before"))
_state = {"mod": False, "sig": None, "data": None}


def _ledger():
    """trabajos.py as a module (installed as /usr/local/bin/trabajos; the repo's copy when run from a checkout), or None."""
    if _state["mod"] is not False:
        return _state["mod"]
    mod = None
    try:
        import importlib.machinery
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        for path in (os.environ.get("TRABAJOS_MODULE") or "/usr/local/bin/trabajos", os.path.join(here, "..", "..", "trabajos.py")):
            if os.path.isfile(path):
                spec = importlib.util.spec_from_file_location("aibridge_trabajos", path,
                                                              loader=importlib.machinery.SourceFileLoader("aibridge_trabajos", path))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                break
    except Exception as exc:
        logger.warning("aibridge-jobs: trabajos is not importable: %r", exc)
        mod = None
    _state["mod"] = mod
    return mod


def _avisos():
    """avisos.py as a module (installed as /usr/local/lib/aibridge/avisos.py; the repo's copy when run from a checkout), or None."""
    if _state.get("avisos") is not None:
        return _state["avisos"] or None
    mod = False
    try:
        import importlib.machinery
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        for path in (os.environ.get("AVISOS_MODULE") or "/usr/local/lib/aibridge/avisos.py", os.path.join(here, "..", "..", "avisos.py")):
            if os.path.isfile(path):
                loader = importlib.machinery.SourceFileLoader("aibridge_avisos", path)
                spec = importlib.util.spec_from_loader("aibridge_avisos", loader)
                mod = importlib.util.module_from_spec(spec)
                loader.exec_module(mod)
                break
    except Exception as exc:
        logger.warning("aibridge-jobs: avisos is not importable: %r", exc)
        mod = False
    _state["avisos"] = mod
    return mod or None


def _held_notice(response_text, platform, now=None):
    """Step 2b: the notices waiting in the person's queue (avisos.pop_next), as one block, or '' (also for cron and subagents, and on
    any error: then they stay queued for the runner or the next turn)."""
    try:
        if (platform or "") in NO_NOTICE_PLATFORMS:
            return ""
        mod = _avisos()
        if mod is None:
            return ""
        wd = os.environ.get("AVISOS_WORKDIR", "/workdir")
        if not os.path.exists(os.path.join(wd, mod.QUEUE)):
            return ""
        led = _ledger()                                   # everything that can fail before the items leave the queue
        lang = _notice_lang(led, response_text) if led is not None else mod.lang_of(wd)
        eff = mod.load(wd, None, os.environ.get("HERMES_TZ"))
        items = mod.pop_next(wd, now)
        if not items:
            return ""
        try:
            return mod.render(items, lang, now, eff["tz"], mode="next")
        except Exception as exc:                          # they already left the queue: shown plain rather than lost
            logger.warning("aibridge-jobs: held notices shown unformatted: %r", exc)
            return "\n\n".join(str(it.get("text") or "").strip() for it in items if str(it.get("text") or "").strip())
    except Exception as exc:
        logger.warning("aibridge-jobs: held notices not shown this turn: %r", exc)
        return ""


def _links():
    """public_links.py as a module (installed as /usr/local/lib/aibridge/public_links.py; the repo's copy when run from a checkout), or None."""
    if _state.get("links") is not None:
        return _state["links"] or None
    mod = False
    try:
        import importlib.machinery
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        for path in (os.environ.get("PUBLIC_LINKS_MODULE") or "/usr/local/lib/aibridge/public_links.py", os.path.join(here, "..", "..", "public_links.py")):
            if os.path.isfile(path):
                spec = importlib.util.spec_from_file_location("aibridge_public_links", path,
                                                              loader=importlib.machinery.SourceFileLoader("aibridge_public_links", path))
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                break
    except Exception as exc:
        logger.warning("aibridge-jobs: public_links is not importable: %r", exc)
        mod = False
    _state["links"] = mod
    return mod or None


def _registry():
    try:
        from tools.process_registry import process_registry
        return process_registry
    except Exception:
        return None


def _scanner():
    try:
        from agent.prompt_builder import _scan_for_threats
        return lambda text: bool(_scan_for_threats(text, scope="context"))
    except Exception:
        return None


def _data(mod):
    """The ledger as a dict, parsed again only when the file changed (modification time and size)."""
    path = os.path.join(mod.ROOT, "ledger.json")
    try:
        st = os.stat(path)
    except OSError:
        _state["sig"], _state["data"] = None, None
        return None
    sig = (path, st.st_mtime_ns, st.st_size)
    if _state["sig"] != sig:
        _state["data"], _state["sig"] = mod.load(), sig
    return _state["data"]


def block(now=None, scan=None, registry=None):
    """The text for the model, or ''. A job the registry knows is settled first (that rewrites the file, so the cache is re-read)."""
    mod = _ledger()
    if mod is None:
        return ""
    d = _data(mod)
    if d is None:                                   # no ledger yet: the avisos (gateway aviso) are still worth a block
        return mod.build_context(mod._empty(), now=now, scan=scan) if hasattr(mod, "avisos") else ""
    if any(e.get("state") == "corriendo" for e in d["entries"]):
        mod.reconcile(registry, now=now, data=d)
        d = _data(mod)
        if d is None:
            return ""
    return mod.build_context(d, now=now, scan=scan)


BG_NOTICE = re.compile(r"\[IMPORTANT: Background process \S+ (?:exited|completed|was killed|failed)", re.I)


def _flat(text):
    return re.sub(r"[\s'\"]+", " ", text or "").strip()


def told_by_hermes(user_message):
    """Hermes itself tells the model when a background process ends ("[IMPORTANT: Background process proc_x exited (exit code 5).
    Command: gateway makevideo ..."), and the model passes it on. A cut or failed entry whose command is in that message is
    therefore told: acknowledge it, so the notice line does not repeat it on the next answer."""
    if not isinstance(user_message, str) or not BG_NOTICE.search(user_message[:400]):
        return
    mod = _ledger()
    if mod is None:
        return
    d = _data(mod)
    if d is None:
        return
    msg = _flat(user_message)
    ids = [e["id"] for e in d["entries"] if e.get("state") in ("fallo", "cortado") and not e.get("notified")
           and len(_flat(e.get("full") or e.get("command") or "")) >= 20 and _flat(e.get("full") or e.get("command"))[:120] in msg]
    if ids:
        mod.aviso_ack(ids)


_rl = {"mod": False}


def _replylang():
    """replylang.py next to this file (loaded by path: Hermes imports the plugin as a package of its own), or None."""
    if _rl["mod"] is not False:
        return _rl["mod"]
    mod = None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("aibridge_replylang", os.path.join(os.path.dirname(os.path.abspath(__file__)), "replylang.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except Exception as exc:
        logger.warning("aibridge-jobs: replylang is not importable: %r", exc)
        mod = None
    _rl["mod"] = mod
    return mod


def _lang_guard_on():
    return os.environ.get("AIBRIDGE_LANG_GUARD", "1") != "0"


def language_line(session_id=None, user_message=None, conversation_history=None):
    """The reply-language line for this turn, '' when there is nothing to say or anything fails (see the module docstring)."""
    try:
        rl = _replylang()
        if rl is None or not _lang_guard_on():
            return ""
        msg, sid = _text_of(user_message), session_id or ""      # a turn with pictures arrives as a list of parts
        reg = rl.register(msg, _REGISTERS.get(sid))
        if reg:
            if len(_REGISTERS) > 500 and sid not in _REGISTERS:
                _REGISTERS.clear()
            _REGISTERS[sid] = reg
        earlier = None
        if rl.caption_only(msg):
            earlier = rl.person_lang([_text_of(m.get("content")) for m in (conversation_history or [])
                                      if isinstance(m, dict) and m.get("role") == "user"])
        return rl.guard_line(rl.expected(), msg, _LANG_SLIPS.pop(sid, None), reg, earlier)
    except Exception as exc:
        logger.warning("aibridge-jobs: no language line this turn: %r", exc)
        return ""


def check_reply_language(response_text, session_id=None):
    """The reply-language check of transform_llm_output: a counter line and a correction for the next turn, never a change of the reply."""
    try:
        rl = _replylang()
        if rl is None or not _lang_guard_on() or not isinstance(response_text, str):
            return
        got = rl.slip(response_text, rl.expected())
        sid = session_id or ""
        if got is None:
            _LANG_SLIPS.pop(sid, None)
            return
        if len(_LANG_SLIPS) > 200:
            _LANG_SLIPS.clear()
        _LANG_SLIPS[sid] = got
        rl.early_signal("wrong_lang", k=got)
    except Exception as exc:
        logger.warning("aibridge-jobs: reply language not checked: %r", exc)


_SCRUB = {"mod": False, "warned": False}
_SCRUB_OFF = {}                                       # ("s", session id) / ("t", turn id) -> True while the person writes in such a script
SCRUB_OFF_MAX = 400
ROUTER_MODELS = {"local-first", "local-only"}         # the router's own model names: it already scrubbed those answers


def _router():
    """router.py as a module, for its Scrub (installed as /app/router.py; the repo's copy when run from a checkout), or None. Loading it
    only defines names (the server starts under __main__)."""
    if _SCRUB["mod"] is not False:
        return _SCRUB["mod"]
    mod = None
    try:
        import importlib.machinery
        import importlib.util
        here = os.path.dirname(os.path.abspath(__file__))
        for path in (os.environ.get("AIBRIDGE_ROUTER_MODULE") or "/app/router.py", os.path.join(here, "..", "..", "router.py")):
            if os.path.isfile(path):
                spec = importlib.util.spec_from_file_location("aibridge_router_scrub", path,
                                                              loader=importlib.machinery.SourceFileLoader("aibridge_router_scrub", path))
                m = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(m)
                if callable(getattr(m, "Scrub", None)) and getattr(m, "ODD_SCRIPT", None) is not None:
                    mod = m
                break
    except Exception as exc:
        logger.warning("aibridge-jobs: router.py is not importable, no fragment scrub: %r", exc)
        mod = None
    _SCRUB["mod"] = mod
    return mod


def _scrub_on():
    return os.environ.get("AIBRIDGE_SCRUB", "1") != "0"


def _text_of(content):
    if isinstance(content, list):
        return " ".join(p.get("text", "") for p in content if isinstance(p, dict) and isinstance(p.get("text"), str))
    return content if isinstance(content, str) else ""


def note_person_script(session_id=None, turn_id=None, user_message=None, conversation_history=None):
    """The scrub's off switch, as in the router: did the person write CJK, kana, Hangul, Arabic or Devanagari in one of their last 4
    messages? Kept per session and per turn (a compression may give the turn a new session id) until the next turn says otherwise."""
    try:
        mod = _router() if _scrub_on() else None
        if mod is None:
            return
        texts = [_text_of(m.get("content")) for m in (conversation_history or []) if isinstance(m, dict) and m.get("role") == "user"]
        cur = _text_of(user_message)
        if cur and (not texts or texts[-1] != cur):
            texts.append(cur)
        off = any(mod.ODD_SCRIPT.search(t) for t in texts[-4:])
        for key in (("s", session_id), ("t", turn_id)):
            if not key[1]:
                continue
            _SCRUB_OFF.pop(key, None)
            if off:
                _SCRUB_OFF[key] = True                    # re-inserted: the newest stay when the table is trimmed
        while len(_SCRUB_OFF) > SCRUB_OFF_MAX:
            _SCRUB_OFF.pop(next(iter(_SCRUB_OFF)))
    except Exception as exc:
        logger.warning("aibridge-jobs: person's script not noted: %r", exc)


def scrub_text(text, session_id=None, turn_id=None, model=None):
    """Step 0: the answer without stray CJK/kana/Hangul fragments (router.py Scrub, one pass), or the same text when it is off, the
    router already did it, the person writes in such a script, router.py is missing, or anything fails (logged once)."""
    try:
        if not isinstance(text, str) or not _scrub_on() or (model or "") in ROUTER_MODELS:
            return text
        if ("s", session_id) in _SCRUB_OFF or ("t", turn_id) in _SCRUB_OFF:
            return text
        mod = _router()
        if mod is None or not mod.ODD_SCRIPT.search(text):
            return text
        out = mod.Scrub().text(text)
        return out if isinstance(out, str) and out.strip() else text
    except Exception as exc:
        if not _SCRUB["warned"]:
            _SCRUB["warned"] = True
            logger.warning("aibridge-jobs: fragment scrub failed, answer left as it was (logged once): %r", exc)
        return text


WEB_VISTA_LINE = ("[Standing preference of this person (web_vista=pedido): website previews (`gateway web vista`) ONLY when they ask for one. "
                  "After a site edit, say in words what changed and ask before publishing; do not send preview pictures unasked.]")


def prefs_line(prefs=None):
    """A standing preference the model must keep on every turn, because a compaction or a new chat drops what the person said once:
    today only web_vista=pedido (`gateway pref vista`). '' otherwise or on any error."""
    try:
        with open(prefs or os.environ.get("AIBRIDGE_PREFS", "/workdir/.prefs.json"), encoding="utf-8") as f:
            d = json.load(f)
        return WEB_VISTA_LINE if isinstance(d, dict) and d.get("web_vista") == "pedido" else ""
    except (OSError, ValueError):
        return ""


def pre_llm_call(session_id=None, platform=None, user_message=None, parent_session_id=None, **kwargs):
    note_person_script(session_id, kwargs.get("turn_id"), user_message, kwargs.get("conversation_history"))   # every platform: the scrub runs on all
    _TURN_WORK.pop(("s", session_id or ""), None)      # a new turn: the session fallback of the claimed-work guard starts empty
    if (platform or "") in SKIP_PLATFORMS or parent_session_id:
        return None
    try:
        told_by_hermes(user_message)
    except Exception as exc:
        logger.warning("aibridge-jobs: background notice not matched: %r", exc)
    parts = []
    try:
        text = block(scan=_scanner(), registry=_registry())
        if text:
            parts.append(text)
    except Exception as exc:
        logger.warning("aibridge-jobs: no ledger block this turn: %r", exc)
    pl = prefs_line()
    if pl:
        parts.append(pl)
    line = language_line(session_id, user_message, kwargs.get("conversation_history"))
    if line:
        parts.append(line)                                # last: the model reads it right before it writes
    return {"context": "\n\n".join(parts)} if parts else None


INTERPRETERS = {"python", "python3", "bash", "sh", "zsh", "node", "ruby", "perl", "php"}


def _label(command):
    """A short name that cannot carry a secret: the program, its verb or script (a plain word, or the script's file name) and at most
    two option NAMES. Leading `cd DIR &&` and VAR=value words are dropped; every other argument (a URL with a password in it, a
    token after -p, a quoted prompt) is left out."""
    c = re.sub(r"^\s*cd\s+\S+\s*(?:&&|;)\s*", "", command or "")
    words = [w for w in c.split() if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w)] or c.split()
    if not words:
        return ""
    exe, rest = os.path.basename(words[0]) or words[0], words[1:]
    out = [exe]
    if exe in INTERPRETERS:
        script = next((w for w in rest if not w.startswith("-")), "")
        if script:
            out.append(os.path.basename(script.strip("'\"")))
            rest = rest[rest.index(script) + 1:]
    elif rest and re.fullmatch(r"[A-Za-z][\w-]{0,24}", rest[0]):
        out.append(rest[0])
        rest = rest[1:]
    out += [w for w in rest if re.fullmatch(r"--?[A-Za-z][\w-]*", w)][:2]
    return " ".join(out)[:80]


def agent_kill(tool_name, args, result):
    """Record that the bot stopped a process itself, so its end is never reported as a failure (trabajos.killed_by_agent): a
    process_manage kill (confirmed when it answered "killed"), or kill / pkill / killall / fuser in a foreground terminal command."""
    mod = _ledger()
    if mod is None or not hasattr(mod, "killed_by_agent") or not isinstance(args, dict):
        return
    if tool_name == "process_manage" and str(args.get("action") or "") == "kill":
        try:
            res = json.loads(result) if isinstance(result, (str, bytes)) else (result or {})
        except ValueError:
            res = {}
        status = res.get("status") if isinstance(res, dict) else None
        if status not in ("killed", "already_exited"):
            return                                        # refused, not found, or survivors left: nothing ended by the bot's hand
        proc = res.get("session_id") or args.get("session_id")
        mod.killed_by_agent(procs=[str(proc)] if proc else [], confirmed=status == "killed")
    elif tool_name == "terminal" and not args.get("background"):
        pids, words = mod.kill_targets(str(args.get("command") or ""))
        if pids or words:
            mod.killed_by_agent(pids=pids, words=words)


def is_work_call(tool_name, args):
    """Whether a tool call can back a "being made / sent" claim: any tool that is not read-only; a terminal call only when it runs in the
    background or starts a gateway verb or a queued job (the shell's `jobs` builtin, an `ls` or a `cat` make nothing)."""
    if not tool_name or tool_name in READ_ONLY_TOOLS:
        return False
    if tool_name == "process_manage":
        return not (isinstance(args, dict) and args.get("action") in READ_ONLY_PROCESS)
    if tool_name == "terminal":
        a = args if isinstance(args, dict) else {}
        cmd = str(a.get("command") or "")
        return bool(a.get("background")) or bool(LONG_VERB.search(cmd) or WORK_COMMAND.search(cmd))
    return True


def note_turn_work(tool_name, args, session_id=None, turn_id=None):
    if not is_work_call(tool_name, args):
        return
    for key in (("t", turn_id), ("s", session_id)):
        if key[1]:
            _TURN_WORK.pop(key, None)
            _TURN_WORK[key] = True                        # re-inserted: the newest stay when the table is trimmed
    while len(_TURN_WORK) > TURN_WORK_MAX:
        _TURN_WORK.pop(next(iter(_TURN_WORK)))


def post_tool_call(tool_name=None, args=None, result=None, session_id=None, **kwargs):
    try:
        note_turn_work(tool_name, args, session_id, kwargs.get("turn_id"))
    except Exception as exc:
        logger.warning("aibridge-jobs: tool call not noted for the work guard: %r", exc)
    try:
        if tool_name in ("process_manage", "terminal") and not (isinstance(args, dict) and args.get("background")):
            agent_kill(tool_name, args, result)
    except Exception as exc:
        logger.warning("aibridge-jobs: own kill not recorded: %r", exc)
    try:
        if tool_name != "terminal" or not isinstance(args, dict) or not args.get("background"):
            return
        command = str(args.get("command") or "")
        if not command or LONG_VERB.search(command):
            return                                        # gateway's long verbs record themselves
        try:
            res = json.loads(result) if isinstance(result, (str, bytes)) else (result or {})
        except ValueError:
            return
        proc = res.get("session_id") if isinstance(res, dict) else None
        if not proc or res.get("error"):
            return
        mod = _ledger()
        if mod is None:
            return
        pid = res.get("pid") if isinstance(res.get("pid"), int) else None
        mod.start(_label(command), mod.guess_kind(command), command, pid=pid, hermes_proc=str(proc),
                  origin={"platform": str(kwargs.get("platform") or ""), "session": str(session_id or "")})
    except Exception as exc:
        logger.warning("aibridge-jobs: background command not recorded: %r", exc)


def _pref_lang(mod):
    """The person's /settings language, or None."""
    try:
        v = json.load(open(mod.PREFS)).get("lang")
    except (OSError, ValueError, AttributeError):
        v = None
    return v if v in mod.LANGS else None


def _looks_spanish(text):
    """A letter or mark only Spanish has among the languages offered, or an everyday Spanish word and no English one."""
    marks = L.data("hermes_plugins.aibridge-jobs", "es").get("letters")
    if marks and re.search(marks, text or "", re.I):
        return True
    rl = _replylang()
    if rl is None:
        return False
    words = set(re.findall(r"[^\W\d_]+", (text or "").lower()))
    return bool(words & rl.STOP["es"]) and not words & rl.STOP["en"]


def _notice_lang(mod, text):
    """The person's language: their /settings language when set, else the script of the answer itself (Cyrillic = ru), else the
    stack's (gateways.json "lang"), else English."""
    v = _pref_lang(mod)
    if v:
        return v
    if re.search("[\u0430-\u044f\u0451]", text or "", re.I):
        return "ru"
    if re.match(r"^[\x00-\x7f\s]{40,}", text or ""):
        return "en"
    if _looks_spanish(text):
        return "es"
    v = L.for_person(None, mod.PREFS)
    return v if v in mod.LANGS else L.SOURCE


def _job_notice(response_text, platform):
    """Step 2: the notice line for a cut or failed job, or '' (also '' for cron, and on any error)."""
    try:
        if (platform or "") in NO_NOTICE_PLATFORMS:
            return ""
        mod = _ledger()
        if mod is None:
            return ""
        d = _data(mod)
        if d is None:
            return ""
        if any(e.get("state") == "corriendo" for e in d["entries"]):
            mod.reconcile(_registry(), data=d)
            d = _data(mod)
            if d is None:
                return ""
        got = mod.aviso_peek(d, language=_notice_lang(mod, response_text))
        if not got.get("ids") or not got.get("text"):
            return ""
        mod.aviso_ack(got["ids"])
        return got["text"]
    except Exception as exc:
        logger.warning("aibridge-jobs: no notice this turn: %r", exc)
        return ""


# A compaction summary replayed as the answer. Hermes never sends its summary to the person (the summarizer is an auxiliary call that
# streams nothing, and history views drop the carrier), but it can sit in the model's context as an ASSISTANT message, and "weak models
# ... replay an assistant-role summary as their own output" (Hermes's own note at _SUMMARY_END_MARKER). It has been seen
# as a bot message. Markers: Hermes's prefixes, end marker and merge delimiters (exact wire text), or 4+ of the summary template's
# English section headings at line starts, 2+ of them the template's own (Completed Actions, Active State...): a plan written in English
# may have "## Goal" and "## Constraints", not a "## Completed Actions" and an "## Active State" as well.
_SUMMARY_MARKERS = ("[CONTEXT COMPACTION", "[CONTEXT SUMMARY]", "END OF CONTEXT SUMMARY", "[PRIOR CONTEXT — for reference only",
                    "[END OF PRIOR CONTEXT", "## Historical Task Snapshot", "## Previous Summary Snapshot")
_SUMMARY_END = re.compile(r"-{3}\s*END OF CONTEXT SUMMARY[^\n]*")
_SUMMARY_HEADINGS = re.compile(r"^#{2,3}\s*(Goal|Constraints|Completed Actions|Active State|Active Task|Key Decisions|Resolved Questions|"
                               r"Relevant Files|Critical Context|Blocked|Pruned Skills|Errors|Detailed Session Log|Context Recovery|"
                               r"Unverified / Working Hypotheses|Last Dropped Turns)\b", re.M)
_SUMMARY_OWN = {"Completed Actions", "Active State", "Active Task", "Resolved Questions", "Critical Context", "Pruned Skills",
                "Detailed Session Log", "Context Recovery", "Unverified / Working Hypotheses", "Last Dropped Turns"}
_SUMMARY_LEAK = L.mark("Sorry, an internal summary of our conversation came out instead of an answer. Could you tell me again what you need now?")
SUMMARY_LEAK_TEXT = {c: L.tr(_SUMMARY_LEAK, c) for c in L.available()}


def _looks_like_summary(text):
    heads = set(_SUMMARY_HEADINGS.findall(text))
    return any(m in text for m in _SUMMARY_MARKERS) or (len(heads) >= 4 and len(heads & _SUMMARY_OWN) >= 2)


def _summary_guard(text):
    """The reply without a replayed compaction summary, or None when it carries none. The part after Hermes's end marker (the answer
    to the message below it) is kept; with nothing else left, one line in the person's language asks them to say it again."""
    if not _looks_like_summary(text):
        return None
    parts = _SUMMARY_END.split(text)
    rest = parts[-1].strip() if len(parts) > 1 else ""
    if rest and not _looks_like_summary(rest):
        out = rest
    else:
        rl = _replylang()
        lang = rl.expected() if rl else None             # the person's chosen language, else the stack's; Cyrillic text means Russian
        if lang not in SUMMARY_LEAK_TEXT:
            lang = "ru" if len(re.findall("[\u0430-\u044f\u0451]", text, re.I)) > 20 else "es" if _looks_spanish(text) else L.for_person()
        out = SUMMARY_LEAK_TEXT[lang]
    logger.warning("aibridge-jobs: a replayed compaction summary was kept from the person (%d chars cut)", len(text) - len(out))
    return out


def _link_filter(text, platform):
    """Step 3: the answer with its private links mapped or replaced by a note (None = nothing to change)."""
    try:
        pl = _links()
        return pl.filter_text(text, platform=platform) if pl else None
    except Exception as exc:
        logger.warning("aibridge-jobs: link filter failed: %r", exc)
        return None


def _work_guard_on():
    return os.environ.get("AIBRIDGE_WORK_GUARD", "1") != "0"


def _ledger_view(mod, now):
    """"busy" (something running, just done fine, or a live "on job end" aviso), "pend" (only queued jobs) or "none". Raises on a broken ledger."""
    d = _data(mod)
    if d is not None and any(e.get("state") == "corriendo" for e in d["entries"]):
        mod.reconcile(_registry(), data=d)
        d = _data(mod)
    entries = (d or {}).get("entries") or []
    if any(e.get("state") == "corriendo" for e in entries):
        return "busy"
    if any(e.get("state") == "listo" and now - (e.get("ended") or 0) <= GUARD_RECENT_DONE_S for e in entries):
        return "busy"
    if hasattr(mod, "avisos") and any(a.get("kind") == "on job end" for a in mod.avisos(now)):
        return "busy"
    return "pend" if any(e.get("state") == "pendiente" for e in entries) else "none"


def work_guard(text, platform, session_id=None, turn_id=None, now=None):
    """Step 5: the line to append when the reply claims work that nothing backs, else ''. Never raises."""
    try:
        if (platform or "") in NO_NOTICE_PLATFORMS or not _work_guard_on() or not isinstance(text, str) or "MEDIA:" in text:
            return ""
        if any(t in text for t in _GUARD_SEEN):
            return ""                                     # already there (a replay of this turn's text)
        rmod = _router()
        claims = getattr(rmod, "claims_work", None) if rmod else None
        said = claims(text, past=False) if claims else None   # "already sent" is left out: it may be an earlier turn's work
        if not said:
            return ""
        if (turn_id and ("t", turn_id) in _TURN_WORK) or (session_id and ("s", session_id) in _TURN_WORK):
            return ""
        mod = _ledger()
        if mod is None:
            return ""
        view = _ledger_view(mod, int(now or time.time()))
        if view == "busy":
            return ""
        lang = _pref_lang(mod) or said                    # else the language of the claim itself
        line = WORK_GUARD_TEXT[view].get(lang) or WORK_GUARD_TEXT[view]["en"]
        rl = _replylang()
        if rl is not None:
            rl.early_signal("fake_work", k="pend" if view == "pend" else lang)
        return line
    except Exception as exc:
        logger.warning("aibridge-jobs: work guard skipped: %r", exc)
        return ""


def transform_llm_output(response_text=None, session_id=None, platform=None, turn_id=None, model=None, **kwargs):
    """The deterministic output steps, in a fixed order, once per turn (Hermes calls this hook once per turn and uses only the first transform
    that returns a string, which is why there is exactly one): (0) stray CJK/kana/Hangul fragments are dropped (router.py Scrub; not when the
    router already served the turn or the person writes in such a script); (1) the reply language is checked (counters only, never changes the
    reply; not for cron); (2) a cut or failed job the person was not told about goes, one line each, in front of the final answer and is
    acknowledged; (3) a compaction summary replayed as the answer is cut; (4) private-network links in the answer are mapped to public ones
    or replaced by a note; (5) a claim of work nothing backs gets one fixed line at the end (work_guard; not after a step 2 notice).
    Here and not in the router: a stack with a pinned model talks to its provider directly, so the router never sees its turns. Steps 1 and 2
    are never for cron or for a delegated subagent (platform "subagent": its reply goes to the parent model, so the notice would be consumed
    there); steps 0, 3 and 4 are. A detached fork of the agent (the automatic memory/skill review, /btw) is not a turn of the person either, though it
    carries their session id and platform: it gets steps 0, 3 and 4 only (its text may still be read), never 1, 2 or 5, so its English summary
    cannot set a false language slip, consume a notice into a reply nobody sees, or trip the work guard. Returns None when nothing changed."""
    try:
        if not isinstance(response_text, str) or not response_text.strip():
            return None
        fork = _is_fork(kwargs)
        text = scrub_text(response_text, session_id, turn_id, model)
        if (platform or "") not in NO_NOTICE_PLATFORMS and not fork:
            check_reply_language(text, session_id)              # step 1: counter line and next-turn correction only, the reply is not touched
        notice = "" if fork else "\n\n".join(x for x in (_job_notice(text, platform), _held_notice(text, platform)) if x)
        clean = _summary_guard(text)                        # step 3: a replayed compaction summary never reaches the person
        if clean is not None:
            text = clean
        body = _link_filter(text, platform)                # the notice is the ledger's own text: it carries no links, so it is not filtered
        guard = "" if notice or fork else work_guard(text, platform, session_id, turn_id)   # step 5: appended, the model's text stays as it is
        if not notice and not guard and body is None and text == response_text:
            return None
        return (notice + "\n\n" if notice else "") + (text if body is None else body) + ("\n\n" + guard if guard else "")
    except Exception as exc:
        logger.warning("aibridge-jobs: no output step this turn: %r", exc)
        return None


def hold_stream_wanted(prefs=None):
    """Whether this stack's replies reach the person only as the final, rewritten answer (Hermes hold_stream on transform_llm_output): yes
    unless the person's verbosity is "detailed" (`gateway pref verbosity`, /workdir/.prefs.json, read as start_hermes.sh does). Held, the
    web chat no longer shows text the model writes before a tool call (an English reasoning line has reached a web-only person that way) and
    an answer the scrub or the link filter changed is shown once instead of twice ("[Response transformed after streaming]"); Telegram gets
    the final text instead of live edits. The cost: no live streaming, the answer appears when complete. Read at boot (the plugin registers
    once): a verbosity change applies at the next boot, like the mid-turn narration. AIBRIDGE_HOLD_STREAM=1/0 forces it."""
    forced = os.environ.get("AIBRIDGE_HOLD_STREAM", "").strip()
    if forced in ("0", "1"):
        return forced == "1"
    try:
        d = json.load(open(prefs or os.environ.get("AIBRIDGE_PREFS", "/workdir/.prefs.json")))
        v = d.get("verbosity") if isinstance(d, dict) else None
        verb = v if v in ("critical", "normal", "detailed") else ("detailed" if isinstance(d, dict) and d.get("verbose") is True else "normal")
    except (OSError, ValueError):
        verb = "normal"
    return verb != "detailed"


def register(ctx):
    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("post_tool_call", post_tool_call)
    hold = hold_stream_wanted()
    try:
        ctx.register_hook("transform_llm_output", transform_llm_output, hold_stream=hold)
    except TypeError:                                     # a Hermes without hold_stream: streamed as before
        ctx.register_hook("transform_llm_output", transform_llm_output)
