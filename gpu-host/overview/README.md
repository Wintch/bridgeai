# overview: the operator's LAN page (and its monitoring view, the NOC)

`overview.py` is a read-only page on the always-on machine, bound to its LAN address only (never forwarded by the router, allowed by
its firewall for the operator's addresses only). It is stdlib-only Python, so it needs nothing beyond Python 3, also on old hardware. It runs as
`bridgeai-overview.service` (DynamicUser, MemoryMax=96M). The docstring at the top of `overview.py` lists every source it reads.
The selftest runs it against fake services: `python3 -I gpu-host/overview/overview_selftest.py`.

## Monitoring (NOC): Zabbix, power headroom, the map

Three optional parts. None of them ever asks a machine anything.

- **Zabbix columns.** A background loop reads Zabbix every `OVERVIEW_ZABBIX_EVERY_S` (60 s) and keeps the answer in memory, so
  page views, `/overview.json` and `/mapa/state.json` never add an API call. It reads only the hosts of the configured host groups:
  - agent availability;
  - `system.cpu.util`, `vm.memory.utilization`, `vfs.fs.size[/,pused]` and `system.uptime`;
  - the GPU items whose keys start with `OVERVIEW_ZABBIX_GPU_KEYS`;
  - open problems with their severity.

  The page shows a "Zabbix" table (CPU, memory, disk /, GPU, uptime, estimated watts, problems, age of the values) and a Zabbix line
  on each machine card. A sleeping machine's values are frozen, so they are shown as values from before it slept, never as now.
- **Power headroom.** The power budget line says how many watts are left under the limit. The budget's machines that have no
  card are listed with their watts.
- **The map.** `/mapa/` serves a static map from a directory on this machine: a pinned build of nodomapo (a network map viewer that is not part of
  this repository) with the installation's own `preset.json`.
  `/mapa/state.json` is nodomapo's live layer: `{updatedAt, nodes: {id: up|down|warn}, links, sources, src, age}`. Its precedence
  is:
  1. The wake service: a sleeping machine (and every node marked `on` it) is left out, so it renders grey, with src
     `asleep (wake service)`.
  2. Zabbix availability: an unavailable agent is `down`, or `warn` when the wake service says the machine is awake.
  3. Zabbix problems: `warn` from `OVERVIEW_ZABBIX_WARN_SEV` (2, warning), `down` from `OVERVIEW_ZABBIX_DOWN_SEV` (5, disaster).

  A Zabbix read older than 10 min is not used. `state.json` reads only the wake service (at most every 10 s) and the Zabbix cache:
  never the gate, the waker or a machine.

### Guards

- **Token handling.** The token is a systemd credential. It is sent only as `Authorization: Bearer` (Zabbix 7), never in a URL, a
  log line, the page or an error text. The journal gets fixed words only (`zabbix: error (timeout)`).
- **No redirects, no proxies.** A redirect is refused, so the token never follows it. The environment's proxies are not used.
- **https only.** Plain http is refused unless `OVERVIEW_ZABBIX_ALLOW_HTTP=1`, because over http the token would cross the LAN in
  clear.
- **Missing token.** Without a token there are no calls, and the page says `Zabbix: no token`.
- **Zabbix down.** When Zabbix is down or slow, the last data is kept with its age. The page is never slower, because only the
  background loop waits on Zabbix.
- **Bounded reads.** One API answer is at most 1 MB and one call at most 10 s in all, so a huge or dripping answer can neither
  push the page past `MemoryMax=96M` nor hold the loop. `/mapa/` files are sent in 64 KB chunks, never read whole into memory.
- **Groups scope the read.** `host.get`, `item.get` and `problem.get` always carry the configured groups' ids. Items and problems
  of a host that `host.get` did not list are dropped. The real scope is still the Zabbix user's own permissions (see "Zabbix user" below):
  the code filter is a second layer, not the control.
- **Static files.** `/mapa/` serves regular files under `OVERVIEW_MAPA_DIR` only, with these rules:
  - no `..`, no hidden files (a `.git` of the clone is never served), no symlink that leaves the directory;
  - only `.html`, `.js`, `.css`, `.json`, `.svg` and `.png`;
  - no directory listing, GET only.

## Install (operator, on the always-on machine)

### First install: the page

From a checkout of this repository on that machine:

1. Make the folders: `sudo install -d -m 0755 /usr/local/lib/bridgeai-overview` and `sudo install -d -m 0755 /etc/bridgeai-overview` (the token files in it are `0600`).
2. Write `/etc/bridgeai-overview/overview.env` (the unit does not start without it). `OVERVIEW_LISTEN=<LAN address>:8097` is the page's
   address (without it, `127.0.0.1:8097`). The other sources are listed at the top of `overview.py`: `OVERVIEW_WAKE_URL`, `OVERVIEW_GATE_URL`
   and `OVERVIEW_GATE_MACHINE`, `OVERVIEW_STACKS_URL` and `OVERVIEW_STACKS_MACHINE`, `OVERVIEW_GAME_SERVERS`.
3. Copy the page, the language packs and the unit: the first three points of step 7 below (on a first install the unit goes to
   `/etc/systemd/system/bridgeai-overview.service`).
4. Gate token, edited in that installed unit: with a GPU host, put the gate's view token in `/etc/bridgeai-overview/gate-view.token`
   (`root:root 0600`, see "View token" in `../gate/README.md`), uncomment its `LoadCredential` line and comment out the `gate.token` one.
   Without a gate, just comment out the `gate.token` line: a credential whose file is missing stops the unit.
5. `sudo systemctl daemon-reload && sudo systemctl enable --now bridgeai-overview`, then limit the port to the operator's addresses in that
   machine's firewall.

### Zabbix and the map (optional)

1. **Zabbix user.** In Zabbix, create a read-only user with role User and no frontend access. Its user group gets read
   permission on the operator's own host groups only, never on a client's group. Create an API token for it with an expiry.
2. **Token file.** Put the token in place by an inside path, without the value touching a file on the operator's PC:
   `... | ssh <user>@<always-on machine> "sudo sh -c 'umask 077; cat > /etc/bridgeai-overview/zabbix.token'"`. Then check it is
   `root:root 0600`.
3. **Firewall.** If the Zabbix web server limits who may call `/api_jsonrpc.php`, add the always-on machine's address to that allow list.
4. **Map file** (only for the map). Write the map file on that machine's disk, never in a repository. A good place is
   `/etc/bridgeai-overview/mapa-map.json`, root 0644. It names no secret, but it is the real topology. Example with placeholder
   names:

   ```json
   {"nodes": {
     "<nodomapo node id of the GPU host>": {"machine": "<its name in the wake service>", "zabbix": "<its Zabbix host name>"},
     "<node id of a VM on it>":            {"on": "<the host's name in the wake service>", "zabbix": "<the VM's Zabbix host>"},
     "<node id of a box>":                 {"zabbix": "<its Zabbix host>", "power": "<its name in the power budget>"}
   }}
   ```

   - `machine`: the node is that machine of the wake service.
   - `on`: the node runs on that machine (asleep with it).
   - `zabbix`: the Zabbix technical host name.
   - `power`: its name in the power budget. Without it, the machine's name is used, then the host's.
5. **Map files.** Copy the pinned nodomapo build to `/srv/bridgeai-overview/mapa/` (root-owned, readable, no `.git` needed),
   with the real `preset.json`. The preset's `live.statusUrl` is `state.json`, which resolves to `/mapa/state.json`. nodomapo does not load
   a preset by URL on boot, so the build also needs a small addition that loads `preset.json`. Neither the build nor that addition is in
   this repository; without them leave `OVERVIEW_MAPA_DIR` unset (no `/mapa/`), or point it at your own static page that reads `state.json`.
6. **Settings.** Add to `/etc/bridgeai-overview/overview.env`:

   ```
   OVERVIEW_ZABBIX_URL=https://<zabbix name>/api_jsonrpc.php
   OVERVIEW_ZABBIX_GROUPS=<group A>,<group B>,<parent>/*
   OVERVIEW_MAPA_DIR=/srv/bridgeai-overview/mapa
   OVERVIEW_MAPA_MAP=/etc/bridgeai-overview/mapa-map.json
   ```

   Group names are exact and case-sensitive. `<parent>/*` adds every group whose name starts with `<parent>/` (Zabbix's nested
   groups), not `<parent>` itself. No other wildcard exists: `dc*` or `dc?` are literal names, so a client group with a similar
   name is never picked up by accident.

   Optional settings, with their defaults:
   - `OVERVIEW_ZABBIX_EVERY_S=60`
   - `OVERVIEW_ZABBIX_GPU_KEYS=nvml.device.utilization,nvml.device.temperature,nvml.device.power.usage`
   - `OVERVIEW_ZABBIX_WARN_SEV=2`
   - `OVERVIEW_ZABBIX_DOWN_SEV=5`
### The page and unit (first install and every update)

7. **Install or update the page and unit.**
   - Run `sudo install -m 644 gpu-host/overview/overview.py /usr/local/lib/bridgeai-overview/overview.py`.
   - Install the language module and its packs beside it: `sudo install -m 644 aibridge/aibridge_lang.py /usr/local/lib/bridgeai-overview/`
     then, so that a copy that fails keeps the installed packs, `L=/usr/local/lib/bridgeai-overview; sudo rm -rf $L/locales.new &&
     sudo cp -r aibridge/locales $L/locales.new && sudo rm -rf $L/locales && sudo mv $L/locales.new $L/locales`. The page
     is in English unless `overview.env` sets the language, for example `AIBRIDGE_LANGS=es`. Without the module and packs it works, in English.
   - Copy `gpu-host/overview/bridgeai-overview.service` to `/etc/systemd/system/bridgeai-overview.service`. This replaces the installed unit:
     keep your changes to its `LoadCredential` lines (the ones you uncommented or commented out).
   - Uncomment `LoadCredential=zabbix.token:...` only once the token file exists: a missing credential file stops the unit.
   - Run `sudo systemctl daemon-reload && sudo systemctl restart bridgeai-overview`.
8. **Check** (with Zabbix). `journalctl -u bridgeai-overview` shows `zabbix: ok` within a minute. The page shows the Zabbix table, and
   `/mapa/state.json` lists the mapped nodes.

## The GPU host's containers and models, Permanent, Tasks

Three more sections. None of them makes a machine do work for a page view, and none ever asks a sleeping machine.

- **Containers and models** (after Desktops). From the gate's `GET /host/inventory` (`gpu-host/gate/README.md`, "Inventory"), read
  with the view token in the same round as `/host/overview`, only while the wake service says the GPU host is awake. The gate builds the
  answer in its own loop (docker once a minute, the model folders every 10 min), so a request costs it a lock and a copy.
  - Services: a state chip (stopped, starting, ready, working, shutting down, evicted; "no container" when the gate knows the
    service but this host has no container), since when, the image with its build colour, the last stop and why.
  - Places (the `NAMEdoc` containers): person, type (games, editing, Quake server, desktop), closed / open / in use (someone
    watching or a game open, from `/host/overview`) / frozen (paused), since when, image and build.
  - Other containers: name, state, image.
  - Models: a shelf, one row per file, its bar as long as its size against the largest; filled = in VRAM now, outline = on disk only,
    half = its service is up and loads whatever each job asks for (ComfyUI). llm's own file is marked. Names and sizes only.
  - Asleep: the last inventory read is shown with its age ("Read ... ago: the machine is asleep ..."), never a new request.
- **Permanent** (after Machines): one card per always-on machine, the wake service's machine (label `waker`, where this page runs) and the data machine (label `data`: the people's spaces and the workers), with each watched systemd unit
  (state chip, since when, restarts, the last error with its time and exit code, a timer's last and next run with its service's
  result inside the same line) and the NFS counts. The wake service machine's card also lists what this page sees by itself: the wake service's
  `/estado`, the power budget's `/power`, and this page (up since, the Zabbix reader's state). A push older than 3 min turns the card red.
