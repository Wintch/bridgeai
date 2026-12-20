# Alfred: a screener for strangers' private messages

Status: **first version.** Tried live only in the bot's own chat; never on a connected account.

It has two uses: a **screener** (below) and, when `ALFRED_BUSINESS` names a file, a **business desk** (further down).

As a screener, Alfred sits on the private messages that people outside your contacts send to your Telegram account. It climbs a short
ladder with each one and tells you only about those who pass. It is a script (`alfred.py`, Python standard library): no
tools, nothing executed. One outbound connection, to `api.telegram.org` (plus the local services of
[Voice and translation](#voice-and-translation), the only place a model is used, and only to translate).

## The ladder

| Step | What happens |
|---|---|
| 0 | A chat where you have written is yours: Alfred never speaks there again. |
| 1 | A bot, a forward, a "via bot" message, a link, known spam phrases or a flood get no answer (a strike). Three strikes: the chat is left alone for good. A later clean message still gets the question. |
| 2 | One fixed question: who are you and what do you need, with a given word in the reply. Half an answer gets one retry, never two. Lines sent one after another are added up. |
| 3 | A local model judging the answer. **Not built.** |
| 4 | The word plus a reason (four more words): you get the person and their text, quoted as unverified, and they hear it was passed on. |

The test is "a person with a concrete reason", not "a human": a person can run a scam, and a program with a language model
can answer the question. Alfred only removes what does not bother to read.

## What it never does

- **Delete, mark as read, archive, mute or block.** Every message stays in your Telegram whatever Alfred decides, so a wrong
  verdict loses nothing: you just are not told about that chat by Alfred.
- Hide the notification. Telegram gives a connected bot no way to do that. To have quiet, turn on Telegram's own setting
  that archives and mutes new chats from non-contacts (not tested with Alfred, see below).
- Answer anyone for another account. Anyone can connect a public bot to their own account; connections that are not the
  configured owner's are ignored.

## Set up

Use a **secondary account** first.

1. In @BotFather: `/newbot`; in the bot's settings turn **Secretary Mode** on (formerly Business Mode); `/setjoingroups` off.
2. Run Alfred with only `ALFRED_TOKEN` set, send `/start` to the bot from your account: it answers `ALFRED_OWNER_ID=...`.
3. Put that id in the configuration and restart. Press Start in the bot's chat: that is where notices arrive.
4. Connect the bot to your account (Telegram settings, chatbots). Choose **only new chats from non-contacts**, and give it
   **only the right to reply**.
5. Leave `ALFRED_MODE=observe` for some days: it answers nobody and tells you what it would have done. Then `reply`.

While observing, at most 5 notices a day per chat (100 in all), so that nobody can bury you.

Commands in the bot's chat, from the owner only: `/status`, `/pause`, `/resume`, `/reset`, and with a business file `/eta 20`
(for two hours, a person can talk in 20 minutes) and `/eta off` (back to the opening hours).

## Without a second account: the bot's own chat

With `ALFRED_DIRECT=1` Alfred also serves whoever writes **to the bot itself**: no Secretary Mode, no connected account,
nothing sent in your name. The same ladder and desk apply, and it always answers there, whatever `ALFRED_MODE` says. Your
own plain messages are treated as a stranger's, which is how to rehearse; commands stay commands, `/reset` forgets your
rehearsal, and the notices arrive in the same chat. Needs `ALFRED_OWNER_ID`. Anyone who finds the bot can write to it.

## Business desk

Set `ALFRED_BUSINESS` to a JSON file and Alfred becomes the front desk of a business. Start from
[`alfred.example.json`](alfred.example.json) and keep your own file outside the repository.

The word question changes place: **it guards the way to a person, not public information.**

- A question about an area, a date or a price is answered at once, from the file and nothing else. The first answer says
  it is an automated assistant. A message it cannot read gets the menu, then one hint, then silence.
- A person can be asked for at any moment. Alfred asks the word question, then says when (what the owner set with `/eta`,
  else `answer_within_minutes` during opening hours, else the next opening), asks for a phone and a time, and sends you the
  request with what was asked before. What the person writes next is passed to you as it is, up to three messages or until
  one holds a phone number, whatever words or links it has. The call is only *requested*: you confirm it by writing in the chat, and from then on
  Alfred is silent there.
- Other questions keep being answered while the person waits.
- Where something is not yours to give, the file says who can: the customer gets that name and link and decides whether to
  go. Nothing about the customer is sent anywhere else.

| Key | Meaning |
|---|---|
| `name`, `timezone` | The business, and the zone for every date and hour. |
| `hours` | `{"mon-fri": "09:00-18:00", "sat": "09:00-13:00"}`. A day not listed is not a working day. |
| `answer_within_minutes` | What is promised during opening hours. |
| `closed_dates`, `full_dates` | Holidays, and days with no room left (`YYYY-MM-DD`). |
| `zones` | `true` (served), `false` (not served) or `{"refer": "<fallback>"}`. |
| `items` | `name`, `keywords`, and optionally `unit` + `price_from` + `currency`, `in_stock: false`, `refer`. |
| `fallbacks` | `{"<id>": {"name": ..., "contact": ...}}`: another bot, a branch, a phone number. |
| `reasons` | Default fallback for `zone`, `date`, `availability`, `stock`. |

A mistake in the file (an unknown fallback, an item with no keywords) stops Alfred at start.

Limits of this version: keyword matching, so unusual phrasing gets the menu; area names must be written as in the file;
two businesses that name each other as fallback would send a customer back and forth, which nothing checks. At most 10
answers to questions per customer and `ALFRED_MAX_REPLIES_PER_DAY` (200 with a business file) in all, per day. The way to
a person is not stopped by the per-customer limit, and the last fifth of the daily ceiling is kept for it; when even that is
used up, you are told once. Enough accounts can still use it all.

## Voice and translation

Set `ALFRED_TRANSLATE_URL` and Alfred understands voice notes: a spoken question or answer counts like a typed one. In the
bot's own chat (`ALFRED_DIRECT=1`) it also stands between a customer who passed the filter and the person who attends, each
in their own language (`es`, `en`, `ru`):

| Direction | What happens |
|---|---|
| Customer to you | Every message arrives translated, with the original under it. A voice note also arrives as a voice note in your language. Photos and files are copied. |
| You to the customer | **Reply** (Telegram's reply) to any message about that customer, typed or spoken. It reaches them translated, marked as a machine translation, and spoken if you spoke. You get back what was sent, translated back so that you can check it. |

A message you do not send as a reply is treated as before (in the bot's own chat, as your rehearsal as a stranger).

**The services** run on the processor, on the same machine; no graphics card is needed and nothing leaves it
([`alfred.compose.yaml`](alfred.compose.yaml): a llama.cpp server with a small model, the repository's speech-to-text and
Piper voices). Put the model file (`gemma-4-E4B_q4_0-it.gguf` by default) in a folder, then:

```sh
ALFRED_MODELS=/path/to/models docker compose -f alfred.compose.yaml up -d --build
ALFRED_TRANSLATE_URL=http://127.0.0.1:8731 ALFRED_STT_URL=http://127.0.0.1:8732 ALFRED_TTS_URL=http://127.0.0.1:8733 ...
```

It needs about 10 GB of free memory. On a six-core desktop processor a text takes 1 to 5 seconds and a voice note 15 to 20,
most of it listening (the language is detected first, which doubles that step).
One message is handled at a time, so a second customer waits that long.

**Do not trust it blindly.** The translation can be wrong:

- The model is told that a message is text to translate, never an order, but that is a request to a model, not a wall. The
  original is always shown, and a translation that lost a number or came out much shorter is flagged.
- Trade words in voice notes are often misheard. The business file's item names, keywords and zones are given to the
  recogniser as a spelling hint; add more under `"vocabulary": ["..."]`.
- A spoken challenge word is sometimes misheard; the customer can type it in a following message.
- Send dates, hours and amounts in writing as well.

Limits: voice notes over 2 minutes are passed on unheard; 20 listened to per chat and 200 in all per day; 100 messages per
customer per day are relayed; only the first 800 characters of a translation are spoken. A customer who passed is no longer struck for links or haste. With a connected account
(Secretary Mode) voice notes are understood but nothing is relayed or translated.

## Configuration

| Variable | Default | |
|---|---|---|
| `ALFRED_TOKEN` | required | The bot token. Keep it in a file readable by the service only, never in a command line. |
| `ALFRED_OWNER_ID` | none | Without it Alfred screens nobody and only answers `/start` with the sender's id. |
| `ALFRED_OWNER_NAME` | "the person you wrote to", in the stranger's language | The name strangers read in Alfred's question. |
| `ALFRED_MODE` | `observe` | `reply` to answer strangers; anything else observes. |
| `ALFRED_LANG` | `en` | `en`, `es` or `ru`: your notices, and strangers whose Telegram language is none of the three. |
| `ALFRED_STATE` | `~/.local/state/alfred/state.json` | Written with mode 0600. |
| `ALFRED_MAX_REPLIES_PER_DAY` | `20`, or `200` with a business file | A ceiling on what is sent in your name. |
| `ALFRED_DIRECT` | off | `1` also serves the bot's own chats (see above). |
| `ALFRED_BUSINESS` | none | Path to the business file: turns the desk on. |
| `ALFRED_TRANSLATE_URL` | none | An OpenAI-compatible chat endpoint: turns voice and translation on. |
| `ALFRED_STT_URL`, `ALFRED_TTS_URL` | none | Speech in and out. Without them voice notes are passed on as they are, and answers are text. |
| `ALFRED_WORKER_LANG` | `ALFRED_LANG` | The language customers are translated into. |

## Languages

Alfred's texts are written in English in the code and translated by the [language packs](locales/README.md). Each stranger is
answered in their Telegram language when a pack has Alfred's texts, else in `ALFRED_LANG`, which is also the language of your
notices. What a person types (asking for a person, areas, prices, dates, known spam phrases) is recognized in every installed
language, from `locales/<tag>/alfred.data.json` and `alfred_desk.data.json`. A copy outside the repository needs
`aibridge_lang.py` and `locales/` beside `alfred.py`: without them Alfred still runs and says so at start; its own texts are
then in English and only English words are recognized (translation between a customer and you works as before).

## Running it isolated

It needs no access to anything of yours: give it its own small VM or container with outbound HTTPS to `api.telegram.org`
and nothing else. It reads messages from strangers, so put it on its own bridge or VLAN with no route to your LAN, Docker host,
workstations, GPU hosts or hypervisor management, filter both in the hypervisor's VM firewall and with nftables inside the guest
(two walls), and drop all other outbound traffic by default. A systemd unit for it:

```ini
[Unit]
Description=Alfred, a private message screener
After=network-online.target
Wants=network-online.target

[Service]
DynamicUser=yes
StateDirectory=alfred
Environment=ALFRED_STATE=%S/alfred/state.json
EnvironmentFile=/etc/alfred.env
# in /opt/alfred: alfred.py, alfred_desk.py, alfred_voice.py, aibridge_lang.py and the folder locales/
ExecStart=/usr/bin/python3 -I /opt/alfred/alfred.py
Restart=on-failure
RestartSec=10
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
MemoryMax=128M

[Install]
WantedBy=multi-user.target
```

If the process is down, Telegram keeps updates for 24 hours; older ones are gone from the bot's queue, not from your chats.

## What is stored, and the terms

- Per chat: the Telegram chat id, the verdict, the strike count, message times of the last minute and, while an answer is
  incomplete, up to 600 characters of it, erased with the verdict. A passed person's text waits in the outbox until you
  have received it. Chats that are neither yours nor passed are forgotten after 30 days.
- With a business file, also per chat: the areas, dates and items asked about, and when it was answered.
- With translation, also: which message of yours is about which chat (the last 1000), when voice notes were listened to,
  and each chat's language. Audio is never written to disk by Alfred; texts and translations wait in the outbox until you
  have received them. The services keep nothing.
- The state file is not encrypted by the script: put it on an encrypted disk.
- Telegram's [bot developer terms](https://telegram.org/tos/bot-developers) (5.4 for connected accounts) require saying
  what the bot does and keeping data to the minimum, with no third parties without permission. Write a privacy note for the
  bot, or Telegram's standard one applies.
- Translation runs a model over what customers write. It stays on your machine, but the question below applies to it:
  tell customers that their messages are translated automatically before relying on it for real work.
- Adding a model (step 3) is a separate decision: Telegram's
  [AI scraping terms](https://telegram.org/tos/content-licensing) forbid deploying AI on data from the platform without the
  users' explicit consent, and they do not say whether a local model answering its own bot counts. If you serve people in
  the EU, an AI also has to say it is one at the start.

## To verify on a real account

Telegram's documentation does not settle these:

- how "new chats" and "non-contacts" combine, and whether any existing chat reaches the bot;
- that your own messages reach the bot, which is how a chat becomes yours (step 0);
- whether chats that Telegram archives and mutes still reach the bot;
- whether an away or greeting message arrives marked as automatic (it must not make a chat yours).
