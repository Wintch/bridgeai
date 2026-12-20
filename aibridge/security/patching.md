---
title: Patching and vulnerability management
scope: Debian/Ubuntu servers and guests, Docker images
when_to_use: a CVE/KEV is announced; a scanner reports findings; planning a patch window; rebooting a guest that runs many services; apt left something half-configured; certbot key and request files pile up
related: [README.md, policies.md, detection-and-audit.md, wazuh-fim.md]
---
# Patching and vulnerability management

Patch in two separable steps: install packages without rebooting (fast, low risk, closes most deadlines), then reboot or restart on a schedule. Prioritize by known exploitation and exposure, test on one machine first, roll the rest one at a time, and verify that the fixed code is the code actually running. Scanners (Vuls, Trivy) find work; they do not prove it is done.

## Quick decision table

| Situation | Do | Rule |
|---|---|---|
| New CVE announced, unsure how urgent | Check KEV listing and whether the service is reachable from outside | SEC-PATCH-1 |
| "0 packages upgradable" | Run `apt-get update`, then count again | SEC-PATCH-2 |
| KEV deadline in days, host cannot reboot now | Install packages now, no reboot; reboot later in a window | SEC-PATCH-3 |
| Upgrading a guest through the hypervisor's guest agent | Launch apt with `systemd-run --no-block`, poll a marker file | SEC-PATCH-4 |
| `dpkg --audit` prints anything | `dpkg --configure -a` as a separate systemd unit | SEC-PATCH-5 |
| Kernel upgrade on a machine with a small `/boot` | Check free space first, abort under threshold | SEC-PATCH-6 |
| Script run via guest exec uses `<(...)` or `[[ ]]` | Use `bash -c`, not `sh -c` | SEC-PATCH-7 |
| Many similar guests to patch | Canary one, then roll one at a time with a post-check | SEC-PATCH-8, SEC-PATCH-9 |
| Want automatic patching on a desktop or workstation | Security-only unattended-upgrades, no auto-reboot | SEC-PATCH-12 |
| Package installed but unsure it is live | `needrestart`, `reboot-required`, check mapped libraries | SEC-PATCH-13, SEC-PATCH-14 |
| Vuls says vulnerable but the distro already patched | Likely a backport false positive | SEC-PATCH-16 |
| Third-party PHP build (Sury/ondrej) on Ubuntu | Scanner is blind; check changelog by hand | SEC-PATCH-16, SEC-PATCH-19 |
| Docker image scan | `trivy image` on the built image, `--ignore-unfixed` | SEC-PATCH-17 |
| Rebuilt image still shows old OS packages | Cached apt layer; change the refresh build ARG | SEC-PATCH-18 |
| Patch window finished | Write down what, where, when, what is still pending | SEC-PATCH-20 |
| The release is old, or its end date is near | Plan the upgrade before free security support ends | SEC-PATCH-21 |
| Production web server that must patch itself for years | Security-only unattended-upgrades, reboot in a window, needrestart automatic, monitored | SEC-PATCH-22, SEC-PATCH-23 |
| Need to know a machine stopped patching itself | Export apt freshness metrics and alert on them | SEC-PATCH-23 |
| A language runtime (PHP, Python) is past its upstream end of life | Treat distro/third-party backports as a bridge; move to the distro's supported version | SEC-PATCH-24 |
| Choosing what to run for the next few years | Distro release in full support + the distro's own runtime packages | SEC-PATCH-25 |
| `/etc/letsencrypt/keys` or `csr` holds thousands of files | Clean by exact name with a root-only backup | SEC-PATCH-26 |
| certbot retries a certificate that another system now serves | Disable autorenew or delete the lineage after checking who serves the name | SEC-PATCH-27 |
| Rebooting a web guest with dozens of PHP-FPM pools or other slow starters | Pre/post snapshot, wait for I/O pressure, reset-failed and restart what timed out | SEC-PATCH-28 |
| An app has a `composer.lock`/`package-lock.json`/lockfile; OS-level scanning says the host is clean | Scan the lockfile against its ecosystem's advisory feed, separately | SEC-PATCH-29 |

## Rules

### SEC-PATCH-1: Prioritize by KEV and exposure, not CVSS alone
- **Rule:** Rank work by (1) listed in the CISA KEV catalog (known exploited) and its due date, (2) whether the vulnerable service is reachable from untrusted networks, (3) whether a fixed package exists, and only then (4) CVSS score.
- **Why:** CVSS measures severity in the abstract. A medium CVE with public exploitation on an internet-facing service is more urgent than a critical in a library nothing exposes. KEV gives a hard date.
- **How:**
  ```bash
  # Pull the KEV catalog and match against your scanner output
  curl -s https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json -o kev.json
  jq -r '.vulnerabilities[] | [.cveID,.dueDate,.product] | @tsv' kev.json | grep -F <CVE-ID>
  ```
  Order of work: KEV + exposed first; KEV + internal second; non-KEV criticals with a fix third; the rest in the normal cycle.
- **Verify:** Every KEV item on the fleet has an owner and a date before the KEV due date.
- **Don't:** Sort a report by CVSS and start at the top. Do not treat findings with no available fix as patchable (list them separately as "no fix", with a mitigation or a replacement plan).

### SEC-PATCH-2: Refresh apt lists before concluding anything
- **Rule:** Run `apt-get update` before counting upgradable packages or declaring a machine up to date. Record the age of the lists when reporting.
- **Why:** With stale lists, `apt-get -s upgrade` reports "0 upgradable" even when dozens of security updates exist. Parked, rotated-out or never-auto-updated machines have lists that are months old.
- **How:**
  ```bash
  apt-get update -qq
  apt list --upgradable 2>/dev/null | grep -c '\['
  apt list --upgradable 2>/dev/null | grep -c -- '-security'
  # age of the lists in days
  echo $(( ( $(date +%s) - $(stat -c %Y /var/lib/apt/lists/partial) ) / 86400 ))
  ```
