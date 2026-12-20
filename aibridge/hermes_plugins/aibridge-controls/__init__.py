"""Controls the person can always use, with no model in between.

Why: the person typed "stop", "go to sleep", "shut down", "shutdown" and "poweroff" at the bot. Hermes's own /stop only
interrupts the agent's current turn: the seven downloads the agent had started in the background kept running, and the agent
answered "Shut down. Until next time." to the others without stopping anything. A person must not depend on the model understanding
them to be able to stop work on their own machine.

How: Hermes runs plugin slash commands in the gateway BEFORE the model sees the message (gateway/run_inbound.py,
_hm_dispatch_quick_and_plugin_commands); the returned text is the reply. Each command here only calls one of the small programs
installed in the image (dormir, subs-fetch, archivo), so the agent and the person use the same code:

  /jobs              the work ledger first (running, queued in order, finished in the last 24 h: `trabajos lista`), then what is running
                     and how far the subtitles are (counts the files on disk); /jobs all shows everything the ledger keeps,
                     /jobs stop [filter] stops the downloads/renders now (all, or "subs", or part of a channel name; it does not sleep),
                     /jobs resume starts the subtitle round again (every channel already started)
  /sleep [now|later|cancel]   go to sleep for real: asks the waker on the host to stop the container
  /files TEXT        find a file that was sent or downloaded, even if it is gone
  /settings [language|voice|listen|alerts|preview|packs|feedback ...]  one place for the preferences; /settings packs shows the skill
                     packs (base always on) and switches one on or off (applies from the next conversation)
  /manual [full]     the welcome manual: a short guide plus the PDF (`manual`)
  /feedback TEXT     a note for the administrator, who reads it to improve the assistant; /feedback private TEXT keeps it only in the
                     person's space; /feedback data [none|usage|all] is what the administrator may look at (`opinion compartir`):
                     ops/chat_review.py and stack_usage.sh obey it
  /publish ID CODE   the OWNER approves what the bot drafted for the channel (publish, schedule, edit, delete): `canal.approve`.
                     The code is shown only in the owner's private chat by the Bot API; the model never has it (CANAL.md).
                     /publish ID no cancels. Nothing is logged but the command name: the code is never written down.
  /production [no]   (also /lgtm) the PERSON's yes to publish the website for everybody: starts `gateway web produccion` itself,
                     outcome in /workdir/.produccion-run.log (before, nothing happened until the person asked the bot again, and people
                     typed it in a loop). With a confirmer in gateways.json (ops/confirmer/, SEC-POL-13) that run asks the person's ✅ on
                     the confirmer's own bot and no file is written; without one (the weak path, until the confirmer is deployed) it leaves
                     /workdir/.produccion-ok.json (once, 10 minutes), which the bot's container could also write
  /controles         this list

Names: English is canonical and the older Spanish names keep working, hidden from the menu:
  /dormir = /sleep        /estado = /health (quick command)       /trabajos /parar /retomar = /jobs [stop|resume]
  /archivos = /files      /opinion /compartir = /feedback         /publicar = /publish        /produccion = /production
  (/idioma /voz /avisos /paquetes /paquete still work too)
The words typed after a command are recognized in every installed language (locales/<tag>/hermes_plugins.aibridge-controls.data.json);
the answers are in the person's language (locales/README.md; English when there is none). These commands also run while the agent is
answering (patches/busy_own_commands.py).

None of the names clashes with a built-in command. Failure of any program is reported to the person in a line, never raised.
"""
import importlib.util
import json
import logging
import os
import subprocess
import time

logger = logging.getLogger(__name__)
DESCARGAS = os.environ.get("CONTROLS_DOWNLOADS", "/workdir/descargas")

AREA = "hermes_plugins.aibridge-controls"          # this plugin's files in locales/


def _lang_module():
    """aibridge_lang.py: where the image installs it, else the repo's copy."""
    here = os.path.dirname(os.path.abspath(__file__))
    for path in ("/usr/local/lib/aibridge/aibridge_lang.py", os.path.join(here, "..", "..", "aibridge_lang.py")):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_lang", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module
    raise ImportError("aibridge-controls: aibridge_lang.py is not installed")


L = _lang_module()
PREFS = os.environ.get("AIBRIDGE_PREFS", "/workdir/.prefs.json")
GATEWAYS_CONFIG = os.environ.get("GATEWAYS_CONFIG", "/etc/aibridge/gateways.json")

