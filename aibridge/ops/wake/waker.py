#!/usr/bin/env python3
"""aibridge waker: one service that sleeps and wakes EVERY stack on demand, inside a RAM budget.

Per stack, two tiers, started together and stopped in reverse:
  web    Open WebUI + TTS          sleeps after idle_web seconds without a real UI request
  brain  Hermes itself             sleeps after idle_brain seconds with the web asleep and nothing running
Always up: each stack's nginx (2 MB), the Telegram Bot API server, and this service.
Data lives in bind mounts and `docker start/stop` never recreates anything; start_hermes.sh flushes Hermes's
state on SIGTERM.

Ways to wake a stack
  * a browser *navigation*: nginx gets a 502 (Open WebUI stopped), error_page sends it here, the person sees a
    "loading" page that reloads itself. Background traffic of an old tab only gets 503: never wakes, never counts.
  * a person SENDING a message from a tab left open while the stack slept (POST /api/chat/completions, or the chat save
    /api/v1/chats/<id>, with the `token` cookie or an Authorization header): never dropped. The waker wakes the stack,
    HOLDS the request (bounded by the boot estimate), then replays it to Open WebUI and streams the answer back. If the
    wake fails or takes too long the person gets a 503 with a `detail` the UI shows, never a silent 503 {"error":"asleep"}.
  * a person CLICKING in such a tab (open a chat, new chat): the page fetches /api/... data and lazy /_app/immutable/ code
    chunks with the same login. Those GETs are held and replayed the same way; answered with a bare 503 instead, the
    page broke into "500: Internal Error" until a manual reload. The idle tab's own polling (IGNORED) never wakes.
    A wake that ends on Open WebUI's /error page goes to / instead of reloading the error.
  * Telegram (stacks with a bot): while the brain is stopped this service peeks at getUpdates WITHOUT confirming
    them (the message stays queued), starts Hermes for an allowed user, answers that it is starting, in about N s, and, once
    connected, that it is ready. These lines are in the person's language and go out once per pending message: a failed wake's
    retries of it are silent (WAKE_NOTICE, say_once). Hermes must run with drop_pending_on_cold_boot=false (start_hermes.sh sets
    it). Only one consumer may poll, so peeking stops the moment the brain starts. A private message from somebody who is not
    allowed starts nothing; the sender's numeric id (nothing else) is logged and kept in the state file (tg_ignored, the last
    10), so a wrong TELEGRAM_ALLOWED_USERS can be seen (the installer shows those ids).
  * a scheduled cron of a sleeping stack (see "crons").
  * a task handed to the stack's bot on the Gitea board: ops/wake/tareas_hook.py verifies the webhook and writes
    <stack>.task.json; task_tick() wakes the stack like a cron would (reason "task", see "Tasks" below).
  * a test wake, for a test bot only (see "Test wake" below).
Hooks: after the brain is ready every executable in on_wake.d/ runs (env WAKE_NAME, WAKE_REASON = telegram, web, cron, task, always or test, WAKE_CHAT_ID).

Test wake: a bot cannot write to another bot, so the Telegram path could only be tested by the operator typing. For a stack with
"test_wake": true in stacks.json (explicit opt-in, default false: only a test bot the operator talks to, never a person's stack),
`python3 ops/wake/test_wake.py <stack>` on this host writes ops/wake/<stack>.test_wake ({"id", "ts"}); sleeper_loop looks for it every
~5 s, removes it, and handles it like a message from the first id in the stack's TELEGRAM_ALLOWED_USERS: the nap notice to that chat,
the wake service handoff, wake() with its RAM check, boot, "ready after N s (test)" line and ✅, the on_wake.d hooks (WAKE_REASON=test).
Only the Telegram polling is skipped (nothing is read from or confirmed in Telegram; Hermes gets no message). The reason is "test" in the
log, the bus events (ev.wake.<stack>.test) and telemetry's wakes table, and it is not a person's use: no note_human/last_human, no warm
period, no end of an always stack's suspension, and the person-facing hooks (daily ad, job summary, worker notices) skip it; its 💤 goes
and comes back like a message's. An awake stack answers "already up" (a real message goes straight to Hermes), a booting one "already
booting". One at a time host-wide; a stale request (older than 5 min), a malformed one, a symlink, a stack without the opt-in or without
a bot are refused and never wake anything. The outcome (waking, then ready with took_s / failed / already_up / refused / dropped) is
written to ops/wake/<stack>.test_wake.result.json, which the CLI waits for and prints.

RAM budget (the host has no spare): boots are serialised (one stack booting at a time, so two wakes never both
count the same free memory), and before starting anything the guard checks MemAvailable minus the stack's expected
footprint stays above reserve_mb and that no more than max_awake brains run; if not, it stops the least recently
used IDLE stack(s) first (warm stacks last, see "Warm stacks"), and if that is not enough the wake WAITS (never starts anyway). A watchdog checks every
10 s: below critical_mb it stops idle stacks, least recently used first. Busy stacks (a turn running, a UI request
in the last 2 minutes, registered long jobs, a cron script holding its busy marker, a background process the agent started) are never stopped by the guard. Every container also has
its own cgroup limit in compose, so a runaway is killed alone, not the host.

Crons: a sleeping stack's Hermes cannot tick. This service reads each stack's cron/jobs.json (docker cp, works on a
stopped container) and wakes the brain when a job is due, never two stacks at once (cron slots), each shifted by a
per-stack offset plus a slot so they do not pile up, and never more often than cron.min_interval_min. After the run
the brain gets only cron.hold_seconds before it goes back to sleep. A registered long job (/workdir/jobs/*.json, see
jobwatch.py) keeps its stack awake until it is reported.

Night jobs (CFG "night", default after 23:00, idle 60 min, jobs ["jobnight"]): a daily job named there (the job scan in mode "noche", its name for the night)
does not wait for its fixed time. Once the stack's local clock is past `after` on the night before the job's next run and nothing has
happened on the stack for idle_minutes (the person is most likely offline), night_tick() wakes the brain like a cron (one slot, look
once, no eviction) and starts the job with `hermes cron run ID`. The night is then marked done (state file, key = local date 12 h
earlier), so the waker plans no wake for that night's fixed run: due_jobs() moves it to the next night. jobpush.py keeps its own
mark too, so a run Hermes makes anyway (awake at 04:30, or a catch-up at the next wake) skips. Hermes itself still has the fixed
run as next_run_at (an early run does not move it past tonight's 04:30), and jobpush.py refuses a --night run between 12:00 and
21:00 local, so a catch-up in the afternoon cannot take the next night. A `hermes cron run` that times out is checked in jobs.json
(manual_run_at / last_run_at) before the night is counted as started or retried. If the person never goes quiet, the
fixed time still runs it as before.

Tasks: the request file is only a "look at your board" signal (repo, issue numbers, times), never task text. A task wake is treated like a
cron wake: look once, never evict anybody, never wait (a stack with no RAM is retried after task.retry_seconds), and the brain only gets
task.hold_seconds before it can sleep again. A stack that is already awake gets the run when nothing is busy (a person talking has priority).
The run itself is started by the on_wake.d hook 40-task-run (reason "task"). See ops/wake/TAREAS_HOOK.md.
Two guards against a task that goes wrong. (1) The waker counts the task hooks it runs for one request (task.max_tries, default 5): a hook
that is not executable, or crashes before it can count its own failure, otherwise woke the stack every retry until the 6 h drop with no
alert; at the cap the request is dropped and the operator is told. (2) A run in progress is "busy": tareas_run.py writes <stack>.task.run.json
when the API accepts the run, and until the run is seen finished (GET /v1/runs/<id> through `tareas_run.py --check`, at most task.max_run_seconds,
default 1 h) busy_reasons() says "task_run", which holds off the idle sleep, the RAM guard's evict_one() and a new task request.

Warm stacks (decisions are pure functions in ops/wake/warm.py, tested by warm_selftest.py): a stack with "warm": true in
stacks.json (explicit opt-in, default false) whose person used it in the last warm_hours (24) is not stopped by the idle rule: its
brain stays up, and its web tier too when the person used the web in that period.
  * A person's interaction ("last_human") is a Telegram message that woke the stack, a web navigation or send (wake reasons "telegram" and
    "web"), an authenticated UI request while it is up, or a turn the person started while the brain was awake: router.py touches
    /workdir/.last_human on every real user turn (the workdir is a host bind mount, read here without docker; "workdir" in stacks.json when
    it is not stacks/<name>/workdir). last_human = the newest of the waker's own times and that file. Crons, tasks, night jobs and hooks
    are not a person, and a brain a cron woke is not warm until a person uses it.
  * Still stops a warm stack: /sleep (it also ends the warm period until the person's next use), the critical-memory watchdog, the daily
    refresh, and eviction. At most warm_max (3) are kept, and keeping them must leave reserve_mb + cache_floor_mb (2000) free: otherwise
    the one with the oldest last_human becomes a normal idle stack. Eviction order (evict_one and the watchdog): idle non-warm stacks,
    least recently used first, then warm stacks by oldest last_human; never a busy one, and never a warm one whose person was active
    within evict_min_idle_seconds. The order only chooses among the stacks that are already evictable: on a host with room for one,
    two stacks used in turn stop each other once the other has been idle for evict_min_idle_seconds. Raising it trades that for a longer
    wait of whoever needs the memory (at ADMIT_WAIT_S or more the wake gives up and retries before it can evict). Each eviction line
    in the journal says how long the victim was idle, when its person was last seen and for whom the memory was taken.
  * Daily refresh: a warm stack up more than 20 h goes to sleep once a day in its quiet hour (refresh_hour, local, default 5), and also
    when the brain's memory passes refresh_rss_mb (1500), but only when nobody used it for 30 minutes and nothing is busy. It is a
    normal sleep_brain from tick(); the next message wakes it as usual, otherwise it stays cold until the next use. The decision is
    re-checked for a person right before `docker stop` (warm.stop_still_ok): a message that arrives while the busy checks run wins.
    A person who calls wake() while a cron/task boot is running, or reaches an awake stack, ends the cron's short idle limit.
  * Inactivity note: for a warm stack kept up, between notice_after_hours (6) and warm_hours after the last use, in the stack's day_hours
    (local, "09-21"), ONE message per idle stretch (es/ru/en, the stack's "lang"): /new starts clean, /sleep frees resources. A stack with
    a bot gets it through the bot; a web-only stack gets a dismissible Open WebUI banner (ops/key_check.py --banner, the mechanism of the
    key-alert banner, which logs in to ONE stack) and only while its web tier is up. The waker writes /workdir/.idle_notice (epoch) so
    router.py does not ask its own reactive idle question when this one came first. The zone is the stack's tz_offset_min, else the zone
    of its jobs, else the host's; with none of them known (host on UTC) no note is sent, it must never land at night.
  * Safety of the warm logic (review pass): warm_max is capped at max_awake - 1 (a slot stays for other stacks' cron wakes); a failed read of the
    container start or an update_warm error keeps a stack's previous warm state inside its warm period instead of dropping it to the idle rule;
    the idle rule counts the router's .last_human as activity for a warm-eligible stack (a demoted one is not cut mid-chat); the RAM guard never
    takes a stack whose person wrote within evict_min_idle_seconds; the refresh re-checks after the slow web stop and again under the wake lock
    right before `docker stop` (sleep_brain(recheck=...)), and wake() waits for a stop that began between its wait and its claim; the inactivity
    note is stamped just after the use it was about, and is not sent when the person's zone is unknown (host on UTC).
  * ops/recreate_hermes.sh writes ops/wake/<name>.booted_image once the image it verified booted and answered /health; first_on_image()
    treats that image as known, so the first real wake is announced with the usual estimate (FIRST_BOOT_S stays for a container this
    service never saw boot). TODO (not built): a post-deploy prewarm, measurements show usual first wakes are 18-40 s now.
  * A brain a recreate booted (a deploy, an update, a recreate by hand) that nobody used since its start goes back to sleep at the first
    tick after recreate_hermes.sh released its lock and nothing runs in it (sleep_after_recreate, recreate_sleep_candidate), never on an
    always or warm stack. Before, the boot counted as activity and such a stack stayed up a whole idle period (~10 minutes) after a deploy.
Updates reach warm stacks (decisions are pure functions in ops/wake/updates.py, tested by updates_selftest.py): ops/redeploy_router.sh never
recreates an awake stack (recreate_hermes.sh refuses a running container, exit 3) and a warm stack may never sleep, so for each stack it
skipped it leaves ops/wake/<name>.update_pending (JSON: the new image id and an epoch, git-ignored). update_tick() (from tick()) applies it:
  * the container must run another image than the pending one (the same image: the note is just removed), the stack must be idle for
    update_idle_seconds (600: nobody used it, nothing happened) and not busy (no turn, UI request, long job, cron marker), no boot, stop or update
    running anywhere, a free boot slot (BOOT_SEM, max_parallel_boots) and memory for one more boot. A stack awake but not kept warm is left to the
    idle rule: once asleep the update is applied to the stopped container at once (no note, no grace).
  * a Telegram stack gets ONE note per pending image (es/ru/en like the inactivity note, only in day_hours and with a known zone, never at night;
    "update_notice": false in stacks.json turns it off; a web-only stack gets none), then update_grace_seconds (300) in which ANY use or activity
    (the person's turn, a UI request, a cron, a busy marker) cancels the plan until the next idle window.
  * then the same re-checked stop as the daily refresh (sleep_brain(recheck=...) under the wake lock; `updating` is set in that check, together
    with the stop, and wake() waits for it up to update_timeout_seconds + 60), and ops/recreate_hermes.sh <name> runs as a subprocess in a thread
    (killed after update_timeout_seconds, default 1500). PASS removes the note (recreate writes booted_image and leaves the container it booted running; the
    idle rule stops it after one idle period, warm state lives in the workdir). An updating stack counts as busy (no eviction, no cron wake). FAIL or timeout keeps the note, alerts the
    operator ONCE per pending image (ops/lib/notify.py alert) and retries at most once a day (update_retry_seconds, a newer image is not held
    back); exit 3 (the container was running after all) is not a failure. One update at a time, host-wide (RECREATE_LOCK). NO_SLEEP disables it.
Canary: while ops/wake/<name>.canary exists (`ops/pipeline.sh canary <tar> <stack>`, undone by `canary-undo`) that stack is pinned to a test image:
update_tick() plans and applies nothing for it (logged once), and ops/recreate_hermes.sh adds stacks/<name>/canary.override.yml (image + a fixed
hostname) to every recreate of it. The waker only `docker start`s existing containers, so a canary container keeps its image across sleep and wake.
Always-on stacks ("always": true in stacks.json; explicit opt-in, default false; decisions are pure functions in ops/wake/always.py, tested by
always_selftest.py): the stack's BRAIN stays loaded all the time, so the host may suspend to RAM with it running (it freezes and resumes in place).
Its web tier (Open WebUI) is not affected: it sleeps on idle as for any stack. Per-stack options of stacks.json that this section adds: "always".
  * The idle rule never stops an always brain, also not on the cron_only path (the cron's short limit does not apply). warm and update logic keep
    working: an always stack is never a warm candidate (it needs no warm_max slot), but with "warm": true it still gets the daily refresh (the
    brain is stopped in its quiet hour and the auto-start brings it back fresh) and the inactivity note; a pending image update is applied to it like
    to a warm one.
  * A brain that is down (host boot, crash, OOM, a recreate) is started by this service (log reason "always"), a few seconds after it was first seen
    down, through the normal wake(): one boot at a time (max_parallel_boots), the same memory check as any wake (reserve_mb, never evicting anybody:
    it waits for memory, logged once), never during an update or recreate of the stack, and only ever `docker start` of the existing container, so a
    canary-pinned image stays as it is. A start that fails, or a brain that dies within 2 minutes of one, backs off 30 s, 1, 2, 4, 5 min (the cap)
    and is logged once per change, never every tick; the back-off is forgotten once the brain stays up 2 minutes. `touch ops/wake/NO_SLEEP` pauses
    this auto-start like every other automatic action of tick(). It also stays on hold while an operator flow owns the brain: the canary pin
    (ops/pipeline.sh canary stops it, archives persist, then recreates), a recreate in progress (recreate_hermes.sh holds
    ops/wake/<name>.recreate.lock with flock), or ops/wake/<name>.hold (touch it before stopping an always brain by hand; remove it when done).
  * A brain that keeps running but is not ready (API down, or Telegram not connected) for 10 minutes while not busy is restarted, since the idle
    rule never stops it, but never while an operator flow holds it (canary pin, hold file, recreate). The first such restart is immediate; more in
    a row wait 5, 10, 20, 40 min, then 1 h at most (a Telegram outage must not restart the brain every 10 minutes), and the operator is alerted once
    at the second; becoming ready clears the count. A boot that gives up (not ready in time) with the container running counts as a failed start
    (stopped, back-off).
  * max_awake counts only on-demand brains: an always brain takes no slot, and does not need one to start. Eviction (the slot cap, reserve_mb) never
    picks an always brain; it may stop an always stack's web tier, after every non-always stack. Below critical_mb the watchdog stops an always
    brain only as the last resort (nothing else idle left, never a busy one), and the auto-start then waits until memory is above reserve_mb again.
  * A person's explicit sleep request (the agent's `dormir`, see sleep_decision) stops the brain and suspends the auto-start (kept in the state
    file, so a waker restart does not undo it) until the next real wake of that stack (telegram, web, cron or task); after that it is always-on
    again. A brain seen up by other means (a recreate, a manual start) ends the suspension too.
  * Config check: "always" must be a boolean; anything else (the string "true", 1) is logged once at start and treated as false.
Maintenance switch: `touch ops/wake/NO_SLEEP` and nothing is ever stopped (wakes still work).
On-demand sleep: the agent's `dormir` command writes /workdir/.dormir.json in the container; the next tick stops the stack (see sleep_decision).
Overview (optional, off unless stacks.json has "overview": {"listen": "<this host's LAN address>:<port>", "allow": ["<ip or cidr>", ...]}):
  GET /__wake/all on that address answers, for every stack at once, its state (asleep / awake / starting / queued / updating / stopping), how
  long it has been idle, whether a turn is running and the short image id with its build (rev, build time, since when the brain runs it;
  "latest" is the newest deployed image), from what the last tick saw: no docker call per request, and it never wakes or changes anything.
  "models" passes ops/degraded_level.py's predicted model level per stack (host state file; "stale" past its expires). Only the clients in "allow" get an answer (403 otherwise); a wildcard address or an empty allow list keeps it
  off. It is a separate listener: the per-stack fronts (reachable from the internet through the edge) never serve it. Stack names and numbers
  only, never chat content, chat names, files or URLs. The operator's LAN page (gpu-host/overview/overview.py, OVERVIEW_STACKS_URL) reads it.
Wake service handoff (optional, "wake_service": "http://<wake service>:<port>" in stacks.json): when the HOST was asleep, the always-on wake
  service that woke it posts its own "⏳ waking the server" notice in the person's chat. The moment the sentinel takes that person's message
  and writes its own notice, it tells the wake service (GET /posta?chat=<chat id>, LAN only, 3 s, never blocks), which deletes its
  notice at once: one notice at a time, by event, not after a fixed wait. Without the key, nothing is sent.
Config: ops/wake/stacks.json (see stacks.json.example). Runs on the host (no docker.sock inside any container).
"""
import calendar
import datetime
import html
import errno
import fcntl
import http.server
import ipaddress
import json
import math
import os
import re
import signal
import socketserver
import stat
import statistics
import subprocess
import tempfile
import threading
import time
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
try:
    import notify   # operator alerts (ops bot); tests and hosts without ops/lib just log
except ImportError:
    notify = None
try:
    import bus      # event bus, shadow mode (ops/lib/bus.py): publishes only, never blocks; off without its config or outside main()
except ImportError:
    bus = None
BUS_ON = False      # set by main(): the offline selftests import this module and must never publish


def shadow(subject, data, msg_id=None):
    """Shadow mode: the same event this service just acted on, also published to the bus. Nothing acts on it yet."""
    if BUS_ON:
        try:
            bus.publish(subject, data, msg_id)
        except Exception as exc:
            log(f"bus: {type(exc).__name__}")
if HERE not in sys.path:
    sys.path.append(HERE)   # appended, never first: nothing next to this file may shadow a stdlib module
import warm as warmlib      # the warm ("siempreviva") package's pure decisions (ops/wake/warm.py)
import unthrottle         # frees a container left throttled by a pause of the machine (ops/wake/unthrottle.py)
import updates as updatelib  # updates that reach warm stacks: the pure decisions (ops/wake/updates.py)
import always as alwayslib   # always-on stacks ("always": true): the pure decisions (ops/wake/always.py)
import ocio_wake as ociolib  # idle-time work ("ocio": true): the pure decisions (ops/wake/ocio_wake.py)
import wake_lang          # aibridge_lang.py and its packs, or English where they are not installed
L = wake_lang.L
SLOW_BOOT_S = 90
# The first wake on a new image runs every `hermes config set` once (start_hermes.sh boot-config stamp): measured 138.8 s
# on the main stack, plus ~10 s of warm-up now waited for below (a usual wake is ~20 s). Told to the person as the wait,
# and not alarming until SLOW_FIRST_BOOT_S.
# A boot longer than FULL_BOOT_S ran those sets; they are kept apart so they do not skew the usual estimate.
FIRST_BOOT_S = 150
SLOW_FIRST_BOOT_S = 200
FULL_BOOT_S = 40
# "Ready to work": Telegram says "connected" ~1 s after Hermes starts, but the message queued during the wake is only
# taken after "Turn machinery warmed in N s" (10.5 s measured), so the person was told "ready" ~9 s before anything started. A wake
# that ends in a Telegram message now also waits for that log line, at most WARM_WAIT_MAX_S after the boot began (a Hermes that
# stops logging it costs that much, not a dead wait). 0 turns it off (selftest.py: its fake containers never log it).
WARM_WAIT_MAX_S = float(os.environ.get("WAKE_WARM_MAX_S", "40"))
CONFIG = os.environ.get("WAKE_CONFIG", os.path.join(HERE, "stacks.json"))
# The three paths below can be redirected (tests only: selftest.py must never touch the real maintenance switch, the
# production state files or the real hooks).
NO_SLEEP = os.environ.get("WAKE_NO_SLEEP", os.path.join(HERE, "NO_SLEEP"))
HOOKS_DIR = os.environ.get("WAKE_HOOKS_DIR", os.path.join(HERE, "on_wake.d"))
SLEEP_HOOKS_DIR = os.environ.get("WAKE_SLEEP_HOOKS_DIR", os.path.join(HERE, "on_sleep.d"))   # run after a stack was stopped (ops/analyst)
SLEEP_HOOK_TIMEOUT = 300
STATE_DIR = os.environ.get("WAKE_STATE_DIR", HERE)
# Background traffic that is NOT a person using the UI. Open WebUI polls /_app/version.json about once a minute from
# every open tab (seen in an nginx access log): counting it would keep a stack awake behind a forgotten tab.
# User-Agents that ask for HTML without a person behind them: crawlers and the link previews of chat apps.
NOT_A_PERSON = re.compile(r"bot|crawl|spider|slurp|preview|facebookexternalhit|embedly|whatsapp|curl|wget|python|httpclient|headless", re.I)
IGNORED = ("/ws/", "/__wake", "/_auth", "/health", "/favicon", "/static/", "/manifest", "/_app/version.json", "/api/version")
# A person sending a message (see "Ways to wake a stack"): these are held and replayed, every other non-GET stays a plain 503.
# Open WebUI sends a chat turn with POST /api/chat/completions and saves the typed message with POST /api/v1/chats/<id>
# (or /new); the other POSTs an idle tab makes in the front's access log are settings/timezone updates, which are background.
SEND_PATH = re.compile(r"^/api/(?:chat/completions|v1/chats/[\w-]+)$")
# A person clicking in a tab left open (see "Ways to wake a stack"): the data and code a click loads. Seven days of a stack's front log
# show an idle tab only polls IGNORED paths, so a logged-in GET here means somebody is using the page.
FETCH_PREFIXES = ("/api/", "/_app/immutable/")
HOLD_GET_MAX = 32   # held GETs at once per stack (one click is 5-20): past it a plain 503, so a flood cannot pile up threads
HOLD_MIN_S, HOLD_MAX_S, HOLD_EXTRA_S = 90, 150, 40   # hold = boot estimate + 40 s, between 90 and 150 s (a proxy in front of the stack cuts long waits)
MAX_HOLD_BODY = 16 * 1024 * 1024                    # a chat turn is a few KB; a bigger body (an upload) is not held
REPLAY_GRACE_S = 15                                 # after "ready", a refused connection to Open WebUI is retried this long
HOP_BY_HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding",
              "upgrade", "content-length", "x-wake-upstream-status"}
HOLD_FAIL = L.mark("Hermes is still starting and your message was not sent. Wait a minute and send it again.")   # Open WebUI shows it as the message's error (`detail`)
HOLD_FAIL_VIEW = L.mark("Hermes is still starting. Wait a minute and reload the page.")   # a click (GET) in a tab left open that the wake could not serve in time
# the held message went out to Open WebUI but no answer came back: it may be there, so it is not resent
HOLD_UNSURE = L.mark("Hermes started but did not confirm your message. Reload the page: if it is not there, send it again.")
# The front's log_format (nginx-main.conf) ends with ` auth=0|1`: 1 when the request carried a `token` cookie or an
# Authorization header. Anonymous hits (bots, scanners, link previews) are not a person using the UI. A line without
# the field (an nginx still on the old log_format) counts as before.
LOG_RE = re.compile(r'"(?:GET|POST|PUT|PATCH|DELETE) (\S+) HTTP/[\d.]+" (\d{3})(?:.* auth=([01]))?')
TICK = int(os.environ.get("WAKE_TICK", "30"))
NIGHT_READ_S = 300   # night_tick reads jobs.json (docker cp) at most this often
# Brain log lines that mean a reply went wrong in a way the person may never report (an 806k-character loop
# flooded a stack's Telegram for two hours, and the flood ban swallowed the shutdown notice). Told to the operator through the
# ops bot, which is another bot and so is not caught by a flood ban on the stack's own. Counts only, never message text.
INCIDENTS = (
    ("runaway", "aibridge runaway_text_cap", "a model went into a loop and the guard cut the reply (patches/runaway_text_cap.py)"),
    ("flood", "Telegram flood control", "Telegram throttled the bot for flooding: notices and replies of that chat are lost while it lasts"),
    ("truncated", "Response still truncated after", "a reply stayed truncated after 4 continuations"),
)
MEMINFO = os.environ.get("WAKE_TEST_MEMINFO", "")   # tests only: a file holding the MemAvailable MB to pretend
# A person's interaction (see "Warm stacks" in the module docstring): only these wake reasons are a person. Crons, tasks, night jobs
# and hooks are not, so they never keep a stack warm.
HUMAN_REASONS = ("telegram", "web")
# Where the notice banner of a web-only stack is set: ops/key_check.py already logs in to a stack's Open WebUI for its key-alert banner.
KEY_CHECK = os.environ.get("WAKE_KEY_CHECK", os.path.join(os.path.dirname(HERE), "key_check.py"))
IDLE_BANNER_ID = "idle-notice"
# ops/recreate_hermes.sh, run as a subprocess by apply_update(); overridable for the offline tests only.
RECREATE = os.environ.get("WAKE_RECREATE", os.path.join(os.path.dirname(HERE), "recreate_hermes.sh"))
RECREATE_LOCK = threading.Lock()  # one update (stop + recreate) at a time, host-wide

CFG = {}
STACKS = {}
BOOT_SEM = threading.BoundedSemaphore(1)   # boots in flight (max_parallel_boots, default 1: people entering together queue)
GUARD_LOCK = threading.Lock()     # admission + eviction decisions
PLAN_LOCK = threading.Lock()      # cron slots
LAST_CRON_WAKE = [0.0]            # when the last cron wake (any stack) was decided: the next one waits a slot


def log(msg):
    # UTC: telemetry.py epoch() reads these journal timestamps as UTC
    print(time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()), msg, flush=True)


def ops(kind, key, text=None):
    """alert/resolve through the ops bot in a thread: never block a wake on Telegram."""
    if notify is None or os.environ.get("WAKE_TEST_MEMINFO"):
        return
    fn = notify.alert if kind == "alert" else notify.resolve
    threading.Thread(target=lambda: fn(key, text) if text else fn(key), daemon=True).start()


def docker(*args, timeout=90):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def running(name):
    r = docker("inspect", "-f", "{{.State.Running}}", name)
    return r.returncode == 0 and r.stdout.strip() == "true"


def ips(name):
    r = docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", name)
    return r.stdout.split() if r.returncode == 0 else []


def http_ok(name, port, path="/health"):
    for ip in ips(name):
        try:
            with urllib.request.urlopen(f"http://{ip}:{port}{path}", timeout=2) as resp:
                return resp.status == 200
        except Exception:
            continue
    return False


def mem_available_mb():
    if MEMINFO:
        try:
            return int(open(MEMINFO).read().strip())
        except (OSError, ValueError):
            pass
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    return 0


def parse_iso(ts):
    try:
        return datetime.datetime.fromisoformat(ts).timestamp()
    except (TypeError, ValueError):
        return None


def iso_offset(ts):
    """UTC offset in seconds of an ISO time with a zone ("...-03:00" -> -10800), None without one."""
    try:
        off = datetime.datetime.fromisoformat(ts).utcoffset()
    except (TypeError, ValueError):
        return None
    return None if off is None else int(off.total_seconds())


ENV_FILE_MAX = 64 * 1024


def read_env_file(path):
    """KEY=value lines of a small regular file. The workdir copy of .telegram.env is writable by the stack's agent (root in its
    container): a symlink there could point the waker at another stack's .env and its bot token (4.2), so
    the last component is opened with O_NOFOLLOW and only a regular file under 64 KB is read, as ops/scan/scanner.py does."""
    out = {}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return out
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > ENV_FILE_MAX:
            log(f"ignored {path}: not a small regular file")
            return out
        with os.fdopen(fd, encoding="utf-8", errors="replace") as f:
            fd = None
            for line in f:
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.rstrip("\n").split("=", 1)
                    out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    finally:
        if fd is not None:
            os.close(fd)
    return out


STAMP_MAX_BYTES = 64


