# Build watch: build alerts every 6 h, with no machine woken

`ops/after_batch.py` judges which build each stack's brain and each desktop place runs, and tells the ops bot when a build is older than
7 days (`build-age`), behind the newest build for more than 6 h (`build-behind`), or behind for a day while in use the whole time
(`build-review`). It only runs when someone runs it on the build machine, by hand or at closing, and that machine is not always on.
So these alerts did not fire on their own. `ops/build_watch.py` runs the same judgement (`after_batch.judge_builds`) every 6 h on the
always-on machine, and it never wakes a host.

## Where it runs, and why there

| Piece | Machine | When |
|---|---|---|
| `build_watch.py push`, `build-snapshot.timer` | Docker host (user `aibridge`) | hourly, **only while the host is awake** |
| `build_watch.py push`, the waker's `ops/wake/on_sleep.d/70-build-watch` | Docker host (user `aibridge`) | after every stack stop |
| `build_watch.py receive docker_host` | always-on machine, the forced command of a restricted ssh key ("the door", install step 2) | on each push |
| `build_watch.py run`, `build-watch.timer` | always-on machine (the user that runs the workers) | every 6 h (00:20, 06:20, 12:20, 18:20) |

- **after_batch.py cannot run on the always-on machine.** It needs the build machine's `BUILD_DIR` (`pipeline.env`, `after_batch.env`,
  `out/DEPLOYED`, `deploys.log`, the registry CA), git history for commit dates, and ssh into the Docker host and the GPU host. The
  always-on machine has no ssh into the Docker host, and that is a deliberate choice. Only the other direction exists, a restricted door.
  Its alerts also go out through notify on the Docker host. So after_batch stays on the build machine, as a full pass for closing.
- **The rows live on the Docker host, and they cannot change while it sleeps.** A stack's image only changes through a recreate
  (deploy or waker), and both need the host awake. The waker applies a pending update as a stack goes idle, and the host sleeps soon
  after its last stack stops, so an hourly push alone could miss that last change. The sleep hook pushes after every stop (the update's
  recreate ends in a stop too), so the last rows pushed before a sleep stay true for the whole sleep. The always-on side only moves
  the clock on:
  - ages grow;
  - a pending update has waited longer;
  - rows older than 2 h count as "not in use", because nobody uses a sleeping host, so there is no `build-review` from stale rows.
- **Nothing is woken.**
  - The push timer is not `Persistent` and has no `WakeSystem`. It must never be added to the host's wake-alarm timer list. The sleep
    hook runs only after a stop the waker made, on an awake host.
  - The watch reads two small files and sends at most a few ops-bot messages. It makes no ssh, docker or wake-service call.
  - A sleeping host is simply not asked. Its last rows are judged.
- **Done stamp:** each run writes `~/.local/state/aibridge-build-watch/stamps/build-watch/<YYYY-MM-DD>.json` (the last run of that day),
  with `{job, run_id, host, started, finished, rc, counts}`. The counts are units, alerts, resolved, failing, and the age of each
  host's rows. A monitor can read it to notice that the job stopped running.
- **Same messages as after_batch.** The keys and texts are the same, plus one line when the rows are older than 2 h: "as its host last
  showed it, dd/mm HH:MM". The quiet times are after_batch's less 20 min (the timer's random delay): age once a day, behind every
  6 h, review once a week. With the exact 6 h quiet, a run that started a few minutes early skipped the reminder to the run after.
  - Dedupe state is per machine (ops/lib/notify.py). With the watch installed, set `BUILD_ALERTS=watch` in the build machine's
    `BUILD_DIR/after_batch.env`. after_batch then sends only the places' build alerts, the stacks' are the watch's, and the operator
    does not get each one twice.