- **Tasks** (after the bots): from the data machine's push. Per worker type and bot: last run, result, how long it took, next run (its fixed
  timer), what waits to be delivered; the agenda tick's own line. Per bot: agenda entries (paused), reminders still to send, retries,
  notices held for the person's next wake (`.worker-notices/`, delivered when the person writes to the bot), the next due time and
  whether the runner can deliver. Per bot: the job ledger's running, queued, cut and failed (24 h). The ledger lives in the person's
  space on the data machine, so it is read there without waking the bots' machine. Counts only: never a label, a text or a command.

### How the always-on machines' state reaches the page (least privilege)

Each always-on machine runs `aibridge/workers/status_push.py push` once a minute (a user timer, `aibridge-status.timer`) and POSTs a small
JSON to `OVERVIEW_DROP_LISTEN` (a second listener of this page, its own port): `POST /drop/waker` or `/drop/data`, nothing else
(GET is 405; no page, no JSON is ever served there).

- **Why a push, not a pull.** The data machine keeps the people's data. A pull would put a new listener and a new inbound firewall hole on it, and
  any bug in that listener would be a way into the data machine. With the push, it gets one outbound rule to one port of the wake service's machine and
  no new listener, key or shell anywhere. An ssh drop folder would instead open that machine's sshd to the data machine and add a key with a
  forced command; the HTTP drop opens one port that takes one JSON per label.
