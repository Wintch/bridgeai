# Adding a person: a Telegram-first stack

Operator runbook (commands run by the operator on the Docker host). The example is a job-search stack that works through the person's own Telegram bot. The person-facing instructions are
`ops/JOBS_BOT_GUIDE.md` (the person creates the bot, finds their Telegram id, and pastes both into the keys page).

Replace `NAME` (a-z0-9, 2-20 chars), `DOMAIN`, and `LANG` (the person's language: `es`, `ru` or `en`; with none set, the bot's own texts are in the first of `langs`, else English). Stacks must be asleep for steps 3 and 4b.

## A person who only uses Telegram (no job search, no web page)
The same steps with these differences. Written down after one such stack was made, so that the next one needs no research:
- Skip step 1, `--jobfinder` and step 5b. Skip the edge proxy, DNS and certificate of step 4c (the script still creates the web page; pass the same `--public-host` pattern as the other stacks so it does not warn about the placeholder). Give the person `ops/TELEGRAM_GUIDE.md`, `ops/KEYS_GUIDE.md` and the manual (`/manual` in the chat), never `JOBS_BOT_GUIDE.md`.
- Before running anything, compare the VM's `ops/` with the repository (step 2 lists the differences). A VM that is behind has the older `gateways_add_person.py`, which still copies `cloud_direct` and `local_last` (the new person would use the cloud with nobody asking them), and a `provision_stack.sh` without `--nonroot`. Without a deploy: run the repository's script through stdin (`git show main:aibridge/ops/gateways_add_person.py | ssh HOST 'sudo -u aibridge bash -c "cd ~/aibridge && python3 -I -B - NAME --like X --lang es"'`), and after the first boot has finished, add `STACK_SHARED_GID=<gid>` and `AGENT_UMASK=007` to the stack's `.env`, run `ops/switch_to_local_first.sh NAME` and then `ops/stack_nonroot.sh on NAME` (it recreates the stack and must print PASS).
- `ops/hub_attach.sh NAME` before the recreate, with no module switched on: the person then asks for modules from the chat (`hub modules request`), and without the attach that command answers "not attached". The modules are the ones of `hub/modules_catalog.json`: jobfinder, budgetai, youtube, news, telegram.
- The keys are the person's own. On a stack behind the router, load an AI key with `--no-activate` (`ops/stack_keys.py NAME nvidia --no-activate`): without it the key's model replaces `local-first` and the stack leaves the router, and with it the consent question. Ask for a Groq key as well, so voice notes are understood while the home computers are off. Token and keys are typed by the operator at a hidden prompt (`ssh -t`, `read -rsp`), never in the command line or the chat.
- Location is the Telegram pin (attach, Location), not a stack setting. The `lugar` entry of `gateways.json` is the control of games and power on hosts: do not give it for this. PDFs need the `office` group: tell the person `/settings packs on office`.
- Hidden prompts (`read -rsp`) need a real terminal. In a non-interactive shell (a tool's `!` line, a script, `ssh` without `-t`) they read nothing and `stack_telegram.py` stops with "the token must come on stdin". It checks the Telegram id first: a placeholder instead of the real number (5 to 15 digits) stops it with "the Telegram id is a number of 5 to 15 digits", before the token is read.
- After `stack_telegram.py` or `stack_keys.py` run through `sudo -u USER`, "could not restart the waker" is expected (no user bus). Restart it with `sudo -u USER bash -c 'XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user restart aibridge-waker'`. A stack that was awake does not pick up the new token: stop its container (nobody is using a new one) and run `ops/recreate_hermes.sh NAME`; it must print PASS. The firewall script (`docker-user-fw.sh`) needs a root login; `provision_stack.sh` already reloads `docker-user-fw.service` when its sudo rule allows it.
- Check without opening the person's chat: `python3 -I -B ops/key_check.py --stack NAME --dry-run` (last 4 characters of each key and the provider's answer), `ops/stack_doctor.py NAME` (asleep or awake, signals, keys) and the waker log. A "chat not found" on the sleep notice means the person has not pressed Start in their bot yet (a bot cannot write first); if it stays after Start, the stored Telegram id is wrong.
- `provision_stack.sh` prints the web and dashboard passwords in its output: run it with the output going to a file readable only by you and delete the file afterwards (the passwords stay in `stacks/NAME/credentials.txt`).
- After the first publication of a public copy, add the person to the private names list (PIPELINE.md, "The public copy"); no name of a real person goes into the repository, its tests or its docs.

