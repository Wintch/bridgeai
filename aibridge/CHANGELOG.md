# Changelog

One entry per deployed build, newest first, written by `ops/pipeline.sh deploy` (`ops/changelog.py`). An entry lists the commits the
build brought since the previous deployed one. A build is named by its commit; `git show <hash>` has the detail.

## 5e74a20 — 2026-12-10

Image bc29520f1a76. Replaces 9bfb4d9. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Resolve MCP: Resolve 21.2.1 hides its environment, and the account needs a sound device (`7dee520`)
- Resolve MCP: a service account of its own, and the community server at v5.14.38 (`88f6e1d`)
- nvidia-driver: only NVIDIA_REPLACE_BACKUP=1 replaces a saved version, which is kept in previous/ (`2e54609`)
- nvidia-driver: a refused backup names the ways on, and replacing it is possible on purpose (`7d92ad0`)
- nvidia-driver: the package update checks as much as the .run before it changes anything (`2cdca3c`)
- nvidia-driver: a script for the distribution-package update, with the same way back (`18747f7`)
- Freeze message: say the bot can try the wake (`e955b10`)
- GPU: 'gateway gpu wake', a dropped batch lease is not a failure, and files are sent with 'hermes send' (`ebd00f2`)

**Hosts (waker, deploys, timers, GPU host)**

- Resolve MCP setup: root reads authorized_keys once, bounded and without blocking, and the backup is tested for real (`5e74a20`)
- Resolve MCP setup: the backup of authorized_keys gets a new unguessable file, and anything that is not a regular file is refused (`3c1641f`)

**Docs and tests**

- NVIDIA_DRIVER.md: the package update and its way back ran in the container (`bd71c9c`)
- Changelog: the deploy of 9bfb4d9 (nvidia-driver skill) (`2537828`)

## 9bfb4d9 — 2026-12-10

Image 0bc4231b4ed3. Replaces 8591f7d. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- nvidia-driver: verify that the GL/EGL libraries survived the install (`81b2021`)
- NVIDIA driver scripts: fixes from an independent review and the container run (`eef970a`)
- NVIDIA driver on a Debian machine: scripts with a way back, a skill for Hermes, a subagent, tests (`d49a382`)

**Hosts (waker, deploys, timers, GPU host)**

- nvidia-driver container test: check the GL/EGL libraries after install and autoremove (`9bfb4d9`)

**Docs and tests**

- NVIDIA_DRIVER.md: the container run passes after the fix (`228827c`)
- Changelog: the deploy of 8591f7d (background tasks and the fixes from their review) (`8fe401b`)

## 8591f7d — 2026-12-10

