# GPU media tools

What runs on the GPU hosts, how the stacks reach it, the rules every service follows, and the designs that are still open. Remote machine power
(wake, screenshot, hand-over) is a separate integration: `MACHINES.md`. Measured speeds and energy: `VIDEO_BENCH_RESULTS.md`. Models per card and
renting: `GPU_RENTAL_AND_MODELS.md`. Model licences and the safety plan: `GENERATIVE_SAFETY.md`. Privacy classes: `DATA_LAW_AND_KEYS.md`.

Host names, addresses and tokens stay in untracked files (`ops/gateways.json`, `gpu-host/host.env`); run `ops/privacy_scan.sh` before every commit.

## 1. What is built

`gpu-host/run_services.sh` starts the services of one GPU host as containers (restart policy from `GPU_RESTART` in `host.env`, default `no`: they stay off until
needed). A stack never talks to a host directly from the agent's shell: it calls a `gateway` verb, which reads its own `gateways.json` entry.
Every service runs without capabilities, without privilege escalation and with a process cap. The ones that run as a user (transcoder, imggen, vidgen,
vidpost, mosher, llm) take `GPU_SVC_UID`/`GPU_SVC_GID` from `host.env`: a host account of their own without login, so a process that broke
out of one lands in an account that owns nothing. Unset, they run as uid 1000, which on a desktop host is the operator's own account. With it
set, their read-only trees (ComfyUI, models) are read through "other" permissions, and the llm prompt cache folder becomes 1733 (the service
writes, the gate, its owner, deletes). tts (Piper, voices in the image) runs as that account too. stt and tts-hq do when their models are in
a host folder (`STT_MODELS_DIR`, `TTS_HQ_MODELS_DIR`): mounted read-only with Hugging Face offline, so the service cannot change its own
models (fill the folder once beforehand); with the named volumes instead they stay root inside, without capabilities. `TTS_HQ_ENGINE` picks
chatterbox (default) or kokoro for tts-hq.

| Port | Service | Verb | Auth | Notes |
|---|---|---|---|---|
| 8600 | upscaler (Real-ESRGAN x4) | `gateway upscale` | optional token | no CPU fallback |
| 8610 | transcoder (NVENC; AV1 on the host CPU) | `gateway transcode` | optional token | closed option list; codec validated; local ffmpeg only as a bounded fallback |
| 8620 | stt (faster-whisper) | `gateway transcribe` | none | es/ru/en |
| 8630 | llm (llama.cpp, a small vision model) | the router's local-first path | none | on demand |
| 8640, 8650 | tts (Piper on CPU, optional Chatterbox) | `gateway speak` | none | the person's voice from `pref` |
| 8660 | imggen (ComfyUI inside) | `gateway image` | required token | see 2.1 |
| 8670 | vidgen (MiniMax H3) | `gateway makevideo` | required token | see 2.2 |
| 8680 | vidpost (RIFE, 2x upscale) | `gateway enhance` | required token | see 2.3 |
| 8690 | mosher (FFglitch datamosh, CPU) | `gateway mosh` | required token | any Docker machine, see 2.4 |

**Host choice.** Every service answers `GET /status` (busy or free, its queue, a rough estimate). For each job kind `gateway.py` reads every configured
host's status and tries first the one expected to finish earliest (`ranked()`; config order breaks ties and ranks hosts without `/status`; optional
`net_mbs` per host). A host that is off is skipped. Exit codes of the generation verbs: 2 bad request, 3 GPU off or too slow, 5 busy. If no host answers
the verb says so; it does not fall back to a CPU, except AV1 transcoding (always with an ETA) and the bounded local ffmpeg path.

**On-demand services (the gate).** A host that runs the gate (`gpu-host/gate`, one small service per host) keeps every GPU container stopped and
starts one only when a job needs it. The gateway asks first: `POST /wake` with the service's port and the stack's name. The answers: 200 (running),
202 (starting: the gateway waits for the service's `/healthz` up to the gate's ready budget plus 10 %), 409 (refused). The gate refuses when VR, a game
or DaVinci Resolve is running (`vr`), when the operator's busy switch is on (`busy`), when free VRAM is too small (`vram`), or when vidgen would share
the card with another service (`exclusive`). After the command the gateway sends `POST /done` for each lease. A refused job exits 5 with a fixed
sentence (`GPU: in use`, `GPU: reserved`, `GPU: busy`; the gate's own text is never shown); a gate that does not answer changes nothing (the host is
used if its service answers, "off" exit 3 if not). When no host is up, `ranked()` still wakes the first gated host (config order); a small transcode is
not worth waking a stopped GPU for when this container does it faster. `gateway transcribe --voice` and `gateway speak` wake a stopped stt or tts host
(at most 20 s) before Groq or Edge, so a merely stopped container does not send speech to the cloud; a refusal there goes on to the cloud step as before.