## 0. What the person provides
Their bot token (BotFather) and numeric Telegram id (@userinfobot). They paste both on the keys page (`/keys/`, "Telegram" card); if the stack has no web address yet, they hand them to you through a channel you trust and you load them at a hidden prompt (step 5). Never through a group or a public chat. Not needed to create the stack: step 5 adds the bot later.

## 1. On the operator's desktop: the clean jobfinder bundle
```
cd aibridge && ops/make_jobfinder_bundle.sh && scp /tmp/jobfinder-bundle.tgz USER@<docker-host>:
```

## 2. Bring the VM's ops/ in line with the repo
```
AIBRIDGE_HOST=USER@<docker-host> ops/deploy_ops.sh            # lists what differs
AIBRIDGE_HOST=USER@<docker-host> ops/deploy_ops.sh --apply    # copies it (keeps the old versions) and installs the timers
```

## 3. Image with the current skills (all stacks asleep)
```
AIBRIDGE_HOST=USER@<docker-host> ops/redeploy_router.sh
```
Needed because the shared-key note lives in `SKILL_job_search.md`, which is baked into the image. With no arguments it
recreates every stack in the VM's `ops/wake/stacks.json`, so the new stack is included from then on.

## 4. Create the stack, on the Docker host from `~/aibridge`
a. Master entry and stack:
```
python3 ops/gateways_add_person.py NAME --like <existing-stack> --lang LANG
ops/provision_stack.sh NAME --public-host NAME.DOMAIN --lang LANG \
  --jobfinder ~/jobfinder-bundle.tgz
python3 ops/gateways_sync.py
```
`--lang` of `provision_stack.sh` sets only the voice and the web welcome. The bot's own texts follow `lang` in
`ops/gateways.json` (the first command writes it; a language outside the installation's `langs`, or the copied stack's own, is ignored).
`--like` copies only what is shared by design (hosts, cloud order, languages, restrictions) and prints the names of the entries it
left out (tokens, consents such as `cloud_direct` (the new person is asked before the cloud is used), permissions such as `lugar`, the task board, `public_urls` and the like): add the new person's own where they need one.
The waker's and host timers' messages follow `lang` of the stack's entry in `ops/wake/stacks.json`: add `"lang": "LANG"`
there once the script has created it, then `systemctl --user restart aibridge-waker`. Set it in `workers.json`
(`people.NAME.lang`) and `confirmer.json` too if the person uses them.

To run this person's assistant as an unprivileged user instead of root (S7), add `--nonroot GID` to `provision_stack.sh`: GID is a group made only for this, with the account that runs the script in it (`getent group aibridge-shared` on a machine set up by `install/install.sh`; a waker that started before the account joined the group needs its user manager restarted). Without it the stack runs as root. Either way the assistant can read its own bot token, model keys and dashboard password (`install/INSTALL.md`, "What the assistant can and cannot read").

No provider key is written: a key belongs to one account (a person or a company) and is never lent between two, and the operator pays for nobody. The person adds their own on the keys page (`/keys/`); until then the bot answers with one line that points there. Only a stack of the operator's OWN account (a test or business bot of the operator's) takes the operator's NIM key: add `--operator-account --nim-key "$KEY"` (or `OPERATOR_ACCOUNT=1`). The script then writes `stacks/NAME/workdir/.starter-key`, so the welcome banner and the bot's first reply say how to add a key of their own (`rm` the file to stop both). `--nim-key` without `--operator-account` is refused.
b. When the stack sleeps (10 idle minutes), move it behind the router (consent, cloud_direct and the cloud order apply only
there), recreate it so it picks up the synced gateway settings, then open its firewall:
```
ops/switch_to_local_first.sh NAME && ops/recreate_hermes.sh NAME
sudo /usr/local/sbin/docker-user-fw.sh
```
c. Edge proxy: proxy `https://NAME.DOMAIN` to the `http://<LAN_IP>:<WEB_PORT>` printed at the end, with DNS and a
certificate. Only the keys page needs it; the bot works without.

**Never stop a brand-new stack's Hermes before its first boot has finished.** Wait for `[start_hermes] first boot: model …` in
`docker logs stack-NAME-hermes` (3-5 minutes). A `docker stop` right after `provision_stack.sh` cuts the first boot: the persisted config then keeps Hermes's stock model (which the provider may answer with 404) and every pack stays on. To fix it:
stop the stack, move `stacks/NAME/persist` aside, create an empty one and start the stack again. The next boot is a first boot.

