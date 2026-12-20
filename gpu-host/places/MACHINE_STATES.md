# States of the machines, the places and the bots, and how games are shared

One page with every state a person or the operator can see. The door, the LAN overview (`../overview/`) and the bot's `/health` all speak this
vocabulary. Built pieces are marked; the rest is the design in `PLACES.md` ("When the person is away").

## The GPU host (and any machine the wake service knows)

```mermaid
stateDiagram-v2
    [*] --> Asleep
    Asleep --> Waking: someone asks (the door's Switch on, a bot, a schedule)
    Waking --> Awake: up and answering (about 12 s)
    Awake --> Asleep: nothing open, nothing working (suspend to RAM)
    Awake --> Maintenance: the operator
    Maintenance --> Awake: the operator
    Asleep --> Off: power cut or the operator
    Off --> Waking: Wake-on-LAN
```

| State | What it means | Who sees it | Built |
|---|---|---|---|
| Awake | Up; its places and gate answer | door load panel, overview, `/health` | yes |
| Asleep | Suspended to RAM; wakes in seconds; frozen places survive it | door ("the machine is resting"), overview | yes |
| Waking | Wake-on-LAN sent, waiting for the gate | door ("Ready in about N s") | yes |
| Off | No power or shut down; frozen places are lost | overview (does not answer) | yes |
| Maintenance | Nobody can open or enter a place; the door shows a maintenance page | door (503 page), overview | yes (the door's maintenance flag) |
| Rush hour | The operator's switch: no automatic close, freeze or priority change | overview | no |

The host sleeps when every place is off or frozen and nothing else runs (`gpu-host-sleep`; a paused container must count as asleep, to build).

## A desktop place

```mermaid
stateDiagram-v2
    [*] --> Off
    Off --> Starting: Switch on (door), desktop open (bot)
    Starting --> InUse: somebody watching and touching, playing or with sound
    InUse --> Unwatched: nobody watching, or watching without touching
    Unwatched --> InUse: back
    Unwatched --> Warned: 10, 5, 1 min before the close
    Warned --> InUse: back
    Warned --> Off: idle close (30 min; 10 min for a game nobody watches)
    Warned --> KeepWorking: the person chose it at the first notice
    Warned --> Frozen: the person chose it, memory allowing
    KeepWorking --> Off: the task ends or 3 hours pass
    Frozen --> InUse: Switch on (instant)
    Frozen --> Off: memory needed by others, power cut (the person is told the state was lost)
    InUse --> Off: Switch off
    Off --> Restoring: a snapshot is restored (the operator, later the person)
    Restoring --> Off
```

| State | CPU | RAM | Disk writes | Built |
|---|---|---|---|---|
| Off | none | none | none | yes |
| Starting | | | | yes (the door's estimate) |
| In use (human activity) | weight 1024; 4096 with a game | used | as used | yes |
| Unwatched | weight 256 | used | | yes |
| Warned | | | | yes (desktop + the person's bot) |
| Keep working | lowest priority (`cpu.idle`) | kept | what the task writes | no |
| Frozen (`docker pause`) | none | kept | none | no |
| Restoring | | | | yes (`place.py restore`, the gate refuses to open it meanwhile) |

"Human activity" is: a web connection or a Moonlight client, AND a touch in the last 90 s, an open game, or sound playing. A render with nobody
watching and no game also keeps a place open. Every state is per place; the person never sees another person's state, only counts.

## A bot stack (Hermes)

| State | What it means | Built |
|---|---|---|
| Asleep | Container stopped; a message wakes it (the waker holds it and replays it) | yes |
| Starting | Booting after a wake | yes |
| Awake | Up; may be warm (kept up) or always-on | yes |
| In a turn | Answering the person right now: never stopped or recreated | yes |
| Update pending | A new image is waiting; the waker applies it when idle, after a short notice | yes |
| Frozen / keep working | The same three away states as places, for containers without a GPU | no |

## Game servers

| State | What it means | Built |
|---|---|---|
| Up, empty | Answers; nobody playing | yes (door "Playing now", overview) |
| Up, with players | Map, players, score, ping (Quake III `getstatus`); bots shown apart | yes |
| Down | Does not answer | yes |
| Each game its own | One server container per game, named in its `games/` profile | design |

## How games are shared

The rules, in order of what matters:

1. **Each person plays with their own account and their own copy.** Their own key, their own purchase. Saves, settings, Proton prefixes (`compatdata`),
   shader caches and `userdata` are never shared.
2. **Each place keeps its own normal Steam (or Heroic) library**, with its own manifests and its own updates. Steam never sees anything unusual.
3. **Identical large files are stored once.** `place.py dedupe` (hooked into the host's "before sleep" window by
   `before-sleep-places-dedupe`) shares files of 1 MB and up that are byte-identical between the places' game installs.
   - It uses reflinks (the kernel's dedupe call, through `duperemove`): one copy on disk, but each place keeps its own file, a write makes a new
     copy for the writer only, and two places running the same game still read it into memory each.
   - Hardlinks would share memory too, but only inside one subvolume, and a game that writes would write into everybody's copy: they are not used.
   - Small files stay each place's own.
   - duperemove 0.13 or later is needed to share files the snapshots also hold. It hashes each whole file, so identical copies are shared
     whatever their extents look like. Debian 13 ships 0.11.2; Debian's 0.15.2 package from unstable installs on it (its dependencies are all
     in Debian 13). With 0.11, `nofiemap` made the kernel refuse every share (Invalid argument).
   - The job works in parts of at most 8 GB (`PLACE_DEDUPE_CHUNK_GB`), because one run over a whole library can take more memory than the host
     has; a part also stops when available memory drops under 4 GB. The same file of a game in every place is always in one part. A window that
     runs out of time (`--max-seconds`, 25 min in the "before sleep" hook) leaves the finished parts written down. The next window, one hour
     later at the earliest, goes on from there. A game update redoes only that game's parts.
4. **All homes and extra libraries live on one btrfs filesystem** (`BTRFS_MIGRATION.md`).
   - Each place's home is a subvolume, with snapshots kept 7 days.
   - The extra libraries sit in the `library` subvolume.
   - Files that were hardlinked across folders which the migration put in different subvolumes are separate copies afterwards; the next dedupe
     run shares them again.
5. **Updates.** When one place updates a game, Steam writes new files, so that place's changed files stop being shared. The next dedupe run
   shares them again once the other places have the same version.
6. **Uninstall.** Through Steam's own uninstall, never by deleting files. Uninstalling frees only what no other place shares; the last one to
   uninstall frees the space.
7. **Not shared:** saves, Proton prefixes, settings and caches. The dedupe reads only game installs.

One place on more than one GPU host (the person's data synced from the copy used last, games installed per host only where the hardware meets
their needs, GPU caches local and never backed up) is a design, not built.

What exists today:
- **Built:** the btrfs layout and its migration, the per-place subvolumes, the snapshot commands and the dedupe job.
- **Not built:** hardlinked games in `library/`, a mark for shared games in the game profiles (with a weekly co-op game that a
  place cannot uninstall), and an uninstall verb for the bot.
