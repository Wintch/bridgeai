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

## What has been verified

- **One real desktop** (a Pascal GeForce, Debian 13, kernel 6.12): Debian's 550 driver replaced by NVIDIA's 580 `.run` with an earlier,
  machine-specific version of these scripts; install and restart took about 6.5 minutes. `nvidia-smi`, Wayland modesetting, Vulkan, a
  container with the GPU, CUDA, NVDEC and NVENC worked afterwards. What can stop such an install is now a check or a flag in the scripts:
  the card still busy a few seconds after the desktop stops, Debian's marker or its `pre-install` hook aborting the silent installer, and a
  way back that must not download anything or mark the restored packages as manual.
- **These scripts in a throwaway container** (`ops/nvidia_container_test.sh`, a 6.12 host kernel): Debian's 550 installed, backed up,
  replaced by a 580 `.run` (DKMS build; the module is not loaded there), an `apt autoremove`, then the way back twice with the network
  disconnected. Every check passed.
- **The package path** (`20-apt-update.sh`), in the same container with trixie-backports added: 550 updated to the backports build (DKMS
  build, module not loaded) and brought back with the network disconnected. Not run on a real machine.
- **Running the `.run` again over a `.run` install** (Debian 13 VM, a GTX 1660 SUPER passed through, 580, to change to the `open` module)
  deletes the `libEGL.so.1`, `libGL.so` and `libGLX.so` that the first run had installed itself: CUDA and NVENC keep working and Vulkan
  sees only the CPU. `--install-libglvnd` avoids it; on a normal Debian these libraries come from packages (`20-install.sh` installs
  `libglvnd-dev` first) and `30-verify.sh` checks them.

To be quick, `90-rollback.sh` builds the old module only for the running (and newest) kernel; `./90-rollback.sh --other-kernels` builds it
for the older kernels later, with the desktop back.

## Not tried

Suspend and wake, Steam and VR after the change; the `open` module on a real machine (only in a VM); a card other than Pascal on real hardware;
Ubuntu or another distribution; the way back of these scripts on a real machine (only in the container).

## Rust drivers

Nova (in the kernel, cards with a GSP processor) and `nvdriver` (third party, experimental) are described in the skill, with the
source and the date they were read. Neither is part of these scripts, and neither has been run here.
