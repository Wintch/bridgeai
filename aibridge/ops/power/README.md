# Power budget (tope de potencia)

The machines on one supply (the operator's 1000 VA stabilizer: every server, not the operator's PC) must stay under its watts. The
supply reports nothing, so `power_budget.py` adds up an estimate every 20 s: a table per machine (asleep / idle / load), the real draw of
each GPU from its gate, and whether the wake service sees the machine awake. See the module docstring for the rules.

- **Admission:** the wake service asks `POST /admit {"machine", "wait": true}` before it wakes a machine. A 409 `power` answer means
  "no room now": the machine is queued, and this service asks the wake service to wake it when there is room (arrival order).
- **Hold:** over `budget_w x margin`, nothing new is admitted and each awake GPU host is put in maintenance with owner `power` (the
  gate's `POST /power/maintenance`, with its own token, always with an end and renewed while the hold lasts; B29). What runs ends at its own pace. Under `budget_w x release` it lets go (it never lifts the
  operator's own maintenance).
- **Person:** nobody is notified unless they asked for something; the bot or the door then says "maintenance / waiting for power".

## Install (the wake service's VM, as root)
1. `install -m 0755 ops/power/power_budget.py /usr/local/sbin/bridgeai-power`
2. `install -d -m 0700 /etc/bridgeai-power`; write `/etc/bridgeai-power/power.json` from `power.json.example` (mode 0600): the label's
   W in `budget_w`, the gate's LAN address, the table, and the wake service's LAN address in `estado_url` / `despertar_url` (it may not
   listen on 127.0.0.1). Only machines the wake service knows: an unknown one is counted at its load.
3. A new token for the power budget only: on aishur, `GATE_POWER_TOKEN=` in `gpu-host/host.env` (a fresh value, different from
   `GATE_TOKEN` and `GATE_HOST_TOKEN`) and a gate restart; the same value in `/etc/bridgeai-power/aishur-power.token` (0600), by the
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

The gate side (`/power/state`, `/power/maintenance`, `GATE_POWER_TOKEN`, `gpu.draw_w` in the state) ships with B29 on the GPU host.
A restart of this service keeps its queue (systemd StateDirectory) and lifts a maintenance of owner `power` left by a run that died.