TXT = {   # what the person reads, in their language (locales/)
    "help": L.mark("Controls (the bot understands them without going through the model, also while it is answering):\n"
                   "/sleep — I really switch off (if there is work I ask you: /sleep now, /sleep later, /sleep cancel)\n"
                   "/jobs — what is running, what waits in the queue and what finished or was cut off, and how the subtitles are going "
                   "(/jobs all: everything kept, /jobs stop cuts the downloads, /jobs resume picks them up again)\n"
                   "/files text — I look for a file I sent you, even if it is gone\n"
                   "/settings — language, voice, language of your audio, notices, skill groups and feedback\n"
                   "/feedback — a note for the administrator, or what he may review (/feedback data none|usage|all)\n"
                   "/manual — the welcome guide, with the PDF\n"
                   "The older command names still work."),
    "no_output": L.mark("(no output)"),
    "timeout": L.mark("{cmd} took more than {seconds} s: I do not know the result, try /jobs."),
    "cannot_run": L.mark("I could not run {cmd}: {error}"),
    "unreadable": L.mark("I could not read that text: it has characters I cannot pass on. Try writing it again."),
    "settings": L.mark("Settings (/settings):\n"
                       "/settings language es|ru|en|auto — language\n"
                       "/settings voice [name] — voice of the audio replies\n"
                       "/settings listen auto|es|ru|en — language of your audio (what I listen for)\n"
                       "/settings alerts daily|new|off — job notices\n"
                       "/settings packs [on|off NAME] — skill groups\n"
                       "/settings feedback none|usage|all — how much the administrator may review"),
    "bad_settings": L.mark("I did not understand that setting."),
    "sleep_bad": L.mark("I did not understand. /sleep (I stop if there is no work), /sleep now (cut everything), /sleep later (when it ends) "
                        "or /sleep cancel."),
    "packs_bad": L.mark("Usage: /settings packs (list), /settings packs on NAME or /settings packs off NAME."),
    "pack_usage": L.mark("Usage: /settings packs on NAME (or off). See the names with /settings packs."),
    "files_empty": L.mark("Write what to look for: /files johnny mnemonic"),
    "work": L.mark("{ledger}\n\nSubtitles (files on disk):\n{status}\n\nRunning processes:\n{work}"),
    "busy": L.mark("Channels are already downloading; I am not starting another round on top."),
    "paused": L.mark("There is a pause because of the site's rate limit (YouTube throttled the requests); I am not skipping it."),
    "cannot_start": L.mark("I could not start subs-fetch: {error}"),
    "resumed": L.mark("I am resuming the subtitles of every channel already started (one after another, at most 3 at a time). "
                      "See how they go with /jobs; /jobs stop stops them."),
    "jobs_usage": L.mark("/jobs, /jobs all, /jobs stop [filter], /jobs resume"),
    "no_channel": L.mark("This bot has no channel."),
    "failed": L.mark("I could not process that. Try again; if it keeps happening, tell the administrator."),
    "prod_cancelled": L.markc("production", "Cancelled."),
    "already_asked": L.mark("Already asked ⏳ Tap ✅ (or ❌) on the confirmer bot's message."),
    "confirmer": L.mark("You will get a message from the CONFIRMER bot (not me): tap ✅ there to publish the preview for everybody, or ❌. "
                        "It expires in 10 minutes."),
    "publish_failed": L.mark("I could not start the publication. Try again; if it keeps happening, tell the administrator."),
    "already_publishing": L.mark("Already publishing ⏳ Give it 1-2 minutes, then ask me if it is live."),
    "publishing": L.mark("Publishing what you saw in the preview for everybody ⏳ 1-2 minutes; then ask me if it is live."),
    "allowed": L.mark("OK ✅ Ask the bot to put it live within {minutes} minutes."),
    "not_saved": L.mark("I could not save the authorization. Try again; if it keeps happening, tell the administrator."),
}
DESC = {   # the description of each command in the command list
    "trabajos": L.mark("What is running, waiting and finished, and the subtitles"),
    "parar": L.mark("Stop the downloads now"),
    "dormir": L.mark("Really switch me off (/sleep takes now | later | cancel)"),
    "retomar": L.mark("Continue the subtitles of every channel"),
    "files": L.mark("Find a file that was sent or downloaded"),
    "paquetes": L.mark("Active skill groups"),
    "paquete": L.mark("Switch a group on or off (name on|off)"),
    "manual": L.mark("The welcome guide (with PDF)"),
    "opinion": L.mark("Leave an opinion for the administrator (or a private one)"),
    "compartir": L.mark("What the administrator may look at: none, usage or all"),
    "publish": L.mark("Approve what the bot drafted for your channel (number and code)"),
    "production": L.mark("Allow the bot to publish the website for everybody (once)"),
    "lgtm": L.mark("Looks good to me: publish the preview for everybody (same as /production)"),
    "sleep": L.mark("Sleep for real (now | later | cancel)"),
    "jobs": L.mark("What runs, waits and ended; all, stop or resume"),
    "feedback": L.mark("Notes for the administrator and what he may review"),
    "settings": L.mark("Language, voice, alerts, packs and feedback level"),
    "controles": L.mark("List of controls"),
}


