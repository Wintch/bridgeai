---
title: Security guide (index)
scope: servers, sites, repos, credentials and AI assistants run by one person or a small team; the knowledge behind bridgeai's `sysadmin` pack
when_to_use: start here for any security task; find the doc for the situation at hand
related: [policies.md, patching.md, hardening-ssh-fail2ban-waf.md, firewall-and-ports.md, containers-and-images.md, detection-and-audit.md, publishing-without-leaks.md, static-sites-deploy-keys.md, web-exposure.md, wazuh-fim.md, backups-and-storage.md]
---
# Security guide

Reusable security knowledge: procedures, rules, lessons and tools. The `sysadmin` pack (`../SYSADMIN_PLAN.md`, `../SKILL_sysadmin.md`)
reads it: each of its checks names the rule it verifies, and the agent cites that rule ID when it reports or proposes a change.
It is written in a fixed shape so a person or an AI assistant can find the right rule quickly and cite it by ID.

## Find the doc for your situation
| Situation | Read |
|---|---|
| A CVE is announced, or it is in CISA KEV | [patching.md](patching.md) |
| A scanner (Vuls, Trivy, WPScan) reported findings | [patching.md](patching.md) |
| Planning a patch window or a reboot of a host/hypervisor | [patching.md](patching.md) |
| `/etc/letsencrypt/keys` or `csr` holds thousands of files; certbot retries a certificate another system serves | [patching.md](patching.md) (SEC-PATCH-26, 27) |
| Rebooting a guest with dozens of PHP-FPM pools; services failed with `timeout` after boot | [patching.md](patching.md) (SEC-PATCH-28) |
| An application has a lockfile (`composer.lock`, `package-lock.json`) and the OS-level scan says the host is clean | [patching.md](patching.md) (SEC-PATCH-29) |
| Creating, storing or rotating a password, token or key | [policies.md](policies.md) (SEC-POL-3 to 6) |
| Writing a monitoring agent's configuration, or publishing a shared one to many agents | [policies.md](policies.md) (SEC-POL-19, 20) |
| Giving or removing access for someone outside the team | [policies.md](policies.md) (SEC-POL-1, 2, 9) |
| A secret was pasted in a chat, log or commit | [policies.md](policies.md) (SEC-POL-10) |
| A page or file showed secrets to the internet (debug page, `.env`): since when, to whom, was it used | [detection-and-audit.md](detection-and-audit.md) (SEC-DET-22), then [policies.md](policies.md) (SEC-POL-10, 24) |
| Where a secret is repeated, one database user per app, dormant accounts and credentials stored inside others | [policies.md](policies.md) (SEC-POL-24 to 26) |
| A password or token is about to go into a command line, or an assistant read a credentials file | [policies.md](policies.md) (SEC-POL-22) |
| About to run a test, scan or one-off command on a customer's server | [policies.md](policies.md) (SEC-POL-21) |
| A security or pentest tool (offensive, AI-driven, or a fork) is proposed | [policies.md](policies.md) (SEC-POL-23) |
| A bot or AI agent must edit a site, or reports "done" | [policies.md](policies.md) (SEC-POL-7, 11) |
| Hardening SSH, fail2ban does not ban, slow login brute force, banning behind Cloudflare, tarpit, mini-WAF | [hardening-ssh-fail2ban-waf.md](hardening-ssh-fail2ban-waf.md) |
| Password SSH only from one country; a WAF jail locked out real users; an admin/API URL restricted by source behind proxies | [hardening-ssh-fail2ban-waf.md](hardening-ssh-fail2ban-waf.md) (SEC-HARD-12 to 14) |
| Changing firewall/routing rules, reviewing exposed ports, Docker ports vs ufw | [firewall-and-ports.md](firewall-and-ports.md) |
| A monitoring or SIEM agent port must be reachable from the internet | [firewall-and-ports.md](firewall-and-ports.md) (SEC-FW-13) |
| Hardening a container, tenant networks, databases in Docker, agent containers | [containers-and-images.md](containers-and-images.md) |
| Auditing who logged in, intrusion checks, alert design, whether to add a SIEM | [detection-and-audit.md](detection-and-audit.md) |
| A file-integrity database may be full; a config publish; silent FIM limits; an agent stopped or disconnected | [detection-and-audit.md](detection-and-audit.md) (SEC-DET-15 to 19) |
| A host turns out to have been compromised earlier; a high-level alert needs a verdict | [detection-and-audit.md](detection-and-audit.md) (SEC-DET-20, 21) |
| Installing a SIEM agent on a customer's server; forwarding SIEM alerts; file-integrity (FIM) rules, exceptions, full FIM database, group config publish | [wazuh-fim.md](wazuh-fim.md) |
| Telling a non-technical owner what the monitoring found | [wazuh-fim.md](wazuh-fim.md) (SEC-SIEM-14) |
| Making a repo public, a scan blocked a commit, a secret reached git | [publishing-without-leaks.md](publishing-without-leaks.md) |
| A bot or contractor edits a website; a publish "finished" but nothing changed | [static-sites-deploy-keys.md](static-sites-deploy-keys.md) |
| A certificate expires, a site still answers on HTTP, headers or versions a visitor sees, `/.git` exposed | [web-exposure.md](web-exposure.md) |
| A framework's debug mode or debug tools on a public host; a staging that shares secrets with production | [web-exposure.md](web-exposure.md) (SEC-WEB-7, 8) |
| An application's create/update/delete routes: is authentication really checked before the handler runs | [web-exposure.md](web-exposure.md) (SEC-WEB-9) |
| Copying a VM or a large dataset to a backup disk; a backup disk is slow or reports errors; offline backups; VM disk cache modes and readahead | [backups-and-storage.md](backups-and-storage.md) |