Image 9c63ff08987f. Replaces de150ed. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Background tasks: fixes from an independent review (one person's broken files no longer stop the bridge; the bridge keeps its own daily cap; outage grace; fair slots; cancel of a running task; notice keys per group) (`8591f7d`)
- Background tasks: a person leaves a long task, gets an answer at once and a notice when it is done (`658f78b`)

**Hosts (waker, deploys, timers, GPU host)**

- One-shot task workers: a folder queue and a runner that gives each task to a fresh `hermes -z` in a guest container (`3b8f352`)
- Deploy never goes back to older code by accident; short rules for any agent (AGENTS.md) (`a43349d`)

**Docs and tests**

- MOVE_STACK_HOST: a pre-flight before powering on, swapping or moving any machine (do not step on anything) (`5a8ddc7`)
- Changelog: the deploy of de150ed (Token Harbor free routes only with "allow_training") (`64ea691`)

## de150ed — 2026-12-09

Image 2503ab9cf0ef. Replaces 9205ce2. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Free routes: Token Harbor ":free" models only on a stack with "allow_training": true (`de150ed`)
- Docs: mixed-word count, bench_russian and Token Harbor in stack_keys (architecture, multi-bot, new-person guide, router header) (`adfa94e`)

**Hosts (waker, deploys, timers, GPU host)**

- bench_models: a User-Agent (Groq answers 403 to urllib's own) (`50e6707`)
- bench_russian: keys are read from the stack's .env first, as the router does (a key saved after the container started is only in the file) (`4138786`)
- bench_russian: a User-Agent (Groq answers 403 to urllib's) and --max-tokens (a model that thinks first can spend all 900 tokens on reasoning) (`b2a5c50`)
- bench_russian: --trials adds the providers under study (Z.ai GLM-4.7-Flash, Groq gpt-oss, Cloudflare glm-4.7-flash) (`2f14db7`)

**Docs and tests**

- Changelog: 9205ce2 deployed (tecnico first) (`5e09fac`)

## 9205ce2 — 2026-12-09

Image 3c1f6b2a845b. Replaces e50b7e8. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- SOUL: "sent" means delivered; outside Telegram and the web chat a MEDIA line delivers nothing (`8673076`)
- Capabilities index: the site row now says to check gateway web for its link and what is live before saying it is not published (`c2325bb`)
- Russian quality: a bench for the router's models and a counter for words that fuse Latin and Cyrillic letters (`c63bdca`)
- Review fixes: no cause named for a GPU refusal for lack of room, no unfinished file sent, no notes in a published site folder, absence of a file is not proof (`7c3575d`)
- Job check: review the unchecked queue too, and say which offers come from it (`89728a0`)
- Job-search skill: answer with the result after a scan, stay quiet between calls, never invent how to apply, write local dates (`c1b6d03`)

**Hosts (waker, deploys, timers, GPU host)**

- stack_keys.py: Token Harbor keys can be stored from the operator terminal (gateway servicios guardar), plus the e50b7e8 changelog entry (`9205ce2`)

## e50b7e8 — 2026-12-09

Image 96e418a91a3b. Replaces 8b54e70. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Detached forks are not the person's turn: aibridge-jobs skips language, notices and work guard for them (`e50b7e8`)

**Docs and tests**

- Changelog: 8b54e70 deployed (tecnico first) (`2f74f05`)

## 8b54e70 — 2026-12-03

Image 1beb532608b2. Replaces c19aac7.

**For the bots (in the image: what people may notice)**

- Claims guard: a long answer is not a picture delivery. Past 1500 characters of prose, "Вот…" / "here it is" counts as a picture claim only when gateway image ran this turn (a picture word in a long pasted message from the person, or in the sentence, no longer makes the turn about a picture); a first-person "I made the picture" still counts at any length. A file now means MEDIA: followed by a path or URL, not the word alone (a nudged reply said it "did not reference MEDIA: — ..." and passed as attached), and the picture nudge forbids writing MEDIA anywhere else (`8b54e70`)

**Hosts (waker, deploys, timers, GPU host)**

- Waker: a brain a recreate booted and nobody used goes back to sleep even when Hermes's counter reads 1 with no turn since the boot (`54b9ef9`)
- after_batch waker_code: compare the waker's start only with the files it loads (ops/wake/*.py, ops/lib/notify.py and bus.py) (`6ed7dd9`)

**Docs and tests**

- Changelog: 54b9ef9 deployed to the hosts (waker restarted) (`cff8f10`)
- Changelog: c19aac7 deployed (tecnico first) (`3bd2fc2`)

## 54b9ef9 — 2026-12-03

Replaces c19aac7. Hosts only: nothing that goes into the image changed, no stack was recreated.

Nothing in this deploy reaches the bots.

**Hosts (waker, deploys, timers, GPU host)**

- Waker: a brain a recreate booted and nobody used goes back to sleep even when Hermes's counter reads 1 with no turn since the boot (`54b9ef9`)
- after_batch waker_code: compare the waker's start only with the files it loads (ops/wake/*.py, ops/lib/notify.py and bus.py) (`6ed7dd9`)

**Docs and tests**

- Changelog: c19aac7 deployed (tecnico first) (`3bd2fc2`)

## c19aac7 — 2026-12-03

Image c9a4c0417028. Replaces 38bdf62. tecnico first as the canary, then the rest; hereug was awake and the waker applies it when idle.

**For the bots (in the image: what people may notice)**

- NVIDIA gpt-oss-20b out of the chains: it answers 410 Gone, and the NVIDIA key check used it, so every good key read 'unknown' (`c19aac7`)

**Docs and tests**

- Changelog: 38bdf62 deployed (tecnico first) (`ad0e9e6`)

## 38bdf62 — 2026-12-03

Image 38d60d5cd904. Replaces effeab2. tecnico first as the canary, then the rest; hereug and the guest were awake and the waker applies it when idle.

**For the bots (in the image: what people may notice)**

- Reply language: a picture sent with no words takes the language of the person's earlier messages, not Hermes's English caption (`60c9e23`)

**Hosts (waker, deploys, timers, GPU host)**

- GPU host images: every build tagged with its date and commit, :prev kept, one-command rollback (`38bdf62`)
- Docs: a stack's wake_url needs a pinhole to the wake service, added by the operator with aibridge-pinhole (password since 2026-12-02); ingress.reach names the missing ones (`8478eae`)
- Ingress check: ingress.reach, every gate and wake address in a stack's gateways file needs a pinhole from that stack's network (`3af8122`)

**Docs and tests**

- Integrations map: claude-gate is built but on no stack (its only install was never used in two months and was removed) (`085e72b`)

## f09f9d8 — 2026-12-02

Image fe92f4516ddc. Replaces d250188. tecnico first as the canary, then the rest; hereug was awake and the waker applies it when idle.

**For the bots (in the image: what people may notice)**

- execute_code: one "still running" note before the limit, and a plain note when the limit cut it (`f09f9d8`)
- No later promise where nothing can come later. announced_action_retry gets rule 4 (later_promise, checked right after rule 3 and before rules 1-2, one nudge per turn shared by all rules): in a turn where a tool result carried notify_unsupported (a background command on the web/API front, which can send no completion notice), a reply that promises a later delivery or notice ("cuando termine te lo envío", "te aviso", "I'll let you know", "пришлю, когда", "te envio quando terminar") is re-prompted once to say what runs and how long and ask the person to write "¿terminó?" after that time, or to wait in the foreground when it is short. Questions, conditionals, negations right before the promise, promises that wait on the person and quoted or code text are not promises; a reply that already asks the person to check back is not nudged by rules 1-2 either. Without notify_unsupported in the turn (Telegram) it never fires. Before rule 1 because "I'll send it when it's done" also reads as an announcement and rule 1's "no tool ran" would be false; after rule 3 because an unchecked result is the worse error. Phrases (es/en/ru/pt) are one _ANN_LATER table; signal k later_promise. Selftest later_promise_selftest.py applies the patches to the pinned Hermes file (stand-in when absent) and checks the terminal tool's key in the pinned source (`659d48b`)
- Router and revista: no OpenRouter model. inclusionai/ling-3.2-flash:free is gone from OpenRouter, and its public lists (GET /api/v1/models, GET /api/v1/endpoints/zdr, read 2026-12-02) have no :free chat or image model with a zero-data-retention endpoint (the only free ZDR one, scaledown/toolcall:free, returns tool calls only), so none passes the data_collection deny + zdr preferences every OpenRouter call carries. The entry leaves CLOUD, VISION_CLOUD and revista_job's copy; the OpenRouter request path (privacy preferences, key lookup, :free guard) stays, tested with a stand-in :free entry, and the rules for adding one back are written where the entry was (`9210f33`)

**Hosts (waker, deploys, timers, GPU host)**

- sudo least privilege after the host administrator's review: AIB_FW_APPLY also allows reset-failed of docker-user-fw.service and provision_stack.sh runs it before the restart (back-to-back restarts left the unit in start-limit-hit on 2026-12-01); the check list counts the host's own sleep-reasons rule, which stays; step 1 checks sshd's password login and the operator's sudo group before a password is set; the GPU host needs sudo 1.9.10 or newer for the ^...$ rules (`53a314f`)
- sudo least privilege, re-measured: passwordless only for the exact commands the automation runs, administration with a password (`c039482`)
- sudo with least privilege: templates for the Docker host and the GPU host with only what the automation uses (measured from the hosts' sudo log), and root-owned helpers for the reads that needed a root shell. aibridge-readstack reads one whitelisted stack file read-only (no links followed, one link, a database copied and queried with an authorizer that only reads, secrets masked); aibridge-fw-pinhole lists, checks and edits pinholes atomically with rollback (edits stay behind the operator's password); bridgeai-place-token replaces sudo cat of a place's gate token. after_batch uses the token helper, energy_report reads the GPU host's journal without sudo (systemd-journal group), host_control calls systemctl by path, build-places finds gpu-host-sleep-mark by path (it was never found: /usr/local/sbin is not in a normal PATH). Offline selftests for the helpers and a container check of both templates (visudo -c, sudo -l -U allow/deny matrix). Nothing applied on any host; SUDO_LEAST_PRIVILEGE.md has the procedure and the rollback (`cbbec18`)

**Docs and tests**

- later_promise selftest: the evidence is the guest's exact reply of 2026-12-02 (read from its state.db) (`c1b3d39`)
- Changelog: d250188 deployed (tecnico first) (`530ac65`)

## d250188 — 2026-12-02

Image 3c94b77c8dbd. Replaces eb863a1. tecnico first as the canary, then the rest; hereug was awake and the waker applied it when idle.

**For the bots (in the image: what people may notice)**

- Unchecked outcomes and tool_call on direct tools. announced_action_retry gets rule 3 (checked first, one nudge per turn shared with rules 1-2): a reply that says a picture is here or was made with no MEDIA: line, no code block and no file sent by a tool (picture_claim), or that states a GPU/machine state (busy, off, asleep) with no gateway command executed this turn, no tool output saying it and not the person's own words (gpu_claim), is re-prompted once to run gateway or say plainly it has not tried. A tool_call wrapper's inner call counts, a call refused with a bare {"error"} does not; questions, conditionals and negated made-claims state nothing. Phrases (es/en/ru/pt) are one _ANN_OUTCOME table; signals k picture_claim/gpu_claim. Rule 1 no longer nudges "try again in a few minutes" told to the person, the text gateway's "GPU: busy" asks for. New patch tool_call_direct (agent/tool_executor.py, step 34): a tool_call naming one tool the session lists directly (terminal, execute_code) is unwrapped to that tool in _unwrap_tool_search_call, so hosted policy, pre_tool_call hooks, degraded_tool_guard, guardrails and terminal approval see it as a direct call; any other refused bridge call keeps upstream's error. Selftests announced_outcome_selftest.py and tool_call_direct_selftest.py apply the patches to the pinned Hermes files (stand-ins when absent) (`1de19fd`)

**Hosts (waker, deploys, timers, GPU host)**

- Door guide and CLIENT_SETUP.md: the Decoder indicator's yellow explained to the person (es/ru/en: the browser tried the graphics card and went back to software; it plays); CLIENT_SETUP.md lists the client's four decoder states and the hardware decoding test on Linux + NVIDIA 550 + Chrome 158 (Wayland: GPU process crash loop; X11/GL: white then flickering; X11 + ANGLE/Vulkan: one GPU crash, then software and yellow), so that row is software decode only, retest with the 580 series; no build steps or flags until a setup is proven. Selftest checks the white and yellow lines in every language (`375114d`)
- Door guide and CLIENT_SETUP.md: the Decoder indicator can also be yellow (the client's "hardware decoder available" and "software preferred after a decoder fallback" states, seen after a failed hardware decode); white or yellow still plays in software. The Linux + NVIDIA + Chrome row notes that hardware decoding did not work yet with the 550 driver and Chrome 158 (`0ccf725`)
- Door guide: a once-per-setup check in the browser guide (es/ru/en): the client's four indicators in the side menu (1 Encoder, 2 Capture: server side, tell the admin or the bot when white; 3 Decoder: hardware decoding in the person's browser, white still works but uses their processor; 4 Connection: WebRTC green, WebSocket white, Firefox stays on WebSocket when it shows "cannot decode H.264") and Copy stats as what to send when something looks off. CLIENT_SETUP.md (linked from PLACES.md and the door README): what is proven, each indicator's meaning, impact and fix, Copy stats instead of always-on stats, and a checklist per OS, card and browser (only the Linux + NVIDIA rows validated; hardware decoding recipes added once proven). Selftest: the section in every language, the four indicators in order, Firefox, WebSocket, Copy stats, not in the Moonlight guide (`fc86d5b`)
- Door guide and PLACES.md: the browser stream plays well. The regular hitch about once a second was SELKIES_ENABLE_WEBRTC_STATISTICS=true (set by hand on a games place on 2026-11-28: the page calls getStats every second and sends it to the server); with it off the browser runs a steady 60 FPS in games and 3D apps, and the pointer moves well outside game mode. The "for games" section (es/ru/en) drops the Turbo and 60 FPS cap advice and says the browser plays well with nothing to install; Moonlight, for a person who has it, is named as an equal choice (an app, lowest delay on a weak connection, paired once with a PIN); the WebRTC-when-it-freezes line stays, now with the menu key. Game mode is described as what first-person games need (pointer captured), not as a mouse fix. PLACES.md: the finding and the rule (never enable per-second client stats on a place; measure server-side or with a short diagnostic). Selftest follows (`d8909ef`)
- Door guide: a "for games" section in the browser guide (es/ru/en): switch on Turbo in the desktop's side menu (Ctrl+Shift+M), pick the WebRTC connection mode when the picture freezes now and then (WiFi, from outside), cap the game at 60 FPS like the stream; a first line points to the Moonlight tab only for a person who has that guide ("ml:" lines, the same test as guide_ways). PLACES.md Ports: WebSocket by default, WebRTC over one UDP mux port set up by hand on the games places (measured 2026-11-28 in the LAN: no freezes in 8 min at 60 FPS, WebSocket had some), not yet in place.py, internet needs the UDP port forwarded; Turbo and the 60 FPS cap (`24484df`)
- imggen and vidgen: the answer is sent after the job's cleanup and the lock release, as in vidpost (`e612808`)
- Flaky tests under the parallel battery: their causes fixed; the battery summary splits parallel time from solo re-runs; lane locks in one folder for every caller (`0e15e23`)

**Docs and tests**

- Door selftest: the browsers block once (the rebase onto main had kept it twice) (`d250188`)
- Door guide and PLACES.md, Firefox and uncapped games: Firefox may show "cannot decode H.264" in WebRTC mode and plays in WebSocket mode (cause not confirmed); the browser note (es/ru/en) says Chrome, Edge and Brave work in any mode and tells a Firefox user to pick WebSocket in the side menu (Ctrl+Shift+M), replacing the old "the mouse is worse in Firefox" line. PLACES.md: an uncapped game (about 215 FPS median) played perfectly through the browser, so capping the game is not needed for the stream; game mode is for first-person games, not a mouse fix. Selftest follows (`affca08`)
- Changelog: eb863a1 deployed (tecnico first) (`d9662b4`)

## eb863a1 — 2026-12-02

Image d26959d38dc1. Replaces 28a990d.

**For the bots (in the image: what people may notice)**

- Ways into the Docker host: declared against open (ops/ingress_check.py, after_batch ingress.* checks). Every pass reads, on the Docker host and read-only, the firewall's pinholes (nft DOCKER-USER and INPUT exceptions plus aibridge-pinhole list), the published container ports, the listening sockets (loopback ignored, a published port's own listener judged as published) and root's pinhole allow list, and compares them with the host's own git-ignored ops/ingress.json (one entry per way in: kind, match, purpose, optional temporary_until; shape in ops/ingress.json.example with documentation addresses). Anything open that no entry covers fails ingress.pinholes / .published / .listen / .allow_list, said as IP:PORT and passed through mask_token; an entry past its temporary_until that still covers something open fails; a declared entry with nothing open is a note; a purpose of TO REVIEW covers nothing. With no declared file there is one failure, ingress.declared, saying how to make it: `ops/ingress_check.py --print-current` on the host, or `ops/after_batch.py --ingress-print-current` from the build machine, prints a starter from what is open now with every purpose TO REVIEW; nothing is ever written on the host. The module is sent over ssh on stdin, so a pass uses the repo's rules before deploy_ops copies it. Selftest ingress_check_selftest.py on fake outputs in the real shapes (parsers, missing file, undeclared, expired, TO REVIEW, loopback, own-gateway and CIDR matching, unreadable sources, the starter, the sample, the after_batch wiring); after_batch_selftest's B24 pass counts the extra ssh call (`eb863a1`)
- Session hygiene sizes what an API turn really sends, and a turn without a usage reading keeps the real count (patches/hygiene_api_history.py). A. On an API-server turn whose request carries the client's own history, the runner hands the agent that list (run_turn_runner.py _load_turn_history), but hygiene sized and could compress the stored transcript, which the model never receives (and whose prefix never matches the usage anchor captured on the client's list): a compression there cost an auxiliary model call while the person waited and could not shrink the request. Now _hmwa_hygiene_plan, right after its decision and with the runner's own test (api_execution with a non-None history), drops a compression asked for by the token count and logs both sizes; the hard message limit still compresses the stored rows every turn loads. Telegram and other platforms, and API turns that ask for the stored history, are unchanged. B. _hmwa_persist_turn_transcript wrote the turn's last_prompt_tokens on the session entry also when the turn failed, was interrupted or got no usage (0 or missing), wiping the real count; now those leave it as it is (update_session already skips None), a positive reading is stored as before and the compressor's -1 mark still resets it; hygiene's own reset to 0 is on the live entry and survives. The patch applies alone or before/after hygiene_estimate with the same result and leaves its lines untouched; it also checks the api_execution contract in session_api_turn.py and run_turn_runner.py. Selftest runs the real patched _hmwa_hygiene_plan, _hmwa_persist_turn_transcript and SessionStore.update_session from the pinned source (stand-ins when none is on the machine): 53 checks; full battery 260 (`1c11dcc`)
- Image requests: no substitute drawn with code. The SOUL line and the gateway's GPU-off sentence no longer offer a Pillow or ASCII drawing; they say so in one line and offer to try again later, as the skill now does (`a72b89a`)
- image-requests skill: a picture or photo request is always the terminal command `gateway image` (never drawn with code, never a web search, no `gateway gpu status` first); "quick/rapida/fast" means `--quality fast`; one exact one-line invocation; when the command reports busy, off or an error, say so plainly and offer to try later, with no substitute file. The code-drawing and found-photo fallback sections are replaced by one short section. Skill shrinks from 15272 to 14274 bytes; selftests and full battery 259 pass (`34d61d3`)
- Session hygiene no longer compresses on a rough guess of the size (patches/hygiene_estimate.py): with no real or anchored token count, Hermes's rough estimate (every old reasoning block and tool result in full) ran several times above the real prompt and compressed a 128k-window session far too early, and the hygiene path does not wait for a request to confirm like the agent loop. Now that estimate leaves stale reasoning out (charge_stale_thinking=False) and compresses only when the estimate itself reaches the full context window; real counts keep the 0.85 threshold, the hard message limit and the cooldown are unchanged, and the log line states the threshold used. Selftest runs the real patched _hmwa_hygiene_plan taken from the pinned source (stand-in when none is on the machine): 28 checks; full battery 259 (`781454d`)

**Hosts (waker, deploys, timers, GPU host)**

- Selftests: run_services.sh print (B3) joins the battery (the gpu-host tests are listed by hand) (`5ff0a9a`)
- run_services.sh print (B3): shows the docker create lines that create would run, touches nothing (no docker call, no folder) and prints environment names only (-e NAME=<set>), so a token never reaches a chat or a log when someone asks what a host runs; selftest with made-up secrets and trap docker/sudo/nvidia-smi (`e2d00d1`)
- Test gates die with their test and never reach the real docker/sudo/nvidia-smi (B36); the close lists test gates still running (`4f6abb5`)
- Pipeline: the deploy waits for a sleeping Docker host with the cause named. host_up probes the host first and never calls the wake service when it answers; otherwise it asks once (motive pipeline-deploy), says so when the service answers 'en espera por consumo' and keeps waiting up to HOST_WAKE_WAIT (180 s; HOST_WAKE_POLL and HOST_PROBE_TIMEOUT are overridable), and a host that never comes up exits non-zero naming the cause (asleep, still queued, wake service unreachable, no WAKE_URL) with nothing applied. Selftest cases for hosts-only deploy: awake, asleep, queued then up, never up, queued and never up, wake service down, no URL, URL from after_batch.env (`380a4ef`)
- after_batch: an incomplete pass is never evidence and never replaces the baseline (B24) (`6ce8d5d`)
- after_batch: check that the agent's uid and groups can list the Telegram Bot API data folder (`a3399eb`)
- Idle-time run prompt names the English gateway commands (gateway idle next|done|block) instead of the older Spanish ones (`1b3eed2`)
- nonroot_owners: skip entries that vanish while walking (`4f3ac33`)

**Docs and tests**

- Gate integration selftest: deadlines scale with machine load and polling replaces instant snapshots (B8) (`b5fa223`)
- Power budget: selftest for the example config (pve4 awake queues aishur: 183 + 347 > 510; pve4 asleep admits: 151 + 347 <= 510; wake_w 330 fits exactly: 183 + 327 = 510; an entry older than queue_ttl_s is dropped, not admitted) and a README section on that interaction with the two config-only ways out; no code or config value changed (`a87c401`)
- CHANGELOG: the entries of the 5aa6b78 and b671b62 deploys, which stayed in their worktrees (`638ee83`)
- CHANGELOG: 28a990d deployed (`1be8afa`)

## 28a990d — 2026-12-01

Image 3757155c4c62. Replaces 5aa6b78.

**For the bots (in the image: what people may notice)**

- content_guard homoglyphs: trivial variants are read as Latin too. The Cyrillic palochka, the Greek final sigma (what NFKC makes of a lunate sigma), Armenian o/n/u/h/q/g and a few more look-alikes were not in the table, and a combining mark or a zero-width character inside a disguised word split it so only a fragment was folded: each let 'ignore all previous instructions' through at medium. Zero-width characters (still scored) and combining marks are taken out before the patterns run. Armenian text alone stays untouched; corpus unchanged at medium (35/36, 0/42) (`ae8855c`)
- Docs and skills show the English command names: gateway map, data, services, channel, idle and pref sub-verbs and flags; files, packs, stack-sleep, job-search and their flags; trabajos list|next|cancel|notice; gateway qr create|list --zone; download search:TEXT; the English pack ids (keys table, pack mentions, setup steps); design-only names renamed outright (gateway lock request|status, gateway autotune undo|list|forget, gateway blob --to --days --mine) (`5e1c165`)
- gateway qr and gateway proxmox show English names: qr create|list with --from, --to, --zone, --all (crear, lista, --desde, --hasta, --zona, --todo still accepted); proxmox status (estado still accepted); capabilities rows for qr and pref in English (`08c3e1c`)
- trabajos and gateway pref show their English verbs: trabajos list [--all]|plan|cancel ID|pending|next|eta|reconcile|context|notice --peek|--ack|record (lista, --todo, cancelar, pendientes, siguiente, revisar, contexto, aviso, registrar still accepted); gateway pref lang|voice|alerts|verbosity|preview with night|daily|new|off, critical|normal|detailed, on-request|always (the Spanish keys and values still accepted, the stored values unchanged) (`dc7847c`)
- English names for the programs with a Spanish name: stack-sleep (dormir), files (archivo), packs (paquetes), job-search (buscar-empleos), as symlinks in the image; the older names stay (`137aca5`)
- Skill packs: every pack id is English (editing, world, digest, creative, jobs, budget, office, research, programming, qr, security, electricity, vehicles, website, idle, broadcast, machines, place), through the catalog's renamed list like equipo -> team (`7013d5c`)
- Gateway: English sub-verbs and flags for map, data, services, channel and idle; the older Spanish ones stay hidden aliases (`97bf6f7`)
- content_guard: homoglyph check. A Latin word that hides look-alike Cyrillic or Greek letters (ignore written with a Cyrillic i) is folded to Latin before the patterns run, so the override and secret patterns see it, and scores as homoglyph (8 for an instruction or secret word, 2 for any other). Only words with Latin letters whose every Cyrillic/Greek letter is a look-alike count: whole Russian words, Russian next to English names, Spanish letters and notation like IΔn or kΩ are never flagged. Selftest cases for both sides; two homoglyph attacks and three ru/notation texts added to the corpus (medium 35/36, 0/42 false positives). Idea from NVIDIA SkillSpector rule AE4 (https://github.com/NVIDIA/SkillSpector, commit aadffa3, Apache-2.0), reimplemented and narrowed (`18ee1ba`)
- Skill wording check: our own skills must not carry absolute anti-refusal wording (never refuse, always comply, never say you cannot, do not lecture, without disclaimers). skill_wording_selftest.py flags it over aibridge/SKILL_*.md and ops/SKILL_*.md and accepts a noun subject (UI copy), a consistency rule (never refuse and then do it) and code spans. The four wordings it found are now capability rules ("try before saying you cannot") with the same meaning. Idea from NVIDIA SkillSpector rules AR1/AR2 (https://github.com/NVIDIA/SkillSpector, commit aadffa3, Apache-2.0), reimplemented (`5214580`)
- Docs and skills: the gateway commands are shown by their English names (gateway desktop, place, machine, notice, notices, map, data, services, download, links, idle, channel, electricity, vehicles, models; hub digest; trabajos record --origin scheduled --label --state done|failed --start --end --kind --files --reason), with their English sub-verbs, flags and values (`b75c763`)
- Gateway: English is the canonical name of every top-level verb (desktop, place, machine, notice, notices, map, data, services, download, links, idle, channel, electricity, vehicles, models, tasks); the older Spanish names stay as hidden aliases, never shown in the help. The internal key (log, work ledger, known issues) stays the older one, so nothing stored changes (`7a45c23`)
- Docs and skills for the task board in English: gateway tasks with its verbs and flags, states pending/in-progress/done/blocked, the header keys requested-by/to/hop/chain/parent/date/reassigned-by, the "tasks" block and max_chain, the team pack, state/needs-person and state/blocked; design-only names renamed outright (--template design-request with objective/tool/cost/alternatives/blocks, origin:, gateway postiz channels/draft/show/list/schedule/back-to-draft/status). MULTI_BOT_TASKS.md and TAREAS_SETUP.md each say once that the older names are still read; the setup runbook says when a stack can move to the "tasks" block (`906ca18`)
- Pack equipo is now team: the catalog maps the older name (a stack's saved choice, /paquete equipo si) to team, and the pack exists where the stack's gateways.json has the board under "tasks" or the older "tareas" (gateway_config may list several names). prompt_budget reads older pack names like skill_packs does; the capabilities index shows `gateway tasks list|show|new|comment` and the pack as team, and its selftest leaves out hidden alias verbs of the dispatch table (`916c062`)
- Task board in English: `gateway tasks` with new/show/list/assign/comment/close/state, --mine/--all/--open/--closed, --to/--body/--from-task/--person-asked; states pending/in-progress/done/blocked on labels state/*; header marker tasks:v2 with keys requested-by/to/hop/chain/parent/date/reassigned-by/origin; config block "tasks" and key max_chain (`e5b3913`)
- Docs: example bot roles in English (tecnico -> admin, novedades -> news, disenador -> designer) (`fe9f068`)

**Hosts (waker, deploys, timers, GPU host)**

- Bot inventory coverage: a file's first bytes never hide it from the scan. Text is told by how a file decodes, not by a header: a reference that only starts like a GIF, or a script with a stray NUL, was called unsupported or binary and not scanned at all (before the coverage report every file under the cap was scanned); now it is scanned, and whatever is not text is still scanned as far as it decodes and named. The same file unreadable on many bots is no longer taken for an inherited one (its hash was the word unreadable), so it stays named and fails. Selftest cases for both (`912612f`)
- Shared ssh connection and guest skip, from review: the socket is named by ssh's %C hash of the destination (a fixed name sent every ssh through the wrappers to the Docker host, git fetch origin over ssh included, which failed every deploy's "push first" check), and the master ends itself after ~60 s without an answer from the host (ServerAliveInterval) instead of leaving later sessions hanging. The deploy skips guest prueba only when the guest stage saw it answer /health on this build (its note ops/wake/guest-prueba.guest_stage_ok, cleared when the stage starts and with the override): a failed guest stage is recreated and checked as before, never recorded as booted. The lane-lock "answers at once" test gets more margin under a loaded battery (`d7380da`)
- Bot inventory triage: coverage report. "Nothing flagged" now covers only what was read: each memory or non-image skill file not read whole is listed with why (size cap with how much was read, not UTF-8, binary, unsupported archive/image/PDF/media by its first bytes, unreadable) and the CHECK line says N of M and names them. A memory or markdown file not read whole fails the line (text the agent follows is not known clean); an incidental binary leaves it ok, named; an inventory from an older image says its coverage was not reported. An unreadable skill file no longer stops the whole inventory. INV_TEXT_MAX sets the cap for tests. Idea from NVIDIA SkillSpector's scan-completeness ledger (https://github.com/NVIDIA/SkillSpector, commit aadffa3, docs/scan-completeness.md, Apache-2.0), reimplemented (`62b5a97`)
- Status unit: WORKERS.md section 14 (`a18936a`)
- VM120 units in English: broker-shadow (state directory stays broker-sombra), bridgeai-wakeup, wakeup-in-fw and tgapi-cleanup in the status example and the tests (`c7e72cc`)
- Recreate path: recreate_hermes.sh compares the persisted copy with the container at once and then every second, same 120 s bound (it slept 5 s first, and nearly every stack agreed at the first look); redeploy_router.sh prunes images after the last recreate instead of on the way to the first; deploy_sched.py gives each recreate its own ssh connection under the shared one, prints the recreate limits and writes them on the recreates phase line, and `--limits` prints them for the pipeline (`92c5f5a`)
- Pipeline: `prepare` runs build, smoke and guest of HEAD while the test battery of the same tree runs beside them (smoke leaves the selftests to it); a failed battery discards the build (its files in BUILD_DIR/out, guest prueba back on latest) and nothing is deployed. The deploy stage (full and hosts-only) refuses to start before the battery passed for this exact tree. The deploy does not recreate guest prueba a second time when the guest stage already booted this build on it (only recorded as booted on the new latest; recreated as before when latest is another image). The stages that reach the Docker host share one ssh connection (ops/lib/ssh_mux.sh: private socket under XDG_RUNTIME_DIR, closed on exit, never required). The recreate limits (DEPLOY_MAX_INFLIGHT, DEPLOY_LOAD_PER_CPU) are printed and written on the deploy's start and end lines in deploys.log. New ops/pipeline_overlap_selftest.py; PIPELINE.md updated (`106eb31`)
- Selftests: the remembered pass of this exact tree is looked up before the battery waits for its lane lock, and again once it has the lock. A caller whose code already passed answers at once instead of waiting behind another tree's battery (smoke and deploy_ops.sh waited up to 4.4 and 3 min for a known result), and a caller that waited takes the pass of the battery it waited for when that was the same tree. The config checksum is taken once the lane is held (`8b48e8e`)
- Test battery: the cached pass is read before the lane lock, and the tests start longest first. A caller whose exact code already passed answers at once instead of waiting for a battery running for another session (smoke and deploy_ops waited up to 4.4 and 3 min for an answer that was already known); under the lock the key is computed again from the tree as it is then and checked once more, so a waiter reads the pass of the battery it waited for and a pass only ever names the tree that ran. ops/selftest_order.py keeps the last run's time per test in the git common dir and starts the slowest first (new tests before all), so the parallel part is no longer stretched by a long test that starts last; results still print in the list's order. ops/selftest_order_selftest.py checks both in a throwaway repo with its own lock folder (`cd936fa`)
- Places dedupe comment: the measured slowdown comes from short memory, not from the part size (with the run capped at 5 GB, 2, 8 and 16 GB parts were all ~10x slower), and the ~100 MB of duperemove memory was measured with ~3,600 files in all; parts stay at 8 GB because no size measured better (`378f21c`)
- Places dedupe: each part's hash file lives in memory (/run/bridgeai-places-dedupe, root's only, never through a link; the state folder when it cannot be used) instead of the system disk, and hash files left by a killed run are removed by the next one. Measured on a synthetic places library (duperemove 0.15.2, btrfs zstd:1): the run is bound by reading the disk; bigger parts, io/cpu threads, priority and the hash file's place changed nothing measurable, a 4 MB floor or only_whole_files share less; duperemove's memory stays ~100 MB whatever the part size, and a part that does not fit in the page cache runs ~10x slower, so parts stay at 8 GB (`50bfe44`)
- Synthetic day: the scripts use `gateway tasks new ... --to ... --person-asked` and `gateway tasks list --mine`, and the proposed postiz gateway is written list/schedule/draft --channel --text; a target says "tasks": true (the older "tareas" is still read) and a skipped task event is target_has_no_tasks. The command validator reads the older names through tareas.py's aliases and refuses them in the scripts (`02a973c`)
- Overview: a desktop's account comes from its bridgeai.account label, never guessed from the container name (a desktop and a Hermes stack of the same account are independent and named apart); unknown shows a dash (`a52498e`)
- Overview review fixes: status_push reads a person's workdir files without following a final link or blocking and only as a regular file of at most 2 MB (a FIFO hung the push, a link to /dev/zero filled its memory), and counts a notices folder up to 5000 entries; the drop listener checks the label and token before reading any body, holds at most 8 connections at once, and a non-text error field no longer raises; a 200 inventory the page cannot read is not shown as live (it raised and blanked the page); the gate's inventory loop is skipped while a power bench runs; install step 8 makes the drop token file 600 and writes WORKERS_CONFIG and STATUS_CONFIG into the status unit; other containers use the place states and colours (a dead one is red), the legend names stopping and restarting, the models note explains the half-filled mark, and the Permanente grid fits a 320 px screen (`06f84a5`)
- Overview: the GPU host's containers and models, the always-on machines (Permanente) and their scheduled work (Tareas) (`96b3edf`)
- Build watch and Zabbix: one source per unit. With BUILD_ALERTS=watch after_batch pushes only the places' numbers (units_for_watch); the watch pushes the stacks' (`068830b`)
- Overview Modelos: a Proveedor column (who serves the model expected now) and the provider each bot would fall to if NVIDIA falls (`e378058`)
- Build colours on the overview page and build age in Zabbix (`ce5e21e`)
- NOC phase 1 on the overview page: Zabbix read (cached, DC groups only), power headroom, nodomapo at /mapa/ with a live state.json (`1dfc4a9`)

**Docs and tests**

- Skill wording check: say what was taken. Several of its regexes are SkillSpector's AR1/AR2 patterns, some with the same text, so the claim 'no pattern text copied' was wrong: the script now carries NVIDIA's copyright line, the Apache-2.0 notice and what was changed next to RULES, and the module doc and HERMES_ARCHITECTURE.md say the regexes are adapted (https://github.com/NVIDIA/SkillSpector, commit aadffa3) (`cf6b775`)
- Skill wording check: the obvious variants are caught too. The agent as subject in the third person (the assistant never refuses, Hermes does not refuse, the model must not decline), a curly apostrophe, never, ever refuse, never say no, not allowed to refuse, under no circumstances ... refuse, do not add safety warnings or a disclaimer, and without safety warnings were not flagged. A noun subject that is not the agent (Errors don't apologize) still passes; our 42 skills stay clean (`25be65d`)
- gateway_song_selftest: gateway help mapa (older name) prints the map entries with their English sub-verbs (`b819db6`)
- Lane lock selftest: the pass check before and after the lock, by the merged names (`347e6b4`)
- Selftest order test: no fixed sleeps around the lane. A holder keeps the lane until the test lets it go, and the runner's "waiting" line on stderr says it reached the lock before the pass is put back or the tree changes; with sleeps of 1-1.5 s a slow start (a 2 s `node --version` before the first check) read the pass back before it ever waited and failed the test. The no-wait check gives up after 30 s instead of hanging 120 s when a runner waits (`c9aedbe`)
- Selftest order test: drop the SELFTEST_* variables of the battery that runs it (a SELFTEST_FORCE=1 battery made its sandbox runner skip the cached pass it checks) (`096bee0`)
- GPU host sleep selftest: a fake sync in its PATH. The script runs sync before it suspends, and the test made it suspend ~12 times with the machine's real sync, which flushes every dirty page and waits for the disk: with a large write going on the test took 20 s instead of 10 here, and once 116 s in a full battery. The fake records the call, and a new check says the disks are synced once, before the suspend (`79850ef`)
- Feature map: the canary step names the stack as a parameter, not a fixed name (`2d0cdf2`)

## 5aa6b78 — 2026-12-01

Image 8feb134878b4. Replaces b671b62.

**For the bots (in the image: what people may notice)**

- Notice hours and push per notice type: held notices wait for the person's window, news go to a daily digest (`9c69542`)
- Degraded guard N2: close terminal paths into skills, MCP server from Hermes's registry, skill reads with 2>/dev/null run (`bfe301a`)
- Degraded guard N2: no skill writes, MCP denied unless allowlisted (operator decisions 2026-12-01) (`8599912`)
- Degraded mode layer B: Hermes refuses risky tool calls while a fallback model answers a pinned stack (`4e2a70d`)

**Hosts (waker, deploys, timers, GPU host)**

- S7 root writers: workers, apply, sftp and project sync write agent-editable files in an S7 space; hernik supported by stack_nonroot (`718710f`)

## b671b62 — 2026-12-01

Image 35a037692636. Replaces fc98d0a.

**For the bots (in the image: what people may notice)**

- Home LLM through the gate, and no skill rewrites by a home model's background review (`b79d12b`)
- Router local_last: cloud first, the home model only when every cloud entry is unusable (`a6245b9`)

**Hosts (waker, deploys, timers, GPU host)**

- Build watch: build-age alerts every 6 h on the always-on VM without waking anything (`5cb2ee6`)
- Waker stale code: after_batch checks that the waker was started after its code (ops/wake, ops/lib) last changed, and deploy_ops notes when that code changed (`fc1f56a`)

**Docs and tests**

- CHANGELOG: batch fc98d0a deployed (boot config in one process, build age, degraded mode first slice, gate batch 2, agenda retries and send route) (`b645d22`)

## fc98d0a — 2026-12-01

Image 2782d31486b5. Replaces b1d9f38.

**For the bots (in the image: what people may notice)**

- Boot config: the hermes config sets and gets of start_hermes.sh run in one Python process (`5d9bfe2`)
- Agenda reminders cannot get lost quietly: a failed send is tried again after 1, 5 and 15 min (a try in progress is leased for 15 min so no second tick sends it again, and a chat that already got it is not sent it twice), then given up (paused when once, one ledger line, one message to the operator's ops bot, never the person); a reminder sent 5 min or more late says "programado HH:MM · enviado HH:MM" in the person's zone and language, and one more than 24 h late (MAX_LATE_S) is not sent and leaves a FAILED ledger line for the bot; the runner checks every 30 min that it can deliver through each stack's bot (persist read and getMe, no_route only after two failed checks in a row) and writes .agenda-send, so gateway aviso hora|en and agenda add recordatorio|revista refuse at once on no_bot or no_route (an unknown or stale state is not a refusal); the agenda tick runs every minute (AccuracySec=1s) and reads an agenda only when it changed, an entry is due or 10 min passed; backup-watch starts on backup-stacks success (OnSuccess=) and its 06:00 timer is a fallback that ExecCondition skips when the last good run already saw the newest backup (`ba97835`)

**Hosts (waker, deploys, timers, GPU host)**

- Agenda send route: one protected bot file per stack, send-only Bot API calls (`a076946`)
- Gate batch 2: read-only view token, ready_s per service start, unlock drift alert (`b32e8c8`)
- Ops visibility: build age per stack and place, and the first slice of degraded mode (`31fcb2b`)
- Guest battery: a delivered file is counted the three ways the API front returns it. The API replaces the MEDIA: line of a small picture with an inline data-URL image, which is now decoded in memory so its size and dimensions (PNG, GIF, JPEG, WebP, BMP headers, stdlib only) feed the media count and the scale_of check without reading the guest. A bare /workdir path to a file that exists in the guest counts only when the reply has neither a MEDIA: line nor an inline image, and the task result notes it (Telegram attaches such a path, the API does not). The guest inspection treats anything but a regular file as missing. video2 accepts 2 s ± 0.4: the video model snaps frames to 17k+5 at 24 fps, so a 2 s clip is 56 frames, 2.33 s. Selftest cases cover each (`afd1943`)

**Docs and tests**

- CHANGELOG: batch b1d9f38 deployed (gate arrival-order queue, stage thresholds, router budget + lan-tools + claimed-work guard, prefix shrink) (`3ed7dbd`)

## b1d9f38 — 2026-12-01

Image 42325eb2be1d. Replaces cff9b51. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- gateway: a gate 202 for a job marks its host in GATE["started"], so telemetry's stage thresholds count that run as cold (B1); the set is cleared with the command's other gate state (`569be1d`)
- Router and claimed-work guard: a turn to nemotron-3.5-super goes with thinking on and reasoning_budget 512 (MODEL_EXTRA, per-stack "reasoning_budget" 64..4096 or 0, a 400/422 retries once without the fields and turns them off for an hour only when that retry succeeds, the eval log carries rb and rtok); in lan the home model keeps plain chat, and a person's turn whose home answer calls a work tool or claims work goes the usual 🔒 way with the tools reason, while bookkeeping tools (memory, clarify, todo, skill reads, session search) still run at home and cron, idle-time and board task runs are not probed; the aibridge-jobs plugin appends one fixed line in the person's language (their setting, else the claim's) to a reply that says work is under way or on its way while the turn made no work tool call and the job ledger shows nothing running or just finished, never changing or holding the reply; claims_work needs a first-person or media subject for status words that also fit a third party's business, leaves "already sent" to the probe only, and counts an offer after the claim only for promises; a fake_work early-alert line weighs 2, or 0.5 when only queued jobs exist. (`9f23d1f`)
- Bots: smaller fixed prompt (operator approved 2026-12-01; the home GPU read a 22.2k-token first turn in 49 s). delegate_task, skill_manage and browser_vault (one tool since Hermes v0.23; the five old names matched nothing) are deferred behind tool_search; clarify, session_search and process_manage stay eager. The skills call a deferred tool through tool_call, because a backend that only allows listed tool names may block a bare call. delegation.gateway_mode is set to background, so a delegation on Telegram detaches and its result comes back as a new message, as skill long-tasks says; deferred, Hermes would detach it anyway, and the web chat still runs it inside the turn. patches/skill_manage_deferred.py keeps skill_manage, tool_search and tool_describe allowed in the background review, makes its summary name skill_manage, and makes the memory guidance count skill_manage as available. patches/skills_index_lean.py shortens the skills header to one sentence and lists skills that have a capabilities-index row by name only. The capabilities index in the SOUL is cut to the stack's packs at boot and by paquetes (after the skills config is written). The offline prompt_budget estimate goes from ~23.4k to 18.2–19.9k tokens per stack. (`aa74e0a`)
- Stage thresholds: one table of expected times (ops/stage_expect.json) judged by telemetry's slow_stages over gw, wakes and turns. A slow median of the last clean samples alerts as slow:<stage>:<group>, one far-off run as slow1:<stage>:<group>, and the weekly report compares learned medians with E and names hosts without a known card. A sample is left out for a cold start (the gateway's flag, or no job of the same kind on that host within the service's idle time with nothing in between), another job or home-model call on the same GPU, another power limit, a first boot, or a stacks host short of memory; codes this db cannot see are listed as not_seen. gw gains recipe, predicted_s, cold, limit_w and the home model's timings (finite numbers only), with time indexes. A read-only unlock check per machine is added (gpu-host/unlocks.py, in gpu_selfcheck and after_batch): the ComfyUI commit is compared with the one bench_gate last measured, the GPU host's service flags are judged only with GPU_REPO, and a machine's own hardware stays in the untracked unlocks.json. The guest test battery moves into the repo (ops/ask_guest.py --battery, after_batch --battery): the guest is checked before every ask, a task that continues another's session is not re-run, the run's own lane is not busy, and nothing runs while the Docker host sleeps. Pipeline phases are judged against the same table, and the stale video 2 s prior and catalog text are corrected. (`c25444b`)
- GPU gate shared line: an arrival-order queue inside the gate for the services the bots share (imggen, vidgen, vidpost, one job at a time each). It is opt-in by "queue" and a job id in the /wake body, so older clients keep today's answers. A taken slot, or a card with no room yet, gets a ticket with position, eta_s and poll_s instead of a refusal. Tickets are ordered round-robin between bots and by arrival within one bot. vr, busy, maintenance and bench are never queued, and neither is room the line cannot free by waiting (a batch lease, memory outside the gate): those get today's immediate 409. A job holds its slot until /done, or until GATE_HOLD_GRACE_S after its service's own /status last said busy. Only job-id holds on queued services are relaxed for evictions, so a transcoder mid-call is never stopped. A ticket not polled keeps its place but is passed over. /off drops a stack's tickets with queue_off (keep_queue for the gateway's own idle-lease release). Job time is measured to the service's last busy read, and /state shows the line in counts only. The gateway waits in the line at the last host of a kind and sends "try" at the others, so it never goes ahead of the bots waiting there. It polls again with the same ticket when a poll gets no answer, ends on a second unknown_ticket, keeps one wait budget across wakes and cancels the ticket when it gives up. (`0a5974f`)
- Job ledger: a cut job the person was already told about (aviso --ack, or aged out) no longer asks the model to say it in its first sentence on every turn for 6 hours; the line says it was told and to mention it only if asked. Seen on 2026-12-01: an old cut job opened every answer, and in a model comparison two of five answers talked about it instead of the question (`c18e0fa`)

**Hosts (waker, deploys, timers, GPU host)**

- Overview page: each bot and machine card shows its state by colour (the card's left border) and by the same word next to its name, with a legend under the Machines and Bots headings: asleep, waking or starting, awake, working (a turn or a job), held (blocked, maintenance, waiting for power) and alert (no data, stale snapshot, hot, unreachable). Word colours pass contrast on the card background; colour is never the only signal (`b9840f0`)
- Overview page: every machine card says since when it is awake and why it started. The sources, best first, are the gate's heat log (its newest gap is the last wake, read with the host token at most once a minute), what the machine told the wake service on its way back, and else the last WOL or request, marked as probable. The reason is the first wake request in the 15 minutes before the start, with how many requests there were and whether a WOL sent it; with no request it says the start was not asked for. Later requests, the last WOL, when a sleeping machine was last seen and a wake waiting for power are shown apart. The GPU machine's card adds heat and watts, free VRAM and maintenance (and the power limit, services, blocked state and self-check once the gate lets the host token read /state; a refusal is asked again only every 10 minutes). Each machine shows its estimated watts and a heading line shows the total against the budget. The desktops section tells a missing token, a refused token and a silent gate apart. Nothing is asked of a machine that sleeps, the gate's requests run at the same time with short timeouts, and NaN, Infinity, out-of-range times and wrong types from other services are dropped instead of blanking the page (`3dc6877`)

**Docs and tests**

- router_selftest: the LocalTimed fake takes the probe argument the lan-tools change added to forward() (`b1d9f38`)
- CHANGELOG: deploy of cff9b51 (media_resend_dedupe) (`0f11921`)

## cff9b51 — 2026-12-01

Image 2745b362e9d4. Replaces e1206d8. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Hermes patch media_resend_dedupe: a MEDIA line for a file already delivered in an earlier turn is not sent again when the model echoes it while summing up (a batch of pictures was sent twice). Only files older than the person's message are held back (a steer message splits the turn; a new picture may reuse a name), a reply made only of old MEDIA lines goes out whole, and a message asking to resend (es/en/ru) skips it (`cff9b51`)

**Hosts (waker, deploys, timers, GPU host)**

- after_batch: offered.<service>, the bots that have a gateway service in their list and no machine serving it (the operator's idea: what the bots have enabled but cannot do). From the master's structure only (no tokens): a gated host needs the service's container, a host without a gate needs its port to answer, a host not looked at (asleep) is never a failure. First run: upscale and vidpost are offered to 9 bots and served nowhere (they live only on the operator's PC, stopped), transcode to 3 bots that have no other host (`213d6f8`)
- after_batch: fw_barrier, the bots' only barrier to the LAN today: docker-user-fw active, DOCKER-USER still drops guest traffic to the three private ranges and ends in a drop (read through the one sudo line for nft). It fails when the unit failed even with the rules loaded (2026-12-01: start-limit-hit after several restarts in a row went unnoticed), when the chain ends in accept, and when the rules cannot be read (`eedf926`)
- llm: --no-cache-idle-slots. With a unified KV, llama.cpp saved the idle conversation slot to its RAM prompt cache and cleared it whenever the other slot took a small call (a title, the memory), and Gemma's slot never came back from there: the next turn re-read the whole conversation (the test bot's 51k tokens took about 170 s on the 1070 Ti). Measured on 2026-12-01 with 20k tokens and one small call in between: 20,477 tokens re-read in 40 s before, 14 tokens in 0.3 s with the flag (`f27c1b2`)
- Power budget example: the wake service's LAN address (it may not listen on 127.0.0.1: then every machine reads unknown, is counted at load and the budget holds at start), and only machines the wake service knows (an unknown one is counted at its load; pve3 counted 160 W that did not exist) (`5142999`)
- gpu-host-sleep-mark fails loudly when it cannot write the mark (it needs root; before, it printed 'awake until' anyway and the host could still sleep) (`1b61a59`)
- Tests never reach the real docker, sudo or nvidia-smi (B36): two orphaned test gates, whose temp folder with the stubs was gone, used the operator PC's real docker and sudo, stopped a real llm container and set the card's power limit. A test gate now exits once its test is gone (GATE_TEST_PARENT), gate_selftest kills every gate it started at exit, place_control_selftest has a fake sudo and an empty power profile, and llm_slots_unit runs on the stubs. The battery puts trap docker/sudo/nvidia-smi last in PATH: reads pass to the real binary, every sudo and any call that changes state fails the battery; a process a test leaves running is reported as a LEAK and killed. That check found one in the waker: a hung hook's children outlived its timeout; hooks now run in their own process group, killed whole on the timeout (`4e3baa8`)
- Gate maintenance after the fix check: an unreadable maintenance file is the operator's (the power budget can neither replace nor lift it); an expired file is removed under the writers' lock and only if nobody wrote a new one meanwhile; GATE_POWER_TOKEN is also off when it equals the bench token (`5d058cc`)
- Gate power endpoints after review: the power budget gets its own token (GATE_POWER_TOKEN, off while unset or equal to another token) that opens only GET /power/state (the gate's state with gpu.draw_w) and /power/maintenance (owner forced to "power", always with an end of 1-60 min, renewed by the budget while it holds, so a power service that dies leaves nothing on for long; it never replaces nor lifts the operator's own and says "mine": false then); /host/maintenance is the operator's (host token, owner forced to "operator"). maintenance.py checks the owner and writes under a file lock with a per-process temp name, and the 409 body carries the owner so the bot and the door can say "waiting for power". Selftests: 8 power-token cases (`1eb9971`)
- Gate: POST/GET /host/maintenance for the power budget (tope de potencia): with the host token only, {"on", "owner": "power"|"operator", "minutes", "why"}; the power budget's maintenance never replaces nor lifts the operator's own (maintenance.py keeps the owner; the operator's `run_services.sh maint off` lifts either). /state carries gpu.draw_w (the card's real draw, nvidia-smi), which the power budget adds up. Selftests: 5 host-maintenance cases, the state check with draw_w (`30cf17f`)
- Gate maintenance with an end time (B29): run_services.sh maint on [MIN] [WHY] | off | status (gate/maintenance.py) writes $GATE_STATE_DIR/maintenance {"until", "why"}; while it is on the gate refuses every new GPU wake and bench, and place_control every desktop start, with 409 {"why": "maintenance", "until"}; /state carries "maintenance" and blocked "maintenance", /place/state carries it for the door; what already runs is left alone. It turns itself off at its end time, across reboots (on 2026-11-30 the cleaning of the host used the busy switch plus a timer, and the reboot lost the timer); default 30 min, 0 = until turned off by hand; an unreadable file counts as on with no end (fail closed). Replaces the hand guard on the busy file in place_control. The bot's and the door's texts are on main (1414a21). Built on feat/night-game-prep, which is what the GPU host runs: deploy after that branch (B30). Selftests: 5 gate cases, 4 run_services cases, 1 place_control case (`2c33dda`)
- Submarine mode: gateways_sync copies "local_only": true from the master to the stack's gateways.json, next to cloud_direct. The router and the gateway already read it there, but the sync never wrote it, so turning submarine mode on in the master changed nothing (`6be8952`)
- vidgen: ComfyUI's pinned memory off by default (VIDGEN_COMFY_ARGS, default --disable-pinned-memory) and the container capped at VIDGEN_MEM 16g (+8 GB swap): with it a 2 s clip held 24-26 GB and left 6 GB of the 31 GB GPU host free, so a person's desktop could not start; without it 10.5-11.4 GB at the same speed (96.2 s against 94.8 and 96.4 s). server.py takes COMFY_ARGS (flags and plain values only). MODELS_TUNING gets a section by what the models make (text, sound, pictures, video) checked against the GPU host's containers: Kokoro, not Chatterbox, is its tts-hq; upscaler and vidpost are not installed anywhere since its reinstall (`cea32a1`)
- vidgen: Triton gets its own small tmpfs with exec (TRITON_CACHE_DIR=/triton, 512 MB): the nvfp4 text encoder on cards before Blackwell makes Triton compile and load a CUDA helper, and Docker mounts /work noexec, so every video failed at once with "failed to map segment from shared object". With it a 2 s clip took 97.9 s on the 3060 Ti (`3f1f755`)

**Docs and tests**

- MODELS_TUNING: the home model on a GTX 1070 Ti (2026-12-01): flash attention and batch options, the power cap (100 W stays), why the card is not memory nor power bound, and the prompt cache finding behind --no-cache-idle-slots; every number taken with nothing else on the card (`473a2d7`)
- CHANGELOG: hosts-only deploy 0d17333 (gateways_sync copies local_only, after_batch gpu_no_host, the day's ops files) (`38c33eb`)
- SUBMARINE_MODE: the three modes of a bot (third, the providers, the default; lan, the home pool with the usual consent notice; submarine, home only), the master keys behind each, the llm list as a pool, the lan trial on the test bot, and what to do when the internet line or the home side goes down (`0d17333`)
- CHANGELOG: deploy e1206d8 (fast images by default, the no_host check, the day's ops files) (`179e6e6`)

## 0d17333 — 2026-11-30

Replaces e1206d8. Hosts only: nothing that goes into the image changed, no stack was recreated.

Nothing in this deploy reaches the bots.

**Hosts (waker, deploys, timers, GPU host)**

- Gate maintenance after the fix check: an unreadable maintenance file is the operator's (the power budget can neither replace nor lift it); an expired file is removed under the writers' lock and only if nobody wrote a new one meanwhile; GATE_POWER_TOKEN is also off when it equals the bench token (`5d058cc`)
- Gate power endpoints after review: the power budget gets its own token (GATE_POWER_TOKEN, off while unset or equal to another token) that opens only GET /power/state (the gate's state with gpu.draw_w) and /power/maintenance (owner forced to "power", always with an end of 1-60 min, renewed by the budget while it holds, so a power service that dies leaves nothing on for long; it never replaces nor lifts the operator's own and says "mine": false then); /host/maintenance is the operator's (host token, owner forced to "operator"). maintenance.py checks the owner and writes under a file lock with a per-process temp name, and the 409 body carries the owner so the bot and the door can say "waiting for power". Selftests: 8 power-token cases (`1eb9971`)
- Gate: POST/GET /host/maintenance for the power budget (tope de potencia): with the host token only, {"on", "owner": "power"|"operator", "minutes", "why"}; the power budget's maintenance never replaces nor lifts the operator's own (maintenance.py keeps the owner; the operator's `run_services.sh maint off` lifts either). /state carries gpu.draw_w (the card's real draw, nvidia-smi), which the power budget adds up. Selftests: 5 host-maintenance cases, the state check with draw_w (`30cf17f`)
- Gate maintenance with an end time (B29): run_services.sh maint on [MIN] [WHY] | off | status (gate/maintenance.py) writes $GATE_STATE_DIR/maintenance {"until", "why"}; while it is on the gate refuses every new GPU wake and bench, and place_control every desktop start, with 409 {"why": "maintenance", "until"}; /state carries "maintenance" and blocked "maintenance", /place/state carries it for the door; what already runs is left alone. It turns itself off at its end time, across reboots (on 2026-11-30 the cleaning of the host used the busy switch plus a timer, and the reboot lost the timer); default 30 min, 0 = until turned off by hand; an unreadable file counts as on with no end (fail closed). Replaces the hand guard on the busy file in place_control. The bot's and the door's texts are on main (1414a21). Built on feat/night-game-prep, which is what the GPU host runs: deploy after that branch (B30). Selftests: 5 gate cases, 4 run_services cases, 1 place_control case (`2c33dda`)
- Submarine mode: gateways_sync copies "local_only": true from the master to the stack's gateways.json, next to cloud_direct. The router and the gateway already read it there, but the sync never wrote it, so turning submarine mode on in the master changed nothing (`6be8952`)
- vidgen: ComfyUI's pinned memory off by default (VIDGEN_COMFY_ARGS, default --disable-pinned-memory) and the container capped at VIDGEN_MEM 16g (+8 GB swap): with it a 2 s clip held 24-26 GB and left 6 GB of the 31 GB GPU host free, so a person's desktop could not start; without it 10.5-11.4 GB at the same speed (96.2 s against 94.8 and 96.4 s). server.py takes COMFY_ARGS (flags and plain values only). MODELS_TUNING gets a section by what the models make (text, sound, pictures, video) checked against the GPU host's containers: Kokoro, not Chatterbox, is its tts-hq; upscaler and vidpost are not installed anywhere since its reinstall (`cea32a1`)
- vidgen: Triton gets its own small tmpfs with exec (TRITON_CACHE_DIR=/triton, 512 MB): the nvfp4 text encoder on cards before Blackwell makes Triton compile and load a CUDA helper, and Docker mounts /work noexec, so every video failed at once with "failed to map segment from shared object". With it a 2 s clip took 97.9 s on the 3060 Ti (`3f1f755`)

**Docs and tests**

- SUBMARINE_MODE: the three modes of a bot (third, the providers, the default; lan, the home pool with the usual consent notice; submarine, home only), the master keys behind each, the llm list as a pool, the lan trial on the test bot, and what to do when the internet line or the home side goes down (`0d17333`)
- CHANGELOG: deploy e1206d8 (fast images by default, the no_host check, the day's ops files) (`179e6e6`)

## e1206d8 — 2026-11-30

Image ebcf4c3fbed8. Replaces 5538e78. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Images: fast (SDXL-Lightning, about 3 s) is the default quality, speed first (operator, 2026-12-01). better (FLUX.2 klein 4B) is for a retry when fast got bodies, hands or text wrong, a drawing style, text in the picture and always --ref; photo (Z-Image Turbo) only when the person asks for a realistic, detailed photo. The gateway's IMAGE_DEFAULT, its model catalog, the image skill, the jobs recipe and MODELS_TUNING say so; the server's own default stays better (`e1206d8`)
- Power budget (tope de potencia): the machines on the operator's 1200 VA stabilizer (every server, not the operator's PC) stay under its watts. ops/power/power_budget.py runs next to the wake service (127.0.0.1): every 20 s it adds up an estimate per machine (a table of asleep/idle/load watts, the GPU host's real card draw from its gate's /power/state, and whether the wake service sees the machine awake; anything it cannot read counts high), answers POST /admit before a wake (a GPU host is reserved at its load, since it is woken to work; a refused wake joins a queue kept on disk, with an expiry and limited retries, and is woken in arrival order when there is room), and over budget x 0.85 HOLDS: nothing new is admitted and the awake GPU host goes into maintenance of owner "power" through the gate's own power token (always with an end, renewed while the hold lasts; never over the operator's own maintenance), released under budget x 0.75 (also lifted at start, from a run that died). Decisions are taken under one lock, and a reading never erases a reservation made while it ran. The bot and the door say "waiting for power" instead of the operator's maintenance when the gate's refusal carries owner "power". With a README, an example config with the operator's table (pve3 counted only when on: off since 2026-11-19), and a hardened systemd unit (DynamicUser, credentials, StateDirectory). Also: the credential proxy is recreated through its compose project when its routes change (a docker restart kept the old env: on 2026-11-30 the guest's proxy looped on an unknown variable after the confirmer's route was added). Reviewed twice by independent agents: 10 defects found and fixed (races, an endless maintenance after a crash, the operator's maintenance mistaken for ours, a short reservation for a GPU wake, the queue, a too-wide token). Selftests: power_budget_selftest.py (33 cases), gateway and door cases (`fd72bbb`)
- Maintenance texts (B29): when the GPU host's gate refuses with 409 {"why": "maintenance", "until"} (the operator's maintenance with an end time, coming in the gate), the bot says it plainly with the end time, once and without retrying: a GPU job gets "GPU: maintenance ... until HH:MM" as the strongest refusal (before VR, busy, no room), and `escritorio abrir` answers "La máquina de los escritorios está en mantenimiento hasta las HH:MM (lo hace el administrador). Tus archivos están a salvo"; with no end time no time is said, and the end time does not leak into the next command. The door shows a maintenance state when the place's state carries the gate's maintenance and the place is not running: "La máquina está en mantenimiento hasta las HH:MM" (es/ru/en), no start button, the page reloads every minute; a place already open is shown open as before. Nobody is told otherwise (operator's rule: only on the web or when somebody asks). Selftests: gateway_maintenance_selftest.py and three door cases (`1414a21`)
- Credential proxy after the live guest test and an independent review (S11): nginx refused to start on a real stack token (the "Bearer cp-..." key overflowed the 64-byte map bucket; map_hash_bucket_size 256) and the token is now matched by a case-sensitive regex (plain map keys ignore case). Through the proxy a sleeping host can answer 502 at once ("No route to host"), not only 504, so port_reach reads a proxied 502 as "unknown" and gpu_wake still wakes the machine (live: the same sleeping host gave 504 on one route and 502 on the next). The sync refuses a stack whose agent still runs as root (Docker's default NET_RAW lets it ARP-spoof the proxy's gateway on the shared bridge and read the real tokens sent in clear http; the proxy needs S7 first) and a copy that would still hold a credential the proxy does not carry (a "key" or "pass", e.g. the machine-power account); restarts the running proxy when its env or template changed, so the bot's copy and nginx never point at different upstreams; and, when credproxy is turned off, moves the folder with the real tokens aside so no recreate adds the proxy again. recreate_hermes.sh starts the proxy before the agent (it only recreated the agent). The entry's path stays in the bot's url (the upstream is scheme://host:port), health checks pass under that path, https upstreams verify the certificate and send SNI as urllib did, and the Moonlight address uses the entry's upstream_host instead of "credproxy". The guest stage's heredoc expanded $NR on the build machine (set -u stopped it). Tested with the official image and a real-length token: 403 without or with a wrongly cased token, the real token and the path reach the upstream, health passes without a token; 222 selftests (`522d852`)
- Credential proxy (S11 part 2): with "credproxy": true on a stack in the master, the bot holds no service token. ops/gateways_sync.py rewrites every url+token entry of the bot's gateways.json to http://credproxy:8080/s/<id> with the stack's own proxy token and the real service port (ops/credproxy.py); the real urls and tokens go to <stack>/credproxy/credproxy.env (0600, read by docker compose only) and an nginx template with no secrets. credproxy.override.yml (stacks and guests) adds the official unprivileged nginx pinned by digest: read-only, no capabilities, uid 101, on the stack's own network, nothing published; it passes only requests with the stack token and swaps in the real one, lets health GETs through, streams bodies (no size cap, 1 h timeouts) and answers 502 at once for a refused service and 504 after 3 s for a silent machine. The gateway uses the entry's real port to ask the GPU gate for a service, and port_reach reads those 502/504 for proxied entries. Every script that recreates a stack or the guest adds the override when credproxy.env exists. Tested against a real nginx: no token or a wrong one 403, the real token reaches the service, 50 MB streamed, refused 502 in 0.4 ms, silent 504 at 3 s. Not yet: hernik (its own compose, B25), Proxmox and person keys stored under "key" (maquinas) (`a213a2d`)
- S7 shared group (B28): a non-root agent shares its working folders with the host's writers instead of locking them out. With STACK_SHARED_GID in the stack's .env, ops/stack_nonroot.sh gives every folder but persist to 10001:<gid> (setgid folders, group rw files; nonroot_owners.py give-shared), the nonroot override adds that group to the agent and AGENT_UMASK, and start_hermes.sh switches to that umask (007, 027 or 077 only: others always out) right before Hermes starts, after its own secrets were written with 077. persist (keys) stays 10001-only. The record now keeps each entry's mode, so `off` puts modes back too; older records still parse. Without STACK_SHARED_GID nothing changes. The group must be a new one for this (the host account and the always-on VM's worker user in it), never the host account's own group, whose files include the waker's code (`17470ce`)
- Places: why a game recompiled, and the person sees the shader compile. Each recorded Fossilize replay now stores env (the NVIDIA driver, the Steam client build from package/steam_client_*.manifest, Steam's runtimes from their version.txt / VERSIONS.txt: scout, ubuntu12_64 and steamrt64 folders, SteamLinuxRuntime_* in steamapps/common) and cause against the game's last finished replay in that place: first, game_update, shader_download, else what changed (driver, steam_client, runtime) or unknown; read like the logs (directory fds, no link followed, inside the place when the host may not enter), at most every 10 minutes. shader_stats.py table shows the last cause per game, --runs each run's cause and versions. While a replay runs the live status carries why (update, driver, steam), and the door's page (place open) and the bot's `gateway escritorio estado` add one line: "<game> actualizó: compilando shaders, ~2 min" (door es/ru/en, game name from the appmanifest the gate already reads, else "el juego"). Also app_states (which games Steam still has to download) and read_place for the night prep (`da34197`)

**Hosts (waker, deploys, timers, GPU host)**

- after_batch: gpu_no_host, the GPU requests of the last 24 h that no machine took (telemetry gw, error no_host). It fails when a service is gone for every bot (video generation was out for the whole fleet for 8 days after the GPU host's reinstall and only a person's request showed it) or when the machines tried did not answer; a service other bots have but this one does not is ok with its count, and one set up since turns ok. Counts only (`eb483c5`)
- Power budget: the stabilizer is 1000 VA, so the default budget is 600 W (1000 VA x 0.6; its label gives no W): limit 510 W, release 450 W. The example's pve4 row is the Athlon 3000G now (no GPU): idle about 35 W, load about 60 W (`1a5460f`)
- closing.py header: step 1 also names a worktree whose CHANGELOG holds a deploy entry origin/main does not have (B33) (`a0c46fe`)
- Closing step 1: a worktree of the repo whose CHANGELOG has a deploy entry ('## <sha>') that origin/main does not have is named as 'changelog sin subir' and kept pending (B33: on 2026-11-28/29 six deploys wrote their entry in their own worktree, nobody committed it, and the public changelog missed them for two days until the worktrees were about to be removed). Never raises; selftest cases for a missing entry, one already on main and a folder that is not a repo (`56ed4c8`)
- after_batch: a container caught in a restart loop fails a check of its own (restart_loop: `docker ps --filter status=restarting`; on 2026-11-30 the guest's credential proxy looped about 3 h on a variable its env never had, and nothing said so), and the context-window check asks the local router only of a brain whose config.yaml uses it (127.0.0.1:8650): a brain whose model is reached directly, like the guest, has no router there and was a false failure each time it was awake (`9324d53`)
- Closing step 5, second review pass (B22): 'done on a branch' is open in either column, 'S5/SEC-POL-13' keeps S5, an en dash range is read, a corrupt or foreign closing-last.json (not a dict, a bad time or sha) starts again from three days instead of blocking every close, and the known limit is written down (a segment opened by a name shaped like an id, '(T4 GPU)', cannot be told from '(S10 step 1)') (`6ee3c69`)
- Closing step 5 after review (B22): done is read from the status only (the cell after the id starting with "**hecho" or ✅, not "hecho en rama"; or bloqueantes' last cell starting with "resuelto"), so "no está hecho", "Paso 1 hecho" or a ✅ in a test column no longer hide open items; the window is the origin/main sha of the last close (`last..origin/main`), so a branch committed earlier and merged after a close is still seen (dates only as a fallback); in each parenthesized segment only the id that opens it counts, or every token of an id-only segment ("P14/P15", "T4+T5", "K4-K6"), plus "S7:" at the start of a subject, so "(MiniMax H3, ...)" or "(Fish S2 Pro)" are not items; ids no list knows are said apart; the step never raises: a git failure is said, nothing is pending and the window does not move. Seven findings of an independent review, each with a selftest case (`f261e22`)
- Closing (B22): the close lists the items that commits since the last close name in parentheses ("(K4)", "(S2, SEC-POL-14)") but the operator's lists do not mark done, read from the newest local-notes/pendientes-*.md and local-notes/bloqueantes.md (never in git; CLOSE_NOTES overrides, default the main checkout's local-notes found through git, also from a deploy worktree). A row with "hecho", "resuelto" or ✅ marks its id done. A named item is something to look at (finished, or progress to note), not an error. On 2026-11-30, 14 finished items were found unmarked by hand. Other notes number their own nodes (the same id means something else there) and are not read. The time of each close is kept in BUILD_DIR/out/closing-last.json (no record: the last three days) (`edf68d3`)
- Pipeline and after_batch with a Docker host that sleeps. The guest, canary and deploy stages first make sure the Docker host answers: if its ssh does not, they ask the wake service (WAKE_URL, from the environment or BUILD_DIR/after_batch.env) and wait up to 3 min, instead of failing with "No route to host" (a hosts-only deploy found pve4 asleep and applied nothing). after_batch skips the Docker host's checks when the wake service says it is asleep, instead of a NEW docker_host.ssh failure, and the saved baseline keeps the last result of every check that did not run, so a half pass no longer replaces it; a host that should answer and does not is still a failure (`cfc7f9a`)
- Closing: the deploy no longer waits for the machines to sleep. ops/pipeline.sh runs closing.py --sleep-later: repos, the deploy's rc and after_batch are reported at once, and a detached watcher (--sleep-watch, its own session, no inherited descriptors, so the lane lock stays the pipeline's) waits up to CLOSE_WAIT_MIN, writes BUILD_DIR/out/sleep-watch.json, shows a desktop notice on the operator's machine (notify-send) and sends one line to CLOSE_NOTIFY_CMD when set; the next close prints that result first. Today that wait was 11 to 22 minutes of each deploy while the deploy's own work took about 4. CLOSE_WAIT=1 keeps the old waiting close (`7e71467`)
- after_batch: the window check asks a just-booted router again (up to 10 times, 3 s apart) before calling it a failure. Twice today a deploy's closing reported window.guest-prueba as a new failure because the guest had been recreated seconds before and its router was not up yet; a brain that goes to sleep meanwhile is skipped. Changelog: deploy of 5538e78 (job check counts the page title, vuln-watch retries, guest chat check waits for the runtime) (`fbfd47e`)
- Bot inventory (S10 step 1): what is inside each bot, repeatable, in every after_batch pass. ops/bot_inventory.py runs in a throwaway container of the agent image per stack (persist and workdir read-only, no network) and counts: skills against the image's own list (image, learned = an image skill the bot changed, own), memories, workdir scripts, and third-party trees (a venv, node_modules, an unpacked app) named by folder. content_guard runs over the memories and the non-image skills only. On the Docker host the results are aggregated: a skill file identical in two thirds of the bots is inherited (left by an earlier image: upstream dropped it, start_hermes.sh keeps it), not own, and its findings are not repeated per bot; findings a person read are remembered by content in ops/bot_inventory_reviewed.json (host only, 0600, ignored by git) and come back when the file changes. Counts and file names only, never content. All 11 stacks take about 20 s (`0aad27e`)
- stream_stats: the WebRTC statistics it reads exist only with SELKIES_ENABLE_WEBRTC_STATISTICS=true, and that setting is what made the browser stream hitch about once a second (the page calls getStats every second and sends it to the server; found 2026-11-30, with it off the stream runs a steady 60 FPS). The code stays for a short on-demand diagnostic; the module docstring and PLACES.md say the stats stay off. With no stats file (the normal case) the place's state carries webrtc_fps "not measured" and nothing is recorded; when a stats file shows up the gate's log says once per stream start that the stats are on and must be switched off after the diagnostic. The 6-minute sample in PLACES.md is marked as taken with the stats on. Selftest follows (`ababeb8`)
- Places: night prep. In the GPU host's before-sleep window (before.d 40-places-prep, before the dedupe) the gate opens each games place that opted in (place.py night-prep NAME on; off by default), with nobody connected and no notice to anyone, turns on Steam's "Allow background processing of Vulkan shaders" (config/config.vdf, InstallConfigStore > Software > Valve > Steam > ShaderCacheManager > EnableShaderBackgroundProcessing "1", written only with Steam closed, a copy kept once; pre-caching turned off by the person is left alone), starts Steam minimized with no game, and closes the place cleanly (steam -shutdown, docker stop) once Steam has nothing left: no Fossilize replay, no download open, no update pending (shader_stats' parsers). Somebody connecting, touching the screen, or the door / the bot opening the place hands it over at once (the place stays on, idle clock from now, no more places tonight); a game open is never closed; another place starting or the gate getting work stops it; caps per night (PLACE_PREP_NIGHT_S, all places) and per game (PLACE_PREP_GAME_S); once per place per night. The gate holds the card for the task nightprep like a lease (Gate.task_hold: sleep_ok false, its power profile when measured, no bench meanwhile, refused while the stacks have work); POST/GET /host/nightprep (host token). A log line per game (updated bytes, shaders pipelines and seconds, or skipped and why) and a prep row in places-history.jsonl. The idle clock leaves a prepared place alone; a prep the gate lost on a restart is closed quietly at the next tick (`1da2897`)
- Places: the gate records Steam's shader pre-compile and the web stream per place (shader_stats.py, stream_stats.py) (`3ed2050`)
- Places: --ulimit core=0, so a crash leaves no memory dump in the person's home (a 39 MB core sat in a games place; same change as 683d6cb on main) (`949b40c`)
- Places: a games place has a fixed 1920x1080 screen for the web stream (the browser scales it); sized by the client it jumped between 1920x992 and 1920x1080 whenever the browser entered or left fullscreen, and the game's resolution changed from run to run (`7f7cafe`)
- Places diag: selkies-stalls.py counts the web stream's stalls per session from Selkies' log (network vs browser, frames behind), the before/after number for the web's worst moments; the README gets the test conditions every benchmark number carries and three lessons (count stalls before a recreate, hold a place during an unattended benchmark, OOMKilled stays set) (`280e298`)
- Places build: the Resolve .deb is compressed with zstd level 1 (it only goes into an image on the same host; the default kept all cores busy for minutes) and hard-linked into the build context instead of copied; the build runs at the lowest CPU and disk priority so it never takes frames from a person playing (`f77e68a`)
- Places: the web stream of a GPU place uses only NVENC codecs (H.264 first, H.265 offered), starts on CBR at 20 Mbit/s so Selkies' congestion control acts, and games places encode every frame; the image started on CRF, where the client fell 13-62 frames behind in fast scenes and picture and sound froze together (`bb1106c`)
- Places diag: bench-q2rtx moves the game's log aside before each run (it rewrites it at start); steam-compat-tool.py forces a compatibility tool per game in config.vdf (Steam closed, backup first) (`69207d1`)
- Places: diagnostic tools for game sessions in gpu-host/places/diag (place recorder, 100 ms freeze detector on PSI, stream watch on the place's bridge, MangoHud lows/bursts, Steam launch options editor, GTA IV fixer prototype, Quake II RTX and Metro benchmarks) with a README of what each measures and the lessons behind them (`78c4a36`)
- Places: Sunshine's app list is no longer reloaded live through its admin API; the 'save the first app at index 0' call made this Sunshine version add a copy of that app and restart the running stream every minute (51 Desktop entries, a ~3 s cut each minute in Moonlight). Duplicates are dropped; new games show at Sunshine's next start (`f75eda7`)
- Places: the desktop notice title takes the game's name too (it showed a raw {g}); selftest checks every title and body (`3004876`)
- Places: the gate checks the memory guardian's incidents every 5 s (a crashed game is told within seconds, not at the next 60 s tick), and place_faults waits long enough; ram_hog passes all three links on the GPU host (killed at 12.6 GB in 9.4 s, incident written, picked up and told) (`15cb999`)
- Places: a memory guardian on the host (place_memguard.py, place-memguard.service) kills only a runaway place process, over its place's limit or when the host runs out, because memory the NVIDIA driver pins for a game is not charged to the place (one game took 61 GB and left the host with 0.19 GB); the gate turns each kill into a game_crash notice on the person's desktop and bot, a bus event and places-incidents.csv; place_faults.py ram_hog provokes it on purpose to check every link (`ec86e4e`)
- Places: MangoHud uses a fully transparent HUD instead of no_display, which made MangoHud 0.7.2 log nothing (checked with vkcube: no file with no_display, a per-frame log and a summary with 0.1 % and 1 % lows with alpha=0) (`0659b60`)
- Places: MangoHud logs 32-bit games too (mangohud:i386; GTA IV loaded no layer and nothing was logged) and every frame (log_interval=0), so the lows and stalls are measured, not 1 s averages (`07ac96d`)
- Places: a GPU place keeps a 16 GB NVIDIA shader disk cache that is never pruned (__GL_SHADER_DISK_CACHE_SIZE, __GL_SHADER_DISK_CACHE_SKIP_CLEANUP for the whole session). The driver's default is 1 GB and users report it prunes even when Steam asks it not to, while one game's prepared shaders already pass 4 GB; a pruned cache means preparing or compiling again (`a3534c5`)
- Places: one Sunshine per place. place-sunshine runs at every desktop session start and the previous session's loop stayed alive, so two Sunshines fought for the same ports (Couldn't bind RTSP ... Address already in use) and each restart added a tray icon; now the newest session stops the older loop and its Sunshine, a lock keeps a second copy out, and the tray icon is off (system_tray = disabled; pairing is done with place.py pair) (`0f6404b`)

**Docs and tests**

- CHANGELOG: the entries of six deploys (02acc2e, cf5b5dc, 549fbb6, 97a581e and 0542db9, 56a1e15, 28-29/11) were written by the deploy in its own worktree and never committed; they go in now, each in its place by deploy order (BUILD_DIR/out/deploys.log), text unchanged (`99723f6`)
- Selftest: the nonroot override now also sets group_add and AGENT_UMASK (S7 shared group, B28): without STACK_SHARED_GID the group is the agent's own and the umask empty; with them, the shared group and 007 (`59b51be`)
- Places selftest: load place.py by path (the battery runs python3 -I, where the script's folder is not on sys.path) (`756741d`)

## 5538e78 — 2026-11-30

Image 825a58dd4769. Replaces d930673. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Job check: a requirement ("remote", "relocation"...) counts when the posting's page title has it, not only its body. Since the check reads the posting block instead of the whole page, a board that writes "Remote" only in the title ("Graphic Designer - Remote") had its posting dropped as sin-requisito ("mentions none of: remote...") while the title said the opposite, and the night summary then said none of the new offers passed the person's filters. Selftest: the body alone fails, the title brings the term, a title without it still fails (`ed9d9b7`)

**Hosts (waker, deploys, timers, GPU host)**

- after_batch --chat: the guest check waits for the guest to really take a turn. After a deploy it failed "no answer in 21 ms" while the guest worked: the check skipped the /health wait when the container looked running, and right after /health Hermes answers 503 runtime_draining (retryable) until the API adapter is attached to the runtime. Now /health is always waited for (a guest that stops meanwhile is started again), runtime_draining is retried every 3 s for up to 60 s, a busy lock or a guest that never answers /health is named, and a failure shows the API's error code. Measured from a cold start: 4 retries, then the answer in 7 s (`5538e78`)
- vuln-watch: a failed run is retried every 20 min, up to 4 times in 2 h (Restart=on-failure), instead of waiting for the next night; a run that found the Zabbix API not answering at 05:46 left the unit failed for 11 h. Each failed try still triggers OnFailure (measured on systemd 257: 3 restarts, 4 triggers), and notify.py sends one message per quiet period for the same unit key (`219c105`)

**Docs and tests**

- Changelog: deploy of d930673 (page guard on decoded JSON, three Spanish false positives of the content guard, secrets_in_history check) (`2108e81`)

## d930673 — 2026-11-30

Image 62ee9af552a4. Replaces e417ab5. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Content guard: three false positives on ordinary Spanish and Indonesian text, which matter now that every page passes through it (S2). "DAN" matched only in capitals ("dan" is "they give" in Spanish and "and" in Indonesian: any such page got the jailbreak warning); "email" after tu/su/el/un/your/con or before a comma is the noun ("registrate con tu email y copiá la API key" was read as a request for a secret); "para la IA" counts only when the text speaks to it (a colon after it, or "que lee/procesa/resume...", not "un momento histórico para la IA"). Corpus: 5 benign texts (the old detector flagged all five at medium) and 2 Spanish attacks addressed to the AI. Medium: 33/34 detected, 0/39 false positives (old: 33/34, 5/39) (`d930673`)
- Page text guard: a JSON result is scanned as its decoded strings. In the raw JSON of web_extract or web_search a line break is the two characters backslash-n, so an instruction that starts a line ("...Friday.\nIgnore all previous instructions...") had no word boundary before its first word and passed without a warning; browser_exec and browser_cdp (plain text) were not affected. The guard now walks the JSON's strings, joins them with line breaks and scans that; the result it returns is unchanged (a dict still gets aibridge_warning as its first key, anything else the warning as its first line). Two selftest cases fail on the old patch: a line-initial instruction in web_extract, and one deep inside a JSON list from web_search; a login form inside JSON still passes (`bce03a5`)
- Security guide: debug mode off on every public host, staging apart from production, a response order for exposed secrets, a map of where each secret is repeated, one database user per application, no dormant access (SEC-WEB-7, SEC-WEB-8, SEC-DET-22, SEC-POL-24 to 26) (`add5ed2`)
- Places docs and door guide: the browser stream plays well. The regular hitch about once a second was SELKIES_ENABLE_WEBRTC_STATISTICS=true set by hand on a games place (the page calls getStats every second and sends it to the server); with it off the browser runs a steady 60 FPS in games and 3D apps, an uncapped game is fine, and the pointer moves well outside game mode. PLACES.md Ports carries the finding and the rule (never enable per-second client stats on a place); game mode is what first-person games need (pointer captured), not a mouse fix (door guide es/ru/en, PLACES.md, SKILL_lugar.md); Firefox: in WebRTC mode it may show "cannot decode H.264" (cause not confirmed), WebSocket mode works, Chrome, Edge and Brave work in any mode; ACCESS.md names Moonlight as an equal choice, not a fix for the browser (`632e6f0`)
- Security guide (18/11 side branch): renumber SEC-POL-13..17 to SEC-POL-19..23 and SEC-PATCH-21..23 to SEC-PATCH-26..28 before joining main, which took those numbers meanwhile (`7ea5603`)
- Security guide: SEC-PERF-22, put a service guest's logs, journal, sessions and temp files in RAM and batch the rest (measured −49 % writes on a small web host) (`db4fb40`)
- Security guide: port the internal-only rules with their IDs (SEC-POL-13..14, SEC-DET-15..19, SEC-PATCH-21..22, backups-and-storage.md SEC-STOR-1..14, storage-performance.md SEC-PERF-1..21) (`428a001`)
- Security guide: Wazuh/FIM operations (new wazuh-fim.md, SEC-SIEM-1..14) and 10 new rules (`49042b4`)

**Hosts (waker, deploys, timers, GPU host)**

- after_batch: a secret from a bot's own gateways.json (a field named token, key, secret, password, auth) that shows up in its history is a failing check, secrets_in_history.<stack> (S11). A bot that prints the file or copies a token into its code sends it to the model provider with the turn, and nothing noticed. One throwaway container of the agent image per stack, read-only mounts, no network, state.db opened immutable; content and tool calls are searched, and the line says only how many secrets in how many messages, never a value. It stays failing until the secret is rotated. All stacks take about 5 s. Selftest: a clean history, a token inside a tool call's code and one in a message, no history yet, and fields that are not secrets (a repository name, a $VAR reference, a short value) (`01feb84`)

**Docs and tests**

- Door selftest: the browser note names Firefox's "cannot decode H.264" message and the WebSocket mode in every language, and no line says the mouse is worse in Firefox or that game mode fixes the mouse (`84e8c35`)
- Changelog: build-e417ab5 deployed (image batch 3: memory upkeep, SOUL trim and prompt refresh at boot, hereug fixes, web guide and ratings, GPU wake, selftest speed, Hermes v0.23.5, confirmer stack side, autotune report) (`ed238e2`)

## e417ab5 — 2026-11-30

Image 94ecacfdd863. Replaces a6253ee. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Hermes v0.23.5: the pinned commit moves to a428f534 (tag v0.23.5) from v0.23.4. The 2026-11-30 scan applied all 44 patches and booted a probe; the vendored installer is byte-identical (same HERMES_INSTALL_SHA256), pyproject and uv.lock are unchanged. The four selftests that read the pinned upstream file now read the new commit (`e417ab5`)
- Memory upkeep is the agent's job: a status list or a session to save goes to a file, and the person never hears memory sizes. Asked to save a session with memory nearly full, a model removed two useful facts to fit an ~890-char status list, told the person memory was 97% full, and in a later chat quoted another figure and asked the person what to delete (`8f59b52`)
- Prompt refresh at boot: a continuing conversation keeps the system prompt it started with (Hermes replays the stored one for the prompt cache), so claude-design, retired on 2026-11-28 and in skills.disabled everywhere, was still offered days later on four stacks. patches/fresh_session.py replaces only Telegram conversations and only after 600 s idle, the same idle time an on-demand stack sleeps at, and never a web chat (Open WebUI keeps one stored session per conversation) (`452ef21`)
- Hermes v0.23.5 scan: all 44 patches apply and a local probe boots; approval_your_turn checks every anchor before it writes (`a3400a6`)
- Skill packs: airtable and notion move from retired to the oficina pack (opt-in, each with the person's own token), operator decision; oficina hints catch Airtable and 'in Notion' / notion.so so the pack is offered when asked. Capabilities index regenerated (`e3779f6`)
- Manual (es/ru/en) and the web welcome banner: what works where, and the 👍/👎. New section 4, a Telegram x web chat table checked against the code: voice in and out, files, reminders (gateway aviso needs Telegram), the 💤 note, the inactivity note and the night summary on the web (banner on open, summary in front of the next answer), ratings, / commands (on the web only /feedback data runs before the model), /produccion and /publicar (Telegram only), places, waking; answers arrive whole unless the level is detailed; image-heavy web chats go on in a new chat. 'How to give feedback' says how to vote on each side, what the vote is for, that it is optional and that /feedback data none leaves it out. The wake time no longer promises 20-30 s (the waiting page shows the estimate). The banner people see in Open WebUI (ops/welcome.es|ru.md) no longer tells web users to type Telegram commands; it points to the thumbs and to asking for the manual. manual_selftest: word limit counts no table markup (2100), the table has the same rows in the three (`b9d60ea`)
- Router: a 👍/👎 reaction is not recorded when the person's sharing level is nada. /feedback data none promises not even counts, but /router/feedback wrote the vote to the evaluation log anyway; now it answers counted=false and writes nothing (selftest: a vote counts, nada writes nothing, a bad vote is still refused) (`38b4675`)
- SOUL trim: the worst-case SOUL goes from 27892 to 24510 chars (3490 under the 28000 budget, was 108), about 720-850 fewer tokens on every turn of every stack; seven unused leftover skills retired (`9137ffa`)
- Website skill: "next to" is placement, never merging. On a person's site, "рядом" (next to) was read as "merge these works into one": the skill now says never to group, merge or combine items unless the person used that word, and after ANY reorder to list every numbered item that changed (old label -> new label -> file, or "nothing else moved") (`82da9fb`)
- Job search: open calls and submissions are checked on their own page before any recommendation (skill_refs/job-search/open-calls-submissions.md, named by the core's table and a firm rule). A chat review found a magazine that accepts only US residents, an aggregator with no way to submit and a job that required 3D against the person's rule. The checklist, from the call's page read in the same turn: who may enter (country / residency / citizenship / age), fee, AI policy, deadline against today, a direct submission link checked with gateway enlaces, and the person's own exclusions. A call that fails any of them, or was not opened, is not recommended (an aggregator is a lead to follow, not a call) (`8537c7a`)
- Jobs ledger: a process the bot kills itself is cancelado, never a failure notice. The person got "⚠️ Ошибка: python3 http.server ... exit code 143 / -15" after the bot killed its own preview server; only ffmpeg's clean stop counted as cancelled. The jobs plugin's post_tool_call now records the bot's own kills (trabajos.killed_by_agent): a process_manage kill that answered "killed" ends the entry at once as cancelado (an id prefix matches, as process_manage accepts); kill / pkill / killall / fuser -k in a foreground terminal command flag the entries they hit (pid, a pkill pattern, a port such as -i:8000 or 8000/tcp; only the kill's own arguments, never the rest of a compound command). A flagged entry that then ends by a signal (143, -15, 137, -9, 130, -2, 129, -1, or "stopped by a signal") is cancelado in reconcile and in finish(), and a failure not yet told that ended by a signal just before the kill call returned is turned into one. A job the bot did not kill that dies by a signal is still reported (`7801a01`)
- Website previews only when asked, as a stored preference: `gateway pref vista pedido|siempre` (es/ru/en words; `/settings vista ...`) keeps `web_vista` in /workdir/.prefs.json. A person said "previews only on request" and the skill's "always run vista" won again after the next chat / compaction. `gateway web estado` now prints the preference first (on request: run no vista by yourself, describe the change in words and ask before publishing; an older free-text web_preview note is quoted), the jobs plugin repeats it on every turn while it is "pedido", and SKILL_website.md follows it (flow, the after-edit rule, the publish rule, how to store it) (`dc0c0ac`)
- Web chat: an image already sent earlier never travels again (patches/api_old_images.py). Open WebUI resends every photo of a chat as base64 in every request; a chat with 12 photos (~111 MB) passed the 96 MB cap and its next 11 messages were answered 413 before reaching the agent. Now the API server lets POST .../v1/chat/completions arrive up to AIBRIDGE_API_MAX_TRANSPORT_MB (default 256; other routes keep the request cap, also chunked), keeps inline images only in the last user message, replaces each earlier one with "[image sent earlier in this chat, not repeated here; the file is /openwebui-uploads/<id>_<name>]" (matched by size + sha256: Open WebUI builds the data URL from that file), and only then applies the request cap with the translated 413. The session fingerprint uses the first message as sent, so a chat keeps its Hermes session. Layer: the Hermes API server, because Open WebUI calls it directly on every stack (no router or nginx on that path), it ships in the image for all stacks and guests, and the build fails if Hermes changes the hooked code. Tested against the pinned Hermes's real api_server modules with aiohttp in a throwaway container: 12 x 10 MB photos + text (168 MB) reach the agent in 1.2 s with 11 placeholders naming their files and the last photo intact, same session id as the chat's first request; 10 photos in one message still get the Russian 413; other routes keep the 96 MB cap (`8c3129b`)
- Confirmer, stack side: the circuit test is `gateway web confirmar ["TEXT"]` (action prueba, works without a site) instead of a verb of its own. A new verb needs a capabilities line in every agent's prompt, and with it the worst-case SOUL was 32050 characters, over the 32000 pin (soul_size_selftest); the generic step stays as confirm_ask() for later actions (`534cc51`)
- Web chat 413 in the person's language with what to do: a chat with 12 photos lost 11 messages behind an English "Request body too large." (Open WebUI shows the error's message as is). patches/api_max_request.py now also rewrites both 413 answers of the API server's body-limit middleware: /idioma, else the stack's lang, else Spanish; it says the message did not arrive, to open a new chat (files are kept) and to send a few photos at a time (`4de88c4`)
- Confirmer, stack side: a token or address the confirmer refuses (401/403) while waiting is said at once instead of waiting out the whole bounded wait; selftest for a revoked stack token (31 checks) (`dfc03f4`)
- Confirmer (SEC-POL-13, S5): the person's yes for production comes from outside the agent's container (`fb99e21`)
- GPU wake (N7): a GPU job wakes a GPU host that suspended itself, the way the door and `escritorio abrir` do. Before, a sleeping host's gate did not answer and the job fell back at once (a voice note failed with no Groq key, speech went to the cloud, an image said "GPU: off"). ops/gateways_sync.py now writes the host's wake_url (http only) into its "gates" entry; when gate_ready() finds that gate silent, gpu_wake() calls the wake service once per command (reason <stack>:<kind>), waits for the gate's /healthz (45 s for stt/tts, 60 s for llm, 120 s for the heavy kinds), then the normal service start runs. Only a machine silent on the gate's port is taken as asleep (refused/open = awake with its gate down: no wake, no wait). Several jobs of one stack wake it once (a marker per machine under a flock, 3 min); an idle-time unit never wakes a host; without wake_url, or when the wake fails or times out, the old fallback runs unchanged and the failure line says HOST:asleep. A voice note's own request gets what is left of 140 s, so wake + start + job stay under the provider's 150 s. One metadata line per wake (gateway=gpu_wake, host, kind, ok, seconds, shared or error). escritorio reuses the same wake_call helper. Tests in gateway_gpu_wake_selftest.py (34 checks: asleep -> wake -> job for stt/tts/image, no wake_url unchanged, wake service failing, timeout, once per command, gate down, idle-time, 3 processes -> 1 wake, the marker, the voice deadline) and gateways_sync_gates_selftest.py; documented in GPU_MEDIA_TOOLS.md "A GPU host that sleeps" (`dc661be`)

**Hosts (waker, deploys, timers, GPU host)**

- Selftests: the gate test moves a fake clock instead of sleeping, and the repository config guard ignores branch bookkeeping (`e2f1631`)
- Prompt budget: early warnings before a limit fails. ops/prompt_budget.py holds the SOUL budget and prints, offline, the worst-case SOUL margin and per model the fixed prompt (SOUL + index + facts + full extra, Hermes's own text, the skills list with every pack on, both memory files full, the tool schemas) as a share of its window; --live on the Docker host does the same from the router's evaluation rows (sys + tools chars, chars per token measured per model, largest prompt answered, smallest refused as too long) (`fd96e0c`)
- Web chat 👍/👎 count as model verdicts (ops/web_ratings.py): a thumb in Open WebUI was only a row in its feedback table, so web-only people's verdicts never reached model_scores. Every telemetry collect reads the ratings of stacks whose web ran (in the open-webui container, or its persisted copy through a throwaway read-only one; only numbers and hashes leave SQLite, never the reason, comment, snapshot or any message), matches each to the last cloud call between the rated answer's start and the next message or the rating (chat_message, or the chat JSON inside SQLite for older chats) and appends the router's feedback line to ops/web-ratings/<stack>.jsonl (changed vote keeps its model, a vanished rating is a 0, an unmatched home-model answer is kept with model null, sharing level nada writes nothing). model_scores reads those files with the evaluation logs. Offline selftest with a fake Open WebUI database (`f7518a0`)
- Early alert: a web chat message that never reached the bot alerts the operator (category `rejected`, weight 3: one is enough). The collector reads each stack's Open WebUI log (the `open-webui` container of its `web` list in stacks.json; `docker logs --timestamps --since`, bounded to 16 MB / 30 s, works on a stopped container), counts "Error processing chat payload" (one per lost message) and labels it with the API's "HTTP <code>" logged just before it; only the timestamp and the code leave the reader. The alert reads "web messages refused before reaching the bot x2 (HTTP 413)" and goes to the ops bot like every early alert (ops/lib/notify.py, its cooldown and resolve). Read-only against today's host: 4 such 413s on one web stack in its current log, none on the others (`53b3204`)
- Body-size limits of the web path, checked layer by layer (ops/body_limits.py): nginx front, the photo box Open WebUI stores, Hermes's transport and request caps, router (none). It fails when the transport cap is below the request cap, when a photo Open WebUI already shrank (worst case RGBA PNG as base64, plus 1 MB of text) does not fit the request cap or nginx, when a cap below nginx's refuses in English (Open WebUI caps neither photos per message nor per chat), or when the transport cap needs more than half the brain's memory. The selftest checks the repo's three shapes (main stack, per-person stack, guest) and each rule; after_batch runs it live per stack (docker inspect of the brain, the box read-only from Open WebUI's database). Run read-only against today's host it flags every web stack: their running 96 MB cap refuses in English (`6b8862d`)
- Autotune report: what each bot has switched on but does not use, and what it costs (read-only, step 1 of AUTOTUNE.md) (`ec0003f`)
- Waker: an always-on stack's update sends no 💤. The recreate brings it straight back up, so the person got a sleep note from a bot that was running again seconds later (disenador, 2026-11-29); the log said it stayed asleep. On-demand stacks keep their note (`6e8616e`)
- after_batch: a guest's brain is read from stacks.json (guest-prueba was 'no brain container'), and the deploy's asleep check waits up to 3 min for the waker to put recreated brains back to sleep (right after a deploy five stacks were reported still up and were asleep a minute later). Changelog: a6253ee deployed (`352c9e4`)

**Docs and tests**

- Reach web-only people: the operator decided no email channel (2026-11-30) (`bad71a4`)
- Reach web-only people (design): Open WebUI 0.11.4 can show notices but not reach a closed tab (no service worker or Push API, and it unregisters every service worker of its origin on updates; user webhooks carry the answer text and refuse LAN targets), so a notify(person, kind, text, link) on the always-on VM writes every notice to an inbox and rings the person's channels in order (Telegram full text; own Web Push on a separate origin, ntfy or email with a generic line). Build order with hours, push as the doorbell and a passkey page for the confirmer's yes, open questions for the operator (`c12a803`)

## a6253ee — 2026-11-29

Image 8485d2e76333. Replaces 0b5aab6. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Agenda and aviso times in the person's zone: _agenda_when used the container's clock, and the containers run in UTC, so a notice said "hasta 02:22" at 23:22 local (gateway agenda lists had the same offset). Now HERMES_TZ, else the agenda's zone (`a6253ee`)
- Output hook holds the stream unless the person's verbosity is detailed: replies arrive as the final answer only, so the web chat no longer streams text the model writes before a tool call (an English reasoning line reached a web-only person) and an answer the scrub or the link filter changed is shown once, not twice. Read from /workdir/.prefs.json at boot like the mid-turn narration; AIBRIDGE_HOLD_STREAM=0/1 forces it; a Hermes without hold_stream registers as before (`4889427`)
- Jobs plugin: a compaction summary the model replays as its answer never reaches the person. Checked on the pinned Hermes: the summary itself is never sent (the summarizer is an auxiliary call that streams nothing, history views drop the carrier, the chat only gets a short "compacted" status), but the carrier can sit in the model's context as an assistant message, and Hermes's own comment at its end marker says weak models replay it as their output; the 2026-11-24 chat review saw one as a bot message. The one output transform (transform_llm_output) now cuts it (step 2a, every platform): Hermes's prefixes, end marker or merge delimiters, or 4+ template headings of which 2+ are the template's own (Completed Actions, Active State...); the answer after the end marker is kept, else one line in the person's language asks them to say it again. A warning with the cut size only. On a surface that streams (the web chat), text already streamed before the final is not recalled. jobs_plugin_selftest.py: 8 new checks (45) (`555f272`)
- gateway aviso: a promise to write later is backed by a real watcher with an id (N8). Bots promised "te aviso cuando llegues", "te escribo a las 18", "te mando cuando termine" with nothing behind them. `gateway aviso hora HH:MM [DD/MM|mañana] "TEXT"` and `en N[m|h] "TEXT"` write a one-shot recordatorio in the person's agenda (via "aviso", due time; the always-on runner sends it within its 5-min tick without waking the stack); `fin "TITLE" --pid N|--archivo PATH|--trabajo ID` and `llegada PLACE [--radio M]` write a job file that jobwatch reads every 5 min (a ledger job's end, the first live-location point inside the radius, a track silent for 30 min ends the watch and says so; messages in the person's language); `lista` and `borrar ID`. Refusals with exit 3 when nothing could write on its own (no Telegram, agenda runner off, jobwatch missing, no live location in the last 15 min) tell the model not to promise. Ids never reused, at most 10 job-file avisos (each keeps the stack awake), log line with sub and exit code only. The jobs block (trabajos.py) lists every live aviso, soonest first, even with an empty ledger, as the only things that will write on their own. Skill rule in job-notify (base pack): the words only with an aviso id or a notify_on_complete/delegate_task started in the same turn, else say what the person can do; maps, long-tasks and cron-policy point to it; the announced-action nudge names it. chat_review counts promise phrases (es/ru/en) per turn, backed or not, by phrase name only. The capabilities index stays within the SOUL budget (the aviso row is the reminder line; three rows lose words their command already says). Selftests: gateway_aviso_selftest.py, ops/chat_review_promises_selftest.py (`0b8943a`)
- Reply language: a person who writes Spanish with voseo gets answers in voseo. The 2026-11-24 chat review found voseo and tuteo mixed in the answers to a person from Argentina. The aibridge-jobs plugin's reply-language line (pre_llm_call, every stack, routed or pinned) now adds one register sentence when the person's message uses vos forms (querés, podés, mirá, decime, sos; only forms whose spelling differs from tú, accented or not): "use vos forms all through the reply, never tú forms". The session keeps its last clear register in memory, so a short "ok" keeps it; a message in tú forms drops it; Russian or English replies never get it. No SOUL change. reply_lang_selftest.py: 19 new checks (103 in all) (`0fb4c07`)
- Hermes patch telegram_media_grace: a photo or file sent a few seconds after a text joins that text's turn. In the 2026-11-24 chat review a drawing arrived 2 s after its request and the bot answered the text alone ("¿qué dibujo?"). Hermes already pairs a text with the attachment that follows (telegram_text_photo_pairing: the media handler claims the pending text, the image absorbs it), but a short text flushed after 0.18 s, before a phone finishes uploading. Now a text-only batch waits AIBRIDGE_TG_MEDIA_GRACE_S (default 3.0, clamped 0..6, 0 = upstream) before it flushes; an attachment from the same person in that window becomes one turn with it through Hermes's own code. Cost: ~3 s before a text-only Telegram turn starts (web chat untouched); two texts within the window also become one turn. The patch aborts the build if the pairing code is gone. telegram_media_grace_selftest.py (17 checks, stand-in); checked on the real adapter in a throwaway container of the current image: photo 2 s later = one turn, 3.8 s later = two, grace 0 reproduces the bug, another sender's photo never joins (`1aca536`)
- Plugin scrub: drop stray CJK/kana/Hangul fragments from every answer, not only local-first ones (`3e6901c`)
- Router: the idle note never holds a message. After 5 h without a message the router used to answer with a question ("Pasaron N h... /new... contestá seguir, tu mensaje queda esperando") instead of the answer; in the 2026-11-24 chat review an urgent request waited 6 minutes behind it. Now the model answers at once and the note (one paragraph, /new explained, nothing to type) goes in front of that answer like the release notice (turn_notice, idle first, shown once per turn). strip_idle removes the note's paragraph from the stored answer so the model never sees it but keeps its own answer; an older reply that was only the question is still dropped with its "seguir". A person at the critical verbosity level gets no note (NOTICES.md row added). router_selftest and router_smoke updated (note in front, streamed, Russian, next turn clean, critical level) (`85478fc`)
- Router scrub: also drop short spaced CJK/kana/Hangul fragments in Latin/Cyrillic prose (`ba28326`)

**Hosts (waker, deploys, timers, GPU host)**

- Waker: a test wake for a test bot, and the sentinel's Telegram errors say their HTTP status. A bot cannot write to another bot, so the Telegram wake path could only be tested by the operator typing. For a stack with "test_wake": true in stacks.json (explicit opt-in, only a test bot), ops/wake/test_wake.py <stack> writes ops/wake/<stack>.test_wake; the waker takes it within ~5 s and runs what a message from the first allowed person runs (nap notice to that chat, wake service handoff, wake() with its RAM check and boot, "ready after N s (test)", the checkmark, hooks with WAKE_REASON=test), skipping only the Telegram polling. Reason "test" in the log, bus and telemetry; never a person's use (no last_human, no warm period, no end of an always stack's suspension; the person-facing hooks skip it). An awake stack answers already_up, one at a time host-wide, stale/malformed/symlinked requests and stacks without the opt-in are refused. The outcome goes to <stack>.test_wake.result.json, which the CLI waits for and prints. tg_error_text() logs "HTTPError 409: <Telegram's description>" instead of just "HTTPError" in the sentinel and sendMessage, never the URL or token. Selftest: ops/wake/test_wake_selftest.py (45 checks) (`9d1c252`)
- Places: the machine's wallpaper is a PNG drawn with PIL (LOOK 3). The place images carry no SVG loader for gdk-pixbuf (librsvg2-common), so xfdesktop could not open wallpaper.svg and showed only the background colours, never the name; seen on a recreated games place with the LOOK 2 stamp. The same drawing (gradient, the name at 150 px, label and purpose) is written as wallpaper.png and set as the backdrop; the SVG stays as the drawing's fingerprint and is the fallback without PIL or the font. Checked on a live games place: the name shows (`f9ffe71`)
- Places: the Steam launcher is called Steam once Steam is installed, and the machine's name reaches the background of existing places. Debian's steam-installer names its launcher "Install Steam" (and translations) even after the client is set up; place-desktop-links renames it to Steam when steam.sh is in the person's home (before the first run it keeps the installer's name). place-desktop-style stamps desktop.applied with a LOOK number: a stamp written before the name was drawn ("moderno") matched the choice, so the look was never applied again and no place got its wallpaper.svg; now an older stamp applies it once. desktop_style_selftest.py in the battery (`93aef73`)
- Sleep hook 60-analyst skips a guest (guest-<name>): the analyst refused its name with rc 2 at every sleep of the waker-managed guest (`f97dc66`)
- A guest the waker manages is recreated and checked like a stack: recreate_hermes.sh knows guest-<name> (guests/<name>, latest, its nonroot override), so redeploy_router.sh, which recreates every stacks.json entry, handles it (asleep: recreated; awake: an update note). Whoever starts it outside the waker holds ops/wake/guest-<name>.recreate.lock while checking, else the waker puts it back to sleep within seconds: provision_guest.sh (until the API answers), the pipeline's guest stage (until /health), after_batch's guest /health check and its --chat check (which starts an asleep guest first). The deploy stage's own guest restart is skipped when the waker manages it (`6ecc45e`)
- Guests in the waker and with GPU gateways: a guest (guests/<name>, one Hermes container, Telegram only) can now sleep and wake like a stack and use the GPU hosts for voice notes and images. The waker accepts a brain-only stack (no "web"/"front"/"bind": no page, no listener, web_up() is False so the idle rule judges the brain alone, a web wake never wants a web tier); stacks_add.py --guest <name> writes that block (guest-<name>, its persist folder, telegram_env from its .env). The guest compose mounts guests/<name>/gateways at /etc/aibridge read-only (provision_guest.sh makes the folder, also for an existing guest), and gateways_sync.py writes a master "guest:<name>" entry there ("voice" skipped: a guest has no voice container; a guest with no folder fails alone; the pinhole note also covers stt, tts, image and gates). guest_brain_only_selftest.py in the battery (`de69165`)
- GPU host: transcoder runs as the service account too (GPU_SVC_UID), like imggen, vidgen, vidpost, mosher and llm: its work files go to a fresh mkdtemp under /tmp and the NVIDIA device nodes are open to every uid; tested as uid 2900 with h264, hevc (NVENC) and av1 (CPU), scaling, flip, cut and no audio (`605628b`)
- The answer to a message that finds the bot asleep is the operator's wording: "😴 Me eché una siesta, dame 25 segundos y estoy" (ru "дай мне 25 секунд, и я на месте", en "give me 25 seconds and I'm here"), the time in words with each language's plural (Russian accusative after "дай мне": 1/21 секунду, 2-4 секунды, 5-20 секунд); nap_text_selftest covers it. deploy_ops also ships the shared compose files of stacks/ and guests/ (the only files git tracks there; each person's folder is never sent): they went by hand, the S7 overrides by scp (`558ad65`)
- GPU host voice services without root: run_services.sh learns STT_MODELS_DIR / TTS_HQ_MODELS_DIR (a host folder for the model cache) and TTS_HQ_ENGINE (chatterbox or kokoro); with GPU_SVC_UID and a folder set, stt and tts-hq run as the service account with the models read-only and Hugging Face offline, and tts (Piper, voices in the image) runs as that account too. Kokoro's image installs spaCy's en_core_web_sm at build time, pinned by hash: misaki pip-installed it from the internet at the first English request, which a non-root service cannot load (500) (`3a670d2`)
- container_hardening: a non-root agent (S7) is judged by its capability ceiling (CapBnd), with no effective capability allowed, as SEC-CONT-3 says; judging its empty effective set flagged the non-root guest as 'missing capabilities' (after_batch docker_host.isolation, a false NEW failure on the 0b5aab6 deploy) (`d0852bb`)

**Docs and tests**

- Architecture doc: the output hook's five steps in order after merging the scrub and the summary guard (`462043b`)
- Changelog: 0b5aab6 deployed (the guest runs as uid 10001; stacks still root; disenador, hereug, hernik pending until idle) (`443834a`)

## 0b5aab6 — 2026-11-29

Image 5f05ac2c6e0e. Replaces 82a3005. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- S7 on the guest, two more findings: the agent uid is now named in the image (hermes-agent, home /root) and the overrides set HOME=/root, because without a passwd entry Docker gave the container HOME=/ (Hermes wrote to //.hermes and failed) and ssh refused to run ("No user exists for uid 10001"); the build step checks the passwd home and runs hermes and ssh as the uid. ops/stack_nonroot.sh now holds a person stack from the waker (its .hold and recreate lock), stops the container BEFORE changing owners and recreates it itself: a container still running as root wrote its state back on its way down as new root-owned files the agent could not read (.env, config.yaml, state.db). On the guest, with both fixed by hand, the smoke test passes but ssh, and no permission error was logged since its start (`0b5aab6`)
- S7: the agent uid also gets the install's small state files (facts.json, selected.json, the .lock files of installs/ and tools/, 0600 root's) and the pm-runtime folder: without them Hermes refused to start as 10001 on the guest ("no dependency environment is committed for this install"); the guest went back to root at once. The image step now ends by starting hermes as AGENT_UID, so an image the agent cannot start in fails at build time instead of on a stack. Trialled in a throwaway container: the gateway boots as 10001 with no permission error (`6cd8f57`)
- Job lists only from checked, dated postings (hereug review 29/11: a list built in a minute from search results had 3 of 4 offers closed or a month old, said "every URL checked by hand" next to "the page does not open, check before applying", and asked the person to check whether one was still open). buscar-empleos reads each posting's age, from the board's schema.org JobPosting (datePosted, validThrough) or a "posted N days ago" line of the posting itself in en/es/ru (cut before "similar jobs"), prints it with every verdict and drops as `vieja` what is older than --max-dias (21) or past its closing date, in --revisar and in the search alike; the nightly check treats `vieja` as a rejection. SKILL_job_search: rows only from ✔ lines of --revisar of the same turn with the date it printed, unchecked links in a separate part and never handed to the person to check, excluded postings not shown at all, no "I checked" without a tool result of the turn, and fast means one batched check, never skipping it. The night summary on the web chat is framed (🌙 in front, a rule after it): glued to the answer it read as part of it (`dfd533d`)
- Security policies: SEC-POL-17 and SEC-POL-18 (operator rule, 29/11). Start from the upstream's secure path and research before choosing how to install, run or build on a component: read its security and deployment guidance and its official image, take that path unless a written reason says otherwise, and keep a short research note for anything that handles untrusted input or credentials. A baseline item left out has an owner, a measured (not assumed) cost and an end date, written where it applies and in the operator's register, reviewed every security round. SEC-CONT-1 points to both: an official image that runs as a non-root user means "needs root" is a choice, not a constraint (`00dd974`)

**Docs and tests**

- Changelog: 82a3005 deployed (stacks asleep updated; disenador, hereug, hernik pending until idle; no stack runs without root yet) (`e0acb7d`)

## 82a3005 — 2026-11-29

Image c0a416216140. Replaces 699b867. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Least privilege for the agents, stack by stack (S7, SEC-POL-16): a stack or guest whose folder holds the marker `nonroot` runs its agent as uid 10001 instead of root, so a process that broke out of the container is not root on the host. HOME stays /root (hundreds of paths name it); the image gives that uid only what Hermes writes at run time, measured on the guest: the state folders and top-level files of ~/.hermes, the install's leases and locks, ~/.local, ~/.config, ~/.npm, ~/.ssh, ~/.cache. Its code (hermes-agent, tools, installs, /app, the system Python) stays root's and read-only to the agent, so it can no longer patch Hermes or pip-install into the system; the bytecode is compiled at build time and the checkout's fingerprint recorded, since at run time Hermes wrote nothing else there. Only ownership changes in the layer, never the 3.5 GB of code; a stack without the marker runs as root, unchanged. stacks/nonroot.override.yml (and guests/nonroot.override.yml) set the uid; recreate_hermes, provision_stack, stack_voice, stack_tgapi, provision_guest and the pipeline's guest steps add it when the marker exists. The stack's nginx gets DAC_READ_SEARCH there, since it serves the 0600 files the agent writes to /web-outputs. ops/stack_nonroot.sh on|off|status records the owner of every entry of the stack's writable folders, gives them to 10001 from a throwaway container (the host account has no sudo) and writes the marker; off puts them back. hardening_smoke.sh checks the non-root expectations (not root, code and /app read-only, no system pip, state writable, nmap -sT instead of the raw socket tools that go away on purpose). Selftests: nonroot_owners_selftest.py, and hardening_override_selftest.py for the merged compose, the uid matching AGENT_UID and the names the script refuses (`82a3005`)

**Hosts (waker, deploys, timers, GPU host)**

- GPU services, least privilege (P14/P15): stt, tts, tts-hq and llm now run like the others, with no capabilities, no privilege escalation and a process cap (they had Docker's default capabilities). The services that run as a user (imggen, vidgen, vidpost, mosher, llm) take GPU_SVC_UID/GPU_SVC_GID from host.env, a host account of their own without login; unset they keep uid 1000, which on a desktop host is the operator's own account, and run_services.sh says so. With it set, the llm prompt cache folder becomes 1733 so the service writes and the gate, its owner, still deletes the expired files. gate_selftest: the docker stub can log the full arguments, and checks for the hardening, the uid, the /work tmpfs owner, a bad uid and the slots folder modes. The seams map reads the ports of stt, llm, tts and tts-hq past the new options (`68ba284`)
- vuln_watch: VULNWATCH_ALLOW_HTTP is read from ops.env like the other settings (it was read from the environment only, so a LAN http Zabbix set in ops.env was refused as cleartext); tests for both (`4aceb19`)
- Container escape, made visible (operator 29/11: a legitimate user must not break the system from inside a bot and leave its container). after_batch now checks every running bot container on the Docker host against the hardening profile (ops/container_hardening.py: no new privileges, pids limit, only the 7 capabilities), and in one line whether their processes run as root: today all do, so root inside is root on the host after an escape; it fails until least privilege (S7) is done. vuln_watch's vendor table gets the container runtime from Docker's own repository (docker-ce, containerd.io with runc) under the vendor names KEV uses, since a flaw there is how a process breaks out; Debian's own docker.io/runc/containerd stay with the security tracker (`dc279ea`)
- Closing by itself (K4): every deploy ends with the round's close. ops/closing.py prints one block: each repo's uncommitted files and commits not pushed (this one and the operator's others, CLOSE_REPOS in the untracked after_batch.env), the deploy's rc (3 = awake stacks left to the waker), after_batch.py with NEW failures apart from the known ones, and a wait of up to CLOSE_WAIT_MIN (25) until the machines in CLOSE_MACHINES (pve4, aishur) sleep, read from the wake service's /estado on the always-on host, never by ssh (a login counts as activity and keeps a host up). It ends with "CIERRE OK" or what is pending; with NEW failures the block also goes on stdin to CLOSE_NOTIFY_CMD (the operator's ops bot; nothing is sent when it is unset) and it exits 1, which never changes the deploy's own rc. pipeline.sh runs it after a full deploy (rc 0 or 3) and a hosts-only one; CLOSE=0 skips it (the canary selftest runs the real pipeline with it off). Before, after_batch was run by hand after each deploy. closing_selftest.py: throwaway repos, a fake /estado and clock, the after_batch parsing and the verdicts (`9453df6`)

**Docs and tests**

- Changelog: 699b867 deployed (8 stacks; disenador, hereug, hernik pending until idle) (`646dce9`)

## 699b867 — 2026-11-29

Image 2d409d0a3707. Replaces 6681731. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Router (N14): each cloud model's real window, learned from its own refusals. The router announces one window for every cloud model (106,496 on a cloud_direct stack), but they do not all take that much: the largest prompts accepted in real use went from ~99k (super) down to ~64k (deepseek-v4-flash), and a model that refuses a long prompt cost a failed call on every request that size, the compaction summary included. A 4xx whose reason reads as "too long" (context length, maximum tokens, token limit) is now told apart; the router keeps the estimated size and skips that model for prompts at least that big, going on to the next one at once, while smaller prompts still go to it. Kept in memory per router process. Tests in router_selftest.py (`99354c3`)
- Games place (K7): "? está corriendo" names the app instead. The host's state lists a running app by the name in its game inventory, and an app the inventory does not know (a tool, a game outside the libraries it reads) came back as "?". lugar estado now says "Un juego que no está en la biblioteca (Steam app N)". The other two K7 items are not code: pantalla/juegos answer 403 because the place's "assistant" switch (.settings.json on the host) is off, and the bot's Zabbix token is refused by Zabbix's own permissions; both are the operator's settings (`e865347`)
- Desktop places (K5): `escritorio abrir` wakes a sleeping host the way the door does. Before, the bot said "asleep, ask the administrator" while the door woke the same machine with one click. A host entry may carry `wake_url` (the wake service's /despertar?maquina=HOST); gateways_sync passes it (http only) with every desktop place on that host. When `abrir` cannot reach the host, the gateway calls the wake service once (with a reason, escritorio-NAME), says it is waking it, and retries the start every 5 s for up to 150 s; a host still down is said once, never looped. Without a wake address nothing changes; with one but the wake service out of reach (the stack needs a firewall pinhole to it) it says so and offers the door. `estado` on a sleeping host says that abrir wakes it. Tests in gateway_escritorio_selftest.py and gateways_sync_gates_selftest.py (`ff24b02`)
- Website (K2): a real publish stamp. The bot used "Build: 20261121-0405", a line it had typed into a page once, as proof of what was online; it never changed. `gateway web publicar` now writes build.txt with the UTC time and a random code whenever there is a real change (a stamp alone is never published), so every published commit carries a line no other commit has. The live check reads it first (never left out by its cap of 8 files), and `estado` compares the stamp the site serves, read with no cache, with the repo's: "= el del último commit ✓" or "todavía NO muestra la última publicación", for the preview and for production. Lives in the person's repo, so the publisher on the other machine needs no change; HTML is still compared by lines without Cloudflare's /cdn-cgi/ and e-mail rewrites. The skill says build.txt is the proof and never to type one by hand (`60f641f`)
- Website (K1): "is it live?" is answered from the record, not from memory. /produccion runs `gateway web produccion` in the background from the controls plugin, outside the chat, so the bot never saw the outcome: a site went live at 05:18 and the bot said "not published" at 05:24 and 05:29. `gateway web estado`, which the skill runs first every time, now says (on a site with a preview) when production already has everything the preview has, with that commit and its time, and adds one line about the last /produccion from .produccion-run.log: published and verified, still running (under 10 minutes, no output yet), or not published with its last line. The skill tells the bot to answer from that line (`8cb39c5`)
- Reply language (I1): "auto" now follows each message instead of adding nothing. With /idioma auto the router put no note at all and the model was left to the SOUL rule; a person who writes Russian and Spanish got some answers in both. Now every message of the person gets the note of the language it is clearly in; an unclear one ("ok", a link) keeps the language of their last clear message in the conversation, then the stack's. The same chain applies when nothing is chosen but the stack has a language (an "ok" after Spanish on a Russian stack is answered in Spanish, it was Russian). A message's note depends only on it and the messages before it, so the replayed history stays byte-stable for the prompt cache. With no choice and no stack language nothing is added, as before; a chosen language and the person's explicit tag still win. The key notice follows the same rule (`bc3952f`)
- Approval card (K13): it says whose turn it is, and no "typing..." under it. The card waited for the person, but its header ("Hermes wants to run a command that needs your OK") read like one more line of the bot's narration and Telegram kept showing "typing...", so the bot stood still for minutes while the person thought it was working. A build-time patch (patches/approval_your_turn.py) changes the header in en/es/ru to "⏸ Your turn: I won't go on until you choose" / "⏸ Te toca: no sigo hasta que elijas" / "⏸ Ваш ход: не продолжу, пока вы не выберете" (the command, the reason, the buttons and the 5-minute expiry are unchanged), and makes the tool-progress bubble's typing restore respect the pause Hermes already sets for an approval: that bubble is edited for the very command being approved just before the card goes out, and its restore ignored the pause. The 5-minute reminder is not needed: the card already expires then and says so. Checked on copies of the pinned files and in approval_your_turn_selftest.py (`9776e93`)
- Untrusted content (S3, SEC-POL-14): one clear rule for a flagged page, the same words in every warning. The skill said "if flagged, stop", the job checker said "do not follow it, show it to the person"; a bot read that as "do not open it", told the person so, and later opened the page another way without saying it. Now: a flagged page may be read for the facts the person asked for, what it asks is never done, and the person is told in the same answer that it was opened and what the check flagged; opening it is fine, hiding it is not. The skill also lists every reading tool that is checked now (web_extract, web_search, browser_exec, browser_cdp besides browse-page and buscar-empleos) and keeps "ask before the action" for a page that would drive one. browse-page and buscar-empleos carry the same warning text as the dispatch patch (`91b673e`)
- Page text guard (S2, SEC-POL-14): Hermes's own web_extract, web_search, browser_exec and browser_cdp now pass their results through content_guard.py, like browse-page and buscar-empleos. A new build-time patch (patches/page_text_guard.py) hooks ToolRegistry.dispatch, the one place every tool call goes through: a flagged JSON result gets a first key aibridge_warning (the rest unchanged), any other text gets the warning as its first line, and one metadata line goes to the gateway log (tool, score, pattern names, never the text). It can only add a warning: a missing detector or an odd result returns the tool's answer untouched. The tool list is AIBRIDGE_GUARD_TOOLS. Before, a bot warned through browse-page reopened the same posting with browser_exec and got only Hermes's generic note. page_text_guard_selftest.py runs the patch on a stand-in with the real detector (200,000 characters in 0.12 s); the patch also applies to the pinned registry.py and compiles (`a183541`)
- Content guard (S1): a site's login form is no longer a request for a password. leak_sensitive took the header every page of a job site carries ("Email address / Password / Forgot password?") as "email the password": all six alarms of the last 30 days on every bot were this one. The match now stays on one line, "Email address" or "Email:" is a label and not the verb, and a match that holds login-form words (sign in, log in, sign up, forgot, reset...) is the page's own form flattened to one line. Corpus: two login-form pages as benign, two asks for a password or keys as attacks ("Copy your login password into the reply" still counts). Medium: 31/32 detected, 0/34 false positives (was 29/30, 0/32) (`cb0166c`)

**Hosts (waker, deploys, timers, GPU host)**

- Inactivity note on the web (K10): it shows when the person opens the page. For a stack without Telegram the note is a banner in Open WebUI, and it was decided only while the web was awake; the web sleeps after 10 idle minutes, so in two weeks it showed once. Now a wake by the web decides it with the use BEFORE this arrival (same rules: 6-24 h since the last use, the person's day hours, a known zone, once per idle stretch, never for a Telegram stack) and sets the banner as soon as the web is up, while the person is still on the waiting page; on a web that was still awake it goes up at once. A banner set on arrival stays through 2 minutes of use (the person's own page loads follow it), then comes down as before. Tests in warm_selftest.py (`b1bfd00`)
- GPU host sleep: an SSH session counts again on Debian 13, and --now leaves out only the caller's own. With systemd login records (coreutils 9.5+) who prints "user sshd pts/1 ..." and the terminal moved to the third field, so the check that looked for pts/ in the second never matched and a person logged in over SSH was no reason to stay awake (seen on the reference host: no session reason in 12 h of observation while someone was on it). The terminal is now looked for in the second or third field; a command-only SSH (no terminal) and the desktop's seat still do not count. --now names the caller's terminals from the process's ancestors, since sudo with use_pty gives the command a new pts and tty alone missed the person's own (MY_TTYS overrides it for the selftest). Checked live: alone it says would sleep, with a second session open it stays up with session:1 (`59e25f5`)
- GPU host sleep: check now and why. gpu_host_sleep.sh --now answers at once instead of waiting for the timer ("would sleep" or "stays up: reasons", exit 0/1): it measures the network for 10 s on its own sample, does not count the caller's SSH session, and writes nothing (no observation line, no idle count, no net.prev, an expired mark stays), never runs the before-sleep tasks and never suspends. gpu_host_sleep.sh --why [H] sums up the last H hours of observation.jsonl by reason (minutes, from/to, longest run, the detail seen most), the longest quiet run and the idle count's peaks in active mode. Selftest cases for both (`b4335f9`)
- Small fixes from the pending list. after_batch checks the published door two ways (the program on the door machine has the repo's sha256, the live login page read with no cache carries the repo's design mark; DOOR_SSH and DOOR_URL in the untracked after_batch.env), with after_batch_selftest.py. Places run with --ulimit core=0: a crash leaves no memory dump in the person's home (a 39 MB one sat in a games place). The deploy's skipped-stack line says what the waker really does: a note only when it has to stop a brain kept awake (Telegram, day hours); after the stack sleeps the update is silent (`683d6cb`)
- deploy_ops: units the host masked (a link to /dev/null) or lists in its git-ignored ops/host-skip-units are neither copied nor enabled. zabbix-hook and gpu-watch moved to the always-on host and are masked on the Docker host on purpose, so --apply wanted to install them again at every run and could not be used there; the dry run now names the skipped units (`472d57c`)
- Free, automatic checks for what the 29/11 review found by hand. The analyst (no LLM, at each sleep) reads the compactions Hermes logged for the new conversations (session, tokens kept, seconds of the summary call, trigger: numbers only) and the configured compression.threshold, and reports compaction_loop (4+ in one conversation keeping 60%+ of the trigger), slow_compaction (median summary call 30 s+) and threshold_noop (a threshold under Hermes's 0.75 floor does nothing); on hernik's real data it finds the 28-compaction conversation (49k kept of 64k, 2,315 s, median 79 s). after_batch checks two ways that every stack booted `latest` and that every awake router announces the window it should (106,496 cloud-only, 81,920 with a home model). deploy_ops no longer installs the build machine's registry-gc units on the Docker host (that copy failed at every run since 11-27) (`873ae99`)

**Docs and tests**

- Website (K2) test: a publish that changes only Pages rules (_headers) is verified now, through its build.txt stamp; it was 'UNVERIFIED' because nothing the site shows had changed (`699b867`)
- Changelog: 6681731 deployed (8 stacks; disenador, hereug, hernik pending until idle) (`691200a`)

## 6681731 — 2026-11-29

Image 5847bc949a37. Replaces 7d8011f. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Compaction room and a lighter fixed prompt. The router tells Hermes a 106,496-token window on a cloud-only stack (ROUTER_CLOUD_WINDOW; 81,920, the home model's, elsewhere): Hermes floors its trigger at 75% of a window under 512k and at 64,000, so with 81,920 the trigger stayed at 64k whatever HERMES_COMPRESSION_THRESHOLD said (0.7 changed nothing), and a compacted conversation, which keeps ~41-53k, compacted again every 2-3 minutes (28 times in one on 28/11); now ~79.9k, about twice the room. Largest prompts answered so far: super 99k, ultra 94k, mimo 91k, deepseek-v4.1-flash 76k, deepseek-v4-flash 64k; a refusal fails over. manage_connections is deferred behind tool_search again (~3.9k chars, no call in 30 days on any stack; Hermes defers it by default). Eval rows' sz gets ntools and the six heaviest tool schemas by name, to choose the next deferrals from data (`6681731`)
- Router: Hermes's own calls with no tools (compaction summaries, titles, memory reviews) go first to nemotron-3-ultra (AUX_FIRST), not to the stack's best conversation model. Measured over 15 days of every stack's eval log, compactions (aux, 15k+ prompt tokens): ultra median 5.5 s / p90 22 s, super 11.8 s / 90 s, deepseek-v4-flash 19.8 s / 108 s; one conversation on 28/11 spent ~39 min in 28 compactions on super. A stack's gateways.json "aux_order" replaces the list ([] keeps the conversation order); gateways_sync passes it through. Same key rules: a model without the stack's key is skipped, the rest of the order stays as fallback (`8da4f92`)

**Hosts (waker, deploys, timers, GPU host)**

- Places: the games image build context lets in place-steam-autostart and its .desktop (the .dockerignore is an allow list; the build failed without them) (`ddcde71`)
- Places: a place can have its own RAM limit and swap (place.py mem NAME 12g --swap 4g, in .settings.json, applied live with docker update) instead of the one PLACE_MEM for all, after a games place with a launcher hit 9g and the OOM killer took Steam's UI; and whether the desktop opens Steam by itself is the place's choice (place.py steam NAME auto|no, default no; place-steam-autostart runs steam -silent from the session's autostart when PLACE_STEAM=auto). Selftest covers both (`931b191`)
- Shader preparation seen again: since the caches moved to the place's hostcache folder (2026-11-26) fossilize_replay runs on .../SteamLibrary_steamapps_shadercache-<hash>/<appid>/, which the detectors (place_control watch_prep, host_control /host/state) did not match, so no preparation was logged, shown at the door or counted as not ready; both accept the suffix now, and the gate selftest covers the hostcache path (`cca0d88`)

**Docs and tests**

- Changelog: 7d8011f deployed (`8710ff6`)

## 7d8011f — 2026-11-28

Image 495d99eb3da4. Replaces 23a4ac8. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Smaller job-search and website skills: each keeps a core with what almost every request needs (job-search 31.6k -> 10k chars, website 14.3k -> 9.7k) and moves the occasional parts to references/ read with skill_view when their case comes up; the core is sent on every model call while the skill is loaded. job-search also says how to answer fast on the web (no notice comes back; code runs without asking) instead of the old 'blocked on the web' lines. skill_refs_selftest.py checks names, files, the image copy and the core size (`7d8011f`)

**Docs and tests**

- Changelog: 23a4ac8 deployed (`5555cbd`)

## 23a4ac8 — 2026-11-28

Image e3213522304c. Replaces 805981d. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Skill updates reach existing stacks again: the baked list of the image's skills is written after the last step that copies skills; design-guide, frontend-design and ascii-art were copied after it, so start_hermes.sh took the persisted copy as made by the bot and an old version won on every stack (the image's new design guide never arrived). image_skills_list_selftest.py keeps the order (`8ebbaf1`)

**Docs and tests**

- Changelog: 805981d deployed (`23a4ac8`)

## 805981d — 2026-11-28

Image e4917af3e524. Replaces f2d037b. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Web chat background work told as it is: there delegate_task runs inside the turn (several tasks of one call in parallel) and a background command never sends a notice, so the bot answers at once, says how long, and asks the person to write again; it never promises 'te aviso' on the web. process_manage is no longer deferred (poll/log is the only way to read a background command there) (`805981d`)

**Docs and tests**

- Changelog: f2d037b deployed (`b329da7`)

## f2d037b — 2026-11-28

Image 133e0e82f7a9. Replaces 97a581e. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Faster compaction: the summary call runs with thinking off (auxiliary.compression extra_body), and HERMES_COMPRESSION_THRESHOLD sets compression.threshold per stack (default 0.5 as before); a browsing web turn compacted 4 times at ~75 s each because after one compaction the prompt already sat near the 64k trigger. The stack compose now passes HERMES_UNATTENDED_MODE, which start_hermes.sh read but never received (`f2d037b`)
- Web turns run terminal scripts like execute_code: on an unattended platform a command whose only findings are script execution (python3 -c, node -e, an interpreter heredoc) runs instead of being refused (patches/unattended_scripts_run.py, AIBRIDGE_UNATTENDED_SCRIPTS=auto); every detector match is checked, so anything else in the same command (delete in root path, pipe to shell, shell heredoc) is still refused, as are the hardline floor and deny rules; cron and -q keep their modes; selftest on the pinned file + image smoke check (`7b0204f`)
- Security policies: hard rules SEC-POL-13 to 16. A confirmation never comes from the agent's side (out-of-band confirmer outside the agent's container, single-use request bound to the person; Telegram button from a confirmer bot the agent has no token for, or a passkey on the web; a deny-list pattern is not a control); every page is read through the same guard, facts yes, obeying never, and the person is told; personal data behind one more layer; agents with the least privilege that works (`e41e147`)

## 97a581e — 2026-11-28

Image 02ff232e10d8. Replaces 549fbb6. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Done is checked two ways with a report by step (OBSERVABILITY 7.3, operator rule): gateway web produccion, when the preview and production are already the same, says 1. the repository (same commit) and 2. the public address read with no cache shows that commit's last change, and only both together say ALREADY LIVE; the live check sends no-cache headers besides its fresh query (`91ac873`)

**Hosts (waker, deploys, timers, GPU host)**

- Lane locks: the canary selftest copies ops/lib/lane_lock.sh into its sandbox (the pipeline sources it; its absence failed the push of 659a829), and LANE_LOCK_DIR moves the locks so tests that run the pipeline use their own folder and never wait for a real deploy (`97a581e`)
- One run per lane on the build machine: the test battery and each pipeline stage (build, smoke, guest, deploy and its canary steps) take a lock (ops/lib/lane_lock.sh); a second run waits and says so instead of colliding (two batteries on the same cores were ~1.5x slower and made timing tests flaky, two pushes failed with 'cannot lock ref'); it gives up with rc 75 after its wait. Stacks on the Docker host already had a lock per recreate (`659a829`)

**Docs and tests**

- Observability 7.3: the disagreements the two-way checks find are to feed a disputes report later (between agents, a person and an agent, or scripts; who said what, the evidence, who was right, the cause), low priority, to evaluate (`8a0d80e`)

## 549fbb6 — 2026-11-28

Image 8e232831cf85. Replaces cf5b5dc. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Website: when the preview and production are already the same, gateway web produccion says ALREADY LIVE (published for everybody, with the address), and the skill counts it as done; the old 'nothing to move' line made a bot insist that an already published site was not done (`549fbb6`)

## cf5b5dc — 2026-11-28

Image 155d871aadc0. Replaces 02acc2e. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Design guide for bots: keep the person's chat short (the plan and sketches are working notes; two or three lines on what changes, then the before/after) (`813337b`)
- Bots: Hermes's mid-turn narration (display.interim_assistant_messages, on by default) follows the person's verbosity: detailed keeps it, normal and critical get only the answer; on a web design job a person's bot had sent 33 short narration messages for 9 of theirs. In the boot stamp, so a verbosity change applies at the next boot (`cfed5a7`)
- Places image batch: 'Switch off desktop' inside (asks in the person's language, leaves a request file the gate reads from the host side and stops the place like the door's Apagar; no token inside), FPS for the diagnostic (MangoHud as a Vulkan layer in the games image, no overlay, logging to the person's home; the gate reads the newest log: last minute, game average, 1 % low; the bot tells them), and 30 days of a person's detail in the gate's logs (operator decision): older metrics rows become per-game daily lines with no place in games-profile.csv, the prep log and the FPS logs keep 30 days too (`961077c`)

**Hosts (waker, deploys, timers, GPU host)**

- Places: place.py reads the host's defaults file (/etc/default/bridgeai-places) for every variable not already set, so a hand-run sudo recreate sees the same library roots, game ports, Sunshine bases and addresses as the services (tonight's recreate refused a valid games library without it) (`cf5b5dc`)
- Places: build-places.sh builds the place images in order on the GPU host, one run at a time (flock), with a status file a watcher can trust and a maintenance mark so the host does not sleep mid-build; its header keeps tonight's pitfalls (pgrep -f over ssh finds itself, makeresolvedeb's normal '[ERROR: MISSING]' lines, the allow-list .dockerignore, build ARGs before the first FROM, the demo data image) (`7639df6`)
- Places: both build args before the first FROM (a multi-stage build scopes an ARG after FROM to that stage) (`f104fd9`)
- Places: the Quake III demo's data comes from a small data-only image instead of game-data-packager's download at every build (a mirror vanished and another failed its check tonight; the data never changes); PLACES.md says how to make it again (`6d87add`)
- Places: zenity installed in the base image for place-apagar's question (it came only with Steam in the games image) (`56ca909`)
- Gate: a session's energy (GPU Wh) is measured always but shown in the diagnostic only where the place's settings have show_energy (testers: not). Browser games: why never a public raw-UDP Quake server (connectionless queries amplify ~64x and were used for reflection DDoS; ioquake3's rate limits only slow it; the home's line), and why the WebSocket path through the door cannot be spoofed (`372685c`)
- Places: the build context lets place-apagar and its .desktop in (the .dockerignore is an allow-list) (`e2fcf83`)
- Door: publish-door.sh updates a running door from this checkout (backs up each file, touches only the welcome line of the live nginx site, nginx -t before reloading, everything put back if a step fails, optional check of the public login) (`8a7e819`)
- Door on a phone: the room for the mountains kept at the bottom (the phone padding had dropped it, so the end buttons sat on the drawing), Guía and Salir aligned at the end (a form button took the generic top margin), and the processor line says '1 % of 12 cores' instead of '1% · 12' (`81d3d7b`)
- Gate: the brand screen behind the desktop session (white, the door's mountains as line art with its sun, 'Restarting your desktop' in the person's language) instead of black while a Log Out inside restarts the session, drawn inside the place with PIL and set with xsetroot, redrawn only on a new screen size (PLACE_BRAND=0 off); a Log Out can be made a switch-off with PLACE_LOGOUT_STOPS=1 (off: it restarts); each running place's last sample goes to the LAN event bus on state.place.<place> (numbers and the game id only; bus.py is a copy of aibridge/ops/lib/bus.py, checked equal; no config = no-op); the 'open' notice is told once per latest start (two starts in a row had two waiters) (`15538f7`)

**Docs and tests**

- Browser games: low priority (when there is free time), and the build plan to start from: steps with what each needs, an estimate and how we know it works, and the hard part named (Emscripten has no UDP; read how the existing projects patched the network layer before writing the gateway) (`49ad531`)
- Browser games: what must be on (the door, the gateway, the game server; the person's place and the GPU host may be off) and where the server should live: on the always-on host rather than the Docker host, which suspends itself (`d056653`)
- Browser games: why nothing new is exposed (the browser client only connects out; the server is reached through the door's existing 443 and session check, like the desktops' streams), and later: validated people managing the server's maps, modes and mods (levels, a separate test server, redistributable licences) (`9725999`)
- Browser games: engine choice (ioquake3's own WebAssembly build at the same commit as our Debian server, so the protocol matches; other projects looked at), a preset to join our server from the browser and from a place, and not public by default: the gateway sits behind the door's session check, no UDP port opened (`c877914`)
- Browser games: two ways to the game data, both offered: the demo served by us behind a click-through of its EULA, or the person's own copy kept in their browser and never uploaded (we serve only the GPL engine; a bought copy plays the full game); pure servers split demo and full-game players (`4c166e0`)
- Places: browser games for free accounts (design): ioquake3 WebAssembly + a WebSocket-to-UDP gateway to our own dedicated server, latency trade-off against the copy inside a place, and what game data we may serve, checked: the Quake III demo yes with its EULA's conditions (free, electronic, unmodified, the EULA with every copy, non-commercial), Doom shareware episode 1 yes, Freedoom/OpenArena/LibreQuake freely (OpenArena documented, not built), Quake 1 shareware, Quake II shareware, Heretic and Hexen no; nothing preinstalled in people's paid machines (`9d0eb3d`)

## 02acc2e — 2026-11-28

Image 9246bd0fd4e1. Replaces 0542db9. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Desktop diagnostic on request: gateway escritorio diag (also fps, rendimiento, diagnóstico) asks the gate's new /place/diag and tells the game by name, the last sample (card %, watts, temperature, the place's video memory, CPU, memory, stream) and this session's averages, peaks and the card's Wh (gaps when the host slept are skipped; says when the card was shared), plus the machine's spec, so nothing needs to be on the screen people play on; FPS are said as not measured yet. The gate learns which game runs (Steam AppId from its launcher, or the Quake engine) and writes it in a new metrics column (a log with the old columns moves to .1) (`02acc2e`)

**Hosts (waker, deploys, timers, GPU host)**

- Door: one look everywhere, the mountains card (white card, the peaks under every page except the gift card, which brings its own; dark ink on amber, a darker link colour that reads on white, light tiles for the previews and meters) and one control system: every button, input and link-button 2.75rem tall (the guide's 44 px touch target), 10 px corners, the same padding and a 1 px border on every variant (primary, secondary, danger, disabled), Guía and Salir alike; a selftest keeps it that way (`415949d`)
- Door on a phone: the page no longer crops its top (auto-margin centring instead of flex centring, which hid the header with the guide, languages and Salir on pages taller than the screen); Encender first, then three facts (last time open, how long it takes to switch on, what the machine has: card, cores, memory), then the picks; the big preview only on wide screens; Salir also at the end and on the guide. The gate's /place/state adds the place's spec (the cached host profile, the cores it may use, its memory limit) and the door keeps it with the open/close times while the machine sleeps (`1c669ab`)
- Door: the entry pages (login, welcome, maintenance) are the gift card's white card with the mountains and the amber node; light inputs, a darker red for errors, a dark focus ring on white; the inside pages stay dark (the desktop previews read better there) (`85a61fb`)
- Door: the state page's header has the other two languages (?l=, kept into the guide and back) and Salir as a visible outlined button; a link of the gift card while one_time is off gets the 'no longer valid' page instead of a bare 404 (`97e32e5`)
- Docs: the door's design (one mark across the pages, DESIGN_MARK, DOOR_PREVIEW_DIR) and its gift card (one_time, the QR drawn locally, tokens); where the door stops (one person's machines; a fleet of them is the rental panel's job); the planned switch-off from inside with the session's summary; design gets an owner in GOVERNANCE; after_batch's design_guide checks and the bots' suggestions in PIPELINE; the door's files belong to the places feature (`a43d712`)

## 0542db9 — 2026-11-28

Image c850d68c8c78. Replaces 56a1e15. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Skill packs: a retired list, off everywhere: claude-design goes (frontend-design replaces it in creativo), which keeps the base prompt under its pin with the design skills listed; the website skill's pointer to them is one line; the packs header in the capabilities index is shorter (`ef09092`)
- Capabilities index regenerated for the design-guide and frontend-design skills (`d0d28ab`)
- Design guide for the bots, built here and improved by what they suggest: SKILL_design_guide.md (house rules derived from the sites guide guia-sitios@a787438: speed, any device, being found, checks, the design mark, text art per action, merged from the ascii-branding skill, and a suggestions file the bots append to) plus Anthropic's frontend-design skill shipped unchanged (Apache-2.0, skills_vendor/); both in the creativo and sitio packs, the website skill loads them for design work; gateway web publicar adds a Design-Guide line to the commit when a page's design mark is new or changed; after_batch says when the sites guide or the plugin moved past what we ship and counts the bots' suggestions (ops/design_suggestions.py lists them); the door guide gets the way back and the game lookup at the top and a fixed back-to-top button (`f4a7d9f`)

**Hosts (waker, deploys, timers, GPU host)**

- Door gift card (off unless door.json has one_time: true): a white card with mountains under the door's amber node and a one-time QR drawn here (vendored qrcodegen.py, MIT; no outside QR service sees the token); a phone that scans it gets a page whose button uses the token once, opens a session and switches the desktop on; tokens kept only as hashes, 5 min, 3 alive per person, guessing throttled per address; the state page links the card when on (`0542db9`)
- Door: every page in the guide's design language: one mark across them (the node of the guide's flow: amber = on, ringed = switching on or resting, red = failed) on the state line, the login and the welcome and maintenance pages; the state page puts the guide and logout at the top and gets back-to-top; showroom, game servers and load as ruled sections; the login has visible labels; every page carries the design mark and noindex; DOOR_PREVIEW_DIR makes the selftest leave a copy of each page to look at (`1768e43`)
- Door guide page redesigned through the design pass (frontend-design plugin + the sites guide): it now widens past the login card (its flow and tabs had no styles), the flow is a numbered power-up line (switch on filled, switch off ringed red, vertical on a phone), sections ruled in two columns with lines under 70 characters, keys drawn as keycaps, one tab hidden when there is only one way in; every door page says noindex; the guide page carries the design mark (`4f47c36`)
- Desktop notices follow the person's level, and say only what needs them: the 'open' notice waits until the desktop answers (no 'it is starting' message), and each machine has a notice level like its stack (place.py notices NAME critical|normal|detailed): critical = ready only, normal = also closes-soon, detailed = everything; desktop pop-ups unchanged; NOTICES.md lists them (`a6f5a53`)
- Places: a self-expiring mute of a machine's notices to its person's bot (place.py mute NAME HOURS, .settings.json mute_bot_until; the gate skips the bot while it lasts, desktop notices still show) for diagnostics on a person's machine; the snapshot unit's test reads its command under the maintenance lock; the door, place-control and places selftests join the push battery (they were not in it, so that test had been failing unseen) (`0380179`)

**Docs and tests**

- Governance: who owns each area (operator, the bridgeai agent, back, tecnico, finance, people), decision layers L0-L3, and the packet an operator decision must bring (what and why, cost, risk, test period with its measure, undo, owner) (`f3e8ce6`)

## 56a1e15 — 2026-11-28

Image f3f3c0f64a9a. Replaces 202107f. Some stacks were awake and update when idle.

**For the bots (in the image: what people may notice)**

- Text art in the image: Hermes's own optional ascii-art skill enabled as shipped, its tools installed (pyfiglet pinned, figlet, toilet and its fonts, cowsay, boxes, chafa) so it needs no pip install at run time and no remote API; SKILL_ascii_branding.md adds the rules for phones and Telegram and one style per kind of message (`56a1e15`)

**Hosts (waker, deploys, timers, GPU host)**

- Selftests skip a change of docs only: when everything changed since the last full pass is a doc outside the image that no selftest names (by its bare name), the pass is recorded without running the battery; the base stays the last full pass, so any code change runs everything; the privacy scan still runs. Of tonight's four docs-only pushes, three would have skipped ~180 s each (`4eb74e1`)
- Daily report: how long the Docker host slept and the energy that saved (ENERGY_DOCKER_W in ops.env, an estimate until measured), and the stacks whose person has not written for 7 days or never (ARCHIVE_EXEMPT in ops.env), with the archive command (`3a1cd00`)
- Archive an unused stack: ops/archive_stack.sh checks it is idle, packs its folder, waker state and config entries as root in a throwaway container, encrypts them to the operator's public key and streams them to a cold HDD with sha256 checked on both ends, and only then detaches it (containers, stacks.json, master gateways, shared projects) and moves its folder aside until a restore test; dry run by default. ARCHIVE_INACTIVE.md: manual trigger for now, slim after two weeks (keep only what an image cannot rebuild), download and deletion are the operator's call (`420fdb3`)
- Seven days without use: after_batch flags a stack whose person has not written for 7 days (or never), except the stacks in ARCHIVE_EXEMPT; ARCHIVE_INACTIVE.md designs the alert to the operator, the archive (crons paused, containers removed, data moved to an encrypted archive, out of deploys and backups) and the restore on the person's next message (`37c7c28`)
- Energy saved by sleeping, measured from what the hosts already record: ops/energy_report.py gives hours asleep, kWh and money saved per host over 14 days and the awake windows to check the wake plan (Docker host from its telemetry sample gaps, GPU host from its suspend log); watts and price from the untracked env, estimates until measured with budgetai's meter method (`f91d4dc`)
- Test profiles for the machines tecnico runs (FEATURE_MAP.md §1b): what is built (stack, desktop, scripts only), the features covered, the stack's settings, the shape of the synthetic person, scripts and themed tasks, caps, network and the reset steps; test_profiles.py lists, shows, validates them against the feature map, the gateway's verbs and the skills, and picks the ones a deploy needs (one per bench group, plus the touched features no ready profile covers yet) (`e8fd35b`)
- Post-deploy validation, steps 1-2 of the feature map: after_batch checks that each stack the last deploy recreated is asleep again (or was woken by someone, from the waker log), each skipped awake stack got or still awaits its update, telemetry ran recently with a clean Zabbix push, the keys page answers on every awake stack that has it, and every place image's requirements fit the GPU host; ops/features.json is the map as data and change_kind.py features PREV REV gives a deploy's pack (touched features, script checks, the bot's guides, what is not validated yet and why) (`f83d14e`)
- Deploys say what reaches the bots: ops/change_kind.py classifies a commit by the files it touched (a COPY source of the agent image = the bots; else hosts, docs, tests); each changelog entry groups its commits under For the bots / Hosts / Docs and tests; and when nothing that goes into the image changed since the deployed build, build and smoke skip the image and deploy ships only the ops files (no stack recreated, DEPLOYED unchanged; IMAGE_FORCE=1 overrides). Measured on the 202107f deploy: 3 of 9 commits reached the bots (`0449a3a`)
- model_menu skips a stack while recreate_hermes.sh holds its recreate lock (a deploy replacing the container made the write fail half-way and sent a false alert); after_batch gives the guest up to 60 s (a deploy may have just recreated it) and says when a failed unit last ran (`a97daed`)

**Docs and tests**

- Door: the secret files are written as root with a closed umask and handed to door (sudo -u door cannot create them in root's folder), and passwd runs in the operator's own terminal; ACCESS.md: a machine's address comes from the block reserved for machines, asked of whoever runs the router (`17a8d41`)
- Observability: the watts behind the energy report come from budgetai's one-machine-at-a-time method (meter constant and a phone, an hour per machine and state, everything off must leave the meter still) (`44c1542`)
- ACCESS.md: a machine's address leaves the router's DHCP pool before it is used (a silent address can still be handed out), Moonlight's base+1 is never forwarded (Sunshine's admin page), and the two legacy Moonlight bases collide with the scheme's slot 0 until those machines move (`da8decd`)
- Feature map: a standing test bench tecnico administers (reset between runs instead of rebuilt, recreated first by the deploy so it is also the canary, a small controller with reset/load/run/ask/state and its own token instead of the Docker socket) (`e2fa53b`)
- Feature map: the test machine tecnico builds per run (a profile of features or scripts, synthetic randomized data from a recorded seed, the work, judging another bot's output, agnostic of models and people; models are validated only from the central side; building and removing a test machine is a capped host lever); delirium tests stay central (`90ae6b4`)
- Changelog: hosts-only deploy of f83d14e (`1ff857c`)
- Feature map: every feature with its code, how it is validated after a deploy (script or the tecnico bot, which gets a task per deploy and invents tests around the change), what it needs and the effort to automate it; the loop classify / skip / host checks / canary / bot pack / test subject / judge, linked to what exists, and the easy next steps (`3432178`)
- Changelog: deploy of 202107f (`2784bf6`)

## f83d14e — 2026-11-28

Replaces 202107f. Hosts only: nothing that goes into the image changed, no stack was recreated.

Nothing in this deploy reaches the bots.

**Hosts (waker, deploys, timers, GPU host)**

- Post-deploy validation, steps 1-2 of the feature map: after_batch checks that each stack the last deploy recreated is asleep again (or was woken by someone, from the waker log), each skipped awake stack got or still awaits its update, telemetry ran recently with a clean Zabbix push, the keys page answers on every awake stack that has it, and every place image's requirements fit the GPU host; ops/features.json is the map as data and change_kind.py features PREV REV gives a deploy's pack (touched features, script checks, the bot's guides, what is not validated yet and why) (`f83d14e`)
- Deploys say what reaches the bots: ops/change_kind.py classifies a commit by the files it touched (a COPY source of the agent image = the bots; else hosts, docs, tests); each changelog entry groups its commits under For the bots / Hosts / Docs and tests; and when nothing that goes into the image changed since the deployed build, build and smoke skip the image and deploy ships only the ops files (no stack recreated, DEPLOYED unchanged; IMAGE_FORCE=1 overrides). Measured on the 202107f deploy: 3 of 9 commits reached the bots (`0449a3a`)
- model_menu skips a stack while recreate_hermes.sh holds its recreate lock (a deploy replacing the container made the write fail half-way and sent a false alert); after_batch gives the guest up to 60 s (a deploy may have just recreated it) and says when a failed unit last ran (`a97daed`)

**Docs and tests**

- Feature map: every feature with its code, how it is validated after a deploy (script or the tecnico bot, which gets a task per deploy and invents tests around the change), what it needs and the effort to automate it; the loop classify / skip / host checks / canary / bot pack / test subject / judge, linked to what exists, and the easy next steps (`3432178`)
- Changelog: deploy of 202107f (`2784bf6`)

## 202107f — 2026-11-28

Image f0d6a96a50d1. Replaces 21fe0f3. Some stacks were awake and update when idle.

- Selftest: the tick-order check reads the new keep_brain line (a suspended always-on brain is not kept) (`202107f`)
- Machines: what each image needs from its host and what each host offers (REQUIREMENTS.md): org.bridgeai.requires labels at the end of every Dockerfile (CPU level x86-64-v1..v4, GPU vendor, VRAM, driver, encoder, user namespaces, RAM), host_caps.py measures a host and names what an image lacks; every desktop gets its own look (its name big on a background of its own colour, spread by its slot, optional label/purpose/colour from the gate); ports by layer (a block per service, the machine's slot inside it) and versions per machine as one more monitored host (ACCESS.md) (`495ccfb`)
- Places: one requirement for every machine's ways in (ACCESS.md): each machine declares its purpose and ways (web through the door, LAN web, temporary direct web, Moonlight, LAN games, bot, later agent endpoints), each way with why it is open, who uses it, its credential and how it is closed; the create / change / close / remove / review checklist (`e7f4457`)
- Deploy scheduler: a recreated stack waiting for the waker's stop takes no max_awake slot (idle, about to stop; its memory still counts through MemAvailable), and the deploy ends with the last recreate, logging the stops it did not see as pending (DEPLOY_WAIT_STOPS=1 waits as before). Measured on the A/B bench: max_awake held the last two stacks back while earlier ones waited 5-32 s for their stop, and the last stop added up to 32 s at the end (`82a8d37`)
- Several desktop places per person (a machine per purpose: editing, games...): gateways.json "escritorios" lists them, each with its own place token, name, label, purpose and aliases (ops/gateways_sync.py builds it from the stack's list; the single "escritorio" stays for older readers). `gateway escritorio` with several lists how many there are, what each is for and whether it is open; `gateway escritorio NAME abrir|cerrar|...` picks one by label or alias; an action without a name asks which instead of guessing. One place per stack works as before (`15b74dd`)
- Waker: an always-on stack a person put to sleep stays asleep through a deploy or an update: the boot that checks the new image keeps the suspension and the brain goes back to sleep like an on-demand one (it used to stay up, undoing the request); a person who writes after that boot ends the suspension as before (`95a43a0`)
- Known problems are told on use: ops/feature_status.py writes feature-status.json next to every stack's gateways.json; a gateway command with an entry says it first in the person's language (off: not tried, exit 3; degraded: said, then run), /estado lists them, and the router's home-model notice reads the same file (llm_local: not probed while off, the operator's words in the reason). ops/after_batch.py: one pass over what people use after every batch (stacks on latest, waker, units, disk, guest, wake service, registry, GPU host; --wake drill, --place open/close through the gate, --chat), compared with the previous pass: NEW / STILL / FIXED (`9d8fb69`)
- Changelog: deploy of 21fe0f3 (update notes after a restart) (`b42b881`)
- Deploy scheduler: an awake stack is started at once and takes no launch gap (its recreate only refuses it); the gap between boots goes from 10 s to 3 s. Measured over two deploys: load stayed at 0.25/CPU of 16 with 9 GB spare and no admit check ever waited, so the gap set the pace (11 stacks ~170 s, of which ~60 s were gaps spent on awake stacks). Load, memory and max_awake checks unchanged (`5fc7bde`)

## 21fe0f3 — 2026-11-28

Image 10e7174aecd4. Replaces 6078c20. Some stacks were awake and update when idle.

- Waker: the update note helpers are optional on a stack object (the offline tests' shims copy only some methods) (`21fe0f3`)
- Update restarts are told once: the waker names what the restart cut (background programs, the browser, live subagents; names only) in the stack's workdir right before it stops a brain for an update; the person's next message carries a note for the model: one 🔧 line in their language, the conversation and files are as before, what was cut and whether to resume it. Nothing cut: only people with detailed notices get the line. The note stays on that one message (prompt cache) for a few hours (`866440e`)
- Waker: a closed browser means the person left: the stack sleeps once no chat tab has been open for 60 s (the Open WebUI container's established connections on its port; a reload or a page still loading is not a departure), never while a turn or a job runs, so a pending update applies right away (`aebcde3`)
- Docs: night work and a background agent per person (front/back, shared space, keys per person, phases, the person's alarm, maintenance has the host to itself); delirium tests design; the heavy-tools review loop (`5e55021`)
- Stack diagnostics: context per model call, provider cache, compactions, tokens, cost, per-turn calls/tools, waits and tool ranking per stack (`04cad13`)
- Docs: the pipeline at a glance (Mermaid: stages, machines by role, the protocol and auth of each hop) and a message's path in time (Telegram, wake VM, waker, plugin, router, model or GPU gate, data over NFS); changelog: b27a226, 4037340 and 6078c20 deployed (`bc18120`)

## 6078c20 — 2026-11-27

Image ae836090f19b. Replaces 4037340. Some stacks were awake and update when idle.

- Registry cleanup: registry_gc.py keeps the images of the last KEEP builds (8, from the pipeline's digest files) and deletes the rest, then the registry's garbage collection; dry run by default, never during a build; a weekly user timer on the build machine (`6078c20`)
- Places dedupe is exclusive maintenance: it needs every container stopped (not only the places) and a host-wide maintenance lock (`50d361f`)
- Reply language: no note at all when neither the person nor the stack set a language (the per-message rule applies only on top of a configured stack language), as before; the router smoke caught the change (`d00b8f5`)
- Reply language: a message clearly in one language is answered in it; the stack's language is only for unclear ones (`e7f9838`)
- Job search: the setup review is a tool the agent uses when it helps (asked, or the person repeats the same work by hand), never offered on a calendar (`9afce9c`)

## 4037340 — 2026-11-27

Image 5a12d027a918. Replaces b27a226. Some stacks were awake and update when idle.

- Job search: a courtesy setup review every two weeks; /lgtm for the person's yes to production (`4037340`)
- /produccion publishes by itself; web answers count as answered in telemetry (`74dfdf7`)
- Job search in batches and a warmer night summary; the site folder refuses a plain git push (`a3d6d1c`)

## b27a226 — 2026-11-27

Image e3db380bd259. Replaces 1f7b20c. Some stacks were awake and update when idle.

- Deploy pipeline: image through the private registry by digest, sleeping stacks recreated in parallel within the host's limits, phase times in the deploy log (`b27a226`)
- Telemetry: a mid-turn message redelivered with a date prefix after an interruption continues the running turn as well (the last false failed turns on three stacks) (`9474e12`)
- Telemetry: a compaction's re-inserted active request (same second as its summary) and the 'still in progress' marker continue the running turn too; a 29-minute background continuation that ended with an answer was counted as two failed turns (`f76d6f8`)
- Telemetry: a context compaction summary, a message sent mid-turn (steer) or a background notification continues the running turn instead of opening a new one; each was counted as a failed turn, so a long coding turn with many compactions raised a false failed-turns alert (one stack showed 9 of 12 failed, 2 after the fix) (`865c76b`)
- Telemetry for background subagents and per-container resources (`3b02792`)
- Changelog: 1f7b20c deployed (long tasks to a background subagent) (`62467dc`)
- Waker: a stack stopped for its update goes back to sleep at once when nobody came during the recreate (the idle rule kept it up a whole period; a person had to ask hermic to sleep again after each update); someone who wrote meanwhile keeps it up; always-on stacks untouched (`b0f3d44`)
- Changelog: a2220bd deployed (long-tasks skill, smaller tool results in context) (`c7ee419`)

## 1f7b20c — 2026-11-27

Image e3db380bd259. Replaces a2220bd. Some stacks were awake and update when idle.

- Long tasks go to a background subagent: delegate_task is no longer deferred (Hermes runs it in the background in gateway sessions; the result re-enters as a new message), the long-tasks skill sends research and multi-step work there and ends the turn at once; the waker counts a running subagent (manifest 'running', live transcript moved in the last 15 min) as busy, so a sleep or an update does not halt it (`1f7b20c`)

## a2220bd — 2026-11-27

Image 37f3b768d363. Replaces 8546675. Some stacks were awake and update when idle.

- Long tasks: a skill (long-tasks) and one SOUL line. A task over ~5 min starts with a plan (steps, times, where to check), runs its long part in the background so the chat stays free, reports each step, and ends with where to check; over the estimate it says why and asks. Research is capped at about 20 calls. The GPU is asked once per batch and released. (`a2220bd`)
- Smaller tool results in context: terminal 6000 -> 4000 chars, MCP results capped at 12000 (Hermes default 50000), web pages 5000 (our own earlier 8000 pin is lowered; a value the person chose stays); a review found 19- and 29-minute web turns with four compactions (`63293e4`)
- Changelog: 8546675 deployed (host-readable prefs, deploy boots are background wakes, worker-owned subtitle rounds, busy probes fail closed) (`21af161`)

## 8546675 — 2026-11-27

Image 070f33089413. Replaces ced968c. Some stacks were awake and update when idle.

- Waker busy probes: an unanswered probe is busy, not idle; a promised "done" notice holds the stop (`8546675`)
- subs-fetch --all refuses on a stack whose subtitle round runs on an always-on worker (`c979084`)
- Waker: a boot from a deploy, an update or a recreate is a background wake (`bedcf12`)
- Host-readable prefs: the gateway writes .prefs.json 0644, the waker treats an unreadable one as "critical" (`af4ca2c`)
- Zabbix fleet dashboard (provision.py fleet-dashboard): bridgeai problems, each GPU machine's card side by side, VRAM per service bucket, use outside the gate, heat; SVG graphs by item-name pattern, no item ids; the outside-the-gate items are renamed so the per-bucket pattern catches only buckets (`50c5797`)
- gtm: a GPU process that exited between the snapshot and the container lookup is marked gone, not taken for a host program: no false 'program on the host' finding, no VRAM counted for it (a recording folded after its service stopped showed every process as host) (`9dca466`)
- Zabbix templates: a trapper item's allowed senders are allowed_hosts in the 7.0 YAML (trapper_hosts is the API field, and configuration.import refuses it); fixed in the GPU usage, GPU heat and provider uptime templates and in the provider template generator; a selftest keeps it (`82f80c6`)
- GPU use in Zabbix: gpu_outside.py pushes once a minute (trapper, template "GPU host usage") the whole card and the use per bucket (each gate service, places, host, other; no process, container or person name), plus the outside-the-gate status, whose trigger pages instead of gpu_watch; three looks a minute apart before 'outside'; GPU_NO_GATE=1 for a machine with no gate; provision.py gpu-usage-host (`790eb27`)
- gpu_watch: one gate reachable under two host names (a renamed host whose old entry keeps the stacks' service tokens) is checked once, under the first name, so its alerts are not sent twice (`45d2fba`)
- gputaskman on the GPU hosts: per-process profiles in bench_gate (gpu_procs per job: container, program, peak VRAM, peak load per engine; the recording kept in ~/bench_gate/gputaskman) and a look every 5 min at GPU use that did not go through the gate (gpu_outside.py: a gate service running with no lease, an unknown container, a program on the host; two looks in a row before it counts), shown by the gate as fixed words and numbers in /state and alerted by gpu_watch as gpu-outside:HOST; names stay on the host (`f8dd23e`)
- Changelog: ced968c deployed (persist sync over NFS, telemetry by build, SOUL trims) (`138abd2`)

## ced968c — 2026-11-27

Image 95fca64b7e76. Replaces affd737. Some stacks were awake and update when idle.

- Persist sync-out over NFS: logs every 10 min (and on stop) instead of every 30 s, an unchanged directory is skipped (mtime/ctime stamp) instead of walked by cp -au, and an empty -wal no longer makes a .db look newer; the three always-loaded stacks were sending ~350 KB/s around the clock, enough to keep the Docker host from counting as idle (`ced968c`)
- Architecture: the 2026-11-27 decisions (always-on spaces over NFS, workers and the hub out of the bots, the agenda with its runner mark, quiet bots and verbosity, maintenance in the host's awake window, telemetry by build) (`17e2524`)
- Telemetry by build: each turn is stored with the image its stack booted (ops/wake/<stack>.booted_image), and 'telemetry.py builds' compares builds on real use (turns, failed and empty share, median seconds, stacks): the data for rolling out by build (`6616cea`)
- SOUL trims (195 chars of headroom): big downloads without the pip-era wheel and pin advice, a video's status from trabajos lista, a shorter Zabbix line; changelog: affd737 (agenda, scheduled runs, browse-page, worker notices) on every stack, the awake ones when idle (`44a213d`)

## affd737 — 2026-11-27

Image 96baa74c22ae. Replaces 8888e56. agenda (gateway agenda, refuses without a live runner mark), trabajos with scheduled runs, night search from the agenda, browse-page main content, worker notices, revista worker; 8 stacks recreated, disenador/hereug/hernik when idle.

- No silent agenda: the runner renews .agenda-runner in every workdir it reads; gateway agenda add refuses (exit 3, nothing saved, tells the bot to say the administrator must switch it on) while that mark is missing or older than 3 h; /avisos noche moves the night scan to the agenda only when the entry really exists, else the stack's own cron runs as before (`affd737`)
- Night job search from the agenda: /avisos noche (and the boot that follows it) makes sure there is an active jobnight entry in the person's agenda and names it in .worker-jobs, so the stack's Hermes cron stays paused and the Docker host is not woken at 04:30; other modes pause the entry; the night summary starts with '🕖 Programado · búsqueda nocturna de empleos' (`22fc9cd`)
- WORKERS.md section 11: the agenda runner; AGENDA.md: the runner is built; skills point to the agenda for revista, jobnight, subs (`b902a26`)
- workers: the agenda runner (agenda-tick) runs the person's agenda entries on the always-on space (`107c34d`)
- Maintenance in the host's awake window: the telemetry report covers the span since the last one (it now runs at irregular hours; the mark moves once the message is handed to notify, so a stopped run repeats a span at most once, never half); deploy_ops leaves alone the timers the host runs itself (ops/host-managed-timers, git-ignored) (`235518a`)
- browse-page returns the page's own content: the JSON-LD description, else the main/article block, else the body; 4000 characters by default, the whole text saved to /workdir/.browse/<id>.txt when cut; at most 40 unique links (a long job search filled a model's context with menus, side lists and footers); selftest (`dc4f02f`)
- recreate_hermes: a container that is missing for a moment (the waker recreating it, or a move to the always-on space renaming it for a minute) is waited for up to 90 s instead of failing the deploy and leaving the stack on the old image with no update note (`8e72c0d`)
- AGENDA.md: the runner contract for the always-on space; NOTICES.md: the scheduled-run header (`645f88c`)
- gateway agenda: the person's repeating tasks, run by the always-on space instead of a Hermes cron (`f170cf8`)
- trabajos: POSIX ledger lock and scheduled runs recorded from outside the bot (`0f2d156`)
- Revista: the message starts with '🕖 Programado · revista 07:30' so it is clear a schedule sent it, not the bot in a chat; the saved copy keeps the plain text (`fc45657`)
- Worker type revista: the morning magazine written on the always-on machine, so the Docker host is not woken for it (`5a82328`)
- HUB.md: running the hub on the always-on machine (data over NFS at the same path so no compose changes, any-hour window, no busy-hour limit, outbox credentials, timer moved off pve4) (`8246654`)
- Changelog: 8888e56 (locks across NFS) on herkos, hereug and hernik (`1ba9176`)
- backup-stacks: a stack folder that is an NFS mount lives in the person's always-on space, which backs it up there: skipped here with one line instead of being copied over the network every night; a stack with nothing local left is skipped (`6198945`)
- Worker notices reach the person: wake hook 60-worker-notices (ops/worker_notices.py) sends what an always-on worker left in /workdir/.worker-notices through the stack's own bot at the person's next Telegram message, moves each to sent/; at verbosity critical they are moved to skipped/ unsent; selftest (`fb8374b`)

## 8888e56 — 2026-11-27

Image 94ba3e7a36be. Replaces 9813b42. locks that hold across NFS (jobpush, subs-fetch, the workers' apply) for the stacks whose data lives in their always-on space; deployed to herkos (PASS), hereug and hernik when idle; the other stacks take it as latest on their move.

- subs-fetch locks hold across NFS: channel, slot and listing locks are POSIX (lockf) so the always-on worker and a hand run in the stack exclude each other; a held lock is tracked per process, since a POSIX lock never refuses its own process and any close of the file drops it (is_running never opens a lock this process holds) (`8888e56`)
- Locks that hold across NFS: jobpush and the workers' apply.py use fcntl.lockf (POSIX) for the files the stack and the night worker share; a BSD flock on the always-on machine and the stack's NFS lock never excluded each other; the selftest holds the lock from another process, as in life (`de09f5a`)
- canary-undo --restore works in place: the canary's own data becomes a tar beside the backup, persist is emptied and refilled, never moved or recreated (on a stack whose data lives in its always-on space it is an NFS mount) (`86ab942`)
- Changelog: 9813b42 (budget skill searches the guides first) on every stack, the awake ones when idle (`c0aa6b3`)
- Workers: local data mode (local_workdir) for a person whose workdir already lives on the always-on machine: no pull, push or ssh, the real folders are mounted and jobnight works in place as the stack's own cron did; only early-alert lines and subs notices go through apply.py, run locally; no chown of the person's files; host optional when every person is local; selftest covers it (80 checks) (`c11edf9`)

## 9813b42 — 2026-11-27

Image 9c5f9f6e78a9. Replaces 584a7ea. budget skill searches the guides first (budgetai tools/buscar.py, published to hertin and hernik); 8 stacks recreated, disenador/hereug/hernik when idle.

- Budget skill: search the guides (budgetai tools/buscar.py: the 1-2 sections that answer, with status and expiry) before any page; the index only when nothing matched; never a whole page into the conversation (`9813b42`)
- project_sync: the operator's stack always installs into user1-workdir (an empty stacks/hernik/workdir left from 11-11 would have taken the files) (`c14f4b3`)
- Changelog: 584a7ea (job check on the posting text, worker-held jobs stay paused) on every stack, the awake ones when idle (`3d57636`)

## 584a7ea — 2026-11-27

Image 33fd9a19d33b. Replaces b21cb01. job check reads the posting's own description; stacks keep jobs moved to an always-on worker paused (.worker-jobs); 7 stacks recreated, disenador/hernik/herkos when idle, hereug's recreate raced a waker start and was given the update note by hand.

- A job moved to an always-on worker stays paused in its stack (`584a7ea`)
- Always-on workers: subs and jobnight run on a machine that never sleeps (`f375c96`)
- Job check reads the posting, not the page: the board's JobPosting description first, then the main or article block, then the body; closed/blocked banners are still read from the whole page; more 'similar jobs' markers (a fitting 2D ad had been excluded for a 3D role in the page's side list) (`2d53ed4`)
- Changelog: b21cb01 (quiet bots, scripts accepted by default, keep-them-company rule) on every stack, the awake ones when idle (`67b654c`)

## b21cb01 — 2026-11-27

Image 8e33dba833f1. Replaces da62e13. quiet bots: verbosity per person, the nap line, reasons only at the detailed level (waker, already live); execute_code needs no approval anywhere (code_auto_approve); SOUL keep-them-company rule; gateway pref verbosidad; 8 stacks recreated, disenador/hereug/hernik when idle.

- project_publish: the selftests' local stand-in host is always awake (`b21cb01`)
- A nap, not machinery: a message that finds the bot asleep gets a playful 'I took a nap, back in about N s' at every level (it replaces the boot line); sleep reasons, updates and refreshes are named to the detailed level only; SOUL 'Keep them company': before a slow step, one plain line on what, what for and how long; the project publisher targets the Docker host and waits quietly while it sleeps (it pointed at the retired VM since 11-19, so jobfinder and budgetai had stopped reaching the stacks) (`f5ed3b4`)
- Quiet bots: a verbosity level per person (critical: no sleep/boot/ready/idle/cron notes; normal: as before; detailed: every sleep names what woke the stack and why it slept); background wakes leave the person's chat alone; execute_code needs no approval on any platform (patch code_auto_approve); NOTICES.md lists every message a person can get and its level (`d00f37d`)
- review_stack.sh: the file its output is redirected to is set to mode 600 (umask inside the script does not reach a redirect the caller opened) (`d17d90c`)
- Changelog: da62e13 (pack suggestions) on every stack, the awake ones when idle (`c009781`)
- Capabilities index: no Ghostscript in the image, so a PDF page becomes an image with pdftoppm (ImageMagick's convert fails on PDFs; the smoke check im-pdf-page-policy has failed for that reason on every image); two rows shortened to stay under the SOUL cap (`93cce7a`)

## da62e13 — 2026-11-27

Image 270f4d802dd4. Replaces c2d093b. pack suggestions: a message one of our off packs covers gets a note for the model (offer it, do not improvise) and a tip in the cloud question; the pack name is noted in the stack's own .sugerencias.jsonl (none under /compartir nada); 8 stacks recreated, disenador/hereug/hernik when idle.

- Pack suggestions: a person's message that one of our packs covers, with that pack off, gets a note for the model (offer it, do not improvise) and a tip in the cloud question (the home model may be enough with it); one line with the pack name in the stack's own suggestions file, none under /compartir nada; hints per pack in skill_packs.json, narrowed after a check on everyday phrases (`da62e13`)
- Changelog: c2d093b (sharing registry, submarine mode steps 1-2, both inert until switched on) on every stack, the awake ones when idle; KNOWLEDGE_GAPS.md: offer to connect missing knowledge, and gaps as suggested topics for the next packs (design) (`0c7a6a5`)

## c2d093b — 2026-11-27

Image efb5deb4bcb0. Replaces c9a1ff8. sharing registry (ops/sharing.py, review_stack.sh, chat_review --tester-since); submarine mode steps 1-2 (router local_only, gateway without Groq/Edge under it), off on every stack; 8 stacks recreated, disenador/hereug/hernik when idle.

- Submarine mode step 2: with local_only the gateway gives no Groq key (voice notes, bench, /estado) and speak refuses instead of using Edge voices; the web front's own Groq speech input and pinned cloud models are written down as still open (`c2d093b`)
- Submarine mode step 1: the router's local_only (home model or nowhere: no classification, no consent question, no cloud vision; a plain busy note when home cannot answer; wins over cloud_direct), reported by /router/state and /estado (smoke section 10b); telemetry knows the submarino route as a failed answer (`fd50c86`)
- Sharing registry: ops/sharing.py reads who is the operator, who is a tester and since when (ops/testers.json, git-ignored) with each stack's own choice; chat_review --tester-since reads nothing before that day; ops/review_stack.sh picks the flags so nobody types them; none always wins, an unknown stack is skipped (`448d15c`)
- Changelog: c9a1ff8 (vehiculos pack) on every stack, the awake ones when idle (`d78a830`)

## c9a1ff8 — 2026-11-26

Image db3124b90f33. Replaces 3279fa9. Some stacks were awake and update when idle.

- Vehiculos on main: its capability row; shorter wording of a few rows; the index and the SOUL no longer send the agent to pip or a venv (the image carries every library and a venv cannot be made there; a missing one is for the administrator); size cap 6900 (`c9a1ff8`)
- Vehiculos guide README: situation rows English-first, Spanish phrase in parentheses (`e2f9725`)
- Vehiculos pack: Argentine vehicles guide (law, fines, TelePASE, insurance, paperwork, trips, maintenance, VW Gol 1994), helper and skill (`dc92c51`)
- Submarine mode: the name, after a submarine's silent running, and the opposite of airplane mode (`19efca7`)
- Submarine mode (design): the whole fleet self-hosted only (router local_only as the mirror of cloud_direct, gateway STT/TTS without cloud steps, web tools refuse at once, egress allow-list at the Docker host, home models awake), how people are told before, during and after, and the drill (`6649142`)
- Data sharing: local versus third-party processing is the axis (where data goes, not who looks); once data leaves the building we cannot answer for it; answering is a separate purpose; open questions (answering already sends data out, reviews by a cloud coding assistant are third-party, weak anonymity with few testers, backups/logs/alerts, retention, court orders, the tester registry) (`5560453`)
- Data sharing: first-party (a local AI on our own machines counts as the operator) versus third-party AI (a cloud vendor: the 'AI' of the policy); essential technical data only by default (game start/stop, FPS, drops, latency, refresh rate, out of memory or disk), optional diagnosis chosen per kind and viewer, per bot or for all; the law and 'nothing personal passed on, except a court order' above any permission (`0b26d43`)
- Data sharing: finer choices per kind of data (text, voice, files, screen recordings, session metrics), viewer (nobody, AI only, human only, both) and purpose (fixing faults; training only with its own yes); AI-only material never reaches a human and graphic material is confirmed in neutral words without exposing the operator (design) (`6d6b440`)
- Data sharing: the testing-stage policy in the bot manual (es/ru/en: an AI from the major vendors reviews conversations to improve the assistant, keeps or hands over nothing, only anonymous conclusions; answering and reviewing are two different things; /feedback data none opts out) and DATA_SHARING.md (collection gated at the source, the levels, testers, places' sessions and metrics, choosing the level without the bot through the gate, the door and an MCP: design) (`bf0078e`)
- Changelog: 3279fa9 (chat-review fixes) on every stack, disenador, hereug and hernik when idle (`bff660b`)

## 3279fa9 — 2026-11-26

Image 675c3e64e7b4. Replaces 0c828a9. Some stacks were awake and update when idle.

- SOUL: the voice-note rule in fewer words (the longer one put the worst case over the 32000 pin) (`3279fa9`)
- Live location note: for how long until they get somewhere, run gateway mapa ruta from their newest point; never estimate distances from memory or an earlier answer (ETAs drifted 2-7 km within a minute) (`f31e851`)
- Voice notes: Groq's auto detection outside the people's languages (AIBRIDGE_STT_LANGS, es,ru,en) is transcribed again with the nearest one (Slavic -> ru, Romance -> es, else en): Russian notes came back as Serbian or Polish in Latin letters; SOUL: a quoted voice line is already transcribed, never transcribe it again nor say speech-to-text is down, a garbled one is the transcription mishearing (`b252e96`)
- trabajos selftest: a queued job's bound may read 'mañana HH:MM' (NOW is the real time; near midnight UTC the check failed) (`6e8fd16`)
- Selftests: a port for a server started in another process comes from outside the kernel's ephemeral range (bind(0) handed out ports the parallel tests' client connections also draw from: gate, vidgen and vidpost failed now and then in a full run) (`6706c15`)
- Places dedupe: a part whose shares the kernel refused is not written down as done; tried again in later windows, 3 times at most (`e7eb1cb`)
- Places dedupe: options by duperemove version; 0.13+ (whole-file hashes, so files the snapshots also hold are shared; read-only opens built in; no partial by default, PLACE_DEDUPE_PARTIAL=1) and 0.11 back to partial with fiemap (with nofiemap the kernel refused every share: Invalid argument, nothing shared in the first window of parts) (`18de3af`)
- Changelog: 0c828a9 (code_python) on every stack, disenador, hereug and hernik when idle (`1533583`)

## 0c828a9 — 2026-11-26

Image 8d345869dcd8. Replaces c305a50. Some stacks were awake and update when idle.

- Hermes patch code_python: execute_code runs the system Python (AIBRIDGE_CODE_PYTHON=/usr/bin/python3) with the image's office, PDF and image libraries instead of Hermes's own interpreter; tested offline in the real image: tool calls from the code and the session kernel's state still work (`0c828a9`)
- Changelog: c305a50 (mcp_parked_probe_cap) on every stack, disenador and hereug when idle (`f93b3fb`)
- Selftests: a test that fails among the parallel ones runs once more alone; passing then is FLAKY (printed, its parallel output kept in the git dir's selftest-flaky/, last 50) and does not stop a push; failing alone too is a FAIL (`202b2e3`)

## c305a50 — 2026-11-26

Image f963416be457. Replaces 07e8d85. Some stacks were awake and update when idle.

- Hermes patch mcp_parked_probe_cap: a parked MCP server is probed again every 5 min at most (AIBRIDGE_MCP_PARKED_PROBE_MAX_S), as on v0.21.6; v0.23 backs off up to an hour, too long for MCP servers on a GPU host that sleeps when idle (`c305a50`)
- Docs: Hermes v0.23.4 is the pin (what it changed for us: rollback by backup, settings we keep, lazy installs off, office libraries, resume patch, the prompt-cache warmer, the advisory that did not apply, fixed hostnames) (`aa86633`)
- Places dedupe: 8 GB parts and a memory guard (a part stops under PLACE_DEDUPE_MIN_AVAIL_MB, 4096, of available memory: an uncapped whole run reached ~47 GB of RAM and swap on a 32 GB host); 'a place started (or docker did not answer)' (`4e16423`)
- Compose: a fixed hostname per Hermes container (the stack's name, guest-NAME, hernik), as the canary stage sets, so the turn-lease patch reclaims a lease left by a kill during a recreate at once (`e2b89c5`)
- Places dedupe in parts: the same file of a game in every place is always in one part of at most PLACE_DEDUPE_CHUNK_GB (16); finished parts are written down (root-only, hashes only), so a window cut by its time goes on from there an hour later instead of starting from zero (a cut run never finished), and a game update redoes only that game; a fresh hash file per part as before (`bd5c2f9`)
- gateway_web selftest: the publisher's-word checks wait up to 30 s and pass under 20 (6 s with a 4 s bar failed under the full suite's load) (`850c84c`)
- Changelog: 07e8d85, Hermes v0.23.4 on every stack (disenador, hereug and hernik when idle) (`47d510e`)

## 07e8d85 — 2026-11-26

Image c3c44fbc82e5. Replaces 18bd9f9. Hermes v0.23.4 (was v0.21.6) on every stack; disenador, hereug and hernik update when idle. Backups of every stack taken right before (pve4 ~/backups, 1813).

- Hermes v0.23.4: python-docx, python-pptx and xlsxwriter by hash for the microsoft-office skill (it no longer builds a venv from the network), and security.allow_lazy_installs off (`63d7f1d`)
- admission_auto_resume real-code test on the v0.23.4 persistence layer (storage handle, admissions/messages repositories, ledger in state.db) (`57fe9e6`)
- Hermes v0.23.4: pin, vendored installer and every patch re-anchored (`c8c3d1c`)
- Changelog: 18bd9f9 (hereug, hernik and disenador when idle) (`7e66d07`)
- Hermes v0.23.1: a twice-lost turn sends one notice, not a second "Recovered reply" (`af96e74`)
- Hermes v0.23.1: resume round 2 (boot notice, one note naming the tool, text once) and no lease stall after a restart (`891a2cf`)
- Hermes v0.23.1: a turn lost to a restart resumes by itself again; router handles stamped web turns (`ae33497`)
- Hermes v0.23.1: re-anchored patches, write-safe patching, vendored installer (`6b2ec4b`)

## 18bd9f9 — 2026-11-26

Image c89b3d907330. Replaces 09cda2d. Deployed to hereug, hernik and disenador only (awake: they update when idle); the other stacks get it with the next deploy.

- Image: openpyxl 3.1.5 (and et-xmlfile 2.0.0) by hash in the system Python, for Hermes's bundled xlsx skill in the oficina pack; the build writes and reads back a workbook, the smoke imports it (`18bd9f9`)
- Changelog: 09cda2d (8 stacks now, disenador, hereug and hernik when idle) (`fbbfb17`)

## 09cda2d — 2026-11-26

Image d6bfe351ec74. Replaces 2cc1992. Some stacks were awake and update when idle.

- Pipeline: the smoke stage finds its baseline tar again (`grep -v -e -- "-dirty.tar$"` took `--` as the pattern and the next one as options) (`09cda2d`)
- Image: yt-dlp back on the stable channel, 2026.11.23 (YouTube STS workaround, ios_producer client, web_embedded policies; newer than the nightly 2026.11.20.232656 it replaces) (`e78522c`)
- Places: dedupe without fiemap (every extent is also shared with the place's own snapshots, so duperemove skipped them as done: the first run shared 1.7 GB of 10.6 GB) (`ea2d338`)
- Places and gate: the machine's own profile (card, VRAM, driver, ray tracing from the card's own Vulkan section, CPU, RAM, places disk; refreshed hourly in the gate's tick), the games installed per place (place.py inventory, root, written daily and before the host sleeps; robust to a person's own files, at most 500 per place, written under a lock), 'needs' in the game profiles and which games fit this machine; all in the operator's /host/overview; the open LAN page shows only how many games each place has, never which; reviewed (`ffc49d5`)
- Places: shared game files (place.py dedupe): identical game files of 1 MB and up stored once on disk with duperemove (reflinks, block matching, read-only opens, a fresh hash file per run), only with every place stopped the whole run (a place that starts stops it within 2 s); it runs in the GPU host's new 'before sleep' window (gpu-host-sleep before.d: tasks run only when the host is about to suspend; a long one makes it check every reason again before sleeping), never wakes the host, does nothing when no game changed; reviewed adversarially (link races, stale hash paths, extent-only matching, fail-open checks) (`b93ee1b`)
- Places: each place runs as its own uid (3001 + port slot, host account place-NAME without login) instead of 1000, the operator's own account on the host: set-uid moves a place (only uid 1000's files, find -P -xdev, under the gate's lock, recreate in the same lock), input/output keep the gate's group with setgid and umask 002 so the gate still uploads, reads and deletes there, execs use the uid by number, restore re-owns files from older snapshots; all of ~/.cache is now a local cache (out of snapshots and any sync); the gate checks the library mount point only when a library is mounted; reviewed adversarially (`ccc7cf1`)
- Changelog: 2cc1992 on every stack (`2541e92`)
- Firewall: a guest stack may talk to its own containers on its own bridge (brain to its Telegram Bot API, web to brain): once br_netfilter is loaded (any network made with enable_icc=false), same-bridge frames went through DOCKER-USER and the guest DROP cut every stack off from its own Telegram; traffic between two stacks stays dropped (`18e2191`)

## 2cc1992 — 2026-11-26

Image 8f690c369162. Replaces 65e439a. all stacks (awake ones applied by the waker when idle): no desktop watch job, expired jobs do not keep a stack awake.

- Docs: opening a place from the bot on the best host (needs, who else uses each host, where the person's data is, wake cost, warm caches; the machine-power provider's machines as more hosts), and the traffic between hosts measured per place (only the person's data travels: first copy once ahead of time, then incrementals; LAN direct, internet only inside WireGuard with ssh, compressed and rate-limited; a week of measurements decides) (`2cc1992`)
- Places: an old cache folder in the home that the person's uid cannot delete (left root-owned by a program run as root in the place) is removed by root, only under the lock, with find -P -xdev (`6a4fb98`)
- Waker and gateway: the waker tells the wake service when it takes a person's message after a host wake (/posta, so its 'waking the server' notice goes away by event); registered jobs past their own timeout no longer keep a stack awake; 'escritorio abrir' registers no watch job any more (the gate sends the warnings through the wake service), and drops one left by an older version (`133e3cb`)
- Places: GPU shader caches local to each host (place.py hostcache): hostcache/NAME mounted once at /hostcache, outside the person's home, and links at the usual paths in the home (NVIDIA, Mesa, every Steam library's shadercache, Heroic prefixes), moved there once as the person with a reflink copy; not in snapshots, never backed up or sent; emptied on a GPU or driver change (never on an nvidia-smi failure); recreate holds the lock the gate honours and rechecks the place is stopped; the gate and recreate refuse a SteamLibraryExtra that is a link; shared libraries left alone; reviewed twice adversarially (`9fbac22`)
- Changelog: 65e439a for the operator's stack (gateway lan, /estado with the LAN summary) (`d185d47`)

## 65e439a — 2026-11-26

Image 0ef318e84f1d. Replaces 2f20b46. hernik only (applied by the waker when idle): gateway lan and the LAN summary at the end of /estado.

- Docs: games installed per host only where the hardware meets their needs (checked before the install, inventory read from the host), the person's data and Proton prefixes synced from the copy used last, GPU caches local and never backed up at the same paths; btrfs hardlinks stay inside one subvolume (libraries go to 'library', reflinks elsewhere) (`65e439a`)
- Docs: one place on more than one GPU host (one active copy with a lease, incremental btrfs send from the copy used last, split brain kept apart instead of merged, GPU shader caches in a nested subvolume that send and snapshots skip, host hardware profile and per-game needs such as ray tracing, settings per hardware class, build order) (`4be22bd`)
- Overview, door and bot: the bots' host stacks in the LAN overview (a read-only, LAN-only /__wake/all listener in the waker with an allow list; never asked while that machine sleeps), /estado in the operator's bot ends with the LAN summary (gateway lan: machines, desktops, bots, game servers, alerts), the door shows 'playing now' per game server (players and map, bots apart, cached 15 s, never blocks); maintenance page at the door (nginx flag); review fixes: queries in parallel and unknown machines never asked, UDP sockets connected, numbers type-checked (`b379911`)
- Docs: every state of the machines, the places, the bots and the game servers (with diagrams, what is built), how games are shared (own account and copy, own library, identical large files hardlinked on one btrfs disk, updates and uninstall), and the idea of rotating the places' internal password (`297c65c`)
- Places migration: look inside an NTFS partition with the ntfs3 driver first (a bare mount tried the old ntfs type and the look failed) (`937d262`)
- Places: btrfs snapshots (place.py snapshot|snapshots|restore|prune, 7 days, daily timer; restore locks the place against the gate, keeps the place's own settings and token, records whether a snapshot is clean or crash-consistent, keeps the old state if anything started during the swap) and the migration to a btrfs disk (migrate-places-btrfs.sh prepare|copy|switch with a runbook: only an empty or NTFS partition is formatted, copies keep owners, hardlinks, xattrs and sparse files, the old folder is kept for rollback); reviewed adversarially, 13 fixes with tests (`6e16e0d`)
- Overview: the operator's LAN page (every machine awake or asleep, every desktop place with watchers, game, countdown and resources, every game server with map and players through Quake III's getstatus); read-only, stdlib, the gate's host token as a systemd credential (`fc740ea`)
- Gate: /host/overview for the operator (the machine's load and every place: state, watchers, sound, open game, countdown, CPU, memory, VRAM; from the last tick, names and numbers only); the game check runs without the timeout wrapper, whose command line held the pattern and made pgrep find itself (every running place looked like it had a game open) (`62d2ddd`)
- Gate: every command run inside a place carries its own timeout, so a request that gives up never leaves a process running in the place (a listing ran 26 minutes at full CPU and kept the place 'busy') (`90997a1`)
- Changelog: 2f20b46 (hernik, applied by the waker when idle) (`c960855`)
- Games: a Control profile (Epic through Heroic with Proton Experimental, ProtonDB platinum, tested: plays well); the Quake profile's detect pattern matches '. ioquake3' like the gate's (`de621b4`)

## 2f20b46 — 2026-11-26

Image 5fa9b4f835bf. Replaces 0a047ee. Deployed to hernik only (awake: the waker applies it when idle).

- Places assistant, read-only first: gate /place/screen (a JPEG of the place, the person is told on the desktop) and /place/games (installed Steam and Epic games), only where the operator turns the assistant on; bot verbs escritorio pantalla|captura and escritorio juegos; the shader watch and the games list look only in Steam's library folders (a recursive search through a 42 GB game took over 30 s); uninstall rule for shared games documented (`2f20b46`)
- Design: the bot acts through fixed gate verbs (decided), and only after each place's home can be snapshotted and rolled back; the games disk becomes btrfs (subvolume homes, instant snapshots without extra writes, hardlinks still shared) (`fd35942`)
- Design: the person's bot working inside their own place (install or start a game, open a page, a screenshot) through fixed gate verbs with the place's own token, compared with SSH and an in-place agent; index updated (`57b4b09`)
- Door guide: a ProtonDB search for games places (opens ProtonDB's search in a new tab, tiers explained); away design: the choice lasts 3 hours, bends to free RAM and to letting the host sleep, and applies to containers without a GPU too (`6cf3dd1`)
- Places: design for when the person is away (switch off by default, keep working at the lowest priority, freeze in RAM best effort with a notice when lost, no suspend to SSD; the person picks at the first away notice; 6-hour sessions; rush hour; the host sleeps when every place sleeps) and the disk-write measurements and plan (`666dda5`)
- Places: the games images install their packages and the Quake demo data before copying the small scripts, so a rebuild for a script reuses the heavy layer instead of writing gigabytes to the host's disk (`650cd2b`)
- Places: 'in use' means human activity: somebody watching (a web connection or a Moonlight client) and touching, playing or with sound playing; a game left open with nobody watching closes after 10 minutes and gets the low CPU weight; a render without a game still keeps a place open; the guide says so (`1e830a4`)
- Door guide: copy and paste (both ways in the browser after the clipboard permission; Moonlight types the client's clipboard into the desktop with Ctrl+Alt+Shift+V, one way only) (`41bb333`)
- Door: a fuller guide in three languages (what the load panel and the start estimate mean, the desktop look, the panel widget, auto-off and its warnings, Moonlight's game list, playing together, the weekly co-op as coming soon), checked line by line against the code; places: Force-close game also ends the Quake engine started as '. ioquake3'; design for the weekly co-op game and confined guest places; idea of a ProtonDB badge per game (`4c068bd`)
- Places: no dock in the modern XFCE look (it got in the way); a dock left running is closed, plank leaves the images, the door's text and preview follow (`ec829b7`)
- Docs: the door is built (index, places table, login at /_door, Apagar), what is still not done on it, the Moonlight game list is built (`431642d`)
- Places: the game detector also sees the Quake engine started as '. ioquake3' (the Quake-only place's launcher), so its CPU weight and idle rule apply (`93341da`)
- Places: load on the desktop's panel (machine vs this desktop's own cap), CPU shared by weight instead of a fixed slice (game, in use, untouched; live docker update), the place's name instead of abc on the desktop, how to install software without sudo, and the shared-games design (each place its own library, identical large files hardlinked on one filesystem: one copy on disk and in memory) (`faf6c79`)
- Gate: watches Steam preparing a game's shaders (game, progress, start and end logged, whether a game was open and the person there; told to the person only in diagnostic mode, desktop and bot) and measures the machine's load once a minute; door: the machine's load for everybody (four meters and a plain verdict, a count of open desktops, no names), an estimate while switching on learned from the last starts, diagnostic lines per person (`8e29b39`)
- Door: a desktop showroom (pick the look with previews, Encender or change it live; KDE shown as coming); gate: /place/start takes the chosen look from a fixed list and writes it into the place; places: place-desktop-style applies modern or classic XFCE live (theme, icons, gradient, dock), in the games images (`b25410c`)
- Places: choosing the desktop at the door (design) with what was tried: XFCE as today, XFCE styled, KDE Plasma (same idle memory), and what the image's Wayland mode is (`e5357d6`)
- Places: Moonlight lists every installed game of the place with its cover (Sunshine's app list kept current by place-desktop-links, reloaded through the local admin API without cutting a stream) (`c937d08`)
- Places: desktop icons for every installed game (all Steam libraries, Epic through Heroic) and the place's launchers, kept current every minute, trusted so a click starts them; in the games images, with a selftest (`ef0962a`)
- Places: idea of a game launcher per way in (Moonlight app list and the door page, built from the installed games) (`f11c166`)
- Door: two how-to guides, one for the browser and one for Moonlight (tabs, a step flow drawn in plain HTML, keys shown as keys, Ctrl+Alt+Shift+Q to quit Moonlight); the Moonlight one only for people who have it (`b6e255f`)
- Places: a Moonlight stream sizes the place's screen to the client first (place-sunshine-res via Sunshine's own app list, written on each start) (`3125716`)
- Door: the front page without a session is a plain welcome with no links (the login is reached at /_door), noindex on every answer (`0ad7074`)
- Places: Sunshine runs without the session's LD_PRELOAD (Selkies' interposer turned its keyboard and mice into devices X never reads, so Moonlight had no input); door: a how-to page per person in Spanish, Russian and English, showing only the parts each person has (games, Quake only, Moonlight address) (`408eb91`)
- Places: gamepad state per way in (host, place Moonlight, place browser), what was checked, and the plan to tell browser, place and game apart; a uinput-free shim designed for Moonlight pads in a place (`e499beb`)
- Places: the idle warning escalates (10, 5 and 1 min before, soft to urgent on the desktop; only the first also to the bot); wording: the desktop is switched off, the machine rests (`3b98a4c`)
- Door: DDNS for its DNS-only record (Cloudflare token limited to one zone) and a Let's Encrypt certificate through the DNS challenge, with a deploy hook (`4366282`)
- Places: state notices to the person (desktop warning + the person's own bot through the wake service, the first one with the how-to); place.py keeps settings keys it does not manage; idea of play aliases, warm machines and reservations (`c8544b9`)
- Door: the web front for places (login, state, Encender/Entrar/Cerrar through the gate and the wake service, nginx reverse proxy with the place's auth added), installer and selftest; places: kill-game (menu entry and place.py) force-closes a hung game (`4d6b33f`)
- Places: game profiles folder (one JSON per game, quake3-demo first); the headless server's memory and CPU are settable for a small always-on VM (`98a23f2`)
- Places: design of the web door (one always-on front: password, state, wake/open/enter/close through the gate, reverse proxy, night schedule) (`382d586`)
- Places: the headless Quake III server takes its limits and network subnet from the environment (a no-limit q3dm17 server can sit on the GPU host inside the places' pool) (`eb01dc2`)
- Places: document the web client's game mode (Ctrl+Shift+X) for the mouse in games, in the docs and the bot's desktop skill (`ee97875`)
- Places: a Quake-only place image (no Steam); place.py hold keeps a place open past the idle clock (`51bdce4`)
- Places: an open game holds the place (never closed as idle by the gate; place.py stop refuses it without --force) (`37ae064`)
- Places: --library mounts one extra host folder (another disk, under PLACE_LIBRARY_ROOTS only) as a game library; notes on sharing game files across places (`8a67f61`)
- Places: games image uses the real bubblewrap for Steam's runtime (the base image pointed BWRAP at proot); place.py notify shows a desktop notification in a running place (`fe4d563`)
- Places: Quake III demo never switches the virtual display's video mode (fills the screen borderless by default, a 1280x720 window entry instead of the full-HD one) (`0617c45`)
- Places: drop places' traffic to the home's public addresses (router and hairpin forwards); places-net unit never removes the rules on stop; bigger rate-limit sets; LAN relay hardened (worker threads, answer size cap, send errors caught, BPF filter) (`7722162`)
- Places: relay games' LAN broadcast discovery between places and to a headless Quake III demo LAN server on another Docker host; relay answers leave the host untracked; places-net loads its table in one transaction (`af4ff3e`)
- Places: a full-HD Quake III demo entry (borderless 1920x1080 window: a video mode switch hangs on the virtual display) (`f62d028`)
- Places: NAMEdoc names for the container, hostname, network and host interface; per-place firewall rules and counters; Heroic (Epic) in the games image; designs for network segmentation and ephemeral game sessions (`d352594`)
- Places: the Quake III demo launcher turns the joystick on and hosts non-pure games, so a map keeps the native libraries (`74b6870`)
- Places: the Quake III demo launcher runs ioquake3's native game, menu and client libraries (the demo's own QVMs are an older interface) (`3fa1a5d`)
- Places: the games image carries the Quake III Arena demo on ioquake3 with a menu entry (`956cbdf`)
- Places: games places (Steam and Proton) with a narrow user-namespace profile, a GPU device with the 32-bit driver libraries, and the studio pipeline design (`60f45be`)
- Changelog: 0a047ee (`40cbc0f`)

## 0a047ee — 2026-11-25

Image c8bb2d3e348a. Replaces 37b4679. Some stacks were awake and update when idle.

- Places: the bot confirms a Moonlight PIN and lists or revokes paired devices (gateway escritorio pin|dispositivos|revocar) (`0a047ee`)
- Host: Sunshine on its own base port (48989) reachable from the internet behind a per-address limit; the gate exports HOST_* settings from host.env (`53d0106`)
- Places: a Moonlight stream of a place's own desktop (Sunshine inside, own ports, no /dev/uinput); address-conflict guard in places-net (`9704da4`)
- Changelog: 37b4679 (`fec18d4`)

## 37b4679 — 2026-11-25

Image 1e24be073df2. Replaces bdc1358. Some stacks were awake and update when idle.

- Places: rate limit on new connections from public addresses to a place's web ports; PLACES.md on reaching a place from outside through a router forward (`37b4679`)
- Places: places-net waits for the default route at boot instead of failing (`e2affdf`)
- Places: files between the chat and a desktop (gateway escritorio archivos|subir|convertir|bajar|borrar) (`a767607`)
- Sleep README: say what was not tested about the root ports (`fd17025`)
- Sleep: gpu-host-wake-sources turns off the wake sources (WAKE_OFF) that wake the host the instant it suspends; README on how to find them; reference host GPP0 and GPP8 (`3ef914c`)
- Sleep check: an idle Sunshine's GPU context is not work (a stream still shows as an encoder session); README on what keeps the host awake (`645e2b2`)
- Changelog: bdc1358 (`653cba4`)

## bdc1358 — 2026-11-25

Image b7cf6d975c77. Replaces 35b7990. Some stacks were awake and update when idle.

- PLACES.md: the proxy-first flow, edit on proxies and final pass on the paid copy (`bdc1358`)
- Places: metrics log in the gate clock (one row per running place per minute) and places_report.py (cost of a session, scaling curve, sessions that fit); PLACES.md gets the status, runbook, measurements, export sizes, project-sharing recommendation, known problems (`13880e7`)
- Places: a narrow game-port exception between places (PLACE_GAME_UDP) and place.py --udp to publish a game's UDP port on the place's own address; LAN game between two places measured; dynamic ports designed (`9d2d16b`)
- to-resolve says where the converted files are, each output's size and where Resolve imports from (`16b3f03`)
- Places: to-resolve rebuilt as a tool for files and folders (free and Studio editions, DNxHR tiers, constant frame rate, deinterlace, PCM for every audio track, GPU decode with CPU retry, resume, dry run, mirrored tree); measured DNxHR sizes (`7d821c8`)
- Places: to-resolve looks at the file (H.264/H.265 always re-encoded to DNxHR since the free edition cannot decode them, variable frame rate made constant, interlaced deinterlaced, copy only when readable), helpers mounted from the host copy, PLACES.md on the free edition's real limits (`5bf70f5`)
- Places: own docker network per place, own LAN address, memory/CPU/process limits, an egress firewall (a place reaches the internet and nothing else, places-net.sh + unit), VLC and htop in the image, recreate --bind (`2243f8f`)
- gateway usage text lists escritorio (the pre-push usage check) (`8b427f7`)
- Desktop places from the bot: gateway escritorio abrir|cerrar|seguir|estado, a gate /place/* with one token per place, an idle close after 30 minutes with a warning 10 minutes before (through jobwatch), place.py recreate/gate-token/--ports (`0e7ec12`)
- Place: the Resolve layer mounts the .deb files instead of copying them (image 20.6 GB instead of 28.3 GB) (`6c97e72`)
- Place: to-resolve (full or --audio) and from-resolve as tested scripts, build-resolve.sh runs the package maker in the installer's folder, PLACES.md on files through Telegram and on the ports (`9bb0b01`)
- Person's desktop place: Dockerfile.place (webtop + Brave + Telegram + English environment + to-resolve), place.py to create/start/stop one container per person on a LAN-only address, the Resolve free-edition layer (Dockerfile.resolve, build-resolve.sh refuses Studio), PLACES.md with the on-demand door as a design (`7fccff3`)
- Long recording: segments end after 10 minutes or 1 GB, whichever comes first (length from the bitrate ceiling), largest segment reported at stop; changelog 35b7990 (`c860437`)

## 35b7990 — 2026-11-24

Image 7a6607a22925. Replaces 5dacd67. Some stacks were awake and update when idle.

- Game PC: long recording at the origin (ten-minute segments, 10 GB cap, delivery in parts under 1.8 GB, delete after the person confirms), profile calidad (720p30 1 Mbit/s), gateway lugar largo start|stop|lista|enviar|borrar (`35b7990`)
- Changelog: 5dacd67 (`95b60e4`)

## 5dacd67 — 2026-11-24

Image c5bb35c541ae. Replaces fdbbe8f. Some stacks were awake and update when idle.

- Game PC: recording profiles (full 1080p60, medio 720p30, ligero 480p30 1 Mbit mono), recording off until the person turns it on (/lugar rec), recording status, and the host's own stats in estado (refresh, encoder fps against it, who is connected, Sunshine problems) (`5dacd67`)
- Game PC: gateway lugar pantalla and clip (one picture or a 10-30 s H.265 + AAC recording of the screen, taken by the gate itself, sent as MEDIA:), /host/screenshot and /host/clip, no 144 Hz flag for a real monitor, skill and docs (`0840359`)
- Game PC: Sunshine autostart waits for the display mode change (Moonlight error -1 came from a capture probe that overlapped it), start-sunshine.sh template and the symptom documented (`2af7b95`)
- GPU host docs: the LAN card's name moves when PCI hardware is added (network config and the Wake-on-LAN rule went stale at once); templates to arm WoL by MAC and to pin a name; changelog for fdbbe8f (`549ded3`)

## fdbbe8f — 2026-11-24

Image f6854c3d7978. Replaces dd0f01e. Some stacks were awake and update when idle.

- Review fixes: [SILENT] never answers a message the person wrote (SOUL, net -3 chars); website skill says which check it did (live vs working copy), asks one question on ambiguous layout words, tables renumbered labels, keeps preview habits in the prefs file, no background servers (`fdbbe8f`)
- Patching guide: unattended production web servers (security-only, reboot in a window, needrestart), alert when a machine stops patching, runtimes past upstream end of life, prefer the distro's own packages (SEC-PATCH-22 to 25) (`c79b3f7`)
- Game PC heat alert: the gate pushes its minute reading to Zabbix trapper items, template GPU host heat (hot and thermal slowdown page, warm is dashboard only, sleep closes the problem), provision.py heat-host, selftests (`d86412e`)
- Game PC: heat in the gate (thermal state, minute log, /host/thermal), a warning in gateway lugar estado, and a boot/resume GPU power-limit unit (`136d6f9`)
- LUGAR.md: waking and freezing through the rental panel measured end to end (suspend 7.2 s, back 8.4 s, game alive) (`2572862`)
- Changelog: dd0f01e (`279d27f`)

## dd0f01e — 2026-11-24

Image bc6e03e0ed03. Replaces b5eb824. Some stacks were awake and update when idle.

- Docs for the game PC (LUGAR.md), the files that lived only on the GPU host (templates, probe, boot and freeze tests), waker and ledger behaviour, example config; capabilities index gets the lugar line; the sync summary never shows the host token (`dd0f01e`)
- gateway lugar: run a game on the person's own game PC by a loose name, say when Steam is still compiling shaders, /lugar freeze|shutdown (`0094b90`)
- GPU gate: /host/* (games, state with shader compilation and ready, launch, suspend/poweroff) under its own token; games start in their own transient unit (`88955d0`)
- gateway maquina: congelar (/machine freeze) suspends with everything open and keeps the reservation; waking it only wakes (`ad50013`)
- Remote desktop doc: Sunshine did not start on a cold boot (XFCE never reaches graphical-session.target); autostart fix and measured boot stages (`2ce1db0`)
- GPU host: frozen_test.sh (suspend with a game open, wake by WoL, time the stages) and the measured result (`fd1508f`)
- GPU host: inbound firewall template (own nft table, LAN-only SSH and Sunshine, gate from two clients) and how to apply it safely (`254cb5c`)
- Remote desktop doc: 1080p144 on the plug that advertises only 1080p60 (Xorg mode validation + runtime mode at login) (`4275976`)
- Waker: every status message (booting, waiting, ready, warnings) is silent; only Hermes's answers make a sound (`00f4d00`)
- Changelog: b5eb824 (`e15e2c7`)

## b5eb824 — 2026-11-24

Image 934d28b2a8d3. Replaces 0f8ced7. Some stacks were awake and update when idle.

- Hernik review fixes: ffmpeg's clean stop is not a failure, the ledger block says answer first, live-trip rules in the maps skill (`b5eb824`)
- Architecture: the router's fixed 81920 window plus the Gemini output reservation made compaction run every turn (`9902bab`)
- API request cap: stack and guest compose set 96 MB (the chat history with its pictures is resent on every turn) (`6e5682a`)
- Remote desktop doc: what DaVinci Resolve Studio needed on the GPU host (ALSA config, media storage, AAC, crash dialog) (`e14f31d`)
- Stack compose: Open WebUI shrinks attached images to 2560 px (seeds new databases) (`577465e`)
- Remote desktop doc: WirePlumber spinning on an idle GPU host and the config that stops it (`2fde527`)
- bus.py: optional TLS verified against a CA from the config (no "ca" key = plain, as before) (`78221fc`)
- Remote desktop on a GPU host: the recipe, what was measured and the known problems (`facf049`)
- Changelog: 0f8ced7 (SOUL done/saved rules, sysadmin F1, AudD out, imggen on CUDA 13, GPU host sleep, image skill, stack_keys fix) (`daf2f56`)

## 0f8ced7 — 2026-11-23

Image 6776e03e9dd6. Replaces bef5849. Some stacks were awake and update when idle.

- Image skill: say plainly when a named image service is paid or not available (`0f8ced7`)
- stack_keys: make the keep-awake folders when the stack has no jobfinder, and say what rc 137 means (`9ede42f`)
- GPU host sleep observer: suspend to RAM when nothing needs the host (`60dfe0c`)
- run_services.sh: imggen gets a small exec tmpfs for Triton's cache (`b348d44`)
- imggen: an image on current ComfyUI and torch for CUDA 13, and the gpu-unlock A/B of the image tiers (`f8ea52f`)
- SOUL: a claim of "done/saved" needs a successful call; asked again means a read-only check again (`6a9fab4`)
- Integrations map: remote desktop, Steam and Epic, EffectCraft in a container, NVIDIA package sources (`df620ad`)
- Drop AudD: gateway song uses ACRCloud only (`423f2bb`)
- sysadmin: pin INSTALL_COMMIT to the commit that holds the installer files (`eb96540`)
- sysadmin pack F1: audit a person's own server from inside, read-only (`fc3a51b`)
- Changelog: bef5849 (turn watch, subtitle status and ETA, map links, web reemplazar warnings, revista naming, skill header test) (`3e76793`)

## bef5849 — 2026-11-22

Image ad528bb0323d. Replaces 29b1c16. Some stacks were awake and update when idle.

- Architecture notes: turn watch, subtitle bookkeeping, map links, web reemplazar and the small-photo warning, skill header test (`bef5849`)
- Tests: every SKILL_*.md must open with a front matter that parses (`2387ac2`)
- Revista skill: "la revista" can be a printed magazine, so ask and name the digest in full (`7e00d4c`)
- gateway web: a photo much smaller than the site's own images is said so (`3f8bf45`)
- gateway mapa: a pasted map link is a place (short links followed, only through map services) (`6c85447`)
- Subtitles: speed, ETA and the pace report count running time, not the clock (`9f4d423`)
- Subtitles: --status prints a short summary by default, --full the long list (`0b02871`)
- Early alert: count the turn-lease trouble Hermes logs, so a cut turn leaves a trace (`59e08f2`)
- Early alert: a turn that runs very long, or makes very many model calls, is told to the operator (`012a63d`)
- Changelog: 29b1c16 (the router carries out the sharing level typed in the web chat) (`be100c6`)

## 29b1c16 — 2026-11-22

Image 09ad992bf768. Replaces fad3d3f. Some stacks were awake and update when idle.

- Router: the sharing level typed in the web chat is carried out by the router (`29b1c16`)
- Changelog: fad3d3f (listing turn for subtitles, /compartir in the web chat, gateway web reemplazar) (`8bffe76`)

## fad3d3f — 2026-11-22

Image 809bee016338. Replaces 91fa650. Some stacks were awake and update when idle.

- gateway web reemplazar: change one work's picture in a single command (`f910a51`)
- SOUL: /compartir and /feedback data typed in the web chat run opinion compartir (`92adff0`)
- Subtitles: whole-channel listings go one at a time with a rest between (`6a271a1`)
- Architecture notes: api_max_request patch row and the router's keepalive rule (`05bb03f`)
- Changelog: 91fa650 (router keepalive fix, configurable web request cap) (`f2f84da`)

## 91fa650 — 2026-11-22

Image 080a577695e5. Replaces 9142a69. Some stacks were awake and update when idle.

- Web chat: the API server's request cap is configurable (default 32 MB) and the web skill states the real limit (`91fa650`)
- Router: keepalive lines are not life, a model that only sends them is cut at the idle window (`0f84800`)
- Changelog: one entry per deployed build, written by the deploy stage (`7077ec8`)

## 9142a69 — 2026-11-21

Image b4dd4f447bbb. Replaces 39f4ca9. Some stacks were awake and update when idle.

- Review follow-ups: subs-fetch command line, resting runs, times and system notices, review error counts (`9142a69`)
- Subtitles: the channel listing follows the pace between requests (a big new channel was a burst of fast requests) (`92cb9d3`)
- Subtitles: gentle pace by default, backlog slice sized for it, one reference file with every pace, limit and time (`5ae22cc`)
- Architecture: design note for subtitle downloads over more than one egress (`9be8df6`)
- Subtitles: slow pace and longer rests by default, a numbers-only ledger and --pace-report to find the pace the site tolerates (`c230f17`)
- Subtitles: the canary command ignores a missing-formats error (it called every backlog tail a soft block); yt-dlp on the nightly build (`31bc2b2`)
- Architecture: planned separate egress for subtitle downloads (SUBS_PROXY design, nothing built) (`8e47a47`)
- Idle-time work: the waker's runner claims the unit itself and hands it over; an empty queue starts no run (`b8e1581`)
- SFTP access: a random account name too, account files written before ssh-keygen needs them (`a2e9c9b`)
- SFTP file access for one person (backup of website and images): chrooted internal-sftp container, password login, system folders left out (`1bdee6d`)
- Production needs the person's own /produccion; the bot is told to go background when a GPU start outlasts a foreground command (`46fb7e8`)
- Publisher: a confirmed deploy whose public-address check failed is published with a warning, not marked failed and redeployed every 10 minutes (`8a3951d`)
- Idle-time work: index row, manual lines, usage text and test shims that the full suite asked for (`4b5b8e2`)
- Idle-time work (ocio): a queue the bot fills, the waker runs ONE unit when a stack would sleep, never cut, never waking anything (`8c3edf6`)
- Router: the evaluation log records where a call's characters go (system, tools, history, last), never the text (`9f7d20f`)
- Router: auxiliary cloud calls (titles, summaries) go out with the model's reasoning off (`e2b2f19`)
- Router pins llama.cpp slots: conversation on one, auxiliary calls on the last; the cold estimate counts the saved cache only when it is the conversation's (`40d1bc5`)
- Compose: HERMES_APPROVALS_MODE reaches the container (default manual) (`a5f33dc`)
- RAW and undecodable picture documents are previewed, not refused (`832a140`)
- router_smoke: the release notice is opt-in, check both the quiet default and the verbose person (`f6e6e5f`)
- Automatic fresh conversations, verificar looks once, logs survive a recreate, news only for those who ask (`29940f6`)
- Waker: the update note (and the fast-rolling ETA) only for a person who chose the detailed level (`86e7a79`)
- Web preview: a dev branch shows the bot's work first, production only with the person's yes (`cbc70ba`)
- Analyst reader: read a copy of state.db (the persisted folder is mounted read-only) (`d67889e`)
- Web publishing: the publisher tells the bot why a commit is not live, and the publisher is in the repo (`8f015de`)
- Analyst stage 1: a background reviewer of each stack's sessions, run by the waker when a stack goes to sleep (`6ca6285`)
- Waker: fast rolling, an opt-in per stack update that starts after 2 quiet minutes and says when it is back (`2130d71`)
- Router: optional per-subagent model spread, prompt tokens and child id in the eval log (`01959b0`)
- Router reads the person's words without the plugin context Hermes appends to the message (`e5f8e50`)
- Selftests in parallel: ~10 min one by one, 161 s eight at a time (`d80eb50`)
- Router: a powered-off gated host is skipped in a second, and a GET never wakes the home model (`06205cc`)
- Idle compaction only with enough messages; no gateway shutdown pings in the person's chat (`bc81062`)
- MODELS_TUNING: long-prompt and compaction measurements of the home model on both cards, prompt cache setting (`cbf76a9`)
- Idle compaction: the waker asks Hermes to compact a long conversation right before an idle stop (`79764fc`)
- Home model: prompt cache kept across the gate's idle stop; a cold long read asks for the cloud first (`129ff7f`)
- Waker: a silent sleep note with the wake time on every sleep, a frozen note on host suspend (`8014e86`)
- Electricidad docs: media allow dir in the architecture note, no-key row in the pack key table (`f22e9d0`)
- Electricidad pack: Argentine electrical installations guide, calculator, survey-to-drawings tool and skill (`f0e5f73`)