**The gate's shared line.** `gateway image`, `makevideo` and `enhance` also send `queue`, a job id (one per command: a chained video's segments are
one job) and its size in units. When the service is taken by another bot's job, or the card has no room yet (`vram`, `exclusive`), a gate with the
line answers `202 queued` with a ticket, a position and an estimate instead of a refusal; the command polls with the ticket until its turn (round-robin
between bots, arrival order within one), prints once `note: the GPU machine is shared with other bots and takes jobs in arrival order: this job is
number N in line, about T before it starts` (numbers only, then again on a change at most every minute; with an estimate over 2 minutes it adds the
background hint), and puts `waiting in the GPU machine's shared line` on its ledger entry (counted as waiting, not run time). It waits up to 600 s for a
picture and 1800 s for enhance; for a video the time in the line counts against the same 30-minute budget as the machine being busy (never the time
behind this bot's own queue). New fixed refusals, exit 5: `GPU: busy. The GPU machine's waiting line is full right now` (`queue_full`), `GPU: busy.
... this job waited T in line behind other bots' jobs and did not get its turn` (`queue_timeout`, after `/cancel`, also when the gate drops the
ticket a second time) and `GPU: stopped. This job left the GPU machine's waiting line because the GPU was turned off for this bot` (`queue_off`). A
poll with no answer (a gate restarting) is sent again with the same ticket, backing off, for up to 120 s before the gate counts as not answering.
Only the last host of a kind's list waits in a line; at an earlier host the wake adds `try`: it gets a slot only when that gate's line is empty,
else `queue_busy` and the next host is tried, so a job never goes ahead of the bots waiting at a gate. A gate without the line ignores the fields and answers as before, and the other
kinds (speech, llm, transcode, upscale, mosh) never ask for it. `gateway gpu status` shows `shared line: N job(s) waiting` (counts only).

Configuration: the host entry of the private master gets `gate_token` (and `gate_port`, default 8700), set with
`ops/gateways_host_service.py HOST gate 8700 --token-stdin`; `ops/gateways_sync.py` writes `"gates": {host: {url, token}}` and `"stack": NAME` into the
gateways.json of each stack allowed that host (gpu or voice list). The stack name is what the gate records in its usage ledger.
A host entry may also carry `wake_url` (the wake service's `/despertar?maquina=HOST`, the door's own): it goes with every desktop place on that
host, and `gateway desktop open` on a sleeping host calls it once and retries the start for up to 150 s. The stack needs a firewall pinhole to the
wake service for that (a GUEST_PINHOLES line, added by the operator with `sudo aibridge-pinhole add <stack subnet> <wake service ip> <port>`:
since 2026-12-02 that needs the operator's password); without one it says so and points to the door. after_batch's `ingress.reach` fails
for every gate or wake address in a stack's gateways.json that no pinhole from the stack's network covers (on 2026-12-03 four stacks had
a wake_url and no pinhole: their voice notes and GPU jobs failed whenever the GPU host slept).

**A GPU host that sleeps.** A GPU host may suspend itself when idle; its gate then does not answer. `ops/gateways_sync.py` also writes the host's
`wake_url` into its entry under `"gates"`, and when a GPU job (`gpu_wake()` in `gate_ready()`) finds that gate silent it wakes the machine the same way
as `gateway desktop open` (one call to `/despertar`, reason `<stack>:<kind>`, e.g. `designer:stt`), waits for the gate's `/healthz`, then goes on with the
usual `POST /wake` of the service (its own cold start). The wait for the gate: 45 s for `stt` and `tts`, 60 s for `llm`, 120 s for the heavy kinds
(image, video, enhance, upscale, transcode, mosh); then the service's own start budget applies as before (20 s for speech). A voice note's own request
gets what is left of 140 s (never under 15 s), so wake + start + job stay under the 150 s the Hermes STT/TTS command provider allows. The note on
stderr ("the GPU machine is asleep: waking it up (~20 s, waiting up to 45 s)") is ignored by that provider. Rules:
- once per command: a host that did not wake is not woken again by the next round or the next host entry of the same machine;
- several jobs of one stack at once wake the machine once: a marker per machine under a lock (`GATEWAY_GPU_WAKE_DIR`, default /tmp in the
  container) tells the others a wake went out less than 3 minutes ago, and they only wait for the gate;
- no `wake_url` on the host, a wake service that does not answer (no pinhole: the stack needs a `GUEST_PINHOLES` line to the wake service; `ingress.reach` names it), or a
  machine still silent after the wait: nothing else changes, the host counts as down and the old fallback runs (Groq for voice notes, Edge for
  voices, the next host, "GPU: off"); the failure line names the host `HOST:asleep`;
- only a machine that does not answer at all on the gate's port (2 s) is taken as asleep; one that refuses or answers there is awake with its
  gate down, so there is nothing to wake and no wait (the old fallback at once, logged as `gate_down`);
- an idle-time unit (pack idle, a unit "en_curso" claimed under 30 minutes ago) never wakes a host (HERMES_ARCHITECTURE.md "Idle-time work");
- one metadata line per wake in the gateway log: `{"gateway": "gpu_wake", "host", "kind", "ok", "seconds", "shared"}` or `"error"` (`wake_service`,
  `timeout`, `idle_time`, `gate_down`), never any content. Tests: gateway_gpu_wake_selftest.py.

**How long a service stays up.** Interactive (the default: a person's one-off request, nobody knows if they will ask again): until the person asks
(`gateway gpu off`) or until the gate's idle time (10 minutes unless the host sets another). Batch (a planned run of renders, for example a task from
the board): `gateway gpu batch start --jobs N` (or `--until-end` and then `gateway gpu batch end`) writes `/workdir/.gpu-batch.json`
(`{id, name, jobs, done, started, leases}`); while it exists and is under 6 hours old, every wake is a batch wake with that id. Each finished command
counts one job (a chained 30 s clip is one job); at the last job the gateway releases the batch with `close=true` and the service stops at once, unless
another lease holds it. `gateway gpu status` first says which media services this bot can use and which are not set up for it, then, per gate,
whether the machine is in use, the services running, the idle time left and the power limit; no tokens.

**A service this bot cannot reach.** Before a wake the gateway opens a TCP connection to the service's port (3 s, `GATEWAY_GATE_REACH_TIMEOUT`).
Refused or open means the machine answers: the gate starts the service as usual. No answer at all is only a hint, because a stopped service has
no published-port rule and a host firewall that drops (instead of rejecting) is as silent as a guest firewall: the gate is asked anyway, and the port
is checked again once the service is started. If it is still silent, this stack's network has no opening to that port (a guest stack needs one
`GUEST_PINHOLES` line per service port): the lease is given back at once and the command answers "GPU: not reachable from this bot".
A kind with no host in the stack's config answers "GPU: not on this bot". Both sentences tell the agent to say no at once and offer a machine
connected by the operator, and another bot (`gateway tasks`) only when the stack has a task board. `gpu_only` in the master list (ops/gateways_sync.py) limits a host to some services for one
stack. A missing output folder inside /workdir is created by image, makevideo, enhance and mosh. `gateway gpu off [KIND]` ends this stack's interactive leases on every gate (or only the service of that kind); it is for when the
person asks, and it never touches a batch.
`gateway gpu wake [MACHINE]` turns the GPU machine on when the person asks: the same wake a GPU job does, only for a machine this stack's gates
give a wake address to; the wake service still refuses a machine in maintenance, and the machine suspends by itself when idle.

