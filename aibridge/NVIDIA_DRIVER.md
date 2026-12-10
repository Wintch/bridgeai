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

Download `NVIDIA-Linux-x86_64-<version>.run` from NVIDIA, then:

```
./00-preflight.sh NVIDIA-Linux-x86_64-<version>.run      # your user; changes nothing; builds the module in a temporary folder
./10-backup.sh                                           # root; saves the distribution's packages in /var/backups/nvidia-driver
./20-install.sh NVIDIA-Linux-x86_64-<version>.run --yes  # root, text console; ends the desktop session; restart after
./30-verify.sh                                           # your user
./90-rollback.sh                                         # root; back to the distribution's driver, offline; restart after
```

Settings (environment): `NVIDIA_MODULE=open` for Turing or newer, `NVIDIA_QUIET_UNITS` for other services that hold the card,
`NVIDIA_BK` for another backup folder, `NVIDIA_TEST_IMAGE` for the container check. Log: `/var/log/nvidia-driver-switch.log`.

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

## Not tried

Suspend and wake, Steam and VR after the change; the `open` module; a card other than Pascal; Ubuntu or another distribution;
the rollback of these scripts on a real machine (only in the container).

## Rust drivers

Nova (in the kernel, cards with a GSP processor) and `nvdriver` (third party, experimental) are described in the skill, with the
source and the date they were read. Neither is part of these scripts, and neither has been run here.