- **One token per label.** `drop-data.token` can only write the data slot; `drop-waker.token` only the waker one. A stolen token
  can put a wrong status on the operator's page, nothing more.
- **Checked again on arrival.** At most 64 KB per push, a Content-Length required, 4 pushes handled at a time, 10 s per connection. Every
  field must match its pattern (unit names, fixed words, stack names) or be a number, or it is dropped. The result is kept in memory only.
  After a restart of this page, the next push (within a minute) fills it again.
- **What the sender reads.** On the data machine it runs as the workers' user (`aibridge`). It reads `systemctl show` (system units and its own
  user units), `/var/lib/nfs/etab` (counted, never sent), the worker's state folder, and, in each person's workdir, the
  `.worker-notices/` listing and `.trabajos/ledger.json`. A file that user cannot read is reported as unreadable, never worked
  around. It sends no path, label, text, chat id, token or log line.

### Install

**1. GPU host:** the gate must run this checkout's code (after updating it, `systemctl --user restart bridgeai-gate`).
`GATE_INVENTORY_S` / `GATE_MODELS_SCAN_S` only if the defaults (60 s / 600 s) need changing. Check:
`curl -s -H "Authorization: Bearer $(cat <view token file>)" http://<gpu host>:8700/host/inventory | head -c 300` from the wake service's machine. No new token:
the page's view token reads it.