## Documents
| File | Status | Covers |
|---|---|---|
| [policies.md](policies.md) | ready | Access, credentials, secrets storage, rotation, third parties, AI agents, out-of-band confirmation, personal data, upstream secure path, baseline exceptions, publishing, keeping monitoring criteria off the monitored machine, publishing shared monitoring configuration, customer machines, secrets in assistant-recorded commands, vetting third-party offensive tools, where each secret is repeated, one database user per application, no dormant access |
| [patching.md](patching.md) | ready | KEV-first priorities, patching without reboot, canaries, apt/dpkg pitfalls, Vuls, Trivy, patch windows, release and runtime end of life, unattended production web servers and the alert when they stop patching, reboot checks for service-heavy guests, certbot key and request cleanup |
| [hardening-ssh-fail2ban-waf.md](hardening-ssh-fail2ban-waf.md) | ready | fail2ban on Debian 13, ModSecurity-based jails, banning behind Cloudflare, tarpits, slow login brute force, country-restricted password SSH, WAF false-positive review, source-restricted admin endpoints |
| [firewall-and-ports.md](firewall-and-ports.md) | ready | Dead-man switch for firewall changes, atomic rule loads, external port reviews, Docker `-p` vs ufw, allowlists for public agent-ingest ports |
| [containers-and-images.md](containers-and-images.md) | ready | Verifying real container hardening, image rebuilds, guest networks without LAN |
| [detection-and-audit.md](detection-and-audit.md) | ready | SSH access audits, intrusion checks, alert design, when to add a SIEM, silent file-integrity limits and config publishes, stopped agents, investigating a past compromise, alert triage, exposed secrets (window, readers, use, rotation order) and log retention |
| [wazuh-fim.md](wazuh-fim.md) | ready | Wazuh in operation (rule IDs `SEC-SIEM-n`): agents on customer servers, scan load, alert forwarding, upload-folder watch, exceptions, FIM database limits and silent failure modes, rule-change procedure, reporting to owners |
| [publishing-without-leaks.md](publishing-without-leaks.md) | ready | Secret scanning hooks, public vs internal repos, history rewrites |
| [static-sites-deploy-keys.md](static-sites-deploy-keys.md) | ready | Sites edited by bots through one-repo deploy keys and a separate publisher |
| [backups-and-storage.md](backups-and-storage.md) | ready | Verified backup copies (stream and file hashes, full read-back), backup-disk health and error recovery, throttled copies, trim before backup, cold-storage cycle, rotating verification, VM disk cache and readahead (rule IDs `SEC-STOR-n`) |
| [web-exposure.md](web-exposure.md) | ready | TLS and certificates, HTTPS only, security headers, version banners, private files under the web root, framework debug mode, staging apart from production, CDN origins |

## What goes here and what does not
- **Here (shared):** what to do and why, commands with placeholders (`<host>`, `<vmid>`, `<domain>`), lessons, checklists, tools and how to use them, policies.
- **Not here (private ops notes):** which host has which port open, per-host patch status, pending items and deadlines, who has access, where each credential lives, per-client findings, scanner results. Those stay in the operator's private repository. A lesson here states the general cause and the fix, not an incident or a measurement from a particular installation.
- **Never anywhere in git:** secret values (see SEC-POL-5 and SEC-POL-12).

## Conventions (for people and AI assistants)
- Every doc starts with YAML front matter: `title`, `scope`, `when_to_use`, `related`.
- Each doc owns one rule-ID prefix (`SEC-POL`, `SEC-PATCH`, `SEC-HARD`, `SEC-FW`, `SEC-CONT`, `SEC-DET`, `SEC-PUB`, `SEC-SITE`, `SEC-WEB`, `SEC-SIEM`, `SEC-STOR`); a new rule takes the next free number in its document.
- Rules have stable IDs (`SEC-POL-n`, `SEC-PATCH-n`, ...). Never renumber; retire a rule by marking it **Reserved** and saying, if there is one, which rule replaces it.
- Each rule uses the same fields: **Rule**, **Why**, **How**, **Verify**, **Don't**.
- Commands are copy-pasteable with placeholders in `<angle brackets>`; destructive steps say so.
- When a rule changes, say what changed in the commit message.
- AI assistants: cite the rule ID you are applying; if the docs and the situation disagree, stop and ask rather than improvise.