- **Verify:** The report states how fresh the lists were. A count of zero after a successful `update` is trustworthy; a count of zero without `update` is not.
- **Don't:** Rely on a machine's own auto-update to have run. Check that the timer or cron actually ran.

### SEC-PATCH-3: Install packages first, reboot separately
- **Rule:** Split every patch into phase A (install packages, no reboot, no disruption) and phase B (reboot or restart to load kernels, QEMU, daemons). Phase A can run in business hours; phase B is scheduled.
- **Why:** Most KEV deadlines are met by phase A alone. Reboots cost availability and carry their own risk, so they should not be coupled to a deadline unless the fix is in the kernel.
- **How:**
  ```bash
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get -s full-upgrade | grep -E '^(Remv|Inst)' | head -50   # simulate: nothing unexpected removed
  apt-get -y -o Dpkg::Options::=--force-confold -o Dpkg::Options::=--force-confdef full-upgrade
  ```
  Use `--force-confold` whenever local config files are customized (monitoring agent, lvm, repo sources), so no prompt blocks the run and local config survives. Review `*.dpkg-dist` files afterwards.
- **Verify:** Exit code 0, `dpkg --audit` empty, `apt list --upgradable` empty, then see SEC-PATCH-13 for what still runs old code.
- **Don't:** Pipe the run into a pager or prompt. Do not remove packages the simulation did not announce. Do not reboot in the same step.

### SEC-PATCH-4: Run long package jobs outside the guest-agent cgroup
- **Rule:** When patching a VM through the hypervisor's guest agent (`qm guest exec` or equivalent), start apt as its own transient systemd unit and poll a marker file for the result.
- **Why:** A command launched by the agent lives in the agent service's cgroup. If the upgrade includes `qemu-guest-agent`, its postinst restarts the service and systemd kills the whole cgroup, including the running dpkg. Also, the exec call can time out or return non-JSON while the job finishes fine, so its return value is not the result.
- **How:**
  ```bash
  qm guest exec <vmid> --timeout 40 -- bash -c '
    rm -f /var/log/apt-job.last
    systemd-run --unit=apt-job --collect --no-block bash -c "
      export DEBIAN_FRONTEND=noninteractive
      apt-get update -qq
      apt-get -y -o Dpkg::Options::=--force-confold full-upgrade > /var/log/apt-job.log 2>&1
      echo rc=\$? > /var/log/apt-job.last"'
  # poll later
  qm guest exec <vmid> --timeout 20 -- bash -c 'cat /var/log/apt-job.last 2>/dev/null'
  ```
- **Verify:** `/var/log/apt-job.last` contains `rc=0`; then SEC-PATCH-5. If the file is absent, apt is still running: wait, do not start a second one.
- **Don't:** Run `apt-get` in the foreground of an agent exec. Do not kill a running dpkg because it is slow on a saturated disk (apt jobs over 30 minutes happen on busy storage). Do not trust the exec return code over the log.

### SEC-PATCH-5: Make `dpkg --audit` a standard verification, repair outside the cgroup
- **Rule:** After every package run, execute `dpkg --audit`. Empty output means clean. If it prints anything, finish configuration with `dpkg --configure -a` as a separate systemd unit.
- **Why:** An interrupted dpkg leaves packages "unpacked" or "half configured" and pending triggers (initramfs, libc, systemd). Retrying the same command inside the same cgroup reproduces the kill.
- **How:**
  ```bash
  dpkg --audit
  systemd-run --unit=dpkg-fix --no-block env DEBIAN_FRONTEND=noninteractive dpkg --configure -a
  systemctl show dpkg-fix -p Result -p ExecMainStatus -p ActiveState
  dpkg --audit            # must print nothing
  ```
- **Verify:** `Result=success`, `ExecMainStatus=0`, `ActiveState=inactive`, `dpkg --audit` empty.
- **Don't:** Reboot a machine with a non-empty `dpkg --audit`, especially after a kernel install: the initramfs may be missing or truncated.

### SEC-PATCH-6: Check `/boot` space before kernel upgrades and repair in order
- **Rule:** On machines with a separate, small `/boot`, check free space before installing a kernel, abort under a threshold, and if it already failed repair in a fixed order.
- **Why:** Each new initramfs is written while the old ones still exist. Large initramfs images (hundreds of MB, for example with GPU firmware) fill `/boot`, leave initramfs-tools half done, and the machine can fail to boot.
- **How:**
  ```bash
  # Pre-check: abort if /boot has less than ~600 MB when a kernel is upgradable
  mountpoint -q /boot && apt list --upgradable 2>/dev/null | grep -q '^linux-image-' && \
    [ "$(df -Pm /boot | awk 'NR==2{print $4}')" -ge 600 ] || echo "ABORT: free /boot first"
  ```
  Repair order when `/boot` is already full:
  1. Remove the initrd of the **oldest** installed kernel (regenerable). Never the running one, never the new one.
  2. Confirm at least ~330 MB free, then `dpkg --configure -a`.
  3. Verify the new initrd: readable with `lsinitramfs`, size within about 80% of the running one, contains `lib/modules/<new-kernel>/`, `dpkg --audit` empty.
  4. Only then purge the old kernel packages and run `update-grub`.
  5. If out-of-tree modules (DKMS, GPU drivers) are used, confirm they exist for the new kernel before rebooting.
- **Verify:** `df -h /boot`, `ls /boot | grep -E 'vmlinuz|initrd'`, GRUB config has an entry with the new initrd, `dkms status` shows the module installed for the new kernel.
- **Don't:** Reboot until step 3 passes. Do not purge the old kernel before the new one is verified.

