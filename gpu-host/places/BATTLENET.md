# Battle.net games without Steam in a games place

**Purpose:** play a Battle.net game (for example Diablo IV) in a person's games place with no Steam account and no Heroic, using
[GE-Proton](https://github.com/GloriousEggroll/proton-ge-custom) and [umu-launcher](https://github.com/Open-Wine-Components/umu-launcher).
**For:** the operator who sets it up in one place, for a person who has their own Battle.net account and licence.
**Status:** proof of concept, opt-in. Installing and opening Battle.net worked on one games place with an 8 GB NVIDIA card (2026-12-14);
signing in and playing were not tried (see "Not verified"). Blizzard offers no Linux client. No image and no other place changes by itself.

| File | What |
|---|---|
| `battlenet/install.sh` | run on the GPU host: puts the files below into one place's home, with the parameters |
| `battlenet/battlenet` | in the place: `setup` (tools pinned by SHA-256, Wine prefix, Blizzard's installer) and `run` |
| `battlenet/in-session` | in the place: runs a command with the desktop session's environment |
| `battlenet/prepare-desktop` | in the place, at every session start: links the copied game, tidies the desktop, adds the game's icon |
| `battlenet/trial-metrics.sh` | on the GPU host: machine numbers during a consented trial |
| `battlenet_selftest.py` | offline checks with fake commands |

## What is needed
- A place created with `--gpu --games` on an image with `place-desktop-links` from this tree (`bridgeai-place-steam` or an image built on it; see PLACES.md,
  "Games"). GE-Proton runs inside Steam's runtime container, which needs the games profile. An older image undoes the hidden launchers and
  their new names within a minute: rebuild it (`./build-places.sh steam`; a bare run also builds Resolve, which needs its vendor's
  installer) and `recreate` the place while it is closed.
- Room in the person's folder for GE-Proton, umu's runtime and Battle.net. The game needs room on the library disk when a copy is brought
  over; without a copy Battle.net installs it inside the Wine prefix, in the person's folder. Check the free space first.
- The person's own Battle.net account and licence.

## Install
Below, `NAME` is the place, `NAMEdoc` its container and `PUID` its user: `PUID=$(stat -c %u PLACES_ROOT/NAME/desktop)`.

1. **Memory**, with the place closed: `sudo place.py mem NAME 14g --swap 4g`, then `sudo place.py recreate NAME` (the `recreate` of the
   next step also applies it). A place gets 9g by default, and a game with its launcher has needed more (PLACES.md, "Limits"). 14g plus 4g
   of swap is what the trial place got; the game itself was not run there. Check first that the host has that much to spare.
2. **The library folder** (only when a game is copied from elsewhere): `sudo install -d -o $PUID -g $PUID HOSTDIR`, then, with the place
   closed, `sudo place.py recreate NAME --games --library HOSTDIR` (HOSTDIR under `PLACE_LIBRARY_ROOTS`; inside the place it is
   `/config/SteamLibraryExtra`, also without Steam).
3. **The game copy** (optional, saves the download): see the next section.
4. **The scripts:** `sudo place.py start NAME`, then `sudo ./battlenet/install.sh NAME --lang enUS` from this folder.
   Options: `--game "Diablo IV"` (the game's folder name), `--library PATH` (as the place sees it), `--lang` (the installer's language),
   `--label-off`, `--label-kill`, `--label-quake` (the names of the three launchers kept, in the person's language), `--container`, `--home`.
   The files are written from inside the place as its own user, so no root write on the host follows anything the person can plant.
5. **Battle.net:** `docker exec -w / -u $PUID NAMEdoc /config/.local/bin/bridgeai-in-session /config/.local/bin/battlenet setup`.
   The tools are downloaded and checked: a file that does not match its SHA-256 stops it before anything is unpacked or run. Blizzard's
   installer changes often, so it has no pinned checksum: it is fetched anew from Blizzard's address over HTTPS only, and refused if it is
   not a Windows program. Its window shows on the place's desktop; whoever clicks through it does so with the person's agreement, and
   nobody signs in for them.
6. **The desktop:** `docker exec -w / -u $PUID NAMEdoc /config/.local/bin/bridgeai-in-session /config/.local/bin/bridgeai-battlenet-prepare`
   (afterwards it runs by itself at every session start; its log is `~/.local/share/bridgeai/battlenet/prepare.log`).
7. **The person** opens the place, clicks the game's icon, signs in, and presses "Install" for the game. With the copied folder linked into
   the default install path, Battle.net is expected to find the files and only patch. Without a copied folder nothing is linked and the
   download goes into the person's folder. An empty `HOSTDIR/Diablo IV` owned by `PUID` is linked the same way (installing into it was
   not tried). Before a long download or patch, read "Idle" under "Known limits".

## Copying and verifying an existing game folder
The folder of a Windows Battle.net install (for example `Diablo IV`) can be brought over on a disk. The files alone grant nothing: the game
is played with the account that holds the licence. Do this with the place closed (`sudo place.py stop NAME`), so nothing inside it can
change the destination, and into a folder that does not exist yet. The source PC's error logs (`BlizzardError`, `FenrisDebug*`,
`last_error.txt`) are left out: they can carry data about that PC.

```sh
SRC="/path/to/the/disk/Diablo IV"
DEST="HOSTDIR/Diablo IV"
du -sh "$SRC"; df -h "HOSTDIR"          # enough room, and the disk must not end up full
sudo sh -c 'cd "$1" && find . -name BlizzardError -prune -o -type f ! -name "FenrisDebug*" ! -name last_error.txt -print0' sh "$SRC" |
  sort -z > game.list0
# on an ntfs3 mount, reading an NTFS-compressed file can hang in a way no kill ends: this must print nothing before anything is read
sudo python3 -I - "$SRC" "$PWD/game.list0" <<'PY'
import os, sys
for name in open(sys.argv[2], "rb").read().split(b"\0")[:-1]:
    path = os.path.join(os.fsencode(sys.argv[1]), name)
    try:
        if int.from_bytes(os.getxattr(path, "system.ntfs_attrib"), "little") & 0x800:
            print(path)
    except OSError:
        pass
PY
sudo sh -c 'cd "$1" && xargs -0 sha256sum --' sh "$SRC" < game.list0 > game.sha256
sudo test ! -e "$DEST" && sudo mkdir "$DEST" && sudo sh -c 'cd "$1" && xargs -0 cp --parents -t "$2" --' sh "$SRC" "$DEST" < game.list0
sudo chown -R -h "$PUID:$PUID" "$DEST"
sync; echo 3 | sudo tee /proc/sys/vm/drop_caches > /dev/null      # so the check reads the disk, not the memory
sudo sh -c 'cd "$1" && sha256sum --check --quiet' sh "$DEST" < game.sha256 && echo verified
sudo find "$DEST" -type f | wc -l; wc -l < game.sha256            # the two counts must match
```

Dropping the caches slows the whole host for a while: do it when nobody is using it. A failed line means that file must be copied again.

## What the desktop looks like afterwards
- Steam's and Heroic's launchers are moved to `~/.local/share/bridgeai/battlenet/hidden-launchers/`; the person's own files and shortcuts are
  not touched. "Switch off desktop", "Force-close game" and the Quake III demo keep their icons, with the chosen names and PNG icons (SVG icons
  did not render on this desktop), and the game gets its icon. The file-system, home, trash and drive icons are turned off.
- The choices are written to `~/.config/bridgeai/desktop-launchers`, which `place-desktop-links` reads before it rewrites the icons.
- `battlenet run` writes `~/.local/share/bridgeai/battlenet/run.log`.

## Known limits
- **Blank login window.** Opened from the icon without the flag, the Battle.net login window was blank 2 times of 2; with `--in-process-gpu`
  on `Battle.net Launcher.exe` it drew 4 times of 4. A small sample. `battlenet run` passes the flag; a blank window opened some other way
  (by the installer, for example) is closed and reopened from the icon.
- The window appears about 8 s after a clean start.
- **Closing takes a moment.** After the Battle.net window is closed, Wine takes about 15 s to exit; until then `place.py stop` answers that
  a game is open.
- **Idle.** Battle.net is a Windows program, so it counts as an open game (PLACES.md, "Games"). While someone is connected to the desktop
  it keeps the place on; with nobody connected (the tab closed) the place is stopped after 10 minutes (`PLACE_GONE_S`), also in the middle
  of a download. For a long download or patch: `sudo place.py hold NAME on` before it, and `sudo place.py hold NAME off` afterwards.
  `place.py kill-game NAME` or "Force-close game" ends Battle.net.
- Messages that are harmless here: OpenGL `nouveau`/`dri3` warnings (Vulkan inside the place sees the NVIDIA card), and Proton's
  "unable to use parent for game drive, path /config".
- umu and Wine are not in the image: they live in the person's folder and survive a `recreate`. `battlenet setup` unpacks them again when
  their pin in `battlenet` changes. umu downloads its Steam runtime by itself; that download is not pinned here.
- The scripts are in the person's folder too, and the person can change them (they run only as that person, inside their place). To update:
  close Battle.net, run `install.sh` again (values not given keep what `battlenet.conf` holds), then `battlenet setup` again.

## Not verified
- The person's sign-in.
- That Battle.net recognises the linked game copy and only patches it.
- That the game (Diablo IV) starts, and its frame rate.
- Sound and mouse from the person's home connection (for first-person input see PLACES.md, Ctrl+Shift+X).
- The files here are cleaned-up, parameterised versions of the scripts that were run by hand; this exact set, installed with
  `install.sh`, has only been checked offline.

## Trial numbers
With the person's consent, `battlenet/trial-metrics.sh NAMEdoc trial.csv` on the GPU host writes one line every 15 s: browser connections,
whether Battle.net and the game run, the card's use, memory, temperature and power (the whole host), and the container's CPU, memory and
network bytes. No screen, keys, chats or files. Stop it with Ctrl+C when the trial ends.

## Removing it
Ask the person first: the Wine prefix holds their Battle.net sign-in and settings, and any game Battle.net downloaded into it (not the
copy in the library folder). Close Battle.net ("Force-close game"). Then, as the place's user (`docker exec -w / -u $PUID NAMEdoc`), remove
`~/.config/autostart/bridgeai-battlenet-prepare.desktop`, `~/.config/bridgeai/desktop-launchers`, `~/Desktop/battlenet-game.desktop`,
`~/.local/bin/battlenet`, `~/.local/bin/bridgeai-in-session`, `~/.local/bin/bridgeai-battlenet-prepare`,
`~/.local/share/bridgeai/battlenet` and `~/.local/share/umu` (umu's runtime, large; keep it if something else in the place uses umu). The
hidden launchers come back within a minute; the copied game stays in the library folder; the desktop's file-system icons are turned on
again in Desktop settings.
