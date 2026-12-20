---
title: What a website shows to anyone (TLS, HTTPS, headers, banners, private files)
scope: any public website or web app a person or team runs, behind a CDN or not
when_to_use: launching a site; a certificate is about to expire; reviewing what a site tells a visitor; the sysadmin pack's `web` check reported something
related: [README.md, hardening-ssh-fail2ban-waf.md, publishing-without-leaks.md, static-sites-deploy-keys.md]
---
# What a website shows to anyone

Everything here can be seen by any visitor with a browser, so it is the first thing a scanner reads. The `web` check of the
`sysadmin` pack reads exactly this (SEC-WEB-1 to 4) and nothing more. SEC-WEB-5 probes paths, so it needs proof that the
site is yours.

## Quick reference
| Situation | Rule |
|---|---|
| Certificate expiring, expired or not matching the name | SEC-WEB-1 |
| The site still answers on plain HTTP | SEC-WEB-2 |
| Missing security headers | SEC-WEB-3 |
| The server says its version | SEC-WEB-4 |
| `/.git/`, `/.env` or a directory listing is reachable | SEC-WEB-5 |
| The site is behind a CDN | SEC-WEB-6 |
| A framework's debug page or debug tools answer from the internet (staging too) | SEC-WEB-7 |
| A staging or test site shares secrets, databases or a host with production | SEC-WEB-8 |
| An app's write routes (create/update/delete) under `/api` or an admin prefix | SEC-WEB-9 |

## Rules

### SEC-WEB-1: A valid certificate, renewed by itself, checked from outside
- **Rule:** the certificate matches the name, chains to a public CA, renews automatically and has more than 14 days left. Only
  TLS 1.2 and 1.3 are offered.
- **Why:** an expired certificate takes the site down for every visitor, and automatic renewal fails silently (a DNS change,
  a moved web root, a port 80 that a new firewall rule closed).