### SEC-PATCH-7: `sh` is dash in guest-exec scripts
- **Rule:** Wrap scripts sent through guest exec or a remote one-liner in `bash -c`. Do not assume bash features under `sh -c`.
- **Why:** On Debian and Ubuntu `/bin/sh` is dash. Process substitution `<(...)`, `[[ ]]`, arrays and `$'...'` fail or behave differently.
- **How:** Prefer `qm guest exec <vmid> -- bash -c '...'`. If a collector must stay portable (read-only inventory), write it in POSIX sh deliberately and test it with `dash`.
- **Verify:** `dash -n script.sh` for POSIX scripts; run once on a throwaway guest.
- **Don't:** Mix both styles in one payload.

### SEC-PATCH-8: Canary one machine before rolling
- **Rule:** Apply the full procedure (packages, reboot if needed, post-check) to one low-risk machine of the group first. Wait for its result before touching the others.
- **Why:** A changed hypervisor, QEMU minor version, kernel or a package with a bad postinst shows up on the first machine. The canary is also where you measure real duration.
- **How:** Pick a machine that is representative but replaceable. Use the same script you will roll with. Capture before/after: kernel, pending count, `dpkg --audit`, `systemctl --failed`, service-specific health, and a settling period (for example 60 seconds plus a second check).
- **Verify:** The canary is healthy after the settling period, with the same service counters as before.
- **Don't:** Skip the canary because the hosts "look the same". Do not reboot the hypervisor if the canary guest failed to come back healthy on the new QEMU.

### SEC-PATCH-9: Roll guests one at a time with a post-check and a stop condition
- **Rule:** Process guests sequentially. Before each: confirm the previous one is healthy and shared resources (disk I/O pressure) are normal. After each: compare health with the pre-state. Stop the whole run on the first failure.
- **Why:** Parallel patching on shared storage causes iowait storms and masks which guest broke. Stopping early keeps a failure at one machine.
- **How:** A roll script should (a) read pre-state and refuse to start if it is unhealthy, (b) start apt via SEC-PATCH-4, (c) refuse to reboot if rc is not 0 or `dpkg --audit` is not empty, (d) `qm reboot`, wait with a timeout, compare service counters, (e) re-check after about 60 seconds, (f) pause automation that would restart or stop guests meanwhile (a rotation scheduler, for example) with a pause file and remove it afterwards. Gate each guest on disk pressure:
  ```bash
  head -1 /proc/pressure/io     # require avg60 below ~60 before starting the next guest
  ```
- **Verify:** After each guest: `systemctl is-system-running` is `running`, failed units 0, `dpkg --audit` empty, pending 0.
- **Don't:** Launch a stagger shorter than the disk can absorb (13 simultaneous apt runs on one HDD drove load to ~6x core count). Do not forget to remove the pause file.

### SEC-PATCH-10: Reserved
- **Reserved:** this ID is not used in this guide. It stays reserved so the other rule IDs keep their numbers.

### SEC-PATCH-11: Reserved
- **Reserved:** this ID is not used in this guide. It stays reserved so the other rule IDs keep their numbers.

### SEC-PATCH-12: Security-only unattended-upgrades, kernel held, no auto-reboot
- **Rule:** On workstations and standalone servers, enable automatic updates for the security origin only, exclude kernel and headers, disable automatic reboot, and set needrestart to list-only.
- **Why:** Automatic security fixes shrink the exposure window between your manual rounds. Kernels need a reboot and, on small `/boot`, can fill it (SEC-PATCH-6). needrestart in automatic mode restarts services such as the display manager or network manager.
- **How:**
  ```
  // /etc/apt/apt.conf.d/52unattended-upgrades-local
  #clear Unattended-Upgrade::Origins-Pattern;
  Unattended-Upgrade::Origins-Pattern {
          "origin=Debian,codename=${distro_codename}-security,label=Debian-Security";
  };
  Unattended-Upgrade::Package-Blacklist { "linux-image-.*"; "linux-headers-.*"; "linux-kbuild-.*"; };
  Unattended-Upgrade::Automatic-Reboot "false";
  Unattended-Upgrade::Remove-Unused-Kernel-Packages "false";
  Dpkg::Options { "--force-confdef"; "--force-confold"; };
  ```
  ```
  // /etc/apt/apt.conf.d/20auto-upgrades
  APT::Periodic::Update-Package-Lists "1";
  APT::Periodic::Unattended-Upgrade "1";
  ```
  ```
  # /etc/needrestart/conf.d/90-unattended.conf
  $nrconf{restart} = 'l';
  ```
  Dry run before trusting it: `unattended-upgrade --dry-run -v`.
- **Verify:** `apt-config dump | grep Unattended-Upgrade`, `systemctl list-timers apt-daily-upgrade.timer`, then read `/var/log/unattended-upgrades/unattended-upgrades.log` after the first run.
- **Don't:** Enable it on production guests that have their own staged roll. Do not let it pull kernels. Adjust the origin pattern for Ubuntu (`${distro_id}ESM`/`-security` origins); the one above is Debian-specific.

### SEC-PATCH-13: Find out what still runs old code
- **Rule:** After installing, list services and processes that still use replaced files, and whether a reboot is pending. Report both.
- **Why:** An updated library does not fix a process that mapped the old one. A kernel update does nothing until reboot.
- **How:**
  ```bash
  test -f /var/run/reboot-required && cat /var/run/reboot-required.pkgs
  needrestart -r l -b            # list only; add -k for kernel check
  uname -r; ls /boot/vmlinuz-* | sort -V | tail -1   # running vs newest installed
  ```
  Where needrestart is not installed, use the library check in SEC-PATCH-14.