def read_epoch_file(path):
    """The epoch (float) a small regular file in a stack's workdir holds, or None. The workdir is writable by the stack's agent: the last
    component is opened with O_NOFOLLOW and only a regular file of a few bytes is read (a symlink or a FIFO there must not
    point the waker anywhere or block it)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > STAMP_MAX_BYTES:
            return None
        with os.fdopen(fd, "rb") as f:
            fd = None
            raw = f.read(STAMP_MAX_BYTES + 1)
        return float(raw.decode("ascii", "replace").strip())
    except (OSError, ValueError):
        return None
    finally:
        if fd is not None:
            os.close(fd)


def write_epoch_file(path, value):
    """Write an epoch as text, atomically, into a directory the stack's agent can write to. A random temp name (mkstemp, O_EXCL) and
    os.replace: a symlink planted at the final name is replaced, never followed. True when written."""
    d = os.path.dirname(path)
    try:
        fd, tmp = tempfile.mkstemp(prefix=".stamp.", dir=d)
    except OSError:
        return False
    try:
        with os.fdopen(fd, "w") as f:
            f.write(f"{value:.0f}\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
        return True
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return False


def booted_image_of(name):
    """The image id ops/recreate_hermes.sh verified booted for this stack (ops/wake/<name>.booted_image), or None."""
    try:
        with open(os.path.join(STATE_DIR, f"{name}.booted_image"), encoding="ascii", errors="replace") as f:
            return f.read(200).strip() or None
    except OSError:
        return None


def state_float(st, key):
    """A number from the state file, 0.0 when missing or unreadable."""
    try:
        v = float(st.get(key) or 0)
    except (TypeError, ValueError):
        return 0.0
    return v if math.isfinite(v) else 0.0


def host_offset():
    """Seconds from UTC of the host's own time zone (0 when it is UTC or unknown)."""
    return time.localtime().tm_gmtoff or 0


def warm_cfg(key, stack_value=None):
    """A warm-package setting: the stack's own value when it has one, else the global one, else the built-in default."""
    if stack_value not in (None, ""):
        return stack_value
    return CFG.get(key, warmlib.DEFAULTS[key])


def is_always(s):
    """Is this stack an always-on one? getattr: the offline tests' stack shims are built without __init__."""
    return bool(getattr(s, "always", False))


def update_cfg(key):
    """An update setting (global in stacks.json), else the built-in default."""
    return CFG.get(key, updatelib.DEFAULTS[key])


def run_recreate(name, timeout):
    """Run ops/recreate_hermes.sh <name> and wait at most `timeout` s (the whole process group is killed after that).
    Returns (exit code or None, timed out, the script's last PASS/FAIL/WARN line, cut). The script itself refuses a running container."""
    try:
        p = subprocess.Popen(["/bin/bash", RECREATE, name], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, errors="replace", start_new_session=True)
    except OSError as exc:
        return None, False, f"could not run the script: {type(exc).__name__}"
    timed_out = False
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            out, _ = p.communicate(timeout=10)
        except (subprocess.SubprocessError, OSError):
            out = ""
    lines = [ln for ln in (out or "").splitlines() if ln.startswith(("PASS", "FAIL", "WARN"))]
    return p.returncode, timed_out, (lines[-1] if lines else "")[:200]


REQUEST_MAX_AGE = 900          # a request older than this is stale (the stack was down, or nobody acted): ignored and removed
REQUEST_TURN_GRACE = 120       # let the turn that asked finish answering (it says it is going to sleep) before the stop
PHANTOM_AFTER = 1200           # the gateway's own "active work" counter stuck above 0 this long, with no turn started, is a leak, not work


def gateway_count_is_phantom(active, turn_age, uptime, after=PHANTOM_AFTER):
    """True when Hermes's gateway_state says work is active but nothing backs it up (active_agents stayed at 1 for 15+ minutes
    after one answered message, no turn, no process; the waker took it for work, so neither `dormir` nor the idle sleep ever fired).
    Real work leaves traces elsewhere (background processes, detached downloads, jobs, markers: all checked by busy()); this only decides
    whether the bare counter alone may keep the stack awake. It may not once no turn started for `after` seconds and the container is older."""
    if not active:
        return False
    return (turn_age is None or turn_age > after) and uptime > after


NOTIFY_GRACE_S = 180           # a background process that ended this recently with a promised "done" notice still holds a stop or an update
SUBAGENT_QUIET_S = 900         # a delegate_task subagent (background, skill long-tasks) whose live transcript moved this recently is working
PROBE_UNKNOWN_MAX_S = 1800     # a busy probe that cannot run counts as busy this long at most (count_in_brain)
OUTSIDE_BOOT_SLACK_S = 60      # a brain the waker starts itself is up within seconds of brain_started; one started later than this was not


def outside_boot(started, brain_started, last_human, slack=OUTSIDE_BOOT_SLACK_S):
    """True when the running brain was started by something other than the waker (ops/recreate_hermes.sh after a deploy or an image
    update, the waker's own update path, a recreate by hand) and nobody has used it since: a background wake (NOTICES.md), like a cron's.
    started: the container's start (epoch, may be inf when unknown); brain_started: the waker's own last start of it; last_human: the
    person's newest use (waker + router), or None."""
    if not math.isfinite(started) or started <= 0:
        return False
    if started <= (brain_started or 0.0) + slack:
        return False
    return last_human is None or started > last_human


def recreate_lock_state(name):
    """None, "recreate in progress" (ops/recreate_hermes.sh holds ops/wake/<name>.recreate.lock with flock) or "recreate lock unreadable"."""
    lock = os.path.join(STATE_DIR, f"{name}.recreate.lock")
    if os.path.exists(lock):
        try:
            with open(lock, "a") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(f, fcntl.LOCK_UN)
                except OSError:
                    return "recreate in progress"
        except OSError:
            return "recreate lock unreadable"
    return None


WEB_GONE_GRACE_S = 60     # a closed tab, not a reload: the page's live connection stays gone this long
WEBUI_PORT_HEX = "1F90"   # Open WebUI listens on 8080 inside its container


def count_live_conns(proc_net_tcp, port_hex=WEBUI_PORT_HEX):
    """ESTABLISHED connections to the local port in /proc/net/tcp(6) text: an open chat tab holds one (its websocket, proxied by the stack's
    nginx without upstream keepalive, so a closed browser closes it too). Pure."""
    n = 0
    for line in proc_net_tcp.splitlines()[1:]:
        f = line.split()
        if len(f) > 3 and f[3] == "01" and f[1].rsplit(":", 1)[-1].upper() == port_hex:
            n += 1
    return n


def web_gone(st, conns, now, grace=WEB_GONE_GRACE_S):
    """(gone?, new state) for "the person closed the browser". st: {"seen": a tab was open since the web tier started, "zero_since"}.
    conns None (could not ask) changes nothing. Gone only after a tab WAS open and none has been for `grace` seconds: a tier woken by a
    navigation that is still loading, or a reload, is not a departure. Pure, tested offline. A closed browser
    means the person left: sleep now, so a pending update applies at once."""
    st = dict(st or {})
    if conns is None:
        return False, st
    if conns > 0:
        st["seen"], st["zero_since"] = True, None
        return False, st
    if not st.get("seen"):
        return False, st
    st["zero_since"] = st.get("zero_since") or now
    return now - st["zero_since"] >= grace, st


# What is alive in a brain besides Hermes itself: the base processes are left out; the rest is named by its program only (never arguments).
_BASE_PROCS = re.compile(r"^(?:start_hermes\.sh|router\.py|keys_server\.py|doc_extractor\.py|process_supervisor\.sh|hermes|tini|dumb-init|"
                         r"sleep|sh|bash|ps|cat|python3?(?: -I)?|node .*pyright.*|pyright-langserver|hermes_kernel_runner\.py)$")


def live_items(ps_text):
    """[names] of what runs in a brain that an update's restart would cut: background programs the agent started (a download, a local
    server, a render), named by program or script only; the browser as one item. From `ps -eo args` text. Pure."""
    out = []
    for line in ps_text.splitlines()[1:]:
        args = line.split()
        if not args:
            continue
        prog = args[0].rsplit("/", 1)[-1]
        if prog.startswith("python") and "-c" in args[1:4]:   # Hermes's own gateway runs as `python3 -I -c ...`
            continue
        if prog.startswith("python") or prog in ("node", "bash", "sh"):
            rest = [a for a in args[1:] if not a.startswith("-") or a == "-m"]
            if rest[:1] == ["-m"] and len(rest) > 1:
                prog = rest[1]
            elif rest:
                prog = rest[0].rsplit("/", 1)[-1]
        if "browser_harness" in prog or prog in ("chrome", "chromium", "chrome_crashpad_handler"):
            prog = "browser"
        prog = prog[:40]
        if _BASE_PROCS.match(prog) or prog in out:
            continue
        out.append(prog)
    return out


def recreate_sleep_candidate(why, always, keep_brain, started, last_human):
    """True when an up brain is one a recreate booted (a deploy, an image update, a recreate by hand: note_outside_boot() marked it a
    background wake, reason "update") that nobody has used since its start, and that no rule keeps up (always-on, warm). Such a brain goes
    back to sleep as soon as the recreate is over and it is not busy (Stack.sleep_after_recreate), not after a whole idle period: the boot
    itself counted as activity ("terminando de arrancar"), so the idle rule kept every stack a deploy recreated up for ~10 more minutes,
    and a deploy that recreates several stacks at once needs that memory back. Pure, so it is tested offline."""
    if always or keep_brain or not isinstance(why, dict) or why.get("reason") != "update":
        return False
    if not math.isfinite(started) or started <= 0:
        return False
    return last_human is None or last_human < started


def sleep_decision(req, now, turn_active, busy_now):
    """What to do with the agent's request to sleep: "none", "wait", "drop" or "sleep". Pure, so it is tested offline.

    mode "ahora" (now): stop once the turn that asked has finished (turn_active False, or REQUEST_TURN_GRACE passed). With
      force=False it also waits while other work is busy (it started after the agent looked) and is dropped after the grace.
    mode "cuando-termine" (when the work ends): stop as soon as nothing is busy and no turn is running.
    """
    if not isinstance(req, dict) or "ts" not in req:
        return "none"
    age = now - float(req["ts"])
    if age > REQUEST_MAX_AGE or age < -60:
        return "drop"
    if req.get("mode") == "cuando-termine":
        return "wait" if (turn_active or busy_now) else "sleep"
    if turn_active and age < REQUEST_TURN_GRACE:
        return "wait"
    if not req.get("force") and busy_now:
        return "wait" if age < REQUEST_TURN_GRACE else "drop"
    return "sleep"


TASK_REQUEST_MAX_BYTES = 8192
# Test wake (see "Test wake" in the module docstring): ops/wake/test_wake.py writes <stack>.test_wake, the waker answers in
# <stack>.test_wake.result.json. Only for a stack with "test_wake": true in stacks.json.
TEST_WAKE_SUFFIX = ".test_wake"
TEST_WAKE_RESULT_SUFFIX = ".test_wake.result.json"
TEST_WAKE_MAX_BYTES = 1024
TEST_WAKE_MAX_AGE_S = 300      # a request the waker did not take within 5 minutes (it was down) is dropped, never acted on late
TEST_WAKE_LOCK = threading.Lock()   # one test wake at a time, host-wide
TEST_WAKE_ID = re.compile(r"[0-9a-f]{8,32}")
# What a stop would interrupt, as codes (busy_reasons, the logs, GET /__wake/all), with the words a person is told. overview.py
# (gpu-host/overview) has the same table for its page.
BUSY = {"booting_or_cron": L.markc("busy", "starting up or running a cron"),
        "finishing_boot": L.markc("busy", "still starting up"),
        "task_run": L.markc("busy", "a task running"),
        "ocio_run": L.markc("busy", "idle-time work running"),
        "agent_turn": L.markc("busy", "an agent turn"),
        "agentless_cron": L.markc("busy", "a cron with no agent (jobpush)"),
        "background_processes": L.markc("busy", "background processes"),
        "downloads_or_renders": L.markc("busy", "downloads or renders running"),
        "recent_turn": L.markc("busy", "a recent turn"),
        "registered_jobs": L.markc("busy", "registered jobs")}
TASK_RUN_REASON = "task_run"
OCIO_RUN_SCRIPT = os.environ.get("WAKE_OCIO_RUN", os.path.join(HERE, "ocio_run.py"))
OCIO_RUN_REASON = "ocio_run"
TASK_RUN_SCRIPT = os.environ.get("WAKE_TASK_RUN", os.path.join(HERE, "tareas_run.py"))


def test_wake_check(req, now, max_age=TEST_WAKE_MAX_AGE_S):
    """'' when a test wake request ({"id": hex, "ts": epoch}) may be acted on, else why not (stale, from the future, malformed)."""
    if not isinstance(req, dict) or not isinstance(req.get("id"), str) or not TEST_WAKE_ID.fullmatch(req["id"]):
        return "malformed request"
    ts = req.get("ts")
    if not isinstance(ts, (int, float)) or isinstance(ts, bool) or not math.isfinite(ts):
        return "malformed request"
    if ts > now + 60:
        return "request from the future"
    if now - ts > max_age:
        return f"request older than {max_age} s"
    return ""


def tg_error_text(exc):
    """A Telegram call's failure for the log: the class, and for an HTTP error its status and Telegram's own description
    ("HTTPError 409: Conflict: terminated by other getUpdates request; ..."). Never str(exc) or exc.url/filename: they can carry the
    request URL, which holds the bot token."""
    name = type(exc).__name__
    try:   # called from except blocks (the sentinel's among them): it must never raise itself
        if isinstance(exc, urllib.error.HTTPError):
            try:
                body = json.loads(exc.read(2048) or b"{}")
                desc = body.get("description") if isinstance(body, dict) else ""
            except Exception:
                desc = ""
            desc = re.sub(r"[^\x20-\x7e]", "", desc if isinstance(desc, str) else "")
            desc = re.sub(r"\d{5,}:[A-Za-z0-9_-]{20,}", "<token>", desc)[:120]   # Telegram never echoes it; belt and braces
            code = exc.code if isinstance(exc.code, int) else "?"
            return f"{name} {code}" + (f": {desc}" if desc else "")
        if isinstance(exc, urllib.error.URLError) and not isinstance(exc.reason, str):
            return f"{name} ({type(exc.reason).__name__})"
    except Exception:
        pass
    return name


def task_run_decision(rec, now, poll, hold_s, max_run_s):
    """Is a task run recorded in <stack>.task.run.json still going? Pure (poll is called only when needed). -> "busy", "free" (nothing says it is
    going) or "drop" (free, and the record is to be removed).
    poll() -> "running", "finished" or "unknown" (the API did not say: its answer is unverified, so then only the first hold_s count as busy)."""
    try:
        age = now - float(rec["started"])
        rid = str(rec.get("run_id") or "")
    except (KeyError, TypeError, ValueError, AttributeError):
        return "drop"
    if age > max_run_s:
        return "drop"
    if rid:
        state = poll()
        if state == "finished":
            return "drop"
        if state == "running":
            return "busy"
    return "busy" if age < hold_s else "free"


def task_decision(req, now, retry_at, blocked, brain_up, busy_now, max_age):
    """What task_tick does with a request from ops/wake/tareas_hook.py: "none", "drop", "wait", "wake" or "run". Pure, so it is tested offline.

    drop  the request is malformed or older than max_age (the issue stays open on the board: this was only the wake signal)
    wait  not yet (not_before of the receiver's rate limit, a retry after a failed wake, the stack booting/stopping or already starting
          a run, or the stack is awake and busy: a person talking has priority)
    wake  the brain is down: wake it with reason "task" (the hook starts the run once it is ready)
    run   the brain is up and quiet: start the run now (the hooks do not run for an already awake stack)
    """
    if req is None:
        return "none"
    if not isinstance(req, dict):
        return "drop"
    try:
        first, not_before = float(req["first_ts"]), float(req.get("not_before", 0))
    except (KeyError, TypeError, ValueError):
        return "drop"
    if now - first > max_age:
        return "drop"
    if now < not_before or now < retry_at or blocked:
        return "wait"
    if not brain_up:
        return "wake"
    return "wait" if busy_now else "run"


DAILY_CRON_RE = re.compile(r"^\d{1,2} \d{1,2} \* \* \*$")   # "M H * * *": the only schedule a night job may have


def night_key(epoch, offset):
    """The night a moment belongs to: the local date 12 h earlier (23:00 and 04:30 of one night share a key). offset: UTC offset, s."""
    return time.strftime("%Y-%m-%d", time.gmtime(epoch + offset - 12 * 3600))


def night_next(nxt, offset, done):
    """A daily job's next run that is not done yet: the fixed run of a night the early run already took moves one day on."""
    for _ in range(3):
        if night_key(nxt, offset) != done:
            break
        nxt += 86400
    return nxt


def night_window_start(nxt, offset, after):
    """The last local `after` (HH:MM) at or before the run at nxt, as epoch: a 04:30 run opens at 23:00 the evening before."""
    h, m = (int(x) for x in after.split(":"))
    local = nxt + offset
    start = local - local % 86400 + h * 3600 + m * 60
    if start > local:
        start -= 86400
    return start - offset


def night_decision(now, nxt, offset, done, after, idle_for, idle_needed, brain_up, retry_at):
    """What night_tick does for one night job: "none" (outside the window), "wait", "wake" or "run" (brain up: the caller still checks
    busy). Pure, so it is tested offline."""
    nxt = night_next(nxt, offset, done)
    if not night_window_start(nxt, offset, after) <= now < nxt:
        return "none"
    if now < retry_at or idle_for < idle_needed:
        return "wait"
    return "run" if brain_up else "wake"


# The last message of every sleep (on request, idle, warm refresh, update, RAM guard): one word and how long a wake takes, sent
# silently. The chat list already shows its date, so no hour and no "write me" line: a person who keeps the bots in a Telegram folder
# sees at a glance which ones are asleep and how soon each can answer. The person's next wake deletes it (see clear_sleep_notes). A wake in
# the background (a scheduled job, a board task, an auto-start, with nobody coming meanwhile) leaves it alone: the chat does not move for
# work the person did not ask for at that moment, and the sleep after it sends nothing. Only the "detailed" level (the
# operator's own stack) gets a 💤 after every sleep naming what woke it and why it slept (WAKE_WHY); "critical" gets no 💤 at all. Every
# level gets NAP_TEXT when they write to a sleeping bot. The levels and every message: NOTICES.md.
#   💤 Dreaming · 25 s    the container is stopped: a cold boot (the stack's measured boot_estimate)
#   💤 Dreaming · 33 s    stopped, and the host is suspended too: the 💤 is EDITED (no new message, the chat does not jump) to add the resume
#   🧊 Frozen · 8 s   an always brain frozen in RAM by a host suspend: it comes back as it was, in the time the host takes to resume
# The host's suspend hook asks for these before it sleeps (host-suspend.req, see suspend_watch_loop); the resume puts them back.
SLEPT_TEXT = L.mark("💤 Dreaming")
# What a person hears from the host, per person (NOTICES.md; "verbosity" in the stack's /workdir/.prefs.json, `gateway pref verbosity`).
# critical: answers and real problems only (no 💤/🧊 notes, no boot or ready lines, no idle or cron notes); normal: today's set (the
# default); detailed: also the update notes.
VERBOSITY_LEVELS = ("critical", "normal", "detailed")
FROZEN_TEXT = L.mark("🧊 Frozen")
HOST_RESUME_S = 8   # measured 19/11: a message to a frozen bot -> the agent takes it in 7.7-12 s (WOL + kernel + network); stacks.json host_resume_s
SUSPEND_REQ = "host-suspend.req"   # written by the host's system-sleep hook (root) right before a suspend; the waker answers in host-suspend.ack
SUSPEND_ACK = "host-suspend.ack"
COMPACT_WAIT_S = 600               # an idle compaction on the 6 GB card: 170 s measured for 24k tokens; past this the stop goes ahead
SUSPEND_NOTE_BUDGET_S = 8          # the hook waits 10 s at most: the notes are best effort, the suspend is never held longer


def eta_text(seconds):
    """'25 s' under a minute and a half, else whole minutes ('3 min')."""
    sec = max(1, int(round(seconds)))
    return f"{sec} s" if sec < 90 else f"{round(sec / 60)} min"


def notes_ids(notes):
    """{chat_id: message_id} of the stored sleep notes (state "sleep_notes": {"kind": "zzz"|"ice", "lang": .., "ids": {..}})."""
    ids = notes.get("ids") if isinstance(notes, dict) else None
    return {str(u): m for u, m in ids.items() if isinstance(m, int) and not isinstance(m, bool) and m > 0} if isinstance(ids, dict) else {}


NOT_SLEPT_TEXT = L.mark("I could not shut down: the container is still up. Don't cut anything yourself, the operator has already been told.")


LIVE_WARN_TEXT = L.mark("📍 You are sharing your live location. While I sleep I do not record it and it does not wake me; it only drains your phone's battery. "
                        "To stop it, tap \u201cStop sharing\u201d in this chat. If I need to know where you are, send me a normal pin.")
LIVE_WARN_EVERY = 12 * 3600


# A task this stack's bot filed came back (tareas_hook.py 6b): one fixed line per task to the people of THIS bot, before its run starts.
# Only the issue number and the closer's login (both checked here) go in; never a title or a text.
DONE_NOTICE = {"closed": L.mark("🔔 {by} closed task #{n} that I filed on the board. I am reading the result and going on with my part."),
               "blocked": L.mark("🔔 {by} blocked task #{n} that I filed on the board. I am looking at the reason and will tell you.")}
DONE_BY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,38}$")
DONE_KIND_ALIASES = {"bloqueado": "blocked"}    # the kind a request file written by an older tareas_hook.py carries


def done_notices(req, lang, already):
    """-> [(key, text)] for the "done" entries of a request not yet in `already` (a set of keys). Bad entries are skipped."""
    out = []
    for d in (req.get("done") or [])[:20] if isinstance(req, dict) else []:
        if not isinstance(d, dict):
            continue
        n, by, kind = d.get("n"), str(d.get("by") or ""), d.get("kind")
        kind = DONE_KIND_ALIASES.get(kind, kind) if isinstance(kind, str) else kind
        if not (isinstance(n, int) and not isinstance(n, bool) and 0 < n < 10 ** 9 and kind in DONE_NOTICE and DONE_BY_RE.match(by)):
            continue
        key = f"{n}:{kind}:{req.get('first_ts')}"
        if key not in already:
            out.append((key, L.tr(DONE_NOTICE[kind], lang, by=by, n=n)))
    return out


# The answer to a message that found the bot asleep, at every level (only then, and with a smile). It is the only
# word a person gets about the bot sleeping unless they chose more (NOTICES.md); the old "⏳ Starting Hermes…" said the same in machine terms.
NAP_TEXT = L.mark("😴 I took a nap, give me {eta} and I'm here.")      # the wording is deliberate
# The time in words, as said to a person ("give me 25 seconds"); some languages need the case of that sentence (Russian: the accusative).


def nap_eta(lang, seconds):
    """'25 seconds' under a minute and a half, else whole minutes ('3 minutes'), with the plural each language wants."""
    sec = max(1, int(round(seconds)))
    if sec < 90:
        return L.trnc("nap", "{n} second", "{n} seconds", sec, lang)
    return L.trnc("nap", "{n} minute", "{n} minutes", round(sec / 60), lang)


def nap_text(lang, eta):
    return L.tr(NAP_TEXT, lang, eta=nap_eta(lang, eta))


ADMIT_WAIT_S = 300                     # a person's wake waits this long for memory before it gives up
TG_RETRY_DELAYS_S = (60, 120, 300)     # a failed Telegram wake retries the same message after these, then every last one
# What the waker says while a wake is held up or once it is over, in the person's language (NOTICES.md). {eta}: a time in words
# (nap_eta). The "_retry" forms answer a Telegram message, which stays queued and is retried by itself; the "_again" forms the rest.
# Each goes out once per pending message (Stack.say_once), so no text may promise to speak again at the next attempt.
WAKE_NOTICE = {
    "queued": L.mark("🕐 Another Hermes is starting; I am waiting for my turn."),
    "memory_wait": L.mark("🕐 There is no free memory right now. I wait up to {eta} for some; you do not need to send anything again."),
    "memory_retry": L.mark("⚠️ There is still no free memory. Your message is kept: I try again by myself in {eta} and then every few minutes, without telling you each time. I do not know how long it will take; I start as soon as there is room."),
    "memory_again": L.mark("⚠️ The server has no free memory right now. Try again in a few minutes."),
    "slow_retry": L.mark("⚠️ Hermes is taking longer than usual to start. Your message is kept: I try again by myself in {eta}."),
    "slow_again": L.mark("⚠️ Hermes is taking longer than usual to start. Try again in a minute."),
    "ready": L.mark("✅ Ready to work."),
}


def wake_notice(lang, kind, seconds=None):
    return L.tr(WAKE_NOTICE[kind], lang, eta=nap_eta(lang, seconds) if seconds else "")


def say_wake(stack, chat_id, kind, seconds=None):
    """One WAKE_NOTICE line to a chat, in the person's language, once per pending message (Stack.say_once).
    (getattr: the offline tests' shims copy only some methods)."""
    lang = getattr(stack, "person_lang", None)
    text = wake_notice(lang() if lang else getattr(stack, "lang", ""), kind, seconds)
    once = getattr(stack, "say_once", None)
    return once(chat_id, kind, text) if once else stack.say(chat_id, text)


def retry_delay(failed):
    """Seconds until the retry after the `failed`-th failed Telegram wake in a row (1, 2, 3...)."""
    return TG_RETRY_DELAYS_S[max(1, min(failed, len(TG_RETRY_DELAYS_S))) - 1]


def notice_lang(request_lang, stack_lang):
    """One language for the last sleep message (never two together): the person's own reply language (/language, carried in the
    sleep request), else the stack's "lang" in stacks.json, else the installation's first language, else English."""
    return L.choose(request_lang, stack_lang)


# Why the stack was up and why it slept, for the operator's diagnosis (level "detailed" only, NOTICES.md): "💤 Dreaming · 25 s · woke for
# scheduled job «Summary» · slept for idle". Nobody else is told about updates, refreshes or background wakes.
WAKE_WHY = {"cron": L.markc("wake reason", "scheduled job"),
            "task": L.markc("wake reason", "board task"),
            "always": L.markc("wake reason", "auto-start"),
            "update": L.markc("wake reason", "update"),
            "refresh": L.markc("wake reason", "daily refresh")}
WHY_PREFIX = L.mark("woke for")
# The person's own wakes and the cause of the sleep are named only at the "detailed" level (the operator's full diagnosis, NOTICES.md).
WAKE_WHY_PERSON = {"telegram": L.markc("wake reason", "your message"),
                   "web": L.markc("wake reason", "the web"),
                   "test": L.markc("wake reason", "a test")}   # ops/wake/test_wake.py (see "Test wake")
SLEEP_WHY = {"idle": L.markc("sleep cause", "idle"),
             "ram": L.markc("sleep cause", "memory for another"),
             "request": L.markc("sleep cause", "request"),
             "update": L.markc("sleep cause", "update"),
             "refresh": L.markc("sleep cause", "daily refresh")}
SLEEP_PREFIX = L.mark("slept for")


def why_text(why, lang):
    """' · woke for scheduled job «A, B»' for a wake the person did not cause, else ''. why: {"reason", "names"}."""
    if not isinstance(why, dict):
        return ""
    reason, cause = why.get("reason"), why.get("cause")
    table = WAKE_WHY if reason in WAKE_WHY else WAKE_WHY_PERSON if why.get("person") else {}
    label = L.trc("wake reason", table[reason], lang) if reason in table else ""
    tail = f" · {L.tr(SLEEP_PREFIX, lang)} {L.trc('sleep cause', SLEEP_WHY[cause], lang)}" if cause in SLEEP_WHY else ""
    if not label:
        return tail
    names = [n for n in (why.get("names") or []) if isinstance(n, str) and n and n != "?"]
    shown = ", ".join(n[:40] for n in names[:2]) + (f" +{len(names) - 2}" if len(names) > 2 else "")
    return f" · {L.tr(WHY_PREFIX, lang)} {label}" + (f" «{shown}»" if shown else "") + tail


def sleep_notice(stopped, lang, eta=None, why=None):
    """The last message of a sleep, written by the host AFTER the container stopped: the agent's own reply to /sleep can only say
    the request was sent, it cannot know when the stop happened. lang: a language code; one without a pack reads in English. eta:
    seconds a wake takes (added as " · 25 s"). why: what woke the stack when it was not the person (why_text)."""
    if not stopped:
        return L.tr(NOT_SLEPT_TEXT, lang)
    return L.tr(SLEPT_TEXT, lang) + (f" · {eta_text(eta)}" if eta else "") + why_text(why, lang)


def frozen_notice(lang, eta):
    return L.tr(FROZEN_TEXT, lang) + (f" · {eta_text(eta)}" if eta else "")


def busy_words(reasons, lang):
    """The busy codes as words for a person; a code this table does not have is shown as it is."""
    return ", ".join(L.trc("busy", BUSY[r], lang) if r in BUSY else r for r in reasons)


def update_kind(u, allowed):
    """Classify one Telegram update for the sentinel: ('real', msg) from an allowed person and worth waking for; ('live', msg) a refresh
    of a shared LIVE LOCATION (an edited_message that carries a location: Telegram sends one every few seconds, dated like the original
    message, for hours; a stack once woke 18 s after every sleep because of them, and `edited_message` age 3.5 h showed it); ('other', msg)
    anyone else's update or one that is not a message."""
    key = next((k for k in ("message", "edited_message", "channel_post", "callback_query") if k in u), None)
    msg = u.get(key) if key else None
    if not (msg and str(msg.get("from", {}).get("id", "")) in allowed):
        return "other", msg
    if key == "edited_message" and "location" in msg:
        return "live", msg
    return "real", msg



