# GPU gate

A small stdlib-Python service on each GPU host (a systemd user unit, not a container). Every service container of the host stays
stopped (`restart=no`). A stack asks the gate before a job; the gate starts the container if the machine is free, keeps it while
it is used, stops it when it is not, and sets the GPU power limit to the measured value for what runs.

For those services it only runs `docker start` / `docker stop` on existing containers of a fixed list (ports 8600-8690, see
`gate.py`), one fixed `sudo -n /usr/bin/nvidia-smi -pl W` and read-only docker and nvidia-smi queries. It never creates containers, and
the only value of a service request that reaches a command is the bench's wattage, clamped to the card's range. The same port also serves games and power of the host (`/host/*`), desktop
places (`/place/*`) and the power budget (`/power/*`): each has its own token, is off until configured, and does more than that (see below).

One service of the list is not a container: `resolve` (pseudo-port 8695, only an id) is EXTERNAL. The client that wants it (the MCP
session on the GPU host) starts and closes it; the gate grants the start, watches `/proc` and asks for the close. It never kills.

## Install

1. Add `GATE_TOKEN` (a long random value) to `gpu-host/host.env`.
2. `gpu-host/run_services.sh create` makes the containers, stopped.
3. `gpu-host/gate/install_gate.sh` writes `~/.config/systemd/user/bridgeai-gate.service`, enables and (re)starts it, and removes the `gpu_power.sh` cron line. It also copies the language module and its packs (`aibridge/locales/`) to `~/.local/share/bridgeai-gate/`, for the desktop notices of a `gpu-host` tree with no `aibridge/` beside it. Such a tree also reads `gpu-host/lang/`, which upkeep's gate deploy fills (`../upkeep/UPKEEP.md`), before that copy (without any of them, the notices are in English).
   Run it again after a `git pull` or a `host.env` change: it restarts the gate. A restart drops the leases; the new gate adopts services that are
   already running and they follow the idle rule.
4. Open the gate port (default 8700) in the firewall for each stack subnet that may use this host.
5. Register the host's gate for the stacks: `ops/gateways_host_service.py <host> gate 8700 --token-stdin`, then `ops/gateways_sync.py`.

The sudoers rule for `nvidia-smi -pl W` that `gpu_power.sh` needed is the one the gate uses (`gpu-host/sudo/sudoers.gpu-host`). With the gate installed `gpu_power.sh`
exits at once, and `run_services.sh` no longer starts services blindly (`create` by default; `start` runs them by hand). `run_services.sh print` shows the `docker create` lines it would run (environment names only, never values: safe to paste in a chat) and touches nothing.

## Games and power of a desktop host (`/host/*`, `host_control.py`)

For a host that also streams games (Sunshine), a bot can run a game and freeze or switch off the machine, a stand-in for what a machine-rental panel's agent does. All under `GATE_HOST_TOKEN`: 403 `host_disabled` while it is unset, 401 for any other token (the host token opens nothing else).

| call | what it does |
|---|---|
| `GET /host/games` | the Steam games of every library (runtimes and Proton left out) and the appids running |
| `GET /host/state` | `running`, `shaders {compiling, workers, appids}`, `stream_up`, `ready` (game running, stream up, nothing compiling), uptime |
| `GET /host/screenshot` | one JPEG of the X screen (`ffmpeg x11grab`, at most `HOST_SHOT_MAX_W` 1280 px wide); 503 `no_display` without a graphical session, 429 while another grab runs |
| `GET /host/clip?s=10&p=full` | an mp4 of the X screen: H.265 on NVENC (`hvc1`), AAC from the default sink's monitor (`HOST_CLIP_AUDIO=none` or a source name changes it), 1 to 30 s, profile `full` (1080p60, 8M), `calidad` (720p30, 1M), `medio` (720p30, 3M) or `ligero` (480p30, 1M, mono); 403 `capture_off` until `POST /host/capture` turns recording on; headers `X-Clip-Seconds`, `X-Clip-Audio`, `X-Clip-Profile`; one at a time (429 `busy`) |
| `POST /host/rec {"action": "start"[, "profile"]\|"stop"\|"delete", "name"}` | long recording: Matroska segments of 10 minutes or 1 GB (`HOST_REC_SEG_GB`), whichever first, in `~/recordings/rec-*/` (`HOST_REC_DIR`) until stopped or the cap (`HOST_REC_CAP_GB`, 10, all recordings together; `HOST_REC_MIN_FREE_GB`, 5); 403 `capture_off`, 409 already recording, 507 store full; `delete` never touches the running one |
| `GET /host/rec/file?name=rec-...&part=1` | the segments of one delivery part (under 1.8 GB) joined as an mp4 without re-encoding, streamed |
| `GET /host/capture`, `POST /host/capture {"enabled": bool, "profile": name}` | whether recording is allowed (off by default), the default profile, the profiles, and whether a recording runs now; the file is `capture.json` in the state folder (`HOST_CAPTURE_FILE`) |
| `GET /host/thermal?minutes=60` | the heat log (one line a minute, `~/.local/state/bridgeai-gate/thermal.csv`, 2 MB then one older file): samples, peaks of GPU C, GPU W and CPU C, and the last 120 rows |
| `POST /host/launch {"appid": N}` | `steam steam://rungameid/N` in the logged-in X session, in its own transient user unit; only an appid of the inventory (404 otherwise); a game that already runs is not started twice |
| `POST /host/power {"action": "suspend"\|"poweroff"}` | `sudo -n systemctl <action>` three seconds after the answer |
| `POST /host/nightprep`, `GET /host/nightprep` | the places' night prep (`night_prep.py`, see `../places/PLACES.md`): POST starts a run in the background (202 with the places to do and the ones skipped and why; 200 `nothing` when none is due; 409 while one runs); GET its state and each place's result. Called by the GPU host's before-sleep hook `40-places-prep` |

