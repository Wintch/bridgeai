# Unattended install

Purpose: install bridgeai on a clean Debian 13 machine from a file of values, without questions.
For: a person or an agent setting up a new machine. State: both roles tried on clean virtual machines: ROLE=server with
a real bot token and model key (both accepted) and with synthetic ones, ROLE=gpu without a graphics card (`ALLOW_NO_GPU=yes`).
Also tried on virtual machines: a new stack that is unprivileged from the start (`AGENT_NONROOT=yes`, first boot included), an
install made with the previous code and updated with this one (the stack stays as root), its conversion to unprivileged and
the way back to root, and a second run with the same answers (nothing changed). The registration of a GPU host by ROLE=server
(`GPU_ADDR`) was tried between two such machines over a private link: both voice paths answered with the speech service stopped
beforehand, also after a reboot. That GPU machine had no card, so its speech container was recreated by hand without `--gpus`
and ran on the CPU. That trial sent a tone, which voice activity detection discards: it showed that the paths are connected,
not that a model transcribes. The proof with a spoken sentence (S23) is covered by the offline selftests only, not yet tried
with a speech model. Not tried with a card. The text language of `STACK_LANG`, and its speech language for Telegram voice
notes, are covered by the offline selftests only. The report of a wrong `TELEGRAM_USER_ID` was tried with a real bot: with
nobody writing it only asks the person to write to it; after a message from the real account it names the ignored id, and a
run with that id in the answers file says that Telegram knows the chat. The credential proxy at S19 is covered by the offline selftests only.

```
# on the target machine, from the root of a copy of the repository
cp aibridge/install/answers.server.example ~/aibridge-answers && chmod 600 ~/aibridge-answers     # then edit it
sudo bash aibridge/install/install.sh --answers ~/aibridge-answers --dry-run    # shows what would run, changes nothing
sudo bash aibridge/install/install.sh --answers ~/aibridge-answers
```

For a GPU machine start from `answers.gpu.example` and read "ROLE=gpu" below.

To get a copy of the repository onto a machine that has no git: from your checkout,
`git ls-files -co --exclude-standard -z aibridge stt gpu-host llm | tar czf - --null -T - | ssh HOST 'mkdir -p src && cd src && tar xzf -'`.

The answers file is `KEY=VALUE` lines, parsed and never run. No spaces around `=`, no `export`, no comment after a value;
quotes around a whole value are removed. It must have mode 0600 and be outside the code folders (`aibridge/`, `stt/`,
`gpu-host/`, `llm/`, `tts/`), because it holds secrets. An unknown or missing key is an error that names the key. Secrets are
never printed, never put on a command line and never written to the log (`/var/log/aibridge-install.log`, mode 600).

## Running it again

Every step checks its effect first and is skipped when the effect is there, so a second run with the same file changes
nothing and exits 0. After a failure, fix the cause and run the same command; if apt was cut in the middle, the next run
finishes it (`dpkg --configure -a`). A run that is stopped (Ctrl-C, `kill`) stops the commands it started. After `kill -9`
they keep working and the next run says which processes to wait for.

The first run builds images and takes long. Over SSH start it detached and watch it:

```
sudo setsid -f bash -c 'bash aibridge/install/install.sh --answers "$1" > install.out 2>&1; echo "exit $?" >> install.out' \
  - "$HOME/aibridge-answers" </dev/null >/dev/null 2>&1
tail -f install.out                                   # ends with "==== summary ====" and "exit N"
sudo tail -f /var/log/aibridge-install.log            # the output of the step that is running, line by line
```

Exit code: 0 done; 1 a step failed (S23, the proof of the GPU host, leaves the rest installed); 2 wrong options; 3 (`ROLE=gpu`) reboot and run the same command again; 4 (`ROLE=server`)
installed, but Telegram rejects the bot token. With `VERIFY_LIVE=no` a wrong token is noticed only if the assistant has
already logged the rejection: exit 0 does not prove that the bot or the model key work. Use `VERIFY_LIVE=yes` with real ones.

The installer refuses to replace code that differs from this copy (it may be older) on a machine whose install finished, that
has a stack, or whose code it did not put there. Updates go through `aibridge/ops/pipeline.sh`; `UPDATE_CODE=yes` overrides:
it copies the code, rebuilds the images that changed, restarts the waker and recreates the containers (it stops if the
assistant is answering someone). A language file that an earlier run of the installer copied, that this copy no longer has
and that nobody changed is removed; files and languages added on the machine stay.

