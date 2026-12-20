# Power budget (a cap on watts)

The machines on one supply (a stabilizer or UPS with a limited rating) must stay under its watts. The
supply reports nothing, so `power_budget.py` adds up an estimate every 20 s: a table per machine (asleep / idle / load), the real draw of
each GPU from its gate, and whether the wake service sees the machine awake. See the module docstring for the rules.

- **Admission:** the wake service asks `POST /admit {"machine", "wait": true}` before it wakes a machine. A 409 `power` answer means
  "no room now": the machine is queued, and this service asks the wake service to wake it when there is room (arrival order).
- **Hold:** over `budget_w x margin`, nothing new is admitted and each awake GPU host is put in maintenance with owner `power` (the
  gate's `POST /power/maintenance`, with its own token, always with an end and renewed while the hold lasts). What runs ends at its own pace. Under `budget_w x release` it lets go (it never lifts the
  operator's own maintenance).
- **Person:** nobody is notified unless they asked for something; the bot or the door then says "maintenance / waiting for power".

## Install (the wake service's VM, as root)
1. `install -m 0755 ops/power/power_budget.py /usr/local/sbin/bridgeai-power`
2. `install -d -m 0700 /etc/bridgeai-power`; write `/etc/bridgeai-power/power.json` from `power.json.example` (mode 0600): the label's
   W in `budget_w`, the gate's LAN address, the table, and the wake service's LAN address in `estado_url` / `despertar_url` (it may not
   listen on 127.0.0.1). Only machines the wake service knows: an unknown one is counted at its load.
3. A new token for the power budget only: on accel1, `GATE_POWER_TOKEN=` in `gpu-host/host.env` (a fresh value, different from
   `GATE_TOKEN` and `GATE_HOST_TOKEN`) and a gate restart; the same value in `/etc/bridgeai-power/accel1-power.token` (0600), by the
   inside path (ssh stdin), never in a chat. It reads `/power/state` and sets or lifts the maintenance of owner `power` (always with an
   end, 1-60 min); it opens nothing else on the gate.
4. `bridgeai-power selftest-config /etc/bridgeai-power/power.json`, then
   `CREDENTIALS_DIRECTORY=/etc/bridgeai-power bridgeai-power check --config /etc/bridgeai-power/power.json` (one reading, changes
   nothing; the variable makes the bare token file name resolve as it will under systemd, and `check` warns if it cannot be read).
5. `install -m 0644 ops/power/bridgeai-power.service /etc/systemd/system/`, `systemctl daemon-reload`,
   `systemctl enable --now bridgeai-power`, `systemd-analyze security bridgeai-power`.
6. The wake service: before a WoL, `POST http://127.0.0.1:8795/admit {"machine": NAME, "wait": true}`. On 409, do not wake; answer
   the caller `{"estado": "en espera por consumo", "posicion": N}`. If the power service does not answer, wake as before (fail open: the
   budget is a guard, not the wake path).
7. The test: `budget_w` set low on purpose, wake two machines; the second waits and comes in alone when the first sleeps.

The gate side (`/power/state`, `/power/maintenance`, `GATE_POWER_TOKEN`, `gpu.draw_w` in the state) is part of the GPU gate (`gpu-host/gate/`):
update the gate on the GPU host before starting this service.
A restart of this service keeps its queue (systemd StateDirectory) and lifts a maintenance of owner `power` left by a run that died.

## Known interaction: an awake stack host can hold the GPU host in the queue

With the values of `power.json.example` (`budget_w` 600, so the limit is 600 x 0.85 = 510 W; `extra_w` 30; hv1 idle 35, hv2 idle 80,
hv4 idle 35, accel1 asleep 3, `load_w` 350 with a gate, so its `wake_w` defaults to 350), a wake is admitted only if
`total + (wake_w - current estimate) <= limit`:

- hv4 awake: total 35+80+35+3+30 = 183 W; accel1 needs 350-3 = 347 W; 183+347 = 530 > 510. accel1 is refused and queued until hv4
  sleeps. An entry older than `queue_ttl_s` (1800 s) is dropped, not admitted; a new `/despertar` queues it again.
- hv4 asleep: total 151 W; 151+347 = 498 <= 510. accel1 is admitted.

So an ordinary chat that wakes hv4 can keep the GPU host waiting. `power_budget_selftest.py` covers these numbers. Every table value
is an estimate until a meter replaces it, so the real margin may be larger or smaller than the table says.

Two ways out, both configuration only (the code does not change); which one, if any, is the operator's decision:

1. Lower `wake_w` of accel1 toward its idle (it defaults to `load_w`). It admits the wake earlier, but the reservation then counts less
   than the card can draw; the hold at the limit and the measured GPU draw still apply after `reserve_s`.
2. Raise `budget_w`. This moves the limit itself and removes real protection of the supply.
