---
title: What a person hears from the system, and what they are asked
scope: every message the host (waker), the router and the gateway send a person on their own, the verbosity level that gates them, and the approvals a person is (not) asked for
when_to_use: adding any message a person receives without asking for it; changing a stack's verbosity; a person says the bot "wakes and sleeps by itself" or bothers them; changing approvals
related: [AGENDA.md, ops/wake/waker.py (person_level, quiet, announce_sleep, WAKE_WHY), router.py (person_verbose), gateway.py (cmd_pref verbosity), patches/code_auto_approve.py, KNOWLEDGE_GAPS.md, hub/hubcore.py]
---
# What a person hears, and what they are asked

**Rule: a person's bot must not bother them.** The machinery (sleeping, waking, updating, booting) matters to whoever runs the
installation, not to them. A message a person did not ask for has to earn its place: unexplained sleeping and waking notes only confuse.

## 1. Verbosity, per person

`verbosity` in the stack's `/workdir/.prefs.json`. It is set with `gateway pref verbosity critico|normal|detallado` from the bot, or
by the operator in the file. The older `"verbose": true` reads as `detailed`. The gateway writes the file 0644 (preferences, not
secrets): the waker reads it on the host as another account, and the workdir is an NFS share where the container's root owns what it
makes. No file means `normal`; a file the waker cannot read or parse means `critical`, the quietest level, with one log line per stack.

| Level | Who | What they hear |
|---|---|---|
| `critical` | people who should not be bothered with the machinery | answers, the results they asked for, and real problems only |
| `normal` | the default | today's set (table below) |
| `detailed` | whoever wants the full diagnosis, typically the operator's own stack | everything, and every 💤 names what woke the stack and why it slept |

## 2. Every message, and the level that sends it