### Root and unprivileged stacks on an existing install

A stack that already runs as root is left as it is, also with `UPDATE_CODE=yes`: no group, no restart for it, no proxy. The
summary says that it runs as root.

`AGENT_NONROOT=yes` converts it. The run makes the group `aibridge-shared`, restarts the service account's user manager (and
with it the waker), refuses while the assistant is answering someone, stops the stack (up to 60 s), records who owns every
file, gives the folders to the assistant and starts it again. With `GPU_ADDR` in the answers it also turns the credential
proxy on, when the proxy can carry the stack's entries (see "A GPU host"). What the assistant loses is listed under "What the
assistant can and cannot read". A run cut in the middle is finished by the next one.

A stack whose bot runs on its own Local Bot API server (`ops/stack_tgapi.py`) is not converted: the unprivileged assistant
cannot read the files that server stores, so photos, documents and voice notes would stop working. The run ends before it
changes anything; `AGENT_NONROOT=no` (or leaving the line out) keeps the stack as root.

The way back, as the service account in `~/aibridge`, while nobody uses the stack:

1. Only with the credential proxy: set `"credproxy": false` under the stack in `ops/gateways.json` (do not delete the key:
   with `AGENT_NONROOT=yes` a deleted one is added again), then `python3 ops/gateways_sync.py`.
2. `ops/stack_nonroot.sh off NAME`: the recorded owners come back and the stack is recreated as root.
3. Only with the credential proxy: `docker rm -f stack-NAME-credproxy-1` (it still holds the token).
4. Take `AGENT_NONROOT=yes` out of the answers file, or the next run converts the stack again.

`AGENT_NONROOT=no` makes a *new* stack run as root; it never turns an unprivileged one back. An install that an earlier
build left half made (its stack has settings already) stays root.

## ROLE=server: the machine that runs the assistant

Needs: Debian 13 amd64, a CPU with SSE4.2 (on a virtual machine: CPU type `host`), 4 GB of RAM, 25 GB free on `/`,
outbound internet. No GPU. Use a machine of its own (see "Firewall").

| step | what it does |
|---|---|
| S01 | checks the machine |
| S02 | base packages |
| S03 | time zone, if `TIMEZONE` is set |
| S04 | Docker Engine, Compose and Buildx from Docker's own repository (signing key fingerprint checked) |
| S05 | service account: created, in the `docker` group, linger on. An existing one must be an ordinary account. For a stack that runs unprivileged, also the group `aibridge-shared`, made for this with that account as its only member (a group of that name with anyone else in it is refused) |
| S06 | the code into `~/aibridge` and `~/stt` of that account (no settings, keys or per-person data) |
| S07 | `~/aibridge/.env` with the address to publish on |
| S08 | the network `aibridge_default` (in 172.18-172.21) |
| S09 | container firewall (`docker-user-fw.sh`), with automatic rollback |
| S10-S13 | the public images and the three images built here |
| S14 | the waker (starts and stops the stack on demand, at boot) |
| S15 | the first assistant (`ops/provision_stack.sh`), in the language of `STACK_LANG` (see "Language"). A new one runs as an unprivileged user, not as root (`AGENT_NONROOT`; see "What the assistant can and cannot read") |
| S16 | the firewall opening from that stack to its waker |
| S17 | the Telegram bot, if given (`ops/stack_telegram.py`); the summary of every run says what is known about `TELEGRAM_USER_ID` (see "The bot does not answer") |
| S18 | the model key, if given (`ops/stack_keys.py`) |
| S19 | the GPU host, if `GPU_ADDR` is set: registered in `ops/gateways.json` for this stack, then `ops/gateways_sync.py`; on a stack the installer runs unprivileged, behind the credential proxy (see "A GPU host") |
| S22 | proof: wakes the stack through its web page, checks its containers (four, five with the credential proxy), the user the assistant runs as, the API, the web login, names and HTTPS from inside the assistant, that this host's SSH (if it has one) is closed to it, and the path to the waker |
| S23 | if `GPU_ADDR` is set, after everything else: from inside the assistant the GPU gate answers with its token, and a short English sentence ("one. two. three. four. five.", spoken there by the flite voice of `ffmpeg`: no recorded speech, no TTS host) is transcribed through the web page's voice proxy and through `gateway transcribe ... en`. A tone is not enough: voice activity detection discards it and the model never runs. The web voice may be fixed to another language, so there the GPU host only has to hear something; through `gateway transcribe` at least two of the five numbers must be heard. If another host of the stack answers, the GPU host is not reported as proven: it is listed as pending |

