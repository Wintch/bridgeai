> **Operator decision 2026-11-30: no email channel.** Channels: Telegram, own Web Push, ntfy as plan B. The email sections below are kept for reference only.

---
title: Reaching web-only people - one notify() with Telegram, an inbox, Web Push, email and ntfy
scope: how the bot (and the always-on machine) gets a person's attention when that person has no Telegram; what Open WebUI can and cannot do; own Web Push vs ntfy vs email vs others; the confirmer (S5) on the web; one notify(person, ...) abstraction and its build order
when_to_use: a feature has to write to a person on its own (reminder, job alert, night summary, task finished, approval) and the person may be web-only; choosing or adding a channel; before building the web side of the confirmer
related: [gateway.py (cmd_aviso, aviso_can_push), workers/worker.py (run_recordatorio), jobwatch.py, jobpush.py, ops/worker_notices.py, ops/key_check.py (sync_info_banner), ops/wake/waker.py (web_gone, send_idle_notice), router.py (strip_notices, JOB_PENDING), NOTICES.md, AGENDA.md, MESSAGING_FRONTS.md, STEP_UP_AUTH.md, ops/confirmer/README.md (branch feat/s5-confirmer)]
---
# Reaching web-only people

Status: research and design only. Nothing here is built, installed or tested. Facts about Open WebUI were read from its source at
the tag the stacks run; facts marked **UNVERIFIED** were not confirmed against a primary source or a real device.

## 1. The problem

A person who uses only the web chat (Open WebUI behind the stack's nginx; the web tier sleeps after 10 idle minutes and wakes on a page
load) cannot be reached by their bot. Today:

- `gateway notice at|in|done|arrival` refuses on a web-only stack (`aviso_can_push()` is "has a Telegram token").
- The agenda's `recordatorio` and `revista` send through the stack's own Telegram bot (`workers/worker.py run_recordatorio`); a
  web-only person's entry fails with `no_bot`.
- `/avisos diario|nuevo` (job alerts) and jobwatch ("tell me when it's done") deliver to Telegram; for a web-only person only the
  `noche` mode works, and only as a paragraph in front of the next answer.
- The confirmer (S5) answers `409 web_only`, and the stack falls back to the weak file.
- The waker's idle note becomes an Open WebUI banner, visible only while the web tier is up.

So everything that should start a conversation waits until the person happens to open the page, and some of it is refused outright.
"Never lose a message" is already met for some notices (worker notices, the night summary wait for the next turn), but nothing gets
the person's attention.

## 2. What Open WebUI gives us (v0.11.4, the stack's pinned image)

The stacks pin `ghcr.io/open-webui/open-webui@sha256:e8adae70...` (`stacks/docker-compose.stack.yml`); `ops/deliver` records it as
0.11.4. The Docker host was asleep during this research and was not woken to read the image label, so the version comes from the
repository. The latest upstream release is v0.13.5 (2026-11-25). Source read: the v0.11.4 and v0.13.5 tags on GitHub.