def run_hook(path, env, timeout):
    """A hook with its whole process tree: its own process group, and on the timeout the group is killed, not only the hook's shell (a hung
    hook's `sleep` or network call outlived the timeout before). Same result as subprocess.run."""
    p = subprocess.Popen([path], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        p.communicate()
        raise
    return subprocess.CompletedProcess([path], p.returncode, out, err)

class Stack:
    # Defaults of the warm package's state (set for real in __init__): a Stack made without __init__ (the offline tests do that) is a plain,
    # non-warm one, and every warm code path is a no-op for it.
    warm_eligible, warm_kept, banner_live = False, False, False
    human_ts = web_ts = warm_cleared = 0.0
    # Pending-update state (see update_tick); a shim without __init__ reads these through getattr, so they are optional there.
    updating, update_grace, update_bad_logged = False, None, False
    canary_logged = False
    always, always_suspended = False, False   # always-on stack (see "Always-on stacks"): set for real in __init__; a shim is an ordinary one
    seen = None   # (when, web up, brain up, UI request, busy reasons) of the last full tick: GET /__wake/all (see "Overview")
    test_wake, tg_first, last_ready = False, "", None   # see "Test wake"; a shim is a stack without it

    def __init__(self, c, index):
        self.name = c["name"]
        self.index = index
        # A brain-only stack (a guest: one Hermes container, Telegram only) lists no "web" and no "front": it has no page to serve, so
        # no listener on bind:port, and it wakes by Telegram, cron, task or always only (see web_up()).
        self.front, self.web, self.brain = c.get("front") or "", list(c.get("web") or []), c["brain"]
        self.bind, self.port = (c["bind"] if self.web else c.get("bind", "")), int(c.get("port", 3099))
        self.idle_web, self.idle_brain = int(c.get("idle_web", 600)), int(c.get("idle_brain", 600))
        self.fast_rolling = c.get("fast_rolling") is True   # explicit opt-in per stack: an update starts after a short quiet period (updates.timing)
        self.brain_api_port = str(c.get("brain_api_port", 8642))
        self.lang = str(c.get("lang", ""))      # a language code or empty: the stack's language for the host's messages (the person's /language wins where it is read; then English)
        self.web_health_port = str(c.get("web_health_port", 8080))
        self.est_brain_mb, self.est_web_mb = int(c.get("est_brain_mb", 700)), int(c.get("est_web_mb", 300))
        self.jobs_dir = c.get("jobs_dir", "/workdir/jobs")
        # jobpush.py (a --no-agent cron script: no agent turn, no registered job) keeps this file while it runs; the file is
        # touched between its phases, so one older than busy_marker_minutes is a run that died, not a busy stack.
        self.busy_marker = c.get("busy_marker", "/workdir/jobfinder/data/.jobpush-running")
        self.busy_marker_minutes = int(c.get("busy_marker_minutes", 90))
        # Background processes the agent started (terminal background=true: yt-dlp, ffmpeg, a build) are listed in
        # /root/.hermes/processes.json. One that is alive keeps the stack awake, for at most this long (a process that
        # is still running after that is stuck or forgotten, and must not keep the stack awake forever).
        self.bg_max_minutes = int(c.get("background_max_minutes", 360))
        # On-demand sleep: the agent's `dormir` command (dormir.py) writes this file; the next tick stops the stack.
        self.sleep_request_path = c.get("sleep_request", "/workdir/.dormir.json")
        # Idle compaction (patches/idle_compact.py): right before an idle stop, ask Hermes to compact the latest Telegram conversation
        # when its last prompt has at least this many tokens; null/absent = never. Only where a compaction is slow (the home model).
        self.compact_tokens = c.get("idle_compact_tokens") if isinstance(c.get("idle_compact_tokens"), int) and c.get("idle_compact_tokens") > 0 else None
        self.compact_req_path = c.get("compact_request", "/workdir/.compactar.json")
        self.compact_done_path = c.get("compact_done", "/workdir/.compactar.done.json")
        self.compact_req_ts, self.compact_done_for = None, None
        self.state_file = os.path.join(STATE_DIR, f"{self.name}.state.json")
        self.state_lock = threading.Lock()   # sentinel, wake and tick threads all save state
        # persist dir of the stack: where its cron/jobs.json is read when the brain container was recreated and never started
        self.persist_dir = c.get("persist_dir") or os.path.join(os.path.dirname(os.path.dirname(HERE)), "stacks", self.name, "persist")
        # Where the bot token lives: the stack's compose .env (telegram_env, set by the operator) or, when the person
        # connected Telegram on the keys page, /workdir/.telegram.env (keys_server.py writes it there, readable from the host).
        self.tg_files = ([c["telegram_env"]] if c.get("telegram_env") else []) + [
            c.get("telegram_handoff") or os.path.join(os.path.dirname(self.persist_dir), "workdir", ".telegram.env")]
        self.tg_token, self.tg_allowed = "", set()
        self.load_telegram()
        # explicit opt-in (only a test bot the operator talks to): ops/wake/test_wake.py may fake a Telegram message for it ("Test wake")
        self.test_wake = c.get("test_wake") is True
        # telegram_api = the stack's Local Bot API container; without one the public api.telegram.org is used (a person
        # whose stack has a bot but no local Bot API server still wakes it with a message).
        self.tg_api = c.get("telegram_api", "")
        self.tg_api_port = str(c.get("telegram_api_port", 8081))
        self.tg_on = bool(self.tg_token)
        # A wake that fails (no memory, start error, 240 s) used to consume the Telegram trigger: tg_seen was already saved, so the
        # queued message never woke the stack again until the person wrote once more (1.0). Now tg_seen is put
        # back and the sentinel retries the same message after 60 s, 120 s, then every 300 s.
        self.wake_failed, self.tg_retry_at, self.tg_retry_n = False, 0.0, 0
        self.pending_update = None   # update_id of the Telegram message being woken for: its notes are said once (say_once)
        self.sentinel_started = False
        self.tg_paused = False        # True while confirm_handled() talks to Telegram: the sentinel must not poll at the same time
        self.booting = False
        self.queued = False           # waiting for its turn to boot (someone else is booting)
        self.stopping = False
        self.chats = set()
        self.boot_t0 = 0.0
        self.web_started = self.brain_started = 0.0
        self.last_activity = time.time()
        self.cron_hold_until = 0.0
        self.cron_only = False        # woken by a cron and nobody else has used it since
        self.tg_seen = int(self.load_state().get("tg_seen", 0))   # newest update_id answered (survives a restart)
        self.wake_lock = threading.Lock()   # one wake decision at a time (a page load + a Telegram message together)
        self.tg_full_warned = 0.0
        self.cron_due = None          # planned wake for a due cron (epoch), None = nothing planned
        self.cron_early_due = None    # set when that wake is a slot BEFORE a fixed-time job: the job's time (epoch)
        self.cron_hold_min = 0.0      # a cron wake holds the stack at least until this (the fixed time + hold_seconds)
        # Task requests (ops/wake/tareas_hook.py): its own retry clock, because cron_tick replans cron_due from jobs.json every tick and
        # would erase a task retry kept there.
        self.task_file = os.path.join(STATE_DIR, f"{self.name}.task.json")
        self.task_retry_at = 0.0
        self.task_starting = False    # a run hook is in progress for an already awake stack
        self.task_tries = [None, 0]   # [first_ts of the request, task hook runs for it]: the waker's own cap, whatever the hooks do
        self.task_run_file = os.path.join(STATE_DIR, f"{self.name}.task.run.json")
        self.task_poll = (0.0, "unknown")   # (when, answer) of the last run-status check
        self.cron_last_wake = {}      # job id -> last time we woke for it
        self.job_info = {}            # job id -> (name, UTC offset of its next_run_at in seconds or None, daily "M H * * *")
        st = self.load_state().get("night_done")
        self.night_done = st if isinstance(st, dict) else {}   # night job id -> key of the night it already ran (survives a restart)
        self.night_retry_at = 0.0
        self.night_starting = False
        self.night_jobs = (0.0, [])   # (when read, due_jobs()) for night_tick: jobs.json is read at most every NIGHT_READ_S
        self._public = (0.0, "")      # (when, state): /__wake/status is polled by every open "loading" page
        self.incidents_scanned = 0.0  # brain log read up to here for INCIDENTS
        # ---- warm stacks (see "Warm stacks" in the module docstring) ----
        self.warm_eligible = c.get("warm") is True   # explicit opt-in: a missing or non-true value is a normal stack
        self.day_hours = c.get("day_hours")          # per-stack overrides of the global settings (None = the global one)
        self.refresh_hour = c.get("refresh_hour")
        self.notice_after_hours = c.get("notice_after_hours")
        self.tz_offset_min = c.get("tz_offset_min")  # the person's zone; else the zone of the stack's jobs, else the host's
        # The stack's /workdir on the host (a bind mount): the router writes .last_human there, the waker writes .idle_notice. The
        # default fits the stacks/<name>/ layout; the main stack keeps its workdir elsewhere and says so with "workdir".
        self.workdir = c.get("workdir") or os.path.join(os.path.dirname(self.persist_dir), "workdir")
        self.ocio = ociolib.conf(CFG.get("ocio"), c.get("ocio"))   # idle-time work: None unless the stack opted in ("ocio": true)
        self.ocio_run_file = os.path.join(STATE_DIR, f"{self.name}.ocio.run.json")
        self.ocio_state_file = os.path.join(STATE_DIR, f"{self.name}.ocio.json")
        self.ocio_poll = (0.0, "unknown")
        st = self.load_state()
        # (a damaged state file must not stop the whole waker at start: unreadable values count as "never")
        self.human_ts = state_float(st, "human_ts")        # the waker's own newest human wake time (survives a restart)
        self.web_ts = state_float(st, "web_ts")            # the newest time the person used the web
        self.warm_cleared = state_float(st, "warm_cleared")   # /sleep: not warm again until the person comes back
        self.notice_ts = state_float(st, "notice_ts") or None
        self.refresh_day = st.get("refresh_day")             # local date of the last daily refresh
        self.banner_live = bool(st.get("notice_banner"))
        self._human_saved = 0.0
        self.human_arrived = False    # a person called wake() while another reason's boot was in progress
        self.warm_kept = False        # decided every cycle by update_warm()
        self.warm_demoted_logged = False
        self.notice_inflight, self.notice_retry_at = False, 0.0
        self._rss = (0.0, None)       # (when, MB) of the last brain memory reading
        self._adopt_at = 0.0
        # ---- always-on stacks (see "Always-on stacks" in the module docstring) ----
        self.always, bad = alwayslib.parse_always(c.get("always"))
        if bad:
            log(f"[{self.name}] stacks.json: \"always\" must be true or false, not a {bad}: treated as false")
        self.always_suspended = self.always and bool(state_float(st, "always_suspended"))   # a person's sleep request survives a waker restart
        self.always_st = alwayslib.new_state()
        if self.warm_eligible and not os.path.isdir(self.workdir):
            log(f"[{self.name}] warm: workdir {self.workdir} not found, so .last_human cannot be read (set \"workdir\" in stacks.json)")

    # ---- state ----
    def web_up(self):
        return bool(self.web) and running(self.web[0])   # a brain-only stack's "web" is never up: the idle rule then judges the brain alone

    def brain_up(self):
        return running(self.brain)

    def gateway_state(self):
        r = docker("exec", self.brain, "cat", "/root/.hermes/gateway_state.json")
        try:
            return json.loads(r.stdout)
        except ValueError:
            return {}

    def brain_ready(self, need_tg=True):
        """API answering, and (need_tg) Telegram connected. A web visitor only needs the API: Hermes's Telegram adapter
        waits for one full getUpdates cycle (10 s) before it reports "connected" when nothing is queued."""
        if not self.brain_up() or not http_ok(self.brain, self.brain_api_port):
            return False
        if self.tg_on and need_tg:  # the file survives a stop: only trust a "connected" written after this boot started
            tgs = self.gateway_state().get("platforms", {}).get("telegram", {})
            if tgs.get("state") != "connected":
                return False
            written = parse_iso(tgs.get("updated_at"))
            return bool(written) and written >= self.container_started() - 2
        return True

    def warm(self):
        """Hermes logged "Turn machinery warmed" (INFO, so only in agent.log, never in `docker logs`) after this container started:
        from then on a message queued during the wake is taken at once. agent.log keeps the lines of earlier boots, hence the time check
        (its timestamps are UTC, like the container's StartedAt)."""
        started = self.container_started()
        if started == math.inf:
            return False
        try:
            r = docker("exec", self.brain, "tail", "-n", "400", "/root/.hermes/logs/agent.log")
        except (OSError, subprocess.SubprocessError):
            return False
        for line in r.stdout.splitlines():
            if "Turn machinery warmed" in line:
                try:
                    when = calendar.timegm(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
                except ValueError:
                    continue
                if when >= started - 2:
                    return True
        return False

    def container_started(self):
        """Epoch when the brain container last started (what a "connected" in gateway_state.json must be newer than).
        inf when it cannot be read, so a stale "connected" is never trusted (the caller just polls again)."""
        try:
            r = docker("inspect", "-f", "{{.State.StartedAt}}", self.brain)
            m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?", r.stdout.strip())
            if not m:
                return math.inf
            t = datetime.datetime.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=datetime.timezone.utc)
            return t.timestamp() + float("0." + m.group(2)[:6] if m.group(2) else 0)
        except (OSError, ValueError, OverflowError, subprocess.SubprocessError):
            return math.inf

    def web_ready(self):
        return self.web_up() and http_ok(self.web[0], self.web_health_port)

    def public_state(self):
        """Cached 2.5 s: every request used to cost several docker inspect / http probes."""
        now = time.time()
        when, val = self._public
        if val and now - when < 2.5:
            return val
        val = self._public_state()
        self._public = (now, val)
        return val

    def _public_state(self):
        if self.queued:
            return "queued"
        if self.booting:
            return "starting"
        if not self.web_up():
            return "asleep"
        return "ready" if (self.web_ready() and self.brain_ready(need_tg=False)) else "starting"

    # ---- activity ----
    def ui_requests(self):
        r = docker("logs", "--since", f"{TICK + 5}s", self.front)
        n = 0
        for line in (r.stdout + r.stderr).splitlines():
            m = LOG_RE.search(line)
            if m and m.group(2) not in ("502", "503", "504") and m.group(3) != "0" and not m.group(1).startswith(IGNORED):
                n += 1
        return n

    def newest_turn_age(self):
        r = docker("exec", self.brain, "sh", "-c", "tail -n 80 /root/.hermes/logs/agent.log")
        newest = 0
        for line in r.stdout.splitlines():
            if "conversation turn:" in line or "[api-" in line:
                try:
                    newest = max(newest, calendar.timegm(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S")))
                except ValueError:
                    pass
        return (time.time() - newest) if newest else None

    def turn_since(self, started):
        """True when agent.log has a turn line ("conversation turn:", which every agent run writes, a cron's included, or an API run's
        "[api-") stamped at or after `started`. The whole log is searched, not a tail: a long turn's tool lines push its turn line out of
        the last 80. Any doubt (no container, no log, an error) is True, so the gateway counter keeps counting."""
        try:
            r = docker("exec", self.brain, "sh", "-c",
                       "grep -h -e 'conversation turn:' -e '\\[api-' /root/.hermes/logs/agent.log | tail -n 1")
            if r.returncode not in (0, 1):
                return True
            line = (r.stdout or "").strip()
            if not line:
                return False
            return calendar.timegm(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S")) >= started - 5
        except Exception:
            return True

    JOBS_SCRIPT = (
        "import glob,json,sys,time\n"
        "n=0\n"
        "for f in glob.glob(sys.argv[1]+'/*.json'):\n"
        "    try: d=json.load(open(f)); end=int(d['started'])+int(d.get('timeout_min') or 1440)*60\n"
        "    except Exception: end=None\n"
        "    if end is None or end>time.time(): n+=1\n"
        "print(n)\n")

    def pending_jobs(self):
        """Registered jobs still within their own timeout. A job past it no longer keeps the stack awake: its watcher (jobwatch) may be
        off on this stack, and the file would otherwise hold the stack up forever (a desktop watch can, for hours).
        A file that cannot be read counts, as before."""
        return self.count_in_brain("jobs", "python3", "-I", "-B", "-c", self.JOBS_SCRIPT, self.jobs_dir)

    def count_in_brain(self, what, *cmd):
        """The number a small script inside the brain prints. When the exec fails (docker slow or busy, the container half up) the answer
        is unknown, and unknown is NOT zero: it counts as 1 (busy) for up to PROBE_UNKNOWN_MAX_S, logged once, then as 0 so a broken
        container cannot hold the stack up for ever. Before, any failure read as 0: "not busy", and a stop could cut a running download."""
        r = docker("exec", "-w", "/", self.brain, *cmd)
        out = (r.stdout or "").strip()
        unknown = self.__dict__.setdefault("_probe_unknown", {})
        if r.returncode == 0:
            try:
                n = int(out or 0)
                if unknown.pop(what, None):
                    log(f"[{self.name}] busy probe {what}: answers again")
                return n
            except ValueError:
                pass
        now = time.time()
        if what not in unknown:
            unknown[what] = now
            log(f"[{self.name}] busy probe {what}: no answer (exit {r.returncode}): counted as busy for up to {PROBE_UNKNOWN_MAX_S // 60} min")
        return 1 if now - unknown[what] < PROBE_UNKNOWN_MAX_S else 0

    BG_SCRIPT = (
        "import glob,json,os,time\n"
        "try: d=json.load(open('/root/.hermes/processes.json'))\n"
        "except Exception: d=[]\n"
        "up=float(open('/proc/uptime').read().split()[0]); hz=os.sysconf('SC_CLK_TCK'); n=0\n"
        "for e in (d if isinstance(d,list) else []):\n"
        "    try:\n"
        "        st=open('/proc/%d/stat'%int(e['pid'])).read().rsplit(')',1)[1].split()\n"
        "        if st[0] not in 'ZX' and (up-int(st[19])/hz)/60<MAXMIN: n+=1\n"
        "    except Exception: pass\n"
        "for p in glob.glob('/root/.hermes/logs/process-results/proc_*.json'):\n"
        "    try:\n"
        "        if time.time()-os.path.getmtime(p)<NOTIFYS and json.load(open(p)).get('notify_on_complete'): n+=1\n"
        "    except Exception: pass\n"
        "for m in glob.glob('/root/.hermes/cache/delegation/live/*/manifest.json'):\n"
        "    try:\n"
        "        for t in json.load(open(m)).get('tasks') or []:\n"
        "            lg=t.get('log') or ''\n"
        "            if t.get('status')=='running' and lg and time.time()-os.path.getmtime(lg)<SUBAGENT_QUIET_S and time.time()-os.path.getmtime(m)<MAXMIN*60: n+=1\n"
        "    except Exception: pass\n"
        "print(n)\n")

    def background_processes(self):
        """How many processes the agent started in the background are still alive (a download, a render, a build), plus the ones that
        ended in the last NOTIFY_GRACE_S with a promised "done" notice (Hermes's process-results receipt, notify_on_complete), plus every
        delegate_task subagent still running (its manifest says "running" and its live transcript moved in the last SUBAGENT_QUIET_S):
        a sleep or an update would halt the whole subagent tree. Hermes
        sends that notice after the receipt, and a stop right then loses it. Without this the waker slept the stack 10 minutes
        after the last turn and killed them. An exec that fails is "unknown", not zero (count_in_brain)."""
        return self.count_in_brain("background", "python3", "-I", "-B", "-c",
                                   self.BG_SCRIPT.replace("MAXMIN", str(self.bg_max_minutes)).replace("NOTIFYS", str(NOTIFY_GRACE_S))
                                   .replace("SUBAGENT_QUIET_S", str(SUBAGENT_QUIET_S)))

    DETACHED_SCRIPT = (
        "import os,re\n"
        "pat=re.compile(r'(^|/)(subs-fetch|subs_new\\.py|jobnight\\.py|yt-dlp|aria2c|ffmpeg|demucs|whisper)( |$)')\n"
        "up=float(open('/proc/uptime').read().split()[0]); hz=os.sysconf('SC_CLK_TCK'); n=0\n"
        "for p in os.listdir('/proc'):\n"
        "    if not p.isdigit() or int(p)==os.getpid(): continue\n"
        "    try:\n"
        "        c=open('/proc/%s/cmdline'%p,'rb').read().replace(b'\\0',b' ').decode(errors='replace').strip()\n"
        "        st=open('/proc/%s/stat'%p).read().rsplit(')',1)[1].split()\n"
        "        if pat.search(c) and st[0] not in 'ZX' and (up-int(st[19])/hz)/60<MAXMIN: n+=1\n"
        "    except Exception: pass\n"
        "print(n)\n")

    def detached_jobs(self):
        """Download/render programs alive in the container that are NOT in processes.json (the agent launched them with nohup or &, so
        background_processes() cannot see them). Before this a stack with six detached downloads would have been stopped 10 minutes
        after the last chat message. Same age cap as background_processes."""
        return self.count_in_brain("detached", "python3", "-I", "-B", "-c", self.DETACHED_SCRIPT.replace("MAXMIN", str(self.bg_max_minutes)))

    def sleep_request(self):
        """The agent's pending `dormir` request as a dict, or None."""
        r = docker("exec", self.brain, "cat", self.sleep_request_path)
        if r.returncode != 0:
            return None
        try:
            return json.loads(r.stdout)
        except ValueError:
            return None

    def clear_sleep_request(self):
        docker("exec", self.brain, "rm", "-f", self.sleep_request_path)

    def compact_before_sleep(self, now=None):
        """True when the idle stop may go ahead now; False while an idle compaction is asked for and running. One request per idle
        period (a new person's turn starts a new one), answered by Hermes in compact_done_path; COMPACT_WAIT_S at most."""
        if not self.compact_tokens:
            return True
        now = now or time.time()
        lh = self.last_human() or 0.0
        if self.compact_req_ts is None:
            if self.compact_done_for is not None and lh <= self.compact_done_for:
                return True                                  # this idle period was handled already
            docker("exec", self.brain, "rm", "-f", self.compact_done_path)
            req = json.dumps({"ts": now, "min_tokens": self.compact_tokens})
            r = docker("exec", self.brain, "sh", "-c", f"printf '%s' '{req}' > {self.compact_req_path}")
            self.compact_done_for = lh
            if r.returncode != 0:
                log(f"[{self.name}] idle compaction: could not write the request, stopping as usual")
                return True
            self.compact_req_ts = now
            log(f"[{self.name}] idle compaction asked before the stop (if the last prompt has >= {self.compact_tokens} tokens)")
            return False
        r = docker("exec", self.brain, "cat", self.compact_done_path)
        try:
            done = json.loads(r.stdout) if r.returncode == 0 else None
        except ValueError:
            done = None
        if isinstance(done, dict) and done.get("ts") == self.compact_req_ts:
            self.compact_req_ts = None
            docker("exec", self.brain, "rm", "-f", self.compact_done_path)
            log(f"[{self.name}] idle compaction: {done.get('status')} (last prompt {done.get('tokens')} tokens, {done.get('seconds')} s)")
            return True
        if now - self.compact_req_ts > COMPACT_WAIT_S:
            log(f"[{self.name}] idle compaction: no answer in {COMPACT_WAIT_S} s, stopping as usual")
            docker("exec", self.brain, "rm", "-f", self.compact_req_path)
            self.compact_req_ts = None
            return True
        return False

    def marker_fresh(self):
        """A cron script that is not an agent (jobpush) is running: its busy marker was touched recently."""
        if not self.busy_marker:
            return False
        r = docker("exec", self.brain, "find", self.busy_marker, "-mmin", f"-{self.busy_marker_minutes}")
        return r.returncode == 0 and bool(r.stdout.strip())

    def busy(self, ignore_gateway=False):
        """Something is happening that a stop would interrupt."""
        return bool(self.busy_reasons(ignore_gateway))

    def busy_reasons(self, ignore_gateway=False):
        """What a stop would interrupt, as codes of BUSY (empty = nothing). ignore_gateway: leave Hermes's own counter out, for a person who
        explicitly asked to sleep: the turn that asked is covered by REQUEST_TURN_GRACE, and a leaked counter must not veto the request."""
        if self.booting or self.stopping or getattr(self, "updating", False) or time.time() < self.cron_hold_until:
            return ["booting_or_cron"]   # an image update (stop + recreate) counts: the RAM guard must not stop its container mid-recreate
        if not self.brain_up():
            return []
        # Still booting, started outside the waker (ops/recreate_hermes.sh after a new image): start_hermes.sh writes the
        # boot config before Hermes's API answers, and a stop 9 s after start cut it short on every redeploy.
        started = self.container_started()
        uptime = time.time() - started if math.isfinite(started) else 1e9
        if uptime < 300 and not http_ok(self.brain, self.brain_api_port):
            return ["finishing_boot"]
        out = []
        if self.task_run_busy():   # an API run (/v1/runs) is not known to raise the gateway's counter: the run record says it is going
            out.append(TASK_RUN_REASON)
        if self.ocio_run_busy():   # an idle-time unit is never cut: the stack stays up until it is over
            out.append(OCIO_RUN_REASON)
        age = self.newest_turn_age()
        if not ignore_gateway:
            active = self.gateway_state().get("active_agents")
            if active and gateway_count_is_phantom(active, age, uptime):
                if not getattr(self, "phantom_logged", False):
                    self.phantom_logged = True
                    log(f"[{self.name}] gateway says {active} active but no turn started for "
                        f"{'over 40' if age is None else int(age // 60)} min: ignored as a stuck counter")
            elif active:
                out.append("agent_turn")
                self.phantom_logged = False
            else:
                self.phantom_logged = False
        if self.marker_fresh():
            out.append("agentless_cron")
        if self.background_processes() > 0:
            out.append("background_processes")
        if self.detached_jobs() > 0:
            out.append("downloads_or_renders")
        if age is not None and age < 120:
            out.append("recent_turn")
        if self.pending_jobs() > 0:
            out.append("registered_jobs")
        return out

    def footprint_mb(self):
        names = [c for c in self.web + [self.brain, self.front] if c and running(c)]
        if not names:
            return 0
        r = docker("stats", "--no-stream", "--format", "{{.MemUsage}}", *names)
        total = 0.0
        for line in r.stdout.splitlines():
            m = re.match(r"([\d.]+)\s*([KMG]i?B)", line)
            if m:
                total += float(m.group(1)) * {"KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "KB": 1 / 1024, "MB": 1, "GB": 1024}[m.group(2)]
        return int(total)

    # ---- boot history ----
    def load_state(self):
        try:
            return json.load(open(self.state_file))
        except (OSError, ValueError):
            return {}

    def save_state(self, **changes):
        with self.state_lock:
            st = {**self.load_state(), **changes}
            tmp = self.state_file + ".tmp"
            try:
                with open(tmp, "w") as f:
                    json.dump(st, f)
                os.replace(tmp, self.state_file)
            except OSError as exc:
                log(f"[{self.name}] could not save state: {exc}")

    def boots(self):
        return self.load_state().get("boots", [])

    def image_id(self):
        """Image id the brain container was created from (changes when ops/recreate_hermes.sh puts a new image in), or None."""
        try:
            return docker("inspect", "-f", "{{.Image}}", self.brain).stdout.strip() or None
        except Exception:
            return None

    def first_on_image(self):
        """True until a boot has been recorded on the container's current image: that boot runs every config set. An image that
        ops/recreate_hermes.sh verified booted and answering (ops/wake/<name>.booted_image) is known too: its config sets already ran,
        so the first real wake is announced with the usual estimate. FIRST_BOOT_S stays for a container the waker never saw boot."""
        img = self.image_id()
        return bool(img) and img != self.load_state().get("image") and img != booted_image_of(self.name)

    def adopt_booted_image(self):
        """Record the image recreate_hermes.sh verified in this stack's state (the next tick after it wrote the file), so the state alone
        says the image is known. At most every 5 minutes, and no docker call while the file already agrees with the state."""
        want = booted_image_of(self.name)
        if not want or want == self.load_state().get("image") or time.time() - self._adopt_at < 300:
            return
        self._adopt_at = time.time()
        if self.image_id() == want:
            self.save_state(image=want)
            log(f"[{self.name}] image {want[7:19]} was verified booted by recreate_hermes.sh: the first wake is announced as a usual one")

    def note_outside_boot(self):
        """Called by tick() for an up brain: a brain the waker did not start (a deploy's or an update's recreate) and nobody has used since
        is a background wake, reason "update" (NOTICES.md: its sleep leaves the 💤 already in the chat; "detailed" hears it, with the
        reason). Each container start is judged once. True when it was marked. Best effort: a failure leaves things as they were."""
        if getattr(self, "wake_why", None):
            return False
        try:
            started = self.container_started()
            if not math.isfinite(started) or started <= self.__dict__.get("outside_seen", 0.0):
                return False
            self.outside_seen = started
            if not outside_boot(started, getattr(self, "brain_started", 0.0), self.last_human()):
                return False
        except Exception as exc:   # (offline shims without a container or a workdir land here too)
            if not self.__dict__.get("_outside_err"):
                self._outside_err = True
                log(f"[{getattr(self, 'name', '?')}] could not tell who started the brain: {type(exc).__name__}")
            return False
        self.wake_why = {"reason": "update", "names": [], "ts": round(started)}
        self.last_wake = dict(self.wake_why)
        self.save_state(last_background_wake=dict(self.wake_why))
        log(f"[{self.name}] brain started outside the waker (deploy, update or recreate) and unused since: a background wake")
        return True

    def boot_estimate(self):
        if self.first_on_image():
            full = self.load_state().get("boots_full", [])[-3:]
            return int(statistics.median(full)) if full else FIRST_BOOT_S
        h = self.boots()[-5:]
        return int(statistics.median(h)) if h else 60

    def record_boot(self, seconds):
        st = self.load_state()
        key = "boots_full" if seconds > FULL_BOOT_S else "boots"
        self.save_state(**{key: (st.get(key, []) + [round(seconds, 1)])[-20:]}, image=self.image_id() or st.get("image"))

    # ---- warm stacks (see "Warm stacks" in the module docstring; the decisions are pure, in warm.py) ----
    def local_offset(self):
        """Seconds from UTC of the person's zone: the stack's tz_offset_min, else the zone its jobs carry (next_run_at), else the host's."""
        if self.tz_offset_min not in (None, ""):
            try:
                return int(float(self.tz_offset_min) * 60)
            except (TypeError, ValueError):
                pass
        offs = [o for _n, o, _d in self.job_info.values() if o is not None]
        if offs:
            return max(set(offs), key=offs.count)
        return host_offset()

    def zone_known(self):
        """Do we know the person's zone (stack setting, or the zone its jobs carry)? Without it the host's zone is a guess, and a host
        left on UTC would send the note at 06:00 local: the inactivity note is then not sent (it must never reach anybody at night)."""
        if self.tz_offset_min not in (None, ""):
            return True
        if any(o is not None for _n, o, _d in self.job_info.values()):
            return True
        return host_offset() != 0

    def last_human(self):
        """The person's newest interaction (epoch) or None: the waker's own human wake times and the router's /workdir/.last_human."""
        return warmlib.merge_human(self.human_ts, read_epoch_file(os.path.join(self.workdir, ".last_human")), time.time())

    def note_human(self, web=False, early=False, arrival=True):
        """A person used the stack (a Telegram message or a web navigation/send that woke it, or a UI request while it is up).
        early: they reached a stack that was ALREADY awake, so whatever woke it (a cron) is no longer the only reason it is up: its
        short idle limit and cron hold end now, or a stop planned for the cron's sake could meet the person's message.
        arrival: they came while ANOTHER wake's boot was in progress, which the boot's owner must know (it ends the same way)."""
        now = time.time()
        self.human_ts = now
        self.wake_why = None          # the person is here now: the next 💤 needs no reason
        if web:
            self.web_ts = now
        if early:
            self.cron_only = False
            self.cron_hold_until = 0.0
        elif arrival and self.booting:
            self.human_arrived = True
        if now - self._human_saved >= 30:   # the state file is not rewritten on every request
            self._human_saved = now
            self.save_state(human_ts=now, web_ts=self.web_ts)

    def brain_rss_mb(self):
        """The brain container's memory in MB (docker stats), read at most every 5 minutes; None when it cannot be read."""
        when, val = self._rss
        if time.time() - when < 300:
            return val
        val = None
        try:
            r = docker("stats", "--no-stream", "--format", "{{.MemUsage}}", self.brain, timeout=30)
            m = re.match(r"([\d.]+)\s*([KMG]i?B)", r.stdout.strip())
            if m:
                val = int(float(m.group(1)) * {"KiB": 1 / 1024, "MiB": 1, "GiB": 1024, "KB": 1 / 1024, "MB": 1, "GB": 1024}[m.group(2)])
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        self._rss = (time.time(), val)
        return val

    def idle_banner(self, text):
        """Set (text) or remove (None) the inactivity banner of a web-only stack in its Open WebUI, through ops/key_check.py (the
        mechanism of the key-alert banner: it logs in as the stack's admin, so it needs Open WebUI up). True when it worked."""
        args = ["--banner", "off"] if text is None else ["--banner", "set", "--banner-text", text]
        try:
            r = subprocess.run([sys.executable, KEY_CHECK, *args, "--stack", self.name, "--banner-id", IDLE_BANNER_ID],
                               capture_output=True, text=True, timeout=120)
            return r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def send_idle_notice(self, last_human, arrival=False):
        """The inactivity note, once for this idle stretch: Telegram through the stack's own bot to the allowed people, or (a stack
        with no bot) a dismissible banner in its Open WebUI. Runs in a thread (Telegram and Open WebUI can be slow). On success the
        notice time is kept in the state and in /workdir/.idle_notice, which tells the router not to ask its own idle question."""
        try:
            hours = (time.time() - last_human) / 3600
            text = warmlib.notice_text(notice_lang(None, self.lang), hours)
            sent = self.tell_person(text) > 0 if self.tg_on else self.idle_banner(text)
            if sent:
                now = time.time()
                # The stretch is the one that began with the use at `last_human`: stamp the note just after it, not at the (later) send
                # time. A person who wrote while the send was in flight has a newer last_human, so their NEXT idle stretch is not
                # taken for already told.
                self.notice_ts = min(now, last_human + 1)
                self.save_state(notice_ts=self.notice_ts, **({} if self.tg_on else {"notice_banner": True}))
                self.banner_live = self.banner_live or not self.tg_on
                if arrival:                      # set as the person arrives: their own page loads follow, it stays 2 minutes of use
                    self.banner_set_ts = now
                if not write_epoch_file(os.path.join(self.workdir, ".idle_notice"), now):
                    log(f"[{self.name}] could not write {self.workdir}/.idle_notice: the router may ask its own idle question too")
                log(f"[{self.name}] inactivity note sent ({hours:.0f} h since the last use, {'telegram' if self.tg_on else 'web banner'})")
            else:
                self.notice_retry_at = time.time() + 600
                log(f"[{self.name}] inactivity note not delivered, retrying in 10 min")
        except Exception as exc:
            self.notice_retry_at = time.time() + 600
            log(f"[{self.name}] inactivity note failed: {type(exc).__name__}")
        finally:
            self.notice_inflight = False

    def arrival_notice_due(self):
        """A web-only person opens the page after a long gap. The note was decided only while the web was awake, and the web sleeps after
        10 idle minutes, so in practice it almost never showed. Decided here with the use BEFORE this arrival (the wake
        is about to move it to now): the last use (epoch) when the note is due, else None. Same rules as the tick: 6-24 h, day hours, a
        known zone, once per idle stretch, never with Telegram (that note goes to the chat)."""
        if self.tg_on or getattr(self, "notice_inflight", False) or self.quiet() or not self.zone_known():
            return None
        lh = self.last_human()
        try:
            after_h = float(warm_cfg("notice_after_hours", self.notice_after_hours))
        except (TypeError, ValueError):
            after_h = warmlib.DEFAULTS["notice_after_hours"]
        if lh and warmlib.notice_decision(time.time(), lh, self.notice_ts, self.local_offset(), warm_cfg("day_hours", self.day_hours), after_h,
                                          float(warm_cfg("warm_hours"))):
            return lh
        return None

    def clear_idle_banner(self):
        """The person is back: take the inactivity banner down (best effort, in a thread)."""
        try:
            if self.idle_banner(None):
                self.banner_live = False
                self.save_state(notice_banner=False)
            else:
                self.notice_retry_at = time.time() + 600   # Open WebUI not answering: not every tick
        finally:
            self.notice_inflight = False

    def warm_tick(self, web_up, brain_up):
        """For a warm stack that is being kept up: the daily refresh and the inactivity note. True when it stopped the stack.
        The stop goes through this tick (never from another thread) and re-checks for a person right before `docker stop`."""
        if not (brain_up and self.warm_eligible and (self.warm_kept or is_always(self))):   # an always stack with "warm" gets them too
            return False
        now = time.time()
        lh = self.last_human()
        if lh is None:
            return False
        offset, act0 = self.local_offset(), self.last_activity
        try:
            hour = int(warm_cfg("refresh_hour", self.refresh_hour))
        except (TypeError, ValueError):
            hour = warmlib.DEFAULTS["refresh_hour"]
        today = warmlib.local_parts(now, offset)[1]
        reason = warmlib.refresh_decision(
            now, offset, hour, self.refresh_day, now - lh, now - act0,
            lambda: now - self.container_started(), self.busy, self.brain_rss_mb, warm_cfg("refresh_rss_mb"),
            warm_cfg("refresh_min_uptime_hours"), float(warm_cfg("refresh_idle_minutes")) * 60)
        if reason and is_always(self) and self.always_held():   # held (canary pin, hold file, recreate): the auto-start would not bring it back
            reason = None
        if reason:
            if not warmlib.stop_still_ok(lh, act0, self.last_human(), self.last_activity, self.booting, self.stopping):
                log(f"[{self.name}] warm refresh ({reason}) cancelled: somebody came back while it was being decided")
                return False
            log(f"[{self.name}] warm refresh ({reason}): the person has not used it for {int((now - lh) // 60)} min, restarting it fresh")
            if web_up:
                self.sleep_web()   # slow (up to 20 s per container): what follows looks again before the brain is touched
                if self.busy():
                    log(f"[{self.name}] warm refresh ({reason}) cancelled: something started while the web tier stopped")
                    return True
            def quiet():   # asked under the wake lock, right before `docker stop`: no I/O beyond one tiny file
                return warmlib.stop_still_ok(lh, act0, self.last_human(), self.last_activity, self.booting, self.stopping)
            if self.sleep_brain(recheck=quiet) is False:
                log(f"[{self.name}] warm refresh ({reason}) cancelled: somebody came back right before the stop")
                return True
            self.announce_sleep(why={"reason": "refresh"}, cause="refresh")   # a warm stack restarted fresh: the 💤 says it was the daily refresh
            self.warm_kept = False
            if reason == "daily":
                self.refresh_day = today
                self.save_state(refresh_day=today)
            return True
        try:
            after_h = float(warm_cfg("notice_after_hours", self.notice_after_hours))
        except (TypeError, ValueError):
            after_h = warmlib.DEFAULTS["notice_after_hours"]
        if (not self.notice_inflight and now >= self.notice_retry_at and (self.tg_on or web_up)
                and not self.quiet() and self.zone_known()
                and warmlib.notice_decision(now, lh, self.notice_ts, offset, warm_cfg("day_hours", self.day_hours), after_h,
                                            float(warm_cfg("warm_hours")))
                and not self.busy()):
            self.notice_inflight = True
            threading.Thread(target=self.send_idle_notice, args=(lh,), daemon=True).start()
        return False

    def drop_stale_banner(self, web_up):
        """A web-only person came back after the inactivity banner: remove it."""
        if not (self.banner_live and web_up and not self.notice_inflight and self.notice_ts) or time.time() < self.notice_retry_at:
            return
        lh = self.last_human()
        # 2 minutes of use after the banner went up: set on arrival, the person's own page loads come right after it
        if lh and lh > max(self.notice_ts, getattr(self, "banner_set_ts", 0) + 120):
            self.notice_inflight = True
            threading.Thread(target=self.clear_idle_banner, daemon=True).start()

    # ---- updates that reach warm stacks (see "Updates" in the module docstring; the decisions are pure, in updates.py) ----
    def pending_path(self):
        return os.path.join(STATE_DIR, f"{self.name}.update_pending")

    def canary_path(self):
        return os.path.join(STATE_DIR, f"{self.name}.canary")

    def canary_pinned(self):
        """True while ops/wake/<name>.canary exists (`ops/pipeline.sh canary`): this stack runs a test build on purpose and must keep it.
        Logs once per marker what it is pinned to. The marker's existence decides; an unreadable one pins as well."""
        if not os.path.exists(self.canary_path()):
            self.canary_logged = False
            return False
        if not self.canary_logged:
            self.canary_logged = True
            try:
                with open(self.canary_path(), "rb") as f:
                    info = updatelib.parse_canary(f.read(updatelib.PENDING_MAX_BYTES).decode("utf-8", "replace"))
            except OSError:
                info = updatelib.parse_canary("")
            log(f"[{self.name}] pinned to the canary image {info['image'] or '(marker unreadable)'}: no update to latest is planned or applied "
                f"while {os.path.basename(self.canary_path())} exists (ops/pipeline.sh canary-undo {self.name} ends it)")
        return True

    def read_update_pending(self):
        """The usable note ops/redeploy_router.sh left in ops/wake/<name>.update_pending ({"image", "ts"}), or None."""
        try:
            with open(self.pending_path(), "rb") as f:
                raw = f.read(updatelib.PENDING_MAX_BYTES + 1)
        except OSError:
            return None
        if len(raw) > updatelib.PENDING_MAX_BYTES:
            return None
        return updatelib.parse_pending(raw.decode("utf-8", "replace"))

    def clear_update_pending(self, image):
        """Remove the note, unless a newer deploy rewrote it for another image meanwhile (that one is still to be applied)."""
        cur = self.read_update_pending()
        if cur is not None and not updatelib.same_image(cur["image"], image):
            return
        try:
            os.unlink(self.pending_path())
        except OSError:
            pass

    def update_blocked(self, brain_up):
        """Why an update must not start now (a string), or "": a boot, stop or update anywhere (people entering and updates both boot
        a brain: never together), or not enough free memory for one more boot."""
        if any(getattr(o, "booting", False) or getattr(o, "queued", False) or getattr(o, "stopping", False) or getattr(o, "updating", False)
               for o in list(STACKS.values()) + [self]):
            return "a boot, stop or update is in progress"
        if RECREATE_LOCK.locked():
            return "another update is running"
        if not brain_up and alwayslib.over_cap([is_always(o) for o in STACKS.values() if o is not self and o.brain_up()],
                                               int(CFG.get("max_awake", 99)), True, is_always(self)):
            return "max_awake brains are running"   # the recreate boots a brain: the same cap as a person's wake
        if not updatelib.memory_ok(mem_available_mb(), self.est_brain_mb, CFG.get("reserve_mb", 1500), brain_up):
            return "not enough free memory"
        return ""

    def brain_exists(self):
        """Does the brain container exist (running or not)? A recreate that failed halfway can leave none."""
        try:
            return docker("inspect", "-f", "{{.State.Running}}", self.brain).returncode == 0
        except Exception:
            return True   # unknown: do not claim the stack is gone

    def person_level(self):
        """How much the person hears from the host (NOTICES.md): "critical", "normal" (the default) or "detailed", from "verbosity" in
        the stack's prefs file (`gateway pref verbosidad`); the older "verbose": true reads as "detailed". No file = the person never
        chose: "normal". A file that is there but cannot be read (root-only on the NFS workdir: people who chose "critical" got 💤
        notes) or parsed = "critical", the quietest level, never "normal": a person who chose quiet must not hear the machinery because
        the host cannot read their choice. That case is logged once per stack and cause."""
        path = os.path.join(self.workdir, ".prefs.json")
        try:
            with open(path) as f:
                d = json.load(f)
        except FileNotFoundError:
            self.prefs_unreadable(None)
            return "normal"
        except (OSError, ValueError, AttributeError, TypeError) as exc:
            self.prefs_unreadable(f"{type(exc).__name__}" + (f" (errno {exc.errno})" if isinstance(exc, OSError) and exc.errno else ""))
            return "critical"
        if not isinstance(d, dict):
            self.prefs_unreadable("not a JSON object")
            return "critical"
        self.prefs_unreadable(None)
        v = d.get("verbosity")
        if v in VERBOSITY_LEVELS:
            return v
        return "detailed" if d.get("verbose") is True else "normal"

    def prefs_unreadable(self, cause):
        """Log, once per stack and cause, that the prefs file could not be read (cause) or reads again (None)."""
        prev = self.__dict__.get("_prefs_cause")
        if cause == prev:
            return
        self._prefs_cause = cause
        if cause:
            log(f"[{getattr(self, 'name', '?')}] cannot read {os.path.join(self.workdir, '.prefs.json')}: {cause}; the person is treated as "
                f"verbosity \"critical\" (quietest) until it reads again (the file must be 0644: see NOTICES.md)")
        elif prev:
            log(f"[{getattr(self, 'name', '?')}] .prefs.json reads again: the person's own verbosity applies")

    def person_lang(self):
        """The person's reply language (/language, "lang" in the stack's prefs file) when it is one we write in, else the stack's."""
        try:
            with open(os.path.join(self.workdir, ".prefs.json")) as f:
                lang = (json.load(f) or {}).get("lang")
        except (OSError, ValueError, AttributeError, TypeError):
            lang = None
        return notice_lang(lang, self.lang)

    def quiet(self):
        """critical only: the person hears nothing about the machinery (💤, 🧊, ⏳, ✅, idle and cron notes), only answers and real problems."""
        return self.person_level() == "critical"

    def person_verbose(self):
        """Update notes are opt-in per person (level "detailed"): by default nobody is told that an update happened or when the
        stack is back; it just keeps working. The update itself, the grace period and the ETA bookkeeping are the same either way."""
        return self.person_level() == "detailed"

    def send_update_notice(self, minutes=None):
        try:
            sent = self.tell_person(updatelib.notice_text(notice_lang(None, self.lang), minutes))
            log(f"[{self.name}] update note {'sent' if sent else 'not delivered (the update goes ahead)'}")
        except Exception as exc:
            log(f"[{self.name}] update note failed: {type(exc).__name__}")

    def update_tick(self, web_up, brain_up):
        """An update is waiting for this stack (ops/wake/<name>.update_pending, left by redeploy_router.sh for a stack it found awake).
        Called from tick(). True when this tick began the update (the stack was stopped or the recreate started): the idle rule must not
        run on the same facts. Every earlier step only plans: idle for update_idle_seconds, not busy, nothing booting anywhere, then the
        note (Telegram stacks, day hours) and update_grace_seconds in which any use cancels the plan until the next idle window; the stop
        is the re-checked one the daily refresh uses. An awake stack that is not kept warm is left to the idle rule: once it sleeps the
        update is applied to the stopped container (no note, no grace: nobody is there). A canary-pinned stack gets none of it."""
        if self.canary_pinned():
            self.update_grace = None
            return False
        if not os.path.exists(self.pending_path()):
            self.update_grace = None
            return False
        pending = self.read_update_pending()
        if pending is None:
            if not self.update_bad_logged:
                self.update_bad_logged = True
                log(f"[{self.name}] {os.path.basename(self.pending_path())} is not a usable update note: ignored")
            return False
        self.update_bad_logged = False
        fast = bool(getattr(self, "fast_rolling", False))
        if brain_up and not (fast or (self.warm_eligible and self.warm_kept) or is_always(self)):   # an always brain is never stopped by the idle rule either
            self.update_grace = None
            return False
        cur = self.image_id()
        if cur and updatelib.same_image(pending["image"], cur):   # applied meanwhile (by hand, or by an earlier try that failed its checks)
            self.clear_update_pending(pending["image"])
            self.update_grace = None
            st = self.load_state()
            if st.get("update_alerted") and booted_image_of(self.name) and updatelib.same_image(booted_image_of(self.name), cur):
                ops("resolve", f"update:{self.name}:failed", f"{self.name}: the update is applied")
            self.save_state(update_retry_at=0, update_failed=None, update_noticed=None, update_alerted=None)
            log(f"[{self.name}] update: the container already runs the pending image, note removed")
            return False
        now = time.time()
        st = self.load_state()
        retry_at = state_float(st, "update_retry_at") if st.get("update_failed") == pending["image"] else 0.0
        lh, act0 = self.last_human(), self.last_activity
        idle_s, grace_s = updatelib.timing(fast, update_cfg)
        what, why = updatelib.update_step(
            now, updatelib.pending_needed(pending, cur), retry_at, self.update_blocked(brain_up), self.update_grace, lh, act0,
            idle_s, grace_s, self.busy)
        if what == "reset":
            log(f"[{self.name}] update postponed to the next idle window ({why})")
            self.update_grace = None
            return False
        if what in ("none", "wait"):
            return False
        if what == "start":
            snap = {"t0": now, "human0": lh or 0, "act0": act0}
            if brain_up:
                self.update_grace = snap
                offset = self.local_offset()
                recent = fast and bool(lh) and now - lh < 1800
                if updatelib.notice_wanted(update_cfg("update_notice") is not False and self.person_verbose(), self.tg_on,
                                           warmlib.in_day_hours(now, offset, warm_cfg("day_hours", self.day_hours)), self.zone_known(),
                                           st.get("update_noticed") == pending["image"], recent):
                    self.save_state(update_noticed=pending["image"])
                    eta = updatelib.eta_minutes(st.get("update_last_s"), update_cfg("update_eta_default_seconds")) if fast else None
                    threading.Thread(target=self.send_update_notice, args=(eta,), daemon=True).start()
                log(f"[{self.name}] update to {pending['image'][:19]} planned: idle, not busy; it starts in "
                    f"{int(grace_s)} s unless the person comes back" + (" (fast rolling)" if fast else ""))
                return False
            return self.begin_update(pending, web_up, brain_up, snap)   # asleep: nobody to tell or to wait for
        return self.begin_update(pending, web_up, brain_up, self.update_grace)   # "apply"

    def begin_update(self, pending, web_up, brain_up, snap):
        """Take the locks, stop the brain (when up) through the same re-checked path as the daily refresh (sleep_brain(recheck=...) under the
        wake lock: a person's wake and this stop cannot cross), then hand the recreate to a thread. `updating` is set under the wake lock
        together with the stop, so wake() waits for the update instead of starting a container that is about to be recreated. True when it
        did something (stopped the stack or started the recreate)."""
        if not RECREATE_LOCK.acquire(blocking=False):
            return False
        if not BOOT_SEM.acquire(blocking=False):   # max_parallel_boots: a recreate is a boot
            RECREATE_LOCK.release()
            return False
        handed = False
        try:
            def quiet():   # asked under the wake lock, right before the stop (or, for a stopped brain, before the recreate)
                ok = warmlib.stop_still_ok(snap["human0"], snap["act0"], self.last_human(), self.last_activity, self.booting, self.stopping)
                if ok:
                    self.updating = True
                return ok
            if brain_up:
                if web_up:
                    self.sleep_web()   # slow: what follows looks again before the brain is touched
                    if self.busy():
                        log(f"[{self.name}] update cancelled: something started while the web tier stopped")
                        self.update_grace = None
                        return True
                snap_fn = getattr(self, "live_snapshot", None)   # (getattr: the offline tests' shims copy only some methods)
                cut = snap_fn() if snap_fn else None   # what the restart will cut, named for the person's next message (router: update note)
                if self.sleep_brain(recheck=quiet) is False:
                    log(f"[{self.name}] update cancelled: somebody came back right before the stop")
                    self.update_grace = None
                    return True
                if self.brain_up():   # docker stop did not take: nothing to recreate (the script refuses a running container)
                    log(f"[{self.name}] update: the brain is still up after docker stop, trying again later")
                    self.save_state(update_retry_at=time.time() + 600, update_failed=pending["image"])
                    self.update_grace = None
                    return True
                if getattr(self, "write_update_note", None):
                    self.write_update_note(pending, cut)
                if is_always(self) and not getattr(self, "always_suspended", False):
                    log(f"[{self.name}] update: always-on, no 💤 (it is back up within seconds of the recreate)")
                else:
                    self.announce_sleep(why={"reason": "update"}, cause="update")   # it stays asleep after the update, until the person's next message
            else:
                with self.wake_lock:
                    if self.booting or not quiet():
                        return False
                if getattr(self, "write_update_note", None):
                    self.write_update_note(pending, None)   # asleep: nothing was cut, only the version changed
            threading.Thread(target=self.apply_update, args=(pending,), daemon=True).start()
            handed = True
            return True
        finally:
            if not handed:
                self.updating = False
                BOOT_SEM.release()
                RECREATE_LOCK.release()

    def apply_update(self, pending):
        """Thread: run ops/recreate_hermes.sh for this (stopped) stack, then record the outcome. Releases the locks and `updating`."""
        try:
            log(f"[{self.name}] update: recreating from the image {pending['image'][:19]}")
            t0 = time.time()
            rc, timed_out, line = run_recreate(self.name, float(update_cfg("update_timeout_seconds")))
            self.finish_update(pending, rc, timed_out, line, time.time() - t0)
            if updatelib.failure_decision(rc, timed_out)[0] == "ok" and not is_always(self):
                self.sleep_after_update(t0)
        except Exception as exc:
            self.finish_update(pending, None, False, f"waker error: {type(exc).__name__}")
        finally:
            # a recreate boots the container once: a full idle period before the idle rule may stop it again, so a person's message that
            # arrived meanwhile is not cut. After that the stack sleeps until the next message (warm state lives in the workdir).
            self.last_activity = time.time()
            self.update_grace = None
            self.updating = False
            BOOT_SEM.release()
            RECREATE_LOCK.release()

    def sleep_after_update(self, since):
        """A stack that was stopped for its update goes back to sleep at once when nobody came during the recreate: recreate_hermes.sh
        boots the container to verify it, and the idle rule used to keep it up a whole idle period, so a person who had just asked
        their bot to sleep saw it awake again (seen twice in one night). Somebody who wrote meanwhile keeps it up as
        before (the check runs under the wake lock). No new 💤: the one posted before the update stands. Always-on stacks are not
        called here. Best effort: a failure leaves the idle rule to do it."""
        try:
            if not self.brain_up():
                return
            def nobody():
                lh = self.last_human()
                return not self.booting and (lh is None or lh < since)
            if self.sleep_brain(recheck=nobody) is not False and not self.brain_up():
                log(f"[{self.name}] update: back to sleep at once (nobody came during the recreate)")
        except Exception as exc:
            log(f"[{self.name}] update: could not put it back to sleep ({type(exc).__name__}); the idle rule will")

    def live_snapshot(self):
        """[names] of what runs in the brain now (live_items) plus "subagent" per live delegation; None when the brain cannot be asked."""
        try:
            r = docker("exec", self.brain, "ps", "-eo", "args", timeout=10)
            if r.returncode != 0:
                return None
            items = live_items(r.stdout)
            d = docker("exec", self.brain, "sh", "-c", "ls -d /root/.hermes/cache/delegation/live/*/ 2>/dev/null | wc -l", timeout=10)
            n = int((d.stdout or "0").strip() or 0) if d.returncode == 0 else 0
            return items + ["subagent"] * min(n, 5)
        except Exception:
            return None

    def write_update_note(self, pending, cut):
        """The person's next message gets one line about the update (router.py: update note): what it cut, or only that it happened.
        Written into the stack's workdir (the router reads it there), atomically. Never raises: a missing note only loses that line."""
        try:
            body = json.dumps({"t": round(time.time()), "image": str(pending.get("image", ""))[:19],
                               "cut": cut if isinstance(cut, list) else [], "known": cut is not None})
            fd, tmp = tempfile.mkstemp(prefix=".stamp.", dir=self.workdir)
            with os.fdopen(fd, "w") as f:
                f.write(body)
            os.chmod(tmp, 0o644)
            os.replace(tmp, os.path.join(self.workdir, ".update-interrupted.json"))
            log(f"[{self.name}] update note: {len(cut or [])} item(s) cut" + (f" ({', '.join(cut[:5])})" if cut else ""))
        except Exception as exc:
            log(f"[{self.name}] update note not written ({type(exc).__name__})")

    def browser_left(self):
        """True once the person closed the chat (web_gone over the live connections of the Open WebUI container). The state resets when
        the web tier is not running, so each start of the tier begins with "no tab seen yet"."""
        ui = next((w for w in getattr(self, "web", []) if "open-webui" in w), None)
        if not ui:
            return False
        r = docker("exec", ui, "cat", "/proc/net/tcp", "/proc/net/tcp6", timeout=10)
        conns = count_live_conns(r.stdout) if r.returncode == 0 else None
        st = getattr(self, "web_gone_st", None)
        if not st or st.get("started") != self.web_started:   # a new start of the web tier: no tab seen yet
            st = {"started": self.web_started}
        gone, self.web_gone_st = web_gone(st, conns, time.time())
        if gone:
            self.web_gone_st = None
        return gone

    def booted_for_check(self):
        """True when the brain up now was booted by a recreate (a deploy, an image update: a background wake with reason "update") and
        nobody used it since. Any doubt (no start time, an error) is False: the stack is then treated as started on purpose."""
        try:
            return recreate_sleep_candidate(getattr(self, "wake_why", None), False, False, self.container_started(), self.last_human())
        except Exception:
            return False

    def sleep_after_recreate(self, keep_brain):
        """tick(): a brain that a recreate booted and nobody used (recreate_sleep_candidate) is stopped once the recreate script has
        released its lock (its checks are over) and nothing is running in it. The stop goes through sleep_brain() with the same recheck
        under the wake lock as an update's (sleep_after_update): a person who wrote meanwhile keeps it up. No 💤: the background wake left
        the one already in the chat. True when it stopped the brain."""
        try:
            started = self.container_started()
            # an always stack a person put to sleep (/sleep) is treated as an on-demand one here: the recreate's boot does not undo the request
            keeps_up = is_always(self) and not getattr(self, "always_suspended", False)
            if not recreate_sleep_candidate(getattr(self, "wake_why", None), keeps_up, keep_brain, started, self.last_human()):
                return False
            # Hermes's own counter is left out when no turn has started since this boot: after some deploy recreates (~7% of boots
            # when measured) it read 1 with nothing running, and the brain stayed up the whole PHANTOM_AFTER (20 min) before sleeping.
            # Real work in a fresh boot starts a turn (a cron's too) or shows in the other busy reasons (processes, jobs, runs, markers).
            if recreate_lock_state(self.name) or self.busy(ignore_gateway=not self.turn_since(started)):
                return False
            def nobody():
                lh = self.last_human()
                return not self.booting and (lh is None or lh < started)
            if self.sleep_brain(recheck=nobody) is False:
                return False
            up = self.brain_up()
            seen_after_stop(self, False, up)
            if not up:
                log(f"[{self.name}] back to sleep right after its recreate (nobody used it since the boot)")
            return True
        except Exception as exc:
            log(f"[{self.name}] could not put a recreated brain back to sleep ({type(exc).__name__}); the idle rule will")
            return False

    def finish_update(self, pending, rc, timed_out, line, elapsed=None):
        """Record a recreate's outcome. PASS: the note is removed (recreate_hermes.sh wrote booted_image). FAIL: the note stays, the operator
        is alerted ONCE per pending image, the next try is a day away; the container is whatever the script left (it refuses a running one and
        removes booted_image on a FAIL). A container that was running after all (exit 3) is not a failure: tried again at the next idle window."""
        verdict, again = updatelib.failure_decision(rc, timed_out)
        key = f"update:{self.name}:failed"
        if verdict == "ok":
            self.clear_update_pending(pending["image"])
            self.save_state(update_retry_at=0, update_failed=None, update_noticed=None, update_alerted=None,
                            **({"update_last_s": max(1, round(elapsed))} if elapsed else {}))   # what the next note will promise (updates.eta_minutes)
            ops("resolve", key, f"{self.name}: the update is applied")
            log(f"[{self.name}] update applied ({line or 'PASS'}); " + ("always-on: it runs again on the new image" if is_always(self) and not getattr(self, "always_suspended", False)
                                                                        else "it stays asleep until the person's next message"))
        elif verdict == "busy":
            self.save_state(update_retry_at=time.time() + again, update_failed=pending["image"])
            log(f"[{self.name}] update: the container was running after all, trying again at the next idle window")
        else:
            retry = time.time() + float(update_cfg("update_retry_seconds"))
            first = self.load_state().get("update_alerted") != pending["image"]
            self.save_state(update_retry_at=retry, update_failed=pending["image"], update_alerted=pending["image"])
            log(f"[{self.name}] update FAILED ({'timeout' if timed_out else 'exit ' + str(rc)}): {line}; note kept, next try in "
                f"{int(float(update_cfg('update_retry_seconds')) // 3600)} h")
            if first:
                gone = "" if self.brain_exists() else (" THE CONTAINER DOES NOT EXIST: the stack is down until it is recreated by hand "
                                                       "(docker compose up -d --no-deps, see ops/recreate_hermes.sh).")
                ops("alert", key, f"⚠️ {self.name}: could not apply the Hermes update "
                                  f"({'timed out' if timed_out else 'exit ' + str(rc)}). {line}{gone} Retrying in a day; check with "
                                  f"ops/recreate_hermes.sh {self.name}.")

    # ---- telegram ----
    def tg(self, method, params=None, timeout=20):
        if self.tg_api:
            ip = (ips(self.tg_api) or [None])[0]
            if not ip:
                raise RuntimeError("telegram-bot-api container has no IP")
            base = f"http://{ip}:{self.tg_api_port}"
        else:
            base = "https://api.telegram.org"
        req = urllib.request.Request(f"{base}/bot{self.tg_token}/{method}",
                                     data=json.dumps(params or {}).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)

    def say(self, chat_id, text, silent=True):
        """Truthy when Telegram accepted the message (its message_id when Telegram gave one). a 200 with ok=false used to pass as sent,
        and a send that worked left no line at all. silent (the default): no sound on the person's phone. Everything the waker says is
        a status (booting, waiting for a turn, ready, a warning, asleep); the ANSWERS come from Hermes and are the only messages that
        should make a sound."""
        try:
            r = self.tg("sendMessage", {"chat_id": chat_id, "text": text, **({"disable_notification": True} if silent else {})}, timeout=15)
            if isinstance(r, dict) and r.get("ok") is False:
                log(f"[{self.name}] sendMessage refused: {str(r.get('error_code'))} {str(r.get('description'))[:80]}")
                return False
            mid = r.get("result", {}).get("message_id") if isinstance(r, dict) and isinstance(r.get("result"), dict) else None
            return mid if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0 else True
        except Exception as exc:  # never log the URL: it carries the bot token
            log(f"[{self.name}] sendMessage failed: {tg_error_text(exc)}")   # Telegram answers a refusal (403 blocked, 400) as an HTTP error
            return False

    def say_once(self, chat_id, kind, text):
        """A note about a wake, once per pending Telegram message and chat: the retries of the same message (and a waker restart in
        between: the record is in the state file) say nothing again. A send that failed is not recorded. No pending message: just said."""
        uid = self.__dict__.get("pending_update")
        if uid is None:
            return self.say(chat_id, text)
        told = self.load_state().get("told")
        kinds = list(told.get("kinds") or []) if isinstance(told, dict) and told.get("update") == uid else []
        key = f"{kind}:{chat_id}"
        if key in kinds:
            return True
        sent = self.say(chat_id, text)
        if sent:
            self.save_state(told={"update": uid, "kinds": kinds + [key]})
        return sent

    def tell_person(self, text):
        """A short note to the people allowed on this stack's bot (the waker is the only one who knows a sleep request failed).
        Returns how many accepted it (0 when Telegram is off or nobody is allowed)."""
        if not self.tg_on:
            return 0
        return sum(1 for uid in self.tg_allowed if self.say(uid, text))

    def notes_lock(self):
        return self.__dict__.setdefault("_notes_lock", threading.Lock())

    def tg_retry(self, method, params, tries=1, wait=2.0):
        """A Telegram call tried up to `tries` times (right after a resume the network and the Bot API bridges take a few seconds).
        A 4xx answer (message already gone, not modified) is final. True when Telegram took it."""
        for i in range(tries):
            try:
                r = self.tg(method, params, timeout=10)
                return not (isinstance(r, dict) and r.get("ok") is False)
            except urllib.error.HTTPError as exc:
                if 400 <= exc.code < 500 and exc.code != 429:
                    return False
            except Exception:
                pass
            if i < tries - 1:
                time.sleep(wait)
        log(f"[{self.name}] {method} failed after {tries} tries")   # never log the URL: it carries the bot token
        return False

    def post_notes(self, kind, text, lang, why=None):
        """The same silent note to every allowed person; the ids go to the state file so a wake or a resume can delete or edit them
        (with the wake's reason, so an edit keeps it)."""
        ids = {}
        for uid in sorted(self.tg_allowed):
            r = self.say(uid, text, silent=True)
            if r:
                ids[uid] = r if r is not True else None
        kept = {u: m for u, m in ids.items() if m}
        self.save_state(sleep_notes=dict({"kind": kind, "lang": lang, "ids": kept}, **({"why": why} if why else {})) if kept else {})
        return len(ids)

    def drop_notes(self, tries=1):
        """Delete the stored notes (caller holds notes_lock). Best effort: Telegram lets a bot delete its own messages for 48 h."""
        ids = notes_ids(self.load_state().get("sleep_notes"))
        if not ids:
            return
        self.save_state(sleep_notes={})
        if self.tg_on:
            for uid, mid in ids.items():
                self.tg_retry("deleteMessage", {"chat_id": uid, "message_id": mid}, tries)

    def edit_notes(self, text, tries=1):
        for uid, mid in notes_ids(self.load_state().get("sleep_notes")).items():
            self.tg_retry("editMessageText", {"chat_id": uid, "message_id": mid, "text": text}, tries)

    def announce_sleep(self, request_lang=None, why=None, cause=None):
        """The silent "💤 Dreaming · <boot time>" to each allowed person once the brain is really down; returns how many accepted it.
        An older note still there (a wake that never got ready) is deleted first: one note per chat at most.
        why: {"reason": ...} for this sleep (an update, a daily refresh); None = what woke the stack if it was not the person
        (self.wake_why); False = nothing (the person asked for the sleep). cause: why it sleeps now ("idle", "ram", "request", "update",
        "refresh"). At the "detailed" level (the operator's diagnosis) every 💤 names what woke the stack, the person included, and the
        cause, and a background wake posts its own 💤 too."""
        if self.quiet():   # critical only: the person is not told the machine sleeps (a 💤 left from before the switch goes)
            self.wake_why = None
            with self.notes_lock():
                self.drop_notes()
            return 0
        detailed = self.person_level() == "detailed"
        bg_why = getattr(self, "wake_why", None)
        if isinstance(bg_why, dict) and bg_why.get("ts") and getattr(self, "last_human", None):
            lh = self.last_human()   # the router's stamp too: a person who chatted with the awake bot (Telegram goes straight to Hermes)
            if lh and lh > float(bg_why["ts"]):
                bg_why = None
        # A sleep that follows a background wake (a scheduled job, a board task, an auto-start, a deploy's or an update's boot) leaves the
        # chat alone at "normal", also when this sleep has its own reason (the update's stop); only the person's request (why=False) does not.
        background = why is not False and bool(bg_why) and not detailed
        # Reasons (what woke it, why it slept) are the operator's diagnosis: "detailed" only. An update or a refresh is never named to
        # anyone else: testers do not need to know.
        why = dict(why or getattr(self, "last_wake", None) or {}, person=True, cause=cause) if detailed else None
        self.wake_why = None
        if not self.tg_on or self.brain_up():
            return 0
        if background and notes_ids(self.load_state().get("sleep_notes")):
            log(f"[{self.name}] sleep after a background wake ({bg_why.get('reason')}): the 💤 already in the chat stays, nothing sent")
            return 0
        with self.notes_lock():
            self.drop_notes()
            lang = notice_lang(request_lang, self.lang)
            n = self.post_notes("zzz", sleep_notice(True, lang, self.boot_estimate(), why or None), lang, why or None)
        log(f"[{self.name}] sleep notice: accepted by {n} of {len(self.tg_allowed)} allowed person(s)"
            + (f", woken for {why.get('reason')}" if why else ""))
        return n

    def clear_sleep_notes(self):
        """Delete the notes of the last sleep: the stack is awake again."""
        with self.notes_lock():
            self.drop_notes()

    def host_freezing(self, resume_s):
        """The host is about to suspend: an awake brain (an always stack) gets "🧊 Frozen · <resume>", a 💤 already there is edited
        to add the resume to its boot time."""
        if not self.tg_on or self.quiet():
            return
        with self.notes_lock():
            notes = self.load_state().get("sleep_notes") or {}
            lang = notes.get("lang") or notice_lang(None, self.lang)
            if self.brain_up():
                self.drop_notes()
                n = self.post_notes("ice", frozen_notice(lang, resume_s), lang)
                log(f"[{self.name}] host suspending: frozen note accepted by {n} of {len(self.tg_allowed)} allowed person(s)")
            elif notes.get("kind") == "zzz":
                self.edit_notes(sleep_notice(True, lang, self.boot_estimate() + resume_s, notes.get("why")))

    def host_resumed(self):
        """Back from a suspend the hook announced: the 🧊 goes, a 💤 gets its plain boot time back. Retried while the network and the
        Bot API bridges come back (a few seconds)."""
        if not self.tg_on:
            return
        with self.notes_lock():
            notes = self.load_state().get("sleep_notes") or {}
            if notes.get("kind") == "ice":
                self.drop_notes(tries=30)
            elif notes.get("kind") == "zzz" and not self.brain_up():
                self.edit_notes(sleep_notice(True, notes.get("lang") or notice_lang(None, self.lang), self.boot_estimate(), notes.get("why")),
                                tries=30)

    def load_telegram(self):
        """Token and allowed ids from the first of tg_files that has a token. Returns True when they changed."""
        token, ids = "", []
        for f in self.tg_files:
            e = read_env_file(f)
            if e.get("TELEGRAM_BOT_TOKEN"):
                token = e["TELEGRAM_BOT_TOKEN"]
                ids = [x.strip() for x in e.get("TELEGRAM_ALLOWED_USERS", "").split(",") if x.strip()]
                break
        allowed = set(ids)
        changed = (token, allowed) != (self.tg_token, self.tg_allowed)
        self.tg_token, self.tg_allowed = token, allowed
        self.tg_first = ids[0] if ids else ""   # the first allowed id as listed: the chat a test wake writes to (see "Test wake")
        return changed

    def refresh_telegram(self):
        """A person who connects (or disconnects) Telegram on the keys page does not need the waker restarted."""
        if not self.load_telegram():
            return
        self.tg_on = bool(self.tg_token)
        log(f"[{self.name}] telegram {'connected' if self.tg_on else 'disconnected'} (token file changed)")
        self.start_sentinel()

    def start_sentinel(self):
        if self.tg_on and not self.sentinel_started:
            self.sentinel_started = True
            threading.Thread(target=self.sentinel_loop, daemon=True).start()

    def warn_live_location(self, msg):
        """Tell the person once (per shared location, and at most every 12 h) that a live location they left on does nothing while the stack
        sleeps. The bot API cannot stop a live location the person shares: only their Telegram can, so the message says how."""
        chat = (msg.get("chat") or {}).get("id")
        mid = str(msg.get("message_id", ""))
        if chat is None or not mid:
            return False
        st = self.load_state()
        if mid == str(st.get("live_warn_mid", "")) or time.time() - float(st.get("live_warn_ts", 0) or 0) < LIVE_WARN_EVERY:
            return False
        if self.say(chat, L.tr(LIVE_WARN_TEXT, notice_lang(None, self.lang))):
            self.save_state(live_warn_ts=time.time(), live_warn_mid=mid)
            log(f"[{self.name}] told the person their live location is on (it does not wake the stack)")
            return True
        return False

    def note_ignored(self, u):
        """Remember which private chats wrote and are not allowed: the numeric id only, never a name or a text. Once per id and
        process (the peek sees a queued update again on every poll)."""
        msg = u.get("message")
        if not isinstance(msg, dict) or (msg.get("chat") or {}).get("type") != "private":
            return
        sender = msg.get("from") or {}
        uid = sender.get("id")
        if type(uid) is not int or sender.get("is_bot") is not False:
            return
        noted = self.__dict__.setdefault("tg_noted", set())
        if uid in noted:
            return
        if len(noted) >= 1000:   # strangers cannot grow it without end
            noted.clear()
        noted.add(uid)
        old = self.load_state().get("tg_ignored")
        old = old if isinstance(old, list) else []
        if uid not in old:
            self.save_state(tg_ignored=(old + [uid])[-10:])
            log(f"[{self.name}] telegram: ignored a private message from id {uid} (not in TELEGRAM_ALLOWED_USERS)")

    def confirm_handled(self, upto_ts):
        """After an on-request stop: tell Telegram that Hermes already took the updates of the allowed people sent up to the request.
        `/sleep now` stopped the container within a second, before Hermes's next getUpdates confirmed the command, so Telegram
        handed it out again at the next boot (container log: `/sleep now` run 2 s after Hermes connected, with nobody typing) and the
        stack put itself to sleep again, in a loop. Only a PREFIX is confirmed: the newest allowed update with date <= upto_ts such that
        no allowed update newer than upto_ts comes before it. A message sent after the request stays queued and wakes the stack as usual.
        Returns the update_id confirmed, or None."""
        if not self.tg_on or not self.tg_allowed:
            return None
        self.tg_paused = True
        try:
            res = self.tg("getUpdates", {"limit": 100, "timeout": 0}, timeout=25)
            best = None
            for u in res.get("result", []):
                msg = next((u[k] for k in ("message", "edited_message", "callback_query") if k in u), None)
                if not (msg and str(msg.get("from", {}).get("id", "")) in self.tg_allowed):
                    continue
                date = msg.get("date") if "date" in msg else (msg.get("message") or {}).get("date")
                if not isinstance(date, (int, float)) or date > upto_ts:
                    break
                best = u.get("update_id", 0)
            if best is None:
                return None
            self.tg("getUpdates", {"offset": best + 1, "limit": 1, "timeout": 0}, timeout=25)
            self.tg_seen = max(self.tg_seen, best)
            self.save_state(tg_seen=self.tg_seen)
            log(f"[{self.name}] telegram: confirmed the updates Hermes had already taken, up to id {best}")
            return best
        except Exception as exc:
            log(f"[{self.name}] confirm_handled failed: {type(exc).__name__}")
            return None
        finally:
            self.tg_paused = False

    def sentinel_loop(self):
        while True:
            try:
                if not self.tg_on:      # disconnected on the keys page: idle until a token comes back
                    time.sleep(20)
                    continue
                if self.brain_up() or self.booting:
                    time.sleep(10 if self.brain_up() else 2)
                    continue
                if self.tg_paused:
                    time.sleep(1)
                    continue
                # Short long-poll: a poll still in flight when Hermes starts delays Hermes's own first getUpdates.
                # No offset: peeking must not confirm anything an allowed person sent (Hermes still has to get it).
                res = self.tg("getUpdates", {"timeout": 2 if self.tg_api else 8, "limit": 100}, timeout=25)
                ups = res.get("result", [])
                hit = None
                lead_junk = None    # newest update_id of the junk that precedes every update of an allowed person
                lead = True
                for u in ups:
                    kind, msg = update_kind(u, self.tg_allowed)
                    if kind == "other":
                        self.note_ignored(u)
                    if kind == "live":
                        self.warn_live_location(msg)
                    if kind == "real":
                        lead = False    # even one already answered (<= tg_seen) may still be unread by Hermes: keep it queued
                        if u.get("update_id", 0) > self.tg_seen:
                            hit = (u, msg)
                            break
                    elif lead:          # junk, or a live-location refresh (never wakes anybody; confirmed with the leading junk so they cannot fill the page)
                        lead_junk = u.get("update_id", 0)
                if lead_junk is not None:
                    # Strangers' messages and non-message updates at the head of the queue would otherwise fill the page
                    # forever and hide an allowed person's message behind them. offset = newest junk id + 1 confirms
                    # only those (ids are ascending and nothing allowed comes before them).
                    self.tg("getUpdates", {"offset": lead_junk + 1, "limit": 1, "timeout": 0}, timeout=25)
                    log(f"[{self.name}] telegram: confirmed leading junk updates up to id {lead_junk}")
                elif not hit and len(ups) >= 100 and time.time() - self.tg_full_warned > 3600:
                    self.tg_full_warned = time.time()
                    log(f"[{self.name}] telegram: 100 queued updates and none is new from an allowed person: "
                        f"messages behind them cannot be seen until Hermes runs")
                if not hit and ups:
                    time.sleep(2)   # getUpdates returns at once while updates are queued: do not spin
                if hit and time.time() < self.tg_retry_at:
                    hit = None          # a failed wake retries later (back-off), not on every poll
                    time.sleep(2)
                if hit:
                    u, msg = hit
                    prev_seen = self.tg_seen
                    self.tg_seen = u.get("update_id", 0)
                    self.save_state(tg_seen=self.tg_seen)
                    # What woke it, never what was said: a stack once woke 15-23 s after every /sleep and the log could not say whether a
                    # person wrote or an old update came back. An age far above the time since the stop means a redelivery.
                    kind = next((k for k in ("message", "edited_message", "channel_post", "callback_query") if k in u), "update")
                    sent = msg.get("date")
                    log(f"[{self.name}] telegram wake: update {u.get('update_id')} ({kind}{', a command' if str(msg.get('text', ''))[:1] == '/' else ''}), "
                        f"sent {round(time.time() - sent)}s ago" if isinstance(sent, (int, float)) else
                        f"[{self.name}] telegram wake: update {u.get('update_id')} ({kind}), no date")
                    chat = (msg.get("chat") or msg.get("message", {}).get("chat") or {}).get("id")
                    self.pending_update = u.get("update_id", 0)   # the same id when this is a retry: nothing is said twice
                    if chat is not None:
                        self.announce_nap(chat)
                    threading.Thread(target=self.wake_for_telegram, args=(chat, u.get("update_id", 0), prev_seen), daemon=True).start()
                    time.sleep(3)
            except Exception as exc:
                # The HTTP status and Telegram's description (409 = another getUpdates poller on this token or a webhook set,
                # 5xx = Telegram's side): the class alone could not tell them apart. Nothing is lost: the peek confirms nothing,
                # the next poll comes 5 s later.
                log(f"[{self.name}] sentinel error: {tg_error_text(exc)}")
                time.sleep(5)

    def announce_nap(self, chat):
        """The person wrote to a sleeping bot: the one line about sleeping every level gets (NOTICES.md), and the wake service's own
        notice in that chat can go (see "Wake service handoff"). Shared by the sentinel and the test wake. Returns say()'s result."""
        sent = self.say_once(chat, "nap", nap_text(self.person_lang(), self.boot_estimate()))
        threading.Thread(target=tell_wake_service, args=(chat,), daemon=True).start()
        return sent

    # ---- wake ----
    def run_hooks(self, reason, chat_id):
        if reason != "task":
            return self._run_hooks(reason, chat_id)
        if not self.count_task_try():
            return
        self._run_hooks(reason, chat_id)
        if self.read_task_request() is None:   # the hook took the request: a clean slate for the next one
            self.task_tries = [None, 0]

    def _run_hooks(self, reason, chat_id):
        if not os.path.isdir(HOOKS_DIR):
            return
        for f in sorted(os.listdir(HOOKS_DIR)):
            path = os.path.join(HOOKS_DIR, f)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                try:
                    env = dict(os.environ, WAKE_NAME=self.name, WAKE_REASON=reason, WAKE_CHAT_ID=str(chat_id or ""))
                    r = run_hook(path, env, 120)
                    log(f"[{self.name}] hook {f}: rc={r.returncode}")
                    if reason == "task":   # the run starter's own lines (stack, counts, error class, never text or keys) belong in the journal
                        for line in r.stdout.splitlines()[-3:]:
                            log(f"[{self.name}] hook {f}: {line[:200]}")
                    if r.returncode not in (0, 1, 3):   # 1 or 3 = the hook found a problem and reported it itself
                        ops("alert", f"hook:{self.name}:{f}", f"{self.name}: hook {f} ended with rc={r.returncode}")
                except Exception as exc:
                    log(f"[{self.name}] hook {f} failed: {exc}")
                    ops("alert", f"hook:{self.name}:{f}", f"{self.name}: hook {f} failed ({type(exc).__name__})")

    def start_container(self, name):
        """docker start; returns "" or a short reason. A failed start must not wait out the 240 s boot timeout."""
        try:
            r = docker("start", name, timeout=60)
        except subprocess.TimeoutExpired:
            return f"docker start {name} timed out"
        if r.returncode != 0:
            return f"docker start {name} failed: {(r.stderr.strip().splitlines() or ['rc=%d' % r.returncode])[-1][:200]}"
        return ""

    def wake_for_telegram(self, chat, update_id, prev_seen):
        """wake() for a Telegram message; on a failed boot the message triggers again later instead of waiting for a new one."""
        self.wake("telegram", False, chat)
        if not self.wake_failed:
            self.tg_retry_n = 0
            self.pending_update = None
            return
        with self.state_lock:
            if self.tg_seen != update_id:   # a newer message already moved it: that one carries the retry
                return
            self.tg_retry_n = min(self.tg_retry_n + 1, len(TG_RETRY_DELAYS_S))
            delay = retry_delay(self.tg_retry_n)
            self.tg_retry_at = time.time() + delay
            self.tg_seen = prev_seen
        self.save_state(tg_seen=prev_seen)
        log(f"[{self.name}] telegram wake failed: update {update_id} will wake it again in {delay}s")

    # ---- test wake (see "Test wake" in the module docstring) ----
    def write_test_result(self, rid, outcome, **extra):
        """<stack>.test_wake.result.json for ops/wake/test_wake.py (written whole, then renamed: the reader never sees half a file)."""
        path = os.path.join(STATE_DIR, self.name + TEST_WAKE_RESULT_SUFFIX)
        rec = {"id": rid, "stack": self.name, "outcome": outcome, "ts": round(time.time(), 1), **extra}
        try:
            fd, tmp = tempfile.mkstemp(dir=STATE_DIR, prefix=f".{self.name}.test_wake.")
            with os.fdopen(fd, "w") as f:
                json.dump(rec, f)
            os.replace(tmp, path)
        except OSError as exc:
            log(f"[{self.name}] test wake: could not write the result file ({type(exc).__name__})")

    def read_test_request(self, path):
        """The request file's JSON (None when unreadable), removed in the same step: a request is acted on once at most. Never follows a
        symlink, never blocks on a FIFO, never reads more than TEST_WAKE_MAX_BYTES."""
        req = None
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as f:
                if stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    raw = f.read(TEST_WAKE_MAX_BYTES + 1)
                    req = json.loads(raw) if len(raw) <= TEST_WAKE_MAX_BYTES else None
        except (OSError, ValueError):
            req = None
        try:
            os.unlink(path)
        except OSError:
            pass
        return req

    def test_wake_tick(self):
        """Called every few seconds by sleeper_loop: take <stack>.test_wake if there is one. True when a test wake was started."""
        path = os.path.join(STATE_DIR, self.name + TEST_WAKE_SUFFIX)
        if not os.path.lexists(path):
            return False
        req = self.read_test_request(path)
        rid = req.get("id") if isinstance(req, dict) and isinstance(req.get("id"), str) and TEST_WAKE_ID.fullmatch(req["id"]) else None
        if not getattr(self, "test_wake", False):
            log(f"[{self.name}] TEST wake refused: this stack has no \"test_wake\": true in stacks.json")
            self.write_test_result(rid, "refused", detail="this stack has no \"test_wake\": true in stacks.json")
            return False
        why = test_wake_check(req, time.time())
        if why:
            log(f"[{self.name}] TEST wake dropped: {why}")
            self.write_test_result(rid, "dropped", detail=why)
            return False
        if not self.tg_on or not getattr(self, "tg_first", ""):
            log(f"[{self.name}] TEST wake refused: no Telegram bot or no allowed person (the path it tests is a Telegram message)")
            self.write_test_result(rid, "refused", detail="no Telegram bot or no allowed person")
            return False
        if not TEST_WAKE_LOCK.acquire(blocking=False):
            log(f"[{self.name}] TEST wake refused: another test wake is running")
            self.write_test_result(rid, "refused", detail="another test wake is running")
            return False
        threading.Thread(target=self.run_test_wake, args=(rid,), daemon=True).start()
        return True

    def run_test_wake(self, rid):
        """What the sentinel does with a message from the stack's first allowed person (the nap notice, the wake handoff, wake() with
        its boot, the ready line and its timing, the ✅), with reason "test": not a person's use (no last_human, no warm period, no end
        of an always stack's suspension), and the person-facing hooks (daily ad, job summary, worker notices) skip it. Nothing is
        read from or confirmed in Telegram. Holds TEST_WAKE_LOCK (taken by test_wake_tick) until the outcome is written."""
        try:
            first = self.tg_first
            chat = int(first) if re.fullmatch(r"-?[0-9]{1,20}", first) else first   # the sentinel's chat ids are ints: one ✅, not two
            t0 = time.time()
            if self.booting:   # the sentinel is not polling during a boot: a real message would simply be read by Hermes once up
                log(f"[{self.name}] TEST wake {rid}: a boot is already running (a real message would wait in Telegram for it)")
                self.write_test_result(rid, "already_booting")
                return
            if self.brain_up():   # the sentinel does not poll an awake stack: the message goes straight to Hermes, the waker does nothing
                log(f"[{self.name}] TEST wake {rid}: already up (a real message goes straight to Hermes; nothing to do)")
                self.write_test_result(rid, "already_up")
                return
            log(f"[{self.name}] TEST wake {rid}: handled as a Telegram message from the first allowed person (reason test, not a person's use)")
            self.pending_update = None
            nap = self.announce_nap(chat)
            self.write_test_result(rid, "waking", nap_sent=bool(nap), estimate_s=self.boot_estimate())
            self.wake("test", False, chat)
            ready = getattr(self, "last_ready", None)
            if self.wake_failed:
                outcome, extra = "failed", {}
            elif ready and ready[0] >= t0 and ready[2] == "test":
                outcome, extra = "ready", {"took_s": round(ready[1], 1)}
            elif self.booting:
                outcome, extra = "already_booting", {}
            elif self.brain_up():
                outcome, extra = "already_up", {}
            else:
                outcome, extra = "failed", {"detail": "no boot happened"}
            log(f"[{self.name}] TEST wake {rid}: {outcome}" + (f" after {extra['took_s']}s" if "took_s" in extra else ""))
            self.write_test_result(rid, outcome, nap_sent=bool(nap), **extra)
        except Exception as exc:
            log(f"[{self.name}] TEST wake {rid}: error {type(exc).__name__}")
            self.write_test_result(rid, "failed", detail=f"error {type(exc).__name__}")
        finally:
            TEST_WAKE_LOCK.release()

    def wake(self, reason, want_web=False, chat_id=None):
        want_web = want_web and bool(self.web)   # a brain-only stack has no web tier to bring up
        self.wake_failed = False
        human = reason in HUMAN_REASONS
        # a real wake ends the always stack's sleep: always-on again (a test wake is not the person coming back)
        if reason not in ("always", "test") and getattr(self, "always_suspended", False):
            self.always_suspended = False
            self.save_state(always_suspended=0)
            log(f"[{self.name}] always: woken for a real reason ({reason}), the auto-start is on again")
        arrival_lh = self.arrival_notice_due() if reason == "web" else None   # before note_human moves the last use to now
        if human:
            self.note_human(web=reason == "web")   # a person's own message or navigation: the warm clock starts, whatever happens next
        if chat_id is not None:
            self.chats.add(chat_id)
        for attempt in (0, 1):
            exhausted = True
            t_wait = time.time()
            # a stop in progress finishes first; so does an image update (stop + recreate: minutes, bounded by update_timeout_seconds)
            while time.time() - t_wait < (float(update_cfg("update_timeout_seconds")) + 60 if getattr(self, "updating", False) else 90):
                if not (self.stopping or getattr(self, "updating", False)):
                    exhausted = False
                    break
                time.sleep(1)
            with self.wake_lock:   # check-and-claim in one step: two callers must not both start a boot
                if (self.stopping or getattr(self, "updating", False)) and not exhausted and attempt == 0:
                    continue   # a stop or update began between the wait and the claim (the warm refresh starts its stop under this lock): wait for it too
                if self.booting:
                    if human:   # a person came during another reason's boot: its owner must know (it ends a cron's short idle limit)
                        self.human_arrived = True
                    return
                if self.brain_up() and (not want_web or self.web_up()):
                    self.last_activity = time.time()
                    if human:   # they reached an awake stack: nothing planned for a cron's sake may stop it under them
                        self.note_human(web=reason == "web", early=True)
                    if arrival_lh and not getattr(self, "notice_inflight", False):
                        self.notice_inflight = True
                        threading.Thread(target=self.send_idle_notice, args=(arrival_lh, True), daemon=True).start()
                    return
                self.human_arrived = False   # before `booting`: a person who sees booting set must not have the flag reset after
                self.booting = True
                break
        waited = False
        hook_args = None   # hooks run after `booting` is cleared: a slow hook must not make the stack look "starting"
        try:
            while not BOOT_SEM.acquire(timeout=5):  # somebody else is booting: people entering together take turns
                self.queued = True
                if chat_id is not None and not waited and not self.quiet():
                    say_wake(self, chat_id, "queued")
                    waited = True
            self.queued = False
            try:
                need_brain, need_web = not self.brain_up(), want_web and not self.web_up()
                if not (need_brain or need_web):
                    return
                # A cron wake is never worth another stack's RAM: no eviction, no waiting; try again later.
                if not self.admit(need_brain, need_web, chat_id, patient=reason not in ("cron", "task", "always")):
                    if reason == "always":   # look once, evict nobody: always_tick() retries after its back-off (and logs a memory wait once)
                        log(f"[{self.name}] always start postponed: not enough free memory (avail={mem_available_mb()}MB)")
                        return
                    if reason == "cron":
                        self.cron_due = time.time() + CFG["cron"]["retry_seconds"]
                        log(f"[{self.name}] cron wake postponed {CFG['cron']['retry_seconds']}s: not enough free memory (avail={mem_available_mb()}MB)")
                        return
                    if reason == "task":   # the request file stays: the task waits on the board, nobody is told, the next try is later
                        self.task_retry_at = time.time() + CFG["task"]["retry_seconds"]
                        log(f"[{self.name}] task wake postponed {CFG['task']['retry_seconds']}s: not enough free memory (avail={mem_available_mb()}MB)")
                        return
                    log(f"[{self.name}] wake ({reason}) gave up: no memory")
                    ops("alert", f"wake:{self.name}:nomem", f"{self.name}: could not wake ({reason}) for lack of "
                                                            f"memory (free {mem_available_mb()} MB). The person got the notice.")
                    self.wake_failed = True
                    lang = self.person_lang() if self.chats else None
                    for c in list(self.chats):
                        if reason == "telegram":
                            say_wake(self, c, "memory_retry", retry_delay(getattr(self, "tg_retry_n", 0) + 1))
                        else:
                            say_wake(self, c, "memory_again")
                    self.chats.clear()
                    return
                self.boot_t0 = time.time()
                self.last_activity = time.time()
                self.cron_only = reason in ("cron", "task") and not self.human_arrived
                if reason == "cron":
                    for jid in getattr(self, "cron_pending_ids", []):
                        self.cron_last_wake[jid] = time.time()
                if need_brain:
                    self.last_wake = {"reason": reason, "names": []}   # the detailed 💤 names every wake, the person's own too
                # what the next 💤 will say woke it, unless the person comes meanwhile (note_human). A test wake stands for a message in the
                # person's chat, so its 💤 goes and comes back like theirs (it is still not a person's use: no note_human)
                if not human and need_brain and reason != "test":
                    names = [(self.__dict__.get("job_info") or {}).get(j, ("?",))[0] for j in getattr(self, "cron_pending_ids", [])] \
                        if reason == "cron" else []
                    self.wake_why = {"reason": reason, "names": names, "ts": round(time.time())}
                    self.last_wake = dict(self.wake_why)
                    self.save_state(last_background_wake=dict(self.wake_why))   # for the operator's overview
                log(f"[{self.name}] waking ({reason}): brain={need_brain} web={need_web} avail={mem_available_mb()}MB")
                shadow(f"ev.wake.{bus.token(self.name)}.{bus.token(reason)}", {"stack": self.name, "reason": reason, "brain": bool(need_brain), "web": bool(need_web)}) if BUS_ON else None
                start_err = ""
                if need_brain:
                    self.brain_started = time.time()
                    start_err = self.start_container(self.brain)
                if need_web and not start_err:
                    self.web_started = time.time()
                    for c in self.web:
                        start_err = self.start_container(c)
                        if start_err:
                            break
                deadline = self.boot_t0 + 240
                need_tg = reason not in ("web", "task", "always")   # a task run goes through the API and its answer through the waker itself; nobody waits for an always start
                def ready_now():
                    return (self.brain_ready(need_tg) and (not want_web or self.web_ready())
                            and (not (need_tg and self.tg_on) or time.time() - self.boot_t0 > WARM_WAIT_MAX_S or self.warm()))
                while not start_err and time.time() < deadline and not ready_now():
                    time.sleep(1)
                ok = not start_err and ready_now()
                if ok:   # logged INSIDE the turn: the next boot cannot log "waking" before this stack is "ready"
                    # Idle time counts from "ready", not from the wake decision: a stack (idle brain 120 s) took
                    # 149 s on its first boot on a new image and was put to sleep 18 s after "ready", before Hermes took the
                    # queued message.
                    self.last_activity = time.time()
                    took = time.time() - self.boot_t0
                    first = need_brain and self.first_on_image()
                    if need_brain:
                        self.record_boot(took)
                    log(f"[{self.name}] ready after {took:.1f}s ({reason})" + (" first on this image" if first else ""))
                    self.last_ready = (time.time(), took, reason)   # read by run_test_wake for its result
                    if need_brain and not getattr(self, "wake_why", None):   # the person's wake: the last sleep's 💤 goes (the chat list
                        threading.Thread(target=self.clear_sleep_notes, daemon=True).start()   # must not say it sleeps). A wake in the
                    # background (a scheduled job, a board task, an auto-start: wake_why set and nobody came) leaves the 💤 where it is: the
                    # person's chat does not move for it (a bot seen waking and sleeping by itself is confusing)
                    shadow(f"ev.stack.{bus.token(self.name)}.ready", {"stack": self.name, "reason": reason, "took_s": round(took, 1), "first": bool(first)}) if BUS_ON else None
                    if took > (SLOW_FIRST_BOOT_S if first else SLOW_BOOT_S):
                        ops("alert", f"wake:{self.name}:slow", f"{self.name}: took {took:.0f} s to wake ({reason}); normal is "
                                                              f"{self.boot_estimate()} s.")
                    else:
                        ops("resolve", f"wake:{self.name}:slow")
                    ops("resolve", f"wake:{self.name}:timeout", f"{self.name}: wakes well again ({took:.0f} s)")
                    ops("resolve", f"wake:{self.name}:nomem")
            finally:
                BOOT_SEM.release()
            if not ok:
                if start_err:
                    log(f"[{self.name}] boot aborted: {start_err}")
                    ops("alert", f"wake:{self.name}:timeout", f"{self.name}: could not start ({reason}): {start_err}")
                else:
                    log(f"[{self.name}] boot did not finish in 240s")
                    ops("alert", f"wake:{self.name}:timeout", f"{self.name}: did not finish waking in 240 s ({reason}). "
                                                             f"Check: docker logs of the brain.")
                self.wake_failed = True
                if reason == "task":
                    self.task_retry_at = time.time() + CFG["task"]["retry_seconds"]
                lang = self.person_lang() if self.chats else None
                for c in list(self.chats):
                    if reason == "telegram":
                        say_wake(self, c, "slow_retry", retry_delay(getattr(self, "tg_retry_n", 0) + 1))
                    else:
                        say_wake(self, c, "slow_again")
                self.chats.clear()
                return
            log(f"[{self.name}] footprint {self.footprint_mb()}MB, host avail={mem_available_mb()}MB")
            if arrival_lh and not getattr(self, "notice_inflight", False):   # the web is up, the person on the waiting page: the banner goes up now
                self.notice_inflight = True
                self.send_idle_notice(arrival_lh, True)
            chat = None
            for c in list(self.chats):
                chat = c
                if not self.quiet():
                    say_wake(self, c, "ready")
            self.chats.clear()
            if human:   # after the container started, so the warm check sees a person in THIS run of the brain
                self.note_human(web=reason == "web", arrival=False)
            if self.human_arrived:   # a person came while this cron/task boot was running: it is theirs now, not a short cron stack
                self.cron_only = False
            if reason == "cron":   # give the cron time to run once Hermes is up, then let the idle logic sleep it
                self.cron_hold_until = max(time.time() + CFG["cron"]["hold_seconds"], getattr(self, "cron_hold_min", 0.0) or 0.0)
                self.cron_hold_min = 0.0
            elif reason == "task":   # same for a task run, with its own (longer) hold: an LLM working a task is slower than a cron script
                self.cron_hold_until = self.task_hold_until = time.time() + CFG["task"]["hold_seconds"]
            hook_args = (reason, chat)
        finally:
            self.booting = False
            self.queued = False
        if hook_args:
            self.run_hooks(*hook_args)
            if hook_args[0] == "task":
                self.task_retry_at = self.task_retry_after_hooks()

    def admit(self, need_brain, need_web, chat_id, patient=True):
        """Wait (up to 5 min) until the host can take this stack inside the RAM budget, evicting idle stacks.
        patient=False (crons): look once, never evict anybody, never wait."""
        need = (self.est_brain_mb if need_brain else 0) + (self.est_web_mb if need_web else 0)
        deadline = time.time() + (ADMIT_WAIT_S if patient else 0)
        told = False
        while True:
            with GUARD_LOCK:
                awake = [is_always(s) for s in STACKS.values() if s is not self and s.brain_up()]   # only on-demand brains take a max_awake slot
                over_awake = alwayslib.over_cap(awake, CFG["max_awake"], need_brain, is_always(self))
                short = mem_available_mb() - need < CFG["reserve_mb"]
                if not over_awake and not short:
                    return True
                if patient and evict_one(exclude=self):
                    continue
            if time.time() >= deadline:
                return False
            if chat_id is not None and not told:
                say_wake(self, chat_id, "memory_wait", ADMIT_WAIT_S)
                told = True
            time.sleep(5)

    def hold_seconds(self):
        return min(HOLD_MAX_S, max(HOLD_MIN_S, self.boot_estimate() + HOLD_EXTRA_S))

    def wake_and_hold(self, hold_s):
        """A person's message is waiting: wake the web tier (same wake(), so the wake lock, the boot queue and the RAM guard apply) and
        wait up to hold_s for the stack to be ready. "ready", "failed" (the wake gave up: no memory, start error, 240 s) or "timeout"
        (still booting or queued; the wake goes on and the person's next try finds it up)."""
        done = threading.Event()
        def go():
            try:
                self.wake("web", True)
            finally:
                done.set()
        threading.Thread(target=go, daemon=True).start()
        end = time.time() + hold_s
        while time.time() < end:
            if self.public_state() == "ready":
                return "ready"
            if done.is_set() and self.wake_failed and not self.booting:   # wake() clears wake_failed first thing: this one is ours
                return "failed"
            time.sleep(0.5)
        return "timeout"

    # ---- sleep ----
    def sleep_web(self):
        self.stopping = True
        try:
            log(f"[{self.name}] stopping web")
            for c in reversed(self.web):
                docker("stop", "-t", "20", c, timeout=60)
        finally:
            self.stopping = False

    def scan_incidents(self):
        """Alert the operator about INCIDENTS the brain logged since the last scan (one alert per kind, notify's quiet time)."""
        since = self.incidents_scanned or self.brain_started or time.time() - 600
        now = time.time()
        r = docker("logs", "--since", str(int(since)), self.brain)
        self.incidents_scanned = now
        out = r.stdout + r.stderr
        for kind, needle, what in INCIDENTS:
            n = out.count(needle)
            if n:
                log(f"[{self.name}] incident {kind}: {n} log line(s)")
                ops("alert", f"incident:{self.name}:{kind}", f"⚠️ {self.name}: {what} ({n} line(s) in the Hermes log).")

    def sleep_brain(self, recheck=None):
        """Stop the brain. recheck: a quick check made UNDER the wake lock right before the stop (the warm refresh uses it): False cancels the
        stop and returns False. wake() claims a boot under the same lock and waits for a stop in progress, so a person's wake and this stop
        cannot cross: either the check sees the wake (booting, or a newer person) or the wake sees `stopping` and waits for the stop."""
        self.scan_incidents()   # the last minutes before the stop, or they are never read
        if recheck is None:
            self.stopping = True
        else:
            with self.wake_lock:
                if not recheck():
                    return False
                self.stopping = True
        try:
            log(f"[{self.name}] stopping brain")
            try:
                docker("stop", "-t", "45", self.brain, timeout=90)
            except subprocess.TimeoutExpired:
                # The daemon goes on with the stop (a `docker stop` that hangs past 90 s would otherwise eat the whole tick, and with it
                # the person's sleep notice): wait for the container itself instead of failing the tick.
                log(f"[{self.name}] docker stop still running after 90 s; waiting up to 60 s more for the container to go down")
                for _ in range(60):
                    if not self.brain_up():
                        break
                    time.sleep(1)
        finally:
            self.stopping = False
        start = getattr(self, "start_sleep_hooks", None)
        if start:
            start()
        return True

    def start_sleep_hooks(self):
        """After a stop: start the on_sleep.d hooks in a thread, only when the brain really went down (never inside the stop itself)."""
        if os.path.isdir(SLEEP_HOOKS_DIR) and not self.brain_up():
            threading.Thread(target=self.run_sleep_hooks, daemon=True).start()

    def run_sleep_hooks(self):
        """Run every executable of on_sleep.d/ (sorted) after this stack was stopped, env WAKE_NAME. Never waits for the person, never blocks
        the stop (it is a thread), never alerts: a hook is a reviewer, not a duty. One at a time per stack; rc and the last line go to the journal."""
        lock = self.__dict__.setdefault("_sleep_hook_lock", threading.Lock())
        if not lock.acquire(blocking=False):
            return
        try:
            for f in sorted(os.listdir(SLEEP_HOOKS_DIR)):
                path = os.path.join(SLEEP_HOOKS_DIR, f)
                if not (os.path.isfile(path) and os.access(path, os.X_OK)):
                    continue
                try:
                    r = run_hook(path, dict(os.environ, WAKE_NAME=self.name), SLEEP_HOOK_TIMEOUT)
                    last = (r.stdout.strip().splitlines() or [""])[-1][:200]
                    log(f"[{self.name}] sleep hook {f}: rc={r.returncode} {last}")
                except Exception as exc:
                    log(f"[{self.name}] sleep hook {f} failed: {type(exc).__name__}")
        except OSError:
            pass
        finally:
            lock.release()

    def tick(self):
        """Idle accounting for this stack (called every TICK seconds)."""
        self.refresh_telegram()
        if self.booting or self.stopping or getattr(self, "updating", False):
            return
        self.adopt_booted_image()
        self.ticks = getattr(self, "ticks", 0) + 1
        web_up, brain_up = self.web_up(), self.brain_up()
        if brain_up:
            outside = getattr(self, "note_outside_boot", None)
            if outside:
                outside()
            self.task_run_watch()
        if brain_up and self.ticks % 10 == 0:
            self.notify_fast_jobs(self.due_jobs())
            self.scan_incidents()
        # cron_only (short idle limit after a cron wake) ends when a person shows up: a UI request, or something busy
        # once the cron's own hold time is over (busy() is True during the hold because of the cron's own turn).
        ui, reasons = bool(web_up and self.ui_requests()), []
        if ui:
            self.last_activity = time.time()
            self.cron_only = False
            self.note_human(web=True, arrival=False)   # an authenticated UI request is a person using the web (background polls are not counted)
        elif (web_up or brain_up) and (reasons := self.busy_reasons()):
            self.last_activity = time.time()
            # a task run alone keeps the short idle limit: nobody is using the stack, it only must not be cut mid-run
            if time.time() >= self.cron_hold_until and reasons != [TASK_RUN_REASON]:
                self.cron_only = False
        self.seen = (time.time(), web_up, brain_up, ui, list(reasons))   # what GET /__wake/all shows (see "Overview"): no docker call there
        if os.path.exists(NO_SLEEP):
            return
        if brain_up:   # the person asked to sleep: the agent asked for a real stop with `dormir`
            req = self.sleep_request()
            if req is not None:
                turn_active = bool(self.gateway_state().get("active_agents"))
                reasons = [] if req.get("force") else self.busy_reasons(ignore_gateway=True)
                what = sleep_decision(req, time.time(), turn_active, bool(reasons))
                if what == "drop":
                    log(f"[{self.name}] sleep request dropped (stale or work started: {', '.join(reasons) or 'stale'})")
                    self.clear_sleep_request()
                    lang = notice_lang(req.get("lang"), self.lang)
                    why = busy_words(reasons, lang) if reasons else L.tr("the request had gone stale", lang)
                    self.tell_person(L.tr("I could not go to sleep: {why}. If you want me to shut down anyway, /sleep now (it cuts what is running).",
                                          lang, why=why))
                elif what == "sleep":
                    log(f"[{self.name}] sleep on request ({req.get('mode')}{', forced' if req.get('force') else ''})")
                    self.clear_sleep_request()
                    self.warm_cleared = time.time()   # /sleep ends the warm period: it starts again with the person's next use
                    self.warm_kept = False
                    if self.warm_eligible:
                        self.save_state(warm_cleared=self.warm_cleared)
                    if is_always(self):   # the person's explicit request wins over always-on, until the next real wake
                        self.always_suspended = True
                        self.always_st = alwayslib.new_state()
                        self.save_state(always_suspended=time.time())
                        log(f"[{self.name}] always: stopped on request, the auto-start stays off until the next real wake (telegram, web, cron or task)")
                    if web_up:
                        self.sleep_web()
                    self.sleep_brain()
                    # The person's last message is written here, once the stop is a fact, not by the agent before it
                    stopped = not self.brain_up()
                    seen_after_stop(self, False, not stopped)
                    if not stopped:
                        ops("alert", f"sleep:{self.name}:notstopped", f"{self.name}: asked to sleep and the container is still up after docker stop")
                    else:
                        self.confirm_handled(float(req.get("ts") or time.time()))   # before the sentinel can see the command again
                    if stopped:
                        self.announce_sleep(req.get("lang"), why=False, cause="request")   # the person asked for it: no reason to add
                    else:
                        told = self.tell_person(sleep_notice(False, notice_lang(req.get("lang"), self.lang)))
                        log(f"[{self.name}] sleep notice: container STILL UP, accepted by {told} of {len(getattr(self, "tg_allowed", ()))} allowed person(s)")
                    return
        self.drop_stale_banner(web_up)
        if self.warm_tick(web_up, brain_up):   # a warm stack's daily refresh and inactivity note
            return
        if self.update_tick(web_up, brain_up):   # an image update left pending by redeploy_router.sh (see "Updates")
            return
        if is_always(self):   # an always brain that is down is started again (see "Always-on stacks")
            self.always_tick(brain_up)
        idle = time.time() - self.last_activity
        if self.warm_eligible:   # a person's turn on an awake stack (the router's stamp) is activity too: a demoted warm stack is not cut mid-chat
            lh = self.last_human()
            if lh is not None:
                idle = min(idle, max(0.0, time.time() - lh))
        brain_limit = min(self.idle_brain, CFG["cron"]["hold_seconds"]) if self.cron_only else self.idle_brain
        # A warm stack (update_warm() decided it this cycle) is not stopped by the idle rule: its person used it in the last
        # warm_hours. Its web tier stays too, but only when the person used the web in that period.
        # an always brain is never stopped here (its web tier follows the idle rule), unless a person put it to sleep and only a recreate's
        # check boot brought it up (always_tick keeps the suspension then): it goes back to sleep like an on-demand one
        keep_brain = alwayslib.keeps_brain(is_always(self) and not getattr(self, "always_suspended", False), self.warm_kept)
        after_recreate = getattr(self, "sleep_after_recreate", None)   # (getattr: the offline tests' shims copy only some methods)
        if brain_up and not web_up and after_recreate and after_recreate(keep_brain):
            return
        keep_web = warmlib.web_kept(self.warm_kept, self.web_ts, time.time(), warm_cfg("warm_hours"))
        if keep_brain:
            self.cron_only = False
        left = getattr(self, "browser_left", None)   # (getattr: the offline tests' shims copy only some methods)
        # Never while a turn or a job runs: the web tier stores the answer when its stream ends (a stopped Open WebUI would lose it).
        if web_up and left and not keep_web and not self.busy() and left():
            log(f"[{self.name}] the browser was closed (no open chat tab for {WEB_GONE_GRACE_S} s): the person left, sleeping now")
            self.sleep_web()
            web_up = False
            seen_after_stop(self, False, brain_up)
            if brain_up and not keep_brain:
                self.sleep_brain()
                seen_after_stop(self, False, self.brain_up())
                self.announce_sleep(cause="idle")
            return
        if web_up and idle > self.idle_web and time.time() - self.web_started > self.idle_web and not keep_web:
            self.sleep_web()   # the brain is judged against the SAME last activity: web, then brain, in this same tick
            web_up = False
            seen_after_stop(self, False, brain_up)
        if brain_up and not web_up and idle > brain_limit and time.time() - self.brain_started > brain_limit and not keep_brain:
            if not self.busy() and self.ocio_before_sleep():   # idle-time work waiting: ONE unit instead of sleeping (the stack is busy until it ends, then asked again)
                return
            if not self.busy() and self.compact_before_sleep():
                self.sleep_brain()
                seen_after_stop(self, False, self.brain_up())
                self.announce_sleep(cause="idle")

    SUSPEND_FIELDS = ("last_activity", "web_started", "brain_started", "cron_hold_until", "task_hold_until")
    SUSPEND_ALWAYS = ("unready_since", "down_since", "started_at")

    def stamp_snapshot(self):
        """The stamps after_suspend() may move, as they are now (taken by sleeper_loop before each sleep of the loop)."""
        g = getattr(self, "update_grace", None)
        st = self.__dict__.get("always_st") or {}
        return {"f": {a: getattr(self, a, None) for a in self.SUSPEND_FIELDS},
                "g": (g.get("t0"), g.get("act0")) if isinstance(g, dict) else None,
                "a": {k: st.get(k) for k in self.SUSPEND_ALWAYS}}

    def after_suspend(self, slept, snap=None):
        """The host was suspended for `slept` seconds (sleeper_loop, from CLOCK_BOOTTIME). Wall-clock stamps that measure a duration
        while the host is awake move forward by that much, so a suspension never counts as idle time, never ends a hold or a grace
        and never makes an always brain look wedged. Real event times (a person's last message, cron due times, retry times,
        .last_human, update notes) are left alone: those are about the outside world, which kept going.
        snap (stamp_snapshot() taken before the suspend): only a stamp still equal to its snapshot is moved. The sleeper notices the
        resume up to one loop late, and in between the Telegram or HTTP threads may already have stamped "now" (a message that was
        waiting): such a fresh value is already right and must not be pushed hours into the future."""
        def same(cur, old):
            return snap is None or cur == old
        for a in self.SUSPEND_FIELDS:
            v = getattr(self, a, None)
            if isinstance(v, (int, float)) and v > 0 and same(v, snap and snap["f"].get(a)):
                setattr(self, a, v + slept)
        g = getattr(self, "update_grace", None)
        if isinstance(g, dict) and (snap is None or snap["g"] == (g.get("t0"), g.get("act0"))):
            for k in ("t0", "act0"):
                if isinstance(g.get(k), (int, float)) and g[k] > 0:
                    g[k] += slept
        st = self.__dict__.get("always_st")
        if st:
            for k in self.SUSPEND_ALWAYS:
                if st.get(k) and same(st.get(k), snap and snap["a"].get(k)):
                    st[k] += slept
            st["wedge_checked"] = time.time()   # the next readiness check waits a full interval: services reconnect after a resume

    # ---- always-on stacks (see "Always-on stacks" in the module docstring; the decisions are pure, in always.py) ----
    def always_tick(self, brain_up):
        """Called from tick() for an always stack (not while it boots, stops or updates, not under NO_SLEEP). A brain seen up ends a person's sleep
        request; one that is down is started after SETTLE_S, in a thread through wake("always"), unless a person asked it to sleep, the back-off
        has not run out or memory is short. Every state change is logged once, never every tick."""
        now = time.time()
        st = self.__dict__.setdefault("always_st", alwayslib.new_state())
        for ev in alwayslib.observe(st, brain_up, now):
            if ev[0] == "stable":
                log(f"[{self.name}] always: up again for {alwayslib.STABLE_S} s, the back-off is forgotten")
            elif ev[0] == "died":
                log(f"[{self.name}] always: the brain went down within {alwayslib.STABLE_S} s of its start (failure {ev[1]}), next try in {ev[2]} s")
            elif ev[0] == "down" and not self.always_suspended:
                log(f"[{self.name}] always: the brain is down, it will be started")
        if brain_up:
            self.always_wedged_check(st, now)
            check = getattr(self, "booted_for_check", None)   # (getattr: the offline tests' shims copy only some methods)
            if self.always_suspended and check and check():
                return   # a deploy or an update booted it only to check it: the person's sleep request holds (sleep_after_recreate stops it)
            if self.always_suspended:   # started by other means (a recreate by hand, a manual start): the stack is up, always-on again
                self.always_suspended = False
                self.save_state(always_suspended=0)
                log(f"[{self.name}] always: the brain is up again, the auto-start is on again")
            return
        held = self.always_held()
        if held:   # an operator flow stopped it on purpose (canary, recreate, restore): never start under it
            if st.get("held") != held:
                st["held"] = held
                log(f"[{self.name}] always: auto-start on hold ({held})")
            return
        if st.get("held"):
            st["held"] = None
            log(f"[{self.name}] always: hold released, auto-start on again")
        mem_ok = alwayslib.enough_memory(mem_available_mb(), self.est_brain_mb, CFG["reserve_mb"])
        what = alwayslib.start_decision(st, now, True, self.always_suspended, mem_ok, self.booting or self.queued or self.stopping or getattr(self, "updating", False))
        if what == "memory" and not st["mem_wait"]:
            st["mem_wait"] = True
            log(f"[{self.name}] always: not enough free memory to start the brain (avail={mem_available_mb()}MB): waiting until it is back above the reserve")
        if what != "start":
            return
        st["inflight"] = True
        log(f"[{self.name}] always: starting the brain (reason always)")
        threading.Thread(target=self.always_start, daemon=True).start()

    def always_held(self):
        """Why an operator flow forbids the auto-start right now, or None: the canary pin (ops/pipeline.sh canary stops the brain, archives
        persist, then recreates), a recreate in progress (ops/recreate_hermes.sh holds ops/wake/<name>.recreate.lock with flock), or
        ops/wake/<name>.hold (touch it before stopping an always brain by hand for maintenance; remove it when done)."""
        if self.canary_pinned():
            return "canary pin"
        if os.path.exists(os.path.join(STATE_DIR, f"{self.name}.hold")):
            return f"{self.name}.hold"
        return recreate_lock_state(self.name)

    def always_wedged_check(self, st, now):
        """An always brain that is running but not ready (API down, or Telegram not connected) for WEDGED_S while not busy is restarted:
        nothing else would (the idle rule never stops it). Checked every WEDGED_EVERY_S, logged once per episode. Never while an operator
        flow holds the brain (always_held: canary pin, hold file, recreate): the operator owns it then, and the clock starts again after.
        Restarts in a row back off (always.record_wedge: 0, 5, 10 ... 60 min) and alert the operator once; becoming ready clears that."""
        if now - st.get("wedge_checked", 0.0) < alwayslib.WEDGED_EVERY_S:
            return
        st["wedge_checked"] = now
        if self.always_held():
            st["unready_since"] = None
            return
        if self.brain_ready(need_tg=bool(self.tg_on)):
            st["unready_since"] = None
            n = alwayslib.wedge_cleared(st)
            if n:
                log(f"[{self.name}] always: the brain is ready again after {n} wedged restart(s)")
            alerted = n >= alwayslib.WEDGE_ALERT_AFTER
            if not alerted and not st.get("alert_read"):   # the state was rebuilt (waker restart, a sleep request): ask the state file once
                st["alert_read"] = True
                alerted = bool(self.load_state().get("wedge_alerted"))
            if alerted:
                ops("resolve", f"always:{self.name}:wedged", f"{self.name}: the always-on brain is ready again")
                self.save_state(wedge_alerted=None)
            return
        if self.busy():
            st["unready_since"] = None
            return
        if st.get("unready_since") is None:
            st["unready_since"] = now
            return
        if now - st["unready_since"] < alwayslib.WEDGED_S:
            return
        st["unready_since"] = None
        delay, alert = alwayslib.record_wedge(st, now)
        what = "Telegram not connected" if self.tg_on and self.brain_ready(need_tg=False) else "API not ready"
        log(f"[{self.name}] always: the brain has been running but not ready for {alwayslib.WEDGED_S} s ({what}): restarting it"
            f" (wedged restart {st['wedges']} in a row" + (f", next start in {delay} s)" if delay else ")"))
        if alert:
            self.save_state(wedge_alerted=int(now))   # kept on disk: the resolve must survive a waker restart or a sleep request
            ops("alert", f"always:{self.name}:wedged", f"⚠️ {self.name}: the always-on brain stays unready ({what}) after "
                f"{st['wedges']} restarts in a row; it keeps retrying, at most once an hour")
        self.sleep_brain()   # the next ticks see it down and auto-start it (settle + back-off as usual)

    def always_start(self):
        """Thread: the always auto-start, through the normal wake() (boot slot, memory check, update wait). Records the outcome for the back-off."""
        st = self.__dict__.setdefault("always_st", alwayslib.new_state())
        try:
            self.wake("always", False, None)
        except Exception as exc:
            log(f"[{self.name}] always: start failed ({type(exc).__name__}: {exc})")
        finally:
            try:
                if not self.booting:   # booting: another wake (a person's, a cron) is booting it right now, not a failure of ours
                    up = self.brain_up()
                    if up and self.wake_failed:   # the boot gave up (not ready in time) with the container running: a failed start, not a healthy brain
                        log(f"[{self.name}] always: the brain started but never became ready: stopping it")
                        self.sleep_brain()
                        up = False
                    delay = alwayslib.finish_start(st, up, time.time())
                    if delay:
                        log(f"[{self.name}] always: the start did not work (failure {st['fails']}), next try in {delay} s")
            except Exception as exc:   # docker slow or hung (a timeout): a failed start, never a start left "in flight" for ever
                delay = alwayslib.finish_start(st, False, time.time())
                log(f"[{self.name}] always: checking the start failed ({type(exc).__name__}: {exc}), next try in {delay} s")
            finally:
                st["inflight"] = False

    # ---- crons ----
    def due_jobs(self):
        """Enabled jobs of this stack as (id, name, next_run_epoch, interval_minutes or None), read with `docker cp`
        (works on a stopped container). Jobs in cron.ignore_names are left out: e.g. jobwatch."""
        with tempfile.TemporaryDirectory() as d:
            dst = os.path.join(d, "jobs.json")
            if docker("cp", f"{self.brain}:/root/.hermes/cron/jobs.json", dst).returncode != 0:
                # A container recreated with --no-start has no jobs.json yet: use the persisted copy
                # (start_hermes.sh restores it from there on the first start).
                if self.brain_up():
                    return []
                # Through the container's own mount first: the persisted folder is root-only on the NFS share (cron/ is 0700), so the
                # host's account cannot open it, and `docker cp` reads a created, never started container's mounts too.
                if docker("cp", f"{self.brain}:/hermes-persist/cron/jobs.json", dst).returncode != 0:
                    dst = os.path.join(self.persist_dir, "cron", "jobs.json")
            try:
                jobs = json.load(open(dst)).get("jobs", [])
            except PermissionError:
                if not self.__dict__.get("_jobs_denied"):
                    self._jobs_denied = True
                    log(f"[{self.name}] cannot read the persisted {dst} (root-only) nor copy it from the container: its crons wake nothing "
                        f"until the brain has started once")
                return []
            except (OSError, ValueError, AttributeError):
                return []
        out = []
        for j in jobs:
            if not j.get("enabled", True) or j.get("paused_at") or j.get("name") in CFG["cron"]["ignore_names"]:
                continue
            nxt = parse_iso(j.get("next_run_at"))
            sched = j.get("schedule") or {}
            every = sched.get("minutes") if sched.get("kind") == "interval" else None
            jid, name = j.get("id", "?"), j.get("name", "?")
            offset = iso_offset(j.get("next_run_at"))
            daily = sched.get("kind") == "cron" and bool(DAILY_CRON_RE.match(str(sched.get("expr", "")).strip()))
            self.job_info[jid] = (name, offset, daily)
            if nxt and daily and offset is not None and name in (CFG.get("night") or {}).get("jobs", ()):
                nxt = night_next(nxt, offset, self.night_done.get(jid))   # tonight's fixed run is not woken for once the early run took it
            if nxt:
                out.append((jid, name, nxt, every))
        return out

    def notify_fast_jobs(self, jobs):
        """Tell the person (once per job) that a job asking for less than min_interval fires at most that often."""
        floor = CFG["cron"]["min_interval_min"]
        done = set(self.load_state().get("notified", []))
        for jid, name, _nxt, every in jobs:
            if every is None or every >= floor or jid in done:
                continue
            log(f"[{self.name}] cron '{name}' asks every {every} min: it will fire at most every {floor} min")
            if self.tg_on and not self.quiet():
                lang = self.person_lang()
                for uid in self.tg_allowed:
                    self.say(uid, L.tr("⏰ The cron «{name}» asks to run every {every} min. This server sleeps when it is not used, "
                                       "so it fires at most every {floor} min.", lang, name=name, every=every, floor=floor))
            done.add(jid)
            self.save_state(notified=sorted(done))

    def plan_cron(self):
        """For a sleeping stack: the next grid point (every grid_minutes, shifted per stack) at which something is due,
        serialised against the other stacks. Nothing due (or only ignored jobs) = no wake planned at all."""
        c = CFG["cron"]
        jobs = self.due_jobs()
        self.notify_fast_jobs(jobs)
        if not jobs:
            self.cron_due = None
            return
        floor = max(self.cron_last_wake.get(j[0], 0) + c["min_interval_min"] * 60 for j in jobs)
        now = time.time()
        earliest = min(jobs, key=lambda j: j[2])
        want = max(earliest[2], floor, now)
        grid = c["grid_minutes"] * 60
        phase = (self.index * c["stack_offset_seconds"]) % grid
        t = math.ceil((want - phase) / grid) * grid + phase     # one wake per grid period serves every job due by then
        # A job at a fixed time (a cron expression, not an interval) is woken for at the slot BEFORE its time and held until it
        # runs, so it starts on time instead of up to one grid period late (the 07:30 news digest used to arrive at 08:22).
        self.cron_early_due = None
        t_before = early_slot(want, earliest[3] is None and want == earliest[2], t, grid, max(floor, now), c.get("early_max_minutes", c["grid_minutes"]) * 60)
        if t_before is not None:
            t, self.cron_early_due = t_before, want
        with PLAN_LOCK:
            t = max(t, LAST_CRON_WAKE[0] + c["slot_seconds"])
            taken = sorted(s.cron_due for s in STACKS.values() if s is not self and s.cron_due)
            for _ in range(len(taken) + 1):  # slide forward until no other stack's slot overlaps
                clash = [o for o in taken if abs(t - o) < c["slot_seconds"]]
                if not clash:
                    break
                t = max(clash) + c["slot_seconds"]
            self.cron_due = t

    def cron_tick(self):
        if self.brain_up() or self.booting or self.stopping or getattr(self, "updating", False):
            self.cron_due = None
            return
        if self.cron_due is None or time.time() > self.cron_due + 3600:
            self.plan_cron()
        if self.cron_due and time.time() >= self.cron_due:
            # Last look before spending RAM: is anything STILL due? (the stack may have run its jobs while awake). A fixed-time job
            # woken for early counts as due when its time falls before the planned early due time.
            horizon = max(time.time(), self.cron_early_due or 0)
            pending = [j for j in self.due_jobs() if j[2] <= horizon]
            if not pending:
                self.cron_due = self.cron_early_due = None
                return
            # the hold covers the wait until the fixed time and then the usual hold for the run
            self.cron_hold_min = (max(j[2] for j in pending) + CFG["cron"]["hold_seconds"]) if self.cron_early_due else 0.0
            with PLAN_LOCK:
                LAST_CRON_WAKE[0] = time.time()
            early = int(max(0, (self.cron_early_due or 0) - time.time()))
            log(f"[{self.name}] waking for a scheduled cron ({len(pending)} job(s) due)" + (f", {early} s ahead of its fixed time" if early else ""))
            self.cron_early_due = None
            self.cron_pending_ids = [j[0] for j in pending]   # marked as woken-for only if the wake really happens
            self.cron_due = None
            threading.Thread(target=self.wake, args=("cron", False, None), daemon=True).start()

    # ---- night jobs (see "Night jobs" at the top) ----
    def night_tick(self):
        nc = CFG.get("night") or {}
        if not nc.get("jobs") or self.booting or self.stopping or getattr(self, "updating", False) or self.night_starting:
            return
        now = time.time()
        if now - self.night_jobs[0] >= NIGHT_READ_S:
            self.night_jobs = (now, self.due_jobs())
        for jid, name, nxt, _ in self.night_jobs[1]:
            _, offset, daily = self.job_info.get(jid, (name, None, False))
            if name not in nc["jobs"] or not daily or offset is None:
                continue
            up = self.brain_up()
            what = night_decision(now, nxt, offset, self.night_done.get(jid), nc["after"], now - self.last_activity,
                                  nc["idle_minutes"] * 60, up, self.night_retry_at)
            if what in ("none", "wait") or (what == "run" and self.busy()):
                continue
            with PLAN_LOCK:   # one cron-like wake per slot across all stacks
                if now < LAST_CRON_WAKE[0] + CFG["cron"]["slot_seconds"] or any(s.booting for s in STACKS.values()):
                    continue
                LAST_CRON_WAKE[0] = now
            self.night_starting = True
            key = night_key(night_next(nxt, offset, self.night_done.get(jid)), offset)
            log(f"[{self.name}] night job {name}: idle {int((now - self.last_activity) // 60)} min after {nc['after']}, "
                f"{'waking to start' if what == 'wake' else 'starting'} it early")
            threading.Thread(target=self.night_run, args=(jid, name, key, what == "wake"), daemon=True).start()
            return

    def night_triggered(self, jid, since):
        """Did `hermes cron run` take effect at or after `since`? Read from the job itself (jobs.json): Hermes stamps manual_run_at
        when the run is queued and last_run_at when it ends. For a CLI call that timed out, whose exit code is lost."""
        with tempfile.TemporaryDirectory() as d:
            dst = os.path.join(d, "jobs.json")
            try:
                if docker("cp", f"{self.brain}:/root/.hermes/cron/jobs.json", dst, timeout=30).returncode != 0:
                    return False
                jobs = json.load(open(dst)).get("jobs", [])
            except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
                return False
        for j in jobs:
            if isinstance(j, dict) and j.get("id") == jid:
                return any((parse_iso(j.get(k)) or 0) >= since - 1 for k in ("manual_run_at", "last_run_at"))
        return False

    def night_run(self, jid, name, key, wake):
        retry = CFG["cron"]["retry_seconds"]
        try:
            if wake:
                self.cron_pending_ids = [jid]
                self.wake("cron", False, None)
                if not self.brain_up():
                    self.night_retry_at = time.time() + retry
                    log(f"[{self.name}] night job {name}: the wake did not happen, retry in {retry}s")
                    return
            self.cron_hold_until = max(self.cron_hold_until, time.time() + CFG["cron"]["hold_seconds"])   # until Hermes's next tick runs it
            since = time.time()
            try:
                rc = docker("exec", self.brain, "hermes", "cron", "run", jid).returncode
            except subprocess.TimeoutExpired:
                # The CLI is slow right after a boot (one CPU): the run may be queued, or already over, when the 90 s end. A thread
                # that died here left the night unmarked and retried it hours later; look at the job instead.
                rc = 0 if self.night_triggered(jid, since) else None
                log(f"[{self.name}] night job {name}: hermes cron run timed out, "
                    f"{'but the job was queued: counted as started' if rc == 0 else 'the job was not queued'}")
            if rc != 0:
                self.night_retry_at = time.time() + retry
                log(f"[{self.name}] night job {name}: hermes cron run failed (rc={rc}), retry in {retry}s")
                return
            self.night_done[jid] = key
            self.night_done = {k: v for k, v in self.night_done.items() if k in self.job_info}   # forget removed jobs
            self.save_state(night_done=self.night_done)
            self.night_jobs = (0.0, [])   # re-read: next_run_at moved
            log(f"[{self.name}] night job {name}: started for the night of {key}")
        except Exception as exc:   # never a dead thread with the night unmarked and no retry clock
            self.night_retry_at = time.time() + retry
            log(f"[{self.name}] night job {name}: start failed ({type(exc).__name__}: {exc}), retry in {retry}s")
        finally:
            self.night_starting = False

    # ---- tasks (ops/wake/tareas_hook.py) ----
    def tell_done(self, req):
        """The person hears, from this bot, that a task it filed came back (once per task and kind; a waker restart may repeat it once)."""
        told = self.__dict__.setdefault("done_told", set())
        notes = done_notices(req, notice_lang(None, getattr(self, "lang", "")), told)   # getattr: test shims skip __init__
        if not notes:
            return
        for key, _ in notes:
            told.add(key)
        sent = self.tell_person("\n".join(text for _, text in notes))
        log(f"[{self.name}] told the person {len(notes)} task result(s) came back, accepted by {sent}")

    def read_task_request(self):
        """The receiver's request file as a dict, None when there is none, or False when it is unreadable (dropped by task_decision)."""
        try:
            fd = os.open(self.task_file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError:
            return False
        try:
            with os.fdopen(fd, "rb") as f:
                raw = f.read(TASK_REQUEST_MAX_BYTES + 1)
            return json.loads(raw) if len(raw) <= TASK_REQUEST_MAX_BYTES else False
        except (OSError, ValueError):
            return False

    def drop_task_request(self):
        try:
            os.unlink(self.task_file)
        except OSError:
            pass

    def run_task_hooks(self):
        """The brain is already up (no wake, so wake() runs no hooks): run the "task" hooks, then hold the stack awake for the run."""
        try:
            self.run_hooks("task", None)
        finally:
            now = time.time()
            self.cron_hold_until = max(self.cron_hold_until, now + CFG["task"]["hold_seconds"])
            self.task_hold_until = self.cron_hold_until
            self.task_retry_at = self.task_retry_after_hooks()   # a hook that left the request behind is not rerun on every tick
            self.task_starting = False

    def task_retry_after_hooks(self):
        """When the next task request may start a run: the hooks took the request (the run started) -> soon, so a second task filed while the
        first ran waits about a minute, not task.retry_seconds; the request is still there (the start failed) -> task.retry_seconds."""
        took = self.read_task_request() is None
        return time.time() + (CFG["task"].get("next_run_seconds", 60) if took else CFG["task"]["retry_seconds"])

    def count_task_try(self):
        """Count one run of the task hooks for the pending request; False (and the request dropped, the operator told) past task.max_tries.
        Kept in memory, not in the request file, so it cannot race with the receiver rewriting that file."""
        req = self.read_task_request()
        if not isinstance(req, dict):
            return True   # nothing pending (or unreadable, which task_decision drops): the hooks have nothing to repeat
        first = req.get("first_ts")
        if self.task_tries[0] != first:
            self.task_tries = [first, 0]
        self.task_tries[1] += 1
        cap = int(CFG["task"].get("max_tries", 5))
        if self.task_tries[1] <= cap:
            return True
        log(f"[{self.name}] task request dropped: the task hooks ran {cap} times and it is still pending (hook not executable or crashing?)")
        ops("alert", f"task:{self.name}:stuck", f"{self.name}: a task request failed to start after {cap} waker attempts; I dropped it "
                                                f"(the task stays open on the board). Check the 40-task-run hook and the tareas_run logs.")
        self.drop_task_request()
        self.task_tries = [None, 0]
        return False

    def poll_task_run(self):
        """running | finished | unknown, asked of the run starter (it holds the know-how of the API and reads the key itself, never this process)."""
        if time.time() - self.task_poll[0] < CFG["task"].get("poll_seconds", 30):
            return self.task_poll[1]
        word = "unknown"
        try:
            r = subprocess.run([sys.executable, TASK_RUN_SCRIPT, "--stack", self.name, "--check"], capture_output=True, text=True, timeout=60,
                               env=dict(os.environ, WAKE_STATE_DIR=STATE_DIR, WAKE_CONFIG=CONFIG))
            last = (r.stdout.strip().splitlines() or [""])[-1].strip()
            word = last if last in ("running", "finished") else "unknown"
        except (OSError, subprocess.SubprocessError):
            pass
        self.task_poll = (time.time(), word)
        return word

    def report_task_run(self):
        """The person gets the finished task run's own answer through this bot (a run started by the board has no chat to answer in).
        The run starter fetches it (it holds the API know-how and the key); only its text comes back here."""
        try:
            r = subprocess.run([sys.executable, TASK_RUN_SCRIPT, "--stack", self.name, "--report", "--lang", notice_lang(None, self.lang)],
                               capture_output=True, text=True, timeout=60,
                               env=dict(os.environ, WAKE_STATE_DIR=STATE_DIR, WAKE_CONFIG=CONFIG))
            d = json.loads((r.stdout.strip().splitlines() or ["{}"])[-1])
        except (OSError, subprocess.SubprocessError, ValueError):
            return
        text = d.get("text") if isinstance(d, dict) and isinstance(d.get("text"), str) else ""
        if not text.strip():
            log(f"[{self.name}] task run finished with no answer to pass on")
            return
        sent = self.tell_person("📋 " + text)
        log(f"[{self.name}] task run's answer ({len(text)} chars, status {d.get('status') or '?'}) passed to the person, accepted by {sent}")

    # ---- idle-time work (ops/wake/ocio_wake.py decides, ocio_run.py starts one unit; the queue is /workdir/ocio/queue.json) ----
    def ocio_state(self):
        try:
            with open(self.ocio_state_file) as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def ocio_save(self, st):
        try:
            tmp = self.ocio_state_file + ".tmp"
            with open(tmp, "w") as f:
                json.dump(st, f)
            os.replace(tmp, self.ocio_state_file)
        except OSError:
            pass

    def ocio_before_sleep(self):
        """Called at the moment the idle rule would stop the brain (nothing busy). Starts ONE idle-time unit and returns True when there is queued
        work and the rules allow it; False means "sleep as always". Never called for a stack that is down, so it never wakes one."""
        c = getattr(self, "ocio", None)
        if c is None:
            return False
        now = time.time()
        qpath = os.path.join(self.workdir, "ocio", "queue.json")
        n = ociolib.waiting(qpath, now, c["stale_seconds"])
        if not n and os.path.exists(qpath) and not os.access(qpath, os.R_OK) and not self.__dict__.get("_ocio_denied"):
            self._ocio_denied = True   # an older ocio.py wrote it 0600 (Hermes's umask): nothing starts until the stack rewrites it 0644
            log(f"[{self.name}] idle-time queue {qpath} is not readable by the waker: no unit starts (the next queue change rewrites it 0644)")
        st = self.ocio_state()
        what, why = ociolib.decide(c, now, st, n, False, os.path.exists(os.path.join(STATE_DIR, f"{self.name}.update_pending")), True)
        if what != "start":
            return False
        try:
            r = subprocess.run([sys.executable, OCIO_RUN_SCRIPT, "--stack", self.name], capture_output=True, text=True, timeout=90,
                               env=dict(os.environ, WAKE_STATE_DIR=STATE_DIR, WAKE_CONFIG=CONFIG))
            ok = r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if not ok:
            self.ocio_save(ociolib.failed(st, now, c["retry_seconds"]))
            log(f"[{self.name}] idle-time unit not started: the run could not be asked for; next try in {int(c['retry_seconds'])} s")
            return False
        self.ocio_save(ociolib.started(st, now))
        self.ocio_poll = (0.0, "unknown")
        log(f"[{self.name}] idle-time unit started ({n} waiting): the stack stays up until it is over")
        return True

    def ocio_poll_run(self):
        if time.time() - self.ocio_poll[0] < CFG["task"].get("poll_seconds", 30):
            return self.ocio_poll[1]
        word = "unknown"
        try:
            r = subprocess.run([sys.executable, OCIO_RUN_SCRIPT, "--stack", self.name, "--check"], capture_output=True, text=True, timeout=60,
                               env=dict(os.environ, WAKE_STATE_DIR=STATE_DIR, WAKE_CONFIG=CONFIG))
            last = (r.stdout.strip().splitlines() or [""])[-1].strip()
            word = last if last in ("running", "finished") else "unknown"
        except (OSError, subprocess.SubprocessError):
            pass
        self.ocio_poll = (time.time(), word)
        return word

    def ocio_run_busy(self):
        """An idle-time unit's run is still going (its record exists and it is neither finished nor older than unit_max_seconds). Drops the record when over."""
        path = getattr(self, "ocio_run_file", "")
        c = getattr(self, "ocio", None)
        if not path or c is None or not os.path.exists(path):
            return False
        try:
            with open(path) as f:
                rec = json.load(f)
        except (OSError, ValueError):
            rec = None
        what = ociolib.run_over(rec, time.time(), self.ocio_poll_run, c["unit_max_seconds"])
        if what == "drop":
            try:
                os.unlink(path)
            except OSError:
                pass
            st = self.ocio_state()
            st["last_end"] = time.time()
            self.ocio_save(st)
            self.ocio_poll = (0.0, "unknown")
            log(f"[{self.name}] idle-time unit over")
        return what == "busy"

    def task_run_watch(self):
        """Ask about a board task run on every tick, also while the task hold lasts: busy_reasons() returns before task_run_busy() during
        any hold, so a run that ended in 2 minutes had its answer passed on, and the stack let go, only when the 600 s hold ran out.
        Once the run is over (its record gone) the hold it set ends too, unless a cron set a later one meanwhile."""
        path = getattr(self, "task_run_file", "")
        if not path or not os.path.exists(path):
            return
        self.task_run_busy()
        if not os.path.exists(path) and getattr(self, "task_hold_until", None) is not None:
            if self.cron_hold_until == self.task_hold_until:
                self.cron_hold_until = time.time()
                log(f"[{self.name}] task run over: its hold ends now")
            self.task_hold_until = None

    def task_run_busy(self):
        """A task run started by tareas_run.py is still going (see task_run_decision). Removes the record once it is over or too old."""
        try:
            fd = os.open(getattr(self, "task_run_file", ""), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)   # getattr: test shims skip __init__
        except OSError:
            return False
        try:
            with os.fdopen(fd, "rb") as f:
                rec = json.loads(f.read(4096))
        except (OSError, ValueError):
            rec = None
        seen = []

        def poll():
            word = self.poll_task_run()
            seen.append(word)
            return word
        what = task_run_decision(rec, time.time(), poll, CFG["task"]["hold_seconds"], CFG["task"].get("max_run_seconds", 3600))
        if what == "drop":
            if seen and seen[-1] == "finished":
                self.report_task_run()   # before the record (and its run id) goes away
            try:
                os.unlink(self.task_run_file)
            except OSError:
                pass
            self.task_poll = (0.0, "unknown")
        return what == "busy"

    def task_tick(self):
        req = self.read_task_request()
        if req is None:
            return
        brain_up = self.brain_up()
        what = task_decision(req, time.time(), self.task_retry_at,
                             self.booting or self.stopping or getattr(self, "updating", False) or self.task_starting, brain_up,
                             brain_up and self.busy(), CFG["task"]["max_age_seconds"])
        if what == "drop":
            log(f"[{self.name}] task request dropped (stale or unreadable): the task stays on the board")
            self.drop_task_request()
        if what in ("wake", "run"):
            self.tell_done(req)
        if what == "wake":
            log(f"[{self.name}] waking for a task request")
            threading.Thread(target=self.wake, args=("task", False, None), daemon=True).start()
        elif what == "run":
            log(f"[{self.name}] task request: stack is awake and quiet, starting the run")
            self.task_starting = True
            threading.Thread(target=self.run_task_hooks, daemon=True).start()


def evict_one(exclude=None, last_resort=False):
    """Stop one idle stack to free memory (web first, then brain). True if something was stopped. Order (warm.evict_order): idle
    non-warm stacks, least recently active first; then warm stacks by oldest last_human, never one whose person was active within
    evict_min_idle_seconds. A busy stack is never stopped. An always stack (see "Always-on stacks") comes after all of them and only
    loses its web tier: its brain goes only when last_resort is set (the critical-memory watchdog, once nothing else could be stopped).
    The critical-memory watchdog uses the same order."""
    if os.path.exists(NO_SLEEP):
        return False
    now = time.time()
    cands = {s.name: s for s in STACKS.values()
             if s is not exclude and (s.web_up() or s.brain_up()) and not s.busy()
             and now - s.last_activity > CFG["evict_min_idle_seconds"]}
    # getattr: the tests' stack shims have neither warm_kept nor last_human
    seen = {k: s.last_human() if hasattr(s, "last_human") else None for k, s in cands.items()}
    order = warmlib.evict_order(
        [{"name": k, "busy": False, "warm": getattr(s, "warm_kept", False), "last_activity": s.last_activity,
          "last_human": seen[k]} for k, s in cands.items()],
        now, CFG["evict_min_idle_seconds"])
    picks = alwayslib.evict_candidates(
        [{"name": n, "always": is_always(cands[n]), "web_up": cands[n].web_up(), "brain_up": cands[n].brain_up(), "order": i}
         for i, n in enumerate(order)], last_resort)
    if not picks:
        return False
    s = cands[picks[0][0]]
    # idle and "person ... ago" say how close an eviction came to the person's next message (evict_min_idle_seconds is judged from these)
    log(f"[{s.name}] evicted by the RAM guard (avail={mem_available_mb()}MB, idle {now - s.last_activity:.0f} s, "
        f"person {'never' if seen[s.name] is None else f'{now - seen[s.name]:.0f} s ago'}, "
        f"{f'for {exclude.name}' if exclude is not None else 'critical memory'}"
        f"{', a warm stack: nothing else was idle' if getattr(s, 'warm_kept', False) else ''}"
        f"{', an always stack: ' + ('last resort, critical memory' if picks[0][1] == 'brain' else 'its web tier only') if is_always(s) else ''})")
    if picks[0][1] == "web":
        s.sleep_web()
    else:
        s.sleep_brain()
        s.announce_sleep(cause="ram")
    return True


def warm_carry(s, now):
    """Keep a stack's previous warm decision when this cycle's facts cannot be read (docker inspect failed): never past warm_hours after
    the person's last use, never after /sleep. Reading no facts must not stop a brain somebody is using."""
    try:
        lh = s.last_human()
        return bool(s.warm_kept and s.warm_eligible and lh is not None and 0 <= now - lh < float(warm_cfg("warm_hours")) * 3600
                    and not (s.warm_cleared and lh <= s.warm_cleared))
    except Exception:
        return False


def update_warm():
    """Decide, once per cycle, which stacks are kept warm (Stack.warm_kept): warm.warm_candidate for each eligible stack, then
    warm.warm_plan for warm_max (never more than max_awake - 1, or the cron wakes of the other stacks could never get a slot) and the
    memory limit (reserve_mb + cache_floor_mb free). The new decisions are assigned together at the end (other threads, the RAM guard,
    read warm_kept: it must not flicker to False meanwhile). A fact that cannot be read (container start) or a failure keeps the previous
    decision for a stack inside its warm period (warm_carry) instead of dropping it to the idle rule, which would stop it. The stacks that are
    demoted here are stopped by their own tick (the idle rule, which waits while the person is active) or by the RAM guard."""
    now = time.time()
    kept, carried = [], set()
    try:
        cands = []
        for s in STACKS.values():
            if not (s.warm_eligible and s.brain_up()) or is_always(s):   # an always stack needs no warm slot
                continue
            started = s.container_started()
            if started == math.inf:
                if warm_carry(s, now):
                    carried.add(s.name)
                continue
            lh = s.last_human()
            if warmlib.warm_candidate(True, True, lh, started, s.warm_cleared, now, warm_cfg("warm_hours")):
                cands.append({"name": s.name, "last_human": lh, "est_mb": s.est_brain_mb})
        warm_max = min(int(warm_cfg("warm_max")), max(0, int(CFG.get("max_awake", 4)) - 1))
        kept, demoted = warmlib.warm_plan(cands, mem_available_mb(), CFG["reserve_mb"] + int(warm_cfg("cache_floor_mb")), warm_max)
        for name in demoted:
            if not STACKS[name].warm_demoted_logged:
                STACKS[name].warm_demoted_logged = True
                log(f"[{name}] warm: not kept up (warm_max={warm_max} or free memory under "
                    f"{CFG['reserve_mb'] + int(warm_cfg('cache_floor_mb'))}MB): it follows the normal idle rules")
        for name in kept:
            STACKS[name].warm_demoted_logged = False
    except Exception as exc:
        kept, carried = [], {s.name for s in STACKS.values() if warm_carry(s, now)}
        log(f"warm update failed ({type(exc).__name__}: {exc}): stacks inside their warm period keep their state, the rest follow the normal idle rules")
    for s in STACKS.values():
        s.warm_kept = s.name in kept or s.name in carried


def watchdog_loop():
    warned = 0
    while True:
        time.sleep(min(10, TICK))
        try:
            avail = mem_available_mb()
            if warned and avail > CFG["reserve_mb"]:
                warned = 0
                ops("resolve", "ram:critical", f"RAM recovered ({avail} MB free)")
            if avail < CFG["critical_mb"]:
                with GUARD_LOCK:
                    if not evict_one() and not evict_one(last_resort=True) and time.time() - warned > 60:   # an always brain only as the last resort
                        warned = time.time()
                        log(f"RAM CRITICAL ({avail}MB) and every stack is busy: nothing to stop, new wakes are held")
                        ops("alert", "ram:critical", f"RAM critical ({avail} MB free) and every stack is busy: "
                                                     f"nothing can be freed, new wakes wait.")
        except Exception as exc:
            log(f"watchdog error: {exc}")


def early_slot(want, fixed, t_after, grid, lower, early_max):
    """The slot BEFORE a fixed-time job, or None to keep t_after (the first slot at or after it). Only for a fixed-time job that sets
    `want` itself (not the min-interval floor or "now"), when its time is not on a slot, the earlier slot is still ahead (>= lower)
    and the wait from that slot to the job is at most early_max seconds."""
    if not fixed or t_after <= want:
        return None
    t_before = t_after - grid
    if t_before < lower or want - t_before > early_max:
        return None
    return t_before


SUSPEND_MIN_S = 2.0   # a jump of CLOCK_BOOTTIME over CLOCK_MONOTONIC larger than this between two loops = the host was suspended


def boot_gap():
    """CLOCK_BOOTTIME - CLOCK_MONOTONIC: grows exactly by the time the host spent suspended (MONOTONIC stops, BOOTTIME does not).
    Unlike wall-clock vs monotonic, an NTP step does not move it. None where the clocks are missing (not Linux)."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME) - time.clock_gettime(time.CLOCK_MONOTONIC)
    except (AttributeError, OSError):
        return None


def suspended_for(prev_gap, cur_gap):
    """Seconds the host slept between two readings of boot_gap() (0 when it did not, or when a reading is missing)."""
    if prev_gap is None or cur_gap is None:
        return 0.0
    d = cur_gap - prev_gap
    return d if d > SUSPEND_MIN_S else 0.0


def sleeper_loop():
    last = 0
    gap = boot_gap()
    while True:
        snaps = {n: s.stamp_snapshot() for n, s in STACKS.items()}   # what after_suspend may move: values stamped later are left alone
        time.sleep(min(5, TICK))
        cur = boot_gap()
        slept = suspended_for(gap, cur)
        gap = cur
        if slept:   # before any tick: sleeping is not being idle, holds and graces did not run out while the host slept
            log(f"host resumed after {slept:.0f} s suspended: idle clocks, holds and graces moved forward by that much")
            for n, s in STACKS.items():
                try:
                    s.after_suspend(slept, snaps.get(n))
                except Exception as exc:
                    log(f"[{s.name}] after_suspend failed: {exc}")
            if FROZEN["ts"]:   # the notes put up by the suspend hook come down (each stack in its own thread: they retry)
                FROZEN["ts"] = 0
                for s in STACKS.values():
                    threading.Thread(target=s.host_resumed, daemon=True).start()
        for s in STACKS.values():   # every ~5 s, not every TICK: a test wake stands for a message, it should start as fast (one stat each)
            try:
                s.test_wake_tick()
            except Exception as exc:
                log(f"[{s.name}] test wake tick failed: {type(exc).__name__}")
        if time.time() - last < TICK:
            continue
        last = time.time()
        update_warm()
        refresh_images(STACKS.values())
        for s in STACKS.values():
            try:
                s.tick()
                s.cron_tick()
                s.task_tick()
                s.night_tick()   # last: a bad "night" config must not stop the task tick
            except Exception as exc:  # never die: one bad tick must not stop the sleeper
                log(f"[{s.name}] tick failed: {exc}")



FROZEN = {"ts": 0}   # when the last host-suspend.req was answered (0: no notes from a suspend are up)


def suspend_watch_loop():
    """Answer the host's system-sleep hook: it writes a token to host-suspend.req right before a suspend and waits (10 s at most) for the
    same token in host-suspend.ack. Every stack puts up its notes in parallel, bounded by SUSPEND_NOTE_BUDGET_S. If no suspend follows
    within 90 s (it was cancelled), the notes are put back as if the host had resumed."""
    req, ack, done = os.path.join(STATE_DIR, SUSPEND_REQ), os.path.join(STATE_DIR, SUSPEND_ACK), ""
    while True:
        time.sleep(0.5)
        try:
            token = open(req).read().strip()[:64]
        except OSError:
            continue
        if not token or token == done:
            continue
        done, gap = token, boot_gap()
        resume_s = float(CFG.get("host_resume_s", HOST_RESUME_S))
        threads = [threading.Thread(target=s.host_freezing, args=(resume_s,), daemon=True) for s in STACKS.values()]
        for t in threads:
            t.start()
        end = time.time() + SUSPEND_NOTE_BUDGET_S
        for t in threads:
            t.join(max(0.0, end - time.time()))
        FROZEN["ts"] = time.time()
        try:
            with open(ack + ".tmp", "w") as f:
                f.write(token)
            os.replace(ack + ".tmp", ack)
        except OSError as exc:
            log(f"host suspend: could not write the answer for the hook: {exc}")
        log("host suspend announced: frozen and sleep notes put up" + ("" if all(not t.is_alive() for t in threads) else " (some still sending)"))
        for _ in range(180):   # 90 s: the sleeper notices a real suspend (and calls host_resumed); a cancelled one is undone here
            time.sleep(0.5)
            if suspended_for(gap, boot_gap()) or not FROZEN["ts"]:
                break
        else:
            if FROZEN["ts"]:
                FROZEN["ts"] = 0
                log("host suspend announced but it did not happen within 90 s: the notes are put back")
                for s in STACKS.values():
                    threading.Thread(target=s.host_resumed, daemon=True).start()


PAGE = """<!doctype html><html lang="__LANG__"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__</title><style>
:root{color-scheme:light dark;--bg:#fff;--fg:#1c1c1e;--mut:#6b6b70;--ac:#4f46e5}
@media(prefers-color-scheme:dark){:root{--bg:#111114;--fg:#f2f2f4;--mut:#9a9aa2;--ac:#818cf8}}
body{margin:0;min-height:100vh;display:grid;place-items:center;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,sans-serif}
main{text-align:center;padding:0 16px}.s{width:44px;height:44px;margin:0 auto 22px;border:4px solid var(--mut);border-top-color:var(--ac);border-radius:50%;animation:r 1s linear infinite}
@keyframes r{to{transform:rotate(360deg)}}h1{font-size:1.3rem;margin:0 0 6px}p{color:var(--mut);margin:0}
</style></head><body><main><div class="s"></div><h1>__HEAD__</h1>
<p id="m">__WAIT__</p></main>
<script>
function go(){if(location.pathname==='/error')location.replace('/');else location.reload()}
let n=0;async function t(){try{const r=await fetch('/__wake/status',{cache:'no-store'});const j=await r.json();
if(j.state==='ready'){go();return}
document.getElementById('m').textContent=j.state==='queued'?'__JS_QUEUED__':'__JS_WAIT__';
if(j.state==='asleep'&&n>2){go();return}}catch(e){}
n++;if(n>90)document.getElementById('m').textContent='__JS_SLOW__';
setTimeout(t,2000)}setTimeout(t,2000);
</script></body></html>"""


def loading_page(lang, est):
    """PAGE in the person's language; `est` is how many seconds a wake takes."""
    wait = L.tr("It takes about {s} seconds. Your chats and files are intact.", lang, s=est)
    js = lambda text: text.replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ").replace("<", "\\u003c")   # inside a '...' of the script
    fields = {"LANG": html.escape(lang or "en"), "TITLE": html.escape(L.tr("Waking Hermes", lang), quote=False),
              "HEAD": html.escape(L.tr("Waking Hermes…", lang), quote=False), "WAIT": html.escape(wait, quote=False), "JS_WAIT": js(wait),
              "JS_QUEUED": js(L.tr("Another person is starting their Hermes and you are next. Wait a moment, your chats are intact.", lang)),
              "JS_SLOW": js(L.tr("It is taking longer than usual. Reload the page in a moment.", lang))}
    return re.sub(r"__(LANG|TITLE|HEAD|WAIT|JS_WAIT|JS_QUEUED|JS_SLOW)__", lambda m: fields[m.group(1)], PAGE)


def is_person_send(method, path, headers):
    """A logged-in person sending a message: POST to a send endpoint with the `token` cookie or an Authorization header. A bot, a scanner
    or an old tab's background POST (settings, timezone, tags) is not, and stays a plain 503."""
    if method != "POST" or not SEND_PATH.match(path.split("?")[0]):
        return False
    return logged_in(headers)


def logged_in(headers):
    """The request carries Open WebUI's `token` cookie or an Authorization header."""
    return bool(re.search(r"(?:^|;\s*)token=", headers.get("Cookie", "")) or headers.get("Authorization"))


def is_person_fetch(method, path, headers):
    """A logged-in person's click in an open tab: a GET of app data or a code chunk (FETCH_PREFIXES), not the tab's background polling
    (IGNORED) and not a websocket. Safe to hold and replay at any time: a GET changes nothing."""
    p = path.split("?")[0]
    if method != "GET" or not p.startswith(FETCH_PREFIXES) or p.startswith(IGNORED) or headers.get("Upgrade"):
        return False
    # the cookie, not a bare Authorization header: a browser tab always sends it (code chunks carry nothing else); a scanner rarely does
    return bool(re.search(r"(?:^|;\s*)token=[^;\s]", headers.get("Cookie", "")))


def replay_allowed(upstream_hint, state):
    """May the held request be replayed to Open WebUI without risking a duplicate? Only if Open WebUI never saw it. The front's @wake
    location passes `$upstream_status` as X-Wake-Upstream-Status: 502 (or "-", the DNS lookup of a stopped container failing) means
    nothing was received there; 503/504 mean Open WebUI itself answered, and a replay would send the message twice. Without the header
    (a front not yet updated) the stack must not be running."""
    if upstream_hint is None:
        return state != "ready"
    return all(t in ("502", "-") for t in re.split(r"[,\s]+", upstream_hint.strip() or "-") if t)


def read_body(rfile, headers, limit=MAX_HOLD_BODY):
    """The request body (Content-Length or chunked) or None when it is longer than limit or ends early."""
    if "chunked" in headers.get("Transfer-Encoding", "").lower():
        out = b""
        while True:
            size = int((rfile.readline(100) or b"x").split(b";")[0].strip() or b"x", 16)
            if size == 0:
                while rfile.readline(1000) not in (b"\r\n", b"\n", b""):
                    pass
                return out
            out += rfile.read(size)
            rfile.readline(10)
            if len(out) > limit:
                return None
    n = int(headers.get("Content-Length") or 0)
    if n > limit:
        return None
    data = rfile.read(n) if n else b""
    return data if len(data) == n else None


class ReplaySent(Exception):
    """The held request reached Open WebUI but no answer came back: it may have been taken, so it is never sent again."""


def replay_to_web(stack, method, path, headers, body, deadline):
    """Send the held request to the stack's Open WebUI and return (response, connection). Only a failure to CONNECT is
    retried until deadline (nothing was sent yet). Once the body went out, any error raises ReplaySent and is not retried:
    a reset after the send can mean Open WebUI already took the message, and a second copy would be a duplicate turn.
    Raises OSError when it never connected."""
    import http.client
    fwd = {k: v for k, v in headers.items() if k.lower() not in HOP_BY_HOP}
    fwd["Content-Length"] = str(len(body))
    port = int(stack.web_health_port)
    last = OSError("no address for the web container")
    while True:
        for ip in ips(stack.web[0]):
            conn = http.client.HTTPConnection(ip, port, timeout=5)
            try:
                conn.connect()
            except OSError as exc:
                last = exc
                conn.close()
                continue
            try:
                conn.sock.settimeout(3600)   # a turn can run for many minutes, as in the front (proxy_read_timeout)
                conn.request(method, path, body=body, headers=fwd)
                return conn.getresponse(), conn
            except (OSError, http.client.HTTPException) as exc:
                conn.close()
                raise ReplaySent(f"{type(exc).__name__}: {exc}") from exc
        if time.time() >= deadline:
            raise last
        time.sleep(1)


def make_handler(stack):
    get_slots = threading.BoundedSemaphore(HOLD_GET_MAX)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body, ctype, extra=None):
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _asleep(self):
            return self._send(503, json.dumps({"error": "asleep"}), "application/json", {"Retry-After": "30"})

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/__wake/status":
                return self._send(200, json.dumps({"state": stack.public_state()}), "application/json")
            # Only a browser navigation to a document wakes a stack, never a bot or a fetch(). Browsers omit Sec-Fetch-*
            # on plain http to a non-localhost address (the LAN way in), so without them a request still counts when
            # it asks for HTML AND carries Upgrade-Insecure-Requests: 1, which every browser navigation sends and
            # curl, scanners and link previewers normally do not; a webview or older browser that omits it still counts
            # with a browser User-Agent that is not a bot or link previewer.
            mode = self.headers.get("Sec-Fetch-Mode")
            if mode is None:
                ua = self.headers.get("User-Agent", "")
                nav = "text/html" in self.headers.get("Accept", "") and (
                    self.headers.get("Upgrade-Insecure-Requests") == "1"
                    or (ua.startswith("Mozilla/") and not NOT_A_PERSON.search(ua)))
            else:
                nav = mode == "navigate" and self.headers.get("Sec-Fetch-Dest") == "document"
            if nav and not path.startswith(IGNORED):
                threading.Thread(target=stack.wake, args=("web", True), daemon=True).start()
                return self._send(503, loading_page(stack.person_lang(), stack.boot_estimate()), "text/html; charset=utf-8", {"Retry-After": "5"})
            if not nav and is_person_fetch("GET", self.path, self.headers):   # a click in a tab left open: wake, hold, replay
                if not get_slots.acquire(blocking=False):
                    return self._asleep()
                try:
                    text = L.tr(HOLD_FAIL_VIEW, notice_lang(None, stack.lang))
                    return self._hold_and_replay(self.path, b"", text, text)
                finally:
                    get_slots.release()
            return self._asleep()

        def _fail_send(self, code, why, text):
            log(f"[{stack.name}] held request NOT delivered ({why}): {self.command} {self.path.split('?')[0]}")
            return self._send(code, json.dumps({"error": why, "detail": text}), "application/json", {"Retry-After": "30"})

        def do_POST(self):
            """A person's message sent while the stack sleeps: wake, hold, replay (see the design comment). Anything else is a plain 503."""
            path = self.path
            if not is_person_send("POST", path, self.headers) or not replay_allowed(
                    self.headers.get("X-Wake-Upstream-Status"), stack.public_state()):
                return self._asleep()
            text = L.tr(HOLD_FAIL, notice_lang(None, stack.lang))
            try:
                body = read_body(self.rfile, self.headers)
            except (ValueError, OSError):
                body = None
            if body is None:   # too big, cut short, or the front did not pass the body on
                return self._fail_send(413 if self.headers.get("Content-Length", "0").isdigit()
                                       and int(self.headers["Content-Length"]) > MAX_HOLD_BODY else 400, "body_unavailable", text)
            return self._hold_and_replay(path, body, text, L.tr(HOLD_UNSURE, notice_lang(None, stack.lang)))

        def _hold_and_replay(self, path, body, text, unsure):
            """Wake the stack, hold this request until it is ready (bounded), replay it to Open WebUI once and stream the answer back."""
            t0 = time.time()
            hold = stack.hold_seconds()
            log(f"[{stack.name}] holding {self.command} {path.split('?')[0]} ({len(body)} bytes) for a wake, up to {hold}s")
            state = stack.wake_and_hold(hold)
            if state != "ready":
                return self._fail_send(503, f"wake_{state}", text)
            try:
                resp, conn = replay_to_web(stack, self.command, path, self.headers, body, time.time() + REPLAY_GRACE_S)
            except ReplaySent as exc:   # it may have arrived: never resend, say so (a reload shows whether it is there)
                log(f"[{stack.name}] held request sent to Open WebUI but no answer came back: {exc}")
                return self._fail_send(502, "replay_unconfirmed", unsure)
            except OSError as exc:
                log(f"[{stack.name}] held request: Open WebUI not reachable after the wake: {exc}")
                return self._fail_send(503, "web_unreachable", text)
            stack.last_activity = time.time()
            log(f"[{stack.name}] held {path.split('?')[0]} replayed after {time.time() - t0:.1f}s: {resp.status}")
            try:   # stream the answer as it arrives (an SSE chat turn), HTTP/1.0 style: no length, the connection closes at the end
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    if k.lower() not in HOP_BY_HOP:
                        self.send_header(k, v)
                if resp.getheader("Content-Length"):
                    self.send_header("Content-Length", resp.getheader("Content-Length"))
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                while True:
                    chunk = resp.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except OSError:   # the person closed the tab: nothing to deliver to
                pass
            finally:
                conn.close()
                stack.last_activity = time.time()

        do_PUT = do_PATCH = do_DELETE = do_HEAD = lambda self: self._asleep()
    return Handler


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def listen(s, wait_s=120):
    """Server on the stack's address, the gateway of its Docker network. Right after a host boot Docker may not have
    brought that network up yet (EADDRNOTAVAIL, seen after a power cut: the unit failed and its alert
    went out as a false alarm), so wait for it. Any bind error is retried forever (one log line per distinct error,
    an operator alert after wait_s): a stack whose network is missing or whose port is taken must not take down the
    waker of every other stack."""
    t0 = time.time()
    last, alerted = None, False
    while True:
        try:
            srv = Server((s.bind, s.port), make_handler(s))
            if alerted:
                ops("resolve", f"waker:{s.name}:bind", f"{s.name}: the waker is listening again on {s.bind}:{s.port}")
            return srv
        except OSError as e:
            if e.errno != last:
                last = e.errno
                log(f"[{s.name}] cannot listen on {s.bind}:{s.port} ({errno.errorcode.get(e.errno, e.errno)}): retrying"
                    + (f", alert after {wait_s}s" if e.errno == errno.EADDRNOTAVAIL else ""))
            if not alerted and time.time() - t0 > wait_s:
                alerted = True
                ops("alert", f"waker:{s.name}:bind", f"{s.name}: the waker cannot listen on {s.bind}:{s.port} "
                                                    f"({errno.errorcode.get(e.errno, e.errno)}) for {wait_s} s; "
                                                    f"this stack does not wake by itself. Check the stack's Docker network.")
            time.sleep(2 if e.errno == errno.EADDRNOTAVAIL else 5)


def serve(s):
    listen(s).serve_forever()


# ---- Overview (see "Overview" in the module docstring): one read-only answer for the operator's LAN page ----
OVERVIEW_PATH = "/__wake/all"
TURN_REASONS = ("agent_turn", "recent_turn")
# Build age for the overview: which build each stack runs and since when. Filled by refresh_images() in the main
# loop (one docker call per image id this process has not seen, one per stack whose recorded image changed, latest at most every
# LATEST_S), read by stack_overview() with no docker call.
IMAGE_META = {}         # image id -> {"created": epoch of the build, "build": rev from its build-<rev> tag or None}
IMAGE_SINCE = {}        # stack name -> (image id, epoch the brain was created on it or None, when to retry a None)
LATEST = {"at": 0.0}    # aibridge-hermes-agent:latest: {"image", "created", "build", "at"}
LATEST_S = 300
IMAGE_RETRY_S = 600     # a failed read (docker busy, container missing) is tried again after this, never cached for the process's life
LATEST_TAG = "aibridge-hermes-agent:latest"
BUILD_TAG = re.compile(r"aibridge-hermes-agent:build-([A-Za-z0-9._-]{1,40})$")
# ops/degraded_level.py's host-only state: each stack's predicted model level, passed to the overview as is (operator only)
DEGRADED_STATE = os.path.expanduser(os.environ.get("DEGRADED_STATE", "~/.local/state/degraded_levels.json"))


def docker_time(v):
    """Epoch of a docker timestamp (2026-11-29T22:19:07.123456789Z or with an offset), or None."""
    m = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.\d+)?(Z|[+-]\d\d:\d\d)?$", (v or "").strip())
    if not m or m.group(1).startswith("0001-"):             # docker's zero time: unknown, never "2025 years old"
        return None
    try:
        return datetime.datetime.fromisoformat(m.group(1) + ("+00:00" if m.group(2) in (None, "Z") else m.group(2))).timestamp()
    except ValueError:
        return None


def build_of(tags):
    """The rev of the first build-<rev> tag in a list of repo tags, or None."""
    for t in tags if isinstance(tags, list) else []:
        m = BUILD_TAG.match(str(t))
        if m:
            return m.group(1)
    return None


def image_meta(img):
    """{"created", "build"} of an image id (one docker call), or None when docker does not know it."""
    r = docker("image", "inspect", "-f", "{{.Created}}|{{json .RepoTags}}", img, timeout=20)
    if r.returncode != 0:
        return None
    created, _, tags = r.stdout.strip().partition("|")
    try:
        tags = json.loads(tags or "[]")
    except ValueError:
        tags = []
    return {"created": docker_time(created), "build": build_of(tags)}


def refresh_images(stacks, now=None):
    """Fill IMAGE_META, IMAGE_SINCE and LATEST (see above). Never raises: a docker hiccup only leaves the overview without a build age."""
    now = time.time() if now is None else now
    try:
        if now - LATEST["at"] >= LATEST_S:
            LATEST["at"] = now
            r = docker("image", "inspect", "-f", "{{.Id}}|{{.Created}}|{{json .RepoTags}}", LATEST_TAG, timeout=20)
            if r.returncode == 0:
                iid, created, tags = (r.stdout.strip().split("|", 2) + ["", ""])[:3]
                try:
                    tags = json.loads(tags or "[]")
                except ValueError:
                    tags = []
                LATEST.update(image=iid, created=docker_time(created), build=build_of(tags))
                IMAGE_META.setdefault(iid, {"created": docker_time(created), "build": build_of(tags)})
    except Exception as exc:
        log(f"build age: latest not read ({type(exc).__name__})")
    for s in stacks:
        img = ""
        try:
            img = s.load_state().get("image") or ""
            if not img:
                continue
            meta = IMAGE_META.get(img)
            if meta is None or (meta.get("retry_at") and now >= meta["retry_at"]):
                IMAGE_META[img] = image_meta(img) or {"created": None, "build": None, "retry_at": now + IMAGE_RETRY_S}
            known = IMAGE_SINCE.get(s.name)
            if not known or known[0] != img or (known[1] is None and now >= known[2]):
                since = None
                if booted_image_of(s.name) == img:      # recreate_hermes.sh wrote it when the brain booted on this image
                    since = os.path.getmtime(os.path.join(STATE_DIR, f"{s.name}.booted_image"))
                else:
                    r = docker("inspect", "-f", "{{.Image}}|{{.Created}}", s.brain, timeout=20)
                    cid, _, created = r.stdout.strip().partition("|")
                    since = docker_time(created) if r.returncode == 0 and cid == img else None
                IMAGE_SINCE[s.name] = (img, since, now + IMAGE_RETRY_S)
        except Exception as exc:
            log(f"[{getattr(s, 'name', '?')}] build age: not read ({type(exc).__name__})")
            if img:     # a docker that hangs or fails is not asked again every tick (each call may wait its 20 s timeout)
                if not (IMAGE_META.get(img) or {}).get("created") and not (IMAGE_META.get(img) or {}).get("build"):
                    IMAGE_META[img] = {"created": None, "build": None, "retry_at": now + IMAGE_RETRY_S}
                if (IMAGE_SINCE.get(s.name) or (None,))[0] != img:
                    IMAGE_SINCE[s.name] = (img, None, now + IMAGE_RETRY_S)


def degraded_levels(now=None):
    """The stacks part of ops/degraded_level.py's state as {name: {level, since, expected, reason, provider, if_nvidia_down, ...}}, with
    "stale" True past its expires; {} when the file is missing or unreadable. Only the fields the overview shows ("provider": who serves
    the expected model, degraded_level's provider_label, now and in the NVIDIA case)."""
    now = time.time() if now is None else now
    try:
        with open(DEGRADED_STATE) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(d, dict) or not isinstance(d.get("stacks"), dict):
        return {}
    stale = not isinstance(d.get("expires"), (int, float)) or now > d["expires"]
    out = {}
    for n, r in d["stacks"].items():
        if isinstance(r, dict):
            h = r.get("if_nvidia_down") if isinstance(r.get("if_nvidia_down"), dict) else {}
            out[str(n)[:40]] = {"level": r.get("level"), "since": r.get("since"), "expected": r.get("expected"), "reason": r.get("reason"),
                                "provider": r.get("provider_label"), "main": r.get("main"), "explore": r.get("explore") is True,
                                "pending": r.get("pending"), "stale": stale,
                                "if_nvidia_down": {"level": h.get("level"), "expected": h.get("expected"), "provider": h.get("provider_label")}}
    return out


def seen_after_stop(s, web_up, brain_up):
    """After a stop in tick(): the snapshot GET /__wake/all shows says what is up now, not what the tick saw before the stop, so a stopped
    stack never shows awake until the next tick. The busy list is kept only while the brain is still up. A module function, not a method,
    so the offline tests' stack shims (built from a few copied methods) run tick() unchanged."""
    old = getattr(s, "seen", None)
    busy = list(old[4]) if old is not None and brain_up else []
    s.seen = (time.time(), bool(web_up), bool(brain_up), False, busy)


def stack_overview(s, now=None):
    """One stack for GET /__wake/all, from what the last tick saw: names, states and numbers only. No docker call (the tick already made
    them), only this stack's own state file and the router's .last_human stamp; reads attributes with getattr so a test shim works."""
    now = time.time() if now is None else now
    seen = getattr(s, "seen", None)
    age = None if seen is None else max(0, int(now - seen[0]))
    fresh = age is not None and age <= max(90, 3 * TICK)   # an older snapshot is still shown, with its age, but no busy list
    if getattr(s, "queued", False):
        state = "queued"
    elif getattr(s, "booting", False):
        state = "starting"
    elif getattr(s, "updating", False):
        state = "updating"
    elif getattr(s, "stopping", False):
        state = "stopping"
    elif seen is None:
        state = "unknown"   # no full tick yet (the waker just started, or every tick so far was a boot)
    else:   # a brain the waker started after that tick (a wake that just ended) is up, though the tick did not see it yet
        state = "awake" if seen[2] or seen[1] or (getattr(s, "brain_started", 0) or 0) > seen[0] else "asleep"
    busy = list(seen[4]) if seen is not None and fresh else []
    try:
        img = (s.load_state().get("image") or "") if hasattr(s, "load_state") else ""
    except Exception:
        img = ""
    try:
        human = s.last_human() if hasattr(s, "last_human") else None
    except Exception:
        human = None
    due = getattr(s, "cron_due", None)
    try:
        canary = os.path.exists(s.canary_path()) if hasattr(s, "canary_path") else False
    except Exception:
        canary = False
    try:
        pending = os.path.exists(s.pending_path()) if hasattr(s, "pending_path") else False
    except Exception:
        pending = False
    return {
        "name": s.name,
        "state": state,
        "web": None if seen is None else bool(seen[1]),
        "brain": None if seen is None else bool(seen[2]),
        "seen_s": age,
        "idle_s": max(0, int(now - s.last_activity)) if state == "awake" and getattr(s, "last_activity", None) else None,
        "last_human_s": max(0, int(now - human)) if human else None,
        "turn": any(r in TURN_REASONS for r in busy),
        "web_in_use": bool(seen[3]) if seen is not None and fresh else False,
        "busy": busy,
        "always": is_always(s),
        "always_suspended": bool(getattr(s, "always_suspended", False)),
        "warm": bool(getattr(s, "warm_kept", False)),
        "image": img.split(":")[-1][:12] if isinstance(img, str) and img else None,
        "image_created": (IMAGE_META.get(img) or {}).get("created") if img else None,
        "build": (IMAGE_META.get(img) or {}).get("build") if img else None,
        "image_since": IMAGE_SINCE.get(s.name, (None, None))[1] if img and IMAGE_SINCE.get(s.name, (None,))[0] == img else None,
        "canary": canary,       # pinned to a test image on purpose: the overview does not call it behind
        "update_pending": pending,
        "next_cron_s": max(0, int(due - now)) if isinstance(due, (int, float)) and state != "awake" else None,
    }


def overview(stacks, now=None):
    """The whole answer of GET /__wake/all: the host's free memory and every stack, in stacks.json order."""
    now = time.time() if now is None else now
    rows = [stack_overview(s, now) for s in stacks]
    latest = {"image": LATEST["image"].split(":")[-1][:12], "created": LATEST.get("created"), "build": LATEST.get("build")} if LATEST.get("image") else None
    return {"ts": int(now), "mem_available_mb": mem_available_mb(), "max_awake": CFG.get("max_awake"),
            "awake": sum(1 for r in rows if r["state"] in ("awake", "starting", "updating", "stopping")), "stacks": rows,
            "latest": latest, "models": degraded_levels(now)}


def wake_service_url():
    """stacks.json "wake_service" (an http address, no path), or "" when unset or malformed."""
    u = CFG.get("wake_service")
    return u.rstrip("/") if isinstance(u, str) and re.fullmatch(r"http://[A-Za-z0-9.:\[\]-]{3,80}/?", u) else ""


def tell_wake_service(chat):
    """The wake service's own "despertando" notice in CHAT is no longer needed: this host took the message (see "Wake service handoff")."""
    base = wake_service_url()
    if not base or not re.fullmatch(r"-?[0-9]{1,20}", str(chat)):
        return False
    try:
        with urllib.request.urlopen(f"{base}/posta?chat={chat}", timeout=3) as r:
            return r.status == 200
    except Exception as exc:
        log(f"wake service: the handoff for a chat failed ({type(exc).__name__})")
        return False


def overview_conf(c):
    """(host, port, [networks]) from stacks.json "overview", or (None, why) when it stays off: missing, a wildcard address (it must be the
    host's LAN address, never every interface with the Docker bridges), or no allowed client."""
    if not isinstance(c, dict) or not c.get("listen"):
        return None, "not configured"
    host, _, port = str(c["listen"]).rpartition(":")
    host = host.strip("[]")
    try:
        port = int(port)
        if ipaddress.ip_address(host).is_unspecified or not 0 < port < 65536:
            raise ValueError
    except ValueError:
        return None, f"listen {c['listen']!r} must be this host's LAN address and a port (no wildcard)"
    try:
        nets = [ipaddress.ip_network(str(a), strict=False) for a in (c.get("allow") or [])]
    except ValueError as exc:
        return None, f"allow: {exc}"
    if not nets:
        return None, "allow is empty: nobody could read it"
    return (host, port, nets), None


def make_overview_handler(get_rows, nets):
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            try:
                ip = ipaddress.ip_address(self.client_address[0])
            except ValueError:
                ip = None
            if ip is None or not any(ip.version == n.version and ip in n for n in nets):
                return self._send(403, {"error": "forbidden"})
            if self.path.split("?")[0] != OVERVIEW_PATH:
                return self._send(404, {"error": "not found"})
            try:
                return self._send(200, get_rows())
            except Exception as exc:   # a broken stack must not hide the others' state behind a dropped connection
                log(f"overview: {type(exc).__name__}: {exc}")
                return self._send(500, {"error": "internal"})

        do_POST = do_PUT = do_PATCH = do_DELETE = lambda self: self._send(405, {"error": "read-only"})
    return Handler


def serve_overview(conf):
    """The overview listener (see "Overview"), retried like listen() while the LAN address is not up yet after a host boot."""
    host, port, nets = conf
    last = None
    while True:
        try:
            srv = Server((host, port), make_overview_handler(lambda: overview(list(STACKS.values())), nets))
            log(f"overview on {host}:{port}{OVERVIEW_PATH} for {', '.join(map(str, nets))}")
            srv.serve_forever()
            return
        except OSError as e:
            if e.errno != last:
                last = e.errno
                log(f"overview: cannot listen on {host}:{port} ({errno.errorcode.get(e.errno, e.errno)}): retrying")
            time.sleep(5)


def main():
    global CFG, BUS_ON
    CFG = json.load(open(CONFIG))
    if bus is not None and bus.enabled():
        bus.set_logger(log)
        BUS_ON = True
        log("event bus: publishing (shadow mode)")
    CFG.setdefault("reserve_mb", 1500)
    CFG.setdefault("critical_mb", 700)
    CFG.setdefault("max_awake", 4)
    CFG.setdefault("evict_min_idle_seconds", 120)   # a stack must have been idle this long to be stopped by the guard
    CFG["cron"] = {"min_interval_min": 60, "grid_minutes": 60, "slot_seconds": 240, "stack_offset_seconds": 600,
                   "hold_seconds": 180, "retry_seconds": 600, "ignore_names": ["jobwatch"], **CFG.get("cron", {})}
    for _k, _v in warmlib.DEFAULTS.items():   # the warm package's settings (see "Warm stacks"); each stack may override some
        CFG.setdefault(_k, _v)
    for _k, _v in updatelib.DEFAULTS.items():   # the update settings (see "Updates")
        CFG.setdefault(_k, _v)
    CFG["night"] = {"after": "23:00", "idle_minutes": 60, "jobs": ["jobnight"], **CFG.get("night", {})}
    try:   # jobpush.py --night refuses 12:00-21:00 (a daytime run would take tonight's night): an earlier "after" never starts
        _h = int(str(CFG["night"]["after"]).split(":")[0])
    except ValueError:
        _h = 23
    if 12 <= _h < 21:
        log(f"night.after {CFG['night']['after']} is inside the hours jobpush refuses (12:00-21:00): using 21:00")
        CFG["night"]["after"] = "21:00"
    CFG["task"] = {"max_age_seconds": 6 * 3600, "hold_seconds": 600, "retry_seconds": CFG["cron"]["retry_seconds"],
                   "max_tries": 5, "max_run_seconds": 3600, "poll_seconds": 30, **CFG.get("task", {})}
    global BOOT_SEM
    BOOT_SEM = threading.BoundedSemaphore(int(CFG.get("max_parallel_boots", 1)))
    for i, c in enumerate(CFG["stacks"]):
        STACKS[c["name"]] = Stack(c, i)
    for s in STACKS.values():
        if s.web:   # a brain-only stack has no page: nothing to listen for
            threading.Thread(target=serve, args=(s,), daemon=True).start()   # one thread per stack: each retries its own bind
        s.start_sentinel()
        log(f"[{s.name}] on {f'{s.bind}:{s.port}' if s.web else 'no page (brain only)'} web={s.web} brain={s.brain} telegram={'on' if s.tg_on else 'off'} "
            f"idle web={s.idle_web}s brain={s.idle_brain}s" + (" always=on" if is_always(s) else ""))
    log(f"budget: reserve={CFG['reserve_mb']}MB critical={CFG['critical_mb']}MB max_awake={CFG['max_awake']} "
        f"cron={CFG['cron']} avail={mem_available_mb()}MB")
    ov, why = overview_conf(CFG.get("overview"))
    if ov:
        threading.Thread(target=serve_overview, args=(ov,), daemon=True).start()
    elif CFG.get("overview") is not None:
        log(f"overview: off ({why})")
    threading.Thread(target=watchdog_loop, daemon=True).start()
    threading.Thread(target=suspend_watch_loop, daemon=True).start()
    if not os.environ.get("WAKE_TEST_MEMINFO"):   # the test waker of selftest.py must not `docker update` the real containers
        watch = unthrottle.Watch(log, lambda key, text: ops("alert", key, text), lambda key: ops("resolve", key),
                                 open_alerts=notify.active(unthrottle.KEY) if notify is not None else ())
        threading.Thread(target=unthrottle.loop, args=(watch,), daemon=True).start()
    sleeper_loop()


if __name__ == "__main__":
    main()