A dry run on a clean machine can check only the first steps; the others are listed as "would run".

### Home or rented server (`PROFILE`)

- `home` (chosen when the machine's main address is private): the web page and the dashboard are published on that
  address. The firewall lets in the LAN (`LAN_CIDR`) and drops everything else, also if a router forwards the port.
  Give the machine a fixed address: the stack is bound to it.
- `vps` (chosen otherwise): they are published on 127.0.0.1 only. Use an SSH tunnel; the installer prints the command.
  A provider that gives the machine a private address behind 1:1 NAT is detected as `home`: set `PROFILE=vps` there.

Nothing is published on a public address. The installer adds no firewall in front of the host's own services (SSH and
others).

### Docker's address ranges

A Docker network is a route. If it covers an address the machine already talks to (an office network or a VPN inside
172.17.0.0/16 is enough), the replies of an SSH session go into the bridge and the machine is unreachable as soon as
Docker starts. So before installing Docker the installer collects the addresses people log in from over SSH (open
sessions and the last 30 days of sshd's journal), the routes, gateways and name servers, and writes `bip` and
`default-address-pools` in `/etc/docker/daemon.json` from the /16 ranges of 172.17-172.21 that cover none of them. The
daemon is started with a timer that undoes it, cancelled once the way back to those addresses is checked. An existing
`daemon.json` is kept. A Docker that was already running is never stopped by the installer: a network of it over such an
address is reported in the summary, and if Docker has to be upgraded while containers run, the install stops. An address
that connects for the first time later is not known to the installer.

### Firewall

The rules touched are the container ones: `DOCKER-USER`, `INPUT` rules whose source is the stacks' range 172.28.0.0/16,
and a drop of the wakers' port (3099 on 172.28.x) for everything outside that range. Connections to the host's own services
(SSH among them) are not affected.

**Everything else that is forwarded through this machine is blocked from outside.** `DOCKER-USER` ends in `DROP`: only
`LAN_CIDR`, `EDGE_IP` and Docker's own ranges get in. The published ports of *other* containers (a website, a reverse proxy
in a container) stop answering from the internet, and so does traffic of virtual machines or routing through this host. The
installer refuses a machine that has such containers or virtual-machine bridges, unless `FIREWALL_CUTS_OTHERS=yes`; what is
added later is blocked too and listed by the next run. A reverse proxy for a public name must be a service of the host.

The rules are loaded twice: `docker-user-fw-early.service` before Docker starts (so no container is ever published without
them; if they cannot be loaded, Docker does not start), and `docker-user-fw.service` after it, which adds the openings that
need Docker's networks. Before a change a systemd timer is armed that puts the previous files and rules back after 120 s
(`FW_ROLLBACK_S`); it is cancelled after the rules are checked. That check runs on the machine itself and cannot prove what
another computer can reach. The install refuses a machine or an SSH session inside 172.28.0.0/16.

A stack may ask the machine's own name servers, port 53 only (`GUEST_DNS=(host)` in `/etc/default/aibridge-fw`). A home
router's or a provider's resolver is a private address, which the stacks are otherwise shut off from: without this they
resolve no name. A settings file the installer did not write (first line without its mark) is left as it is.

### A GPU host (`GPU_ADDR`, `GPU_GATE_TOKEN`)

Install the GPU machine first (ROLE=gpu below, with `BIND_ADDR` set to its LAN address), then give the server two keys, both
or neither: `GPU_ADDR` (that address) and `GPU_GATE_TOKEN` (on the GPU machine:
`sudo grep '^GATE_TOKEN=' ~bridgeai/bridgeai/gpu-host/host.env`, with its `GPU_USER` in place of `bridgeai`). The token goes
into the answers file (mode 0600) and is never printed, logged or put on a command line.