| Feature | What it really does | Useful for us? |
|---|---|---|
| Browser notifications (`settings.notificationEnabled`) | `new Notification(...)` from the page's JavaScript, only in the **last active tab** (`isLastActiveTab`), for a finished chat, a channel message or a calendar alert. **No service worker, no Push API, no VAPID**: grepping both tags for `pushManager`, `PushSubscription`, `vapid` finds nothing | Only while a tab is open. Does not solve "tab closed" |
| Service workers | Open WebUI registers none, and **unregisters every service worker of the origin** when it detects a new version or deployment id (`unregisterServiceWorkers()` in `src/routes/+layout.svelte`, on `beforeNavigate` after an update and in the version check) | A service worker of ours on the stack's own origin would be removed at each image update, and with it its push subscription (Push API: unregistering a registration deactivates its subscription). So our push must live on **another origin** |
| Inbox (bell in the sidebar, `ENABLE_NOTIFICATIONS`) | In-app list of comments, channel mentions, calendar alerts, failed automations | In-page only. No API to drop our own entries in it was found |
| Per-user webhooks (`ENABLE_USER_WEBHOOKS`, permission `features.webhooks`, both off by default) | Settings > Notifications: targets (URL + events `chat.finished`, `chat.failed`, `channel.message`, `calendar.alert`, `automation.run_failed`), delivery `away` (only when the user was not active in about 3 minutes) or `always` | Weak fit. (1) The default payload of `chat.finished` **includes the full answer text** (`data.message`); (2) URLs are SSRF-checked: a non-global address (our LAN) is refused unless `ENABLE_LOCAL_WEB_FETCH=true`, which also opens Open WebUI's own URL fetching to the LAN; a public URL sends the answer through the internet and the edge; (3) it only runs while the web tier is up. Our router already sees every turn end (section 7, step 4), so we do not need it |
| Channel webhooks (incoming) | `POST /api/v1/channels/webhooks/{id}/{token}` posts into a **channel** (Open WebUI's group chat), no auth beyond the URL | Not into a person's chat with their bot; channels are a separate feature we do not use |
| Chats REST API | `POST /api/v1/chats/new` (`{"chat": {...}}`), `POST /api/v1/chats/{id}` (update), `POST /api/v1/chats/{id}/pin`, for the **calling** user | Yes, with care: the stack's single Open WebUI account is the person's own (the same login `ops/key_check.py` already uses for banners). A pinned "🔔 Avisos" chat can be written on a web wake. It needs Open WebUI up, so it is written when the person comes, never by waking the Docker host |
| Banners (`/api/v1/configs/banners`) | Already used: key-alert and the idle note (`sync_info_banner`) | Yes: "Tenés N avisos" on a web wake |
| PWA manifest | `/manifest.json` (or `EXTERNAL_PWA_MANIFEST_URL`) | Installable, but without a service worker it cannot receive push |

Conclusion: Open WebUI can **show** notices to someone who opens the page (banner, a pinned chat, in-tab notifications), but it
cannot **reach** someone whose tab is closed. That part has to come from outside the stack, from a machine that does not sleep.

## 3. The options

Legend: effort = hours for this repo with selftests, not counting operator steps. "Always-on" = the always-on VM that already runs the
agenda runner and the workers (and is where the confirmer is meant to go); the Docker host is never woken to notify.

### 3.1 Own Web Push (VAPID) on a separate origin

A small service on the always-on VM: VAPID key pair, a subscribe page with a service worker and a manifest, a subscription store per
person, and a publish API on the LAN for the stacks and the workers. Public HTTPS name through the edge (placeholder
`avisos.<domain>`), separate from every stack's origin (section 2: Open WebUI removes service workers on its origin).

- **Tab closed:** yes. The browser's push service wakes the service worker, which must show a notification (`userVisibleOnly`).
  Limits: on desktop the browser process must be running (Chrome/Edge background mode, Firefox open; macOS Safari 16+ works without a
  home-screen install). If the device is offline longer than the message's TTL, the push is dropped (set a TTL per kind; the inbox keeps
  the real text anyway).
- **iOS/iPadOS:** 16.4 or later, and **only for a web app added to the Home Screen** (a manifest with `display: standalone`; a plain
  bookmark cannot ask); the permission request needs a tap on a button inside the installed app; "Don't Allow" is sticky. On iOS 26 the
  Add to Home Screen sheet has "Open as Web App" on by default (secondary source). Every push must show a notification.
  Sources: https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/ ,
  https://developer.apple.com/documentation/usernotifications/sending-web-push-notifications-in-web-apps-and-browsers
- **Android:** Chrome uses Google's push service (FCM) and needs Google Play services; a phone without them (de-Googled ROM) gets no
  push in Chrome **(UNVERIFIED for Firefox for Android)**. This is the case ntfy covers (3.4).
- **Privacy:** the payload is encrypted end to end to the browser (RFC 8291, `aes128gcm`); the request is signed with our VAPID key
  (RFC 8292) and sent over RFC 8030. The push service (Google for Chrome, Mozilla for Firefox, Apple for Safari, Microsoft for Edge on
  Windows **UNVERIFIED**) sees: our sending IP, the time, the padded payload size, TTL, Urgency and Topic headers, our VAPID public key
  and the JWT's `sub` contact, and which device the endpoint belongs to. It does not see the text. Rules: pad every payload to one fixed
  size, never put meaning in `Topic`, use a generic `sub` (`mailto:` of a service address or the site URL, never a person). Even so,
  the text we push is short and generic by default (section 5), because it shows on a lock screen.
