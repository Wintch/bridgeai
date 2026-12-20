# Resolve and EffectCraft MCP on a GPU host

A stack reaches three stdio MCP servers on the GPU host over SSH: `effectcraft`, `davinci` (the community DaVinci Resolve server)
and `davinci-native` (the vendor `ResolveMCP` behind `mcp_filter.py`). The SSH key of the MCP alias has a forced command,
`gpu-host/mcp_dispatch.sh`, which picks one of the three from the command the client sent and runs nothing else. Resolve is a gate
task (`gpu-host/gate`, service `resolve`): `resolve_session.py` starts it on the first Resolve tool call under a lease and quits it
when the gate asks. Details: the header of each file and `aibridge/ops/resolve_host/README.md`.

| file | what |
|---|---|
| `../mcp_dispatch.sh` | the forced command |
| `resolve_mcp_wrapper.sh` | the two `-nogui` backends (community, vendor) |
| `resolve_session.py` | lazy, gate-leased Resolve on a private Xvfb (`:99`) |
| `mcp_filter.py` | hides and refuses the vendor's `run_script_unsafe` |
| `setup_resolve_mcp_user.sh` | the operator's root steps for the service account (below) |
| `deploy_resolve_mcp.sh` | the admin's steps: the code and the community server into the service account's base |

## Service account

Everything runs as a dedicated account, `resolve-mcp` (uid 2901): no sudo, no docker or other admin group, password locked, hidden
from the login screen. Its `authorized_keys` is root's (the account reads it, cannot edit it) and holds two lines:

- the MCP key: `restrict,command="/srv/example/resolve-mcp/gpu-host/mcp_dispatch.sh"` (no pty, no forwarding, only the dispatcher);
- the shell key: `restrict` (no pty, no forwarding). The skills copy files to `~/input`, read `~/output`, create render folders
  under `~/Videos` and run short read-only commands (`ffprobe`, `nvidia-smi`, an NVENC ffmpeg fallback) with it.

Both may carry `from="<docker-host-address>"`. The code it runs is readable, not writable, by it:

| path | owner, mode | what |
|---|---|---|
| `/srv/example/resolve-mcp/` | admin, 755 | the base (`RESOLVE_MCP_BASE`) |
| `.../gpu-host/` | admin, 755 | `mcp_dispatch.sh` + `resolve_mcp/` (runtime files only), `DEPLOYED` (source and time) |
| `.../davinci-resolve-mcp` | admin, link | to `davinci-resolve-mcp-<tag>/`: the community server at a pinned tag and commit, its `venv/`, byte-compiled |
| `.../gate.env` | root:resolve-mcp, 640 | `GATE_TOKEN`, `GATE_PORT`, `GATE_PORT_RESOLVE` (and `GATE_URL` for a gate bound to one address), copied from the gate's `host.env` |
| `.../backups/<time>/` | admin | the code files before each `deploy_resolve_mcp.sh code --apply` |
| `/usr/bin/effectcraft-cli` | package | EffectCraft |
| `/home/resolve-mcp/` | resolve-mcp, 750 | `input/`, `output/`, `Videos/` (the render root), `.local/share/DaVinciResolve/` (Resolve's own), `.local/state/davinci-resolve-mcp/` (the community server's `logs/` points here), `.asoundrc` (below) |

The gate cannot read another account's `/proc/<pid>/environ`, so it would take this account's Resolve for a person's session and
refuse every lease while it runs. `GATE_RESOLVE_UID=2901` in the gate's `host.env` tells it that a Resolve of that uid is the MCP
session's (`gpu-host/gate/README.md`).

Resolve 21.2.1 can also leave its environment unreadable to its own user. `resolve_session.py` then recognises the Resolve it
started by its session id (`/tmp/resolve_xvfb_99.sid`); any other is still taken for a person's.