- `ops/gateways.json` (mode 0600, owned by the service account) gets the host `gpu` (address, speech to text on 8620, the gate
  on 8700 and its token), and the stack gets it in `"gpu"` (voice notes) and in `"voice"` (the web page's voice). It is a merge:
  other hosts, stacks and keys stay, and the previous file is kept as `gateways.json.bak-<time>`. A host `gpu` that the
  installer did not write only gets the keys it lacks; if one of its values differs, the step stops and names the key.
- The stack is shut off from the LAN: `/etc/default/aibridge-fw` gets `GUEST_PINHOLES` from the stack's subnet to `GPU_ADDR`,
  ports 8700 and 8620, applied with the same timed rollback as the rest of the firewall (S16). A settings file the installer
  did not write is not changed: the run lists the lines to add.
- On a stack that the installer runs unprivileged, the first registration also sets `"credproxy": true` for it: the
  assistant's copy of `gateways.json` then holds no gate token. A small nginx (`stack-<name>-credproxy-1`, on the stack's own
  network, nothing published) holds it and adds it to the assistant's requests (`ops/credproxy.py`). This hides that one token
  and nothing else, and the assistant can still do with the GPU host whatever the token allows; a copy of what it holds is
  useless outside the stack. `"credproxy": false` under the stack keeps it off, also with `AGENT_NONROOT=yes`. When the
  proxy cannot carry what the stack already has (an entry with a `key` or `pass`, such as `maquinas`, or a file in
  `stacks/<name>/gateways/` that holds a token), the flag is not set: the host is registered without the proxy and the
  summary names what stands in the way. Remove or move it and run again with `AGENT_NONROOT=yes`. With the proxy
  on, a later entry of that stack with a `key` or `pass` (such as `maquinas`) makes `ops/gateways_sync.py` refuse the stack
  until the flag is `false`. A stack that runs as root never gets the proxy; one made unprivileged by hand gets it only with
  `AGENT_NONROOT=yes`.
- S23 proves it. When it fails, the run ends with exit 1 and says what to check; the assistant itself is installed and works.
  Run the same command again after fixing the cause.

Leaving the two keys out on a later run keeps the registration and the openings. To remove them: in `ops/gateways.json`
take `gpu` out of the stack's `"gpu"` and `"voice"` lists and out of `"hosts"`, run `python3 ops/gateways_sync.py`, delete
`stacks/<name>/voice/gateways.json`, delete the host's lines from `/var/lib/aibridge-install/gpu-pinholes` and
`/etc/default/aibridge-fw`, and `sudo systemctl restart docker-user-fw`. ROLE=gpu installs speech to text only: there is no
text to speech on that host.

### What the assistant can and cannot read

The assistant runs commands, reads web pages and files that other people wrote, and can be talked into things by them.

**The bot token, the model keys and the dashboard password remain readable by the assistant**, and so do `HERMES_API_KEY` and
any key saved on the keys page. They are in its own environment and files. Running unprivileged and the credential proxy do
not change that. The only secret kept from it is the GPU gate token, and only behind the credential proxy (see "A GPU host").
Use keys that have a spending limit, and revoke a key that may have leaked.

What running as an unprivileged user (uid 10001, `AGENT_NONROOT`) does give: a process that breaks out of the container is
not root on the machine, and the assistant cannot change Hermes's core code or the system packages. Its plugins, scripts,
skills and launcher stay writable to it until the container is recreated. What is lost with it: `apt` and `pip install` into
the system (a virtual environment under `/workdir` works), raw network sockets (`tcpdump`, `nmap -sS`) and `chown`. A person
who needs those gets a root stack with `AGENT_NONROOT=no`.

Later manual steps that do not yet fit an unprivileged stack: `ops/stack_tgapi.py` (large Telegram files: the assistant may
not be able to read what the Bot API server stores), `ops/install_jobfinder.sh` run on an existing stack (the assistant cannot
change the files it adds) and `ops/hub_attach.sh` (the assistant cannot write requests into the hub inbox).

### What the answers change

See `answers.server.example`. `VERIFY_LIVE=no` (default) checks only the shape of the token and the key; `yes` asks
Telegram and the provider. Without a model key the assistant runs but cannot answer. The answers file is the wanted
state: a run stores the key again if it changed, puts back the provider (and `LLM_MODEL`, if set) if the person chose
another one since, and applies `STACK_LANG` and `PUBLIC_HOST` if they are set. Leave the `LLM_`, `STACK_LANG` or
`PUBLIC_HOST` lines out to keep what the stack has. Leaving the `TELEGRAM_` lines out does not disconnect the bot.

