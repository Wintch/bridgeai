# Archiving a stack nobody uses

Purpose: take a stack that nobody uses off the Docker host without losing its data. For the operator. State: detection and
`ops/archive_stack.sh` exist; archiving and restoring are run by hand, and nothing is done automatically.

## Which stacks are flagged

A stack is flagged after **7 days** without use, or when no use is on record. Use means the person's own messages, as the waker records
them (`human_ts` in `ops/wake/<stack>.state.json`); a cron job, a deploy or an update does not count.

- `ops/after_batch.py` reports it as the failing check `inactive.<stack>`. Its exemptions are `ARCHIVE_EXEMPT` in `BUILD_DIR/after_batch.env`.
- The telemetry report lists the same stacks (`ARCHIVE_EXEMPT` in `ops/ops.env`).

List in `ARCHIVE_EXEMPT` the stacks whose cron jobs are their work (for example a bot that publishes to a channel) and your own.
Nothing is sent to the person.

## Archive

```
ops/archive_stack.sh STACK                # dry run: what would be archived, where, and what would be detached
ops/archive_stack.sh STACK --apply        # do it
ops/archive_stack.sh STACK --purge-local  # after a restore test: delete the copy left on the Docker host
```

Run it from the build machine. Settings, from the environment or `BUILD_DIR/after_batch.env`:

| Setting | Meaning |
|---|---|
| `AIBRIDGE_HOST` | the Docker host (`user@host`) |
| `ARCHIVE_HOST`, `ARCHIVE_DIR` | where the archive goes: an always-on host and a folder on its disk. An HDD is enough: the archive uses no RAM and is rarely read |
| `ARCHIVE_PASS_FILE` | optional ssh password file for `ARCHIVE_HOST`, read by `sshpass` |
| `ARCHIVE_GPG_FPR_FILE` | a file with the fingerprint of the operator's GPG key (default `~/.config/backup-pc/fpr`); its public key must be in the build machine's keyring |

What `--apply` does, in this order. Nothing is removed before the archive is verified:

1. **Checks:** the stack is in `ops/wake/stacks.json` and has its folder, its brain container is stopped, no update is pending, no recreate
   is running, it is not in `ARCHIVE_EXEMPT`, the encryption key is there and the archive host answers.
2. **Archive:** `stacks/STACK/` (environment, persisted data, workdir, gateways), its waker state files, and its entries in
   `stacks.json`, the private master `ops/gateways.json` and the shared projects list. It is packed on the Docker host, encrypted on the
   build machine to the operator's public key, copied to the archive host and checked there by SHA-256.
3. **Detach:** the stack's containers and network are removed, it leaves `stacks.json` (so deploys no longer recreate it, and the waker
   is restarted), its master gateways entry moves to `archived_stacks`, the shared projects stop listing it, and its folder moves to
   `~/archived/STACK` on the Docker host.

Its cron jobs do not run while it is archived, and messages to its bot get no answer.

## Restore

By hand; a message from the person does not restore anything.

1. Decrypt and list first: `gpg -d ARCHIVE | tar t | head`.
2. Unpack on the Docker host as root (inside a container, as the packing does). The archive holds `stacks/STACK/` and `meta/`; put
   the former back at `~/aibridge/stacks/STACK`.
3. Put the entries of `meta/archive-manifest.json` back in `stacks.json` and the master gateways file, and add the stack to the shared
   projects again (`projects.json`, at the top of the archive, names them).
4. Restart the waker and run `ops/recreate_hermes.sh STACK`.

Do a restore test before `--purge-local`, which deletes the copy left on the Docker host.

## Deleting data

Archiving never deletes a person's data: it moves it from the running host into the encrypted archive. Deleting an archive is a separate
decision (the person's request, or a retention period the operator has told them about beforehand), and no script here does it.
