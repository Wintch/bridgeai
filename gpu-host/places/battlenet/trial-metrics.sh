#!/bin/bash
# Machine numbers for a consented trial of one desktop: no screen, keys, chats or files. Run on the GPU host, only with the person's yes.
#   trial-metrics.sh CONTAINER OUT.csv [GAME_PROGRAM]     one line every 15 s while the container runs; stop it with Ctrl+C
# GAME_PROGRAM: the game's program name (default "Diablo IV.exe"). TRIAL_INTERVAL_S (15); TRIAL_SAMPLES (0 = until stopped).
# Columns: browser connections to the web desktop, Battle.net and game processes, the card (whole host: GPU %, VRAM, encoder %,
# temperature, watts), the container's CPU and memory, bytes sent and received by the container.
set -u
[ $# -ge 2 ] || { echo "usage: trial-metrics.sh CONTAINER OUT.csv [GAME_PROGRAM]" >&2; exit 2; }
c=$1 out=$2 program=${3:-Diablo IV.exe}
interval=${TRIAL_INTERVAL_S:-15} samples=${TRIAL_SAMPLES:-0} n=0
game_re=${program//./\\.}
[ -s "$out" ] || echo "time,browsers,battlenet,game,gpu_pct,vram_mib,encoder_pct,gpu_temp_c,gpu_w,cpu_pct,mem,net_tx_bytes,net_rx_bytes" > "$out"
while true; do
  if [ "$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null)" = true ]; then
    gpu=$(nvidia-smi --query-gpu=utilization.gpu,memory.used,utilization.encoder,temperature.gpu,power.draw --format=csv,noheader,nounits | tr -d ' ')
    inside=$(docker exec -w / -e GAME_RE="$game_re" "$c" sh -c 'awk "\$4==\"01\" && \$2 ~ /:0BB[89]\$/" /proc/net/tcp /proc/net/tcp6 | wc -l; pgrep -fc "Battle\.net\.exe"; pgrep -fc "$GAME_RE"; awk "/eth0:/ {print \$10; print \$2}" /proc/net/dev' | tr '\n' ' ')
    read -r browsers bnet game tx rx <<< "$inside"
    stats=$(docker stats --no-stream --format '{{.CPUPerc}},{{.MemUsage}}' "$c" | tr -d ' %' | cut -d/ -f1)
    echo "$(date +%FT%T),$browsers,$bnet,$game,$gpu,$stats,$tx,$rx" >> "$out"
  fi
  n=$((n + 1)); [ "$samples" -gt 0 ] && [ "$n" -ge "$samples" ] && break
  sleep "$interval"
done