## 2. The services

### 2.1 imggen (text to image)
- ComfyUI runs inside the container on loopback only; the wrapper is its only client. It starts on demand, exits after `IDLE_S` (60 s), and answers 503
  when the free VRAM is too small, so a person using the card for something else is never preempted.
- The agent sends only a prompt (at most 800 characters, `embedding:` refused), a size from a fixed list, a quality tier (`better`, `photo`, `fast`),
  an optional reference picture or video frame, and a seed. The workflow graph is built by node id from a fixed template; the agent never submits a graph.
- Each job writes to a staging directory named by a 128-bit token; the result is found by listing that directory only and checked (one regular image).
- `gateway image` writes `.jpg` (default), `.png`, `.webp` or `.avif` by the extension of OUT; the skill says to send JPEG. A prompt record
  (`gateway prompt-of`) lets the person ask for the words that made a picture.

### 2.2 vidgen (text or picture to video with sound)
- `gateway makevideo [--secs 2|3|5|8|10|15|20|30] [--seed N] [--mute] [--from PHOTO|VIDEO [--at S]] -- PROMPT OUT.mp4`; default 3 s, one request per host
  entry with a long timeout. 2 to 5 s are 832x480, 8 s 704x384, 10 s 608x352 (the work per clip stays about the same). 15, 20 and 30 s are chained
  10 s parts: each part anchors the last 5 frames of the previous one without their sound, the repeated frames are dropped when joining, and 100 ms of
  sound is crossfaded (`VIDEO_BENCH_RESULTS.md`, chained segments).
- The container needs about 26 GB of memory and nearly the whole 8 GB card, so nothing else (local LLM, a video editor, VR, imggen) can run at the same
  time. Several requested clips are made one after another. A VRAM and RAM check keeps vidgen from starting while imggen holds the card, and the other way round (503, never an out-of-memory crash).
- The model's licence excludes the EU, UK, South Korea and USA (`GENERATIVE_SAFETY.md`): only stacks of people outside those territories get a `video` host, and a rented GPU must be outside them too. The weights are never in the repo.