**2. The wake service's machine (the overview's), as root:**
1. Two new tokens, made on the machine itself, never shown:
   `for l in waker data; do (umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > /etc/bridgeai-overview/drop-$l.token); done`.
2. `overview.env`: `OVERVIEW_DROP_LISTEN=<its LAN address>:8098`. Optionally, `OVERVIEW_DROP_NAME_WAKER` and
   `OVERVIEW_DROP_NAME_DATA` for the cards' titles.
3. Uncomment the two `LoadCredential=drop-*.token` lines in the unit, install `overview.py` and the unit (step 7 above), then restart.
4. Firewall (its input rules): `ip saddr { <data machine>, <this machine> } tcp dport 8098 accept`. Only the two pushes may reach the
   drop port. The page's port stays the operator's only.
5. This machine's own push, as `aibridge` (it has linger):
   - `install -D -m 644 aibridge/workers/status_push.py ~/.local/lib/aibridge-workers/status_push.py`;
   - copy `aibridge/workers/status.waker.json.example` to `~/.config/aibridge-status/status.json` (0600) and fill in `push_url`;
   - give it the token by the inside path: `sudo cat /etc/bridgeai-overview/drop-waker.token | (umask 077; mkdir -p ~/.config/aibridge-status; cat > ~/.config/aibridge-status/drop.token)`;
   - `python3 -I ~/.local/lib/aibridge-workers/status_push.py snapshot | head -40` (read-only look), then
     `install -m 644 aibridge/workers/status_units/aibridge-status.* ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now aibridge-status.timer`.

**3. The data machine (as the workers' user, `aibridge`):** copy `status.json.example` to `~/.config/aibridge-status/status.json` (0600), with
`push_url` = `http://<wake service machine>:8098/drop/data`. Then the token file `~/.config/aibridge-status/drop.token` (0600): the
value of the wake service machine's `drop-data.token`, copied machine to machine through a pipe from the operator's terminal
(`ssh <waker> sudo cat /etc/bridgeai-overview/drop-data.token | ssh <data machine> 'umask 077; cat > ~aibridge/.config/aibridge-status/drop.token'`),
never shown. Then run `aibridge/workers/install.sh` from the checkout: step 8 installs `status_push.py` and the timer when the
config exists. Firewall: if its output is filtered, allow tcp to `<wake service machine>:8098`.

**4. Check:** the Permanent cards say "data from N s ago"; Tasks lists the workers; `journalctl --user -u aibridge-status` on each
machine is quiet (a failed push prints one fixed word: `token`, `unreachable`, `too_big`, ...).