- **Verify:** Services in the list are restarted deliberately (one at a time, with health checks), then the list is empty.
- **Don't:** Let needrestart restart services automatically on production, except on the unattended production web servers of SEC-PATCH-22. Do not treat `reboot-required` as authoritative for hypervisor kernels or QEMU (it may not be set); compare versions instead.

### SEC-PATCH-14: Verify the patched version is the one loaded
- **Rule:** "Installed" is not "fixed". Confirm the running process uses the new binary or library.
- **Why:** Daemons keep old code until restarted. Some services (for example nginx run by a supervisor, or php-fpm masters) are not restarted by package scripts.
- **How:**
  ```bash
  # processes still mapping a deleted (replaced) library or binary
  # (memfd:, /dev/zero and SYSV entries are shared memory, not old code: filtered out)
  for m in /proc/[0-9]*/maps; do
    f=$(grep ' (deleted)$' "$m" 2>/dev/null | grep -v -e '/memfd:' -e '/dev/zero' -e '/SYSV' | awk '{print $6}' | sort -u | head -1)
    [ -n "$f" ] && p=${m#/proc/} && p=${p%/maps} && echo "$p $(cat /proc/$p/comm 2>/dev/null) $f"
  done
  ls -l /proc/<pid>/exe                         # "(deleted)" means old binary still running
  <service> -v; apt-cache policy <package>      # version on disk vs candidate
  ```
  For hypervisors: the running QEMU version of a guest changes only when that guest is restarted (stop/start or `qm reboot`), not on package install.
- **Verify:** No process maps the old file, version reported by the running service equals the fixed version, changelog of the package mentions the CVE.
- **Don't:** Count a PHP-FPM `/dev/zero (deleted)` mapping as an old binary: that is opcache shared memory. Do not treat the version printed by the binary on disk as proof for the daemon already running.

### SEC-PATCH-15: Use Vuls as an agentless, weekly, fast-mode inventory
- **Rule:** Scan the fleet with Vuls weekly in fast mode over SSH (or from a package list collected by guest exec), keep the CVE database refreshed nightly, and summarize per host only the findings that have a fix.
- **Why:** It gives a package-level CVE view across hosts with no agent. The database is built nightly, so a CVE published today appears tomorrow. Cutting to `-ignore-unfixed` keeps results small and actionable.
- **How:**
  ```bash
  vuls scan -config=config.toml                       # fast scan over SSH, no root needed
  vuls report -config=config.toml -ignore-unfixed -format-one-line-text
  # for guests without SSH: collect read-only (os-release, uname, dpkg-query) via the hypervisor,
  # POST to a local `vuls server`
  ```
  Keep the DB on a disk that cannot fill up or be filled by something else. Results are about 10-15 MB per host with `-ignore-unfixed`, over 100 MB without. Keep the reboot-pending flag from your own collector, since Vuls does not know it.
- **Verify:** Each host has a result newer than the DB date; the summary shows host, OS, KEV count, fixable count, reboot-pending, and a "blind" flag (SEC-PATCH-16).
- **Don't:** Run a scan right after a CVE is published and read an empty result as "not affected". Do not let a timed-out DB update leave a half-written database: a retry may start a full re-download.

### SEC-PATCH-16: Know the blind spots and false positives of the scanner
- **Rule:** Treat Vuls output as incomplete. List what it cannot see, and handle those items by other means.
- **Why:**
  - Third-party PHP builds (Sury/ondrej) on **Ubuntu**: the distro publishes no advisories for them, so the package is not evaluated. On Debian it is evaluated per source package.
  - Static binaries (embedded PHP runtimes, Go binaries), Docker images, shared-hosting panels, and hosts reachable only through an agent channel are not covered.
  - NVD version ranges can flag a package as vulnerable when the distro backported the fix without changing the upstream version number.
  - End-of-life operating systems get "no fix available" findings that no update will close.
- **How:** Mark such hosts "blind" in the summary, then check by hand: `apt changelog <package> | grep <CVE>` or the package changelog under `/usr/share/doc/<package>/`, the vendor's advisory page, and the running version (SEC-PATCH-14). Scan images with Trivy (SEC-PATCH-17).
- **Verify:** Each blind or contested item has a manual verdict recorded with the evidence (changelog line, version).
- **Don't:** Declare a host clean because the scanner printed nothing for a package family it does not support. Do not "fix" a backport false positive by upgrading to a non-distro version.

### SEC-PATCH-17: Scan the built image with Trivy, fixed-only, long timeout
- **Rule:** Scan the image you will deploy (not the Dockerfile), count only vulnerabilities that already have a fix, and use a generous timeout.
- **Why:** The image contains the layers that matter, including cached ones. Findings without a fix are noise for the acceptance decision. Large images exceed short timeouts and produce partial or no output.
- **How:**
  ```bash
  docker run --rm -v /var/run/docker.sock:/var/run/docker.sock:ro -v trivy-cache:/root/.cache \
    aquasec/trivy:latest image -q --scanners vuln --ignore-unfixed --severity HIGH,CRITICAL \
    --skip-version-check --timeout 30m <image>
  ```
  Scan the local image store, not only the running containers (same images, easier to script). Findings in `linux-libc-dev` (kernel headers) are noise in a container. The scan does not cover secrets, container configuration, permissions, and sees Go binaries without package metadata poorly.
- **Verify:** Acceptance criterion: zero CRITICAL findings with a fix available in the images you own. Record the HIGH count to track drift.
- **Don't:** Judge by the total count with unfixed findings included. Do not leave the scanner image, its cache or scan output on production machines afterwards.