def _lang():
    return L.for_person(None, PREFS, GATEWAYS_CONFIG)


def _say(key, **values):
    return L.tr(TXT[key], _lang(), **values)


def _words(key):
    """What a person may type for `key`, in every installed language."""
    return L.words(AREA, key)


def _run(argv, timeout=30):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return (r.stdout or "").strip() or (r.stderr or "").strip() or _say("no_output")
    except subprocess.TimeoutExpired:
        return _say("timeout", cmd=argv[0], seconds=timeout)
    except OSError as exc:
        return _say("cannot_run", cmd=argv[0], error=exc)
    except (ValueError, UnicodeError):      # a NUL byte or a lone surrogate in what the person typed cannot become an argument
        return _say("unreadable")


SLEEP_FLAGS = (("now", "--igual"), ("later", "--cuando-termine"), ("cancel", "--cancelar"))       # the flags of `dormir`


def _sleep_flags(args, command):
    """The `dormir` flags for what was typed after `command` ("sleep" or "dormir", each with its own words): [] for nothing,
    None for a word it does not know."""
    word = (args or "").strip().lower()
    if not word:
        return []
    return next(([flag] for name, flag in SLEEP_FLAGS if word in _words(f"{command}_{name}")), None)


def _sleep(flags):
    return _say("sleep_bad") if flags is None else _run(["dormir", "--usuario"] + flags, 30)


def cmd_trabajos(args=""):
    ledger = _run(["trabajos", "lista"], 20)                 # the ledger first: what runs, what waits in order, what ended
    status = _run(["subs-fetch", "--status", DESCARGAS], 20)
    work = _run(["dormir", "--estado"], 20)
    return _say("work", ledger=ledger, status=status, work=work)


def cmd_trabajos_todo(args=""):
    return _run(["trabajos", "lista", "--todo"], 20)


def cmd_parar(args=""):
    argv = ["dormir", "--parar", "--usuario"] + ([args.strip().split()[0]] if args.strip() else [])
    return _run(argv, 40)


def cmd_dormir(args=""):
    return _sleep(_sleep_flags(args, "dormir"))


def cmd_paquetes(args=""):
    return _run(["paquetes", "list"], 30)


def cmd_paquete(args=""):
    parts = (args or "").strip().lower().split()
    on = _words("paquete_on")
    if len(parts) != 2 or parts[1] not in on + _words("paquete_off"):
        return _say("pack_usage")
    return _run(["paquetes", "on" if parts[1] in on else "off", parts[0]], 90)


