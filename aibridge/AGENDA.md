---
title: The person's agenda - scheduled work without waking the bot
scope: gateway agenda (what the bot writes), /workdir/.agenda.json (format, lock), the runner contract the always-on space implements (when to run, last_run/last_state, trabajos record, the 🕖 Programado header), the type list and its 1:1 map to worker types
when_to_use: a person asks for something repeated or a reminder; writing or changing the agenda runner on the always-on space; adding an agenda type; a 🕖 Programado line looks wrong
related: [gateway.py (cmd_agenda, AGENDA_TYPES, agenda_schedule, agenda_mutate), gateway_agenda_selftest.py, trabajos.py (registrar, record_scheduled), workers/worker.py (agenda-tick), workers/agenda_file.py, worker_agenda_selftest.py, workers/WORKERS.md, NOTICES.md, SKILL_cron_policy.md, SOUL_bridgeai.md]
---
# The person's agenda

**Rule (operator, 2026-11-27): the Docker host wakes only for a human.** A Hermes cron wakes it (and a stack), so a person's
repeating work is not a cron: it is an entry in their agenda, `/workdir/.agenda.json`, in their always-on space. That folder lives on
the always-on VM and the Docker host mounts it over NFS, so the bot writes the entry while the person talks to it, and a runner on the
VM executes it while the Docker host sleeps. **Everything a scheduled run does is marked as done by a schedule**, never as something
the person or the bot did in a chat.

The bot writes entries with `gateway agenda add|list|pause|resume|remove` (SKILL_cron_policy.md); the runner reads them and writes
back only `last_run`, `last_state` (and `paused` after a `once` run). Status: both sides are built: the bot side (gateway.py,
trabajos.py) and the runner (`worker.py agenda-tick`, workers/agenda_file.py; how it runs and how to enable it: workers/WORKERS.md
section 11).

## 1. Types (one list, gateway.py `AGENDA_TYPES`)

| Agenda type | Params | Worker type it runs (workers/WORKERS.md) | Ledger `--kind` |
|---|---|---|---|
| `subs` | none | `subs` | `subs` |
| `jobnight` | none | `jobnight` | `other` |
| `digest` (stored as `revista`) | none | `revista` | `other` |
| `reminder` (stored as `recordatorio`) | `text` (required, one line, at most 300 chars) | `recordatorio` (agenda only: sends `text`, nothing else) | `other` |

`gateway agenda` shows and takes the English names; the file, the runner and the worker keep the stored ones (`AGENDA_TYPE_EN` in
gateway.py maps them both ways, and the older names are still accepted).

A type maps 1:1 to a worker type: the method (what to copy, how to run, what goes back) stays in the worker; the entry names only the
type and its parameters. **An entry never holds code or a prompt**: params are data, `text` is sent verbatim to the person and never
reaches a shell or a model. A new type is a row in `AGENDA_TYPES` (its params), a worker type, and a row here.

## 2. The file

`/workdir/.agenda.json`, mode 0600, UTF-8 JSON:

```json
{"v": 1, "next": 4, "entries": [
  {"id": "a3", "type": "recordatorio", "schedule": "0 9 * * 1-5", "params": {"text": "tomar agua"}, "label": "agua",
   "created": 1795700000, "paused": false, "once": false, "tz": "America/Argentina/Buenos_Aires",
   "last_run": 1795766400, "last_state": "listo"}]}
```