### SEC-PATCH-18: Rebuild images so the OS layer is really refreshed
- **Rule:** Force the OS package layer to re-run on purpose, pin base images by digest and refresh the pin, bump application dependencies that apt does not manage, and keep a rollback tag.
- **Why:** Docker caches the `apt-get` layer until its inputs change; a rebuild with no change reuses old packages and the scan looks identical. A tag like `node:24-trixie-slim` moves upstream, so a digest pin gets stale. `pip` and `npm` dependencies (image libraries, HTTP clients, JWT libraries) live outside apt, and some are pinned exactly by upstream projects.
- **How:**
  ```dockerfile
  ARG SECURITY_REFRESH=<YYYY-MM-DD>          # change this date to bust the cached apt layer
  RUN echo "$SECURITY_REFRESH" >/dev/null && apt-get update && apt-get -y upgrade && rm -rf /var/lib/apt/lists/*
  FROM node:24-trixie-slim@sha256:<digest>   # pin by digest; re-check what the registry serves now
  ```
  ```bash
  docker tag <image>:latest <image>:prev-$(date +%F)     # before the rebuild
  docker build --pull --build-arg SECURITY_REFRESH=$(date +%F) -t <image>:latest .
  docker rmi <image>:prev-<oldest>                        # keep the last ~4 prev-* tags
  ```
  Inside the image: `pip list --outdated`, `npm ls <package>` to find copies outside apt, and note exact upstream pins that only move with the upstream version. Moving the base to the next OS release gives the largest reduction in findings and the largest compatibility risk: do it on a separate tag, run the self-tests, then decide.
- **Verify:** Re-run Trivy (SEC-PATCH-17); a periodic audit flags images older than N days, a refresh date older than N days, a base digest differing from the registry, and too many `prev-*` tags. Rollback: retag `prev-<date>` as `latest` and recreate the containers.
- **Don't:** Assume `--no-cache` on every build is needed (slow, hides the real problem). Do not override an exact upstream pin inside the image: that creates an untested combination. Docker engine/containerd package upgrades on the host restart every container, so schedule them in the same window as the rebuild to avoid two outages.

### SEC-PATCH-19: Use third-party repositories as a bridge with an expiry date
- **Rule:** A third-party package source (for example the ondrej/sury PHP repositories) may be used to get a fix before a distro upgrade, but record an expiry and re-check that the source is still alive before relying on it.
- **Why:** These sources drop old distro releases soon after the distro's standard support ends, and then stop receiving fixes. The scanner may also not see them (SEC-PATCH-16).
- **How:**
  ```bash
  curl -s https://ppa.launchpadcontent.net/<owner>/<ppa>/ubuntu/dists/<series>/Release | grep -E '^Date'
  # confirm the fix is really in the build: read the changelog of the source package
  apt changelog <package> | grep -m3 <CVE-ID>
  ```
  Use the bridge to move from an EOL release to a supported one without changing the language version (jammy keeps the same PHP minor versions), then plan the real upgrade.
- **Verify:** The Release `Date` for the series is recent; changelog mentions the CVE; running pools restarted (SEC-PATCH-14).
- **Don't:** Treat the bridge as a destination. Do not assume a dead series (a Release date more than a year old) still gets patches.

### SEC-PATCH-20: Record what was done, when, and what is still pending
- **Rule:** At the end of every window, write a short record: machine, date, packages or versions before/after, commands or script used, exit codes, verification results, reboot state, rollback available, open items.
- **Why:** Reboot state and "installed but not loaded" are easy to lose; the next person (or assistant) needs them to avoid redoing or skipping work. Audit and deadline reporting depend on it.
- **How:** Keep a log file on the machine (`/var/log/<job>.log`, marker file with `rc=`), store the list of pre-change package versions when a change is risky (`dpkg-query -W > /root/pre_<date>.pkgs`), and add one line per machine to the team's patch log with: date, status (`patched, reboot pending` / `patched and rebooted` / `deferred, reason`).
- **Verify:** A reader can answer "is machine X exposed to CVE Y today?" from the record alone.
- **Don't:** Write only "patched". Do not store secrets, internal addresses or credentials in a shared record; reference machines by role or ID.

### SEC-PATCH-21: Know when the release stops getting security updates
- **Rule:** For every machine, know the date when its release's free security support ends, and have the upgrade done before it. Inside 180 days of that date the upgrade is planned and has a window.
- **Why:** After that date `apt` keeps working and shows "0 upgradable", so the machine looks patched while new CVEs pile up unfixed. Third-party repositories for the old release go quiet at the same time (SEC-PATCH-19).
- **How:** `. /etc/os-release; echo $PRETTY_NAME` and the vendor's table: Debian (security, then LTS: https://wiki.debian.org/LTS), Ubuntu (standard support: https://ubuntu.com/about/release-cycle). Paid extensions (Ubuntu Pro/ESM, Debian ELTS) buy time; write their end date down too (SEC-PATCH-20). Rehearse the upgrade on a copy of the machine first.
- **Verify:** The machine's record says its release, the end date and the planned upgrade date, and the date is in the future.
- **Don't:** Read "LTS" as "supported": Ubuntu 20.04 and Debian 11 are LTS releases whose free support has ended.

