# sudo with least privilege on the Docker host and the GPU host

**Rule (operator decision, 2026-12-02).** Passwordless sudo only for the exact commands the automation uses (a timer, a service or a
script of this repository). Administration keeps the sudo group **with a password**. An agent session over ssh can not type a
password (`sudo -n` fails), which is the point: a confirmation never comes from the agent's side (SEC-POL-13), and agents get the
least privilege that works (SEC-POL-16).

A first install leaves `NOPASSWD: ALL` for the host accounts and often for the operator's own login account: every agent session is
then root without a question. This folder replaces that with what the automation really runs, measured from the hosts' own sudo
log and from the code.

Files:

| file | installed as | what |
|---|---|---|
| `sudoers.docker-host` | `/etc/sudoers.d/91-aibridge-min` (0440) | the Docker host account's three passwordless commands |
| `../../../gpu-host/sudo/sudoers.gpu-host` | `/etc/sudoers.d/91-gpu-host-min` (0440) | the GPU host account's passwordless commands (set `GPU_ACCOUNT`) |
| `../../../gpu-host/sudo/bridgeai_place_token.py` | `/usr/local/sbin/bridgeai-place-token` (root, 0755) | prints one place's gate token for `after_batch.py --place`, replacing `sudo cat` |
| `../../../gpu-host/sudo/place_token_selftest.py` | | offline test of the helper's checks (in `run_selftests.sh`) |
| `sudoers_check.sh` | | allow/deny matrix of both templates in a throwaway Debian 13 container (`visudo -c`, `sudo -l -U`) |

The operator's login account gets **no file**: it keeps the sudo group (`%sudo ALL=(ALL:ALL) ALL` of Debian's
`/etc/sudoers`), with its password. No automation of this repository needs it (measured below).

## How it was measured