| Field | Written by | Meaning |
|---|---|---|
| `id` | bot | `a<N>`, from `next`; never reused |
| `type` | bot | one of section 1 |
| `schedule` | bot | normalized: a 5-field cron (`minute hour day month weekday`; numbers, `*`, `a-b`, lists, `/step`, `jan..dec`, `sun..sat`, weekday 7 = 0) or `every <N>m` / `every <N>h`. Validated: at least 30 min between runs over a whole day and across midnight; `every` at most 168 h |
| `params` | bot | the type's params only (section 1) |
| `label` | bot | how the person calls it (at most 60 chars); the default is the type's name in their language |
| `created` | bot | epoch seconds |
| `paused` | bot; runner after a `once` run | a paused entry is not run |
| `once` | bot | run once, then the runner sets `paused: true` (cron schedules only) |
| `tz` | bot | the cron's time zone: the stack's `HERMES_TZ`, else America/Argentina/Buenos_Aires |
| `via`, `due` | bot (`gateway notice at|in` only) | `"aviso"` and the epoch second the one-shot reminder is due: how `gateway notice list` and the jobs block show it; the runner ignores both |
| `last_run` | runner | epoch seconds of the last run's start (`null` = never) |
| `tipo_aviso` | bot (`gateway notice at|in`) | `recordatorio` (a time the person asked for) or `seguimiento` (a follow-up the bot decided, `--follow-up`): the notice type for the person's notice hours (avisos.py); missing = `recordatorio` |
| `push` | bot (`--push`) | the person's wish for this one notice (`--push always|hours|never`, stored as `siempre`, `horario`, `nunca`): even at night, wait for their hours, only with their next message; wins over the type's setting |
| `last_state` | runner | `corriendo`, `listo`, `fallo` or `omitido` (skipped: another run of that type held its lock); for a reminder held by the notice hours: `esperando_horario`, `resumen` or `proximo_mensaje` (it waits in `/workdir/.avisos-cola.json`; `listo` once sent) |
| `retry` | runner | a `recordatorio` whose send failed and will be tried again: `{n, at, due, done}` (try number, when, the first due time, hashes of the chats that already got it); gone after the last try |

## 3. The lock

Every change is a read-modify-write under `fcntl.lockf(LOCK_EX)` on `/workdir/.agenda.lock`, opened for writing (`O_RDWR|O_CREAT`,
0600), then the new content goes to a temp file in the same folder (fsync, chmod 0600) and `os.replace` puts it in place. The runner
writes locally on the VM and the bot over NFS: a BSD `flock` on one side does not exclude the NFS client on the other, a POSIX lock
does (WORKERS.md "Locks across NFS"). Two POSIX rules matter: the lock never blocks its own process (a runner with threads takes a
threading lock first), and ANY close of the file in that process drops it (open the lock file once per change, close it at the end).
Hold the lock only for the read-modify-write, never across a run. A reader that only reads needs no lock (the replace is atomic).
An unreadable file is moved to `.agenda.json.bad` by the next writer (gateway) and never written over.

## 4. The runner contract (built: `worker.py agenda-tick`, every minute)

1. **When.** For each entry not paused: a cron is due at its next match in `tz` after `last_run` (else after `created`); `every N` is
   due N after `last_run` (else at once). Missed while the VM was down: run once, never catch up run by run.
2. **Start.** Under the lock: re-read the entry (it may be gone or paused now: skip), set `last_run` = now, `last_state` = `corriendo`;
   another try of a reminder also moves `retry.at` 15 min ahead (a lease: no second tick sends it again; a run that dies is retried).
3. **Run** the worker type with the entry's params (WORKERS.md: one-shot container of the stacks' image, no keys, caps, timeout).
4. **End.** Under the lock: set `last_state` = `listo` or `fallo` (and `paused: true` for `once`). A `recordatorio` whose send
   failed is tried again after 1, 5 and 15 min (`retry`; a chat that already got it is not sent it twice) and only then given up:
   paused when `once`, one ledger line, an alert to the operator's ops bot (never to the person). If the entry was removed meanwhile,
   change nothing in the file; the run is still recorded in the ledger.
5. **Record it in the work ledger**, inside the person's space, with trabajos.py from the image as a one-shot (the workdir mounted, so
   the ledger is `/workdir/.trabajos/ledger.json`, the same file the stack reads over NFS; trabajos.py also locks with lockf):

   ```
   docker run --rm --network none -v <space>/workdir:/workdir <image> python3 /usr/local/bin/trabajos record \
     --origin scheduled --agenda a3 --label "agua" --state done|failed --start <start> --end <end> \
     [--kind subs|other] [--files /workdir/... ...] [--reason "timeout"]
   ```

   Times are epoch seconds or ISO 8601; paths as the stack sees them (`/workdir/...`); `--reason` is a fixed short reason (timeout,
   exit code), never the job's output. It prints the entry id. The same `--agenda` and `--start` again updates that entry (a retry
   never makes two). The older spelling (`registrar --origen programado --etiqueta --estado listo|fallo --inicio --fin --tipo
   --archivos --motivo`) is still accepted, and the runner still sends it until every stack's image knows the English flags. The
   entry gets `origin: "programado"` and `agenda_id` (stored values: `scheduled` is `programado`, `done|failed` are `listo|fallo`); `trabajos lista` shows it as "🕖 Programado: <label>"
   (ru "🕖 По расписанию:", en "🕖 Scheduled:"), and the block the model reads says it was a scheduled run, not asked in that chat.