### SEC-PATCH-22: Unattended production web servers: security-only, automatic reboot in a window, services reloaded
- **Rule:** A standalone production server that nobody touches for long periods gets automatic installation of **security** updates only, an automatic reboot **only when `reboot-required` exists**, at a fixed low-traffic hour, and `needrestart` in automatic mode so daemons load the fixed libraries.
- **Why:** The goal is "no manual work until the release ends". Without the reboot step, kernel and libc fixes sit installed but not running (SEC-PATCH-14); without needrestart, PHP-FPM or the database keep the old library mapped. Non-security `-updates` change behaviour and are not needed to stay safe.
- **How:** Differs from SEC-PATCH-12 (workstations): keep the kernel (it is a security fix), allow the distro security, ESM and the third-party PHP origin in use, and reboot automatically.
  ```
  // /etc/apt/apt.conf.d/52<name>   (Ubuntu origins; on Debian use "origin=Debian,codename=${distro_codename}-security,label=Debian-Security" as in SEC-PATCH-12)
  Unattended-Upgrade::Origins-Pattern {
          "origin=Ubuntu,codename=${distro_codename}-security,label=Ubuntu";
          "origin=UbuntuESMApps,codename=${distro_codename}-apps-security";
          "origin=UbuntuESM,codename=${distro_codename}-infra-security";
          // + the third-party PHP origin, read from its Release file (Origin: field)
  };
  Unattended-Upgrade::Package-Blacklist { "<monitoring-agent-held-on-purpose>"; };
  Unattended-Upgrade::Remove-Unused-Kernel-Packages "true";
  Unattended-Upgrade::Automatic-Reboot "true";
  Unattended-Upgrade::Automatic-Reboot-WithUsers "true";
  Unattended-Upgrade::Automatic-Reboot-Time "<HH:MM in the quietest measured hour; many cloud VMs keep their clock in UTC>";
  // /etc/apt/apt.conf.d/20auto-upgrades: Update-Package-Lists, Download-Upgradeable-Packages, Unattended-Upgrade = "1"
  // /etc/needrestart/conf.d/90-auto.conf:  $nrconf{restart} = 'a';  (exclude the monitoring agents)
  // /etc/systemd/journald.conf.d/90-limit.conf: SystemMaxUse=500M
  ```
  Back up every file it replaces, make it idempotent and reversible, and canary it on the least important machine first (SEC-PATCH-8).
- **Verify:** `unattended-upgrade --dry-run -v` lists the intended origins; `apt-config dump | grep Automatic-Reboot`; the first real run is read in `/var/log/unattended-upgrades/unattended-upgrades.log`; after a kernel fix, `uname -r` equals the installed kernel.
- **Don't:** Enable the automatic reboot on hosts that hold state you cannot afford to interrupt (databases without replicas, hypervisors, anything with its own staged roll: SEC-PATCH-9). Do not allow `-updates` just to "be safe". Do not rely on the mail notification: nobody reads it (SEC-PATCH-23).

### SEC-PATCH-23: Alert when a machine stops patching itself
- **Rule:** Automatic patching is only trustworthy if its **absence** raises an alert. Export freshness metrics from every machine to the monitoring system and alert on them.
- **Why:** The usual failure is silent: the timer is disabled, a lock is stuck, a third-party repository broke `apt update`, or the release passed its end date. Everything keeps working and reports "0 upgradable".
- **How:** A root job every 30 min writes a small cache (so the agent's short timeout is never hit); the monitoring agent reads it through one parametrised key. Metrics: security packages pending, upgradable count, age of the last `apt update` success stamp, age of the last unattended-upgrades stamp, `reboot-required` and its age, `dpkg --audit` count, failed systemd units, days until the release's free security support ends, and the cache's own age. Triggers (adjust to taste): security pending for more than 3 days; lists older than 3 days; unattended run older than 3 days; reboot pending more than 3 days; `dpkg --audit` non-zero for 2 h; end of support under 180 days (warning) and under 30 days (high); cache missing or older than 2 h.
- **Verify:** Break it on purpose on the canary (stop the timer) and confirm the alert fires within the threshold; restore it.
- **Don't:** Alert on "any upgradable package" (always true for a day). Do not run `apt` as the agent's user with locking (use no-locking simulation) or from the agent with a long timeout.

### SEC-PATCH-24: A runtime past upstream end of life lives on borrowed time
- **Rule:** Record, per application, which runtime version it uses and that version's **upstream** end-of-life date. A version with no upstream support is patched only while a third party keeps backporting; plan the application's move to a supported version.
- **Why:** The distro or a third-party repository may keep shipping fixed builds of an EOL runtime for a while, so the machine looks patched, but that depends on one maintainer and one release series (SEC-PATCH-19). When it stops, nothing warns you. Applications, not packages, are the long pole.
- **How:** Keep the table (application, runtime, upstream EOL, backport source, planned target). Check the backport source's Release date and changelog (SEC-PATCH-19) every quarter. Move applications to the newest runtime the distro itself supports.
- **Verify:** The table exists, every row with a past EOL has a target and a date.
- **Don't:** Count "installed fixed backport" as "supported". Do not move the runtime and the distro release in the same window (SEC-PATCH-9).

### SEC-PATCH-25: Prefer the distro's own packages on a release in full support
- **Rule:** For machines meant to run untouched for years, choose a distro release with at least two years of free security support left and take the language runtime from the distro archive, not from a third-party repository.
- **Why:** The distro patches its own runtime for the whole release lifetime and `unattended-upgrades` covers it with the default origins. Third-party sources add a dependency that can vanish (SEC-PATCH-19) and that scanners cannot see (SEC-PATCH-16).
- **How:** Decide the target per machine: (a) upgrade to the newest LTS in full support with the distro runtime; or (b) extend the old release with the vendor's paid/free extended security programme and write its end date down (SEC-PATCH-20, SEC-PATCH-21). Do (a) when the applications can move; (b) only as a bridge.
- **Verify:** `apt-cache policy <runtime package>` shows the distro origin; the release's end of support is more than two years away.
- **Don't:** Mix distro and third-party versions of the same runtime without recording why.

### SEC-PATCH-26: certbot older than 2.3.0 piles up keys and requests; clean them by exact name
- **Rule:** on hosts with certbot older than 2.3.0, `/etc/letsencrypt/keys/` and `/etc/letsencrypt/csr/` grow with every issuance or renewal attempt. Clean them with a script that matches the exact file-name pattern, keeps a root-only backup, and touches nothing else.
- **Why:** before 2.3.0 certbot saved a private key and a request for each attempt, even a failed one, and never read them again; the 2.3.0 changelog says those directories "may be safely deleted". The distro packages of Ubuntu 20.04 (0.40) and 22.04 (1.21) behave the old way, and upgrading certbot does not remove what is already there. A long-running server can reach tens of thousands of files, enough to fill a file-integrity quota (SEC-DET-15), bloat backups and leave thousands of unused private keys on disk.
- **How:** a script with three modes: status (read only), dry run (lists what it would delete), apply.
  1. Status: certbot version and how it was installed, timers/cron, counts per directory (`keys csr archive live renewal accounts`), and files in `keys/` or `csr/` that do not follow certbot's naming (there should be none).
  2. Abort if anything under `renewal/`, `/etc/apache2` or `/etc/nginx` references `keys/` or `csr/`, or if certbot is running (`pgrep -x certbot`, lock file).
  3. Backup, root only: `umask 077; tar -C /etc/letsencrypt -czf /root/certbot_keys_csr_backup_<timestamp>.tar.gz keys csr`, plus a list of every file to be deleted.
  4. Delete by name, never by date:
     ```bash
     find /etc/letsencrypt/keys -maxdepth 1 -type f -regextype posix-extended -regex '.*/[0-9]{4,}_key-certbot\.pem' -exec shred --remove=unlink {} +
     find /etc/letsencrypt/csr  -maxdepth 1 -type f -regextype posix-extended -regex '.*/[0-9]{4,}_csr-certbot\.pem'  -delete
     ```
     Use `shred --remove=unlink` for the keys, not `shred -u`: `-u` renames each file many times with a sync per file and ran at about 20 files per minute on a slow disk; `--remove=unlink` overwrites and unlinks without the renames. Requests are not secret and are deleted plainly. The directories stay.
  5. Never touch `live/`, `archive/`, `renewal/`, `renewal-hooks/` or `accounts/`: the certificate and key in use are in `live/` pointing into `archive/`.
  6. Validate: `certbot certificates` shows the same lineages and expiry dates; `apache2ctl -t` or `nginx -t` passes. Do not restart anything.
  7. After a week, shred the backup too.
- **Rollback:** extract the backup into `/etc/letsencrypt` (`tar -C /etc/letsencrypt -xzf <backup>`); nothing in use depended on those files.
- **Verify:** `keys/` and `csr/` are empty or contain only files that appeared after the run; any unexpected file name was left in place and reviewed (an unknown file there is suspicious, SEC-DET-18).
- **Don't:** delete by age (an intruder with root can set timestamps, and age does not separate certbot's files from others); run `rm -rf` on the directories; run it while the file-integrity agent will be restarted soon (SEC-DET-16): a bulk deletion generates tens of thousands of "deleted" events and one avalanche alert, so announce it.
- **See also:** SEC-SIEM-9 (the same cleanup seen from the file-integrity side: flood planning, trap rule, avalanche rules)