The account has no desktop session, so it cannot open the sound card, and with no device a render with audio stays at 0 %
(measured in a container without a card: [UPGRADE-21.2.1.md](https://github.com/Wintch/resolve-linux/blob/main/UPGRADE-21.2.1.md),
read 2026-12-10; for this account it is expected, not yet measured). The setup writes `~/.asoundrc` with a null default device
when there is none, instead of adding the account to the `audio` group.

Known limits: the account owns its home, so it can rename `~/.ssh` and put keys of its own there (a shell as itself, nothing more).
The stronger form is an `AuthorizedKeysFile /etc/ssh/authorized_keys/%u` for this account in an `sshd_config.d` `Match` block. It can
also write `~/.bashrc`, which bash may read before a forced command: the forced command narrows the MCP key only while nothing else
can write the home, and the shell key can, so treat both keys as one level of access (a shell as this account, which can read
`gate.env`). Resolve listens on `:15000` on every address (host firewall). The session's registries live in `/tmp`
(`resolve_xvfb_99.*`): files left there by another account (an old run as the admin) cannot be reused; remove them while no Resolve
runs. The other way round too: with this layout an admin running the community server from `BASE` fails (its `logs/` is the
account's), so the bench's `resolve` job needs `RESOLVE_MCP_COMMUNITY_REPO` pointing at a checkout of its own.

## Scripts

Both print every action by default and act only with `--apply`. Both are idempotent and refuse what exists with other settings
instead of changing it.

```
sudo gpu-host/resolve_mcp/setup_resolve_mcp_user.sh --mcp-key MCP.pub --shell-key SHELL.pub --host-env <gate tree>/host.env \
     [--admin <admin>] [--from <docker-host-address>] [--resolve-config-from /home/<admin>] [--uid 2901] [--apply]
gpu-host/resolve_mcp/deploy_resolve_mcp.sh code [--from-ref REF | --from-dir <gpu-host dir>] [--apply]     # as <admin>
gpu-host/resolve_mcp/deploy_resolve_mcp.sh community [--tag v5.14.38] [--apply]                             # as <admin>
gpu-host/resolve_mcp/deploy_resolve_mcp.sh status
```

`setup` takes the two public keys (it rebuilds each line from the key type and base64 only, prints both fingerprints, refuses a
private key, the same key twice and RSA under 3072 bits), never prints the token, and does not edit `host.env`: it prints the
`GATE_RESOLVE_UID` line for the admin. Inside the account's home everything is done as the account, a link there stops the
script, and the home is held as root while the keys are written. Try it without `--resolve-config-from` first: copied preferences can name the admin's
folders (Media Storage, databases), and `-nogui` hangs on the dialog that follows. `community` clones the tag with `--depth 1`, refuses
it unless it is exactly the pinned commit (v5.14.38 = `e49b535827eeaf60b5866f2916106b7ed594ec25`; a new tag needs `--commit`; a tag older than v5.14.16 is refused
for its [published advisories](https://github.com/samuelgursky/davinci-resolve-mcp/security/advisories)), applies `patches/`, builds
the venv from upstream's `requirements.txt` (`mcp[cli]>=1.30,<2`, `pyaaf2`), byte-compiles `src/` and `scripts/`, links `logs/` to
the account's state folder, then switches the `davinci-resolve-mcp` link. The wrapper sets `DAVINCI_RESOLVE_MCP_UPDATE_MODE=never` and `DAVINCI_RESOLVE_MCP_OUTPUT_DIR` to the account's `output/` and
`Videos/` and `/tmp` (the server refuses to write a caller-named file anywhere else).

What 5.14 changes for a client: all community server processes on one machine share a lock (a call waits 30 s and answers
`RESOLVE_BUSY`); `media_pool.append_to_timeline` first copies the timeline into an `Archive` bin (not tried on an empty
timeline under `-nogui`); more actions ask for a confirm token. Measured on Resolve Studio 21.2.1 in a container, not yet
under this service account: https://github.com/Wintch/resolve-linux/blob/main/UPGRADE-21.2.1.md (read 2026-12-10).
The gate itself is deployed with `gpu-host/upkeep` (`plan deploy ... --no-mcp-dispatch`); deploy both from the same commit.
Offline test: `resolve_mcp_setup_selftest.py`.

## Moving to the service account

The steps for a new GPU host, and for a setup that ran these servers as another account. The two scripts print their plan before
they change anything.

Placeholders: `<admin>` the GPU host's admin account, `<gpu-host>` its address, `<docker-host-address>` the Docker host's LAN address
as the GPU host sees it (the containers leave through it), `<gate tree>` the gpu-host tree the gate runs from
(`systemctl --user cat bridgeai-gate.service`: `ExecStart`, `WorkingDirectory`), `<staging>` a checkout or copy of `gpu-host/` on the
GPU host, `<aibridge>` the `aibridge/` folder the Docker host runs the stacks from, `<operator stack>` the name that
`ops/recreate_hermes.sh` takes for the stack of `<aibridge>/docker-compose.yml` (the first one in its usage line). Only that stack
mounts these keys and gets `RESOLVE_HOST_*`: the compose file of the other stacks (`stacks/`) does not.

Check on the GPU host first: uid and gid 2901 are free (`--uid` picks another); `/srv` is root's, mode 755; `/proc` is not mounted with
`hidepid` (`findmnt -no OPTIONS /proc`: the gate must see the account's processes); sshd has `UsePAM yes` and no `AllowUsers` that
leaves the account out (the setup prints both); `git`, `python3-venv` and `Xvfb` are installed; `/dev/nvidia*` (and the licence dongle,
if there is one) are readable by every account; no `/tmp/resolve_xvfb_99.*` of another account is left.

1. **Keys** (Docker host). The stack uses two keys in `<aibridge>/hermes-ssh-keys/`: `id_ed25519` (shell) and `id_ed25519_mcp` (MCP).
   Create the ones that do not exist (`ssh-keygen -t ed25519 -N '' -f <file>`), then send the public halves to the GPU host. The two
   keys and `known_hosts` (step 5) are single-file bind mounts: all three must exist before the container is created (`touch
   known_hosts`), or Docker makes a folder in place of the missing one.
   ```
   cd <aibridge>/hermes-ssh-keys
   ssh-keygen -y -f id_ed25519_mcp > /tmp/resolve-mcp.pub && ssh-keygen -y -f id_ed25519 > /tmp/resolve-shell.pub
   scp /tmp/resolve-mcp.pub /tmp/resolve-shell.pub <admin>@<gpu-host>:/tmp/
   ```
2. **Account** (GPU host, root): read the plan, then apply.
   ```
   sudo bash <staging>/resolve_mcp/setup_resolve_mcp_user.sh --mcp-key /tmp/resolve-mcp.pub --shell-key /tmp/resolve-shell.pub \
        --host-env <gate tree>/host.env --admin <admin> --from <docker-host-address>
   sudo bash <staging>/resolve_mcp/setup_resolve_mcp_user.sh ...same arguments... --apply
   ```
   Then run the verification commands it prints. Not sure of `<docker-host-address>`? Leave `--from` out, find the address in
   `journalctl -u ssh | grep 'Accepted publickey for resolve-mcp'` after the first test, and run this step again with it.
3. **Gate** (GPU host, as `<admin>`, no sudo): add the line the script printed, then restart the gate so that it reads it.
   `grep -q '^GATE_RESOLVE_UID=' <gate tree>/host.env || echo 'GATE_RESOLVE_UID=2901' >> <gate tree>/host.env`
   When the gate runs from a copy that also needs the current code, deploy it: `python3 -I <staging>/upkeep/upkeep.py plan deploy
   --from-dir <staging> --dest <gate tree> --no-mcp-dispatch`, read the plan, then `--apply --confirm <id>` (it restarts the gate by
   its rules, only when the gate's own files change, and not while a service runs). With no deploy, or one that does not restart it:
   `systemctl --user restart bridgeai-gate.service` while no service runs.
4. **Code and community server** (GPU host, as `<admin>`): run each of the first two without `--apply`, read it, then add `--apply`.
   ```
   bash <staging>/resolve_mcp/deploy_resolve_mcp.sh code --from-dir <staging>
   bash <staging>/resolve_mcp/deploy_resolve_mcp.sh community        # pip, a few minutes
   bash <staging>/resolve_mcp/deploy_resolve_mcp.sh status
   ```
5. **Host key** (Docker host): the GPU host's host key, written IN PLACE. `known_hosts` is a single-file bind mount: `mv`, `sed -i`
   and `ssh-keygen -R` replace the file, and the container keeps reading the old one.
   ```
   F=<aibridge>/hermes-ssh-keys/known_hosts; ls -i "$F"
   ssh-keyscan -t ed25519 <gpu-host> 2>/dev/null > /tmp/kh.new && ssh-keygen -lf /tmp/kh.new
   #   must equal, on the GPU host: ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
   { grep -v '^<gpu-host>[ ,]' "$F"; cat /tmp/kh.new; } > /tmp/kh.merged && cat /tmp/kh.merged > "$F"   # sudo tee "$F" < /tmp/kh.merged if root's
   ls -i "$F"   # the same inode as before
   ```
6. **Stack** (Docker host): set `RESOLVE_HOST_IP=<gpu-host>` and `RESOLVE_HOST_USER=resolve-mcp` in `<aibridge>/.env`. The stack's
   `config.yaml` needs the `mcp_servers` entries: `command: ssh`, with arguments that end in `resolve-host-mcp` and then `effectcraft`,
   `davinci` or `davinci-native`. With the stack asleep: `cd <aibridge> && ops/recreate_hermes.sh <operator stack>` (it refuses while
   the stack is awake).
7. **End-to-end test**, once the stack is up. Run from `<aibridge>` on the Docker host; each command runs inside the stack's container,
   so prefix it with `docker exec -i <brain container>`.
   ```
   python3 - ssh -o BatchMode=yes resolve-host-mcp effectcraft   < ops/resolve_host/mcp_probe.py   # initialize + tools/list
   python3 - ssh -o BatchMode=yes resolve-host-mcp davinci       < ops/resolve_host/mcp_probe.py   # + get_version (starts Resolve)
   python3 - ssh -o BatchMode=yes resolve-host-mcp davinci-native < ops/resolve_host/mcp_probe.py  # + "DaVinci Resolve Studio" (GetProductName)
   python3 - < ops/resolve_host/mcp_both_test.py      # both at once, one leaves, the other answers
   python3 - < ops/resolve_host/mcp_filter_test.py    # run_script_unsafe unlisted and refused, run_script refuses os
   ssh resolve-host 'mkdir -p ~/Videos/zz_mcp && ffmpeg -loglevel error -y -f lavfi -i testsrc2=size=1280x720:rate=24 -t 3 -pix_fmt yuv420p ~/input/zz_test.mp4'
   python3 - ssh -o BatchMode=yes resolve-host-mcp davinci < ops/resolve_host/mcp_render_flow.py      # one short render
   ```
   The render test needs two variables inside the container: add `-e RENDER_TEST_VIDEO=/home/resolve-mcp/input/zz_test.mp4
   -e RENDER_TEST_OUT=/home/resolve-mcp/Videos/zz_mcp` to its `docker exec`.
   While Resolve runs, on the GPU host (the token is read, never printed):
   `T=$(sed -n 's/^GATE_TOKEN=//p' <gate tree>/host.env); curl -s -H "Authorization: Bearer $T" http://127.0.0.1:8700/state | python3 -m json.tool | grep -E '"(blocked|running|leases|close)"'`
   must show `resolve` running with its lease and `blocked: null` (a `vr` here means the gate did not get `GATE_RESOLVE_UID`).
   Render once more from a clip that has sound: it must complete (the render above is video only).
   After the last client leaves and the idle close (`GATE_IDLE_RESOLVE`, 300 s): `pgrep -f '^/opt/resolve/bin/resolve( |$)'` and
   `pgrep -f '^Xvfb :99 '` print nothing, `/tmp/.X11-unix/X99` is gone, and the gate's `usage.jsonl` has the `resolve` run.
   Logs: `ssh resolve-host 'tail -n 50 ~/.local/state/davinci-resolve-mcp/server.log'`.

If the first Resolve start under the new account fails, check two things: under `-nogui` it must raise no dialog, and a fresh account's
Media Storage must take `~/Videos` (else try `--resolve-config-from`, see above). `venv/bin/python scripts/doctor.py`, in the community
server's folder, tells whether that Python can connect to Resolve.