- **The code**: every `sudo` in `aibridge/`, `gpu-host/` and the workers, with the account and host that runs it. Most are
  instructions printed for a person (`sudo apt update` in `upkeep.py` and `driver_watch.py`, `sudo bridgeai-place recreate` in
  `after_batch.py`'s advice, install scripts that must run as root) or stubs in selftests: not automation.
- **The hosts' sudo log**, read only: `journalctl _COMM=sudo --since 2026-11-25` (eight days), every `COMMAND=` grouped by account,
  target user and exact command line, and every `command not allowed` / `a password is required`. Each call was then matched to its
  caller: a repeated, fixed command line from a unit or a script of this repository is automation; a varying one typed during a
  session is not.

## What is allowed without a password

### Docker host, the host account (`sudoers.docker-host`)

| command (exact) | used by | evidence |
|---|---|---|
| `/usr/sbin/nft list ruleset` | `ops/after_batch.py` fw_barrier check (the script it runs on the host, line ~386); `ops/ingress_check.py` `CMDS["nft"]` (line 42) | sudo log: every after_batch pass since the account's 2026-12-01 narrowing |
| `/usr/local/sbin/aibridge-pinhole list` | `ops/ingress_check.py` `CMDS["pinholes"]` (line 41), run by `after_batch.py` `check_ingress` | sudo log: every after_batch pass |
| `/usr/bin/systemctl reset-failed docker-user-fw.service`, `/usr/bin/systemctl restart docker-user-fw.service` | `ops/provision_stack.sh` line 156 (reset-failed first: back-to-back restarts left the unit in start-limit-hit on 2026-12-01, where a restart alone fails) (a new stack whose nginx can not reach its waker) | the code; the sudo log shows the restart while it was allowed. Refused on the host today: the one-line file for it was removed with the blanket rule on 2026-12-01, so the script only warns |

`aibridge-pinhole` is the host's root-owned pinhole wrapper, installed by the host's administrator (not by this repository).

### GPU host, the account that runs the gate (`sudoers.gpu-host`)

| command (exact or regex) | used by | evidence |
|---|---|---|
| `/usr/bin/nvidia-smi ^-pl [0-9]{2,3}( -i [0-9])?$` | `gpu-host/gate/gate.py` power profiles (`sudo -n /usr/bin/nvidia-smi -pl W`, `-i N` only on a multi-GPU host) | sudo log: repeated every day of the measure, as the profiles change (`-pl 100`, `-pl 130`, `-pl 200`) |
| `/usr/bin/systemctl suspend`, `/usr/bin/systemctl poweroff` | `gpu-host/gate/host_control.py` `POWER` (the gate's `/host/power`); the hub's reservation agent on the host (`POWER_CMDS`, `sudo -n systemctl ...`, resolved through `secure_path`) | the code; the sudo log shows `systemctl suspend` |
| `/usr/local/sbin/gpu-host-sleep-mark 3 build-places`, `... off` | `gpu-host/places/build-places.sh` (start and end of a build) | the code. It never ran: the script looked the mark up with `command -v`, and `/usr/local/sbin` is not in a normal account's `PATH`; it now uses the absolute path |
| `/usr/local/sbin/bridgeai-place-token ^[a-z][a-z0-9]{1,11}$` | `aibridge/ops/after_batch.py --place NAME` (`PLACE_SCRIPT`, over ssh from the build machine) | sudo log: `cat PLACES_ROOT/NAME/.gate.token` for each place checked; the helper replaces it (a `cat` rule would read any file) |

## Measured and not allowed (they need the password from now on, or no sudo at all)

| measured | account | why it is not passwordless | instead |
|---|---|---|---|
| `aibridge-pinhole add\|del ...` | Docker host account | agent sessions opening and closing firewall holes (no script of the repo calls it): a firewall change is administration | the operator, from the operator account: `sudo /usr/local/sbin/aibridge-pinhole add\|del ...` (password) |
| `journalctl -u docker-user-fw.service --no-pager -n 100`, `journalctl -t <sleep-script> --no-pager ...` | Docker host account | diagnostics and a finished measurement, no automation | the operator reads them, or the account joins `systemd-journal` (an operator decision) |
| `iptables -S/-L ...`, `nft list chain/table ...` | both | diagnostics; `nft list ruleset` covers what the checks read | none needed (GPU host: the operator with the password) |
| `cat/tail/awk/grep/python3 -` on stack files (`state.db`, logs, `.gateway-log.jsonl`, `.model-eval.jsonl`, `config.yaml`), `md5sum gateways.json`, `git -C ... status` | Docker host account | interactive reviews; nothing tried them since the 2026-12-01 narrowing | the stack's container (`docker exec`), or a throwaway container as the agent's uid, as the checks already do |
| `python3 -`, `bash -s`, `bash -c`, `sh -c`, `tee`, `install`, `cp`, `sed -i` on `/etc` or `/usr/local/sbin` | all three | root-equivalent; installing and editing system files is administration | the operator, with the password |
| `docker ...` through sudo | operator account, GPU host account | both accounts are in the docker group already | plain `docker` (or the host account) |
| `systemctl --user ...` / `journalctl --user` as the host account (`sudo -u`) | operator account | | ssh as the host account |
| `bridgeai-place start\|stop\|recreate\|gate-token\|notices\|mem\|hold ...`, `place.py ...` | GPU host account | operator actions on a person's place; no automation (the gate drives places through Docker) | the operator, with the password |
| `gpu-host-sleep-mark N REASON` other than the build's | GPU host account | keep-awake marks set by sessions | the gate's maintenance/bench mode over HTTP, or the operator |
| `gpu_host_sleep.sh --now`, the Docker host's sleep script `--now` | both | diagnostics | the operator |
| `journalctl -t gpu-host-sleep`, `journalctl -t systemd-sleep` (`energy_report.py` ran `sudo -n python3 -`) | GPU host account | `sudo python3 -` is root | the account joins `systemd-journal`; `energy_report.py` now reads without sudo |
| `nvidia-smi -pl W` | Docker host account | that host has no GPU any more | removed |
| `rtcwake`, `ethtool -s`, `tee /proc/acpi/wakeup`, `systemd-run ... systemctl suspend`, `mount`, `btrfs`, `apt-get` | all three | wake tests, disks, packages: administration | the operator, with the password |
| `sudo -n true` | all three | a probe ("do I have sudo?") | it now fails, as it should |

Two earlier helpers of this branch are gone: a stack-file reader (no measured need since the narrowing) and a pinhole editor
(the host's own `aibridge-pinhole`, installed 2026-12-01, does that job).

## What stays root-equivalent (be honest about it)

- **The `docker` group** of the Docker host account and of the GPU host's account: `docker run -v /:/host ...` is root. This change
  does not touch it; the next step is a socket proxy with only the calls the waker and the gate use, or rootless Docker.
- **The operator's sudo group with a password**: full root, on purpose, but only with a password typed by a person.
- Nothing in the two templates is root-equivalent by itself. What each line can still do: read the loaded firewall and the pinhole
  list; restart the firewall from root's own config; set a power cap; suspend or power off the GPU host (availability, not privilege);
  keep the GPU host awake 3 h or drop that mark; print one place's gate token.
- Rules a first install often has and that are root-equivalent or close: `ALL`, `/usr/bin/python3 *`, `/usr/bin/bash`, `tee *`,
  `cat *` (reads any file), `journalctl` without `--no-pager` (a pager shell), `iptables *` (`--modprobe`), `nvidia-smi -pl *`
  (`-f FILE` writes a file), `smartctl` without arguments (it can change disk settings), any script the account can write, a wrapper
  with no arguments in its rule (any arguments are then allowed).

## What changes for people and agents once it is installed

- Agent sessions working as the operator's account stop at every `sudo` (`a password is required`). Commands for root are handed to
  the operator, who runs them in a terminal. A script that calls sudo needs a TTY for the password (`ssh -t`).
- On the Docker host, opening or closing a pinhole goes through the operator (above). `provision_stack.sh` can restart the firewall
  again by itself.
- On the GPU host, `after_batch.py --place` needs `bridgeai-place-token` installed (step 2): before that it fails with "install
  bridgeai-place-token". `energy_report.py` needs the account in `systemd-journal` (step 2). `build-places.sh` keeps the host awake
  during a build for the first time. `bridgeai-place` and `place.py` need the password.
- Watch the sudo log for a day after each host (step 9): anything refused is either a missing narrow rule (add it here, with the code
  that runs it) or a habit to drop.

## Installing it (per host, the operator, as root, in a quiet window)

`ACCOUNT` is the host account (`aibridge` on the Docker host; the gate's account on the GPU host), `OPERATOR` the operator's login
account, `FILE` the template copied to the host (`scp` it to the operator's home). Do one host, finish it, then the other. On a GPU host
where the gate's account is also the operator's login, it is one account: passwordless for the template's commands, the password
for everything else (check it as both below).

0. **Keep the host awake** for the whole procedure with the host's maintenance mark, and remove the mark at the end.
1. **A way back.** In a SECOND terminal open a root shell now, while sudo still works without a password: `sudo -i`. Keep it open
   until step 8. Check the other routes: `passwd -S root` (P = root has a password, for the console or `su -`) and
   `passwd -S OPERATOR`. If the operator account shows `L` (locked, no password) it would lose sudo entirely: set one first
   (`passwd OPERATOR` as root) and prove it from a NEW ssh session: `sudo -k; sudo -v` asks and accepts it. Before setting it:
   `sshd -T | grep -E 'passwordauthentication|kbdinteractive'` should say `no` (with `yes` the account starts accepting ssh logins
   by password; keys keep working either way), and `id OPERATOR` must list the `sudo` group, or removing its file in step 6
   leaves it with no sudo even with a password.
2. **Helpers and groups** (GPU host only). First `sudo --version`: it must be 1.9.10 or newer. An older sudo (1.9.9 on Ubuntu
   22.04) takes the `^...$` rules as plain text: no syntax error, `visudo -cf` passes, they never match, and the gate's power cap
   stops in silence. The check list's `sudo -n -l /usr/bin/nvidia-smi -pl 130` is the test that catches it.
   `install -o root -g root -m 0755 gpu-host/sudo/bridgeai_place_token.py /usr/local/sbin/bridgeai-place-token` and
   `usermod -aG systemd-journal ACCOUNT` (a new ssh session picks the group up). `ls -ld /usr/local/sbin /usr/local/sbin/bridgeai-place-token`:
   root's, not group- or other-writable.
3. **Backup** (root shell): `TS=$(date +%Y%m%d-%H%M%S); cp -a /etc/sudoers.d /root/sudoers.d.bak-$TS; ls -l /root/sudoers.d.bak-$TS`
4. **Timed automatic rollback**: in 10 minutes the backup comes back by itself unless cancelled in step 8:

   ```
   systemd-run --unit=sudoers-rollback --on-active=10min /bin/sh -c \
     "rm -f /etc/sudoers.d/* && cp -a /root/sudoers.d.bak-$TS/. /etc/sudoers.d/ && visudo -c"
   systemctl list-timers sudoers-rollback.timer
   ```
5. **Install the new file.** GPU host first: `sed -i 's/^User_Alias GPU_ACCOUNT = CHANGE_ME$/User_Alias GPU_ACCOUNT = ACCOUNT/' FILE`.
   Then `visudo -cf FILE && install -o root -g root -m 0440 FILE /etc/sudoers.d/91-aibridge-min && visudo -c`
   (`91-gpu-host-min` on the GPU host; no `.` or `~` in the name, `@includedir` skips those). On the Docker host this replaces
   the file of the same name installed on 2026-12-01.
6. **Remove the blanket rules** (the backup holds them): `grep -l 'NOPASSWD: *ALL' /etc/sudoers.d/*` lists them (the host account's
   on the GPU host, the operator's on both); `rm` each one, then `visudo -c`. Keep the files of other services (monitoring and so
   on) as they are.
7. **Check list**, each from a NEW ssh session (not the root shell). `sudo -n -l CMD` prints the command when allowed and runs
   nothing.
   - The host account, Docker host:
     `sudo -n -l` lists exactly the lines of `91-aibridge-min` (`nft list ruleset`, `aibridge-pinhole list`, `systemctl reset-failed`
     and `systemctl restart docker-user-fw.service`) plus the host's own sleep-reasons rule (`aibridge-motivos-dormir`, its own file:
     it stays; never remove it to make this list match);
     `sudo -n /usr/sbin/nft list ruleset >/dev/null && echo ok`; `sudo -n /usr/local/sbin/aibridge-pinhole list >/dev/null && echo ok`;
     `sudo -n -l /usr/bin/systemctl restart docker-user-fw.service`;
     refused: `sudo -n -l /usr/local/sbin/aibridge-pinhole add x`, `sudo -n true`.
   - The host account, GPU host:
     `sudo -n -l` lists the four aliases; `sudo -n -l /usr/bin/nvidia-smi -pl 130`; `sudo -n -l /usr/bin/systemctl suspend`;
     `sudo -n -l /usr/local/sbin/gpu-host-sleep-mark 3 build-places`; `sudo -n /usr/local/sbin/bridgeai-place-token NAME >/dev/null && echo ok`
     (never print the token); `journalctl -t systemd-sleep -n 1 --no-pager >/dev/null && echo journal-ok` (no sudo);
     refused: `sudo -n true`, `sudo -n -l /usr/bin/cat /etc/shadow`, `sudo -n -l /usr/local/sbin/bridgeai-place start NAME`.
     The gate keeps setting its power cap: `journalctl --user -u bridgeai-gate -n 50 --no-pager | grep -i sudo` shows no new failure
     after the next profile change.
   - The operator account (both hosts): `sudo -k; sudo -n true` fails with "a password is required"; `sudo -v` asks and accepts the
     password; `sudo -l` shows no `NOPASSWD`.
   - From the build machine: `python3 aibridge/ops/after_batch.py` (Docker host: `fw_barrier` and `ingress.*` pass; GPU host: its
     checks pass), and on the GPU host `--place NAME` for a place nobody is using.
8. **Keep it**: `systemctl stop sudoers-rollback.timer` (the rollback is cancelled), `systemctl list-timers 'sudoers-rollback*'`
   shows nothing. Only now close the root shell. Remove the maintenance mark of step 0.
9. **Watch for a day**: `journalctl _COMM=sudo --since -1d --no-pager | grep -E 'command not allowed|a password is required'`.

**Rollback** at any time (the root shell, the console, or `su -` with root's password):
`rm -f /etc/sudoers.d/* && cp -a /root/sudoers.d.bak-$TS/. /etc/sudoers.d/ && visudo -c` (the same command the timer runs;
`ls -d /root/sudoers.d.bak-*` finds the backup when `$TS` is gone). If a file breaks parsing, sudo refuses EVERY rule, including
the operator's: that is why step 5 checks with `visudo -cf` first, and why the root shell and the timer stay until step 8.

## The helper in short

`bridgeai-place-token NAME`: NAME as `place.py` allows it (`[a-z][a-z0-9]{1,11}`); `PLACES_ROOT` from root's
`/etc/default/bridgeai-places` or the default; every path component opened without following links; the token file must be root's,
0600, regular, with one link. Its test overrides work only when it does not run as root.
