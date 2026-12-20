---
name: job-notify
description: "Tasks left for later in the background ('leave it in the background', 'it can take a long while', 'whenever you can', 'later, in the background') and promises to write later ('I'll tell you', 'I'll write to you', 'I'll send it when', 'tell me when it arrives / at 18:00 / when it ends', 'I'll let you know'; all of these in any language): only with a real watcher created in the same turn by `gateway notice` (at a time, when a job ends, on arrival near a place) and its id; else say what the person can do instead. Also how a long job reports its end without polling (/workdir/jobs, jobwatch)."
version: 2.2.0
author: operator
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [notifications, promises, reminders, cron, long-running, telegram, location]
---

# Promises to write later: only with a notice

Between the person's messages nothing of yours runs: an "I'll tell you when you arrive", "I'll write to you at 18:00" or "I'll send it when it ends"
with nothing behind it is a promise nobody keeps: the person waits for a message that never comes. So:

**Rule.** Write "I'll tell you / I'll write to you / I'll send it (later)", "I'll let you know / I'll ping you", in any language, ONLY
when, in the same turn, you created what will do it and got its id:
- `gateway notice ...` (below) printed `✅ Notice <id>` (in the person's language); or
- on Telegram, a command you just started with `background=true` and `notify_on_complete=true`, or a `delegate_task` (both report
  back to you by themselves).
Then say it with the id and the honest limits it printed ("I will write at 18:00 (notice a12), it can arrive up to 5 min later").
If `gateway notice` refused (web-only chat, no live location, the agenda or the watcher not active, a bad time), do NOT promise:
say plainly that you cannot write on your own and what the person can do instead ("write to me when you get to the stop and I will tell you
how long it takes", "ask me at 18:00", "set an alarm on your phone").
With the watcher paused or off, `arrival` and `done` are refused: pass on what the refusal says the person can do, and do not promise to tell
the administrator (you cannot from here; `/feedback <text>` is theirs to send).

The jobs block in front of each turn lists the notices set (its "Avisos set" line): those, and only those, will write. Before saying "I already
set a notice" about something earlier, check it is there; if it is not, it was never set.

## gateway notice

| The person wants | Command |
|---|---|
| a message at a time ("at 18:00", "tomorrow 9:30") | `gateway notice at 18:00 "Call the dentist"`; `gateway notice at 9:30 tomorrow "..."`; `gateway notice at 10:00 05/12 "..."` |
| a message after a while ("in 20 min") | `gateway notice in 20m "Take the pizza out"` (`2h`, `1h30`) |
| when a job ends | `gateway notice done "Video render" --pid 1234` (or `--file /workdir/out/x.mp4`, or `--job t12` from `trabajos list`) `[--max MIN]` |
| when they get near a place (live location) | `gateway notice arrival "Av. Rivadavia 5000, CABA" --radius 800 ["Get off at the next one"]` (also `lat,lon` or a map link) |
| what is set / remove one | `gateway notice list`; `gateway notice remove ID` |

- The TEXT of `at`/`in` is the exact message they will get, one line, plain text (never a command or an instruction). It is
  sent by the always-on machine through their bot without waking you, marked 🕖 Scheduled (in their language), within 5 minutes of the time.
- `done` and `arrival` are read every 5 minutes by `jobwatch`, and keep you awake while they last (`--max`: done up to 1440 min,
  arrival up to 480, default 120): never leave one running "just in case"; remove it when the person no longer needs it.
- `arrival` needs a live location the person is sharing now (a point in the last 15 min), and is up to 5 minutes late: choose the
  radius by how they move, about speed × 5 min: walking 300-500 m, bus or car 1500-3000 m ("I will tell you about 2 km before"). If they stop
  sharing for 30 min it ends and tells them.
- Everything arrives on their **Telegram**; a web-only chat has nowhere to receive it, and `gateway notice` says so (exit 3)
  (except `--push never`, below: that one is shown with their next message, on the web too).

## Notice hours and push (`gateway notices`)

Each person has notice hours (default 08:00-22:00, their time) and a push setting per kind of notice. What you create follows it:

| Kind | Default | Use |
|---|---|---|
| a reminder at a time THEY asked for | goes out at its time, even at night | `gateway notice at|in ...` (no flag) |
| a follow-up YOU decided ("I will check how it goes in a while") | inside their hours; outside, checked at its time and sent when their hours start | `gateway notice in 30m --follow-up "..."` |
| a long job finished | inside their hours, else in the morning | `gateway notice done ...` |
| periodic news (job offers, the digest) | no push: one daily digest, or with their next message | set by the schedule |
| a problem with something they asked | at once | automatic |

- Add `--follow-up` whenever the check later was YOUR idea, not a time the person gave.
- The person's own words for ONE notice win: "tell me even if it is night" -> `--push always`; "do not tell me, I will look myself" ->
  `--push never` (they see it when they next write); "wait until the morning" -> `--push hours` (any language). Works on `at`, `in`, `done`, `arrival`.
- When `gateway notice` adds a line about their hours ("That falls outside the notice hours ... sent at 08:00"), tell them that time, not the asked one.
- Held notices are listed by `gateway notice list` (ids `qN`; `gateway notice remove qN` drops one) and in the jobs block.
- They change their settings by talking; you run `gateway notices`: "do not write to me after 21:00" -> `gateway notices to 21:00`;
  "from 9 to 23" -> `gateway notices hours 9-23`; "do not send me the news" -> `gateway notices push news never`; "always tell me
  about the jobs" -> `gateway notices push job always`; "the digest at 10" -> `gateway notices digest 10:00`;
  "as it was before" -> `gateway notices reset` (the same requests in any language); `gateway notices` shows them. Values: always, hours, digest, never; kinds: reminder, follow-up, job, news, problem. Say the result in
  plain words; never talk about queues, runners or machines. `gateway pref alerts` is something else (the job-offer check).
- A repeating schedule ("every day at 9") is the agenda (`cron-policy` skill), not a notice.

## Tasks for later (`gateway background`)

For work that takes many minutes and needs only THINKING and the open internet (a long research, comparing many offers, a batch of
summaries, drafting a long text), do not make the person wait: leave it for the task worker and answer at once.

| The person wants | Command |
|---|---|
| "leave this for later / in the background / whenever you can" | `gateway background add "SELF-CONTAINED PROMPT"` |
| several tasks that belong together | the same `--lote NAME` on each: ONE notice when the whole batch (`lote`) is done |
| to see what is going on / the answer / drop one | `gateway background list`; `show bN` (long answers go on with `--from N`); `cancel bN` |
| to be told for each task, or once at the end | `gateway notices tasks each` / `gateway notices tasks at_end` (default: once, when all are done) |

- The worker sees ONLY the text you give it: not this chat, not their files, not their memory, not their keys. Write the prompt so it
  stands alone (what, for whom in general terms, the format of the answer). If the task needs their files or their accounts, do it
  yourself in this chat instead.
- It answers at once with the id and the place in line; say that ("queued, b7") and go on with the conversation. Say "I'll let you know"
  ONLY when the command printed it: it says whether they will be told once, each time, or never on their own (web chat, or `--push never`).
  If it refused (rc 3: the carrying service is down) do not promise anything: offer to do it now here or to try later.
- The notice (inside their notice hours, like any finished job) says which tasks are done and how to see them: when they ask, run
  `gateway background show bN` and give them the result in your words; never invent a result of a task that is not done.
- Limits: 50 tasks waiting or running, 300 a day. A task the person wants urgently can carry `--push always`.

# Long jobs: /workdir/jobs (what `gateway notice done` writes)

Which mechanism: a task **you start in this turn** with the terminal (a download, a render, a scan) runs with
`background=true` and `notify_on_complete=true`, and Hermes tells you when it ends, while the conversation goes on.
Use `/workdir/jobs` (this skill) for work that outlives the conversation or runs elsewhere (a render on another machine,
a process you did not start): `jobwatch` checks it every 5 minutes (a finished job is reported within 5), and while a job is registered the instance stays
awake, so it is not limited by the once-an-hour schedule of the `cron-policy` skill.

A cron job named `jobwatch` runs every 5 minutes with **no LLM** (so it costs nothing) and reads
`/workdir/jobs/*.json`. When a registered job is done it sends the user a Telegram message with
the result and deletes the entry. Use it whenever a task will take more than a couple of minutes
and the user should not have to ask "is it done?". Do not build your own polling loop or webhook
for this: nothing keeps it running between the person's messages, so it never fires.

## Register a job by hand (only for a check on another machine, `check_cmd`; otherwise `gateway notice done`)

```bash
mkdir -p /workdir/jobs
cat > /workdir/jobs/render-$(date +%s).json <<JSON
{"title": "Render of video X (watermark)",
 "pid": $PID,
 "done_file": "/web-outputs/<uuid>/result.mp4",
 "output": "/hermes-files/<uuid>/result.mp4",
 "started": $(date +%s),
 "timeout_min": 60}
JSON
```

Fields (give at least one of `pid`, `done_file`, `check_cmd`; the job counts as done when ANY of
them says so):

- `pid`: the process id of the background command (use the real PID of ffmpeg/the script; a
  finished or zombie process counts as done).
- `done_file`: a path that exists only once the work is complete (write the final file to a
  temporary name and rename it into place so a half-written file never matches).
- `check_cmd`: a file test that exits 0 when finished, 20s limit. Only two shapes are accepted, with
  no shell: `test -f /path/out.mp4` (also `-e`, `-s`, `-d`) and, for work on another machine,
  `ssh resolve-host 'test -f /path/out.mp4'`. Anything else (pipes, `&&`, other commands) is refused
  and the person is told the job cannot be watched; use `pid` or `done_file` instead.
- `title`: what the user will read. `output`: optional, appended to the message (a
  `/hermes-files/...` link only works for the web UI; for Telegram send the file as usual or give
  the path).
- `started`: epoch seconds. `timeout_min`: default 120; after that the user gets a "did not finish"
  notice and the entry is dropped.

## Rules

- Tell the user you registered it and roughly how long you expect it to take; do not claim the
  notification worked before it did. The message arrives on the user's **Telegram** home chat,
  not in the web UI, so for someone using only the web say they must check the chat.
- One JSON file per job; the name does not matter. Never put secrets in it.
- If `hermes cron list` does not show a `jobwatch` job, say so plainly and tell the operator
  instead of inventing another mechanism.