## 5. When the token and id arrive (token on stdin, never in the command line)
```
read -rsp 'token: ' T; echo; printf '%s\n' "$T" | ops/stack_telegram.py NAME <numeric id>
```
It checks the token with Telegram, writes it to `stacks/NAME/.env`, registers the bot with the waker and recreates the
container if it is asleep (otherwise rerun `ops/recreate_hermes.sh NAME` once it sleeps). Then the person opens their bot,
presses Start and writes "Hello". The waker log (`journalctl --user -u aibridge-waker`) shows whether it picked the bot up.

## 5b. On the operator's desktop: keep the jobfinder in sync
Only if the person has the jobfinder module (5c): add `NAME` to `projects.jobfinder.stacks` in the private `projects.json` (copy of `ops/projects.json.example`), or the project-publish timer
never updates the new stack's jobfinder after the first bundle. The same for any other shared project (budgetai).

## 5c. Choose what the person gets, and attach the hub (on the Docker host from `~/aibridge`)
Not everybody needs everything: ask what they will use. Modules: `jobfinder`, `budgetai`, `youtube`, `news`, `telegram` (catalog in `hub/modules_catalog.json`).
`ops/hub_attach.sh NAME` (creates the person's hub folder and mounts, copies the `hub` command into the container; re-run it after every recreate until the image
carries the client), then `ops/stack_modules.py add NAME <module>...` for exactly what they need (a new stack has none), and the stack's recreate while it sleeps
(`ops/recreate_hermes.sh NAME`). They can ask for more from the chat (`hub modules request NAME`): the admin bot tells you who and the command (`ops/stack_modules.py pending` lists them). The hub itself is installed once, from the repository: `AIBRIDGE_HOST=user@host ops/hub_install.sh`, then again with `--apply`.

## 6. Give the person
The web address and the login from `stacks/NAME/credentials.txt` (for the keys page), and `ops/JOBS_BOT_GUIDE.md`.
`/alerts` (daily offers) stays paused until the person asks for it.

