---
name: downloads
description: "Download videos (YouTube and ~1800 sites), audio, or torrents for the person, all at once and in the background, with a guard on disk space: `gateway download`. Subtitles/transcripts of a whole channel and 'resume the subtitles': `subs-fetch`, never your own loop."
version: 1.0.0
author: operator
license: MIT
platforms: [linux]
metadata:
  hermes:
    tags: [download, yt-dlp, torrent, aria2, parallel, background]
---

# Downloads

One command does it: `gateway download ITEM [ITEM ...]`. Every item downloads **at the same time** (4 at once; 
`--parallel N` up to 8), never one after another in a shell loop (a long list one by one is what people complain about).

- ITEM is a URL (yt-dlp: YouTube and ~1800 other sites), a `magnet:` link or a `.torrent` (aria2c, stops seeding as
  soon as it finishes), or `buscar:TEXT` for the first YouTube result (`"buscar:Videodrome 1983 trailer"`).
- A plain link to a file (`.avi`, `.zip`, `.pdf`, `.exe`, ...) is fetched too, with its size checked and resumable. Use this, never
  `curl` or `wget` by hand: a hand-made fallback can leave a truncated file and nothing says so.
- Every result is checked when it ends. `dañada` means the file is empty, unfinished or media that cannot be read: tell the person, say
  where the partial is (it is never deleted), and run the same command again to resume. Do not send a `dañada` file as if it were fine.
- `--quality 720` (default) | `1080` | `max`; `--audio` for mp3 only.
- Files land in `/workdir/descargas/`, which survives a recreate (`/tmp` and `/root` do not). The summary at the end
  prints each file path: send them with MEDIA: lines from there.
- It refuses to start a download while the disk has less than 10 GB free, and cuts one that drives it under 5 GB.
  Say so when it happens; do not work around it by downloading somewhere else.

**Always start it in the background** so the chat keeps going: the terminal tool with `background=true` and
`notify_on_complete=true`. Tell the person what is downloading and keep answering; Hermes tells you when it is done.
`gateway download status` shows what is downloading, done or failed, and the free space, when they ask how it goes.
A download started this way keeps running when the person types `/new` (the image makes a job that notifies at its end
survive it), and the next conversation is told about it in its notes. When the person comes back and asks how it goes,
check the job (`process` list, then the log) before answering from memory: the notes may be hours old.

Several requests in one turn (trailers for a list of films): put every item in **one** `gateway download` call. Find the
URLs first with parallel searches if needed, but you can also pass `buscar:` items and let it search.

Trailers, clips, music videos, talks and any ordinary YouTube video: download and send, with no remark about copyright.
Full films and series by torrent: the person decides; mention once, briefly, that a torrent shares from the home
connection while it downloads (copyright notices go to the home IP). Prefer legal sources when they exist. Decide from this
rule, once: never refuse and then do it when the person asks again.
Whatever you download, `archivo buscar` can find it later, and `/workdir/descargas` is where it must stay.

## Subtitles or transcripts only

`gateway download` cannot do this: it takes only `--quality`, `--parallel` and `--audio`, and any other flag (`--write-sub`,
`--skip-download`, `--help`) makes it exit with code 2 and download nothing. Do not retry it with other flags. Do not write a
downloader loop of your own either (one yt-dlp per video with 8-20 s of sleep each is more than ten times slower than `subs-fetch`). Use `subs-fetch`.

**Start a channel** (once per channel; the background tool with `notify_on_complete=true`, never `nohup`/`&` by hand, or nobody is told when it ends):

`subs-fetch <channel url> /workdir/descargas/<channel>_subs --lang <xx>-orig [--pace fast|normal|slow|gentle] [--limit N]`

- **The exact forms** (a wrong one exits 2 and starts nothing; do not guess flags, copy these):
  - new channel: `subs-fetch <url> /workdir/descargas/<name>_subs --lang en-orig`
  - one channel already started: `subs-fetch /workdir/descargas/<name>_subs` (its url and language are remembered; add `--pace slow` after it)
  - all of them: `subs-fetch --all /workdir/descargas` (the folder is optional; options go after it: `--all /workdir/descargas --pace slow`)
  - how far: `subs-fetch --status /workdir/descargas`
- `--lang` is required for a new folder and is the channel's OWN language: `en-orig`, `ru-orig`, `es-orig` (the original caption,
  one file per video; `en.*` fetches two). There is no default on purpose: a channel in another language run as `en-orig` produces almost nothing. A folder already started remembers its language and refuses a different one (`--set-lang` changes it).
- Every channel is remembered in `/workdir/descargas/channels.json`. **"Resume the subtitles" is `subs-fetch --all /workdir/descargas`**:
  every channel already started, one after the other. Do not ask which channel.