- **Cost:** free (no per-message fee at any of the push services).
- **Dependencies:** always-on host, one public HTTPS name through the edge (TLS), a VAPID key pair kept secret on that host, a Python
  web-push library (`pywebpush` + `py_vapid`, MPL-2.0, on `cryptography`) or a hand-written RFC 8291 encoder (not worth the risk).
- **Binding the subscription to the person:** a one-time enrol link (`notify.py enrol-link <person>`, 24 h, single use) that the
  operator hands over, or that the stack asks the service for (per-stack bearer token, as the confirmer does) and shows in the chat.
  The agent being able to request an enrol link is acceptable for notices (it already holds everything a notice says); it is **not**
  acceptable for approvals (section 6).
- **Effort:** 12 to 16 h (service, page + service worker + manifest in es/ru/en, store, 404/410 clean-up, rate limits, selftests),
  plus about 2 h of real-device tests (an iPhone with the Home Screen app, an Android with Chrome, one desktop) and about 0.5 h of
  operator work on the edge name.

### 3.2 Email (opt-in)

- **Tab closed:** yes; how fast the person sees it depends on their mail app (push on most phones, not instant).
- **Platforms:** all.
- **Privacy:** the relay and the person's mailbox provider read the whole message (no end-to-end encryption in practice). So the body
  is always generic: "Tenés un aviso nuevo de tu asistente. Abrilo acá: <link to the chat>". Never the text, a time, a place or a
  job title. The address is personal data (Ley 25.326): explicit opt-in, purpose stated, removable with one command, kept only in the
  notify config on the always-on host.
- **Deliverability:** a home connection's IP is on consumer blocklists, so no own Postfix sending directly. A relay with SPF, DKIM and
  DMARC on our sender domain: Amazon SES (about USD 0.10 per 1,000), Brevo (free tier of a few hundred a day), Postmark/Mailgun (paid),
  or a personal Gmail with an app password (daily cap, ties the service to one account). Prices are from memory **(UNVERIFIED, check
  before choosing)**. At our volume (a few a day per person) every one of these is free or cents.
- **Cost:** about zero; operator time for the relay account and DNS records.
- **Effort:** 4 to 6 h (channel, template in three languages, opt-in/out, rate limit, bounce handling minimal), plus about 1 h of operator
  DNS work.
- **Role:** a fallback for a person who will not install anything, and for the rare desktop-only person whose browser is closed.

### 3.3 Telegram (the existing channel)

Unchanged for Telegram people: full text through the stack's own bot via the always-on Bot API server. It becomes one channel of
`notify()` instead of being called directly.

### 3.4 ntfy (self-hosted push server, with apps)

ntfy is a single Go binary; it has its own web app **with Web Push built in** (VAPID keys `web-push-public-key`/`web-push-private-key`,
HTTPS required), an Android app with instant delivery over its own connection (no Google services needed), and an iOS app.
Source: https://docs.ntfy.sh/config/

- **Tab closed:** yes (apps; Web Push in its web app).
- **iOS:** a self-hosted server reaches iPhones only through the upstream `ntfy.sh` relay (`upstream-base-url`): ours sends a poll
  request with the message id and the SHA-256 of the topic URL, ntfy.sh pushes a generic "New message" through Apple, and the app
  fetches the real message from our server. So ntfy.sh learns that a topic hash got a message at a time; no content. It is a dependency
  on a free third-party service.
- **Android:** instant delivery without Google (a foreground service, some battery), or through ntfy.sh's FCM.
- **Privacy:** messages sit on our server; access control must be `auth-default-access: deny-all` with a user and a read-only topic per
  person and a write token for the publisher. Content still short and generic by default (a lock screen is a lock screen).
- **Cost:** free.
- **Effort:** 4 to 6 h (install, ACL, per-person provisioning, the channel in `notify()`), plus an operator step per person.
- **Weak point:** onboarding. The person installs an app (or opens a second web app), types a server address, logs in with a second
  password and subscribes to a topic. For people who know nothing about code this is several steps that our own page does in one tap.
- **Role:** plan B if our Web Push fails on a person's phone (no Google services, an iPhone that will not keep the Home Screen app),
  and an option for a person who prefers an app.