### SEC-PATCH-27: Find out why renewals keep running: expired certificates that another system serves
- **Rule:** when certbot attempts renewals constantly, look at why. A typical cause is a certificate that expired long ago whose public name is now served by another system (a CDN or an edge proxy), so the local one is retried forever and always fails.
- **Why:** every retry is a failed challenge and, on old certbot, a new key and request pair (SEC-PATCH-26); it can also hit the issuer's rate limits and hides real renewal failures in the noise.
- **How:**
  ```bash
  certbot certificates                                   # look for expired / INVALID lineages
  systemctl list-timers --all | grep -i certbot; ls /etc/cron.d | grep -i certbot
  grep -hE 'Failed|error' /var/log/letsencrypt/letsencrypt.log | tail -20
  openssl s_client -connect <name>:443 -servername <name> </dev/null 2>/dev/null | openssl x509 -noout -issuer -enddate   # who serves it publicly?
  ```
  If another system serves the public certificate and nothing local needs the old one, set `autorenew = False` in `/etc/letsencrypt/renewal/<name>.conf`, or remove the lineage with `certbot delete --cert-name <name>`.
- **Rollback:** set `autorenew = True` again in the renewal file (or reissue the certificate).
- **Verify:** at the next timer run no new files appear in `keys/` or `csr/` and the log shows no attempt for that name.
- **Don't:** disable renewal for a certificate that a local service still presents; delete a lineage before checking who serves the name.
- **See also:** SEC-SIEM-9 (lineages served elsewhere get `autorenew = False`)

### SEC-PATCH-28: Reboot a service-heavy guest with a before/after snapshot, and expect start timeouts on a busy disk
- **Rule:** before rebooting a guest that starts many services at once (dozens of PHP-FPM pools, several vhosts, monitoring and security agents) on shared, busy storage, save a snapshot of what runs. After boot, wait for disk pressure to settle, compare, and repair what timed out.
- **Why:** on a saturated disk the cold start of many pools takes longer than systemd's default start timeout, so some units fail with `timeout` although nothing is wrong with them. A failed start can leave an orphan child of the old unit (a security agent's file-integrity process stayed running) that blocks the restart, and "the machine answers ping" says nothing about the sites.
- **How:**
  ```bash
  # snapshot function: run before the reboot and again after (adapt the domain list)
  snap() { {
    echo "## running services"; systemctl list-units --type=service --state=running --no-legend | awk '{print $1}' | sort
    echo "## listening"; ss -Hltn | awk '{print $4}' | sort -u
    echo "## failed";    systemctl --failed --no-legend
    echo "## http";      for d in <domain1> <domain2>; do
                           printf '%s %s\n' "$d" "$(curl -ks -o /dev/null -m 15 -w '%{http_code}' --resolve "$d:443:127.0.0.1" "https://$d/")"; done
  } > "$1"; }
  snap /root/pre-reboot.txt      # then reboot (SEC-PATCH-3: packages first, reboot separately)
  # after boot, wait until pressure settles
  until [ "$(awk -F'[= ]' '/^some/{print int($3)}' /proc/pressure/io)" -lt 10 ]; do sleep 15; done   # avg10 field; adapt the threshold to the guest's normal
  snap /root/post-reboot.txt; diff /root/pre-reboot.txt /root/post-reboot.txt
  ```
  `--resolve` sends each request to the local web server for that vhost, bypassing DNS and any CDN. For each unit that failed with `timeout`: confirm it is only slow (`journalctl -u <unit> -n 30`), look for an orphan of its old process (`ps -eo pid,ppid,etime,cmd | grep <daemon>`) and stop it only if it belongs to that unit, then:
  ```bash
  sudo systemctl reset-failed <unit>
  sudo systemctl restart <unit>
  ```
  Re-run the snapshot and the diff until it is empty (an expected difference: services that start later by design). For units that always start slowly, add a drop-in with a larger `TimeoutStartSec=` (adapt) so the next reboot does not repeat it.
