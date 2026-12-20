# Sleeping a Docker host that runs the stacks

When nobody uses anything, the machine that holds the stacks can be put to sleep. This page records what has been tried
with the stacks inside a Proxmox virtual machine. It covers suspend by hand and waking; an unattended "sleep when idle"
loop for this layout is not documented here yet. Moving the Bot API servers to an always-on host, so that a message can
still be noticed, is in [MOVE_STACK_HOST.md](MOVE_STACK_HOST.md).

## Three layers
| Layer | What stops | What it saves | Who wakes it |
|---|---|---|---|
| Stack containers | one person's stack | RAM and CPU inside the VM, hardly any power | the waker, on a message or a visit |
| The virtual machine | the whole guest | the host's CPU time | the hypervisor (`qm resume <id>`) |
| The hardware (suspend to RAM) | the whole machine | the power: this is the real saving | a Wake-on-LAN packet |

With a single VM on the host, suspending only the VM saves little: suspend the hardware.

## Suspend and wake the host
- Suspend on the **hypervisor**: `sync; echo mem > /sys/power/state`. The same command run inside the guest suspends only
  the guest: the host stays on, a magic packet does not bring the guest back, and `qm resume <id>` on the host does.
- Enable Wake-on-LAN on the host's physical card (`ethtool -s <interface> wol g`) and check it before relying on it. Have
  physical access to the power button for the first tries.
- The guest's virtual card cannot be woken. A wake service therefore needs **two addresses** for this entry: the guest's
  MAC, to check that the right machine answers, and the physical card's MAC, as the target of the magic packet.
- The guest kept running across the suspend (same boot, containers healthy) and its clock was right within a second.
- Give the VM `onboot: 1`, so a host that restarts instead of resuming still brings the stacks back.

## After a restart, a power-off or a power cut
Waking from suspend (S3) working says nothing about waking from a full power-off (S5): they are separate firmware settings,
so try each one.
- **Restart**: with `onboot: 1` the VM starts by itself once the host is up; nothing else is needed. Check that the system
  reaches `running` with no failed units.
- **Power-off, then a magic packet**: it may not wake the machine even though the same packet wakes it from suspend. On one
  board the cause was the firmware option that lets PCI/PCIe devices wake from S5 ("S5 by PME" in that firmware; "by Ring" is
  the modem/serial ring and does not help). Also look for an "ErP/EuP" mode, which must be off: it cuts the standby power to
  the network card. "Onboard LAN Boot ROM" is network boot (PXE), unrelated to waking; leave it off.
- **Power cut**: choose "Restore on AC power loss". With "Last State" the host comes back only if it was on at the time; a cut
  while it was suspended or off leaves it off, and the wake service has to start it with a packet. "Power On" starts it always,
  at the cost of starting a machine nobody needs.
- Test the whole chain with the packet sent from another machine, and time it (host answering, then guest answering).

## When the suspend aborts
`PM: Some devices failed to suspend, or early wake event detected`, with the machine back after a fraction of a second,
means a wake source fired. `/sys/class/wakeup/*/event_count` shows which one counted events. On one board the aborts
went away only when no RTC alarm was armed (`rtcwake -m disable`, and `disabled` in
`/sys/class/rtc/rtc0/device/power/wakeup`); the cause is likely but not proven. A host like that cannot wake itself for
scheduled work: the wake service has to send the packet ahead of the announced time.

## Deciding that a host is idle
Two things that look like activity and are not, or the other way round (seen on Debian 13):
- an SSH connection without a terminal (a script, a monitoring check) is listed by `who`, so a "someone is logged in"
  rule counts it;
- `unattended-upgrade-shutdown --wait-for-signal` runs permanently and has the process name `unattended-upgr`, so a
  "package update running" rule that matches the name alone never lets the machine sleep.

## What a web visit wakes
When a web front is published through an edge proxy on another machine, the proxy hands a request it cannot deliver to the wake service.
- **Opening or reloading the page** wakes the host: the wake service acts only on a page navigation (`Sec-Fetch-Mode: navigate`).
- **A tab already open does not.** Its background requests are ignored on purpose, so a forgotten tab does not keep the host up.
- **Sending something from that open tab does not either:** the wake service answers GET only, so a POST gets `501`. After the host has
  slept, the person has to reload the page first. This is a known limitation, not yet changed.
- A browser that does not send `Sec-Fetch-*` headers never wakes the host this way.

Seen in a live test with the host suspended: the open-tab request and the send did not wake it; a new visit did, and the page was ready
27 seconds later (host resume, then the stack's web tier).

## Warm stacks keep the host up
A stack marked `warm` keeps its brain and web tier up for `warm_hours` (24) after its person's last use, and a web visit counts as use.
While those containers are up, an idle check that treats any web or voice container as activity never lets the host sleep. So one visit
can keep the whole machine on for a day. Also a test visit counts: after testing, stop the containers the test started.
The sleep decision therefore ignores the containers of a warm stack when its person has not used it for 30 minutes (the same
`human_ts` and `.last_human` the waker reads) and they started longer ago than that, so a freshly woken cron or task still counts. If a
value cannot be read, the container counts. After the host sleeps, an open tab needs a reload.