### 3.5 Others, briefly

| Channel | Tab closed | Privacy | Cost | Verdict |
|---|---|---|---|---|
| Matrix (Element X) | yes | best on openness; optional E2EE | own homeserver (RAM) | A full second front, already assessed in MESSAGING_FRONTS.md; too heavy to be only a doorbell |
| Signal | yes | E2EE, but signal-cli needs a phone number and is unofficial | a number | No official bot API; the number is at risk of a ban. No |
| WhatsApp | yes | Meta sees metadata; templates reviewed by Meta | paid templates per message, business verification | The Business terms restrict general AI assistants (MESSAGING_FRONTS.md); a pure "you have a notice" template might be allowed, but the paperwork and per-message fee are not worth it now |
| SMS | yes | carrier plaintext; the number is personal data | about USD 0.05 or more per SMS to Argentina via Twilio-like APIs **(UNVERIFIED)** | Only if a person has nothing else; not planned |

### 3.6 Comparison

| | Own Web Push | ntfy | Email | Telegram |
|---|---|---|---|---|
| Works with the chat closed | yes | yes | yes (slower) | yes |
| iOS | 16.4+, Home Screen app only | app (via ntfy.sh relay) | yes | yes |
| Android | Chrome needs Google services | yes, also without Google | yes | yes |
| Desktop | browser must be running | browser/web app | yes | yes |
| Third party sees | push vendor: time, size, device; no text | ntfy.sh (iOS only): topic hash, time | relay + mailbox: everything | Telegram: everything |
| Onboarding | one link, one tap (iOS: add to Home Screen first) | install app, server, login, topic | type an address | already there |
| Effort | 12-16 h | 4-6 h | 4-6 h | 0 (refactor only) |
| Needs | always-on host + public HTTPS name | same | relay account + DNS | nothing new |

## 4. One `notify()` for everything

Every place that today sends to Telegram on its own, or refuses for a web-only person, calls one function on the always-on VM:

```
notify(person, kind, text, link=None, level="normal", dedupe=None, ttl=None)
```

- `person`: the stack name (one person per stack). `kind`: `recordatorio`, `trabajo_listo`, `ofertas`, `resumen_noche`, `revista`,
  `aviso_fin`, `aviso_llegada`, `aprobar`, `respuesta_lista`, `worker`. `level`: the NOTICES.md levels (critical / normal / detailed),
  compared with the person's verbosity, so `notify()` also applies "quiet about the machinery".
- **Step 1, always: the inbox.** The full text is appended to the person's inbox on their always-on space (`/workdir/.inbox/`, one JSON
  file per notice, 0600, the same NFS folder the agenda uses). This is the record; nothing is lost if every push fails.
