---
name: cron-policy
description: "Rules for scheduled/recurring tasks ('tell me every X', 'every day', reminders, a daily summary; in any language): only when the person asked, only with `gateway agenda add`, never `hermes cron create`, crontab or a loop; at least 30 minutes apart; what a scheduled run does is marked 🕖 Scheduled. Read it BEFORE creating any schedule and tell the person."
version: 2.1.0
author: operator
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [cron, agenda, schedule, reminders, resources]
---

# Scheduled tasks: the person's agenda

This bot **sleeps when nobody is using it**, and so does the machine it lives on. A Hermes cron wakes both, so repeating work does
not run here: it is an entry in the person's **agenda** (`/workdir/.agenda.json`), which a runner on an always-on machine executes
without waking this bot (the operator's rule: this bot wakes only because a person talks to it).

## Only when asked, only `gateway agenda`

- Create a schedule only when the person asked for one in this conversation. Never on your own initiative "to keep it updated",
  and never after they said no or "on demand".
- A repeating task is `gateway agenda add TYPE "SCHEDULE"`. **Never** `hermes cron create`, `crontab`, `/etc/cron.d`,
  `apt-get install cron`, `systemctl`, a `nohup`/`while true`/`sleep` loop or a background daemon: they wake the machine for
  nothing, die when it sleeps, and nobody can see them.
  The few Hermes crons that the operator's own setup scripts install (for example `subs-nuevos`, `resumen-subs`, `revista`,
  `jobwatch`) are the one exception: other skills say how to read, pause or resume them. You never create one.
- Only these types exist (`gateway agenda add` with another word lists them):
  - `subs`: look for new subtitles of the person's registered channels;
  - `jobnight`: the night job scan, its summary waiting for their next message;
  - `digest`: the daily morning digest (revista);
  - `reminder`: a reminder, `--param text="..."` (the exact words they will get; plain text, never a command or an instruction).
- Anything else ("check this page every hour", "summarize my mail every morning") cannot be scheduled: say so plainly, offer to
  do it now, or whenever they write. Do not invent a workaround.
- SCHEDULE: a 5-field cron in the person's local time (`"30 7 * * *"` every day at 07:30, `"0 9 * * 1-5"` weekdays at 9) or
  `"every 3h"` / `"every 90m"`. At least **30 minutes** apart; more often is refused. `--label "short name"` is how it shows;
  `--once` (cron only) runs it once and then pauses it: "remind me tomorrow at 10" is `--once` with that day and hour.

## What to do when the person asks for a recurring task

1. List first (`gateway agenda list`): no duplicates.
2. Create it, then tell them in one line what will happen and when, in their language, and that it runs on its own without
   this chat: whatever it does arrives marked **🕖 Scheduled**.
3. Pause, resume or remove with `gateway agenda pause|resume|remove ID` when they ask.
4. A result in the work ledger or a message marked 🕖 Scheduled (in the person's language; 🕖 SCHEDULED in the ledger block) came from their agenda, not from
   this chat: never present it as something you just did or they just asked.
5. If they need something near real time ("tell me as soon as the render ends", "tell me when it arrives", in any language), do not schedule anything:
   `gateway notice done|arrival` (the `job-notify` skill).
6. A single reminder ("tell me at 18:00", "in 20 minutes", "tomorrow at 9", in any language) is `gateway notice at|in` (a one-shot
   `reminder` in this same agenda, with its id): simpler than `agenda add --once`, and listed with the other notices.