`/host/state` also has `display` (mode and refresh), `encoder` (NVENC sessions, fps, latency), `sunshine` (player connected, codec, bitrate, recent problems), `stream` (the verdict: 144 Hz or not, frames ok/loss/idle) and `capture`; `HOST_TARGET_HZ` (144) is the refresh the verdict compares with. It also has `thermal`: GPU and CPU temperature, GPU watts, limit and clock, the reasons the GPU slows down (power cap, thermal slowdown...) and a `level`: `warm` from 78 C GPU or 85 C CPU, `hot` from 83 C GPU (the driver's own target) or 90 C CPU (`HOST_GPU_WARM_C`, `HOST_GPU_HOT_C`, `HOST_CPU_WARM_C`, `HOST_CPU_HOT_C`); `gateway place status` says so when it is warm or hot.

The first launch of a game compiles shaders for minutes (GTA IV: more than 12): `ready` stays false until it ends. Needs `systemd-run --user`, `/usr/games/steam` (`HOST_STEAM_BIN`), and for power a sudoers rule for those two `systemctl` commands.

The power calls run `sudo -n /usr/bin/systemctl suspend` and `sudo -n /usr/bin/systemctl poweroff` as the gate's user. The narrow rules (what to use once the blanket `NOPASSWD:ALL` of a first install is removed) are in `gpu-host/sudo/sudoers.gpu-host`, whose header has the install and test steps. Do not use `nvidia-smi -pl *`: a sudoers `*` also matches more options, and `nvidia-smi -f FILE` writes a file as root; the template allows `-pl` with 2-3 digits (and `-i N`) only.

**The gate's own tasks.** GPU work with no service container (today only `nightprep`, the places' night prep) holds the card like a lease
(`Gate.task_hold`): refused while a service is up or starting, a lease or a wake is in flight, a bench runs or a person's VR / game blocks;
while held, `/state` has `sleep_ok: false` with `task:NAME` in `sleep_why` and `tasks: [NAME]`, no bench may start, and a `NAME = W` line in
`power_profiles.conf` (only when measured) sets the power limit like a service's.

## View token (`GATE_VIEW_TOKEN`, the operator's overview page)

A read-only token for `gpu-host/overview/overview.py`, so the page no longer needs the host token (which also runs games, records and
switches the machine off). It reads `GET /state`, `GET /host/overview`, `GET /host/thermal[?minutes=N]`, `GET /host/maintenance` and
`GET /host/inventory`, and nothing else: any other path and every POST answer 403 `view_only` (no games, power, suspend, wake, bench, maintenance change, place or
power-budget call). Off while unset, or while it equals any other token (`GATE_TOKEN`, `GATE_HOST_TOKEN`, `GATE_BENCH_TOKEN`,
`GATE_POWER_TOKEN` or a place token): the gate logs that and the value opens nothing. With it set, the gate keeps its minute heat log
(`/host/thermal`) even when `GATE_HOST_TOKEN` is unset.

Operator steps (no value is ever printed or pasted into a chat):

1. On the GPU host, from the gate's checkout, add the token to `gpu-host/host.env` (0600):
   `umask 077; printf 'GATE_VIEW_TOKEN=%s\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" >> gpu-host/host.env`
2. Restart the gate (a user unit, no root): `systemctl --user restart bridgeai-gate.service` (or run `gpu-host/gate/install_gate.sh` again).
   The log must not say `GATE_VIEW_TOKEN equals`: `journalctl --user -u bridgeai-gate -n 20`.
3. Copy it to the overview machine by an inside path, from the operator's terminal (the value only goes from one ssh pipe to the other):
   `ssh GPU_HOST "sed -n 's/^GATE_VIEW_TOKEN=//p' CHECKOUT/gpu-host/host.env" | ssh OVERVIEW_HOST 'umask 077; cat > ~/gate-view.token; wc -c < ~/gate-view.token'`
   then on the overview machine: `sudo install -m 600 -o root -g root ~/gate-view.token /etc/bridgeai-overview/gate-view.token && shred -u ~/gate-view.token`.