- **Step 2: the channels**, in the person's order from the notify config on the always-on host, e.g. `["telegram"]`,
  `["webpush", "email"]`, `["webpush", "ntfy"]`, with quiet hours and the language. The first channel that accepts the message is
  enough; `email` is only tried if no push channel delivered within its window.
  - `telegram`: the full text, with the "🕖 Programado · <label>" header where AGENDA.md requires it (exactly today's message).
  - `webpush`, `ntfy`, `email`: a **generic line per kind** in the person's language ("🕖 Tenés un recordatorio", "✅ Terminó tu
    tarea", "💼 Hay ofertas nuevas", "🔐 Tu asistente te pide una aprobación") plus a link to their chat. Option per person,
    `preview: true`, for `webpush` only: the reminder's own text (at most 120 characters) in the encrypted payload. It shows on the
    lock screen, so it is off by default; never for `email` (the relay reads it).
- **Who calls it, and how:** a LAN API on the always-on VM (`POST /notify`, the source address allow-listed, a bearer token per stack
  whose sha256 only the VM keeps: the confirmer's pattern), plus a local Python import for the workers that run on that same VM.
  - `workers/worker.py run_recordatorio` and the revista send: `notify(stack, "recordatorio", text, ...)` instead of
    `revista_job.send_telegram` (the Telegram channel keeps the current code).
  - `gateway notice`: `aviso_can_push()` becomes "the person has any channel" (asked once from the notify API, cached); `at`/`in` are
    already agenda entries; `fin`/`llegada` are read by jobwatch, whose output today is a Hermes cron delivered to Telegram: for a
    web-only stack jobwatch posts to `notify()`.
  - jobpush (`/avisos diario|nuevo`): the same, `kind=ofertas`, the count only in the push, the list in the inbox.
  - The night summary and worker notices: they already wait in files; `notify()` adds the doorbell.
  - The router: `respuesta_lista` when a turn ends and the waker says no tab is open (section 7 step 4).
  - The confirmer: `aprobar`, attention only (section 6).
- **Showing the inbox on the web:** on a wake with reason `web` (an `on_wake.d` hook, as the job summary hook does): a dismissible
  banner "Tenés N avisos nuevos" (`sync_info_banner`) and a pinned "🔔 Avisos" chat in Open WebUI with the notices as assistant
  messages (`POST /api/v1/chats/new` the first time, then `POST /api/v1/chats/{id}`). The router keeps putting unread ones in front of
  the next answer, as for worker notices, and marks them read. All of this runs only when the person comes: it never wakes the host.
- **Logging:** one metadata line per notice (person, kind, channel, result, latency). Never the text, a link token or an address.

## 5. What a push may say

| Channel | Default content | With `preview: true` |
|---|---|---|
| Telegram | the full text, as today | n/a |
| Web Push | generic line per kind + link | the reminder text, at most 120 characters (encrypted to the device) |
| ntfy | generic line per kind + link | not offered (iOS goes through a relay; the message sits on a server) |
| Email | "Tenés un aviso nuevo de tu asistente" + link | never |

The link opens the person's own chat address; opening it is a human wake, which the waker allows. A link never carries a token that
grants anything (approvals: section 6).

## 6. The confirmer (S5) on the web

SEC-POL-13: the yes must come through an interface the agent cannot drive, checked outside its container, single use, bound to the
person. Two candidates for a web-only person:

| | Push with an "Approve" link | Passkey page (WebAuthn) on the confirmer's own origin |
|---|---|---|
| Who can approve | whoever holds the link: it is a bearer token (forwardable, visible on a lock screen, readable from browser history) | only the enrolled authenticator, after biometrics or PIN (`userVerification: required`) |
| Bound to the person | only as strongly as the subscription's enrolment. If the agent can request an enrol link (3.1), it can subscribe its own endpoint and receive the approve link: **self-approval** | the credential was enrolled out of band; the agent never holds it |
| Bound to the action | a token per request | the challenge is `hash(request id ‖ summary hash ‖ expiry)`, so the signature covers that exact request (STEP_UP_AUTH.md section 5) |
| Phishing | a look-alike page can collect the click | origin-bound: a look-alike page gets nothing |
| Effort | small on top of 3.1 | 12 to 20 h (py_webauthn, enrolment, page, tests on real phones) |
| Level (STEP_UP_AUTH.md) | below the Telegram button | medium and high |

**Recommendation:** push is the doorbell, never the approval. `notify(person, "aprobar", ...)` says "🔐 Tu asistente te pide una
aprobación" and opens the confirmer's page on its own origin (placeholder `confirma.<domain>`, separate from `avisos.<domain>` so a
bug in the notices page cannot run script on the approval origin); the person approves there with a passkey. The notification click
opens a fixed address chosen by our own service worker, not a link from the chat, which keeps the "bookmarked address" property of the
S5 design note. Enrolment of the passkey must not go through anything the agent can reach (the `/keys/` page runs inside the Hermes
container): the operator hands over a one-time enrol link out of band (open question 6). WebAuthn inside an iOS Home Screen web app is
**UNVERIFIED**; the page also works in the normal browser, which is the safe default.

Until the passkey page exists, a web-only person keeps today's behaviour (no confirmer; `/produccion` falls back to the weak file,
logged), and the push only tells them that something is waiting.

## 7. Build order and effort

