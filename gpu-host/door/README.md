# The door: one web front for every place

Design and decisions: `../places/DOOR.md`. This folder: `door.py` (the service, stdlib), `door_selftest.py`, `nginx-door.conf` (TLS, the door
under `/_door/`, everything else proxied to the person's open place after an `auth_request`), `bridgeai-door.service`, `install-door.sh`. Without a session the front page is a plain welcome with no links: people are given `/_door`.

**Install (root, on the always-on machine):** `sh install-door.sh`. **Update from this checkout:** `DOOR_URL=https://<door name> sh publish-door.sh <sudo user>@<door host>` (backs up each file, touches only the welcome line of the live nginx site, `nginx -t` before reloading, puts everything back if a step fails). Both run from a full checkout: they also install the language files (see Languages below). Then `/etc/bridgeai-door/door.json` (`gate`, `wake_url`, `people`: per person
`lan`, `port` of the place's HTTPS, `lang` (an installed language, such as es, ru or en), optional `games`: true (or "quake") and `moonlight`: "ADDRESS:PORT" for the how-to at `/_door/guide`; the browser guide's once-per-setup check is the short form of `../places/CLIENT_SETUP.md`),
optional `game_servers`: `[{"label": "Quake III LAN", "addr": "HOST:PORT", "kind": "quake3"}]` (people with `games` see "Playing now" on the state
page: map, players/max and in-game names, or nobody, or not answering; Quake III `getstatus` over UDP, 1.5 s timeout, at most one query per server
every 15 s, the page waits at most 2 s for it) and per person three files owned by `door`, mode 0600: `PERSON.token` (the place's `.gate.token`),
`PERSON.basic` (`Basic base64(user:password)` from the place's `.desktop.env`), `PERSON.pass` (`sudo bridgeai-door passwd PERSON`).
`bridgeai-door check` lists what is missing. Copy secrets machine to machine through a pipe, never through a terminal. `/etc/bridgeai-door/` is
root's, so `sudo -u door tee` cannot create a file there: write it as root with a closed umask, then hand it to `door`
(`... | sudo sh -c 'umask 077; cat > /etc/bridgeai-door/PERSON.token && chown door:door /etc/bridgeai-door/PERSON.token'`). `passwd` asks
twice on a real terminal: run it in the operator's own shell (a non-interactive runner ends with EOFError).

**Languages:** the pages are written in English and translated by the language packs (`aibridge/locales/`). `install-door.sh` and
`publish-door.sh` copy `aibridge/aibridge_lang.py` and, for each language that has `gpu-host.door.door.json`, that file and its `pack.json` to
`/usr/local/share/bridgeai-door/` (`locales/<tag>/`); without them the door works in English. `door.json` `"langs"` (for example
`["es", "ru", "en"]`; else `$AIBRIDGE_LANGS`) is the installation's set, in order: the first one is the default, and nothing outside the set is
offered. Without a set every installed language is offered and the default is English. In the door's pages a person's `lang` comes first, then the
browser's. The two pages nginx serves by itself (the welcome without a session, inside `nginx-door.conf`, and `maintenance/index.html`) cannot
choose per person: `python3 -I /usr/local/sbin/bridgeai-door localize FILE` prints the file with its page in the set's first language and the
others under it. Both scripts run it on the door machine (as root, to read `door.json`), so after changing `"langs"` run `publish-door.sh` again
(it also restarts the door). For these two pages set `"langs"` in `door.json`: the scripts do not see an `$AIBRIDGE_LANGS` set only for the
service. The welcome line of a live site is found by its `door-page` mark; a site installed before the mark existed is found
by the old title (`aibridge/locales/<tag>/gpu-host.door.publish-door.data.json`). Set `"langs"` before publishing over such a site to keep its
language first.

**Shaders line:** while the place is open and the gate's `/place/state` carries `shaders` (Steam compiling a game's shaders,
`gate/shader_stats.py`), the state page shows one line under the closing time, in the person's language, in English "CoD: World at War updated: compiling
shaders, ~2 min" (`SHADER` and `shader_line` in `door.py`; the game's name escaped, "The game" when the gate has none; the cause when known: the
game updated, the video driver or Steam changed; "no estimate yet" / "paused"). Everybody sees it, not only `diag`. The bot's
`gateway desktop status` adds the same line. A place being prepared at night (`gate/night_prep.py`) shows as open; pressing Switch on (or
entering it) hands it over at once. See `../places/PLACES.md`, "Shaders and the web stream, measured by the gate".

**On the GPU host:** the door's address in the input firewall's `gate_clients` set (port 8700). **On the wake service:** the GPU host in its machines,
the door's address in its allowed list.

**Login and proxy:** a wrong password is answered 401 and the right one opens a session. Without a session, anything outside `/_door/` gets the
plain welcome page and the door's own pages send you to the login. With one, and the place open, nginx adds the place's basic auth on the way (the
browser never sees it) and passes the stream's WebSocket (`/api/websockets`) through. The door has no schedule of its own: closing an idle place and preparing one at night are the gate's job (`../places/PLACES.md`).

**From outside the LAN:** the router forwards TCP 443 to the door's machine; the places' web ports need no forward of their own.

**Name and certificate:** `door-ddns.py` (root, `door-ddns.timer` every 5 min, the name in `/etc/bridgeai-door/ddns.env`) keeps an A record, DNS only,
on the home's public address (asked from Cloudflare's own trace), with an API token limited to Zone → DNS → Edit on that one zone
(`/etc/bridgeai-door/cloudflare.token`, 0600 root; it has an expiry date: renew it before). The certificate is Let's Encrypt through the DNS challenge
(`certbot --dns-cloudflare`, no port 80 needed), renewed by certbot's timer; `door-cert-deploy.sh` (deploy hook) copies it to `tls/` and reloads nginx.
**Inside the LAN** the public name must resolve to the door's LAN address (the router does no hairpin NAT): a local DNS entry on the router.

**Design:** every door page (login, state, guide, the welcome and maintenance pages) shares one look and one mark, the amber node of the guide's
flow (filled = on, amber ring = switching on, grey ring = off or resting, red ring = failed). Long pages have a fixed back-to-top button and what
people come for (the guide, Log out, the game lookup) at the top. Each page also carries `<meta name="design-guide" content="...">`, which records
the version of the author's design guide the pages were reviewed against; that guide is not part of this repository and nothing in the door needs it.
The tag is `DESIGN_MARK` in `door.py`, repeated in `nginx-door.conf` and `maintenance/index.html`; `aibridge/ops/after_batch.py` compares it with the
live login page to tell whether the published door is current. `DOOR_PREVIEW_DIR=DIR python3 door_selftest.py` leaves a copy of every page the test
renders, to look at the design.

**Gift card (one-time way in), off unless `door.json` has `"one_time": true`:** from a session, `/_door/card` shows a white card with a QR
(drawn by the door itself with the vendored `qrcodegen.py`, MIT, installed next to the previews; no outside QR service ever sees the
link). The QR holds `PUBLIC_URL/_door/t/TOKEN` (`public_url` in `door.json`, else the request's Host): opening it shows a page whose button
(a POST) uses the token once, opens a normal session and switches the desktop on, so a link preview cannot burn it. Tokens live only in
memory as hashes, 5 minutes, at most 3 alive per person; wrong tokens count against the address like failed logins. Only the card shown in a
session makes such a link: the person's bot cannot send one.

**Selkies paths:** the web client is at `/`, its API and the stream's WebSocket under `/api/` (`/api/websockets`, `/api/status`, `/api/turn`); the
door proxies everything outside `/_door/` unchanged.
