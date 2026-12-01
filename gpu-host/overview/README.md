# overview: the operator's LAN page (and the NOC, phase 1)

`overview.py` is a read-only page on the always-on machine, bound to its LAN address only (never forwarded by the router, allowed by
its firewall for the operator's addresses only). It is stdlib-only Python, because that machine's CPU has no SSE4. It runs as
`bridgeai-overview.service` (DynamicUser, MemoryMax=96M). The docstring at the top of `overview.py` lists every source it reads.
The selftest runs it against fake services: `python3 -I gpu-host/overview/overview_selftest.py`.

## NOC phase 1

Three additions. None of them ever asks a machine anything.

- **Zabbix columns.** A background loop reads Zabbix every `OVERVIEW_ZABBIX_EVERY_S` (60 s) and keeps the answer in memory, so
  page views, `/overview.json` and `/mapa/state.json` never add an API call. It reads only the hosts of the configured host groups:
  - agent availability;
  - `system.cpu.util`, `vm.memory.utilization`, `vfs.fs.size[/,pused]` and `system.uptime`;
  - the GPU items whose keys start with `OVERVIEW_ZABBIX_GPU_KEYS`;
  - open problems with their severity.

  The page shows a "Zabbix" table (CPU, memory, disk /, GPU, uptime, estimated watts, problems, age of the values) and a Zabbix line
  on each machine card. A sleeping machine's values are frozen, so they are shown as values from before it slept, never as now.
- **Power headroom.** The power budget line now says how many watts are left under the limit. The budget's machines that have no
  card are listed with their watts.
- **The map.** `/mapa/` serves a pinned nodomapo build and the real `preset.json` from a directory on this machine.
  `/mapa/state.json` is nodomapo's live layer: `{updatedAt, nodes: {id: up|down|warn}, links, sources, src, age}`. Its precedence
  is:
  1. The wake service: a sleeping machine (and every node marked `on` it) is left out, so it renders grey, with src
     `dormida (despertador)`.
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
- **Missing token.** Without a token there are no calls, and the page says `Zabbix: sin token`.
- **Zabbix down.** When Zabbix is down or slow, the last data is kept with its age. The page is never slower, because only the
  background loop waits on Zabbix.
- **Bounded reads.** One API answer is at most 1 MB and one call at most 10 s in all, so a huge or dripping answer can neither
  push the page past `MemoryMax=96M` nor hold the loop. `/mapa/` files are sent in 64 KB chunks, never read whole into memory.
- **Groups scope the read.** `host.get`, `item.get` and `problem.get` always carry the configured groups' ids. Items and problems
  of a host that `host.get` did not list are dropped. The real scope is still the Zabbix user's own permissions (see step 1 below):
  the code filter is a second layer, not the control.
- **Static files.** `/mapa/` serves regular files under `OVERVIEW_MAPA_DIR` only, with these rules:
  - no `..`, no hidden files (a `.git` of the clone is never served), no symlink that leaves the directory;
  - only `.html`, `.js`, `.css`, `.json`, `.svg` and `.png`;
  - no directory listing, GET only.

## Install (operator, on the always-on machine)

1. **Zabbix user.** In Zabbix, create a read-only user with role User and no frontend access. Its user group gets read
   permission on the operator's own host groups only, never on a client's group. Create an API token for it with an expiry.
2. **Token file.** Put the token in place by an inside path, without the value touching a file on the operator's PC:
   `... | ssh <user>@<always-on machine> "sudo sh -c 'umask 077; cat > /etc/bridgeai-overview/zabbix.token'"`. Then check it is
   `root:root 0600`.
3. **Firewall.** Add the always-on machine's address to the allow list of `/api_jsonrpc.php` on the Zabbix web server, the same
   list the other API callers are on.
4. **Map file.** Write the map file on that machine's disk, never in a repository. A good place is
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
   with the real `preset.json`. The preset's `live.statusUrl` is `state.json`, which resolves to `/mapa/state.json`. nodomapo does not
   load a preset by URL on boot yet, so the build needs a small overlay that loads `preset.json` (phase 2 adds this upstream).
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
7. **Install the page and unit.**
   - Run `sudo install -m 644 gpu-host/overview/overview.py /usr/local/lib/bridgeai-overview/overview.py`.
   - Copy `gpu-host/overview/bridgeai-overview.service` over the installed unit.
   - Uncomment `LoadCredential=zabbix.token:...` only once the token file exists: a missing credential file stops the unit.
   - Run `sudo systemctl daemon-reload && sudo systemctl restart bridgeai-overview`.
8. **Check.** `journalctl -u bridgeai-overview` shows `zabbix: ok` within a minute. The page shows the Zabbix table, and
   `/mapa/state.json` lists the mapped nodes.
