# Your Hermes: welcome manual

## 1. What it is and how to talk to it

Hermes is your personal assistant. It is yours alone: it has its own space, its own memories and its own files.

You use it through Telegram and also through a web chat. Write to it like you would to a person. You can send it text, voice notes, photos, videos, files and your location (Telegram: paperclip → Location).

While it is working, you can keep writing; nothing gets lost. If something does, tell the administrator with `/feedback`.

## 2. What it can do

**The basics, always on:**

- browse the internet and read pages
- download videos, audio and files from a link, and work with YouTube
- understand your voice notes, and answer with audio if you ask
- simple lookups: weather, the dollar rate, public holidays, news
- maps, places and routes

**Groups that switch on when you want them.** At first only the basics are on. If you ask for something that isn't available, Hermes tells you which group is needed and asks you. It never switches one on by itself.

- `editing`: edit and convert video, audio and images; understand a video; identify songs.
- `world`: name the song in a video or voice note (your own ACRCloud key).
- `digest`: a morning digest of the channels, blogs and news you follow, urgent first.
- `creative`: generate images, infographics, diagrams, animations, music and GIFs.
- `jobs`: search for and evaluate job offers, adapt your CV, follow your applications.
- `budget`: taxes, utilities and everyday expenses in Argentina; price tracking.
- `office`: PDF (read and make), Word, Excel, PowerPoint, meetings, email, Google Workspace and similar.
- `research`: papers, citations with sources, your own wiki, competitor and X tracking.
- `programming`: coding agents, review, testing, GitHub.
- `qr`: read and create QR codes and barcodes from photos or videos.
- `security`: look for viruses in a file downloaded or sent to you: whether it is listed as a known threat (only its hash is sent; the second list needs your own free abuse.ch key, optional) and a scan of its contents on this server, which sends the file to nobody.
- `electricity`: electrical work in Argentina: rules, sizing, panels, safety and plans; reviews a photo of a panel.
- `vehicles`: your car in Argentina: traffic rules and signs, fines, TelePASE, insurance, papers and inspection, trips, upkeep.
- `website`: edit and publish your website, only where it is set up.
- `sysadmin`: look after your own sites and servers: what anyone sees of your site, key expiry reminders, advice citing the security guide. Network and Proxmox where set up.
- `machines`: a remote machine with credit: see its state and its screen. You turn it on, enter and let it go yourself with `/machine on`, `/machine enter` and `/machine off`. Only where the administrator gave you an account.
- `team`: tasks between your bots on a Gitea board. Only text travels; the administrator can read it. Only where set up.
- `idle`: sketches and tests queued for idle time, never interrupting anyone. Only if the administrator turned it on.
- `broadcast`: your Telegram channel. The bot drafts the posts and you approve each one from your chat with `/publicar NUMBER CODE` (the code reaches only you); only then does it go out. Only where the administrator set up the channel.
- `place`: your own streaming game PC: run a game by name, see when it is ready to enter, freeze it or switch it off. Only where the administrator gave you one.

To see the list: `/settings packs`. To switch one on: `/settings packs on NAME`. To switch it off: `/settings packs off NAME`. It takes effect in your next conversation (`/new`).

Following channels or news is a module, not a group: just ask; Hermes arranges it with the administrator.

Fewer groups on means lighter answers. Switch on only what you use.

## 3. Commands

Argument words work in English, Spanish or Russian. The earlier names (/estado, /dormir, /idioma, /voz, /avisos, /opinion, /compartir, /trabajos, /parar, /retomar, /archivos, /paquetes, /paquete) still work.

These commands are Telegram's. In the web chat almost none of them run: see section 4.

**In the "/" menu**

- `/new`: starts a new conversation. Your memories stay.
- `/stop`: stops the current answer.
- `/sleep`: really shuts it down. If there is work in progress, it asks you: `/sleep now`, `/sleep later` or `/sleep cancel`.
- `/health`: what is working right now and where each thing runs.
- `/settings`: your preferences (see below).
- `/manual [full]`: this manual, in the chat.
- `/feedback`: everything you tell the system so it can improve (see below).
- `/help`: help.

**Settings: `/settings`**

- `/settings`: shows language, voice, alerts and the feedback level.
- `/settings language es|ru|en|auto`: which language it answers in.
- `/settings voice [name]`: which voice it uses for the audio it sends you.
- `/settings listen auto|es|ru|en`: the language of your voice notes (pin one if it mishears you).
- `/settings alerts daily|new|off`: job offer alerts.
- `/settings packs`: your active groups. `/settings packs on NAME` or `off NAME`: switch one on or off.
- `/settings feedback none|usage|all`: what you share with the administrator (see below).

**Jobs (not in the menu)**

- `/jobs`: what runs, what waits in the queue and what ended or was cut off (`/jobs all`: everything kept), and how the subtitles go.
- `/jobs stop [filter]`: stops the downloads (`/jobs stop subs` for subtitles only).
- `/jobs resume`: resumes the subtitles of channels already started.
- `/files TEXT`: looks for a file you sent or that was downloaded, even if it is no longer there.

**Hermes's own**

- `/btw QUESTION`: a side question, without interrupting what it is doing.
- `/retry`: tries again with your last message.
- `/undo [N]`: undoes your last N messages.
- `/model`: pick another model for this conversation.
- `/commands`: the full list of commands (it includes many technical ones).