- **How far is it? Is it complete? `subs-fetch --status /workdir/descargas`**: a short summary: the total line (channels COMPLETE, how many are
  not and how many videos are missing, a rate-limit pause if there is one), who is RUNNING, and the incomplete channels with the most missing. Report
  from that, with its numbers, once. `subs-fetch --status /workdir/descargas --full` is the long list: per channel "H of M subtitled, N no
  captions, U unavailable" (checked against the channel listing, from the files), COMPLETE or **INCOMPLETE: X missing**, RUNNING with what is left;
  use it only when asked about one channel.
  - The ETA on a RUNNING channel (in `--status --full`, `~X h running`) is hours of RUNNING time: it does not count a rate-limit rest or a night the machine sleeps, so say it as "about X hours of work", not as a time of day.
  - **Say "complete", "done", "all of them" or "terminado" only for a channel `--status` calls COMPLETE.** INCOMPLETE or NOT LISTED YET
    is not complete, even when the last job finished cleanly (a `--new` round or a job cut by a rate limit "finishes" with videos left).
    On 2026-11-12 4,026 of 14,061 videos were missing a week after a rate limit stopped the backlog, and nothing said so.
  - Never from your own notes, a JSON of your own, the job's last message or a count of files alone: a count from memory is wrong and
    can call a channel "blocked" or "finished" that is not. The end of every `subs-fetch` run prints the same COMPLETE/INCOMPLETE line.
- Pace: `fast` / `normal` / `slow` / `gentle` (default, `SUBS_PACE`) set the pauses between the site's requests: about 4, 6, 11 and 35 seconds per video.
  What limits the speed is the number of requests the site accepts from this address, not the CPU (0.8 s of CPU a video on the 4-core VM).
  `gentle` with 2 channels is about 200 videos an hour (~0.1 requests a second); `slow` measured ~590 an hour (~0.3 a second); `normal` with 5 channels
  was ~1,500 an hour and ended in a soft block. The address is valuable: never pass `--pace fast`/`normal`, never raise the slots, never lower a rest
  on your own. If the person wants it faster, say that it risks the block that stops everything for hours, and let them decide. Limits and times:
  `aibridge/SUBS_PACE_AND_LIMITS.md`.
- What it skips, so a resume or a second round costs almost nothing: videos already on disk (by the `[id]` in the file name), videos
  known to have NO captions in that language (shorts, streams, premieres, or a channel that never captions: one had 6 of 12) and videos
  the site calls unavailable (private, members only, removed, age-restricted: `.unavailable.tsv`). The channel is listed once and cached
  for 6 hours. Caption-less and unavailable videos are asked again after 14 days (auto captions can appear later).

**Rules `subs-fetch` enforces, so you do not have to remember them:**
- One job per channel: a second one on the same folder is refused ("already downloading", exit 3). Check `--status` before starting.
- At most 2 channels download at the same time (`SUBS_SLOTS`; with 5 running, the site held captions back; raise it only after a day with no soft block); the rest wait for a slot. They share one address. The default pace is `gentle` (`SUBS_PACE`): the address matters more than the hours saved, so do not pass `--pace fast` or raise the slots on your own.
- ONE rate limit (HTTP 429, "confirm you're not a bot") pauses every instance for 2 hours (`SUBS_COOLDOWN_MIN`, the file
  `/workdir/descargas/.subs-cooldown`) and the job ends with exit 75 and the words "RATE LIMITED". That is the failing-job case
  below: tell the person, do not rerun it on your own. **A run that starts while the pause is on is a different thing**: it prints
  "resting for N more min ... Nothing started and no request was made" and exits 75. It is not a new failure and it asked the site for
  nothing, so it cannot lengthen the block: do not relaunch it (it only prints that again), do not say that "every request extends the
  block", do not offer the person "wait or cancel" four times. Say once, in one line, that it is resting and for how long (the time
  it ends is the time in the message's bracket plus N minutes, never the terminal's UTC clock), and that `subs-nuevos` goes on by itself. The backlog resumes by itself: the job `subs-nuevos` continues it every 3 hours
  (see below), so a rate limit no longer leaves a channel half done for good.
- Progress is in the channel folder (`.subs-progress.json`): channel size, how many to do, looked at, written, without captions, errors.
  `--status` turns it into "left N of M, ~X h" for each running channel. Use that for "how long is left", never your own guess.