### 2.3 vidpost (finishing)
- `gateway enhance [--scale 1|2] [--fps 24|48] [--slow] IN OUT`: 2x upscale and 48 fps interpolation, processed in pieces because one ComfyUI pass holds every frame as float32.
  A card without recent PyTorch support runs it from a venv (`gpu-host/vidpost/run_venv.sh`).

### 2.4 mosher (datamosh)
- FFglitch edits the codec's motion vectors. CPU only, work in a RAM tmpfs, no disk writes, token required, no local fallback. Details: `gpu-host/mosher/`.

## 3. Rules every service follows

- **Closed requests.** Every option is a fixed list or a bounded number; a service refuses what it cannot do. No arbitrary workflow, script, path or URL.
- **Code-running tools never reach an agent.** No Blender MCP (its useful tool is arbitrary Python), no `execute_blender_code`, `run_script_unsafe`,
  `install_node`, `download_model` or free-form `run_workflow`. MCP servers that are wired (Resolve, EffectCraft) go through a forced-command SSH key and
  `mcp_filter.py`, which fails closed.
- **ComfyUI container.** Core nodes only (no custom nodes, no Manager, no CORS header), partner nodes disabled so photos never reach third-party APIs,
  models mounted read-only, fixed input and output directories, never listening on the LAN (ComfyUI has no auth), `--network none` for benchmarks.
- **Tokens and privacy.** Each service has its own bearer token, handed by `ops/gateways_sync.py` only to stacks allowed that host. A person's photos
  and files stay on our own hardware (class A); anything that needs a person's own key is opt-in with their own key.
- **Fairness.** One job at a time per service with a short queue; a busy host answers 429 and the gateway tries the next. Results have a size cap and are
  deleted after delivery. The agent never loops or retries a failed generation by itself.
- **A stack's own line.** The long GPU verbs (`makevideo`, `enhance`) of one stack take a ticket in `/workdir/.gpu-queue/` (a small file numbered under a lock, so the number
  is the start order) and ask the machine only when they hold the oldest live ticket: a bot that launches six clips together gets them made one at a time in launch order
  instead of six requests knocking on a host that answers 429 to all but one. A ticket is live while its process exists and a heartbeat thread keeps touching the file
  (180 s without a touch, or a gone or zombie pid, and the ticket is ignored or swept), so a killed job never blocks the line; a SIGTERM gives the place back at once.
  The place is released when the GPU part ends (before the local light copy). The wait budget for a busy machine (30 minutes, `VIDEO_QUEUE_WAIT`) starts when the job's turn
  comes, so time behind the stack's own jobs is not counted, and the failure sentence says the work that kept the machine busy was not from this bot's own queue. The ledger entry
  of a waiting job shows `waiting in this bot's own GPU queue: N job(s) ahead`; `gateway gpu status` lists what runs and what waits. The gate protocol and the hosts are
  unchanged: the gate only ever sees the one job at the head. With no writable work folder the line is off and the verbs behave as before.
- **Power.** The cap is set per purpose by an operator script on each machine; pool jobs never change a power mode by themselves. Measured trade-offs are in `VIDEO_BENCH_RESULTS.md`.
- **No CPU fallback for images, renders, upscaling, speech.** They fail clearly. AV1 encoding is the only job class with a CPU path.

## 4. Open design (nothing here is built)

- **Presence, lease and busy flag.** (The gate above now does the lease, the busy switch and the refusal while VR or a game runs; the heartbeat and preemption of a running job remain open.) A host heartbeat (state online/busy/offline, free VRAM, capabilities), a GPU lease so two services never start
  together, an operator busy switch, and preemption when a game or VR session starts. The pull model with `/status` replaced the first broker design for now.
- **Pool broker.** Per-stack identity, quota and a queue of 2 in front of the hosts, with a spool per stack instead of one long HTTP call.
- **Warm worker with identity binding.** A kept-loaded ComfyUI with per-person isolation of caches and staging, a speed plan, and an abuse trail that keeps metadata only.
- **Blender and CAD.** Fixed-argv headless Blender jobs in a throwaway container with `--network none` and `--disable-autoexec`; OpenSCAD on a CPU host; mesh parsers always sandboxed.
- **Design pack.** A switchable pack for clean-room open creative tools behind allow-lists, texture fetch from public libraries, and an optional official vendor connector only with the person's own account and a yes per file.
- **Pool selector and AV1 chain.** One pure function choosing the host from advertised capabilities; AV1 on a hardware host first, then an idle CPU host, then the VM CPU with a cap.
- **Blob store.** Job inputs and outputs through presigned URLs so a retry on another host does not re-upload: `BLOB_STORAGE.md`.
- **Rejected:** A1111 (stalled, unpatched), community Blender MCPs, a Comfy Cloud MCP, a VirusTotal MCP, anything that sends a private file to a third party without consent.