- **Verify:** the post snapshot equals the pre snapshot: same running services, same listeners, no failed units, the same HTTP code per vhost; `dpkg --audit` empty (SEC-PATCH-5).
- **Don't:** reboot the next guest before this one matches (SEC-PATCH-9); take `systemctl is-system-running` = `running` as proof for a guest that had failed units; kill a process because it is slow, only because it is an orphan.

### SEC-PATCH-29: Scan application dependencies separately from OS packages; they age faster and nothing else watches them
- **Rule:** every application with a lockfile (`composer.lock`, `package-lock.json`, `poetry.lock`/`requirements.txt`, `Gemfile.lock`) gets its own periodic check against a vulnerability feed for that ecosystem, independent of the OS-level scan (SEC-PATCH-15). Track per app: total advisories affecting the locked versions, how many are high/critical, and which are new since the last run.
- **Why:** Vuls and similar agentless scanners read installed OS packages; they have no visibility into vendored application code. A framework can sit years past its last supported minor version, accumulating dozens of advisories, while every OS-level scan on that host comes back clean. The gap is invisible precisely because the rest of patching looks healthy (SEC-PATCH-16 is about the scanner being blind to one package; this is the scanner never looking at a whole layer).
- **How:** pull the lockfile over a read-only connection (no execution on the app server needed) and match package/version pairs against the ecosystem's advisory API (e.g. Packagist's `security-advisories` endpoint for PHP; `npm audit`/OSV API for Node; OSV API covers most ecosystems from one source). Compare version ranges, not just names — a point release can drop out of range. Alert on the *delta* (new advisories since the last run), not the raw count, so a legacy app with a known large backlog does not drown the signal when something new and exploitable lands.
- **Verify:** each tracked app has a result newer than the last run; the summary distinguishes "new since last check" from "known backlog"; a deliberately outdated test package shows up with a nonzero count.
- **Don't:** assume OS patching covers the application; treat a framework's own security advisories feed as optional reading just because the distro's `apt-get upgrade` is green; let the backlog count alone trigger alert fatigue — alert on new entries.
- **See also:** SEC-WEB-7 (debug mode makes the outdated framework's errors visible to everyone); SEC-PATCH-21 (an old release needs a migration plan, not just alerts).

## Checklist for a patch window

1) Prioritize: KEV and exposure first; confirm fixes exist (SEC-PATCH-1).
2) `apt-get update` everywhere; list pending counts and list age (SEC-PATCH-2).
3) Back up host configuration and list pre-change versions off the machine (SEC-PATCH-20).
4) Check `/boot` space where a kernel is pending (SEC-PATCH-6).
5) Pause automation that starts/stops guests (SEC-PATCH-9).
6) Canary one machine; wait for a settled healthy result (SEC-PATCH-8).
7) Install packages without reboot, via a separate systemd unit, with `--force-confold` (SEC-PATCH-3, SEC-PATCH-4).
8) Verify: exit code, `dpkg --audit` empty, nothing pending (SEC-PATCH-5).
9) Roll the rest one at a time with post-checks; stop on first failure (SEC-PATCH-9).
10) Check what still runs old code; restart or reboot on schedule (SEC-PATCH-13, SEC-PATCH-14).
11) After rebooting a service-heavy guest: post snapshot equals pre snapshot; timed-out units reset and restarted (SEC-PATCH-28).
12) Rebuild and rescan images; accept at zero fixable criticals (SEC-PATCH-17, SEC-PATCH-18).
12b) Scan every app's lockfile against its ecosystem's advisory feed; this does not come from the OS-level scan (SEC-PATCH-29).
13) Re-run the scanner the next day, after the CVE database updates (SEC-PATCH-15).
14) Remove pause files and temporary units; delete scanner images and outputs.
15) Write the record (SEC-PATCH-20).
16) On hosts with old certbot: check `keys/` and `csr/` counts and the renewal timers (SEC-PATCH-26, SEC-PATCH-27).

## Glossary

- **KEV:** CISA Known Exploited Vulnerabilities catalog. Listing means exploitation in the wild; each entry has a due date.
- **Backport:** A distro fix applied to an older upstream version without changing the upstream version number. Scanners that compare version ranges can misreport it as vulnerable.
- **Canary:** The first machine patched on its own, used to detect problems before the rest are touched.
- **cgroup kill:** systemd stops every process in a service's control group when the service restarts. A job started through a service (such as the guest agent) dies if that service restarts mid-job. Avoid with `systemd-run`.
- **Fast scan (Vuls):** SSH scan without root that reads package lists only, no deep inspection.
- **Unfixed finding:** A CVE with no published fixed version; excluded with `--ignore-unfixed` for acceptance decisions and tracked separately.
- **Marker file:** A file such as `/var/log/<job>.last` containing `rc=<code>`, written when a background job ends, so the result does not depend on the launching session.