## Later
The person gets their own key on `/keys/`. On a stack created with `--operator-account`, then `rm stacks/NAME/workdir/.starter-key` and remove the operator's key from the stack's
`.env` once nobody depends on it (deleting that line is not enough on its own: [Replacing or removing a key](#replacing-or-removing-a-key)).

No web address yet (the person works only through the bot)? Load their keys as the administrator (the script starts a
sleeping stack), with the key typed at a hidden prompt, never on the command line:
`read -rsp 'key: ' K; echo; printf '%s\n' "$K" | ops/stack_keys.py NAME gemini|openrouter|huggingface|nvidia|groq|tokenharbor [--no-activate] [--model ID]; unset K`
(`ops/stack_keys.py` header: what each answer means; activating a model restarts the gateway for about 20 s).

Moving the stack to another Docker host later (verified copy, about a minute of downtime, a way back): `ops/MOVE_STACK_HOST.md`.

## Optional services for a stack: Zabbix, Groq... (`ops/stack_service.py`)
Every entry of `SERVICES` in `gateway.py` (what `gateway services` and the keys page list) can be loaded by the administrator the
same way, with the value on stdin: it runs `gateway services save SERVICE` inside the stack's container, which makes the real
call that proves the value before storing it, and prints the gateway's own answer (never the value). It starts a sleeping stack.
Monitoring for a support bot (Zabbix 6.4 or newer; the token of a User-role user with read access to only the host groups the
bot should see; the value is "ADDRESS TOKEN [HOST GROUP]", the group is the default focus):
`read -rsp 'zabbix: ' V; echo; printf '%s\n' "$V" | ops/stack_service.py NAME zabbix; unset V`
(`--remove` takes it out again). The person can do the same on `/keys/` (card "Monitoring (Zabbix)"). It wins over a `"zabbix"` entry
in `gateways.json`, which stays as the fallback for stacks set up by hand. The `/mon`, `/problemas`... commands appear at the next
start of the Hermes container.

## Telegram: the keys-page card or the administrator
Two ways to give a stack a bot:
- **The person, on `/keys/`** (the usual way, `keys_server.py`): the page checks the token with `getMe`, writes
  `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USERS` to `~/.hermes/.env` (Hermes reads them there; `start_hermes.sh` does
  not overwrite them with empty compose values) and a copy to `/workdir/.telegram.env` (owner of `/workdir`, mode 600).
  The host waker reads that copy on every tick: no waker restart and no `ops/wake/stacks.json` edit. The gateway restarts
  itself if it is not answering the person at that moment; otherwise the bot starts with the next restart. `jobpush`
  switches its delivery from `local` to `telegram` on the next full boot and stays paused until the person turns `/alerts` on.
- **The administrator** (step 5 above, `ops/stack_telegram.py`, or `provision_stack.sh --telegram-token`): the token
  lives in the stack's `.env` on the host, and the page says that the administrator connected Telegram, and changes
  nothing. To hand it back to the person, remove it from the stack's `.env` first.
- Limits: one token cannot serve two stacks at once (Telegram answers 409); `key_check.py` does not yet send rejected-key
  alerts to such bots (the web banner shows them). The token never reaches logs or page answers
  (`python3 ops/telegram_connect_selftest.py`).

## Replacing or removing a key
For the operator, on the Docker host from `~/aibridge`, for an AI provider or optional service key that expired, leaked or
has to go (Telegram bot tokens: see "Telegram" above). One key can have several copies, so go from a to e. If it may have
leaked, revoke it at the provider first.

### a. Find the key and its copies
```
python3 ops/key_check.py --dry-run               # every stack in ops/wake/stacks.json; tests each key, notifies nobody
python3 ops/key_check.py --stack NAME --dry-run  # one of them (a guest is listed as guest-<name>)
```
A refused key shows its provider, last 4 characters and every place it was read from:

| Shown as | The copy is in |
|---|---|
| a variable name, such as `NVIDIA_API_KEY` | Hermes's `.env` |
| `container environment` | the compose `.env`, as it was when the container was created |
| `saved keys: <label>` | Hermes's credential pool |
| `web voice (Open WebUI)` | Open WebUI's database |

Refused means HTTP 401 or 403 (Gemini also 400 `API_KEY_INVALID`). A network error, a 429 or a 402 (no credit) does not
count, so `N key(s) ok` does not prove that each key works; `0 key(s) ok` means no key was found, and no line at all that no
stack has that name. The same key may sit in several stacks of one account: list each of them (below) and compare the last 4.

The check names places only for a **refused** key. To list every copy, valid ones included (works on a sleeping stack; `NAME`
as in `ops/wake/stacks.json`, a guest is `guest-<name>`; only the last 4 characters are printed):
```
python3 -B - NAME <<'PY'
import json, sys
sys.path.insert(0, "ops"); import key_check as k
stack = next(s for s in json.load(open("ops/wake/stacks.json"))["stacks"] if s["name"] == sys.argv[1])
for provider, key, where in k.collect_keys(stack):
    print(provider, "..." + key[-4:], "; ".join(k.where_text(w, "en") for w in where))
PY
```
Note the old key's last 4 before you change anything. The list has provider keys, `*_API_KEY` variables (`HERMES_API_KEY` is
the stack's own, leave it) and the pool; other service values (Zabbix, ACRCloud, abuse.ch) show in `gateway services` (d). The
web voice copy shows only while Open WebUI is running: if web voice ever used this key, do the web voice step (c) anyway.

The check does **not** look at: host files (`persist/`, any `.env` file, so an edit not yet applied is invisible), pool entries
named `custom:<provider>`, optional services other than Groq and Token Harbor, Cloudflare, `HUB_LLM_KEY`, `gateways.json`,
the database of an Open WebUI that is not running, backups and other copies (e), or stacks not in `ops/wake/stacks.json`.

### b. Where a copy can live

| Copy | How it gets there | Who wins | What clears it |
|---|---|---|---|
| Credential pool: `~/.hermes/auth.json` in the container, synced to `persist/auth.json` | keys page, `ops/stack_keys.py` and `hermes auth add` (Gemini, OpenRouter, Hugging Face, NVIDIA) | the router takes it before the two rows below | a new save replaces the provider's earlier `web-` entries; other entries: `hermes auth remove` |
| Hermes `.env`: `~/.hermes/.env`, synced to `persist/.env` | service keys saved (Groq, Token Harbor and the rest); every boot copies `GEMINI_API_KEY` (as `GOOGLE_API_KEY`), `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `HF_TOKEN` from the environment; `ops/model_guard.py --apply` adds missing NVIDIA, Gemini, Hugging Face and OpenRouter lines and never updates them | the router and `gateway` take it before the environment | saving again, `ops/stack_service.py ... --remove`, or deleting the line |
| Container environment | set from the compose `.env` when the container is created | last, except that the four variables copied at boot overwrite the Hermes `.env` at every start | only recreating the container |
| Compose `.env`: `stacks/NAME/.env` (of the AI and service keys, only `NVIDIA_API_KEY` and `TOKENHARBOR_API_KEY` reach Hermes), `guests/NAME/.env` (only `NVIDIA_API_KEY`), the main stack's `~/aibridge/.env` (all providers) | provisioning, by hand | source of the row above | edit the file, then recreate |
| Open WebUI: `owui-data/webui.db` (main stack: `openwebui-data/webui.db`) | `ops/openwebui_setup.sh` run with an empty `STT_URL` and a `GROQ_API_KEY` in its env file, or typed in Open WebUI's settings | web voice uses this copy, whatever the `.env` says | write the voice settings again (c) |
| `~/aibridge/hub.env` (`HUB_LLM_KEY`) | by hand | only the hub uses it | edit it; the next hub run reads it |
| `"zabbix"` token in `ops/gateways.json`, copied to `stacks/NAME/gateways/` or `credproxy/` | by hand, `ops/gateways_sync.py` | used when the person saved no Zabbix of their own | edit, `python3 ops/gateways_sync.py` (it recreates an existing credential proxy by itself; if it says there is none yet, recreate the stack) |

Change the live copy in the container, not `persist/`: it is synced out every 30 s and restored into a recreated container,
so recreating alone clears neither of the first two rows. The order in which Hermes itself (not the router or `gateway`)
reads these for the active model is upstream behaviour, not verified here. `ops/model_guard.py` assumes Hermes's own Gemini
calls take the `.env` or environment value, not the pool: after replacing a Gemini key, remove old `GEMINI_API_KEY` and
`GOOGLE_API_KEY` lines too.

### c. Replace or remove
Create the new key at the provider first. The `docker exec` commands below need the container running, and the waker can stop
a container started by hand as soon as its API answers. Start it **and hold it** (the waker's busy file, valid 90 minutes):
```
C=stack-NAME-hermes     # guest: guest-NAME; main stack: aibridge-hermes-agent
docker start "$C"       # harmless if it is already up
docker exec "$C" sh -c 'mkdir -p /workdir/jobfinder/data && touch /workdir/jobfinder/data/.jobpush-running'
until docker exec "$C" curl -sf -m2 http://localhost:8642/health >/dev/null; do sleep 3; done
```
When you are done, release it (not while a job scan is running: it uses the same file):
`docker exec "$C" rm -f /workdir/jobfinder/data/.jobpush-running`

**Person stack, key the person or you saved** (`saved keys`, or a service's variable such as `GROQ_API_KEY`):
```
read -rsp 'key: ' K; echo; printf '%s\n' "$K" | ops/stack_keys.py NAME PROVIDER --no-activate; unset K
```
`PROVIDER` is `gemini|openrouter|huggingface|nvidia|groq|tokenharbor`; other services take `ops/stack_service.py NAME SERVICE`
with the value on stdin in the same way (neither needs the hold). Use `--no-activate`, above all for a backup key: without
it an AI provider key also makes its tested model the stack's model (`model.provider` and `model.default`), which takes a
router stack off the router. Saving on the keys page has no such switch: it selects a model whenever the test passes.

**Guest or main stack, saved key** (`ops/stack_keys.py` only reaches person stacks). Same code, run in the held container:
```
# AI provider: PROVIDER is gemini|openrouter|huggingface|nvidia
read -rsp 'key: ' K; echo; printf '%s\n' "$K" | docker exec -i -w / "$C" python3 -I -B -c 'import sys; sys.path.insert(0, "/app"); import keys_server as k; r = k.do_save(sys.argv[1], sys.stdin.readline().strip(), None, False)[1]; print(r.get("message") or r.get("error"))' PROVIDER; unset K
# service (groq, tokenharbor, ...)
read -rsp 'key: ' K; echo; printf '%s\n' "$K" | docker exec -i "$C" gateway services save SERVICE; unset K
```

Then list the copies again (a). A save replaces only the earlier `web-` entry (or the service's `.env` line): any other line
or pool entry that still shows the old last 4 goes as in "Removing", steps 2 and 4.

**A compose `.env` sets the key** (`container environment`):
1. Edit the line in that `.env` with an editor.
2. With the stack asleep (`docker stop "$C"` if nobody is using it; on an `"always"` stack `touch ops/wake/NAME.hold` first,
   `guest-NAME.hold` for a guest, and delete that file afterwards): `ops/recreate_hermes.sh NAME` (guest: `guest-NAME`; main stack: see the script's usage
   line). It must print `PASS`.
3. List the copies again (a). An `NVIDIA_API_KEY` or `GEMINI_API_KEY` line that `model_guard` copied into Hermes's `.env` is
   not updated by the boot and still wins. Start and hold the container again, then
   `docker exec "$C" sed -i '/^NVIDIA_API_KEY=/d' /root/.hermes/.env` (likewise for any other variable name that still shows
   the old last 4). An older pool entry: see "Removing".

Saving the new key on the keys page or with `gateway services save` is not enough here: the compose `.env` and the container
keep the old one, and at the next start the four copied variables overwrite what was saved in Hermes's `.env`. A restart or
a wake is not enough either: Docker keeps the environment the container was created with.

**Web voice** (`web voice (Open WebUI)`):
- Person stack: `ops/stack_voice.sh NAME --lang es|ru|en|auto` (the one it already has: `STT_LANG` in its `.env`, empty =
  `auto`) points speech at the voice proxy and stores no provider key. It needs a GPU voice host for that stack. It also writes
  `stacks/NAME/gateways/stt-lang` for the bot's voice notes, read on every call (the person's `/settings listen` wins). Run it while
  the stack sleeps: on a running one it also rewrites the web model's preset, without the job-search lines.
- Main stack: `ops/openwebui_setup.sh` does the same; `STT_URL= ops/openwebui_setup.sh` keeps Groq, with the key now in
  `~/aibridge/.env`, or clears the stored key if that file has none.

**Removing a key** (no replacement). If its provider is the stack's model (`docker exec "$C" hermes config get model.provider`),
choose another model first, or the bot stops answering. Then, in this order, or a boot writes the key back:
1. Delete its line in the compose `.env`, if any, and recreate (steps 1 and 2 above).
2. Pool: "Remove the key added here" on the keys page (only `web-` entries), or `docker exec "$C" hermes auth list`, then
   `docker exec "$C" hermes auth remove PROVIDER ID`.
3. Service: `ops/stack_service.py NAME SERVICE --remove` (guest or main: `docker exec "$C" gateway services remove SERVICE`).
4. Any other line in Hermes's `.env`: the `sed` command above with its variable name. An empty value in the compose `.env`
   never removes a saved line.
5. Web voice, as above.
6. `docker stop "$C"` when nobody is using it: processes already running may still hold the value they read at start
   (upstream behaviour, not verified here). The next use starts them again.

### d. Verify
1. The list in (a) shows the new last 4 where you expect it and the old one **nowhere**. `docker exec "$C" gateway services`
   shows the last 4 of the service keys.
2. `python3 ops/key_check.py --stack NAME --dry-run` shows no refused key. Then run it without `--dry-run`: that resolves the
   alert, and removes the web banner if Open WebUI is running.
3. The check reads what is stored, not what a turn uses: ask the person to send a message (a voice note for a speech key).
   Do not test through their bot yourself.

### e. What stays behind
None of the steps above clears these, and restoring one brings the old key back (run (a) after any restore):
- `stacks/NAME/.env.bak-<date>` (Telegram scripts) and `webui.db.bak-<date>` (`ops/stack_voice.sh` on a sleeping stack).
- Nightly archives: `~/backups/NAME-*.tar.gz` (Hermes's `.env` and `auth.json`, the web database) and `~/backups/config/`
  (the compose `.env` files and `ops/gateways.json`). 7 days by default, pruned only after a newer backup succeeds, so a
  removed stack's archives stay.
- `ops/gateways.json.bak-*` (Zabbix tokens) and, after a stack left the credential proxy, `stacks/NAME/credproxy.off-<date>/`
  (the main stack: `~/aibridge/credproxy.off-<date>/`).
- No expiry: canary tars in `~/backups/keep/`, `~/restore/`, `persist.pre-restore-<date>`, archived stacks (`~/archived/` and
  the encrypted copy), the old host after a stack move. An always-on space keeps its own snapshots.
- Chat history and logs, if the key was ever pasted into a chat; shell history, if it was ever typed into a command
  (`ops/provision_stack.sh --nim-key`).

Only **revoking the key at the provider** makes all of these harmless. Do it once the new key is verified (at once if it
leaked), and check in the provider's console that the old one is gone.