| Step | What | Effort (h) | Depends on |
|---|---|---|---|
| 0 | `notify()` on the always-on VM: inbox write, Telegram channel (current sends moved behind it), per-person config, LAN API with per-stack tokens, metadata log, selftests | 6-8 | nothing new |
| 1 | The inbox on the web: banner + pinned "🔔 Avisos" chat on a web wake, router marks read; `gateway notice`, agenda `recordatorio`, jobwatch and jobpush stop refusing a web-only person and say "te lo dejo en Avisos" | 5-7 | step 0 |
| 2 | **Own Web Push** (3.1): the first push channel for web-only people | 12-16 + 2 device tests + 0.5 operator | step 0, a public name through the edge |
| 3 | Email channel, opt-in, generic body (3.2) | 4-6 + 1 operator (DNS, relay) | step 0, relay account |
| 4 | `respuesta_lista`: the router sees a turn end, the waker's `web_gone` says no tab is open, `notify()` rings | 3-4 | steps 0 and 2 |
| 5 | ntfy as an optional channel (3.4), only when a person needs it | 4-6 | step 0 |
| 6 | Confirmer passkey page (section 6, STEP_UP_AUTH.md section 5) | 12-20 | confirmer installed; device tests |

Steps 0 to 2 are what changes a web-only person's experience: about 25 to 33 hours with tests. Steps 0 and 1 alone already remove every
refusal (nothing is lost, everything waits in Avisos), but they do not ring.

**Why own Web Push first, and not ntfy:** the onboarding is one link and one tap in the person's language (on iOS, add to Home Screen
first), with no second app or password, and the push vendors see no content. ntfy is cheaper to stand up but asks every person for
several technical steps. ntfy stays as plan B for a phone where Web Push does not work (no Google services, an iPhone that will not
keep the Home Screen app).

## 8. Open questions for the operator

1. The public name for the notices page (`avisos.<domain>`) and, later, for the approval page (`confirma.<domain>`): which domain,
   and does the edge proxy them to the always-on VM?
2. Which always-on VM runs `notify()`: the one with the agenda runner and the workers (simplest: same NFS view of `/workdir`), or the
   confirmer's VM?
3. Lock-screen text: generic only for everyone, or `preview: true` (the reminder's own text) for people who ask for it?
4. Email: wanted at all? If yes, which relay (SES, Brevo, other) and which sender domain?
5. Enrolment of a device for notices: an operator-delivered link only, or also self-service from the chat ("activá los avisos en este
   teléfono")?
6. Enrolment of a passkey for approvals: delivered how, out of band? Synced passkeys acceptable for now (STEP_UP_AUTH.md question 31)?
7. Default quiet hours (proposal: 23:00 to 08:00 in the person's time zone, critical notices excepted), and whether Telegram people also
   get Web Push or keep one channel.
8. ntfy for people who prefer an app, with the iOS relay through ntfy.sh (it sees a topic hash and a time)?
9. The pinned "🔔 Avisos" chat: if the person types in it, it is a normal Hermes session; fine, or should it be read-only (banner
   only)?

## 9. Sources

- Open WebUI source, tags v0.11.4 and v0.13.5: `src/routes/+layout.svelte` (notifications, `unregisterServiceWorkers`),
  `backend/open_webui/utils/notifications.py` and `utils/webhook.py` (user webhooks, delivery modes, payload), `utils/middleware.py`
  (`publish_chat_finished_event`, includes the answer text), `retrieval/web/utils.py` (`validate_url`, non-global addresses refused
  unless `ENABLE_LOCAL_WEB_FETCH`), `routers/chats.py` (chat API), `routers/channels.py` (channel webhooks).
  https://github.com/open-webui/open-webui
- Open WebUI docs: https://docs.openwebui.com/features/chat-conversations/chat-features/notifications ,
  https://docs.openwebui.com/features/administration/webhooks
- Web Push: RFC 8030, RFC 8291, RFC 8292 (https://datatracker.ietf.org/); W3C Push API https://www.w3.org/TR/push-api/ ;
  https://web.dev/articles/push-notifications-faq
- iOS: https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/ ,
  https://developer.apple.com/documentation/usernotifications/sending-web-push-notifications-in-web-apps-and-browsers ;
  iOS 26 "Open as Web App" default: https://documentation.onesignal.com/docs/web-push-for-ios (secondary)
- ntfy: https://docs.ntfy.sh/config/
- In this repository: MESSAGING_FRONTS.md (Matrix, Signal, WhatsApp), STEP_UP_AUTH.md (passkeys), NOTICES.md (levels), AGENDA.md,
  ops/confirmer/README.md on branch feat/s5-confirmer.