6. **Anything it sends or leaves for the person** starts with the header `🕖 Programado · <label>` (ru `🕖 По расписанию · <label>`,
   en `🕖 Scheduled · <label>`; the language is `lang` of `/workdir/.prefs.json`, es by default), so it is never taken for the bot's
   own words in a chat (NOTICES.md). A failure the person did not ask to hear about follows the worker-notice rule (not at verbosity
   `critical`).

How the runner meets it (WORKERS.md section 11): a long type (`subs`, `jobnight`, `revista`) runs detached, through the worker type,
so a reminder due meanwhile is on time; a run that did nothing is `omitido` with a short reason in the event (`not_configured`,
`job_active` = the stack's own cron still on, `busy`, `bad_entry`, the revista's own skips) and is not recorded in the ledger (it takes
`listo` and `fallo`); the type's fixed systemd timer skips a person whose agenda holds an active entry of that type (`skipped
reason=agenda`), so the two never both run.

## 5. Built, and what is still open

Built (2026-11-27):
- **A reminder on time**: the runner sends through the stack's own bot (Bot API `sendMessage` at the person's `bot_api` in
  workers.json, the token from the stack's `bot_token_file` when set, else read from `persist/.env` without the provider keys),
  header first, no model call; missing config is `fallo no_bot`. Only `getMe` and `sendMessage` may be called with a person's token
  (WORKERS.md section 12).
- **Reminders that cannot get lost quietly** (2026-12-01): retries before giving up (section 4); sent late (the machine was off) it
  says both times, `🕖 Programado · <label> · programado 09:00 · enviado 11:20` (ru `по плану … · отправлено …`, en `scheduled … ·
  sent …`), never why; more than 24 h late (`MAX_LATE_S` in worker.py) it is not sent: `omitido too_late`, a FAILED line in the
  person's ledger that the bot reads on its next turn (the jobs block shows the last 6 h; after that `trabajos lista --todo`), the
  operator told. Every 30 min the runner checks it can deliver through each
  stack's bot (the same check as a send, plus `getMe` through `bot_api`) and writes `/workdir/.agenda-send` (`{"ts", "send": ok |
  no_bot | no_route}`); `gateway notice at|in` and `gateway agenda add reminder|digest` refuse at once on `no_bot` or
  `no_route` (an unknown or older-than-3-h state is not a refusal; `no_route` needs two failed `getMe` in a row, 5 min apart).
- **Moving subs, jobnight, revista**: create the agenda entry; the fixed timer goes quiet for that person by itself (WORKERS.md section
  11). SKILL_revista.md, SKILL_job_search.md and SKILL_downloads.md say these run from the agenda.
- **Events** `ev.worker.agenda.{due,started,done,failed,skipped}` (ids, counts, durations, short reasons) and an agenda line per
  person in `worker.py status`.

- **Notice hours and push per type** (2026-12-01, operator: "working hours o activate push, ambas"): before a reminder is sent,
  avisos.py decides by its type and the person's hours (default 08:00-22:00 in their zone). A reminder the person asked for goes out
  at its time; a follow-up the bot decided (`tipo_aviso: seguimiento`) outside the hours is checked at its time and waits in the
  person's notice queue (`/workdir/.avisos-cola.json`, state `esperando_horario`) until the window start, when everything held for
  that person goes out as ONE message marked `chequeado 03:10 · enviado 08:00`; the entry's own `push` wins. `push: nunca` waits
  only for the person's next message (the aibridge-jobs plugin puts it in front of the next answer). WORKERS.md section 13.

Open:
- `gateway pref avisos noche` and start_hermes.sh still resume the stack's `jobnight` cron (unless `.worker-jobs` names it) instead
  of writing an agenda entry.
- The jobnight summary is jobpush's own file: it does not carry the 🕖 Programado header.
- The revista from the agenda still reads its prompt from the stack's paused Hermes job `revista` (`no_job` without it).
