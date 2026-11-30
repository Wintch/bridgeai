# A person's own desktop place (container + folder + LAN ports)

Some people get more than a chat: a desktop in the browser on the GPU host, with their own browser, Telegram client and the tools they work with (video editing, their own Steam account). A **place** is one container per person, started on request and stopped when not used, with its own folder. The operator's own place was the first one; `place.py` makes the next ones the same way.

| Piece | What |
|---|---|
| `Dockerfile.place` | the linuxserver webtop (Debian, XFCE, Selkies streaming) plus Brave, the Telegram desktop client and an **all-English environment** (`LANG`, `LC_ALL`, locale generated). Brave launches with `--no-sandbox`: the container runs with `no-new-privileges`, where Chromium's own sandbox cannot start, and the container is the sandbox |
| `place.py` | `create NAME` (folders, a secret kept 0600 and never printed, the container, **not started**), `start`, `stop`, `status`, `creds` (the path, never the password), `rm` (keeps the person's files) |
| `place_selftest.py` | offline checks with a fake docker |
| `Dockerfile.steam`, `build-steam.sh` | Steam (Debian's `steam-installer`) and the 32-bit runtime on top of the Sunshine or the Resolve image (see Games) |
| `Dockerfile.quake` | the Quake III demo on the plain place image, no Steam (see Games) |
| `install-games-profile.sh`, `make-seccomp-userns.py`, `apparmor-place-games`, `gen-games-cdi.sh`, `bridgeai-games-cdi.service` | the host profiles and GPU device a `--games` place runs with (see Games) |
| `STUDIO_PIPELINE.md` | design: free-Resolve editors handing projects to one Resolve Studio seat through their places |
| `DYNAMIC_FIREWALL.md` | design: per-service presets, rules only while a place runs, place-to-place matches, port conflicts, way in from outside |
| `EPHEMERAL_GAMES.md` | design: throwaway game sessions (N web seats, e.g. the Quake III demo) on the bots' machine, only the players' game settings kept |
| `DOOR.md` | the always-on web door (login at `/_door`, state, desktop showroom, Switch on/Enter/Switch off, the machine's load, reverse proxy), built in `../door/`; what is still to do is listed there |
| `games/` | one JSON profile per game (detect patterns, ports, discovery, kept files, dedicated server): a catalogue the code will read instead of its own constants |
| `lan-discovery.py`, `bridgeai-lan-discovery.service`, `lan_discovery_selftest.py` | relays games' LAN broadcast discovery between places (see Network) |
| `q3ded/Dockerfile`, `q3ded/run.sh` | a headless Quake III demo LAN server for another Docker host (see Network) |
| `migrate-places-btrfs.sh`, `migrate_btrfs_selftest.py`, `BTRFS_MIGRATION.md` | moves `PLACES_ROOT` onto its own btrfs partition (a subvolume per place, one for the extra libraries, snapshots): prepare, copy, switch, the 7-day cleanup and the rollback |

## Status, how to run it, and what the proof of concept showed (2026-11-25)
**What exists and works.** Two places ran side by side on one GPU host (RTX 3060 Ti 8 GB, Ryzen 5 5600X 12 threads, 31 GB), the same image, each with its own folder, docker network, LAN address, limits and gate token: Brave, Telegram, VLC, htop, ffmpeg and DaVinci Resolve free 21.2, streamed to a browser by Selkies with NVENC H.264 1080p60 zero-copy. The bot opens and closes a place (`gateway desktop`), an idle clock closes it after 30 minutes with a warning, a metrics log records what each session costs, and two places played a LAN game against each other. What is *not* done: Steam and Epic logins (the person does them), the way in from the internet, dynamic game ports, and a fix for the mouse in first-person games (below).

**Run it.**
1. *Images:* `build-places.sh` on the GPU host builds them all in order, one run at a time, with a status file to watch (its header lists the build's pitfalls); by hand: `docker build -f Dockerfile.place -t bridgeai-place:latest .` in this folder, then `build-resolve.sh DIR` for the Resolve layer (DIR holds the free `DaVinci_Resolve_*_Linux.zip` and `makeresolvedeb_*_multi.sh`; the vendor's installer download is done by hand: the helper that asks the vendor's site for the link returned 403 on 2026-11-25). Rebuilding the first image rebuilds the second (about 25 minutes); small helper changes need no rebuild because `to-resolve` and `from-resolve` are mounted from this folder.
2. *Host network, once:* install `places-net.sh` as `/usr/local/sbin/places-net.sh` and `bridgeai-places-net.service` in `/etc/systemd/system`, write `/etc/default/bridgeai-places` (`PLACE_IPS=(ADDRESS1 ADDRESS2)` and, for a game, `PLACE_GAME_UDP=(PORT)`), `systemctl enable --now bridgeai-places-net`. Reserve those addresses in the router.
3. *A place:* `sudo place.py create NAME --image bridgeai-place-resolve:latest --gpu --bind ADDRESS [--udp PORT]` (folders, login in `.desktop.env`, gate token in `.gate.token`, container not started), `start|stop|status NAME`, `recreate NAME [--image] [--bind] [--udp PORT|--no-udp]` (keeps folder, ports and login; refused while it runs), `gate-token NAME --rotate`.
4. *The bot:* put `"escritorio": {"host", "token"}` in the person's stack of the master gateways file (the token is read as root from `NAME/.gate.token`) and run `ops/gateways_sync.py`; the gate needs `place_control.py` next to `gate.py` and a restart. The stack gets the verbs with the next image.
5. *Look at it:* `python3 -I gate/places_report.py [--since MINUTES]` reads the gate's `places-metrics.csv` (one row per running place per minute: in use, idle seconds, CPU, memory, outgoing rate, own VRAM, card use, encoder, VRAM, power, temperature, places open, host load) and prints the cost of one session, how the card scales with the number of places open, and how many sessions like those fit, naming the resource that runs out first.

**Measured on that host (two places unless noted).**

| Case | Result |
|---|---|
| Two YouTube streams | GPU 6 %, NVENC 15 %, VRAM 1.2 GB, 59 W, 47 C; each place 26 to 32 % of a core (Brave decodes video on the CPU, the card's decoder was at 0 %), 1.1 to 1.3 GB RAM |
| One place rendering in Resolve (free edition) | the container pinned at its 5-core cap (496 %), the card at 13 to 16 % and 2.1 GB VRAM: DNxHR is encoded on the CPU, the cap is what limits the render |
| Two LAN-game instances (Quake III demo) | GPU 13 to 15 % (NVENC 12 to 14 %), VRAM 1.3 GB, about 25 % of a core and 0.5 GB RAM each, streams of 0.5 and 1.0 Mbit/s, both rendering on the card's own OpenGL |
| NVENC sessions | 12 parallel 1080p30 sessions all ran (the driver's session limit is lifted on this host) |
| Isolation, tested from inside both places | internet and DNS work; the router, the host's GPU gate and Sunshine, the other place and the old docker network were all unreachable |
| Source decode on the card | `to-resolve` decodes H.264 on NVDEC (about four times real time for 1080p60) |
| Report on the first minutes of the log | VRAM 25 sessions, NVENC 9, GPU use 45, CPU 444, RAM 61: the encoder is the first limit at Quake-class cost; a modern game's VRAM (3 to 6 GB) would come first, which this log cannot say until it holds such a session |

**Exporting from the free edition without enormous files.** DNxHR is a fixed bitrate per tier, so the default `hq` is large. Measured on a 10 s 1080p60 clip (synthetic, a busy test pattern; ProRes and the H.26x encoders vary with the picture, DNxHR does not):

| Codec | Size for 10 s | About per hour |
|---|---|---|
| DNxHR HQ | 550 MB | 198 GB |
| DNxHR SQ | 363 MB | 131 GB |
| ProRes 422 HQ | 195 MB | 70 GB |
| ProRes 422 | 145 MB | 52 GB |
| DNxHR LB | 113 MB | 41 GB |
| ProRes 422 LT | 112 MB | 40 GB |
| ProRes 422 Proxy | 55 MB | 20 GB |
| H.265 NVENC (cq 23), a delivery file | 20 MB | 7 GB |
| H.264 NVENC (cq 21), a delivery file | 30 MB | 11 GB |

The way to keep exports small: export from Resolve an *intermediate* that its Deliver page offers (DNxHR LB or SQ, or ProRes Proxy or LT when the list has it: whether the free edition on Linux offers ProRes for encoding is not confirmed here, only that the Studio edition does), then run `from-resolve FILE` (ffmpeg on the card) to make the H.265 or H.264 + AAC file that goes out, and delete the intermediate. An H.264 or H.265 export straight from the free edition on Linux is not available.

**Sharing a project between two Resolve installations (a recommendation, not built).** Resolve moves a project as a `.drp` archive (Project Manager, right click, Export Project; Import on the other side): that is the unit to hand over, and it carries the timeline, not the media. A project made in the free edition opens in Studio (the paid one adds features, it does not remove any); one made in Studio opens in the free edition but loses what only Studio has. The media must be reachable at the *same path* on both sides or be relinked. Because places are isolated by design, sharing is an explicit, narrow exchange: a folder mounted read-write in exactly the two places of a pair at the same path (for example `/exchange`), created and removed by the operator, holding the `.drp` and the DNxHR intermediates made by `to-resolve`. The paid copy would then be opened on the host with the USB key and reviewed there, and a third person takes their own copy of the same `.drp`. Resolve's database-based collaboration (a shared PostgreSQL project server) is a Studio feature and out of this setup.

**Proxy first, final pass on the paid copy (the intended flow).** The person who works in the free edition never touches the heavy originals: the proxies are made at the start (`to-resolve --quality lb FOLDER`, 41 GB per hour of 1080p60 against 198 for HQ, or ProRes Proxy at 20 GB if the free edition's Deliver page offers it), they edit and cut on those, and what travels is only the project (`.drp`) plus, if wanted, a rough export. The final stage (grade, effects, the render of the delivery file) is done on the paid copy, which relinks the project to the original media (Studio decodes H.264 and H.265) and renders from there. Keep the file names: `to-resolve` on a *folder* keeps each file's name and tree (only the extension becomes `.mov`), which is what relinking by name needs; on a single file it adds `-resolve`. Not verified: how Resolve's Relink Clips treats a changed extension, and Resolve's own proxy mode (Playback, Proxy Mode) in the free edition; both are worth one test before relying on this.

**Known problems and limits.**
- *Mouse in first-person games.* The pointer moves wrongly in a game that captures the mouse (reported while playing the Quake demo through the browser), the same symptom as Moonlight in desktop mode: the browser sends absolute positions and the game wants relative motion. Not fixed here; the places to look are Selkies' pointer-lock setting in its side panel and the game's own grab options (`in_nograb`, `in_mouse` in ioquake3). Untested.
- *Things installed by hand are lost on recreate:* VLC and htop are in the image now, but `ioquake3` and the Quake demo data (installed with `apt-get install ioquake3` and `game-data-packager quake3 --demo`, run with `ioquake3 +set com_basegame demoq3`) are not, on purpose.
- *Brave decodes video on the CPU* in a place (about 27 % of a core per stream); acceleration on the card was not tried.
- *Steam:* a `steam` command in each place installs the client into that person's folder the first time; the login and the game download are theirs and were not tried.
- *Resolve's import dialog and Media Storage* were checked only by the operator (a converted folder showed up); the free edition has no scripting, so none of it is automated.
- *AV1* is listed by the vendor for decode on any edition and was not tested; `to-resolve` re-encodes it.

**Where it can grow (not decided).** The way in from the internet below; dynamic game ports; an exchange folder per pair; a busy alert when someone opens a place while the owner plays on the host's own desktop (the card is shared); per-person disk quotas for the DNxHR intermediates; a model of what a modern game costs once one has been logged.

## Layout and rules

Every machine declares its purpose and its ways in (web through the door, Moonlight, LAN games, the bot), each with why it is open and how it
is closed: [ACCESS.md](ACCESS.md). A person may have several machines, one per purpose (`gateway desktop NAME ...`).
- `PLACES_ROOT/NAME/desktop` is the person's home (`/config` in the container); `input` and `output` are for files in and out; `.desktop.env` has the web login (0600); `.ports` has the pair of ports.
- Ports: `3010/3011` for the second place, then `3020/3021` and so on (`3000/3001` are the first one's). They are bound to **one private LAN address**, never to every interface: `place.py` refuses a public address and `0.0.0.0`.
- `restart=no`, 1 GB `/dev/shm` (browsers need it), `no-new-privileges`. A place starts stopped; the bot starts it when the person asks, through the same permission rule as the other on-demand containers.
- Everything in the person's folder is theirs: it is not read for reviews or backups without their word, and `rm` never deletes it.

## Network, addresses and limits (what a place can reach)
- **Own network per place.** `place.py` names a place's container, hostname and network interface on the host `NAMEdoc` (`herkosdoc`: the same name in `docker ps`, in the shell prompt and in the firewall's counters; names are 2 to 12 characters so it fits an interface name), and puts every place in its own docker network, `NAMEdoc-net`, a /24 of `172.30.0.0/16` taken from its port pair (3000 -> `172.30.0.0/24`, 3010 -> `172.30.1.0/24`, ...), with container-to-container traffic off. Never the shared default bridge, where two places and every other container could see each other.
- **Own LAN address per place.** Each place is published on its own address of the host's LAN interface (`--bind ADDRESS`; `PLACE_IPS` in `/etc/default/bridgeai-places`), so a person's desktop is `https://ADDRESS:3001` and the two places can be told apart in the router and in the logs. `places-net.sh up` adds the addresses (idempotent, announced on the LAN, on the interface that carries the default route: a NIC can be renumbered by the kernel) and `bridgeai-places-net.service` does it at boot. Reserve those addresses in the router so DHCP does not hand them to another device. Moonlight is unaffected: it goes to the host's own address, where Sunshine runs.
- **A place reaches the internet and nothing else.** `places-net.sh` loads the nft table `bridgeai_places` in the forward path (priority -5, ahead of docker's chain): traffic from the pool towards any private, link-local or carrier-grade range is dropped (no router, no other place, no other container, no other PC), except answers to connections the LAN opened to the published port. The host's own input chain (policy drop) already refuses what a container sends to the host itself, so the GPU gate and Sunshine are out of reach too. Audit it from inside: `curl` to the router, to the host's gate port and to the other place must fail; `curl` to a public site and DNS must work.
- **Per-place rules and counters.** Each place found in the places folder also gets rules on its own interface `NAMEdoc`, each with a counter and a comment naming it (`herkosdoc: in`, `herkosdoc: out`, `herkosdoc: too many new connections from the internet`, `herkosdoc: tried to reach the LAN`), so `nft list table inet bridgeai_places` tells each place apart. The pool-wide rules stay after them as the safety net for a place still on an older network. Making these rules exist only while a place runs is the dynamic firewall (`DYNAMIC_FIREWALL.md`).
- **A LAN game between two places (proof of concept, measured).** Two people playing each other need the one narrow exception to the rule above: `PLACE_GAME_UDP=(PORT)` in `/etc/default/bridgeai-places` lets a place reach another place on that UDP port and nothing else, and the place that hosts publishes the port on its own LAN address (`place.py create|recreate NAME --udp PORT`, saved in `.settings.json`, kept by `recreate`, `--no-udp` clears it). The other connects to that address, not to the container's: `ioquake3 +connect HOST_PLACE_ADDRESS:27960` from the other place. Tested with the Quake III demo (the id Software demo from the vendor's mirror through Debian's `game-data-packager quake3 --demo`, run with `ioquake3 +set com_basegame demoq3`): one place as a listen server, the other joined and entered the game; both rendered on the card's own OpenGL (the log says `NVIDIA GeForce RTX 3060 Ti`), the two desktops together used 13 to 15 % of the GPU (the NVENC encoders, 12 to 14 %), 1.3 GB of VRAM, about 22 to 25 % of a core each and 0.5 GB of RAM each; the streams to the browsers ran at 0.5 and 1.0 Mbit/s. The same address also lets any PC on the LAN join that server. Static for now: one port list for the whole host. A game that needs other ports, or a port that is open only while a game runs, is the dynamic version (design below, not built).
- **Finding the game in the LAN list (broadcast discovery).** A game's LAN tab sends a broadcast query, which never leaves a place's own network. `lan-discovery.py` (root unit `bridgeai-lan-discovery`, installed as `/usr/local/sbin/bridgeai-lan-discovery`) reads those broadcasts on each place's bridge with a packet socket, asks the server of every other place that publishes that game port (`PLACE_GAME_UDP` and `place.py --udp`), and answers the client from that place's LAN address and port, so the server shows in the list at the address that works for joining. A client in the hosting place itself gets the server's container address (its own LAN address has no hairpin). Only broadcasts from the place pool, only to the game ports, at most 20 a second per client; nothing to or from the LAN. Tested with the Quake III demo's `getinfo` from one place to a dedicated server in another.
- **A shared LAN server on another machine.** `q3ded/` builds a headless Quake III demo dedicated server (Debian `ioquake3-server` and the demo data; read-only root, no capabilities, 512 MB, 1 CPU) and `q3ded/run.sh ADDRESS` starts it on any Docker host of the LAN, so a game is there whether or not the GPU host is on. On the GPU host, `PLACE_GAME_SERVERS=(ADDRESS:27960)` in `/etc/default/bridgeai-places` lets every place reach exactly that address and UDP port (nothing else of that machine), and the relay shows it in the LAN list. The relay's answers are marked and leave the host untracked (`meta mark 0x51a7 notrack`): a tracked one made the client's next packet to that server skip the place network's NAT, and the server never got an answer back to it.
- **A dedicated server on the GPU host itself** (until it moves to an always-on machine): `NET_SUBNET=172.30.250.0/24 SV_FRAGLIMIT=0 sh q3ded/run.sh HOST_LAN_ADDRESS q3lan` puts its network inside the places' pool (so the firewall's game-between-places rule covers it) and publishes it on the host's own LAN address; list that address in `PLACE_GAME_SERVERS` for the relay, and the container in the sleep check's `IGNORE_CONTAINERS` so it never keeps the host awake.
- **Loading the table is one transaction.** `places-net.sh up` sends the delete of the old table and the new one in a single `nft -f`; a ruleset nft refuses leaves the old table in place (deleting first once left the places without egress rules for two minutes).
- **The home's public addresses are dropped too** (`PLACE_WAN_IPS`): a packet to the router's own public address is answered by the router like LAN traffic (admin page, SSH, DNS) and its port forwards hairpin back into the LAN, so a place could otherwise reach the router and other places' forwarded ports. Every internet line's address must be listed and kept current. The unit `bridgeai-places-net` has no `ExecStop` (stopping or restarting it never removes the rules while places run; `places-net.sh down` is by hand, after stopping the places), reloads with `ExecReload`, and does not retry an address conflict (exit 3). The rate-limit sets hold 65535 addresses (a full dynamic set stops limiting).
- **The relay cannot be stalled or crashed by a place:** queries are answered by up to 16 worker threads (a full pool drops the query, the client asks again), an answer over 1400 bytes is not relayed and a send error is logged, never raised, and a classic BPF filter on each packet socket passes only IPv4 UDP to the game ports (no fragments) before Python sees a frame.

- **Limits.** `--memory` and `--memory-swap` 9g, `--cpus` 5, `--pids-limit` 4096 (`PLACE_MEM`, `PLACE_CPUS`, `PLACE_PIDS`), so one person's session cannot starve the host desktop or the other place. What cannot be split is the card: VRAM, NVENC and power are shared by all containers and the host's own desktop (measured: 12 parallel NVENC sessions work, 8 GB of VRAM is the real ceiling). The gate's lease rules are the place to arbitrate that; there is no per-container GPU quota.
- **Per place (2026-11-28):** `place.py mem NAME 12g [--swap 4g]` gives one place its own RAM limit and swap on top (in `.settings.json`, used at
  every create/recreate, applied at once with `docker update` when it runs). A games place with a launcher hit 9g: GTA IV 2.6 GB plus ~2.5 GB of
  Steam's and the Rockstar Launcher's built-in browsers; the OOM killer took Steam's UI and the game stalled. The swap goes through the host's zswap
  (zstd) first, so what Steam and a launcher keep idle is compressed instead of killed. When something behaves oddly or Steam pops up again, check
  the OOM log and the place cgroup's `memory.events` first.
- **Steam at desktop start** is the place's choice: `place.py steam NAME auto|no` (default `no`). `auto` opens `steam -silent` from the session's
  autostart (`place-steam-autostart`, `PLACE_STEAM` set at the next recreate): Steam is ready when the person arrives and can prepare shaders in the
  background. With `no`, Steam opens only when the person opens it or picks a game (the gate launches games with `steam://rungameid`, which opens
  Steam too: that was the "sometimes it opens, sometimes not").
- **Software.** Inside the desktop there is no `sudo` that works (`no-new-privileges`): nothing can be installed or changed from the session. What a person needs is added to the image (`Dockerfile.place`: Brave, Telegram, ffmpeg, VLC, htop) or, for a one-off, installed as root from the host with `docker exec -u root` (lost when the container is recreated).

## Resolve, the free edition (a second layer)
Resolve is not in the base image: the vendor's installer is a download behind a registration form, so the operator downloads it (it cannot be fetched on anybody's behalf), and the **Studio** edition cannot be used here at all: its licence is a USB key tied to the host that has it. `build-resolve.sh DIR` takes the folder with the free `DaVinci_Resolve_<version>_Linux.zip` and `makeresolvedeb_*_multi.sh` (the package maker used on the host install), makes the `.deb` files from the vendor's file (nothing is redistributed, the folder is not in the repository), and builds `bridgeai-place-resolve` on top of `bridgeai-place` with `Dockerfile.resolve` (Qt's xcb plugin, ALSA's configuration, the OpenCL loader). It refuses a Studio file. Then `place.py create NAME --image bridgeai-place-resolve:latest --gpu` gives the place the card through the NVIDIA runtime; GPU work still goes through the GPU gate's rules (VRAM lease, concurrency, power).

What the free edition does and does not read on Linux (Blackmagic's own Linux codec table, confirmed on the host install; the operator tried an H.264 file in a place and it did not open, which is what the table predicts): **no AAC audio in any edition** (the sound of nearly every phone or game recording shows as offline), **no H.264/H.265 decoding without the Studio edition and its NVIDIA path** (there is no software fallback), and variable frame rate and interlaced footage need fixing first. What it does read is DNxHR/DNxHD and ProRes with PCM sound. So the helpers in `bin/` (tested with real ffmpeg clips, mounted read-only from this folder so a fix reaches every place at its next start without rebuilding the image) are not optional: `to-resolve [options] FILE|FOLDER [OUT]` (a Python tool, stdlib only, tested with real ffmpeg clips) looks at each file with ffprobe and decides, and says on stderr why. The video is copied untouched only when it is DNxHR/DNxHD or ProRes, at a constant frame rate and progressive; anything else, H.264 and H.265 included, becomes DNxHR at a constant standard frame rate (the nearest one when the source varies, or `--framerate`) and is deinterlaced (yadif) when interlaced; the sound becomes 24-bit PCM (PCM already there is copied; every audio track is kept). `--edition studio` leaves h264/hevc/av1 alone for a host with Studio and an NVIDIA card. `--quality lb|sq|hq|hqx|444` picks the DNxHR tier: **measured on a 10 s 1080p60 clip, `lb` 114 MB (about 41 GB per hour), `sq` 365 MB (131 GB/h), `hq` 551 MB (198 GB/h)**, so the default `hq` is generous: `lb` or `sq` is enough for a blog cut, `hqx` and `444` are 10-bit. On a folder it mirrors the tree into `FOLDER-resolve` next to it (`to-resolve ~/Videos` writes `~/Videos-resolve`, in the person's home; the tool prints the full path, each file's size and where to import from when it ends), skips what is already converted (resume, `--overwrite` to redo), runs `--workers` files at a time (2 by default), never walks into its own output, and ignores what is not video; `--dry-run` only reports. The source is decoded on the NVIDIA card when ffmpeg can (`--gpu-decode auto|on|off`; a file the card cannot decode is retried on the CPU), measured in a place at four times real time for 1080p60, while the DNxHR encoding itself always runs on the CPU. Output is written to a `.part.mov` and renamed when whole, so a stopped run leaves nothing half-made that looks finished. `from-resolve [--max-mb N] [--gpu] FILE` turns an export back into an H.264 (or, with the card, H.265) + AAC mp4 with `faststart`, sized to fit N megabytes (1900 by default, under the 2000 MB of the local Bot API). The ideas of the frame-rate, interlace and audio rules come from the community's `davincirecode10.sh` thread on the vendor's forum. Media and render folders must sit inside Resolve's Media Storage (the person's home), or a modal dialog blocks everything.

## Opening and closing from the bot (`gateway desktop`)
The person's stack opens, closes and watches only its own place, through the GPU gate on the host (`/place/*`), with a token that belongs to that place.
- **Token per place.** `place.py gate-token NAME` writes `NAME/.gate.token` (0600, the stack gets this one, through `ops/gateways_sync.py`: the stack's `"escritorio": {"host", "token"}` entry) and `NAME/.gate.hash` (0644, only the sha256: the gate reads this). `create` makes both. The token is neither the gate's token nor the host's (games, power): `/place/*` refuses those, and `/host/*` refuses a place token. A stack can therefore never open another person's desktop. `--rotate` replaces it and the old one stops at once.
- **Verbs.** `gateway desktop open|close|keep|status`. `open` starts the container and says the web addresses (http on the first port, https on the second) and the 30-minute rule; `keep` gives a new full turn; `close` stops it. Files are never touched by any of them.
- **Idle close.** The gate checks every minute. A place counts as in use when somebody touched the screen in the last 90 seconds (the X server's idle time, asked inside the container with a few lines of ctypes sent over `docker exec`, nothing installed) or when the container works at 80 % CPU or more (a render with nobody at the keyboard). An open tab nobody touches is not use. After 20 minutes of no use the person is warned; after 30 the container is stopped (`docker stop`, 20 s grace). `PLACE_IDLE_S`, `PLACE_WARN_S`, `PLACE_BUSY_CPU`, `PLACE_ACTIVE_S` and `PLACE_TICK_S` tune it. A place started by hand with `place.py start` gets its clock when the gate first sees it, so it is not closed on the spot.
- **The warning reaches the person** through `jobwatch` (the no-LLM job that runs every 5 minutes): `open` leaves an entry `{"watch": "escritorio"}` in `/workdir/jobs`, and each run asks `gateway desktop aviso` (a fixed command; nothing from the file reaches it) for the warning (10 minutes before the close, so at least 5 minutes of notice) and for the closing notice, once each. The entry ends itself when the place is closed.
- **Shared card.** Two places and the host's own desktop share one GPU (VRAM, NVENC, power). `status` and `open` say only that another place is open (a count), never whose; a real "busy" alert is future work.
- **Recreating.** `place.py recreate NAME [--image IMG] [--gpu|--no-gpu]` removes the container (refused while it runs) and makes it again from the saved settings (`.settings.json`): same folders, ports and login. This is how a place changes image.

## Games (Steam and Proton in a place)
The person's own account, signed in inside their place, never the operator's. Steam's terms are for a personal account and no sharing: nothing in this setup stores or reuses a login for anyone else.

**Why a games place differs.** Steam's client and every Proton game run inside Valve's own container (pressure-vessel, which uses bubblewrap). Bubblewrap needs an unprivileged user namespace and mounts inside it, and in a plain place all three things it needs are refused: Docker's default seccomp profile blocks `unshare`/`mount`/`setns`/`pivot_root` without CAP_SYS_ADMIN, the docker-default AppArmor profile denies `mount` and creating a user namespace, and the NVIDIA runtime's file mount over `/proc/driver/nvidia/params` (plus Docker's masked `/proc` paths) makes the kernel refuse a fresh procfs. On top of that the NVIDIA toolkit does not mount the driver's 32-bit libraries, which 32-bit games and Proton's 32-bit side need. The old `steam` shim (install through `sudo`) cannot work under `no-new-privileges` either.

**What a games place gets** (`place.py create|recreate NAME --games`, image `bridgeai-place-steam` from `Dockerfile.steam`, or `bridgeai-place-resolve-steam` for Resolve plus Steam: `build-steam.sh bridgeai-place-resolve:latest bridgeai-place-resolve-steam:latest`):
- `seccomp=/etc/bridgeai/places/seccomp-games.json`: Docker's own default profile with exactly `unshare`, `setns`, `mount`, `umount`, `umount2`, `pivot_root`, `sethostname`, `setdomainname` and `clone` allowed without the capability (`make-seccomp-userns.py`). `bpf`, `perf_event_open`, module loading, `kexec` and the rest stay behind their capabilities, which the container does not have.
- AppArmor `bridgeai-place-games` (`apparmor-place-games`): docker-default plus `mount`, `pivot_root` and `userns`. Writes to `/proc/sys`, `/proc/sysrq-trigger`, `/proc/kcore`, most of `/sys`, `/sys/firmware` and `/sys/kernel/security` stay denied (checked from inside).
- `systempaths=unconfined` (no masked `/proc` paths, which bubblewrap's new procfs needs); the AppArmor profile above is what still guards them.
- The GPU as CDI device `bridgeai.local/games=all` (`/etc/cdi/bridgeai-games.json`, from `gen-games-cdi.sh`): the same driver as the NVIDIA runtime, without the `/proc` params override and with the host's 32-bit NVIDIA libraries mounted read-only. `bridgeai-games-cdi.service` remakes it at boot and whenever the toolkit refreshes its own spec (driver or toolkit change).
- Unchanged: `no-new-privileges`, no capabilities (CapEff 0), no `sudo`, no `--privileged`, no `/dev/uinput`, the same network, limits and folders.
- **What it costs:** the kernel's user-namespace code is reachable from inside the container. That is the attack surface a kernel bug there would use, so the host's kernel must be kept updated, and `--games` is only for places that run games.

**Host setup, once (root):** `install-games-profile.sh [DOCKER_DEFAULT_SECCOMP_JSON]` installs the seccomp profile, the AppArmor profile, `bridgeai-gen-games-cdi` and its service. Without the files, `place.py --games` refuses to create the place and does not fall back to weaker defaults. After a Docker upgrade, run it again with that version's default profile.

**Epic Games in the image.** `Dockerfile.steam` installs Heroic Games Launcher (the open-source Epic, GOG and Amazon client), the release .deb pinned by version and sha256, started with `--no-sandbox` like Brave. The person signs in to their own Epic account in it; games run under Proton/Wine with the same runtime Steam uses.

**Quake III demo in the image.** `Dockerfile.steam` also installs ioquake3 and the Quake III Arena demo data (made at build time by Debian's `game-data-packager quake3 --demo`, which then is removed), with a menu entry and `quake3-demo` (window 1280x720, the data in `/usr/lib/quake3/demo`, the person's settings in `~/.q3a`). A place that hosts a game for others needs `--udp 27960` (and the router forward for players outside the LAN).

**Real bubblewrap, not proot.** The base image links `~/.local/bin/bwrap` to proot at every start and sets `BWRAP` to it unless `BWRAP` is already set; Steam's runtime takes `BWRAP`, so Steam and every Proton game ran under proot (ptrace on each system call: low frame rates with the card nearly idle). `Dockerfile.steam` sets `BWRAP=/usr/bin/bwrap`. For a place running an older image, `ln -sfn /usr/bin/bwrap ~/.local/bin/bwrap` inside it fixes the next Steam start (the base image puts the proot link back at the next container start).

**An open game holds the place.** A place where a game runs (Steam's game launcher `SteamLaunch`, any Windows program under Proton/Wine, or the Quake engine; `PLACE_GAME_PROCS`) is never closed by the gate's idle clock, even paused in a menu with no input and little CPU, and `place.py stop` refuses it unless `--force` (updates wait for the game to close; send `place.py notify` first). The host itself does not suspend while any place runs (the sleep check counts running containers and Steam).

**A Quake-only place.** `Dockerfile.quake` puts the Quake III demo (same launcher and menu entries) on the plain place image, without Steam (the base image's `steam` shim is removed) and without the games profile: `place.py create NAME --image bridgeai-place-quake:latest --gpu --udp 27960`.

**Holding a place open.** `place.py hold NAME on|off`: the gate's idle clock never closes a held place (a `.hold` file in its folder), for a person who cannot reopen it yet (no bot). Off when the operator says so.

**First-person games in the browser: Ctrl+Shift+X.** The web client (Selkies) has a gaming mode: Ctrl+Shift+X goes fullscreen, locks the pointer with raw motion (no desktop acceleration) and sends every key to the game, Esc included. Three Esc presses in a row (or Ctrl+Shift+X again) leave it. The raw pointer and the keyboard lock of this mode are Chrome, Brave or Edge only: Firefox has neither. Other shortcuts: Ctrl+Shift+F fullscreen only, Ctrl+Shift+M the client's menu, Ctrl+Shift+G an on-screen gamepad. First-person games need it (the pointer captured, every key to the game); the pointer on the desktop itself works well without it (operator, 2026-11-30, once the per-second WebRTC client stats were off; see Ports).

**Firefox and H.264 over WebRTC.** Firefox (ESR 153 on Debian, with OpenH264 and libavcodec present) shows "This session streams H.264 video, which this browser cannot decode" in WebRTC mode; switched to WebSocket in the client's side menu (Ctrl+Shift+M) it plays (operator, 2026-11-30). The cause is not confirmed (likely no hardware decode offered to WebRTC on Linux with NVIDIA). Chrome, Edge and Brave work in either mode. The door's guide tells a Firefox user to pick WebSocket when that message shows up.

**Gamepads: where they work, what was checked, the plan (2026-11-26).**

| Way in | Gamepad | Checked |
|---|---|---|
| Host desktop, Moonlight (host Sunshine) or Parsec | Should work: Sunshine creates virtual pads through the host's `/dev/uinput` | The operator recalls it working with Moonlight and Parsec. That was before the host was reinstalled, and nothing is on record. The host's Sunshine log today has no gamepad lines (it starts a new log each run). `REMOTE_DESKTOP.md` still says "not tested with a real pad". |
| Place, Moonlight (Sunshine inside) | **No, by design** (no `/dev/uinput` in a place) | Confirmed in a place's Sunshine log: `Gamepad xseries/ds4/ds5/switch is disabled due to gamepads.virtualhid-not-available`. |
| Place, browser (Selkies) | Should work: 4 virtual X-Box 360 pads with no kernel device | The operator reports it does not work. Not yet known whether the cause is the browser or the place. |

How the browser path works:
1. The page reads the pad through the browser's Gamepad API.
2. It sends button and axis messages over the same WebSocket as the stream, so the door's proxy carries them too.
3. Selkies serves them on `/config/.XDG/selkies_js0..3.sock`.
4. The session's `LD_PRELOAD` interposer makes `/dev/input/js0..3` and `event1000..1003` read from those sockets. Today that preload is `selkies_input_interposer.so`, the fake `libudev` and the v4l2 interposer.
5. A program sees the pad only if that preload is loaded into it. In a running games place no process had the joystick interposer mapped when checked.

Plan, in order (each step tells browser, place and game apart):
1. **No pad needed:** in the operator's own place, open the on-screen gamepad (Ctrl+Shift+G) and read `/dev/input/js0` inside the place through the interposer (a small reader under the same `LD_PRELOAD`).
   - If events arrive, the place side works.
   - If they do not, the place side is broken: the preload or the sockets.
2. **Real pad in the browser:** Chrome, Brave or Edge, tab focused, press a button first (browsers hide pads until then). Same reader as step 1.
   - If the on-screen pad works and the real one does not, the browser is the cause.
3. **Per program:**
   - Quake demo (SDL, `in_joystick 1`; binds in Setup → Controls).
   - Steam, which is 32-bit: it needs `selkies_input_interposer_32.so` and the 32-bit fake `libudev`. The base image's own Steam installer adds both, but our `steam-installer` package may not. Check what Steam's processes actually load.
   - A Proton game: Steam's runtime container must keep the preload.
   - Fix what fails, in the image, without giving the place any device.
4. **Moonlight in a place, without `/dev/uinput`** (design, not built): a small `LD_PRELOAD` shim for the place's Sunshine. It answers Sunshine's `/dev/uinput` gamepad calls itself and writes the pad to Selkies' sockets, so a Moonlight pad becomes one of the same 4 virtual pads, and no device appears on the host.
   - Rejected: handing `/dev/uinput` to a place with a host udev rule that hides its devices. A place could still create a keyboard that reaches the host session or another place.
5. Write each result in this table and in the person guides.

**Desktop icons for what is installed.** The games images run `place-desktop-links --watch 60` from the session's autostart. It keeps one icon on the desktop per thing the person can start, so one click in the browser starts it:
- the place's launchers (Steam, Heroic, the Quake III demo, Resolve where present, Force-close game);
- every game installed in any Steam library, with Steam's own icon, started with `steam://rungameid/ID` (Proton, the runtimes and the redistributables are left out);
- every Epic game installed through Heroic.

In a place with Sunshine the same games appear in Moonlight's list for that host: an app per game in Sunshine's `apps.json`, with its cover (Steam's portrait art converted to PNG). Each starts detached through Steam and sizes the screen to the client first. When the list changes, Sunshine reloads it by saving its first app unchanged through the admin API on localhost, so a stream in progress is not cut.

It only writes and removes its own `bridgeai-*.desktop` files, removes an uninstalled game's icon, and marks each launcher trusted for Xfce (executable, with the checksum Xfce keeps in the file's metadata), so a click never asks. Selftest: `desktop_links_selftest.py`.

**Force-closing a hung game.** Each games image has `kill-game` and a menu entry (Games → Force-close game): it kills every Windows program under Proton/Wine (game, launcher, anti-cheat helpers), their Wine servers and the Quake engine, and leaves Steam, Heroic and the desktop open. From outside: `place.py kill-game NAME`. A game that hung on leaving a match (busy at full CPU, the card idle) is the case it is for.

**Notices to the person (desktop + their bot).** The gate sends every state change of a place (open, warned before the idle close, closed for being idle, stopped) to the wake service (`PLACE_NOTIFY_URL`, a drop-in of the gate's user unit), which sends it through the person's own Telegram bot in their language (its config `lugares`: place → bot and language; a bot the operator shares only reaches the person). The first notice of each place carries the how-to: where to turn it on and off (the door, the bot) and to leave it off when not in use. The warning also shows on the desktop itself (`lang` in the place's `.settings.json`, kept by `place.py`). A person without a bot gets only the desktop notice. A notice never blocks or fails the gate.

**Desktop notifications.** `place.py notify NAME TITLE BODY [--seconds N] [--normal]` shows a notification in the person's running session through XFCE's own notification service (top right, stays until closed by default): for warnings such as "the desktop restarts in 5 minutes". Write it in the person's language. Over a game in exclusive fullscreen it may not show.

**An extra game library on another disk.** `place.py create|recreate NAME --library HOSTDIR` mounts one host folder read-write at `/config/SteamLibraryExtra` (added in Steam under Settings → Storage). Only a real folder (no links, no `..`) strictly inside `PLACE_LIBRARY_ROOTS` (default `/mnt/nvme-data/places`) and owned by the place's own uid is accepted: a place never gets a whole disk. The second disk is mounted by the host with `nofail,nosuid,nodev`, and each place gets its own empty folder under `places/`.

**Saving disk across places (to think about, one host first).** Several people with the same game each keep a full copy today. Options: hard links between libraries (what the first copy here used; free, but a file Steam rewrites in place would change every copy, and Steam's own verify may not notice), a read-only shared library with an overlay per place (the shared lower layer is never written, each place's changes go to its own upper layer; needs a root-made overlay mount per place), or a filesystem with reflinks (btrfs/XFS: copies share blocks until written; ext4 cannot). Across hosts it is harder (a network filesystem under a game is slow and fragile). Each person still needs their own licence for what they play: sharing is only about bytes on disk.

**Steam in the place.** Debian's `steam-installer` (apt-checked). `/usr/local/bin/steam` and the menu entry start it with `-cef-disable-gpu`: Steam's built-in browser (the whole client UI) draws only a black window on the virtual X display otherwise, and games still use the card. On first start it asks once to install (Install, a few minutes) into the person's home. A library brought from elsewhere is added in Steam (Settings → Storage), or as entry `"1"` of `~/.steam/debian-installation/steamapps/libraryfolders.vdf` before the first start. A library copied with hard links (`cp -al`, same filesystem) takes no extra disk.

**Tested (2026-11-25):** bubblewrap with user, pid and uts namespaces and a fresh `/proc` inside the place; Steam's own client running under pressure-vessel to its sign-in window; Vulkan on the card inside the place; 64-bit and 32-bit `libGLX_nvidia` in the loader cache; the place's Sunshine still running. **Not yet tried:** sign-in and an actual Proton game launch (they need the person's account).

## Files in and out through Telegram (built, not yet tried on a real desktop)
The next step for a studio (originals kept, a one-click import inside Resolve, a project handed to the one Resolve Studio seat and back) is designed in `STUDIO_PIPELINE.md`.
The person sends and receives everything through the bot and works in Resolve on the desktop. Only the place's `input` and `output` folders are reachable; `desktop` (the person's home) never is.
- **In:** `gateway desktop upload PATH [raw|lb|sq|hq]`. The file must be one the person sent (inside the stack's work dir, nothing hidden on the way). It is streamed to the gate's `POST /place/input` (up to 1.9 GB, a free name when taken, written as a hidden `.part` and renamed when whole, refused when it would leave less than 8 GB free). A video is then converted inside the place with `to-resolve` (DNxHR + PCM, default `hq`) into `input/resolve/NAME.mov`; that needs the place open, and says so when it is not (`gateway desktop convert NAME` later). `raw` (older: `crudo`) skips the conversion.
- **Work:** the person edits on the desktop and exports into `/output`.
- **Out:** `gateway desktop download [NAME] [raw]` (newest export without a name). A video that Telegram cannot play (`.mov`, `.mxf`, `.mkv`, `.avi` ...) or over 1.9 GB is first made into an mp4 that fits with `from-resolve` (inside the place, in the background, into `output/telegram/NAME.mp4`; the bot is told to ask again later); an mp4 that fits is downloaded as it is, into the stack's `/workdir/lugar` and sent as a `MEDIA:` line. A file over the limit that is not a video stays where it is. `gateway desktop files` lists both folders and counts what is still being made; `gateway desktop delete NAME` deletes an export **only after the person says it arrived**.
- **Gate endpoints** (the place's own token only): `GET /place/files`, `GET /place/file?name=`, `POST /place/input?name=`, `POST /place/convert`, `/place/shrink`, `/place/delete`.
- **Links are never followed.** The person's own container writes into `output` and can plant a symbolic link there; the gate runs as the host user and could be made to read the host's files through it (its own token file, for one). So every open walks the path one directory at a time with `O_NOFOLLOW`, serves only regular files, lists no links, and a name is one safe component per level (no `..`, no leading dot or dash, at most three levels). Both ends are tested with planted links to a host file, a folder and the person's home.
- **Folder ownership: each place its own uid (since 2026-11-26).** Before, every place ran as uid 1000, which on the host is the operator's own login account (the gate's too): anything that got out of a container landed in that account, and the places could read each other's files. Now each place runs as its own uid, 3001 plus its port slot, reserved on the host as an account `place-NAME` with no login and no home (`PUID`/`PGID`, `UMASK=002`).
  - The home (`desktop`) is the place's alone, 0751 (others may only pass through: the gate checks `SteamLibraryExtra` with `lstat`). `input` and `output` are the place's with the gate's group, setgid, 2770: the gate streams uploads into `input` and reads and deletes in `output` on the host; what the place makes there (umask 002, setgid folders) stays the gate's to delete. `recreate` puts these modes back if the person changed them.
  - Commands the gate and `place.py` run inside a place use its uid by number (right after a start, s6 has not yet renamed `abc`).
  - `place.py set-uid NAME` moved the places made before (only files of uid 1000 change owner, with `find -P -xdev`, never through a link), under the lock the gate honours, and recreates in the same lock. A restore of a snapshot from before the change gives its files to the place's uid again.
  - An extra library must belong to the place's uid; a library shared by two places is refused by `set-uid` (one uid cannot own it for both).
- **Not done:** a video that does not fit even after shrinking (a very long export at 1.9 GB is about 3 Mbit/s for 80 minutes; `from-resolve` refuses below what is watchable), other big files in pieces, and a per-person disk quota. Whether Telegram's own player takes the shrunk mp4 and how `MEDIA:` treats an arbitrary document type (a `.drp`) were not tried.

## Ports
Only the web door of the desktop is published, and only on the LAN: `3011/tcp` (HTTPS) and `3010/tcp` (HTTP, redirects) for the second place, then `3021` and `3020`, and so on. By default Selkies streams over a WebSocket on the same port, so no UDP range is needed (confirmed: the streams work with only the two TCP ports published). Over TCP a lost packet holds the ones after it, so on a lossy line the picture and the sound stop together for a moment. The plain-HTTP port answers the same login as the HTTPS one (it does not redirect), and a browser that refuses the self-signed certificate can use it on the LAN. Resolve's own scripting listener (TCP 15000) stays inside the container and is never published. What "giving her the ports" means is the on-demand door below: the one TCP port of her place, opened for a limited time at her request and closed otherwise.

**WebRTC (UDP), by hand on the games places so far.** Selkies can also send the stream over WebRTC: video over UDP, where a lost packet does not hold the next ones. It needs, in the place's environment, `SELKIES_MODE=webrtc`, `SELKIES_WEBRTC_UDP_MUX_PORT=<port>` (one UDP port, published without remapping), `SELKIES_WEBRTC_PUBLIC_IP=<the place's LAN address>` (the container sits on a bridge network, so it must announce the address the browser can reach) and `SELKIES_ENABLE_DUAL_MODE=true`, which keeps WebSocket as a choice in the client's side menu. Measured on 2026-11-28 in the LAN, a game at 60 FPS: WebSocket had freezes (the Selkies log showed stalls of 13 to 62 frames over the day's sessions), WebRTC had none in 8 minutes (the browser's own `freezeCount` stayed at 0, no frames dropped, no packets lost). This is set up by hand only (the place's env file plus `--udp <port>` on recreate); `place.py` does not do it yet (pending: one UDP port per place, opened only while the place runs). From the internet it also needs that UDP port forwarded on the router; not tried yet. On a clean home network both modes work.

**What the person sets in the browser.** In the client's side menu (Ctrl+Shift+M): **Turbo** stream mode ("Turbo mode disables all VNC logic and encodes all frames like a traditional video encoder"; without it a game can look uneven). `place.py` already starts the games places with `SELKIES_VIDEO_STREAMING_MODE=true`, the same mode, and the door's guide still tells the person to check it in the menu. **WebRTC** in the same menu when the picture freezes now and then, over WiFi or from outside, on a place that has it. The desktop streams at 60 frames per second (`SELKIES_FRAMERATE`), so capping the game at 60 FPS gives the most even picture (measured 2026-11-28 with the stream at 144: uncapped, the game's 1% lows sat near 46 FPS against averages of 109 to 195; capped at 60 the picture was even). The door's browser guide carries these lines in every language, and points to Moonlight first for a person who has it.

**The browser stream plays well; never enable per-second client stats.** With the stats off, the browser stream runs a steady 60 FPS in games and in 3D apps (Substance Painter), by the page's own FPS meter, and the pointer on the desktop moves well even outside game mode (operator, 2026-11-30, over WebRTC in the LAN). A game left uncapped is fine too: Shadow Warrior 2 at a median of about 215 FPS (up to 300, MangoHud) played perfectly through the browser, so capping the game is not needed for the stream. The regular hitch about once a second seen before was `SELKIES_ENABLE_WEBRTC_STATISTICS=true`, set by hand on a games place on 2026-11-28: the Selkies page then calls `getStats` every second and sends the result to the server, and the picture stalled each second, in games and in 3D work alike. Moonlight was never affected. Rule: never enable per-second client statistics on a place; measure on the server side, or with a short on-demand diagnostic that is switched off again. Turbo mode made no difference either way. Moonlight remains an equal choice for a person who has it (an app, lowest delay on a weak connection, paired once with a PIN), not a fix for the browser.

## The way in from the internet (design only, not built)
The current plan is the door (`DOOR.md`): one always-on web front that wakes the host, opens the place through the gate and proxies the session, so no place port is forwarded any more.
Today a place answers only on the LAN. Anyone outside gets in only through a door that is **closed by default and opened on request**, for a limited time, by the person asking the bot. Two ways, the first preferred:
1. **A tunnel that exists only while open** (outbound connection from the host to an edge service with its own login in front), started on the person's request and stopped after a time. No inbound port is ever opened, so the host firewall can stay as it is.
2. **A firewall window plus a port forward on the router**: a set in the host's own firewall table with a timeout per source address, and a forward made on request and removed at the end. More moving parts (the router, the person's changing address), and Selkies' WebRTC wants UDP.
**What exists today (way 2, by hand):** a place that is to be reached from outside gets its own LAN address like any other (`place.py create NAME --bind ADDRESS`, reserved in the router), and the router forwards one TCP port to that address's HTTPS port (the stream travels over a WebSocket on the same port, so no UDP is forwarded). The host's input chain is not in the way (a published container port goes through NAT and the forward path, not through input). What protects it: the desktop's own login (28 random characters, kept 0600), the container only listens while the place is open (the idle clock closes it after 30 minutes without use, and the forward then points at nothing), and `places-net.sh` rate-limits NEW connections from a **public** address to any place's web ports (`PLACE_NEW_PER_MIN`, 30 by default, burst twice that; the LAN is not limited), so the password cannot be guessed at speed. It is not a login in front of the login: the tunnel with an identity provider (way 1) is still the better design, and the forward should be removed in the router when the test is over.

Either way the request, the time left and the close are visible to the person (`/abrir`, `/cerrar`) and to the operator, and the window ends by itself.

## A Moonlight stream of the place (Sunshine inside, built, tested without a client)
`Dockerfile.sunshine` / `build-sunshine.sh` add Sunshine (a pinned release, its sha256 checked) on top of the place image, and `place.py create|recreate NAME --image bridgeai-place-sunshine:latest --sunshine BASE` turns it on for one place. It runs inside the person's own session, captures the session's X display and encodes on the card (`h264_nvenc`, `hevc_nvenc` found in the test), under its own base port so it never meets the host's own Sunshine (47989) or another place.
- **Ports** (offsets of the base; 49989 as an example): TCP 49984 (pairing, HTTPS), 49989 (HTTP), 50010 (RTSP); UDP 49998 (video), 49999 (control), 50000 (audio), 50002 (microphone). Published on the place's own LAN address, **the same number outside and inside**: Sunshine tells Moonlight its own ports, so the router must not translate them. The admin page (base+1, 49990) is **never published** and only answers over localhost (`origin_web_ui_allowed = pc`). In Moonlight the host is typed as `ADDRESS:BASE`. Two places must not have overlapping ranges (`place.py` refuses it); `PLACE_SUNSHINE_BASES` in `/etc/default/bridgeai-places` puts the TCP ports under the same limit on new connections from public addresses as the web ports.
- **Input without `/dev/uinput`.** Sunshine can inject keyboard and mouse through X (XTEST) as well as through uinput. The container is never given `/dev/uinput`: that device belongs to the whole host, and what a place creates there shows up in the host's own desktop session (a place could type into the operator's desktop). The price is no gamepads. Checked: no `uinput` device in the container, the host gained no input device, Sunshine logs only "No gamepad input is available". **Found with the first real client (2026-11-26): no mouse or keys.**
  - Cause: Sunshine inherited the session's `LD_PRELOAD`, where Selkies' input interposer intercepts `open("/dev/uinput")`. Its keyboard and mice became Selkies' virtual devices (`selkies_event3000..3002`, "libvirtualhid Keyboard/Mouse"), and the X server never reads those.
  - Fix: `place-sunshine` unsets `LD_PRELOAD` before starting Sunshine, so it falls back to XTEST.
  - Gamepads are unaffected: they still need the host's uhid and stay off.
- **The desktop's size in Moonlight.** The place's X screen is Xvfb, sized by the web client; after a restart with no browser it is 1024x768, and Sunshine streams it as it is.
  - Sunshine's apps list is now written by `place-sunshine`: Desktop, plus Steam Big Picture where Steam is installed. Both run `place-sunshine-res` first.
  - `place-sunshine-res` sets the screen to the Moonlight client's size (Sunshine's `SUNSHINE_CLIENT_WIDTH/HEIGHT/FPS`, digits in sane ranges only) through `xrandr`/`cvt`.
  - A browser that connects later resizes it again to its own window.
- **Pairing:** `place.py pair NAME PIN`, run after the person adds the host in Moonlight (it shows the PIN): it reads the pending pairing from Sunshine over localhost inside the container and sends the PIN with its id. With a test client the PIN released the waiting pairing but Sunshine's reply said `status: false`, probably because that status is only true once the whole exchange finishes; the command says plainly when Sunshine did not confirm. Moonlight shows whether it worked.
- **From the bot:** `gateway desktop pin NNNN` (the person confirms the PIN Moonlight shows, so nobody runs `place.py pair` by hand), `gateway desktop devices` (devices paired, by name and short id) and `gateway desktop revoke NAME|ID|all`. The gate (`/place/moonlight`, `/place/moonlight/pin`, `/place/moonlight/unpair`, the place's own token) asks the place's Sunshine over localhost inside the container, the admin password read from the container's environment; the list never carries a certificate.
- **Router:** forward exactly those TCP and UDP ports, same numbers, to the place's address; never the base+1 port.
- **Address safety.** `places-net.sh up` refuses an address that another device of the LAN already answers on (a place address is a second address of the host's own network card, so a duplicate breaks that device); a duplicate was taken once during the first test and removed at once.

## Dynamic game ports (design, not built)
Superseded by the wider design in `DYNAMIC_FIREWALL.md` (a preset per service, rules only while a place runs, matches between places, conflict claims, tunnel vs router forwards). The first idea follows.
Docker fixes the published ports when a container is created, so "open the port when a game starts" cannot be done by publishing. The dynamic form lives in the host firewall instead: the gate gets `/place/ports` (the place's own token; `open` with protocol, port and a lifetime, `close`, `list`) and keeps a small nft table of its own with two things per open port: a DNAT from the place's LAN address and port to the container, and the permission for the other places to reach that container port. Every entry carries an expiry that the gate's one-minute clock enforces, the ports a person may ask for are capped in number and range, and an entry is removed when the place closes. Different games need different ports (Quake III 27960/udp, Source games 27015 tcp and udp, Minecraft 25565/tcp): a small table of known games maps a name to its ports, so the person says "open the Quake port" and nothing free-form reaches the firewall. Scale: each place needs its own LAN address (aliases on the interface cost nothing, but each should be reserved in the router) and one entry per open port; the limit is the card (8 GB of VRAM: a Quake-class game takes about 0.3 GB, a modern one 3 to 6 GB, so two modern games at once is the ceiling), not the network (a stream is 0.5 to 1 Mbit/s here) nor the encoder (12 NVENC sessions tested).

## Choosing the desktop at the door (design, not built; tried 2026-11-26)

The person picks the desktop when entering: Switch on becomes Switch on with a choice that remembers the last one. Each choice is an image of the same family, and the place is recreated on it when the choice changes. A recreate takes seconds, and the home folder, ports, login and Moonlight pairing stay. Every choice runs the same rules (profile, limits, network), so trying them is also the compatibility test.

What was tried, in throwaway containers with no ports and no GPU, with screenshots taken from inside:

| Desktop | Image | Memory at idle | Notes |
|---|---|---|---|
| XFCE as today | `webtop:debian-xfce` (+ bridgeai-place) | ~0.55 GB | No wallpaper, the stock look |
| XFCE styled | same image + `arc-theme`, `papirus-icon-theme`, `plank`, `fonts-inter`, a few `xfconf-query` settings | ~0.57 GB | Dark theme, icons, a dock; nothing else changes, so Steam, Proton and Moonlight need no new test |
| KDE Plasma | `webtop:debian-kde` | ~0.55 GB | The most complete look, about the same memory at idle. It runs `kwin_x11` on the same Xvfb, so Sunshine, Selkies and the X11 tools work the same. The games and Sunshine layers would be built a second time on it (`BASE=` of each Dockerfile). |

Measured idle memory was about the same for both, so memory is not the deciding cost. The cost is a second image chain to build and test (place, sunshine, steam, resolve-steam).

**Wayland.** The places run X11 today (Xvfb, one display, `:1`). The base image also has a Wayland mode (`PIXELFLUX_WAYLAND=true`): Selkies' own compositor, encoding on the card, with the desktop (XFCE) on `Xwayland :1` inside it. So the web stream would come from Wayland, but the desktop and almost every game would still be X11 clients through Xwayland.
- Sunshine inside a place captures X11 (`capture = x11`); in that mode it would capture the rootful Xwayland, which is untested.
- A full Wayland desktop (KDE on `kwin_wayland`) would need a headless KWin. Sunshine would then capture through the compositor's screen-cast portal, since KMS capture needs `CAP_SYS_ADMIN`, which a place never gets.
- Worth trying as one more choice at the door once the X11 choices work: it can lower latency in the browser. It is not a requirement for any game we run.

## Load, CPU by weight, the user's name, installing software (2026-11-26)

- **The load on the panel.** `place-load` runs in a genmon item on the top panel every 3 s: `Máquina 34%  Mío 80%  GPU 51%`, with details in the tooltip.
  - *Machine* comes from `/proc/stat` and `/proc/meminfo`, which inside a container describe the whole machine.
  - *Mine* is this desktop's own cgroup against its own CPU cap.
  - The two differ: the machine can be free while a desktop sits at its own cap, and the line shows which is which.
  - The door shows the same machine figures to everybody (gate: `host` in `/place/state`, numbers only).
- **CPU by weight.** The gate no longer leaves each place at a fixed 5 cores.
  - Every running place may use up to all cores but one (`PLACE_CPU_CEIL`).
  - When places compete, the kernel splits by weight (`docker update --cpu-shares`, live, only on change): a game open 4096, a person at the screen 1024, a place nobody touches 256.
  - `PLACE_DYNAMIC_CPU=0` turns it off. A recreate puts `place.py`'s fixed limit back until the next minute.
- **The name on the desktop.** The Linux user inside every place is `abc` (the base image's services start under that name, so it is not renamed). At start, `/custom-cont-init.d/50-place-name` sets its full name to the container's name (NAMEdoc), which is what the panel's user button and the session menu show.
- **Installing software, without sudo.** A place has no working `sudo` (`no-new-privileges`, no capabilities), and that stays: sudo would open every setuid binary, and what root installs lives in the container layer, which a recreate throws away. What a person can install, kept in their own home:
  - the base image's `proot-apps`;
  - AppImages;
  - Flatpak `--user` in the games places, where user namespaces work;
  - `pip --user`.

  Anything everybody needs goes into the image.

## Shaders and the web stream, measured by the gate (2026-11-30)

The gate's clock (every minute, each running place) keeps two more records, next to the MangoHud frame rate (`fps` in `/place/diag`). Both go into one
per-host file, `places-history.jsonl` next to the gate's other logs (`PLACE_HISTORY_FILE`), one JSON line per record, numbers and fixed words only
(an appid, counts, times; never a path, a log line or a connection id), 30 days of a person's detail (`PLACE_LOG_DAYS`).

**Shader pre-compile (`gpu-host/gate/shader_stats.py`).** Steam's own logs in the place's home: `logs/shader_log*.txt` (Fossilize replay: start,
"Still replaying APPID (P%, x/T)" per DB segment, done, completed, destroyed; UTC) and `logs/content_log*.txt` (shader and game downloads with their
sizes). Read from the host through O_NOFOLLOW directory fds (the home is search-only, a planted link is not followed); when the host may not enter,
the same file runs inside the place as the person's user and only its JSON comes back, checked again.
- One record per finished replay: game, start, length, pipelines (the sum of the segments' totals), segments, pipelines per second, cold or warm (a guess:
  cold = the first finished replay of that game in that place), whether a shader download came before it, completed or interrupted; and, when the gate
  saw it live, what was around it: the place's CPU limit and weight, places running, the card's use, whether a game was open, the driver.
- A run slower than a third of its game's median (same cold/warm class, 3 runs or more) is kept and flagged as an outlier.
- While a replay runs, `/place/state` and `/place/diag` carry `shaders`: `{"app", "pct", "done", "eta_s", "basis", "confidence", "cache", "pipelines_est"}`.
  The pipelines left come from its own percentage (from 5 %) or the game's past runs; the speed from that game's past runs on this host (`basis:
  history`), else the host's median over all games (`host-median`), else the run's own pace (`this-run`, which also wins past 25 %); `none` with a note
  when there is nothing. `slow` is set when the run goes under a third of the usual speed; `paused` when no line came for 15 minutes.
- Measured 2026-11-30: Wolfenstein II 3,811 pipelines in 27 s cold (141/s), 2-4 s warm; appid 10090 54,830 in 556 s cold (99/s); GTA IV 300,531 in
  323 s, 320,422 in 1,044 s (the outlier), 365,342 in 255 s, 349,847 in 209 s.
- After 30 days only the rates and sizes stay, per game with no place or time (`shaders-profile.json`), so estimates keep working.
- `shader_stats.py table [--runs] [--place P]` prints the history per game (with the last run's cause); `shader_stats.py estimate --app N [--place P]` how long a replay would take here.

**Why a game recompiled (2026-11-30).** Tonight appid 10090 replayed ~55k pipelines with no game update in between. Each run now also stores
`env`: the NVIDIA driver (the gate's, else `/proc/driver/nvidia/version`), the Steam client build (`"version"` of
`package/steam_client_*.manifest` in the place's Steam folder, the highest) and Steam's runtimes (`ubuntu12_32/steam-runtime/version.txt` = scout,
the runtime folders of `ubuntu12_64` and `steamrt64`, and `steamapps/common/SteamLinuxRuntime_*` = sniper/soldier, what Proton games run in; each
from its `version.txt` or the `depot` line of `VERSIONS.txt`). They are read like the logs (directory fds, no link followed; inside the place when
the host may not enter), at most every 10 minutes. And `cause`, against the same game's last finished replay in that place:
- `first`: none before; `game_update`: a game download finished in between; `shader_download`: only Valve's pre-compiled shaders did;
- else what changed: `driver`, `steam_client`, `runtime` (joined with `+`), or `unknown` when nothing recorded changed (or the last run has no
  versions: runs from before this change).
`table` shows the last cause per game; `--runs` each run's cause, driver, client and runtimes. While a replay runs, the status carries `why`
(`update`, `driver`, `steam`) for the person's line below.

**What the person sees while Steam compiles.** When the gate's live `shaders` state has a replay, the door's page (the place open) and the bot's
`gateway desktop status` add one line, in English "CoD: World at War updated: compiling shaders, ~2 min" (es/ru/en at the door; the bot's
status is in Spanish like the rest of it). The game's name comes from the place's Steam appmanifest (the one the gate already reads for
`prep`), else "the game"; "updated" only when a game download came before the replay, "(the video driver changed)" or "(Steam
updated)" when that is the cause; no estimate yet / paused are said as such. Everybody sees it, not only the diagnostic mode.

**The web stream (`gpu-host/gate/stream_stats.py`).** Selkies has two transports (`SELKIES_ENABLE_DUAL_MODE`, the person switches in the page) and
they are measured differently:
- **The WebRTC stats must stay off.** The file below exists only with `SELKIES_ENABLE_WEBRTC_STATISTICS=true`, and that setting is itself what made
  the browser stream hitch about once a second (found 2026-11-30: the page calls `getStats` every second and sends it to the server; with it off the
  stream runs a steady 60 FPS, in games and 3D apps). So it is off on every place and is switched on only for a short on-demand diagnostic. With it
  off there is no file: the place's state carries `webrtc_fps: "not measured"` and nothing is recorded, which is the normal case. When a file does
  show up, the gate's log says once per stream start that the stats are on and must be switched off after the diagnostic.
- *WebRTC* (only during such a diagnostic): with `SELKIES_ENABLE_WEBRTC_STATISTICS=true` the page's own WebRTC statistics land in `/dev/shm/selkies-stats-video-<start>.csv` in the
  container (about a row a second, ~1150 columns, UTC). /dev/shm is gone when the place restarts, so the gate reads it while the place runs, with a short
  script run inside as the person's user; only finished minutes come back. Columns are matched by prefix and suffix (`inbound-rtp-<id>.framesPerSecond`),
  never by the id; the generic `inbound-rtp.*` columns are stale. Per minute: received fps min and median, seconds under `PLACE_STREAM_LOW_FPS` (55)
  and the longest run of them, jitter and round trip median and max, the sender's quality limitation, and the freezes, dropped frames and lost
  packets only when those counters move (on 2026-11-30 they did not move in 6 minutes while fps and jitter did). One stats file is one session.
- *WebSocket*: Selkies writes no statistics file and the page reports no frame rate to the server on this transport (Selkies 2.2.1: the `_f`/`_l`
  reports go only over the WebRTC data channel, and its Prometheus `/api/metrics` is off unless `SELKIES_ENABLE_METRICS_HTTP=true`). What the server
  does record is its own backpressure stalls in the container's log ("Backpressure TRIGGERED ... EffDesync:Nf ... path holding|delivered", the same
  lines `diag/selkies-stalls.py` counts), which the gate reads with `docker logs` from the host: a session runs from "Client ... connected" to
  "disconnected", with its stalls, stalls per hour, network ("holding") vs browser ("delivered") and frames behind. Its frame rate is "not measured".
  Measuring it would need the page to send its decoded frame rate over the WebSocket too (a client change) and the metrics endpoint on.
  A log session that overlaps a stats file is that WebRTC session's page, not a second session.
- Each minute also carries the game the gate saw and MangoHud's frame rate for the same minute when there is a log, so a session can tell a stream
  problem from a game problem.
- **Verdict per session** (the thresholds in `stream_stats.py`): WebRTC *ok* under 1 % of the seconds under the floor, no run of 3 low seconds, no
  freeze and no lost packet; *bad* from 5 %, a run of 10 s, 3 freezes or 50 lost packets; *some stutter* between. WebSocket: *ok* under 6 stalls an
  hour, *bad* from 30. **Blame** with the game's figures: the stream not ok and the game fine (under 20 % of its minutes under the floor) =
  `stream`; both = `game`; only the game = `game (stream fine)`; no game figures = `unknown`. Tonight's 6 minutes (fps median 57, min 52, 9 s
  under 55, worst run 5 s, jitter 2-6 ms, RTT up to 47 ms, 0 lost) are *some stutter*; they were taken with the stats on, so that stutter
  includes the stats' own once-a-second hitch.
- `/place/state` and `/place/diag` carry `stream`: the last 5 minutes (last quarter hour), their low seconds and median fps, `transport: websocket`
  with the stalls so far when a WebSocket page is open, and `last_session` (one line and its verdict). A minute with 10 s under the floor
  (`PLACE_STREAM_STUTTER_S`), a freeze or a lost packet, and every finished session, go into the gate's log.
- `stream_stats.py sessions [--hours 12] [--place P] [--json]`: "how did the stream go tonight", one line per session.
- `PLACE_SHADER_STATS=0` and `PLACE_STREAM_STATS=0` turn either off.

**Night prep: updates and shaders before the person plays (`gpu-host/gate/night_prep.py`, built 2026-11-30, offline-tested).** After an
update the person waited for the download and then for the pre-compile: ~4 min on GTA IV (349,847 pipelines), ~5 min on 10090. The night prep
does both while nobody uses the host.
- **Who.** A games place with `"night_prep": true` in its `.settings.json`: `place.py night-prep NAME on|off` (refused for a place without
  `--games`). Off by default; the operator switches it on per place.
- **When.** In the GPU host's "before sleep" window: `before-sleep-places-prep`, installed as `/etc/gpu-host-sleep/before.d/40-places-prep`
  (root 0755), runs before the dedupe (50), so new game files get shared the same night. It calls `POST /host/nightprep` (the gate's host
  token, `GATE_HOST_TOKEN` read from the gate's `host.env`, i.e. `HOST_ENV` of `/etc/default/gpu-host-sleep`) and waits until `GET
  /host/nightprep` says the run ended (`PLACE_PREP_WAIT_S`, 1700 s, under the window's own 1800 s per task). The gate decides the rest:
  - at most once per place per night (a night runs noon to noon, local time; kept in `night-prep.json` next to the gate's state);
  - only when no place runs, the gate has no work (no service up or starting, no lease, no bench, no person's game or VR on the host) and the
    night's time is not spent (`PLACE_PREP_NIGHT_S`, 1500 s, all places together); `PLACE_PREP_HOURS` (e.g. `1-7`, local hours) limits it to
    part of the night. Nothing wakes the host for it: a host asleep since the evening gets its prep at its next idle window.
- **The card.** The gate holds it for the task `nightprep` like a lease: `/state` says `sleep_ok: false` with `task:nightprep`, no bench may
  start meanwhile, and a measured `nightprep = W` line in `power_profiles.conf` (none yet: the replay is mostly CPU work) would set the limit.
  The task is refused while the stacks have work.
- **Steam, silently.** The container is started with no notice to anyone and no change to the place's opened/closed times. Once the desktop
  session is up (`PLACE_PREP_READY_S`, 180 s), a short script runs inside as the person: it turns on Steam's "Allow background processing of
  Vulkan shaders" (Settings > Downloads > Shader Pre-Caching), which is `"EnableShaderBackgroundProcessing" "1"` in the block
  `InstallConfigStore > Software > Valve > Steam > ShaderCacheManager` of the place's `config/config.vdf` (next to `"DisableShaderCache"`,
  the pre-caching switch itself). Steam keeps its settings in memory and writes the file at exit, so the file is changed only with Steam closed
  (a running Steam is asked to shut down first); a copy of the file is kept once as `config.vdf.bridgeai-before-prep`. A person who turned
  pre-caching off (`"DisableShaderCache" "1"`) is left as they are (updates still download). `PLACE_PREP_SET_BG=0` never touches the file.
  Then Steam is started minimized (`steam -silent`, with the desktop session's own environment) and no game is launched. Source for the key
  names: a third-party tool that edits the same switch (github.com/L4M3573R/ow-shader-precache, `LaunchOptions.cs`); to be confirmed on the
  first real run by toggling the setting in a place and reading the file.
- **Every `PLACE_PREP_POLL_S` (15 s) it looks**, in this order:
  1. the place stopped from outside (the door's Switch off): the run for it ends;
  2. **somebody arrives** (a web or Moonlight viewer, a touch of the screen, or the door / the bot opening the place, which `Places.start`
     tells the prep at once): **handed over**: the place stays on, its idle clock starts from now as if the person had opened it, and no other
     place is prepared that night;
  3. a game is open: never closed; the place goes to the normal clock;
  4. another place starts, or the gate gets work: this place is stopped (`other_place`, `gate_busy`) and the run ends;
  5. the night's time is spent (`night_cap`), or one game has kept Steam busy (downloading, queued, compiling) for `PLACE_PREP_GAME_S` (900 s,
     `game_cap:APPID`): the place is stopped and that game is reported skipped;
  6. **done**: Steam has run at least `PLACE_PREP_MIN_S` (240 s: it logs in and looks for updates) and nothing was active for
     `PLACE_PREP_SETTLE_S` (120 s): no Fossilize replay (`fossilize_replay` running), no download open in `content_log`, no game whose last state
     is pending (`Update Queued`, `Update Required` or running, without `Fully Installed`; `Update Paused` is the person's choice and does not
     count).
  Stopping is clean: `steam -shutdown` (up to 45 s), then `docker stop -t 20`, re-checking first that no game opened.
  While it runs, the gate's idle clock leaves the place alone (no warning, no close, no notice). A prep the gate lost (the gate restarted
  meanwhile; the place is still marked `night_prep`) is stopped quietly at the next tick unless somebody is in it.
- **What it leaves.** A gate log line per game: `night prep NAME: APPID (Game): updated 734 MB, shaders 200000 pipelines in 210 s`, or
  `skipped:game_cap:APPID` / `cut` / `nothing`, and one line per place with the outcome (`done`, `stopped`, `handover`, `left`, `ended`) and why.
  The place's summary goes into `places-history.jsonl` as a `"t": "prep"` row (numbers and fixed words: appids, bytes, pipelines, seconds; no
  game names). The replays it triggers are recorded by `shader_stats.py` as usual (with their cause), so the next estimate learns from them.
- **Switching it on** (the operator, on the GPU host): install the hook (`sudo install -m 0755 gpu-host/places/before-sleep-places-prep
  /etc/gpu-host-sleep/before.d/40-places-prep`), make sure `GATE_HOST_TOKEN` is set in the gate's `host.env`, restart the gate
  (`install_gate.sh`), then `place.py night-prep NAME on` for each place. `GET /host/nightprep` (host token) shows the last run.
- Not done: a scheduled wake for it (the host only preps when it is about to sleep anyway), and per-game priority (all pending games of the
  place in Steam's own order).

## When the person is away: switch off, keep working, or freeze (design, 2026-11-26)

What exists today:
- **The idle close.** It switches a place off (`docker stop`) after 30 min without human activity, or 10 min for a game nobody watches.
- **The GPU host's own sleep.** The host suspends to RAM when no place runs.
- **No per-place suspend yet.**

Rules for the design: no memory used while nobody is there, and no writes to the SSDs for it (every write costs money now; SATA and NVMe both).

| What the place does while the person is away | CPU | RAM | Disk writes | Comes back |
|---|---|---|---|---|
| **Switch off** (default, after a short time) | none | freed | none | a fresh desktop, files kept, open apps closed |
| **Keep working** (a render, a download, a long compute) | only what nobody else needs: lowest priority (cgroup `cpu.idle`) | kept | whatever the task writes | as left |
| **Freeze in RAM** (`docker pause`, the cgroup freezer) | none | kept, and the GPU memory too | none | instantly, as left |
| ~~Suspend to SSD~~ (swap or a CRIU checkpoint) | none | freed | the whole memory of the place, every time | rejected: SSD writes, and CRIU cannot checkpoint a GPU session |

- **A frozen place is best effort.**
  - When memory is needed for people who are active, a frozen place is switched off.
  - A power cut also loses it. The gate notices this at its next start: a place it had marked frozen is now off.
  - In both cases the person is told: "your frozen desktop was lost (memory was needed / power cut); your files are safe, what was open is not".
  - A later option is to compress a frozen place's memory into zram (compressed RAM, no disk). That frees 2 to 3 times the memory without writing, but needs a zram swap with a higher priority than the SSD swap.
- **The person chooses.** With the first "you are away" notice, a desktop notification with buttons (and the door, and the bot) offers: switch off (default), keep working until the next session, or freeze.
  - The choice is a word in `~/.config/bridgeai/away` with an end time; the gate reads it with its probe and applies it within the operator's limits.
  - The choice lasts 3 hours by default ("until the next session" is capped there). After that, or after a session with no human at all, the place goes back to the short default (switch off).
  - It also bends to the machine: shorter when free RAM is low, and shorter when this place is the only thing keeping the host awake. The aim is that the host sleeps as much as it can, to save power and heat.
- **The machine sleeps when every place sleeps.** When every place is off or frozen, the host suspends itself to RAM, and frozen places survive that sleep. The sleep check must count a paused container as asleep. Places come back on demand from the door.
- **Rush hour (the operator's switch).** No automatic action at all (no close, no freeze, no priority change) while it is on, for busy evenings.
- **Not only places.** The same three states (off, keep working at low priority, frozen) apply to any container without a GPU (the bots' stacks, workers). A frozen container without a GPU is the cheapest case: only its RAM.

**Disk writes, measured.** In the GPU host's first 10 hours today, 128 GB went to the SATA SSD (Docker's images and build cache live there) and 110 GB to the NVMe (a 42 GB game copy included). Most of it was image rebuilds. What is done and what is next:
- **Done:** the games images install their packages and the Quake data before the small scripts, so a rebuild for a script writes kilobytes.
- **Next:**
  - batch rebuilds, and never prune the build cache casually;
  - keep `vm.swappiness` low and prefer zram, so the SSD swap is a last resort;
  - mount `/tmp` in places as tmpfs;
  - log each disk's daily writes (from `/sys/block/*/stat`) in the gate's metrics, so the trend is visible.

**Snapshots (built, offline-tested; needs the btrfs disk).** On the btrfs disk mounted at `PLACES_ROOT`, each place is its own subvolume. A btrfs snapshot writes no data when it is taken: it shares every block with the place, and only what changes afterwards takes new space. A snapshot is not a copy, so it costs nothing in SSD writes. A game that rewrites gigabytes does keep the old blocks on disk while an older snapshot still holds them.
- `place.py create` on that disk makes the place's folder a subvolume of its own. The name `library` is reserved for the subvolume of the extra games libraries and is never a place.
- `place.py snapshot NAME [--reason WORD]` takes a read-only snapshot into `PLACES_ROOT/.snapshots/NAME/<UTC time>-<reason>` (0700). It is refused when the place is not a subvolume (so it does nothing on the old ext4 layout) or has no `.desktop.env`.
- **Two kinds of snapshot.** A snapshot of a running place (the `daily` one usually is) is crash-consistent: the place comes back as after a power cut, and a program that was writing may have to repair its files. A manual snapshot of a stopped place is clean. Which kind it is is recorded beside it (`<snapshot>.state`); `snapshots` lists it and `restore` says it.
- `place.py snapshots NAME` lists them, newest first, with the reason, the kind (running, stopped, or `unknown` when not recorded) and the age.
- `place.py restore NAME SNAPSHOT [--force]` puts the place back and says which kind of snapshot it restored. It is refused while the place runs, is paused or restarts (`--force` unpauses and stops it first, like `stop --force`). While it works it holds `PLACES_ROOT/.NAME.restore-lock`, and the gate's `/place/start` answers 409 `restoring` meanwhile; a restore that fails half-way leaves the lock and says so, and the operator deletes it after looking at the place. It takes a `before-restore` snapshot first, so a restore can be undone. It swaps the subvolume for a writable snapshot of the chosen one and deletes the old state only once that worked. Restore keeps the place's current top-level dot files (`.settings.json`, `.desktop.env`, `.gate.token`, `.gate.hash`, `.ports`, `.sunshine.env`, `.hold`) as they are now and rolls back only the person's files.
- `place.py prune [--days N]` deletes snapshots older than N days (`PLACE_SNAPSHOT_DAYS`, default 7) and never the newest one of a place that still exists. A removed place keeps none: its snapshots go once they are older than N days. A place whose restore lock is there is left alone.
- `bridgeai-places-snapshot.timer` runs once a day (random delay up to 30 min; after a sleep, once on waking, never waking the host): a `daily` snapshot of every place that is a subvolume, then `prune`. It skips `library`, links and folders without `.desktop.env`, and prints a line for a place that is not a subvolume. To install it, copy `place.py` as `/usr/local/sbin/bridgeai-place` (a copy, not a link: root must not run a file a user can change), put the two units in `/etc/systemd/system`, and run `systemctl enable --now bridgeai-places-snapshot.timer`. `PLACES_ROOT` and `PLACE_SNAPSHOT_DAYS` are read from `/etc/default/bridgeai-places`.
- These snapshots are what `PLACE_ASSISTANT.md` needs before any verb that changes a place. The extra game libraries are not part of a place's subvolume and are not snapshotted.

**Shared game files (dedupe, since 2026-11-26).** `place.py dedupe` stores byte-identical game files once on disk (duperemove, reflinks:
each place keeps its own file, a write copies it for that place only). Only game installs of 1 MB and up (every Steam library's
`steamapps/common`, Heroic installs), never saves, prefixes or caches; read-only opens; only with every place stopped, the whole run. It runs
in the GPU host's "before sleep" window: installed as `/etc/gpu-host-sleep/before.d/50-places-dedupe` (`before-sleep-places-dedupe`), so it
never wakes the host, does nothing when no game was installed or updated since its last complete run, and stops at once if a place starts.
First measure: 196 GB of game files in 5 places, about 10.6 GB shared, the read takes about 3 minutes. Each part's hash file (it lists the game files) is
kept in memory (`/run/bridgeai-places-dedupe`), never on a disk; a run killed before cleaning up leaves nothing after a reboot, and the
next run removes what is left. The run is bound by reading the disk: bigger parts, threads or priorities gained nothing measurable. Disk only: two places playing the same
game still read it each (memory sharing needs hardlinks in the `library` subvolume, WEEKLY_COOP.md). A person can tell from the extent map
that another place has identical game blocks (which games or versions others have): accepted for game files.

## Quake III demo data

The games and Quake images copy the demo's data from a small data-only image, `bridgeai-quake3-demo-data:N`, instead of downloading it at every
build: game-data-packager's mirrors come and go (on 2026-11-28 one name no longer resolved and another served a file that failed the check),
and the data never changes. The image holds `/usr/share/games/quake3-demo-data`, `/usr/lib/quake3` and the package's documentation (with
id's licence). To make it again, build the data package once with `game-data-packager quake3 --demo` in a throwaway Debian container (when
a mirror works), install it there, and copy those three paths into a `FROM scratch` image; or copy them from an image that already has
them (how `:1` was made, from the games image of 2026-11-26). The demo's distribution terms: `BROWSER_GAMES.md`.