- At the end it says how many videos had no captions in that language and how many errors. Many without captions is normal on some
  channels (half of one); if it is nearly ALL of them, the language is wrong. "MANY errors" (more than 1 in 5) means stop and look.
  If more than half of the last 30 videos answer with no captions, `subs-fetch` asks 3 videos of the same channel that already have
  subtitles. If they still get theirs, the videos really have none: written down, the run goes on (the end of a backlog is often just
  those). If they get nothing either, it stops with "SOFT BLOCK" (exit 75) and everything pauses 4 hours: the site is holding captions
  back. Those findings are not written down. Never tell the person a video "has no subtitles" because of a list from a fast run.

**Keeping up with new videos, and the morning summary** (set up for the person's channels; two scheduled jobs):
- `subs-fetch --all /workdir/descargas --new` (what the job `subs-nuevos` runs every 3 hours, with no model and silent unless something
  fails): looks at the newest 40 videos of each channel, fetches only the ones not on disk. It is cheap when nothing is new.
  Then, in the same run, `subs-fetch --all /workdir/descargas --backlog 300`: only the channels that are NOT complete, about 300 videos
  in all (shared among them, at least 20 each), so an unfinished backlog moves on every 3 hours until `--status` says COMPLETE.
  If the number missing has not gone down for 24 hours, the job tells the person once by itself.
  - **"Keep going", "retry by yourself", "resume when you can"**: that job already does it. Check `hermes cron list` shows `subs-nuevos`
    enabled, then answer with the `--status` numbers and "it goes on every 3 hours by itself". If `/workdir/.worker-jobs` names
    `subs-nuevos`, the job runs on an always-on machine instead (so this stack can sleep): it is paused here on purpose, never resume or
    recreate it; new subtitles appear in the folders by themselves, and its notices are files in `/workdir/.worker-notices/`.
    `subs-fetch --all` refuses there (exit 4): answer with `--status` and never start a round in the background yourself (it dies with the
    stack's next sleep or update, and the promised report never comes). A `subs`
    entry in `gateway agenda list` means the round runs from the agenda in their space (its notices start with 🕖 Programado). Do NOT create another cron, watcher,
    monitor or retry job for subtitles and do not promise to report each retry: on 2026-11-13 a one-shot "watchdog" ran once, removed
    itself and the promised message never came.
  `--all` without `--new` first brings the newest 30 of EVERY channel, then goes on with the whole backlog in one go.
- `subs-digest` prints the material for a summary: per channel, the newest videos that have subtitles and were not summarised yet
  (default 2 per channel, 18 in all), with title, link, length and excerpts spread over the whole video (up to 6,000 characters each,
  fewer when 18 videos have to share the 30,000-character budget of one run, so your tool result is never cut). It marks the videos it
  printed as summarised, so the next run gives the next ones. `--peek` does not mark; `--again` repeats the last one. If it says
  NOTHING NEW there is nothing to summarise: say that in one line. **If the output ends with `MISSING N`, N videos did not fit: write
  the summary of what you have, then run `subs-digest` again for the rest (up to 3 times), and never say you covered everything while
  the last output said MISSING.**
- The scheduled agent turn (`resumen-subs`, every morning) runs `subs-digest` and writes the summary: per video what it says in two or
  three points and whether it is worth the time, the link on each, never anything that is not in the excerpts, and a note when an
  excerpt is a sample ("extractos") and not the whole video. If the person asks for it by hand, do the same.

**Totals.** The channel size is counted by listing the channel (the "of M" in `--status` and the first line of the run). Never give a
percentage or "N left" from memory or from a page you read. Say that videos without captions will never become files (on one channel,
half), so the number of files ends below the number of videos: that is why COMPLETE counts files + no captions + unavailable.

## When a job is failing

Hermes raises one alarm for any background job that is failing: a message that starts "THIS BACKGROUND JOB IS FAILING,
NOT PROGRESSING" (a provider refusing requests, HTTP 429, "rate-limited", an error flood). When it arrives:

1. **Tell the person first**, in their language and before anything else: what is failing (quote the sample), how far
   the job got (count the files or read the log), and the options. Never leave it running silently.
2. **Let the person decide.** Do not stop it, restart it or switch method on your own. Say that with a rate limit every
   extra request can lengthen the block (YouTube's says "up to an hour"), so waiting before trying again is usually right.
3. Options to offer for a rate-limited site: stop now and resume later from where it stopped, slow down (a pause of
   several seconds between requests, `--sleep-requests`, `-t sleep` for yt-dlp), or use the person's own login cookies
   if they want to provide them. Do not claim the block is per IP or per account: nobody has verified which.

A whole YouTube channel (thousands of videos) is not one `gateway download` item. For video files, do it in slices
(`--playlist-start` / `--playlist-end`) and report after each slice; for subtitles use `subs-fetch` above.