### The bot does not answer

Usually `TELEGRAM_USER_ID` is wrong, or the person has not pressed Start. Only that id is allowed: whoever else writes gets
no reply and no access. To find the right id, open the bot, press Start, write to it, wait a minute and run the same command
again. The summary then shows which Telegram id(s) wrote and were ignored (numbers only, from the assistant's log and, for
messages sent while it slept, from the waker's record). If one of them is yours, compare it with the number @userinfobot
gives you, set `TELEGRAM_USER_ID` to it in the answers file, run again and write again: the earlier messages are lost. If
none is yours, change nothing. The installer never takes an id from that list by itself: a stranger who wrote to the bot is
in it too.

With `VERIFY_LIVE=yes` the summary also asks Telegram (`getChat`) whether the account `TELEGRAM_USER_ID` has ever opened
the bot; a bot on a Local Bot API server is not asked about. A wrong id that belongs to another account which has opened
the bot passes that check. The report needs the `TELEGRAM_` lines in the answers file (a bot connected on the keys page has
none; the waker still logs ignored ids), and it does not change the exit code.

### Language (`STACK_LANG`)

- `es`, `ru` or `en`: speech to text (the web page's microphone and Telegram voice notes) and the voice of the replies
  are fixed to it, and it is the stack's text language
  (bot texts, Hermes's own texts, the Telegram menu, the waker's notices, the welcome banner). The installer writes `lang`
  for the stack into `ops/gateways.json` (a merge; a `langs` set that lacks the language gets it in front, for this stack)
  and into the stack's entry of `ops/wake/stacks.json`, before the assistant starts; a running one is restarted when the
  language changes. A person's own choice (`/settings language`) still wins for the texts and replies; it does not change
  what is listened for. On Telegram the person's `/settings listen` (`auto` or a code) wins over `STACK_LANG`.
- An install made by an earlier build gets the Telegram part when it is run again with the new code (`UPDATE_CODE=yes`).
  Leaving `STACK_LANG` out keeps what the stack has; `ops/stack_voice.sh NAME --lang X` sets it by hand.
- `auto` (a new stack without the key): speech to text detects the language and the voice follows the text. It sets no text
  language: a new stack's texts are English until the person picks one with `/settings language`, and an existing stack keeps
  the text language it has.

### After the install

- Passwords of the web page and the dashboard: `sudo cat ~aibridge/aibridge/stacks/<name>/credentials.txt` (the account is
  `SERVICE_USER`).
- Not set up here: a public name with HTTPS (reverse proxy, DNS), a GPU machine (ROLE=gpu; speech to text is registered
  with `GPU_ADDR`, see "A GPU host"), text to speech and the other GPU tools, operator alerts, backups and the periodic
  timers, an SSH key for the service account (needed to deploy from the repository).

## ROLE=gpu: the GPU machine (speech to text behind the GPU gate)

Needs: Debian 13 amd64, an NVIDIA card (driver 550 or newer; Debian's packaged one is installed), Secure Boot off, about
25 GB free for Docker, outbound internet.

```
cp aibridge/install/answers.gpu.example ~/aibridge-answers && chmod 600 ~/aibridge-answers    # set GPU_USER and BIND_ADDR
sudo bash aibridge/install/install.sh --answers ~/aibridge-answers --dry-run
sudo bash aibridge/install/install.sh --answers ~/aibridge-answers
```

Exit code 3 means a reboot is needed (a new kernel or the driver module): reboot and run the same command again; the card
steps run then.

| step | what it does |
|---|---|
| G01 | checks the machine and the answers (card, Secure Boot, free disk, wake-on-LAN if `SLEEP_MODE=active`) |
| G02-G04 | base packages, kernel and headers, NVIDIA driver and its module |
| G05 | the card answers to the driver |
| G06, G07 | Docker (Debian's; a new one gets address ranges that cover nothing the machine talks to) and the NVIDIA Container Toolkit |
| G08 | service account `GPU_USER` (groups `docker` and `systemd-journal`, linger). An existing one must be an ordinary account |
| G09 | the code into `~/bridgeai` of that account |
| G10, G11 | the sudo rule for the power limit; `gpu-host/host.env` with the address and the tokens (made here if not given) |
| G12-G17 | the `stt:gpu` image, the gate, a test transcription of a synthetic sentence, and one through the gate |
| G18 | wake-on-LAN, if the network card offers it (`WAKE_ON_LAN=no` to leave it) |
| G19 | the sleep check |

**Ports.** The gate listens on 8700 and asks for its token. Speech to text listens on 8620 **without any token**; the gate
starts it on demand and stops it after 10 idle minutes. Both listen on 127.0.0.1 unless `BIND_ADDR` names an address
(checked to be one of this machine's). With a network address, everything that reaches it can use speech to text: the
installer sets no firewall. To filter, 8620 is a container port (rules belong in the `DOCKER-USER` chain; ufw and `INPUT`
rules do not see it) and 8700 is a process of the host (`INPUT`).

**Sleep** (`SLEEP_MODE`): `trial` (default) only writes what it would do; `active` suspends after 10 quiet minutes and is
refused without wake-on-LAN; `off` turns it off. Without the key the machine keeps its mode. After a day of `trial` read
`/var/lib/gpu-host-sleep/observation.jsonl` (`gpu_host_sleep.sh --why 24`).

**Changing `DOCKER_DATA_ROOT`** on a machine whose Docker already holds images or volumes is refused: they would not move.

This role installs speech to text only: no text to speech and no other GPU service. The language packs
(`aibridge/aibridge_lang.py`, `aibridge/locales/`) go along for the gate when the copy has them.

### Register it on the Docker host

With the installer: set `GPU_ADDR` and `GPU_GATE_TOKEN` in the answers file of ROLE=server and run it (see "A GPU host" above).

By hand, on the Docker host, in `~/aibridge`, with `BIND_ADDR` set to the GPU machine's LAN address:

1. In `ops/gateways.json` add the host: `"hosts": {"<name>": {"addr": "<its address>"}}`. If there is no file, create it with only
   `"hosts"` and `"stacks"` (`{"hosts": {"<name>": {"addr": "<its address>"}}, "stacks": {}}`, then `chmod 600 ops/gateways.json`).
   Do not copy `ops/gateways.json.example` as it is: its `"langs": ["en", "es"]` would make English the default and drop every
   other language, without a warning.
2. `python3 ops/gateways_host_service.py <name> gate 8700 --token-stdin`, then paste the value of `GATE_TOKEN` (on the GPU
   machine: `sudo grep '^GATE_TOKEN=' ~bridgeai/bridgeai/gpu-host/host.env`) and press Ctrl-D.
3. `python3 ops/gateways_host_service.py <name> stt 8620`
4. In `ops/gateways.json` add `<name>` to BOTH lists of each stack that may use it, `"gpu"` and `"voice"`, then
   `python3 ops/gateways_sync.py`. Voice notes (`gateway transcribe`) read only `"gpu"`; the web page's voice reads `"voice"`,
   and it can start the stopped service only when the host is in `"gpu"` too.
5. The stacks are shut off from the LAN: in `/etc/default/aibridge-fw` add one `GUEST_PINHOLES` line per port
   (`"<stack subnet> <GPU address> 8700"` and `"<stack subnet> <GPU address> 8620"`; the format is at the top of `docker-user-fw.sh`), delete the
   installer's first line so a later run keeps your file, and `sudo systemctl restart docker-user-fw`.

## If a step fails

The message names the step, the reason and the log. Useful places: `journalctl _SYSTEMD_USER_UNIT=aibridge-waker.service`,
`docker logs stack-<name>-hermes`, `systemctl status docker-user-fw`.

## Tests

`python3 -I install/install_server_selftest.py` and `python3 -I install/role_gpu_selftest.py` (offline; part of
`ops/run_selftests.sh`). Clean virtual machines: `ops/install_test/vmtest.sh`.

The selftests run shell scripts that change a system, so every system command in them (`systemctl`, `iptables`, `docker`,
`apt-get` and the rest) is a fake executable in a sandbox directory, and both make the fakes plus ordinary tools the
whole `PATH`. The server selftest also proves, before any case, that every system command resolves to its fake (also in a script run with
`bash file`): no script calls one by its full path and `install.sh` does not replace the sandbox `PATH`. If that does not hold it
stops without testing anything, and it refuses to run as root.
`install.sh` keeps a caller's `AIBRIDGE_TEST_PATH` only when it is not root.
