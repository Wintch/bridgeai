# NVIDIA driver on a Linux machine: scripts, skill, tests

Changing the NVIDIA driver of one machine with a way back. For a person's own computer or server running Debian; the
operator's GPU host with the gate has its own procedure (`gpu-host/upkeep/`, skill `host-upkeep`).

## What is where

| piece | where |
|---|---|
| the bot's rules (versions, newest or stable, Rust drivers) | `SKILL_nvidia_driver.md`, in the image as `devops/nvidia-driver`, pack `sysadmin` |
| the scripts the person runs | `skill_scripts/nvidia-driver/`, shipped as the skill's `scripts/` |
| offline test of the scripts (stand-in commands) | `nvidia_driver_scripts_selftest.py`, part of `ops/run_selftests.sh` |
| real run in a throwaway container | `ops/nvidia_container_test.sh <installer.run>`, by hand |
| the subagent for driver work (Claude Code) | `.claude/agents/nvidia-driver.md` |

## One driver per machine

The kernel module and its libraries belong to the host. A GPU container brings no driver: the NVIDIA Container Toolkit
mounts the host's libraries into it. So a driver change is a change for every container on that machine at once: restart
them and test them after it, and keep their CUDA no newer than what the driver supports.

## Using the scripts

With the distribution's package (a newer point release, or a suite such as backports that is already a source):

```
./20-apt-update.sh [SUITE]          # root; what would change; installs nothing
./10-backup.sh                      # root; saves the installed packages
./20-apt-update.sh [SUITE] --yes    # root; restart after
./30-verify.sh                      # your user
./90-rollback.sh                    # root, if needed; the saved packages again, offline
```

With NVIDIA's installer, download `NVIDIA-Linux-x86_64-<version>.run` from NVIDIA, then:

```
./00-preflight.sh NVIDIA-Linux-x86_64-<version>.run      # your user; changes nothing; builds the module in a temporary folder
./10-backup.sh                                           # root; saves the distribution's packages in /var/backups/nvidia-driver
./20-install.sh NVIDIA-Linux-x86_64-<version>.run --yes  # root, text console; ends the desktop session; restart after
./30-verify.sh                                           # your user
./90-rollback.sh                                         # root, text console; back to the distribution's driver, offline; restart after
```

What stops them before anything changes. Both ways: a newer kernel installed but not running; a damaged or missing backup. The
`.run` way: a card the installer does not list, or a module type that card cannot use (read from the installer's own
`supported-gpus.json`); a module that does not build; apt wanting to remove or install anything besides the driver's removal; a
terminal window inside the desktop that is about to stop (SSH and the text console are fine). The package way: apt wanting to
remove or upgrade a package that is not saved, or to bring another kernel; no headers for the running kernel; another driver
branch (no list of cards to check against: `NVIDIA_NEW_BRANCH=1` after checking).

A backup that fails leaves the previous one as it was, and after an update that built no module a new backup does not replace
it. The same state shows after your own package upgrade followed by a kernel with no module: install the headers for that
kernel, or, to give up the saved version on purpose, `NVIDIA_REPLACE_BACKUP=1 ./10-backup.sh` (the replaced one stays in `previous/`). After the removal, the
dependencies that stay are marked manual so a routine `apt autoremove` cannot take them, and the way back marks them automatic
again. The way back ends in "ROLLBACK DONE" only with every package installed and the old module built for the running kernel.

Settings (environment): `NVIDIA_MODULE=open` for Turing or newer (some new cards work with nothing else), `NVIDIA_QUIET_UNITS` for other services that hold the card,
`NVIDIA_BK` for another backup folder, `NVIDIA_ANY_KERNEL=1` to go on with a newer kernel pending, `NVIDIA_TEST_IMAGE` for the container check. Log: `/var/log/nvidia-driver-switch.log`.

Limits: Debian only; the starting point must be the distribution's `nvidia-driver` package (moving from one `.run` to
another is not covered); the `.run` installer has no dry run, so a new reason to refuse can still appear after the old driver
is removed, which is what the way back is for.

## What was really run

- 2026-12-10, a desktop with a Pascal GeForce, Debian 13, kernel 6.12.121: Debian 550.163.01 replaced by 580.196.11 with the
  first, machine-specific version of these scripts. Install and restart: about 6.5 minutes. `nvidia-smi`, Wayland modesetting,
  Vulkan and a container with the GPU were checked; a video editor that refused 550 started with CUDA, NVDEC and NVENC.
- The same day, before it worked: four failed tries and two rollbacks. The causes are now checks or flags in the scripts:
  the card still busy 3 s after stopping the desktop; Debian's marker aborting the silent installer; Debian's `pre-install`
  hook killing it; a rollback that downloaded the packages although they were saved, and marked them all as manual.
- A rollback of the first version took about 6 minutes, most of it DKMS building for four kernels. The one-kernel override
  came after: see the container test for what it covers.

- 2026-12-10, these scripts in a throwaway container (`ops/nvidia_container_test.sh`, the host's 6.12 kernel): Debian's
  550.163.01 installed, backed up, replaced by 580.196.11 (DKMS build; the module is not loaded there), an
  `apt autoremove`, then the way back twice with the network disconnected. Everything passed except the verify script's
  DKMS line: reading `dkms status` through `| grep -q` under `pipefail` could report a failure that was not there, in the
  rollback too. Fixed, with a test that fails without the fix. Run again after the fix: every check passed.

- 2026-12-10, a Debian 13 VM with a GTX 1660 SUPER passed through, 580.178.04: running the `.run` again over a `.run`
  install (to change to the `open` module) deleted `libEGL.so.1`, `libGL.so` and `libGLX.so`, which the first run had
  installed itself. CUDA and NVENC kept working and Vulkan saw only the CPU. `--install-libglvnd` avoids it; on a normal
  Debian these libraries come from packages (`20-install.sh` installs `libglvnd-dev` first). `30-verify.sh` checks them.

- `20-apt-update.sh` (the distribution's package) was added after the guest bot, with no script for that path, wrote its own
  `apt` commands, and one of them would have named packages that are not installed.
  In the same container, with trixie-backports added: 550.163.01-2 updated to 550.163.01-4~bpo13+1 (DKMS build, module not
  loaded) and brought back with the network disconnected. Not run on a real machine.

## Not tried

Suspend and wake, Steam and VR after the change; the `open` module on a real machine (only in that VM); a card other than Pascal; Ubuntu or another distribution;
the rollback of these scripts on a real machine (only in the container).

## Rust drivers

Nova (in the kernel, cards with a GSP processor) and `nvdriver` (third party, experimental) are described in the skill, with the
source and the date they were read. Neither is part of these scripts, and neither has been run here.
