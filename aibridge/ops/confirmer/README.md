# The confirmer: the person's yes from outside the agent (SEC-POL-13)

Status: built and tested offline (`confirmer_selftest.py`, `../../gateway_confirmer_selftest.py`, `../gateways_sync_confirmer_selftest.py`).
Not installed anywhere yet.

## Why

`/produccion` (publish a person's website for everybody) used to be confirmed by a file in the bot's own folder,
`/workdir/.produccion-ok.json`. Anything the agent's container can write, the agent can forge: `write_file`, `execute_code`, a
command with the name split in two (S4, 2026-11-29). SEC-POL-13 says a yes comes only through an interface the agent cannot drive,
checked outside the agent's container.

## What it is

A small stdlib Python service (`confirmer.py`) on the always-on wake service VM, where no agent runs:

- **Its own Telegram bot.** The token lives only in `/etc/bridgeai-confirmer/bot.token` (0600 root) on that VM and reaches the
  service through systemd's `LoadCredential=`. No agent container ever has it. The service long-polls `getUpdates`.
- **An API for the stacks** on the LAN. The source address must be in `allow`, and every call carries the stack's own bearer token
  (the VM keeps only its sha256). `POST /request` creates a single-use request bound to stack, person, action and the summary's hash.
  The person gets a message with ✅/❌ from the confirmer bot. `GET /request/<id>` returns pending, approved, denied, expired or consumed.
  `POST /request/<id>/consume` spends an approval once. A tap counts only from the bound person's Telegram user id, only once, and only
  before the expiry (10 minutes by default, at most 15).
- **The person's binding is the confirmer's own.** The stack names a person key, and the confirmer maps that key to a Telegram id
  from its own configuration. A stack cannot send the button to someone else.
- **The action's label is the confirmer's own** (a fixed catalogue: `web_produccion`, `prueba`). The stack's summary (site, version,
  last change) is shown under it as "detail sent by the assistant", as plain text capped at 400 characters.
- **Limits:** at most 3 open requests and 20 an hour per stack (429 after that). After 10 bad tokens in 15 minutes, an address is
  throttled.
- **Storage:** `/var/lib/bridgeai-confirmer/` (0700, `StateDirectory=`). `state.json` holds the requests with no summary text.
  `audit.log` holds one JSON line per event: time, event, stack, person key, action, request id and outcome. It never holds content,
  tokens or Telegram ids.

On the stack side (`aibridge/gateway.py`):

- `gateway web produccion` asks the confirmer for that exact commit. It waits up to 4 minutes (10 when `/produccion` starts it in the
  background) and pushes only after the confirmer says approved and the approval is consumed. A rerun with the same version reuses the
  open request, so the person gets no second message.
- `gateway web confirmar ["TEXT"]` sends a test request (action `prueba`, does nothing), even on a stack with no site. It exits 0 only on
  ✅. It is not a verb of its own: a new verb costs a line in every agent's prompt (the capabilities index sits at the SOUL size limit).
  A later risky action (desktop rebuild, personal data) calls `confirm_ask()` with its own catalogue entry.
- **No confirmer in the stack's `gateways.json`:** the old file is used as before, and the gateway log records `confirm: weak-file`.
  Nothing breaks before the deploy.
- **The confirmer is configured but does not answer:** nothing is published, and there is no fallback.

## Web-only people (design note, not built)

