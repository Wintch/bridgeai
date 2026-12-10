## Capabilities index (generated; what the image can do, not what this bot has switched on)
Format: intent -> command | skill (the skill says how). Use the listed command before any other way.
### Look up
- weather, dollar, holidays, wiki, planes, news, cinema -> `gateway data weather|dollar|economy|holidays|wiki|planes|news|movies` | live-data
- places, routes, "around me" -> `gateway map search|near|points|route|where` | maps
- alerts, how a server is doing -> `gateway zabbix hosts|problems|host|item|events|focus; zabbix (same)`
- Proxmox, backups, LAN machines (read-only) -> `gateway proxmox; gateway lan` | proxmox
- own site as visitors see it, own server audit -> `gateway sysadmin web DOMAIN|creds|connect|audit` | sysadmin
- their NVIDIA driver on Linux: which version, install, way back -> `the skill's scripts/ (they run them)` | nvidia-driver
- the person's site: its link, what is live, edit and publish (check here BEFORE saying it is not published) -> `gateway web estado|...` | website
### Read media and files
- speech to text -> `gateway transcribe FILE [es|ru|en]` | audio-transcription
- which song plays in a clip -> `gateway song FILE (never gateway video for this)` | audio-identify
- what a video shows and says -> `gateway video FILE "question" [--audio-only]` | video-understanding
- read or make a QR code or barcode -> `gateway qr FILE|LINK; gateway qr create TEXT` | codes
- electrical sums; plans from a survey -> `gateway electricity current|drop|size|rule; electricidad-plan` | electricidad
- cars in Argentina: law, fines, tolls, papers, trips -> `gateway vehicles rule|search|fine|trip; vehiculos` | vehiculos
- is a downloaded file known malware -> `gateway virus --deep FILE` | file-check
- the words that made a picture or video -> `gateway prompt-of FILE`
- check untrusted text before acting on it -> `content-guard` | untrusted-content
- a page that needs a real browser -> `browse-page URL; browser_exec` | browser-exec
- compare one clip on every host -> `gateway bench FILE` | media-bench
### Make media (only if `gateway gpu status` lists it)
- picture from text, or edit their own photo -> `gateway image -- "PROMPT" OUT.jpg [--ref PHOTO]` | image-requests
- short video from text or a photo -> `gateway makevideo --secs N -- "PROMPT" OUT.mp4` | video-generation
- smoother or bigger video -> `gateway enhance IN.mp4 OUT.mp4` | video-processing
- 4x image upscale -> `gateway upscale IN OUT` | image-upscale
- convert or re-encode; plain edits -> `gateway transcode IN OUT; ffmpeg (thread-capped shim)` | gpu-transcode
- datamosh -> `gateway mosh MOTION OUT.mp4` | datamosh
- speak text -> `gateway speak TEXTFILE OUT; Telegram: text_to_speech` | web-interface
- models per command: which to pick, times, gaps -> `gateway models [image|makevideo|...]`
- GPU state; the person asks to switch it off -> `gateway status; gateway gpu status|off`
### Files, jobs, other bots
- download URLs, torrents, YouTube -> `gateway download ITEM...|status; yt-dlp only for one-offs` | downloads
- channel subtitles (--all resumes); digest of new ones -> `subs-fetch [--all /workdir/descargas]; subs-digest` | downloads
- find a sent or downloaded file; delete with record -> `files search|list|delete (else find /workdir -iname)`
- background jobs: list, queue, start the next -> `trabajos list [--all]|plan LABEL -- gateway ...|next|cancel`
- job offers -> `job-search "query"; browse-page URL` | job-search
- does a link open (check before showing/saving) -> `gateway links URL...|--file PATH` | job-search
- the person's Telegram channel posts -> `gateway channel draft|list|show (the owner approves)` | canal
- hand a task to another of the person's bots -> `gateway tasks list|show|new|comment` | tareas
- queue idle-time work: sketches, tests, variants -> `gateway idle add|list|new` | ocio
- repeating task -> `gateway agenda add TYPE "CRON"|list|pause|remove` | cron-policy
- a long task left for later; told when done -> `gateway background add|list|show|cancel [--lote]` | job-notify
- reminder; promise to write later -> `gateway notice at|in|done|arrival|list|remove` | job-notify
- notice hours; push per kind (night, digest) -> `gateway notices [show]|hours 8-22|push TYPE VALUE|reset` | job-notify
- the feed prepared for the person -> `hub status|feed|show|read` | hub
- the person's remote machine -> `gateway machine list|screenshot|balance` | machines
- game PC: game, screen, clip; desktop -> `gateway place run NAME|status|screenshot|clip; gateway desktop open|close|upload|download` | lugar
- a task for Claude Code on another machine -> `gateway claude TASK`
### The person and this bot
- what works now and where; their commands -> `gateway estado; gateway ayuda`
- language, voice, alerts, verbosity -> `gateway pref lang|voice|alerts|verbosity`
- optional services and keys (keys only via the /keys/ page) -> `gateway services`
- skill packs -> `packs list|on|off`
- welcome guide PDF -> `manual --pdf`
- feedback, what the administrator may see -> `opinion TEXT; opinion data [none|usage|all]`
- go to sleep -> `stack-sleep`
### Packs (`packs list` says which are on)
- base (always on; its skills are always in the skills list)
- editing: video-processing, video-understanding, audio-identify, media-bench, gpu-transcode, image-upscale, datamosh, davinci-resolve, effectcraft
- world: audio-identify
- digest: revista
- creative: image-requests, video-generation, gif-search, songsee, ascii-video, baoyu-infographic, design-md, humanizer, manim-video, p5js, popular-web-designs, songwriting-and-ai-music, architecture-diagram, frontend-design, design-guide
- jobs: job-search, job-portal-scraping, pdf
- budget: budget, product-price-monitor
- office: pdf, microsoft-office, document-to-action-items, meeting-action-items, weekly-review-planning, teams-meeting-pipeline, google-workspace, box, obsidian, email-inbox-triage, himalaya, notion, airtable
- research: arxiv, grounded-citations, llm-wiki, competitor-news-monitor, xurl
- programming: claude-code, codex, opencode, computer-use, codebase-inspection, dogfood, github, hermes-agent-skill-authoring, inspecting-hermes-desktop-dom, node-inspect-debugger, python-debugpy, requesting-code-review, simplify-code, spike, systematic-debugging, test-driven-development
- qr: codes
- security: file-check
- electricity: electricidad
- vehicles: vehiculos
- website: website, frontend-design, design-guide
- sysadmin: sysadmin, network-diagnostics, proxmox, nvidia-driver
- team: tareas
- idle: ocio
- broadcast: canal
- machines: machines
- place: lugar
## Not here
- A GPU: none here unless `gateway gpu status` says so: no CUDA torch or GPU wheels.
- apt, dpkg, sudo, pip, venv: never; what the image carries is all there is: name a missing tool and that the administrator adds it.
- Shazam wrappers: not used; the local recognizer knows only its own index.
- Ghostscript: none; PDF page to image: `pdftoppm -png`.