def cmd_retomar(args=""):
    status = _run(["subs-fetch", "--status", DESCARGAS], 20)
    if "RUNNING" in status or "subs-fetch" in _run(["dormir", "--estado"], 20):   # jobs started before the folder locks existed show only in the process list
        return _say("busy") + "\n" + status
    if "PAUSED" in status:
        return _say("paused") + "\n" + status
    try:
        log = open(os.path.join(DESCARGAS, ".subs-fetch.log"), "a")
        subprocess.Popen(["subs-fetch", "--all", DESCARGAS], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as exc:
        return _say("cannot_start", error=exc)
    return _say("resumed")


def cmd_archivos(args=""):
    if not args.strip():
        return _say("files_empty")
    out = _run(["archivo", "buscar"] + args.split(), 30)
    return "\n".join(l for l in out.splitlines() if not l.startswith("->"))


def cmd_manual(args=""):
    a = (args or "").strip().lower()
    return _run(["manual"] + (["--full"] if a in _words("manual_full") else []), 120)


def cmd_opinion(args=""):
    return _run(["opinion"] + (args or "").split(), 20)


def cmd_compartir(args=""):
    return _run(["opinion", "compartir"] + (args or "").split()[:2], 20)


def cmd_sleep(args=""):
    return _sleep(_sleep_flags(args, "sleep"))


def cmd_jobs(args=""):
    parts = (args or "").strip().split(None, 1)
    verb, rest = (parts[0].lower() if parts else ""), (parts[1] if len(parts) > 1 else "")
    if not verb or verb in _words("jobs_list"):
        return cmd_trabajos()
    if verb in _words("jobs_all"):
        return cmd_trabajos_todo()
    if verb in _words("jobs_stop"):
        return cmd_parar(rest)
    if verb in _words("jobs_resume"):
        return cmd_retomar()
    return _say("jobs_usage")


def cmd_files(args=""):
    if not args.strip():
        return _say("files_empty")
    return cmd_archivos(args)


def cmd_packs(args=""):
    parts = (args or "").strip().split()
    if not parts or parts[0].lower() in _words("packs_list"):
        return cmd_paquetes()
    verb = parts[0].lower()
    yes, no = _words("pack_yes"), _words("pack_no")
    if len(parts) == 2 and verb in yes + no:
        return cmd_paquete(f"{parts[1]} {'on' if verb in yes else 'off'}")
    if len(parts) == 2 and parts[1].lower() in yes + no:      # the older order: /paquete NAME yes|no
        return cmd_paquete(f"{parts[0]} {'on' if parts[1].lower() in yes else 'off'}")
    return _say("packs_bad")


def cmd_feedback(args=""):
    return _run(["opinion"] + (args or "").split(), 20)


def cmd_settings(args=""):
    parts = (args or "").strip().split(None, 1)
    verb, rest = (parts[0].lower() if parts else ""), (parts[1] if len(parts) > 1 else "")
    if not verb:
        shown = [_run(["gateway", "pref", w], 20).splitlines()[0] for w in ("lang", "voice", "stt", "avisos")]
        shown.append(_run(["opinion", "compartir"], 20).splitlines()[0])
        return "\n".join(shown) + "\n\n" + _say("settings")
    if verb in _words("set_language"):
        return _run(["gateway", "pref", "lang"] + rest.split()[:1], 20)
    if verb in _words("set_voice"):
        return _run(["gateway", "pref", "voice"] + rest.split()[:1], 20)
    if verb in _words("set_listen"):
        return _run(["gateway", "pref", "stt"] + rest.split()[:1], 20)
    if verb in _words("set_alerts"):
        return _run(["gateway", "pref", "avisos"] + rest.split()[:3], 20)
    if verb in _words("set_preview"):     # the website's previews: only when asked, or after every change
        return _run(["gateway", "pref", "vista"] + rest.split()[:3], 20)
    if verb in _words("set_packs"):
        return cmd_packs(rest)
    if verb in _words("set_feedback"):
        # `compartir` is the strict form of opinion.py: a word that is not a level is refused, never filed as a note to the administrator
        return _run(["opinion", "compartir"] + rest.split()[:2], 20)
    return _say("bad_settings") + "\n\n" + _say("settings")


def _canal():
    """canal.py, installed as /usr/local/bin/canal (the same file the model runs as `gateway canal`; `approve` is in no sub-command)."""
    import importlib.machinery
    import importlib.util
    here = os.path.dirname(os.path.abspath(__file__))
    for path in ("/usr/local/bin/canal", os.path.join(here, "..", "..", "canal.py")):
        if os.path.isfile(path):
            spec = importlib.util.spec_from_file_location("aibridge_canal", path, loader=importlib.machinery.SourceFileLoader("aibridge_canal", path))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod
    return None


def cmd_publicar(args=""):
    """The owner's approval. Handled here, before the model: the reply goes to the chat and the typed code is never given to the model."""
    parts = (args or "").split()
    try:
        canal = _canal()
        if canal is None:
            return _say("no_channel")
        if len(parts) != 2:
            return canal.t("usage")
        return canal.approve(parts[0], parts[1])
    except Exception:                       # never print what an exception holds
        return _say("failed")


PROD_OK = os.environ.get("CONTROLS_PROD_OK", "/workdir/.produccion-ok.json")
PROD_TTL_MIN = 10
PROD_LOG = os.environ.get("CONTROLS_PROD_LOG", "/workdir/.produccion-run.log")
PROD_CMD = ["gateway", "web", "produccion"]


def _has_confirmer():
    """True when this stack's gateways.json has a confirmer (ops/confirmer/, SEC-POL-13): then the yes is the person's ✅ on the confirmer's own bot,
    asked by `gateway web produccion` for the exact version, and no approval file is written here (the bot's container could write one too)."""
    try:
        with open(GATEWAYS_CONFIG) as f:
            c = json.load(f).get("confirmer")
        return isinstance(c, dict) and bool(c.get("url")) and bool(c.get("token"))
    except (OSError, ValueError, AttributeError):
        return False


_PROD_PROC = None


def _prod_running():
    """True while the publish this process started is still running (poll() also reaps it, so a finished one never looks alive)."""
    return _PROD_PROC is not None and _PROD_PROC.poll() is None


def _prod_start():
    """Start `gateway web produccion` in the background (it waits up to a few minutes for the live site): /production publishes at once,
    the person does not have to ask the bot again (people typed it over and over and nothing happened). The outcome is written to
    PROD_LOG, where the bot reads it when the person asks. None when it started, else a short reason."""
    if _prod_running():
        return "running"
    try:
        log = open(PROD_LOG, "w")
        log.write(f"started={int(time.time())}\n"); log.flush()
        global _PROD_PROC
        env = dict(os.environ, GATEWAY_CONFIRM_WAIT="600")     # in the background it can wait the whole life of the confirmer's request
        _PROD_PROC = subprocess.Popen(PROD_CMD, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, env=env)
        return None
    except (OSError, ValueError) as exc:
        return f"error {type(exc).__name__}"


def cmd_produccion(args=""):
    """The person's yes to publishing the website for everybody. Handled here, before the model, so only the person can say it: it leaves a note that
    `gateway web produccion` accepts once, for PROD_TTL_MIN minutes. `/production no` takes it back."""
    word = (args or "").strip().lower()
    try:
        if word in _words("production_no"):
            try:
                os.unlink(PROD_OK)
            except FileNotFoundError:
                pass
            return L.trc("production", TXT["prod_cancelled"], _lang())
        if _has_confirmer():
            why = _prod_start()
            if why == "running":
                return _say("already_asked")
            return _say("confirmer" if why is None else "publish_failed")
        tmp = PROD_OK + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"at": int(time.time())}, f)
        os.replace(tmp, PROD_OK)
        why = _prod_start()
        if why == "running":
            return _say("already_publishing")
        if why is None:
            return _say("publishing")
        return _say("allowed", minutes=PROD_TTL_MIN)
    except OSError:
        return _say("not_saved")