4. On the overview machine, install the new page, unit and language packs (`../overview/README.md`, install step 7) from this checkout: `sudo install -m 644 gpu-host/overview/overview.py
   /usr/local/lib/bridgeai-overview/overview.py`, and copy `gpu-host/overview/bridgeai-overview.service` over the installed unit
   (`systemctl cat bridgeai-overview` shows where it is). An older unit has neither the `OVERVIEW_GATE_VIEW_TOKEN_FILE` line nor the
   `gate-view.token` line. In it, uncomment `LoadCredential=gate-view.token:...` only now that the file exists (systemd fails the
   unit when a credential's absolute path is missing), then `sudo systemctl daemon-reload && sudo systemctl restart bridgeai-overview`. The page now reads `/state` too (the
   card's power limit, services and self-check).
5. Once the page works with the view token: remove the `LoadCredential=gate.token` line and `/etc/bridgeai-overview/gate.token`, so the
   page holds nothing that can start a game or switch the machine off.

## Inventory (`GET /host/inventory`, `inventory.py`, the overview's containers and models)

The overview page shows every container of this host and the models it holds. The gate reads them itself, in its own loop, and a request
only copies what is in memory: asking it often costs the host nothing, and nothing is read while the host sleeps (the page does not ask
then).

- **Containers**, every `GATE_INVENTORY_S` (60 s; `0` = off; the loop runs only with `GATE_HOST_TOKEN` or `GATE_VIEW_TOKEN` set):
  `docker ps -aq`, then one `docker inspect` of all of them and one `docker image inspect` of their images. Per container: name, kind
  (`service` of the gate's table, `place` for `NAMEdoc`, `other`), Docker state (a place `paused` is frozen), short image id, tag, when
  the image was built, whether the tag still names it (`current` false: a newer build waits for a recreate), started, finished, exit
  code, `oom`. A place also gets `place`, `person` (the name without `doc` and without a trailing `games`) and `type` from its tag
  (`steam`, `resolve`, `quake`, `desktop`). For `llm` only, the base names of its `-m` and `--mmproj` files.
- **Services**, from the gate's memory: `stopped`, `starting` (docker start, or up without its first `/healthz`), `ready`, `busy` (a job
  in flight or its `/status` says so), `stopping`, `evicted` (its last stop was an eviction); `since`, `leases`, `last_stop`
  `{reason, t}` and, for imggen/vidgen/vidpost, `comfy` (the wrapper is up and its ComfyUI with a model loaded, or asleep).
- **Models**, every `GATE_MODELS_SCAN_S` (600 s): the folders `host.env` gives the services (`MODELS_DIR`, `IMGGEN_CKPT_BASE`,
  `IMGGEN_CKPT_GPU`, `IMGGEN_DIT`, `VIDGEN_MODELS`, `VIDPOST_MODELS`, `STT_MODELS_DIR`, `TTS_HQ_MODELS_DIR`, with `run_services.sh`'s
  defaults), two levels deep, model extensions only, by name and size: never read or hashed, no folder path in the answer. A Hugging
  Face cache is one model `ORG/NAME` with its blobs' size. One real file seen from two folders is one row with both services. At most
  400 files; hidden files, folder links and odd names are skipped and counted. `loaded`: true (in VRAM: llm's own `-m`/`--mmproj` while
  llm is ready or busy; stt and tts-hq while up), false (on disk only), null (imggen/vidgen/vidpost up: ComfyUI loads the model each job
  asks for).

A running gate that predates this call gets it when it is updated and restarted (`install_gate.sh` again); until then the overview says
"the gate does not give the inventory yet".

## Desktop places (`/place/*`, `place_control.py`)

A person's browser desktop (`gpu-host/places/`) opened and closed from the bot. Each place has its own token: the gate keeps only its sha256 in `PLACES_ROOT/NAME/.gate.hash` (`place.py gate-token NAME` makes it), so a token reads and drives that one place and nothing else; the stacks' token and the host token get 401, and a place token gets 401 on `/host/*`. Off (403 `places_disabled`) while `PLACES_ROOT` (default `/srv/bridgeai/places`) does not exist.

| call | what it does |
|---|---|
| `GET /place/state` | the place's container state, its addresses, minutes idle and minutes left, `warned_at` / `closed_at` / `closed_reason`, how many OTHER places run; while they apply, `shaders` (Steam's shader pre-compile: progress and ETA) and `stream` (the web stream's last minutes and last session): see `gpu-host/places/PLACES.md`, "Shaders and the web stream, measured by the gate" |
| `POST /place/start` | `docker start` and a fresh idle clock (a running place is only kept) |
| `POST /place/keep` | a new full turn of idle time |
| `POST /place/stop` | `docker stop` (reason `person`) |
| `GET /place/files` | regular files of `input` and `output` (name, size, time; links and unfinished `.part` files not shown) and how many are still being made |
| `GET /place/file?name=` | one file of `output`, streamed (links never followed, one safe name per level) |
| `POST /place/input?name=` | a streamed body into `input` (up to `PLACE_MAX_FILE`, 1.9 GB; keeps `PLACE_MIN_FREE`, 8 GB, free; never overwrites) |
| `POST /place/convert` · `/place/shrink` | `to-resolve` on an input file, `from-resolve` on an export, run inside the place in the background (the place must be open) |
| `POST /place/delete` | one file of `output` |

A clock thread (every `PLACE_TICK_S`, 60) closes a place after `PLACE_IDLE_S` (1800) without use and marks the warning at `PLACE_IDLE_S - PLACE_WARN_S` (the bot-side `jobwatch` tells the person); "use" is the X server's idle time under `PLACE_ACTIVE_S` (90) or container CPU at `PLACE_BUSY_CPU` % (80) or more. The gate never reads a person's files.

**Metrics log.** Each tick the clock also appends one row per running place to `places-metrics.csv` next to the gate's state (`PLACE_METRICS_FILE` overrides the path, `PLACE_METRICS=0` turns it off, it moves to `.1` past 5 MB): `ts, place, in_use, idle_s, cpu_pct, mem_mb, net_tx_kbps, place_vram_mb, gpu_sm_pct, gpu_enc_pct, gpu_dec_pct, gpu_vram_used_mb, gpu_vram_total_mb, gpu_power_w, gpu_temp_c, places_running, load1`. A place's own VRAM is the video memory of the processes whose cgroup is that container (read from `nvidia-smi -q -x` and `/proc/PID/cgroup`), so the host's own desktop and games are not charged to anyone. `python3 -I places_report.py [CSV] [--since MIN] [--threads N] [--reserve-threads N] [--ram-gb G] [--target PCT]` prints the cost of one session in use, the card's figures grouped by how many places were open, and how many sessions like those fit per resource (VRAM, encoder, card use, CPU, RAM) with the one that runs out first; it is an estimate from what was logged, not a promise for a heavier game.

## Settings (`gpu-host/host.env`, or the environment)

| key | default | meaning |
|---|---|---|
| `GATE_TOKEN` | required | Bearer token of the stacks, for the service calls (`/state`, `/wake`, `/done`...); `/healthz` needs none, and `/bench/*`, `/host/*`, `/place/*` and `/power/*` take their own tokens |
| `GATE_PORT`, `GATE_BIND` | 8700, `GPU_BIND_ADDR` or 0.0.0.0 | listen address |
| `HOST_ZBX_SERVER`, `HOST_ZBX_HOST`, `HOST_ZBX_PORT` | unset: no push | Push the minute heat reading (level, GPU C and W, CPU C, thermal slowdown) to Zabbix trapper items of host `HOST_ZBX_HOST` on `HOST_ZBX_SERVER` (port 10051): heat alerts for a game PC; `aibridge/ops/zabbix/provision.py heat-host` creates that host (its docstring) |
| `GATE_HOST_TOKEN` | unset: `/host/*` is off | Bearer token for `/host/*` only (never the stacks' `GATE_TOKEN`; equal to it counts as unset), see "Games and power of a desktop host" |
| `GATE_POWER_TOKEN` | unset: `/power/*` is off | Bearer token of the power budget, for `/power/*` only (read `/power/state`; maintenance of 1-60 minutes, never over the operator's own); equal to the stacks', host or bench token counts as unset |
| `GATE_IDLE_S` | 600 | seconds without activity before an interactive service stops |
| `GATE_IDLE_<SERVICE>` | `GATE_IDLE_S` | per service, e.g. `GATE_IDLE_VIDGEN=900` |
| `GATE_NEED_<SERVICE>` | the measured need in `SERVICES` | VRAM in MB a service needs on THIS card, e.g. `GATE_NEED_LLM=5000` on a 6 GB card that runs a smaller model (`LLM_MODEL` in `run_services.sh`) |
| `LLM_SLOTS_DIR` (or `GATE_LLM_SLOTS_DIR`) | empty: off | a local folder for the llm prompt cache across the idle stop (see "llm prompt cache"); `run_services.sh` mounts the same folder |
| `GATE_LLM_SLOT_TTL_S` | 86400 | the saved cache is deleted after this long |
| `GATE_BATCH_TTL_S` | 7200 | a batch lease with no activity for this long is dropped |
| `GATE_BLOCK_PROCS` | VR, games, Resolve (not the one on :99) | comma-separated regexes that mean "the machine is in use" (quote the value in host.env). Each is matched against the program path (argv[0]), so `tail -f vrserver.txt` does not count; a `cmd:` prefix matches the whole command line. A match inside a docker container with no way to the GPU does not count (no `--gpus`, devices, device rules, added capabilities, privileged mode, `nvidia` runtime, `NVIDIA_VISIBLE_DEVICES` or anything under `/dev` mounted); when in doubt it blocks |
| `GATE_SOCKET_TIMEOUT_S` | 10 | an idle or half-sent connection is closed after this long |
| `GATE_MAX_CONNS` | 64 | connections served at once; more are closed at once |
| `GATE_STOP_WAIT_S` | 3 | how long a wake waits for a stop of the same service that is already running |
| `GATE_EXT_CLOSE_WAIT_S` | 60 | an eviction waits this long for an external service (resolve) to leave after its close request; then the waker is refused and the request withdrawn |
| `GATE_IDLE_RESOLVE` | 300 | idle seconds before resolve gets a close request |
| `GATE_RESOLVE_UID` | unset | uid of the MCP service account (`resolve-mcp`, 2901: `resolve_mcp/README.md`). The gate cannot read another account's environ, so a Resolve of that real uid (`/proc/<pid>/status`) with an unreadable environ is the MCP session's. Unset (or 0, or not a number: logged and ignored): an unreadable environ blocks with `vr` |
| `GATE_BENCH_TOKEN` | unset | Bearer token for `/bench/*` only (a value different from `GATE_TOKEN`). Unset, or equal to `GATE_TOKEN`: `/bench/*` answers 403 `bench_disabled`; the stacks' token is never accepted there |
| `GATE_BENCH_TTL_S` | 3600 | a bench that is not ended restores the old limit after this long |
| `GATE_VIEW_TOKEN` | unset: off | Bearer token for the overview page's reads only (`/state`, `/host/overview`, `/host/thermal`, `/host/maintenance`, `/host/inventory`), see "View token". Equal to any other token counts as unset |
| `GATE_INVENTORY_S`, `GATE_MODELS_SCAN_S` | 60, 600 | the overview's inventory: how often the gate's own loop reads the containers (0 = off) and the model folders; see "Inventory" |
| `GATE_READY_POLL_S` | 1 | how often a service the gate just started is asked for its `/healthz`, to time `ready_s` |
| `GATE_STATE_DIR` | `~/.local/state/bridgeai-gate` | busy switch, saved power limit, usage ledger |
| `GATE_POWER_PROFILES` | `gpu-host/power_profiles.conf` | per-GPU limits |
| `GATE_SLOTS_<SERVICE>` | 1 | jobs at once of a service in the shared line (imggen, vidgen, vidpost) |
| `GATE_QUEUE_MAX`, `GATE_QUEUE_PER_STACK` | 32, 8 | tickets waiting in the shared line, in all and of one stack; more get `409 queue_full` |
| `GATE_TICKET_TTL_S` | 45 | a ticket not polled for this long is dropped (its client is gone) |
| `GATE_TICKET_MAX_S` | 10800 | a ticket older than this gets `409 queue_timeout` (a backstop; the client's own budget ends first) |
| `GATE_HOLD_GRACE_S` | 90 | a job with no `/done` stops holding its slot this long after the service went idle (the later of its last wake and the last `/status` that said busy) |
| `GATE_HEAD_EVAL_S` | 5 | the head of the line, refused for room, is tried again at most this often (at once after a `/done` or a start/stop) |

## Rules

- Refused with `vr` (VR, a game or DaVinci Resolve runs), `busy` (the operator's switch: `run_services.sh busy on|off`), `vram`
  (free VRAM below the service's need) or `exclusive` (vidgen runs alone). A service that already runs is never refused.
  A refusal for `vram` or `exclusive` is one line in the gate's log with the need, the free memory and each service the gate runs (what it needs,
  who holds it, whether a job of it is in flight), so memory the sum does not explain is known to be held outside the gate.
  `vram` and `exclusive` do not count services that sit idle under interactive leases: the gate stops those first (ledger reason
  `evicted`). A service with a job in flight, one that works according to its own `/status`, one under a batch lease and one
  started by hand (no lease) are never evicted.
- Refused with `bench` while a power bench runs (see Bench), unless the wake carries the bench id.
- Shared line (imggen, vidgen, vidpost): see "Shared line" below. A client that sends `"queue": true` waits in arrival order instead of
  getting `vram` or `exclusive`, and instead of colliding with another bot's job inside a running service (those services take one job
  and answer 429 to a second). `vr`, `busy`, `maintenance` and `bench` are never queued, nor a refusal for room the line cannot free.
- A wake on a service that was started a moment ago answers 202 with the time left of its ready budget until the service's own
  `/healthz` answers, so a second caller never posts to a service that is still loading.
- Interactive work (a person's one-off request) stays up until `gateway gpu off` or until `GATE_IDLE_S` without activity. A job in
  flight (more wakes than `done`s on a lease, or the service's own `/status` saying it works) keeps it up; `POST /done {lease, wakes: N}`
  closes N wakes at once for a job that woke the gate N times (a chained video), and counts as one job for a batch. The immediate stops (batch
  end, release, off) also leave a service alone while its own `/status` says it works; the idle loop stops it later.
- Batch work (an agent's planned run) names its jobs or ends explicitly. When the batch ends the service stops at once, unless
  another lease holds it.
- Power: when the first service starts the gate remembers the current limit; the target is the highest profile value among the
  running services (clamped to the card's range); when the last one stops the gate restores the remembered limit, unless somebody
  else changed it meanwhile (then it leaves it and logs that). If the limit cannot be read or the restore fails, the remembered limit
  is kept and the restore is retried every tick (logged once).
- Docker start and stop, nvidia-smi and the HTTP probes never run under the state lock, so a slow `docker stop` does not stall
  other requests. Connections that stay idle are closed after `GATE_SOCKET_TIMEOUT_S`.

## Shared line

The services the bots share answer one job at a time: imggen, vidgen and vidpost take a lock that is not waited for (a second job gets
429 at once), mosher has a semaphore of 1 (429), the transcoder 2 NVENC slots and 1 AV1 slot (429), the upscaler and tts a lock that is
waited for, stt waits a little then answers 429, llm (llama.cpp `-np 2`) queues by itself. Before the line a running service was "never
refused": a second bot got 200 from the gate and then 429 from the service, and every bot retried on its own, so whoever asked first
after the slot freed won.

With `"queue": true` and a `job` id in the `/wake` body (one id per client command, 8-64 chars; `units` 1-10 is its size, a chained
video's segments) a QUEUED service (`imggen`, `vidgen`, `vidpost`; `GATE_SLOTS_<SERVICE>`, default 1) gets:

| answer | when |
|---|---|
| today's `200` / `202` with a lease | the slot is free and nobody waits, or it is this ticket's turn |
| `202 {"queued": true, "ticket", "position", "eta_s", "poll_s"}` | the slot is taken, or someone waits, or the card has no room for it yet (`vram`, `exclusive`) |
| today's `409` `vram` / `exclusive`, no ticket | the room cannot be freed by waiting: a service in the way is held by a batch lease (never evicted; the batch's own next jobs would wait behind this one), or the memory missing is not the gate's (free + every running service not under a batch is still short) |
| `409 {"why": "queue_busy"}`, no ticket | the wake also has `"try": true` (a client with another host to try) and the line is not empty or the slot is taken |
| `409 {"why": "queue_full"}` | `GATE_QUEUE_MAX` tickets wait, or `GATE_QUEUE_PER_STACK` of that stack |
| `409 {"why": "queue_timeout"}` | the ticket is older than `GATE_TICKET_MAX_S` |
| `409 {"why": "queue_off"}` | the stack's tickets were dropped by `/off` (the person turned the GPU off) |
| `404 {"why": "unknown_ticket"}` | the ticket was dropped (no poll for `GATE_TICKET_TTL_S`) or the gate restarted: wake again without it |
| `409` `vr` / `busy` / `maintenance` / `bench` | never queued: on the first wake or on any poll (the ticket is dropped) |

The client polls with the same body plus `ticket` every `poll_s` (3 s at positions 1 and 2, else 10 s) and sends `POST /cancel {"ticket"}`
when it gives up; `/off` of a stack drops its tickets (unless `"keep_queue": true`, the gateway freeing its own idle lease). A first wake
sent again for a job that already has a ticket gets that ticket. Then `POST /done {lease, wakes, job}` frees the slot.

- One line per gate, so per card: a picture and a video are ordered in the same line (they exclude each other through VRAM and the
  video model). Only the next ticket is granted, on its own poll, through the normal wake path (evictions, start, probe). A ticket not
  polled for more than twice its `poll_s` (+2 s) keeps its place but is passed over meanwhile, so a dead client does not stall the line
  for `GATE_TICKET_TTL_S`.
- Order: (rank within its stack, arrival). Round-robin between bots, first come first served within one bot: a burst of twenty
  pictures from one bot costs another bot's single job at most one job per round. A ticket's rank only falls, so nobody starves.
- A slot is held by each job id with no `/done` (all of its wakes are one job: chain segments, retries, a poll whose grant answer was lost
  never queue twice) and by each lease of an older client with wakes in flight. Either stops counting `GATE_HOLD_GRACE_S` after the
  service went idle: the later of its last wake and the last `/status` that said busy, read every tick (an unreadable one counts as
  busy), so a killed client frees the slot in about 90-100 s with no heartbeat, and a chain segment that runs for minutes keeps it. For a
  queued wake the same rule decides whether a job held by a job id still keeps a QUEUED service from an eviction; wakes of no job id and
  every other service keep the strict in-flight test (a transcoder's `/status` says idle during a large upload).
- `eta_s`: what is left of the jobs in flight (the service's own `/status` `eta_s`, else the estimate minus the time already run) +
  the jobs ahead (estimate x units) + a model load (40 / 120 / 60 s) where the line moves to a service that is not up, rounded up to
  10 s; plus 60 s when the head waits for room taken by something with no estimate. The estimate of one job: the service's `/status`
  `avg_s`, else the time measured here from grant to the service's last busy `/status` plus one tick, or to `/done` when none was seen
  (per unit, without the model load, also when the container was up with its model asleep), else the ledger's last `job_s`, else
  30 / 420 / 300 s.
- Waiting tickets keep `sleep_ok` false (`sleep_why` has `queue`), refuse a bench (`busy_jobs`) and the gate's own tasks (`services`).
  `GET /state` shows the line in counts only: `queue: {waiting, services, oldest_s}` and `jobs` / `slots` per queued service.
- Every step of the line is dict work under the state lock; docker, nvidia-smi, `/proc` and HTTP stay outside it, and a non-head poll
  never makes a docker call.
- Left out on purpose: the transcoder (two lanes and a local CPU fallback) and mosher (CPU, no `/status`); the upscaler, stt, tts and
  llm already run jobs one after another and are latency-bound. A client without `queue` (an older gateway, the router) still goes
  straight to a running service. A gate restart loses the line: each client goes back in once, at the back (a poll with no answer is sent
  again with the same ticket; a second `unknown_ticket` ends the wait).
- Next step: the broker's work queues (`aibridge/workers/WORKERS.md` §9), where the ticket becomes the message.

## llm prompt cache

With `LLM_SLOTS_DIR` set (llama.cpp >= v0.7.0), the gate saves every llm slot (`POST /slots/N?action=save`) right before it stops the
model and restores them right after the next start, before it answers the `/wake` that started it (then 200 with
`restored: {stack, tokens}` instead of 202). A 32k-token conversation costs ~3 min of prefill on a 6 GB Turing card; a restore takes
under a second. `state_dir/llm-slots.json` keeps the stack of the last lease and the token count, shown in `/state` as
`services.llm.saved`, so a router can tell a warm restart (its own conversation is in the cache) from a cold one. The files hold the
conversation in model form: folder 700, deleted after `GATE_LLM_SLOT_TTL_S`.

## External services (resolve)

| | |
|---|---|
| table | `resolve`: pseudo-port 8695 (`GATE_PORT_RESOLVE` overrides), VRAM need 2500 MB (an estimate, not a measured peak; `GATE_NEED_RESOLVE` overrides it), ready budget 120 s |
| running | a process with argv0 `/opt/resolve/bin/resolve` and `DISPLAY=:99` in its `/proc/<pid>/environ` (the private Xvfb of the MCP session) |
| service account | when the session runs as its own account (`GATE_RESOLVE_UID`), its environ is unreadable to the gate: a Resolve whose real uid is that uid counts as running instead (the account has no desktop) |
| person's Resolve | any other display (or an unreadable environ of any other uid) is a person's session and blocks with `vr`; the one on `:99` does not |
| grant | `POST /wake` on a free machine answers `202 {lease, running: false, eta_s, go: true}`: the client starts it now. The power profile is applied before the answer. A second wake while it starts joins (202, no `go`) |
| up | the gate sees the process in `/proc` and moves the run from starting to running; a grant whose process never shows up is dropped after 2x the ready budget |
| in flight | a lease with more wakes than `done`s is in flight (a job that wakes the gate several times, like a chained video with one wake per segment, sends one `/done {lease, wakes: N}` that covers them all; a count whose last wake is older than 30 minutes is expired and reset, and never added to the next job). `POST /beat {lease}` every few seconds during a long call keeps it in flight past 30 minutes. Every beat also resets the idle clock of the run and the lease (the client beats only while a call or a render runs), so a client that beats is never idle-closed; it must stop beating when it is idle to let the idle rule fire |
| close | idle, eviction, `off` and `release` never kill: they set a close request, shown in `GET /state` as `services.resolve.close` (`idle`, `evicted`, `off`, `released`) and returned by `/beat` as `{"close": reason}`. The client closes, then may `POST /down {lease}`; the gate also sees the process leave. The run ends with the reason of the request. A wake that arrives while an `idle` request is pending withdraws it at once and gets `200` (the service is in use); `evicted`, `off` and `released` are waited for |
| eviction | another wake needs the VRAM (or vidgen's exclusivity): the gate waits up to `GATE_EXT_CLOSE_WAIT_S` for the process to leave; if it stays, the waker gets the original `409` and the request is withdrawn |
| exclusivity | resolve needs VRAM, so it is exclusive with vidgen both ways and evicts idle imggen/llm like any other service |

Power: `resolve` has no measured value, so the profile file has no number for it and it does not change the limit. The bench below is
how the numbers are measured.

## Bench

Measures a power profile with nothing else on the card. Every `/bench/*` call takes only `GATE_BENCH_TOKEN` (never the stacks'
`GATE_TOKEN`; 403 `bench_disabled` while it is unset), so a stack cannot open a bench and block the others. `POST /bench/start {"stack","watts"}` answers `200 {"bench": id}` only when
no service runs with a lease of another stack, no job is in flight, no VR session or operator switch is active, and no other bench
runs; else `409` (`busy_jobs`, `vr`, `busy`, `bench`). While it runs:

- every `/wake` without `"bench": id` gets `409 {"why": "bench"}`; with the id it works (batch mode too);
- the cap is the bench's watts (clamped to the card's range; same fixed `sudo` argv, read back) and the profiles are not applied;
- `POST /bench/watts {"bench","watts"}` changes the cap; `GET /state` shows `bench: {id, watts, started}`; ledger lines carry `bench`.

`POST /bench/end {"bench"}` (or `GATE_BENCH_TTL_S`) restores the limit found before the bench and normal power logic resumes. If the
restore fails it is retried every tick. The tick also ends a running bench (and restores the limit) when a person's session or the operator's switch becomes active, even if docker is unreachable. `/bench/start` also answers `busy_jobs` when any running or starting service has no lease (for example a Resolve on `:99` left after a gate restart) or a `/wake` is in progress; each wake re-checks the bench id under the state lock. A gate restart drops the bench; the saved limit is restored when nothing runs.

## Watch fields

`GET /state` carries `sleep_ok` and `sleep_why` for a host that suspends itself: `sleep_ok` is false while any service runs or is
starting (loading its model), any lease is held, a bench is open or a ticket waits in the shared line, and `sleep_why` lists those
(`running:llm`, `starting:imggen`, `lease:llm`, `bench`, `queue`). The host's sleeper asks it before suspending; when the gate does not answer it keeps its own GPU check.

`GET /state` gives each service `last_ready_s`: the seconds from the gate's last start of it to its first `/healthz` 200 (null until one is timed;
a run the gate adopted or an external service has none). The gate asks that `/healthz` itself every `GATE_READY_POLL_S` after a start, so the
time does not depend on a second wake; a fresh gate takes the last value of the ledger. The gate only records: `ops/gpu_watch.py` is the place
to compare it with the expected stage times.

`GET /state` also carries `selfcheck` and `driver_watch`: the last results of `gpu_selfcheck.py` and `driver_watch.py` (`gpu-host/GPU_WATCH.md`), read from
`selfcheck.json` and `driver_watch.json` in `GATE_STATE_DIR` and cut down to fixed words and numbers (verdict, reason words, ages in seconds, driver
version, booleans for a pending kernel, a DKMS gap, low `/boot` space, and the security words `security`, `update_class`, `security_fix`, `unlock_upstream`: whether the installed
driver is below what NVIDIA's bulletins fix and whether an update is urgent or measure-first), and `selfcheck.unlock_drift`: the names of the
settings around the card (`gpu-host/unlocks.py`: boot parameter, DKMS build, power limits, CPU driver, EPP, governor, boost, container flags,
ComfyUI version, memory) that moved away from their expected value, from a fixed list (`UNLOCK_ITEMS`), never their detail; `[]` when none,
null when the selfcheck has no `unlocks` section. Null when never run or unreadable. The selfcheck measures inside the bench mode above,
with `GATE_BENCH_TOKEN` (it refuses to run without it).

## API

JSON in and out, `Authorization: Bearer <token>`. `GET /healthz`, `GET /state`, `POST /wake`, `/done`, `/cancel`, `/beat`, `/down`, `/release`,
`/off`, `/bench/start`, `/bench/watts`, `/bench/end`; the exact fields and status codes are in the docstring of `gate.py`. The shared
line's fields (`queue`, `job`, `units`, `ticket`, `try` on `/wake`, `job` on `/done`, `keep_queue` on `/off`, `/cancel`) are optional: a body
without them gets today's answers.

## Usage ledger

`$GATE_STATE_DIR/usage.jsonl`: one line per service run (`service`, `start`, `end`, `seconds`, `wh`, `limit_w`, per-stack job
counts and batch ids, `stop_reason`, `bench` when written during a bench, and `job_s` / `job_n` when jobs of the shared line said
`/done` in that run: seconds of one job per unit, measured from grant to the end of its work, the estimate a fresh gate starts from; `ready_s`
for a run the gate started: seconds from its start decision to the first `/healthz` 200, or `ready_miss: true` when that never came within 3 times
the service's ready budget). Energy comes from `power.draw` sampled every 10 s, split evenly among the services running
at that moment. No file names and no person data.

## Test

`python3 -I gpu-host/gate/place_control_selftest.py` for the places (fake docker, a real gate process).

`python3 -I gpu-host/gate/gate_selftest.py` (about a minute): fake `docker`, `nvidia-smi`, `sudo`, `systemctl` and `crontab` first in
PATH, fake service servers and a fake `/proc`. Nothing real is touched. `queue_unit` (in process, fake clock) and `queue_scenario` (a real
gate process) cover the shared line: slots, round-robin order, no overtaking, exclusive and vram as tickets, never-queued refusals, TTL,
cancel, chained and lost-grant jobs, a killed client, a chain segment past the grace, batch leases and outside memory (immediate
refusal), no eviction of a transcoder mid-call, `try`, `queue_off`, a passed-over dead head, the job time, caps, ETA and the ledger seed,
`/state` in counts only, and a slow head start that never stalls the other polls. `view_token_unit` / `view_token_scenario` cover the view
token (its four reads, every other GET and every POST refused, nothing changed, clashes with each other token and a place token),
`ready_s_scenario` the start timing (probe, ledger, seed, adopted run, `ready_miss`) and `unlock_drift_unit` the unlock names in `/state`.
