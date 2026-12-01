---
title: Submarine mode: the whole fleet self-hosted only, no external communication
scope: a switch that runs every stack on our own machines only, the notice people get, and the drill that tests it
when_to_use: planning or running the drill; any change to the router, the gateway's STT/TTS/vision paths, web tools or the Docker host's egress
related: [DATA_SHARING.md (local versus third-party processing), router.py (cloud_direct, local_entry), gateway.py (transcribe, tts), ops/gateways.json.example, ops/web_banner.sh, SYNTHETIC_DAY.md]
---
# Submarine mode

**Goal.** Run everything on our own machines, with nothing leaving the building. It answers two needs:

- **Local-only processing** (DATA_SHARING.md section 6.1). A person, or the whole fleet, can be served without any third party: no
  cloud model, no cloud transcription, no web.
- **Resilience.** It keeps working when the internet line, a provider or a key fails.

It is the mirror of `cloud_direct` (the router's switch that sends everything to the cloud). Name in the bots: "modo submarino"
(es), "режим подлодки" (ru), "submarine mode" (en).

The name comes from a submarine's [silent running](https://en.wikipedia.org/wiki/Silent_running_(submarine)): the boat keeps working,
but sends nothing out that could be heard. It is the opposite of a phone's airplane mode. In airplane mode the phone cuts its link
and loses the service. Here the service keeps running, all of it at home, and only the outside link is cut.

## 1. What changes when it is on

| Piece | Normal | Submarine |
|---|---|---|
| Main model | router: home model first, then the cloud chain; or a pinned provider | router: home models only (`local_only`); a pinned cloud model is set aside for the duration |
| Small calls (titles, memory review, vision, approval guard) | `local-only` already | unchanged |
| Voice to text | home GPU, then Groq | home GPU only; a voice note that cannot be transcribed says so plainly |
| Text to voice | home GPU voices, else a cloud voice | home voices only (Piper/Kokoro/Chatterbox on the GPU hosts) |
| Web search, web extract, browser, maps, downloads, job search | on | off; the tools answer "submarine mode: no outside access" right away, never a timeout |
| Telegram | the front for most people | cut: the bots are reachable only through the LAN web front (Open WebUI) |
| Egress from the stacks | open | dropped at the Docker host (DOCKER-USER), except to the home GPU hosts on the LAN |

## 2. The switches

1. **The router's `local_only`.** It goes in `gateways.json` (master, synced per stack), next to `cloud_direct`, and the two cannot
   both be true. With it on, a turn whose home model is asleep or full waits for the model or says plainly that it is busy. It never
   falls back to the cloud.
2. **The gateway.** `gateway transcribe` and `gateway tts` skip every cloud step. The tools that need the outside answer at once.
3. **Egress at the Docker host.** An allow-list in DOCKER-USER for the stack networks: the GPU hosts' service ports, nothing else,
   so a missed switch still cannot leak. One command turns it on and one turns it off, both idempotent. They are run by the
   operator, because this changes the host firewall.
4. **The home models awake.** Before the switch, the GPU hosts are woken and their models loaded: LLM, STT, TTS and vision.
   Their state is checked through the gate. The hosts stay awake for the duration, since the stacks have no other place to go.

## 3. Telling people

- **Before:** one message through each person's bot, in their language, while Telegram still works. It says when it starts, how
  long it lasts, that the assistant will answer only on the home network web page with home models (slower, no web), and how to
  reach it. For a drill, it also says it is a drill.
- **During:**
  - The web front shows a banner with `ops/web_banner.sh`: "Self-hosted only: no internet, home models".
  - `/estado` (gateway estado) says the same.
  - Every reply carries no "from the cloud" line, since none goes there.
- **After:** one message saying it is over, and anything that waited (Telegram messages that arrived while cut off) is answered
  first.

## 4. The drill

1. Announce it (section 3), with the date, the time window and how to reach the bot during it.
2. Wake the GPU hosts and load the models. Record the load time and the VRAM used.
3. Turn on the switches in order: router, gateway, egress. Check that a request to a cloud host from inside a stack is refused.
4. During the window:
   - People use the bots on the LAN web front.
   - The synthetic-day harness (`SYNTHETIC_DAY.md`) runs a short day against one stack.
   - Measure: time to the first token, turns per minute, failures, and what people could not do.
5. Turn it off in reverse order. Check that Telegram messages that arrived meanwhile are answered.
6. Write it up: what worked, what broke, and how far the home models are from good enough. That is the list of what to build
   next.

## 5. Open decisions (operator)

- Which bot runs the first drill, and whether it is a single stack or the whole fleet.
- Which home models are loaded on which card, since the cards decide quality and speed.
- How long the window lasts, and whether people are asked to take part or it runs on the operator's stack only.
- Whether submarine mode can also be turned on per person, permanently (local-only processing for someone who asks for it), and not
  only for the fleet in a drill.

## 6. Status

Order of the work:
1. **Built (2026-11-26):** the router's `local_only`.
   - Every call (turns, subagents, /btw, Hermes's own small calls and pictures) goes to the home model or nowhere, with no
     classification, no 🔒 question and no cloud vision on an earlier consent.
   - A turn home cannot take gets "⚓ Modo submarino … mandá el mensaje de nuevo en un rato" (es/ru); Hermes's own calls and
     subagents get a 503. It is logged as `route: submarino`.
   - It wins over `cloud_direct` if both are set. `/router/state` reports it, and `/estado` opens with "⚓ Modo submarino" and
     never offers the cloud.
   - Tested in `router_smoke.py` (section 10b) and `gateway_pref_selftest.py`.
   - `ops/gateways_sync.py` copies it from the master to each stack's file only since 2026-12-01: before that, setting it in the
     master changed nothing (tested in `gateways_sync_gates_selftest.py`).
   - Not yet: a model pinned with `/model` bypasses the router, so a pinned cloud model still answers. It has to be set aside
     for the duration (the switch would save the pin and put `local-first` back, and restore the pin after).
2. **Built (2026-11-26):** the gateway's cloud steps off. With `local_only`, `groq_key()` returns nothing, so no voice note,
   bench or `/estado` line reaches Groq (`gateway transcribe --voice` lists it as `groq:submarino`). `gateway speak` refuses
   instead of using Edge voices. `/estado` no longer offers either. Tested in `gateway_pref_selftest.py`.
   - Still open: the web front's own voice input. `ops/openwebui_setup.sh` points Open WebUI's speech to text at Groq when there is
     no home STT, and in submarine mode the web front is the only one. The switch must point it at the home STT host, or turn it
     off. Until then, the egress allow-list (step 4) is what stops it.
3. The tools' quick refusal.
4. The egress allow-list commands.
5. The notices and the banner.
6. The first drill.

## 7. The three modes of a bot, and what to do when one side goes down

Each bot is in one of three modes. The operator sets it in the master `ops/gateways.json` (under the bot's stack) and runs
`ops/gateways_sync.py`; the router reads the bot's file on every call, so no restart is needed. A `/modelo` command for the person
is not built yet (design pending: `/modelo lan | third`, and a setting per kind of service saying where it goes and in which order).

| Mode (name for the person) | Master keys | Chat goes to | When the home model cannot take a turn |
|---|---|---|---|
| **third** (default of every bot) | `"cloud_direct": true` | the providers, best first (`cloud_order`) | not used |
| **third, home last** | `"cloud_direct": true` + `"local_last": true` | the providers, best first; the home model only when every provider is unusable for that call | not used while a provider answers; with the whole cloud down, plain chat at home behind a "⚓ Modo casa" line, tool work waits |
| **lan** | neither key | the home models of the bot's `llm` list (the LAN pool), with no question | the usual 🔒 notice: the person accepts, then a provider answers |
| **submarine** | `"local_only": true` | the home models only; nothing leaves | "⚓ Modo submarino… mandá el mensaje de nuevo en un rato" |

**Tools by mode (from 2026-12-01).** In **lan** the home model keeps plain chat only: each of its answers in a person's turn is read in
full first, and a tool call, or a text that claims work is under way or sent (`claims_work`), never reaches the bot; the turn takes the
usual 🔒 path with the reason "esto necesita herramientas…" (one "sí" covers that turn's whole tool loop, "sí, siempre" the conversation).
Bookkeeping tools (`HOME_TOOLS`: memory, clarify, todo, skill reads, session search) still run at home; the turn's next call is read
again. Runs no person answers (cron, idle-time work, board tasks) are not read this way and keep the home model's tools. A /btw side
question that needs tools goes to the cloud with no question of its own when a cloud turn was consented less than
`ROUTER_SUBAGENT_GRACE` (900 s) ago, the same rule as a /btw the home model failed; otherwise it gets the /btw note. In **submarine**
the home model keeps its tools (they run at home). In every mode the aibridge-jobs work guard appends "⚠️ No hay ningún trabajo en
marcha…" to a reply that claims work under way or on its way with no work tool call and nothing in the job ledger.

The `llm` list is a pool: the router takes the first host of the list that answers and stays on it while it answers (a switch
costs the prompt cache), skips a gated host that is powered off, and moves to the next one when its host goes down. Every bot
starts from the top of the list today; spreading bots over the hosts (a fixed order per bot) is pending.

**Trial (from 2026-12-01):** the operator's test bot runs in **lan** on Gemma 4 E4B (Q4_0, vision) on a GTX 1070 Ti; the other
bots stay in third. What the router logs per call (`route`: `local`, `nube`, `ask`, `cold`, `rechazo`; the reason, the provider and
the seconds; never a text) shows how far the home model gets alone: which turns go to a provider, why, and how long home takes.
That is the evidence for the submarine drill (section 4).

**Third, home last (from 2026-12-01, `local_last`).** For a bot whose providers can all fall at once (one key, one provider). The cloud
order is unchanged; only a call for which every provider is unusable (no key, the status-page avoid list, cooling after a timeout or a
429, an allowance used up, or each one failing on this call) goes to the home model, started through the GPU gate the same way lan
starts it, within the gate's power and VRAM rules. There is no 🔒 question (operator decision): the answer starts with "⚓ Modo casa: la
nube no responde ahora…" (es / ru / en). The home model only chats, as in lan: a tool call outside `HOME_TOOLS` or a reply that claims
work ends the turn with a wait text, and since no queue resumes such a task yet, the text tells the person to ask again when the cloud
is back. Delegated subagents and runs no person answers (cron, idle-time work, board tasks) never wake the home host; Hermes's own
small calls use it only while it is already up. With every provider cooling, the cloud is skipped and walked again once per
`LOCAL_LAST_RECHECK_S` (5 min); a provider that answers there is walked again on every call after it. The router logs each decision with `route` `local-last` (reasons: home, needs-tools, home-failed,
subagent, automated, aux-asleep), and `ops/degraded_level.py` counts such a bot at the home tier, not N4, when its cloud is down. The
bot's `llm` list must hold a home host (the stack's `gpu` list in the master), or there is nothing to fall to. `/router/state` shows
`"local_last": true`.

**If the internet line goes down:** the providers do not answer. Bots in third fail every turn; bots in lan answer from home
(the 🔒 notice cannot be fulfilled). To keep everyone working, put the bots in **submarine** (`local_only` on each stack, sync): the
person gets home answers or the plain submarine note instead of provider errors. Telegram needs the internet too, so only the
LAN web front reaches the bots; voice and media keep working on the home GPU hosts.

**If the home side goes down** (the home GPU host or the PC with the home model asleep or off): bots in lan show the 🔒 notice on
every turn, and bots in submarine answer with the submarine note. Put them back in **third** (`cloud_direct`, sync) until the
host is back, or add another home host to their `llm` list.

**Check that a switch reached the bot:** the bot's `gateways.json` holds the key (`gateways_sync.py --check` prints it), and
`/router/state` inside the bot answers `"direct"`, `"local_only"` (and `"local_last"` when on) as expected.