def cmd_controles(args=""):
    return _say("help")


def _traced(name, fn):
    def run(args=""):
        # WARNING so it shows in the default log: slash commands leave no trace in the chat history. /opinion is the person's own words
        # (private ones too): only the command name is logged, never the text.
        logger.warning("aibridge-controls: /%s %s", name, "" if name in ("opinion", "feedback", "publicar", "publish") else (args or "")[:60])
        return fn(args)
    return run


def register(ctx):
    lang = _lang()
    for name, fn, desc in (("trabajos", cmd_trabajos, "trabajos"),
                           ("parar", cmd_parar, "parar"),
                           ("dormir", cmd_dormir, "dormir"),
                           ("retomar", cmd_retomar, "retomar"),
                           ("archivos", cmd_archivos, "files"),
                           ("paquetes", cmd_paquetes, "paquetes"),
                           ("paquete", cmd_paquete, "paquete"),
                           ("manual", cmd_manual, "manual"),
                           ("opinion", cmd_opinion, "opinion"),
                           ("compartir", cmd_compartir, "compartir"),
                           ("publicar", cmd_publicar, "publish"),
                           ("publish", cmd_publicar, "publish"),
                           ("produccion", cmd_produccion, "production"),
                           ("production", cmd_produccion, "production"),
                           ("lgtm", cmd_produccion, "lgtm"),
                           ("sleep", cmd_sleep, "sleep"),
                           ("jobs", cmd_jobs, "jobs"),
                           ("files", cmd_files, "files"),
                           ("feedback", cmd_feedback, "feedback"),
                           ("settings", cmd_settings, "settings"),
                           ("controles", cmd_controles, "controles")):
        takes = name in ("archivos", "parar", "dormir", "paquete", "opinion", "manual", "compartir", "sleep", "jobs", "files", "feedback", "settings", "publicar", "publish")
        ctx.register_command(name, _traced(name, fn), description=L.tr(DESC[desc], lang),
                             args_hint=L.trc("command argument", "<text>", lang) if takes else "")
