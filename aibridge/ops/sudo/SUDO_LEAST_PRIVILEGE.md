# sudo with least privilege on the Docker host and the GPU host

A first install leaves `NOPASSWD: ALL` for the host account (`aibridge` on the Docker host, the gate's account on a GPU host) and
often for the operator's own login account. That makes every agent session over ssh root without a question. This folder replaces
it with what the automation really uses, measured from the hosts' own sudo log (`journalctl _COMM=sudo`, 10 days), plus two
small root-owned helpers for the reads that used to need a root shell.

Files:

| file | installed as | what |
|---|---|---|
| `sudoers.docker-host` | `/etc/sudoers.d/91-aibridge-limited` (0440) | the Docker host account's rules |
| `../../../gpu-host/sudo/sudoers.gpu-host` | `/etc/sudoers.d/91-gpu-host-limited` (0440) | the GPU host account's rules (set `GPU_ACCOUNT`) |
| `aibridge_readstack.py` | `/usr/local/sbin/aibridge-readstack` (root, 0755) | reads ONE whitelisted stack file read-only (state.db by SQL on a private copy, logs, jsonl), secrets masked |
| `aibridge_fw_pinhole.py` | `/usr/local/sbin/aibridge-fw-pinhole` (root, 0755) | lists, checks and edits the pinholes of `/etc/default/aibridge-fw` atomically, with rollback |
| `../../../gpu-host/sudo/bridgeai_place_token.py` | `/usr/local/sbin/bridgeai-place-token` (root, 0755) | prints one place's gate token for `after_batch.py --place` |
| `sudo_selftest.py`, `../../../gpu-host/sudo/place_token_selftest.py` | | offline tests of the helpers' checks (in `run_selftests.sh`) |
| `sudoers_check.sh` | | allow/deny matrix of both templates in a throwaway Debian 13 container (`visudo -c`, `sudo -l -U`) |

## What uses sudo, and what happens to it

"Automation" = a timer, a service or a script of this repo; "interactive" = an operator or an agent session typing it.

| command | why | who | decision |
|---|---|---|---|
| `systemctl restart docker-user-fw.service` | a new stack's gateway pinhole (`provision_stack.sh`) | automation, Docker host account | **keep**, exact arguments |
| `nvidia-smi -pl W` | the gate's power profiles, `gpu_power.sh`, benches | automation, gate account | **keep**, `^-pl [0-9]{2,3}( -i [0-9])?$` |
| `systemctl suspend` / `poweroff` | `gate/host_control.py`, the reservation agent | automation, gate account | **keep**, exact (now called by absolute path) |
| `gpu-host-sleep-mark N reason` / `off` | `places/build-places.sh` keeps the host awake while it builds | automation, gate account | **keep**, 1-24 h and a one-word reason |
| `cat PLACES_ROOT/NAME/.gate.token` | `after_batch.py --place NAME` | automation from the operator's machine | **replace** by `bridgeai-place-token NAME` |
| `python3 -` reading `journalctl -t systemd-sleep` | `energy_report.py` | automation from the operator's machine | **remove**: the account joins `systemd-journal`; the script runs without sudo |
| `cat/tail/awk/grep/python3 -` on `persist/state.db`, `logs/*.log`, `.gateway-log.jsonl`, `.model-eval.jsonl`, `config.yaml` | diagnostics, reviews | interactive | **replace** by `aibridge-readstack STACK FILE [--tail N\|--sql ...]`; filtering is done after, unprivileged |
| `iptables -S [DOCKER-USER]`, `iptables -L DOCKER-USER -v -n -x`, `nft list ruleset` | firewall diagnostics | interactive | **keep**, exact arguments (an iptables `--modprobe=PROGRAM` would run a program as root) |
| edit `/etc/default/aibridge-fw` with `python3 -`/`tee`/`sed` | add a stack's pinhole | interactive | **replace** by `aibridge-fw-pinhole add-guest\|rm-guest\|add-host\|rm-host`, **with the operator's password**; `list` and `check` without |
| `journalctl` for system units | diagnostics | interactive | **remove**: `systemd-journal` group (no sudo; `sudo journalctl` opened a pager as root) |
| `docker ...` with sudo | diagnostics | interactive | **remove**: the host account is in the `docker` group; the operator account uses the host account for Docker work |
| host-specific root scripts (sleep verdict `--now`, egress status) | diagnostics | interactive | site extras in the template, exact arguments; a script that writes into a folder the host account owns is **not** given sudo (a symlink there makes root overwrite any file): run it as the host account |
| `install ... /usr/local/sbin/...`, `tee /etc/...`, `systemctl daemon-reload`, `apt`, `place.py create/recreate`, `mount`, `ethtool -s`, `rtcwake`, `tee /proc/acpi/wakeup` | installing and administering | interactive | **needs the password** (the operator's sudo group) |
| `python3 -` / `bash -s` / `bash -c` as root, `sudo python3 SCRIPT` from the host account's folder | anything | interactive | **gone**: root-equivalent; a script in a folder the host account can write is root for whoever writes it |
| `sudo -u HOSTACCOUNT systemctl --user ...` from the operator account | the host account's timers | interactive | **remove**: ssh as the host account instead |

The GPU host's `place.py start|stop|status NAME` (no options) is an optional line in the template, commented out: no automation
needs it (the gate drives places through Docker), so it is the operator's decision.

## What stays root-equivalent (be honest about it)

- **The `docker` group** of the Docker host account and of the GPU host's gate account: `docker run -v /:/host ...` is root. This
  change does not touch it. It is logged (the auditd watch on the Docker socket) and is the next step (a socket proxy with only
  the calls the waker and the gate use, or rootless Docker): see the open item for the gate's account.
- **The operator's sudo group with a password**: full root, on purpose, but only with the password typed by a person. An agent
  session can not answer the prompt (`sudo -n` fails), which is the point (SEC-POL-13: a confirmation never comes from the
  agent's side).
- Nothing in the two templates is root-equivalent by itself. What each line can still do: restart the firewall from its
  root-owned config; set a power cap; suspend or power off the host (availability, not privilege); keep the host awake 24 h at
  most; print one place's gate token; read whitelisted stack files (personal data: the privacy rules on reviews still apply,
  counts and structure first).
- Rules a first install often has and that are root-equivalent or close: `ALL`, `/usr/bin/python3 *`, `/usr/bin/bash`, `tee *`,
  `cat *` (reads any file), `journalctl` without `--no-pager` (a pager shell), `iptables *` (`--modprobe`), `nvidia-smi -pl *`
  (`-f FILE` writes a file), `smartctl` without arguments (it can change disk settings), any script the account can write.

## Applying it (per host, the operator, in a quiet window)

Before anything: the host must not sleep in the middle (set the maintenance mark), and there must be a way back to root that does
not depend on the rules being changed.

1. **A way back.** Keep a root shell open in a second terminal for the whole procedure (`sudo -i` now, while it still works) and
   check the console route: root has a password, or the operator account has one. A locked operator account
   (`passwd -S NAME` shows `L`) with `NOPASSWD: ALL` removed has no sudo at all: set its password first (`passwd NAME` as root)
   and prove it in a NEW session: `sudo -k; sudo -v` must ask and accept it.
2. **Helpers and groups** (as root):
   `install -o root -g root -m 0755 aibridge/ops/sudo/aibridge_readstack.py /usr/local/sbin/aibridge-readstack` (and
   `aibridge_fw_pinhole.py`, or `gpu-host/sudo/bridgeai_place_token.py` on the GPU host);
   `usermod -aG systemd-journal ACCOUNT` (a new ssh session picks it up; a user service needs its manager restarted, or the next
   boot). Check `/usr/local/sbin` and the helpers are root's and not group/other-writable (`ls -ld /usr/local/sbin`).
3. **The new file, beside the old one.** Copy the template (on the GPU host, set `GPU_ACCOUNT`), then
   `visudo -cf FILE && install -o root -g root -m 0440 FILE /etc/sudoers.d/91-aibridge-limited`, `visudo -c`
   (`91-gpu-host-limited` on the GPU host; no `.` or `~` in the name, `@includedir` skips those).
4. **Test each needed call before removing ALL.** As root: `sudo -l -U ACCOUNT /usr/bin/systemctl restart docker-user-fw.service`
   (prints the command when allowed), and the same for every "keep" row; run the helpers once
   (`sudo -u ACCOUNT sudo -n /usr/local/sbin/aibridge-readstack --list`). While `ALL` is still there a refusal can not be seen; the
   matrix of refusals is proven by `sudoers_check.sh` in a container, and again after step 5.
5. **Remove the blanket rule.** Move it out of the folder, do not delete it: `mkdir -p /root/sudoers-prev && mv
   /etc/sudoers.d/90-aibridge /root/sudoers-prev/` (and the now-merged one-line files for the firewall restart and the power
   cap), `visudo -c`. From a NEW session of the account: `sudo -n -l` lists only the new rules; `sudo -n true` fails;
   `sudo -n /usr/bin/systemctl restart docker-user-fw.service` works. Then the operator account's `NOPASSWD: ALL` file, the same
   way, only after step 1's password check.
6. **Watch for a day.** `journalctl _COMM=sudo --since -1d | grep -E 'command not allowed|a password is required'` shows what
   something still tried; each one is either a missing narrow rule (add it here, with its reason) or a habit to drop.

**Rollback** (from the root shell kept open, the console, or `su -` with root's password):
`mv /root/sudoers-prev/90-aibridge /etc/sudoers.d/ && visudo -c`. If the new file breaks parsing (`visudo -c` fails) sudo refuses
EVERY rule, including the operator's: that is why step 3 checks with `visudo -cf` before installing, and why the root shell stays
open until step 5 is verified.

## The helpers in short

- `aibridge-readstack STACK FILE [--tail N|--head N|--sha256|--stat|--tables|--sql 'SELECT ...']`, `--list`. STACK is a folder
  under `stacks/` or `main` (the first stack's `hermes-config` + `user1-workdir`). Only the whitelisted files; never `.env`,
  `auth.json`, credentials or keys. Every path component is opened without following links from `/`, the file must be regular
  with one link (the stack folders belong to the host account, which could otherwise plant a link to any file). A database is
  copied with its `-wal` from the open descriptors into a private temp folder, and the one statement runs with `query_only` and an
  authorizer that allows only reading (no ATTACH, which would create files as root; no PRAGMA; no VACUUM INTO), 30 s at most.
  Files on an NFS export with root_squash can not be read by root at all: the helper says so; read them in the stack's container.
- `aibridge-fw-pinhole list|check|add-guest SUBNET IP PORT COMMENT|rm-guest SUBNET IP PORT|add-host SUBNET PORT COMMENT|rm-host SUBNET PORT [--no-apply]`.
  The config file is sourced by bash as root, so the helper writes only lines it built from validated parts: the source is a
  stack subnet inside 172.28.0.0/16, the destination one private address outside it, a port, a comment from a small character
  set. Atomic write with the same mode, the previous file kept as `.prev`, `bash -n` before the rename, then the firewall restart;
  if the firewall refuses, the previous file goes back and the firewall is restarted again. One `GUEST_PINHOLES=(` block and one
  `HOST_PINHOLES=(` block are edited; a `+=` elsewhere is not seen (keep one block per array).
- `bridgeai-place-token NAME`: NAME as `place.py` allows it, the token file must be root's, 0600, regular, one link.

All three honour their test overrides (paths, the apply command) only when they do not run as root.