| Message | From | critical | normal | detailed |
|---|---|---|---|---|
| 😴 I took a nap, give me N seconds and I'm here (they wrote to a sleeping bot) | waker, Telegram wake (`NAP_TEXT`) | yes | yes | yes |
| 💤 Dreaming · N s (the stack went to sleep) | waker `announce_sleep` | no; a 💤 left from before is deleted | yes, plain, never with a reason; not after a background wake (below) | yes, every sleep, with "woke for … · slept for …" |
| 🧊 Frozen · N s (host suspend) | waker `host_freezing` | no | yes | yes |
| 🕐 Another Hermes is starting up | waker, queued wake | no | yes | yes |
| ✅ Ready to work | waker, after the boot | no | yes | yes |
| Inactivity note of a warm stack | waker `send_idle_notice` | no | yes | yes |
| 🕓 N h have passed … /new (one paragraph in front of the answer to the first message after 5 h; never instead of it) | router (`idle_text`) | no | yes | yes |
| ⏰ The cron asks to run every N min | waker `plan_cron` | no | yes | yes |
| Update coming / back after the update | waker update notes | no | no | yes |
| 🔧 One line in front of the next answer: an improvement was applied while they were away (and what the restart cut) | router (`with_update_note`), written by the model | only if it cut something | only if it cut something | yes |
| Release notice (what changed) | router | no | no | yes |
| 🕐 No free memory, waiting up to 5 min | waker, a wake held for memory (`WAKE_NOTICE`) | yes | yes | yes |
| ⚠️ No free memory / the boot takes too long | waker (`WAKE_NOTICE`) | yes | yes | yes |
| Answer to /sleep ("Request received", "I could not go to sleep") | waker | yes | yes | yes |
| Board task results (📋) and done notes | waker | yes | yes | yes |
| An always-on worker's notice (subs: rate limit, stalled backlog), at the person's next message | `ops/worker_notices.py` (hook 60-worker-notices) | no | yes | yes |
| 🕖 Scheduled · <label>: whatever a run of the person's agenda sends or leaves for them (a reminder, a summary), always with this header so it is never taken for the bot's own words in a chat | the agenda runner on the always-on space (AGENDA.md) | yes, what the entry is for (they asked for it); a failed run follows the worker-notice row | yes | yes |
| 🔒 Cloud consent question, ☁️ cloud line, ⚓ submarine note | router | yes (they are about the person's data) | yes | yes |
| 🔒 Cloud consent question with the tools reason (lan stack, a person's turn: the home model's answer was a work tool call or claimed work; "this needs tools (search, photos, files, commands) and the home model is only good for chat", in the person's language), and after a "no" the short note "🔒 No cloud: you said no to the cloud and this needs tools…" | router (`TOOLS_REASON`, `declined_note`) | yes (about the person's data) | yes | yes |
| ⚠️ No job is running: I have not made it yet. (appended to a reply that claims work under way or on its way that nothing backs: no work tool call in the turn, nothing in the job ledger; in the person's /settings language, else the claim's) | aibridge-jobs plugin, step 5 (`WORK_GUARD_TEXT["none"]`) | yes (the reply would mislead them) | yes | yes |
| ⚠️ There are queued jobs that have not started: I have not made it yet. (the same, when only queued jobs that never started exist) | aibridge-jobs plugin, step 5 (`WORK_GUARD_TEXT["pend"]`) | yes | yes | yes |
| ⏳ The code is still running (over 1 min so far). It can take up to 5 min; if it reaches that limit it is stopped and I will tell you. (in the stack's display.language; once per `execute_code` run still going after 75 s, not while an approval card of the session waits; Telegram as a status bubble, the web chat as a status line above the reply that goes away when the reply is complete: patch `web_status_visible`) | Hermes patch `code_running_notice` (agent status callback) | yes (it is about their own request, operator decision 2026-12-02) | yes | yes |
| 💡 Pack suggestion (KNOWLEDGE_GAPS.md) | router | yes, only when the person asked for that kind of thing | yes | yes |
| 🖥️ Your desktop is ready (sent once it answers, never while it is still starting), with where to enter | GPU gate → wake service (`place.py notices NAME LEVEL`, the place's own level, set like the stack's) | yes | yes | yes |
| ⏳ Your desktop closes in N min if nobody uses it | GPU gate → wake service | no | yes | yes |
| Closed (idle or by the person), Steam shader diagnostics | GPU gate → wake service | no | no | yes |

**The night job summary** (header 🕖 or 🌙) is never part of the reply on Telegram: the wake hook sends it as a message of its own
(`ops/job_summary.py`). The web chat cannot receive a second message, so the router puts it **below** the person's next answer, after
a rule (`turn_tail`), never in front: a greeting is answered first. An answer cut by its length, or a tool call, leaves it waiting.

**The 🔧 line is asked for once.** It is tied to one message by its place in the conversation, so the same words later get no second
line; the note asks the model not to repeat it in the later calls of a turn; and a further restart that cut nothing, within 6 h of a
line already given, says nothing. Each request for the line leaves one `update-note` line in the router log (restart time and count
only): two of them mean two restarts, one with two lines seen means the model repeated itself.

**A held-up wake.** Every line the waker says while a person's message waits (nap, turn in the queue, no memory, slow boot) is in that
person's language (`/settings language`, else the stack's `lang`) and goes out once per pending message and chat: a Telegram wake that fails is
retried with the same message (after 60 s, 120 s, then every 300 s) and the retries are silent, also across a waker restart (the record
is in the stack's state file). So the line says the message is kept, when the next try is, and that there is no estimate of when
memory frees. The ✅ still goes out when a retry succeeds.

**Sleeping, as the person sees it.** They hear about it once, when they write to a sleeping bot: "😴 I took a nap", with the time
to come back. That line goes to every level, because it answers their own message. A scheduled job, a board task, an auto-start, or a
boot the waker did not make (a deploy's or an image update's recreate, `ops/recreate_hermes.sh`) that wakes the stack while nobody talks
to it leaves the person's chat alone: the 💤 already there is kept, and no new one is posted when it sleeps again, also when that sleep is
an update's own stop. A person who uses the stack meanwhile (the waker's wake or the router's `.last_human`) makes it an ordinary sleep. Updates and daily refreshes are never named to anyone but the operator. At the detailed level every 💤 says what woke the
stack (their message too) and why it slept (inactivity, memory for another stack, a request, an update, the daily refresh). The last
background wake is kept in the waker's state (`last_background_wake`).

**Periodic work belongs in the background, not in a person's stack.** Polling and collecting (feeds, job boards, subtitles) run in the
hub (`hub/`), which wakes nobody: the stack reads the files when the person comes. Waking a whole stack for a periodic job is the
exception, for work that needs the person's own model. Per-person scheduled scripts (the subtitle round, the night job scan) run on an
always-on machine (`workers/WORKERS.md`): what they used to send becomes a file the stack picks up, never a message from the worker.
What the person asks to repeat is an entry in their agenda (`gateway agenda`, AGENDA.md), never a Hermes cron: the runner on the
always-on space runs it, records it in the work ledger as 🕖 Scheduled, and anything it sends carries "🕖 Scheduled · <label>".

**Keeping them company is a hard rule** (operator, 2026-11-27; SOUL "Keep them company"). Before a slow step, the agent says in one
plain line what it is doing, what for and about how long. The people may know nothing about code, but they know life. Quiet about the
machinery, talkative about their task.

## 3. Approvals: what a person is asked

- **Scripts (execute_code): never asked.** The people do not read Python. A whole-script prompt asked them to judge code they cannot
  read, and on a web-only stack it was refused every time, since the web cannot show the prompt. Accepted by default since 2026-11-27
  (`patches/code_auto_approve.py`, `AIBRIDGE_CODE_APPROVAL=auto`). A flagged terminal command run from inside the script still meets
  its own guard. `AIBRIDGE_CODE_APPROVAL=ask` in a stack's compose environment brings the prompt back for that stack.
- **Flagged terminal commands** keep Hermes's approval rules (`approvals.mode: manual`). On a web or API turn they are refused
  (`unattended_mode: deny`), except a command whose only findings are "script execution" (`python3 -c`, `node -e`, an interpreter
  heredoc): it runs like execute_code since 2026-11-28 (`patches/unattended_scripts_run.py`, `AIBRIDGE_UNATTENDED_SCRIPTS=auto`).
  Anything else in the same command (delete in root path, pipe to shell, ...) is still refused.
- **The cloud** is asked once, with what would travel (router, 🔒), unless the stack is `cloud_direct`.
- **Sharing for reviews** is the person's own choice (`/feedback data none|usage|all`; with no choice it is `usage`: counts and times, never message text). It is never asked again unprompted.

## 4. Open

- Which other messages should be quieter at `normal` is not settled.
- Not built: a per-person view for the operator of the last wakes and their reasons, next to the overview (`GET /__wake/all`).