A person with no Telegram (`"telegram": null`) is refused with `409 web_only`, and the stack falls back to the `/produccion` file,
logged as weak. The planned replacement is a page served by the confirmer (TLS, behind the door's name or its own). The page shows
the rendered action and asks for a passkey (WebAuthn, `userVerification: required`). The challenge is `hash(request id || summary
hash || expiry)`, so the assertion signs that exact request (STEP_UP_AUTH.md section 5). The person reaches it from a bookmarked
address, never from a link in the chat. Enrolment happens once, on the keys page. Library: `py_webauthn`. Test it on the people's real
phones before building on it.

## Operator steps

Use placeholders: `<confirmer-vm>` is the always-on wake service VM, `<docker-host>` is the machine that runs the stacks, and
`<user>` is your sudo user there.

1. **Create the bot.** In Telegram, talk to @BotFather: `/newbot`, display name "bridgeai confirmador", username e.g.
   `<something>_confirma_bot`. Then `/setdescription`: "Solo manda botones ✅/❌ para que apruebes lo que pide tu asistente. No lee mensajes."
   Optionally `/setjoingroups` → Disable. Do not paste the token anywhere.
2. **Put the token on the VM through the inside path** (your own terminal, hidden prompt, never the chat):
   `ssh -t <user>@<confirmer-vm> 'read -rsp "token: " T; echo; sudo install -d -m 0700 /etc/bridgeai-confirmer; printf %s "$T" | sudo sh -c "umask 077; cat > /etc/bridgeai-confirmer/bot.token"; unset T'`
3. **Install the service** (copy this folder to the VM first, e.g. `scp -r aibridge/ops/confirmer <user>@<confirmer-vm>:`):
   `sh confirmer/install-confirmer.sh` (a dry run that lists what it would do), then `sudo sh confirmer/install-confirmer.sh --apply`.
4. **Verify the bot:** `sudo bridgeai-confirmer getme` prints `@username`, the bot id and the token's sha256 prefix. Compare the prefix
   with the token you got from BotFather (`printf %s '<token>' | sha256sum` in your own terminal).
5. **Allow the stacks.** In `/etc/bridgeai-confirmer/confirmer.json` set `"allow": ["<docker-host-lan-ip>/32"]`. Stack containers leave
   through the Docker host's NAT, so this one address covers all stacks on it; the per-stack token tells them apart.
6. **One token per stack.** On the Docker host, in `~/aibridge`:
   `python3 ops/confirmer/confirmer.py stack-token <stack> owner`. This writes `stacks.<stack>.confirmer = {token, person}` into the
   master `ops/gateways.json` and prints only the token's sha256 and the exact command for the VM:
   `sudo bridgeai-confirmer add-stack <stack> --token-sha256 <hex> --person owner --telegram-id <their Telegram user id> --lang es|en|ru`
   (`--telegram-id` left out = web only). Run that on the VM. The Telegram user id is the one already in the stack's allowed users.
7. **Master URL and sync.** Add `"confirmer": {"url": "http://<confirmer-vm-lan-ip>:8790"}` at the top level of the master
   `ops/gateways.json`, then `python3 ops/gateways_sync.py --check` and `python3 ops/gateways_sync.py`. The containers read
   `gateways.json` on every call, so no restart is needed, but the gateway and plugin code ships with the next image.
8. **Start and check.** `sudo systemctl restart bridgeai-confirmer`, `sudo bridgeai-confirmer check`,
   `systemd-analyze security bridgeai-confirmer`, `journalctl -u bridgeai-confirmer -n 20`.
9. **Each person opens the confirmer bot and presses Start once.** A bot cannot write first. Until they do, a request fails with
   `person_not_started` and the gateway says so.
10. **End-to-end test on the guest stack, never on a real person's stack:** `docker exec <guest container> gateway web confirmar`.
    The guest's owner taps ✅ and the command exits 0. Tap ❌ and check for exit 1. Let one expire as well.

## Firewall lines (placeholders)

- **On the confirmer VM**, inbound tcp/8790 only from the Docker host: e.g. nftables
  `ip saddr <docker-host-lan-ip> tcp dport 8790 accept` before the default drop, or `ufw allow from <docker-host-lan-ip> to any port 8790 proto tcp`.
  Outbound tcp/443 to `api.telegram.org`.
- **On the Docker host**, guest stacks have no LAN access. Each guest that gets a confirmer needs one line in
  `/etc/default/aibridge-fw`: `GUEST_PINHOLES+=("<guest subnet> <confirmer-vm-lan-ip> 8790")`, then
  `systemctl restart docker-user-fw.service`. Regular stacks reach the LAN through the existing DOCKER-USER rules. If their egress
  is ever narrowed, the same `<stack subnet> <confirmer-vm-lan-ip> 8790` pair is needed.
- If the VM's own `allow` is wider than one address, keep it to the Docker host(s) only. `check` warns on an empty list or `0.0.0.0/0`.

## Limits that remain

- The stack still holds the deploy key of the person's site repository. A bot that skips the gateway can push to the production
  branch itself (S4). The real wall is a protected production branch in Gitea, pushable only by a `confirmador` user whose key lives
  on this VM, with the confirmer doing the push after the tap. Planned next, not in this build.
- The stack's bearer token is readable inside the container. The agent can use it to *ask* (that is allowed) and to read the
  status of its own stack's requests. It cannot approve, and it cannot see or consume another stack's requests.
- A Telegram account that has been taken over can tap ✅. This button is the medium level of STEP_UP_AUTH.md; TOTP and passkeys are
  the higher levels.
