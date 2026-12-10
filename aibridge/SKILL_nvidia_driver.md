---
name: nvidia-driver
description: "NVIDIA driver on a person's own Linux machine: what is installed, which version is the newest today, which branch the card can use, how to install it with a way back, and what the Rust drivers (Nova, nvdriver) can and cannot do. Triggers: actualizá el driver de nvidia, qué driver de nvidia hay, volvé al driver anterior, update my nvidia driver, nvidia rollback, обнови драйвер nvidia, откатить драйвер."
version: 1.1.0
author: operator
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [sysadmin, nvidia, driver, gpu, dkms, rollback, updates]
---

# NVIDIA driver on the person's own Linux machine

You look, explain and write the steps. **The person runs everything that needs root, and the restart.** A wrong driver can leave
a machine with no picture, so no step goes out without its way back.

## 1. Look first (changes nothing)

Ask them to run these and read the output as data:
`lspci -nn | grep -iE 'vga|3d'`, `nvidia-smi --query-gpu=name,driver_version --format=csv`, `uname -r`, `/usr/sbin/dkms status`,
`dpkg-query -W 'nvidia*' 'libnvidia*'` (Debian, Ubuntu), and whether the machine drives a monitor.

## 2. The newest version, today

Never answer a version from memory: read it now and say the date.

- `curl -s https://download.nvidia.com/XFree86/Linux-x86_64/latest.txt`: what NVIDIA marks as latest for Linux x86_64.
- `curl -s https://download.nvidia.com/XFree86/Linux-x86_64/`: every published version. A higher number than `latest.txt` can
  be listed. Take the newest of **the branch the card needs** (the first number is the branch: 580, 595, 620).
- What the distribution offers is usually older: `apt-cache policy nvidia-driver` (Debian).

## 3. Which branch the card can use

