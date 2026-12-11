# Event bus broker: what is here and what is not

The bus is a NATS server with JetStream. It carries **control events only** (names, ids, counts, timestamps, references), never chat
text, tokens or personal data. Today it runs in *shadow mode*: publishers send events, one read-only subscriber records them, and
nothing acts on them yet. The decision to act on events is a later phase.

## In this directory

| File | What it is |
|---|---|
| `sombra.py` | The shadow subscriber. Subscribes to `ev.>`, `sched.>`, `state.>` and `hb.>` with a user that may not publish, and writes one bounded JSON line per event to `sombra.jsonl` (rotates at 5 MB, keeps 3 old files). Reconnects with a growing pause (1 s to 30 s). Standard library only. |
| `sombra_selftest.py` | Offline test with a fake server: a normal event, hostile payloads, rotation, the credentials file, and the TLS upgrade (with and without a CA). Run by `ops/run_selftests.sh`. |

The publisher side is `ops/lib/bus.py` (`publish(subject, data, msg_id=None)`: never blocks, never raises, one fresh connection per
event, logs `ok`, `dup` or `fail` per event). Both sides read the same credentials file.

## Credentials file

A JSON file, mode `0600`, outside every stack's bind mounts:

```json
{"url": "nats://HOST:4222", "user": "...", "pass": "...", "ca": "/path/to/ca.crt"}
```

- `$BUS_CONFIG` names the file. For `bus.py` the default is `~/.config/aibridge-bus/bus.json`; no file means publishing is a no-op.
  `sombra.py` has no default and needs `$BUS_CONFIG` (systemd `LoadCredential`).
- `ca` is optional. With it, the connection is upgraded to TLS right after the server's `INFO` and verified against that CA
  (host name or address checked against the certificate). Without it the connection stays plain. A server that still allows plain
  connections accepts both, so a publisher can be switched one at a time.
- One user per role: publishers may publish, the shadow user may only subscribe.

## Subject families

| Prefix | Meaning |
|---|---|
| `ev.` | Something happened (for example `ev.wake.<host>.<via>`, a wake request). |
| `sched.` | A schedule or an alarm was announced. |
| `state.` | A component announced its state. |
| `hb.` | Heartbeat. |

Tokens are normalized by `bus.token()` (lower case, `[a-z0-9_-]`); the original value belongs in the payload, never in the subject.
Publishers set a message id so JetStream can drop duplicates.

## Running the shadow subscriber

```
BUS_CONFIG=/path/to/bus.json STATE_DIRECTORY=/var/lib/broker-sombra python3 -I sombra.py
```

On a host it runs as a systemd service on the always-on machine, with `StateDirectory=broker-sombra`. A restart loses nothing a later
comparison needs: JetStream keeps its own durable copy, and `sombra.jsonl` can be compared with the streams afterwards.

## Not in this repository

- The server itself (container, `nats-server.conf`, accounts, stream definitions, certificates and their keys).
- Backups of the server's state and the test that they restore.
- Any address, credential or topology of a real installation. Those live with the operator.

Before relying on the broker for something that must not be lost, check on the real installation that a backup exists **and was
restored once into a scratch server**.

## Tests

```
python3 -I aibridge/ops/broker/sombra_selftest.py
python3 -I aibridge/ops/lib/bus_selftest.py
```
