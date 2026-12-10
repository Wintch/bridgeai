---
name: job-notify
description: "Tasks left for later in the background ('dejalo en segundo plano', 'para un rato largo', 'cuando puedas', 'в фоне', 'later, in the background') and promises to write later ('te aviso', 'te escribo', 'te mando cuando', 'avisame cuando llegue / a las 18 / cuando termine', 'напишу', 'сообщу', 'дам знать', 'I'll let you know'): only with a real watcher created in the same turn by `gateway notice` (at a time, when a job ends, on arrival near a place) and its id; else say what the person can do instead. Also how a long job reports its end without polling (/workdir/jobs, jobwatch)."
version: 2.2.0
author: operator
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [notifications, promises, reminders, cron, long-running, telegram, location]
---

# Promises to write later: only with an aviso

Between the person's messages nothing of yours runs: a "te aviso cuando llegues", "te escribo a las 18" or "te mando cuando termine"
with nothing behind it is a promise nobody keeps (people have waited for them, and complained). So:

**Rule.** Write "te aviso / te escribo / te mando (later)", "напишу / сообщу / дам знать", "I'll let you know / I'll ping you" ONLY
when, in the same turn, you created what will do it and got its id:
- `gateway notice ...` (below) printed `✅ Aviso <id>`; or
- on Telegram, a command you just started with `background=true` and `notify_on_complete=true`, or a `delegate_task` (both report
  back to you by themselves).
Then say it with the id and the honest limits it printed ("te escribo a las 18:00 (aviso a12), puede llegar hasta 5 min después").
If `gateway notice` refused (web-only chat, no live location, the agenda or the watcher not active, a bad time), do NOT promise:
say plainly that you cannot write on your own and what the person can do instead ("escribime cuando llegues a la parada y te digo
cuánto falta", "preguntame a las 18", "poné una alarma en el teléfono").

The jobs block in front of each turn lists the avisos set ("Avisos set"): those, and only those, will write. Before saying "ya te
aviso" about something earlier, check it is there; if it is not, it was never set.

## gateway notice

| The person wants | Command |
|---|---|
| a message at a time ("a las 18", "mañana 9:30") | `gateway notice at 18:00 "Llamar al dentista"`; `gateway notice at 9:30 tomorrow "..."`; `gateway notice at 10:00 05/12 "..."` |
| a message after a while ("en 20 min") | `gateway notice in 20m "Sacar la pizza"` (`2h`, `1h30`) |
| when a job ends | `gateway notice done "Render del video" --pid 1234` (or `--file /workdir/out/x.mp4`, or `--job t12` from `trabajos list`) `[--max MIN]` |
| when they get near a place (live location) | `gateway notice arrival "Av. Rivadavia 5000, CABA" --radius 800 ["Bajate en la próxima"]` (also `lat,lon` or a map link) |
| what is set / remove one | `gateway notice list`; `gateway notice remove ID` |

- The TEXT of `hora`/`en` is the exact message they will get, one line, plain text (never a command or an instruction). It is
  sent by the always-on machine through their bot without waking you, marked 🕖 Programado, within 5 minutes of the time.
- `fin` and `llegada` are read every 5 minutes by `jobwatch`, and keep you awake while they last (`--max`: fin up to 1440 min,
  llegada up to 480, default 120): never leave one running "just in case"; remove it when the person no longer needs it.
- `llegada` needs a live location the person is sharing now (a point in the last 15 min), and is up to 5 minutes late: choose the
  radius by how they move, about speed × 5 min: walking 300-500 m, bus or car 1500-3000 m ("te aviso unos 2 km antes"). If they stop
  sharing for 30 min it ends and tells them.
- Everything arrives on their **Telegram**; a web-only chat has nowhere to receive it, and `gateway notice` says so (exit 3)
  (except `--push never`, below: that one is shown with their next message, on the web too).

## Notice hours and push (`gateway notices`)

Each person has notice hours (default 08:00-22:00, their time) and a push setting per kind of notice. What you create follows it:

| Kind | Default | Use |
|---|---|---|
| a reminder at a time THEY asked for | goes out at its time, even at night | `gateway notice at|in ...` (no flag) |
| a follow-up YOU decided ("me fijo en un rato cómo va") | inside their hours; outside, checked at its time and sent when their hours start | `gateway notice in 30m --follow-up "..."` |
| a long job finished | inside their hours, else in the morning | `gateway notice done ...` |
| periodic news (job offers, revista) | no push: one daily digest, or with their next message | set by the schedule |
| a problem with something they asked | at once | automatic |

- Add `--follow-up` whenever the check later was YOUR idea, not a time the person gave.
- The person's own words for ONE notice win: "avisame aunque sea de noche" -> `--push always`; "no me avises, lo miro yo" ->
  `--push never` (they see it when they next write); "esperá a la mañana" -> `--push hours`. Works on `at`, `in`, `done`, `arrival`.
- When `gateway notice` adds a line about their hours ("Cae fuera de su horario ... a las 08:00"), tell them that time, not the asked one.
- Held notices are listed by `gateway notice list` (ids `qN`; `gateway notice remove qN` drops one) and in the jobs block.
- They change their settings by talking; you run `gateway notices`: "no me escribas después de las 21" -> `gateway notices to 21:00`;
  "de 9 a 23" -> `gateway notices hours 9-23`; "las novedades no me las mandes" -> `gateway notices push news never`; "los
  trabajos avisame siempre" -> `gateway notices push job always`; "el resumen a las 10" -> `gateway notices digest 10:00`;
  "como estaba" -> `gateway notices reset`; `gateway notices` shows them. Values: always, hours, digest, never; kinds: reminder, follow-up, job, news, problem. Say the result in
  plain words; never talk about queues, runners or machines. `gateway pref alerts` is something else (the job-offer check).
- A repeating schedule ("todos los días a las 9") is the agenda (`cron-policy` skill), not an aviso.

## Tasks for later (`gateway background`)

For work that takes many minutes and needs only THINKING and the open internet (a long research, comparing many offers, a batch of
summaries, drafting a long text), do not make the person wait: leave it for the task worker and answer at once.

| The person wants | Command |
|---|---|
| "dejá esto para después / en segundo plano / cuando puedas" | `gateway background add "SELF-CONTAINED PROMPT"` |
| several tasks that belong together | the same `--lote NAME` on each: ONE notice when the whole lote is done |
| to see what is going on / the answer / drop one | `gateway background list`; `show bN` (long answers go on with `--from N`); `cancel bN` |
| to be told for each task, or once at the end | `gateway notices tasks each` / `gateway notices tasks at_end` (default: once, when all are done) |

- The worker sees ONLY the text you give it: not this chat, not their files, not their memory, not their keys. Write the prompt so it
  stands alone (what, for whom in general terms, the format of the answer). If the task needs their files or their accounts, do it
  yourself in this chat instead.
- It answers at once with the id and the place in line; say that ("quedó en cola, b7") and go on with the conversation. Say "te aviso"
  ONLY when the command printed it: it says whether they will be told once, each time, or never on their own (web chat, or `--push never`).
  If it refused (rc 3: the carrying service is down) do not promise anything: offer to do it now here or to try later.
- The notice (inside their notice hours, like any finished job) says which tasks are done and how to see them: when they ask, run
  `gateway background show bN` and give them the result in your words; never invent a result of a task that is not `listo`.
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
for this: that was tried and never fired.

## Register a job by hand (only for a check on another machine, `check_cmd`; otherwise `gateway notice done`)

```bash
mkdir -p /workdir/jobs
cat > /workdir/jobs/render-$(date +%s).json <<JSON
{"title": "Render del video X (marca de agua)",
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
