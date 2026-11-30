---
title: Autotune: find what a bot has switched on but does not use, and advise or switch it off
scope: the read-only report (ops/autotune.py), the person's autotune modes, what may be switched off automatically and how it is undone, the message, cadence, operator overrides; auto mode is a design here, not built
when_to_use: a bot feels slow or heavy; adding something every stack carries (a pack, a skill, an MCP server, a cron, a flag); building the auto mode; reading the weekly report
related: [ops/autotune.py, ops/autotune_selftest.py, skill_packs.py, skill_packs.json, KNOWLEDGE_GAPS.md, NOTICES.md, ops/memory_report.py, ops/EARLY_ALERT.md, ops/wake/waker.py, start_hermes.sh (MCP parking, paquetes apply), SKILL_cron_policy.md]
---
# Autotune

Operator's idea (2026-11-30): like someone who left a light on in a room nobody uses. Per stack, find what is **enabled but unused**
and what it costs, then either tell the person or, if they chose so, switch it off ourselves. Only safe, reversible things are switched
off automatically. The bot gets lighter and faster: fewer prompt tokens per turn, fewer host wake-ups, a shorter boot, less RAM, fewer
failing retries.

Step 1, the report, is built. Steps 2 and 3 (the person's modes and auto mode) are designed below and not built.

## 1. The report (built): `ops/autotune.py`

Read-only. It runs on the Docker host from `~/aibridge`, as root, because the stack files belong to root. It writes nothing; it can also
be fed through ssh stdin, so not even the script lands on the host:

    cd ~/aibridge && sudo -n python3 ops/autotune.py --days 30 --sleep-log PATH [--stack NAME ...] [--json]

Per stack it lists every enabled thing, with its use in the last N days, its cost, and a recommendation. The header gives person
turns per day, the size of the newest system prompt, of its skills index and of the capabilities index, wakes per reason, average wake
seconds, and brain RAM. A host section follows.

| Thing | Enabled (source) | Use (source) | Cost shown |
|---|---|---|---|
| Skill packs | `/workdir/.paquetes.json`, or all (legacy) when there is no choice file | `skill_view` of the pack's skills, plus the pack's commands in terminal/execute_code calls (the command→skill map comes from `capabilities_index.md`) | bytes of its skills' lines in `<available_skills>` of the newest system prompt, as tokens per turn and per window |
| Skills in no pack | the same `<available_skills>` block | `skill_view` by name | tokens per turn |
| MCP servers | `config.yaml` `mcp_servers` (enabled, lazy), `.mcp-auto-disabled` | `mcp__SERVER__*` tool calls | tools registered (schema tokens when connected), failed connects and parkings in `agent.log` |
| Plugins | `plugins.enabled` (our `aibridge-*` ones are skipped) | tool calls with the plugin's prefix | config warnings in `agent.log` |
| Tools | `tools.tool_search.defer` | tool calls per tool | (shown for context) |
| Hermes crons | `cron/jobs.json` | runs delivered / silent / skipped in `agent.log` | host wake-ups (alarms the host's sleep observer set for that cron) and minutes it kept the host awake |
| Always-on, warm | `ops/wake/stacks.json` | person turns per day (telemetry, else `state.db`) | brain RAM all day; minutes its containers kept the host awake |
| Idle-time work, voice, desktops/places | stacks.json `ocio`, the voice container, gateways.json `escritorios`/`lugares` | `gateway ocio`, `text_to_speech` + `gateway speak`, `gateway escritorio/lugar/maquina` | RAM, or an assignment on a GPU host |
| Router models | gateways.json `cloud_order` | answered / failed per model in `.model-eval.jsonl` | each failure is a retry before the next model |
| Background | `processes.json`, `/workdir/jobs/*.json` older than the window | | jobwatch reads them every 5 min |

Recommendations: **AUTO** (safe and reversible: a candidate for auto mode), **ADVISE** (ask the person or the operator), **KEEP**
(used, new inside the window, or part of how the stack works), **INFO** (context). Tokens are characters / 4, sent with every model call
of a turn; prompt caching makes them cheaper, not free.

Privacy: only names (packs, skills, tools, crons, servers, models) and counts leave the script. Message text, cron prompts, tool
arguments and keys are never printed; from a terminal call only the command word (`gateway foo`) is kept. The selftest checks that a
marker word planted in every one of those places never reaches the output.

Limits: realtime voice calls are not measured (only spoken replies); MCP use is seen only as tool calls; a model that answered through
a direct path that skips the router's evaluation log shows as "use not measured"; the skills index comes from the newest stored system
prompt, so a stack that has not started a conversation since a pack change shows the old one (the header gives its date).

### First run, 30 days (2026-11-30), in short

- **The catalog leaks.** Five bundled skills in no pack (airtable, docx, notion, powerpoint, xlsx) are offered on nearly every stack and were
  never loaded anywhere; long-tasks, ascii-art and ascii-branding on half of them. Every stack pays ~100-150 tokens per turn for them. This is
  the operator's fix, not each person's: put them in `oficina` (or `retired`) in `skill_packs.json`.
- **Failing MCP servers.** On one stack three ssh MCP servers (89 tools between them) were never called, and each failed to connect 26
  times in the window. That is the clearest AUTO case: park them until the person asks for them.
- **Legacy packs.** The one stack with no pack choice carries every pack. Four were never used (~275 tokens per turn); `programacion`
  (~310 tokens per turn) was used twice. ADVISE: it is legacy, so the person decides.
- **Crons waking the host.** In the window one cron (paused since 2026-11-27, its work moved to a worker) set most of the host's
  wake-up alarms and kept it awake for hours. It is the pattern autotune must catch while the cron is still on.
- **Flags.** On two stacks idle-time work is on and nothing was ever queued. One stack has a desktop assigned that was never opened. On
  several stacks the `homeassistant` plugin is enabled with no tool call and a config warning at every session.
- Always-on was justified where it is set (6 to 17 person turns a day).

## 2. Modes: a person preference

`autotune` in `/workdir/.prefs.json`, set with `gateway pref autotune off|aconsejar|automatico` (ru: `выкл|советовать|авто`, en:
`off|advise|auto`); the operator may also set it in the file. No value means `aconsejar`.

| Mode | What happens |
|---|---|
| `off` | nothing: not measured for the person, never mentioned |
| `aconsejar` (default) | the weekly check finds candidates and the person gets advice; nothing changes unless they say yes |
| `automatico` | AUTO items are switched off and the person is told once what changed and how to undo it; ADVISE items are only advised, as in `aconsejar` |

A "yes" to advice is the person's consent for that one item: the bot applies it with the same mechanism as auto mode (and logs it the
same way).

## 3. What auto may switch off, and what it may not

Common guards for any AUTO change:
- The person used the bot during the window (at least 10 turns on at least 3 days). A bot nobody used tells nothing about which of
  its parts are unused.
- The item existed for the whole window (a pack chosen, a cron created, a server added more than N days ago).
- The person never switched it back on after an earlier autotune change (that item is then "kept" for good, see Undo).
- At most 3 changes per run, the biggest first; never during a person's turn or a running job.
- Applied only while the container is awake for another reason (section 6); the report itself works on a sleeping stack.

| Item | AUTO when | Done with | Undo |
|---|---|---|---|
| Hermes cron | it duplicates a worker; or failed 3 runs in a row; or it woke the host and delivered nothing in the window | `hermes cron pause ID` | `hermes cron resume ID` |
| Skill pack | chosen by the person or operator, unused in the window | `paquetes off NAME` | `paquetes on NAME` (the knowledge-gap note offers it back when the person asks for that kind of thing) |
| MCP server | never called in the window, and its host refused connects | `enabled: false`, name kept in `/workdir/.autotune-parked` | enabled again; the boot's own reachability check (start_hermes.sh) only re-enables servers it parked itself |
| A bundled skill in no pack | unused on this stack, not made by the agent or the person | add to `skills.disabled` | remove it |

Advise only, never automatic:
- Legacy packs (no choice file): the person never chose, so switching one off changes what they had.
- Skills the agent or the person wrote (their work), memory, keys, files: never touched.
- Always-on and warm to on-demand: it changes how fast the bot answers; operator's call in stacks.json, after asking the person.
- Router models: `cloud_order` is the operator's; a model whose every try failed is shown to the operator.
- Plugins, idle-time work, desktops/places, voice: operator set-ups (stacks.json, gateways.json, start_hermes.sh); advice goes to the
  operator, and the person hears of it only if they asked about it.
- The base pack, `jobwatch`, our own plugins: never candidates.

## 4. What the person is told

Gated by verbosity (NOTICES.md); one message at most per week, in the person's language, inside an answer the bot was giving anyway.

| Verbosity | `aconsejar` | `automatico` |
|---|---|---|
| `critical` | nothing (the advice goes to the operator's weekly digest only) | one line, only when something was switched off |
| `normal` | one line + up to 3 items | one line + the items switched off |
| `detailed` | every candidate with its numbers | every change with its numbers |

Examples (normal):
- es: «Tu bot carga 2 cosas que no usaste en 30 días: el paquete Oficina y la tarea diaria «resumen». Apagarlas lo hace más rápido.
  ¿Las apago? (se vuelven a prender con una palabra)»
- es, auto: «Apagué 2 cosas que no usabas hace 30 días: el paquete Oficina y la tarea «resumen». Para volver: «autotune deshacer».»
- ru: «Твой бот держит включёнными 2 вещи, которыми ты не пользовался 30 дней: пакет «Офис» и ежедневную задачу «resumen». Выключить?
  Включить обратно можно одним словом.»
- en: «Your bot carries 2 things you have not used in 30 days: the Office pack and the daily task "resumen". Switch them off? One word
  brings them back.»

Never the token or RAM figures at normal level; "lighter and faster" is enough. Never a message just to say that nothing was found.

## 5. Undo

Every change, automatic or agreed, is one line in `/workdir/.autotune.jsonl`: `{ts, mode, kind, item, before, after, why}` (names and
counts only, 0644 like `.prefs.json`, so the host can read it).
- `gateway autotune deshacer` undoes the last run; `deshacer todo` undoes every change still in place; `gateway autotune lista` shows
  them.
- An item undone, or switched back on by hand (`paquetes on`, `hermes cron resume`), goes on the stack's keep list and is never a
  candidate again; `gateway autotune olvidar ITEM` clears that.

## 6. Cadence: never wake a host for it

- The report runs on the host once a week, from files (it works on a sleeping stack), at the host's own maintenance time, which already
  runs before the host sleeps (it never sets an alarm of its own).
- Changes and messages wait for a wake the person already caused: after their turn ends, when the stack is about to sleep (the idle-time
  slot). A stack that stays asleep all week just waits; nothing is queued for it.
- A stack sleeping when the report runs gets its pack change through the choice file (`/workdir/.paquetes.json` applies at the next
  boot); cron and MCP changes need the container and wait for the next wake.

## 7. Operator overrides

`ops/autotune.json` (git-ignored, example file in the repo):
- per stack: force a mode, or `never: [items]` (things the person needs although they look unused, e.g. a seasonal cron);
- global: `never` items, the window (30 days), the minimum activity, the maximum changes per run;
- the operator's weekly digest through the ops bot: counts per stack (candidates, changes, undos) and the host section (crons that woke
  the host, catalog leaks).

## 8. How it fits the existing pieces

- **Skill packs + KNOWLEDGE_GAPS.md.** Packs are the switch; knowledge gaps offer an off pack when the person asks for that kind of
  thing; autotune switches off the packs nobody used. Together the set tracks what the person does, in both directions.
- **ops/memory_report.py.** The same pattern (read-only, counts only, per stack). A memory file near its limit could later be an
  autotune advice too.
- **Early alerts (ops/EARLY_ALERT.md).** Early alerts are for "failing now" (minutes); autotune is for "costing quietly" (weeks). An MCP
  server that fails at every boot is both: the alert goes to the operator at once, the parking waits for autotune.
- **NOTICES.md.** The person message is a new row of its table (weekly, level as in section 4).
- **The waker.** Its cron planning (`plan_cron`) already limits how often a cron may wake a stack; autotune adds "and is anybody using
  what it produces".

## 9. Effort to build auto mode

| Piece | Estimate |
|---|---|
| `gateway pref autotune` (es/ru/en), stored in `.prefs.json`, selftest | 0.5 day |
| `autotune apply` in the image: the four AUTO actions, `.autotune.jsonl`, keep list, undo/list/forget commands, selftest | 1.5 days |
| Host side: weekly run from the maintenance slot, hand-off to the idle-time slot of a person-caused wake, selftest | 1 day |
| Person messages es/ru/en by verbosity, NOTICES.md row, operator digest | 0.5 day |
| `ops/autotune.json` overrides + example | 0.5 day |
| Measurement gaps first: realtime voice calls, lazy MCP use, direct-path models | 0.5 day |
| Guest stack test, then the canary stack for a week, then everyone | 1 day of work + 1 week of observation |
| **Total** | **~5.5 days of work, plus a week of canary** |

Before any of that, two operator fixes the first report points at, with no new code: put the leaking bundled skills in a pack (or
retire them) in `skill_packs.json`, and park the failing MCP servers by hand.