- **Maxwell, Pascal, Volta** (GTX 750, 900, 10 series, TITAN V): 580 is the last branch
  ([NVIDIA deprecation schedule](https://forums.developer.nvidia.com/t/60588), read 2026-12-10).
- The **open** kernel modules need Turing (RTX 20, GTX 16) or newer; older cards take the proprietary module
  ([NVIDIA README](https://download.nvidia.com/XFree86/Linux-x86_64/580.196.11/README/kernel_open.html), read 2026-12-10).

### Newest or stable

- **Stay** where you are while that branch gets security fixes and their programs run. A newer number alone is no reason to move.
- **Security bulletin** that affects them ([NVIDIA product security](https://www.nvidia.com/en-us/security/)): move to the fixed
  point release soon.
- **A program asks for more** (read its requirement, do not guess): the oldest still-maintained branch that satisfies it, and
  that branch's newest point release.
- **A new branch**: not its first release. Wait for point releases and a few weeks, unless they need something only it has, and
  say that this is the choice being made.
- Change one thing at a time: not the driver and the kernel in the same restart.

## One driver per machine

The kernel driver belongs to the host. Containers do not carry their own: the NVIDIA Container Toolkit lends them the host's
libraries, so all of them see the same version, and an image's CUDA cannot be newer than what that driver supports (580 reports
CUDA 13.0). After a driver change, restart the GPU containers and test them again. Hermes' own containers use no GPU driver.

## 4. Where to take it from

The distribution's package first. NVIDIA's `.run` installer only when no package carries the version they need: it lives outside
the package manager, and DKMS must rebuild it on every kernel update.

## 5. Updating on Debian: the scripts

On other distributions the scripts do not apply; on other cards say it is untried. Give them the scripts as files, never
retyped, and do not write your own `apt` commands for this: the list of section 1 also names removed and never installed
packages, and apt fails on them.
`tar czf /workdir/descargas/nvidia-driver-scripts.tgz -C /root/.hermes/skills/devops/nvidia-driver scripts` and send that file.
Read any of them with `skill_view("nvidia-driver", "scripts/<name>")`.

### The distribution's package

`SUITE` is optional, e.g. `trixie-backports` when it is already one of their sources.

| step | who | command |
|---|---|---|
| 1 what would change (refreshes the package lists, installs nothing) | root | `./20-apt-update.sh [SUITE]` |
| 2 save the way back, offline | root | `./10-backup.sh` |
| 3 update | root | `./20-apt-update.sh [SUITE] --yes`, then restart |
| 4 verify, with the version step 3 installed | person | `./30-verify.sh` |
| way back, if anything is wrong; text console | root | `./90-rollback.sh`, restart |

"Nothing newer" is a normal answer: say which version NVIDIA has (section 2) and that their distribution does not package it
yet. The script refuses an update that would remove or upgrade packages the way back does not save, bring another kernel, or change
driver branch (for that: check section 3 for their card first, then `NVIDIA_NEW_BRANCH=1`). If it says "do not restart", the
way back is `./90-rollback.sh`, never a new backup. If `./10-backup.sh` refuses for a missing module although nothing of
this procedure ran (their own package upgrade, then a new kernel), install the headers it names first, restart and
check. `NVIDIA_REPLACE_BACKUP=1` moves the saved version to `previous/` in the backup folder and saves what is installed now,
which is no way back while it has no module: use it only when they say so.

### NVIDIA's `.run`

Done once end to end on a desktop (Debian 13, kernel 6.12, a Pascal GeForce, Debian's 550 replaced by 580.196.11).

| step | who | command |
|---|---|---|
| 1 checks, test build, nothing changes | person | `./00-preflight.sh NVIDIA-Linux-x86_64-<v>.run` |
| 2 save the way back, offline | root | `./10-backup.sh` |
| 3 install; ends the desktop session; text console (Ctrl+Alt+F3) | root | `./20-install.sh NVIDIA-...run --yes`, then restart |
| 4 verify | person | `./30-verify.sh` (`NVIDIA_TEST_IMAGE=<image>` to check containers) |
| way back, if anything is wrong; text console | root | `./90-rollback.sh`, restart; later `--other-kernels` |

Turing or newer may use `NVIDIA_MODULE=open`, and some new cards need it. The scripts refuse a card the installer does not list,
a newer kernel that is waiting for a restart, and a terminal window inside the desktop (it would die with the desktop; SSH or a
text console are fine). If preflight says FAIL, stop and read why: do not edit a script to get past it.

What the scripts take care of, so that you can explain it: the module is built **before** the working driver is removed; Debian's
`nvidia-installer-cleanup` stays installed and would stop the `.run` twice (a marker that aborts a silent run, and a hook that
kills the installer after the old driver is gone), hence `--no-check-for-alternate-installs --no-distro-scripts`; the saved
packages are reinstalled with no package sources, so the way back needs no network; DKMS rebuilds the old module only for the
running kernel first, because every kernel takes minutes.

## 6. After the restart

Besides step 4: the programs that matter to them, video playback, suspend and wake. Say plainly what was not tried.

## Long checks

Comparing versions, bulletins and a program's requirements takes many pages: give it to `delegate_task` with the machine's facts
from step 1, and ask for the version, the sources and the date they were read.

## 7. The Rust drivers

Two different things, both written in Rust. Neither is a normal update.

- **Nova** is the kernel community's driver, for cards with a GSP processor (Turing and newer)
  ([Rust for Linux](https://rust-for-linux.com/nova-gpu-driver), read 2026-12-10). It is not a Pascal option and not yet something
  to give a person.
- **nvdriver** ([nvdriver/nvdriver](https://github.com/nvdriver/nvdriver), MIT) is a third-party, experimental replacement for
  NVIDIA's kernel module that also lifts vendor limits. It keeps NVIDIA's user-space libraries, so the versions have to match
  what it was built for. Its own support table (commit `7f9cbe7`, read 2026-12-10) shows compute working on some cards, and for
  **GeForce 10 series graphics and display as not started**: on a desktop computer that means no picture.

Before anyone tries nvdriver: read the support table again (it changes daily), use a machine nobody works on, or a virtual
machine with the card passed through, read `install.sh` before running it, and keep the normal driver's way back. It is kernel
code from a stranger running with full rights: the person decides, knowing that.

## Never

- Run a root step or a restart yourself, or say an update worked before `30-verify.sh` and their own programs say so.
- Offer a version, a support table or a result from memory.
- Remove the working driver before the new module has built and the way back is saved.