## 4. Telegram and web: what works where

It is the same Hermes on both sides, with your memories and your files. Some things only work on one of them:

| What | Telegram | Web chat |
|---|---|---|
| Sending it voice notes | yes, turned into text | yes: the microphone dictates |
| Answers spoken aloud | it sends an audio if you ask | a button to listen to each answer, call mode, or an audio if you ask |
| Photos, videos and files | yes | yes; what it makes comes back as a link |
| Reminders ("I'll tell you at 6 pm") | yes | they arrive on Telegram; without Telegram it cannot write to you on its own |
| The note that it went to sleep (💤) | yes | no: when you come back, the waiting page shows it is waking up |
| "We have not talked for a while" and the nightly job summary | they come to you | the first when you open the page; the summary, at the start of its next answer |
| Rating answers 👍/👎 | react to the answer | thumbs under the answer |
| `/` commands | all of them | only `/feedback data`; for the rest, ask in words or use the page's buttons |
| Approving `/produccion` or `/publicar` | yes | no: Telegram only |
| Desktops and games (`/place`, `/machine`) | where they are set up | they open from their own page, which has its own "Guide" |
| Waking it up | your first message | opening the page or sending a message; the page tells you how long |

- Telegram only? Ignore the web column: every `/` command works there.
- On both sides the answer arrives whole, at the end. To watch what it does while it works, ask it for the "detailed" level; it applies the next time it wakes up.
- On the web, the photos of a chat travel again with every message. If a chat has many and "Request body too large" shows up, carry on in a new chat.

## 5. Your keys

Some services ask for a personal key that the service gives you, almost always for free. Each person gets and pays for their own.

- You enter them on the **Your keys** page or, if you have none, give them to the administrator, who loads them without the chat.
- **Never paste a key into the chat.** It goes on that page.
- Only your Hermes uses it; the administrator does not use or share it.
- You can remove it whenever you want.
- If the administrator has set up a shared key, some free models may run on it when you have none of your own.

Without optional keys everything works, with fewer extras. To chat you need at least one AI key: yours or, where the administrator provides one, a shared server key. `/health` shows what works now.

## 6. What is shared and with whom

**Who your messages pass through**

- The company running the AI model that answers you processes what you write. With free models, some providers may keep it and train on it.
- Voice notes are turned into text by a speech service.
- Photos are described first by another model.

**While the service is in testing (testers)**

If you are one of the testers, from the day your bot was set up:

- An AI reviews your conversations to find faults and improve the assistant. It may be from Anthropic (Claude), OpenAI (ChatGPT), Google (Gemini) or NVIDIA.
- It does not keep, copy, sell or hand over what it reads. Only anonymous conclusions about use come out, such as "Russian voice notes are sometimes transcribed wrong".
- These are two different things. To answer you, your messages go to the model in turn: the home machine first when it is on, then the cloud services in order, or the model you chose with `/model`. The review for improvements is separate.
- If you do not want yours reviewed, use `/feedback data none`: you are left out of every review.

**With the administrator: `/feedback data`**

`/feedback` alone shows your current level. Change it whenever you want (same as `/settings feedback`):

- `/feedback data none`: the administrator does not look at how you use it to improve it, not even counts. The server still keeps the technical logs it needs to run, without the text of your conversations.
- `/feedback data usage` (the default level): the administrator can see which tools were used, how many times, errors, timings and which model answered. Never the text of your messages or the contents of your files.
- `/feedback data all`: the administrator can read the conversation to find what went wrong, only to improve the assistant. Keys and long strings that look like secrets are masked in what they read.

The level words also work in other languages: each language's manual gives its own. The administrator is the person who runs the server. These levels are an agreement about what they look at, not a technical barrier.

## 7. How to give feedback

- **👍 or 👎 on an answer.** On Telegram, react to the message (❤️, 🔥 or 👏 also count as good, and 💩, 🤮 or 😡 as bad). In the web chat, click the thumb under the answer; on a computer, on earlier answers it shows when you hover.
- What it is for: the vote counts for the model that wrote that answer, and that is how the models tried first, and what needs improving, are chosen. Only the vote travels, never the text. It is optional; taking the reaction back cancels the vote. With `/feedback data none` it is not counted.
- On Telegram the vote goes to the model of the latest answer: react to that one, within the hour. If the web offers you to write a reason, it is optional: only the thumb is counted.
- `/feedback TEXT`: to say in words what went well or badly. The administrator reads it to improve the assistant.
- `/feedback private TEXT`: stays only in your space; the administrator does not read it or receive it.

## 8. When it sleeps

If you don't use it for about 10 minutes, Hermes goes to sleep to save resources.

The first message after it sleeps wakes it up and takes a few seconds, sometimes up to half a minute. That is normal.

With `/sleep` you put it to sleep yourself, for real. Commands run at once even while Hermes is answering: they do not wait for it to finish. If you left a Telegram live location on, it does nothing while Hermes sleeps: it's best to turn it off.

## 9. Limits

- A file check that finds nothing **does not prove the file is safe**: only that it isn't listed as a known threat.
- Hermes has to tell you when it did not check something. If it doesn't say, ask it.
- It can be wrong. Double-check important facts: money, health, legal matters.
- You stop an answer with `/stop`; downloads with `/jobs stop`.

This manual: /manual, or ask Hermes: «send me the manual as a PDF».