- **Zabbix (optional):** with `BUILDS_ZBX_HOST` and `BUILDS_ZBX_SERVER` (or `ZBX_SERVER`; `BUILDS_ZBX_PORT`, `ZBX_SENDER` for PSK)
  in the watch's environment (the service's `Environment=`, or a file named by `BUILD_WATCH_ENV`), each run also pushes the units'
  numbers to the `bridgeai builds` host, with after_batch's own code (`send_build_zabbix`). When Zabbix took them it owns `build-age`
  (High per unit through the hook action): the watch then sends no age alert and closes an open one saying Zabbix follows it.
  When Zabbix refused or did not answer, the watch sends the age alert itself. `build-behind` and `build-review` stay the watch's.
  This is one small TCP push to the Zabbix server per run; still nothing is woken. With `BUILD_ALERTS=watch` the stacks' numbers come
  only from here (after_batch pushes the places' only), so without these settings the stacks are not in Zabbix. The host and its
  template (`ops/zabbix/template_bridgeai_builds.yaml`) are created with `ops/zabbix/provision.py builds-host --name "bridgeai builds"
  --unit builds --addr <build machine address>,<always-on address> --import-template --apply` (a dry run without `--apply`; `--addr`
  sets `{$BUILDS.TRAPPER.HOSTS}`, the only senders accepted). It needs the Zabbix ops hook set up first (`provision.py apply` and
  `enable`).
- **Desktop places:** no GPU host pushes yet, because it has no door to the always-on machine. So places are still judged only by
  after_batch when it sees the GPU host awake. `build_watch.py snapshot --places`, `push --places` and `receive gpu` exist for when
  that door is added.

What it cannot see:
- git commit dates (the age is the image's build time, a little younger than the commit);
- the deploy time (behind is measured from the stack's pending-update mark, so a stack that was asleep at the deploy and recreated
  by the pipeline is never "behind").

Both are what after_batch also falls back to without git or `deploys.log`.

## Modes

```
build_watch.py snapshot [--places]   this host's build rows as one JSON payload (read-only: docker inspect, the waker's marks)
build_watch.py push [--places]       the snapshot through the door (BUILD_WATCH_PUSH unset: says so, does nothing; no answer: next tick;
                                     a failed collector or no stack row: nothing sent; key missing or refused: exit 1)
build_watch.py receive LABEL         the door's side: LABEL docker_host (stack rows) or gpu (place rows), payload on stdin, kept 0600
build_watch.py run [--dry-run]       judge, push to Zabbix when set, alert, resolve, stamp (--dry-run: print what it would send, no
                                     push, no stamp)
build_watch.py status                age of the kept rows, the last stamp
```

`receive` trusts nothing:
- at most 256 KB of UTF-8 JSON of the payload's shape (a refusal exits 2 and says why, never a traceback);
- only rows of the kind its label allows;
- only known fields, each of the right shape (names, 12-hex ids, revs, times, flags). Anything else is blanked or dropped and counted.

Only stack names, short ids, revs, times and flags travel. There are no people's data or tokens.

## Install (operator)

**1. Always-on machine**, as the user that runs the workers, from its copy of the repo (`~/bridgeai/aibridge`, kept up to date with
`main`; change the path in the service and in the door if yours differs):
```
cd ~/bridgeai/aibridge && python3 -I ops/build_watch_selftest.py
install -m 644 ops/build_watch_units/build-watch.service ops/build_watch_units/build-watch.timer ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now build-watch.timer
python3 -I ops/build_watch.py run --dry-run      # "no rows kept yet" until the first push
```
Alerts go through `ops/lib/notify.py` with the same `ops.env` the workers' notices use (default `~/aibridge/ops/ops.env`, or `OPS_ENV`).

**2. The door.** The Docker host runs `ssh <user@always-on> "builds docker_host"` with the payload on stdin. On the always-on machine
that key may do nothing else: a forced command answers it.

On the Docker host, as `aibridge`, make a key used only for this:
```
ssh-keygen -t ed25519 -N '' -f ~/.ssh/build_watch
```
On the always-on machine, as the user of step 1, save this as `~/bin/build-door` (mode 0755). The client's words arrive in
`SSH_ORIGINAL_COMMAND` and only this exact one is run:
```
#!/bin/sh
case "$SSH_ORIGINAL_COMMAND" in
  "builds docker_host") exec python3 -I "$HOME/bridgeai/aibridge/ops/build_watch.py" receive docker_host ;;
esac
echo "refused" >&2
exit 2
```
and add the public key (`~/.ssh/build_watch.pub` of the Docker host) to its `~/.ssh/authorized_keys`, on one line:
```
restrict,from="<docker host address>",command="/home/<user>/bin/build-door" ssh-ed25519 AAAA... build-watch
```
`push` runs ssh in batch mode, so accept the always-on machine's host key once from the Docker host (compare its fingerprint):
`ssh -i ~/.ssh/build_watch <user@always-on>` answers `refused`. If a key of the Docker host already has a forced command there, you can
add the `builds docker_host` branch to it instead of making a new key.

**3. Docker host**, as `aibridge` (ops/deploy_ops.sh copies `build_watch.py` and this folder, but installs units only from
`ops/*.service|timer`, so these are installed by hand):
```
printf 'BUILD_WATCH_PUSH=<user@always-on>\nBUILD_WATCH_KEY=~/.ssh/build_watch\n' > ~/aibridge/ops/build_watch.env; chmod 600 ~/aibridge/ops/build_watch.env
python3 -I ~/aibridge/ops/build_watch.py snapshot | head -c 300      # read-only look
python3 -I ~/aibridge/ops/build_watch.py push                         # "ok N row(s)"
install -m 644 ~/aibridge/ops/build_watch_units/build-snapshot.service ~/aibridge/ops/build_watch_units/build-snapshot.timer ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now build-snapshot.timer
```
Do **not** add `build-snapshot.timer` to the host's wake-alarm timer list. The sleep hook (`ops/wake/on_sleep.d/70-build-watch`) comes
with `deploy_ops.sh` and does nothing until `build_watch.env` exists; it pushes after each stack stop from then on.

**4. Build machine:** `BUILD_ALERTS=watch` in `BUILD_DIR/after_batch.env`. Stack build alerts that after_batch opened before on the
Docker host stay open there until they are resolved by hand: `python3 ~/aibridge/ops/lib/notify.py resolve build-age:stacks`, and the
same for each `build-behind:<stack>` / `build-review:<stack>` that `notify.py`'s state still lists.

**Check:**
- `build_watch.py status` on the always-on machine;
- `journalctl --user -u build-watch` there;
- `journalctl --user -u build-snapshot` on the Docker host.

**Undo:** `systemctl --user disable --now build-watch.timer` (or `build-snapshot.timer`), remove `build_watch.env` on the Docker host
(the sleep hook then does nothing), and drop `BUILD_ALERTS=watch`.