- **How:** `certbot renew --dry-run` (or the CDN's own certificate). In nginx: `ssl_protocols TLSv1.2 TLSv1.3;`.
- **Verify:** `echo | openssl s_client -connect <domain>:443 -servername <domain> 2>/dev/null | openssl x509 -noout -enddate -subject`.
  Then `openssl s_client -connect <domain>:443 -tls1_1` must fail.
- **Don't:** trust the renewal cron because it exists; read the expiry date from outside.

### SEC-WEB-2: HTTPS only: redirect port 80, then HSTS
- **Rule:** plain HTTP answers only with a permanent redirect to `https://` (or the port is closed). HTTPS sends
  `Strict-Transport-Security: max-age=31536000` (180 days at least).
- **Why:** a page served over HTTP can be read and changed on the way; HSTS makes the browser skip HTTP on the next visits.
- **How:** nginx `return 301 https://$host$request_uri;` on port 80; `add_header Strict-Transport-Security "max-age=31536000" always;`.
- **Verify:** `curl -sI http://<domain>/` gives 301/308 with `Location: https://...`; `curl -sI https://<domain>/ | grep -i strict`.
- **Don't:** add `includeSubDomains` or `preload` before every subdomain serves HTTPS: browsers enforce it for months.

### SEC-WEB-3: The three cheap headers, plus a CSP when you can
- **Rule:** `X-Content-Type-Options: nosniff`, framing limited (`X-Frame-Options: SAMEORIGIN` or CSP `frame-ancestors 'self'`)
  and `Referrer-Policy: strict-origin-when-cross-origin`. A `Content-Security-Policy` when the site's scripts are known.
- **Why:** they block MIME sniffing, clickjacking and leaking full URLs to other sites, at almost no cost. A CSP limits what an
  injected script can do.
- **How:** `add_header ... always;` in the server block. In nginx, an `add_header` inside a `location` replaces all the
  inherited ones, so repeat them there.
- **Verify:** `curl -sI https://<domain>/` and read the headers.
- **Don't:** copy a strict CSP from another site without testing; it breaks pages silently. Start with
  `Content-Security-Policy-Report-Only`.

### SEC-WEB-4: Do not advertise versions
- **Rule:** no version in `Server`, no `X-Powered-By`, no generator tag that names a CMS version.
- **Why:** a version string turns a CVE list into a target list; scanners grep for it.
- **How:** nginx `server_tokens off;`, PHP `expose_php = Off`, remove `X-Powered-By` in the app or the proxy
  (`proxy_hide_header X-Powered-By;`).
- **Verify:** `curl -sI https://<domain>/ | grep -iE '^(server|x-powered-by):'`.
- **Don't:** treat hiding the version as patching. It only removes the easy match, so patch as well (SEC-PATCH-1).

### SEC-WEB-5: Nothing private under the web root
- **Rule:** `/.git/`, `/.env`, backups (`*.sql`, `*.zip`, `*.bak`) and directory listings are not reachable.
- **Why:** an exposed `.git` gives away the whole source and its history; an exposed `.env` gives away the keys.
- **How:** deploy only the built files (never the repo); `autoindex off;`; deny dotfiles
  (`location ~ /\.(?!well-known) { return 404; }`; see the mini-WAF in SEC-HARD-10).
- **Verify:** `curl -s -o /dev/null -w '%{http_code}\n' https://<domain>/.git/HEAD`, `/.env` and `/` of a folder with no index
  must not be 200.
- **Proof first:** these are probes, so the `sysadmin` pack runs them only on a site that holds its token at
  `/.well-known/bridgeai-sysadmin.txt` or in a DNS TXT record.

### SEC-WEB-6: Behind a CDN, check the origin too
- **Rule:** read the headers both through the CDN and at the origin. Allow only the CDN to reach the origin.
- **Why:** the CDN may add or hide headers, so the public view is not the origin's. An origin open to everyone skips the CDN's
  protections, and its real address leaks through old DNS records and certificate logs.
- **How:** firewall the origin's 80/443 to the CDN's published ranges, or use the CDN's tunnel. Ban in nginx, not iptables
  (SEC-HARD-6).
- **Verify:** `curl -sI --resolve <domain>:443:<origin-ip> https://<domain>/` from outside the CDN.

### SEC-WEB-7: Debug mode is off on every host the internet can reach, staging included
- **Rule:** an application reachable from the internet runs with its framework's debug mode off and its debug tools absent
  or restricted by source: Laravel `APP_DEBUG=false` and `APP_ENV=production` (no Ignition, Telescope or Horizon open to
  all), Django `DEBUG = False`, Symfony `APP_ENV=prod` (no profiler), Rails production mode, Flask/Werkzeug without the
  debugger, PHP `display_errors = Off`. This applies to staging, test and demo hosts as much as to production.
- **Why:** a framework's debug error page shows the environment it runs in: the application key, database passwords,
  OAuth client secrets, mail and API keys. A page that fails on every visit shows that environment to every scanner that
  passes, and a password on it is often valid for other databases on the same host (SEC-POL-25). Hidden hostnames do not help: scanners list new names from certificate transparency logs within hours.
  Some debug consoles (the Werkzeug debugger, old Ignition with a known CVE) also run code.
- **How:**
  - Set the production values in the environment file, then rebuild the cached config (`php artisan config:cache`,
    or restart the service) so the change is really loaded; install without development packages
    (`composer install --no-dev`, no `django-debug-toolbar` in production requirements).
  - Sweep every application on the host, not only the one you were told about:
    `sudo grep -lsE '^APP_DEBUG=(true|1)' /var/www/*/.env /var/www/*/*/.env` (adapt the paths and the variable per framework).
  - At the proxy, deny the debug endpoints to everyone outside an allowlist (`/_ignition/`, `/telescope`, `/horizon`,
    `/_profiler`, `/__debug__/`, `/console`).
- **Verify:** from outside, make one request that fails (a route that does not exist, a POST without the form token) and
  check the body has no stack trace or environment: `curl -s -X POST https://<domain>/<path> | grep -ciE 'whoops|ignition|traceback|werkzeug|APP_KEY|DB_PASSWORD'`
  gives `0`. In the access log, a debug endpoint answers only 403/404.
- **Don't:** leave debug on "for an hour" on a public host; reason "it is only staging"; take one fixed app as proof that
  the others on the same host are fixed.
- **Proof first:** like SEC-WEB-5, this sends probes, so the `sysadmin` pack runs it only on a site that proved it is yours.

### SEC-WEB-8: A staging that shares secrets, databases or a host with production is production
- **Rule:** a staging, test or demo site gets its own credentials (application key, database user, OAuth clients, API keys)
  and a database user that cannot reach production data, and it is closed to the public (HTTP basic auth or a source
  allowlist). Where that is not possible yet, it follows every production rule (patching, debug off, monitoring) and the
  exception is written down with an owner and an end date (SEC-POL-18).
- **Why:** staging is usually the weakest site on the host (debug on, old code, nobody watching), and an attacker does not
  care which site leaked the key that opens production. A common shape: a production application and its staging copy
  served from the same directory, sharing one environment file.
- **How:** separate environment files per site, generated values for staging; a staging database user granted only on the
  staging database (SEC-POL-25); `auth_basic` or `allow`/`deny` in the staging server block; `noindex` is not access control.
- **Verify:** no secret value is the same between staging and production: compare hashes, never print the values
  (`sha256sum` of each value, line by line); from an address outside the allowlist, the staging site answers 401 or 403.
- **Don't:** copy the production environment file to staging "to get it working"; point staging at the production database.

### SEC-WEB-9: Every write route is checked by code, not guessed from its path
- **Rule:** for each route that creates, updates or deletes data, read the controller and the middleware chain that actually
  reaches it (framework route list + the route group's middleware + the controller's own `__construct`/`middleware()` calls) and
  confirm an authentication check really runs before the handler's body. A route living under `/api`, `/admin` or a
  name that sounds administrative is not evidence of this; only the code is.
- **Why:** a route group's name or prefix describes intent, not enforcement. A framework's "api" middleware group commonly
  carries only throttling and model binding — no authentication unless a guard middleware (`auth:api`, `auth:sanctum`, a
  custom gate) is explicitly attached to that route or group. A controller with no `__construct` and no `middleware()` call
  runs its body for anyone who can reach the URL, with no login, token or session required, no matter how administrative its
  name sounds. This kind of gap does not show up in TLS, header or debug-mode checks (SEC-WEB-1 to 7): the endpoint behaves
  exactly as designed, it is just reachable by the wrong audience. It can survive a long time undetected, because nothing
  short of reading the code or trying the request reveals it, and a site that otherwise "works fine" gives no signal.
- **How:**
  - List every route: `php artisan route:list` (Laravel), `python manage.py show_urls` (Django), the framework's equivalent.
  - For each write route (POST/PUT/PATCH/DELETE, or a GET that deletes/exports), trace its middleware stack to the actual
    auth/guard middleware, not just a group name; then open the controller and confirm it does not bypass that check
    (no alternate route to the same action, no debug/test route left registered).
  - Where a parameter selects a resource, model or database connection by name (a `{site}`/`{db}`-style segment passed to a
    lookup function), confirm it is validated against an explicit allowlist, not passed straight through to the lookup.
- **Verify:** from an unauthenticated session (no cookie, no token, no prior request), send one request to the route with the
  minimal method and a harmless payload; it must fail with 401/403, never execute. Check the access log for the same route
  historically: any 200 to a write route from outside the known admin IPs/session patterns is a finding on its own,
  independent of whether the live test still reproduces it.
- **Don't:** trust a route's name, prefix or "it's meant for the admin panel" as proof it is protected; test only the routes
  you were told about — sweep the whole route list; assume a passing debug-mode check (SEC-WEB-7) means the routes
  behind it are safe too, they are independent failures.
- **Proof first:** like SEC-WEB-5 and SEC-WEB-7, the verify step sends a request, so run it only against a site you have
  permission to test, and prefer the access-log check (no live request needed) when in doubt.
- **See also:** SEC-PATCH-29 (an outdated framework version is a separate, compounding risk on the same app).
