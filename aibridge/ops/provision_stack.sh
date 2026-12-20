#!/bin/bash
# Create (or re-print) a full per-person web stack on the Docker host: own Hermes + Open WebUI + nginx + TTS, own data and network.
#   ./ops/provision_stack.sh <name> [--public-host host] [--lang es|ru|en|auto] [--model provider/model-id]
#                                   [--telegram-token T --telegram-user ID] [--jobfinder bundle.tgz]
#                                   [--operator-account --nim-key KEY] [--nonroot GID]
# --nonroot GID: the agent runs as the unprivileged uid 10001, not as root (S7). GID is a group made only for this, with the account that
# runs this script in it: STACK_SHARED_GID=GID and AGENT_UMASK=007 go into the stack's .env (unless it names a group already) and
# ops/stack_nonroot.sh gives the folders to the agent before the first `up`. On a stack that is running as root this converts it
# (stopped, owners recorded so `ops/stack_nonroot.sh off` can go back, started again); with the marker already there it changes nothing
# (a stack converted without a shared group gets one with `ops/stack_nonroot.sh off`, then this option again).
# --jobfinder: also install the clean job-search system (see make_jobfinder_bundle.sh / install_jobfinder.sh).
# The person gets: a web URL + admin login, a Hermes dashboard login (to pick the model and enter THEIR OWN keys).
# Keys belong to ACCOUNTS (a person or a company); a key is never shared between two accounts and the operator never pays for
# anyone. So by default NO provider key is written: the person adds their own on the keys page (/keys/) and until then the
# bot answers with one line pointing there. --operator-account (or OPERATOR_ACCOUNT=1) says the new stack belongs to the
# OPERATOR's own account (a test or business bot of the operator's): only then --nim-key KEY (the operator's NIM key) is
# written as NVIDIA_API_KEY and workdir/.starter-key marks it (the welcome and the first reply say how to add a key of
# their own). --nim-key without --operator-account is refused. Telegram is optional; a bot can be added later with
# ops/stack_telegram.py, which reads the token from stdin (keeps it out of ps and shell history).
# Options are read only when the stack is new: on a re-run (its .env exists) they are ignored and the summary is re-printed
# (except --lang, --nonroot, the .starter-key mark of --operator-account and --jobfinder, which act on every run). A re-run starts the stack and applies the Open
# WebUI preset again, so run it while nobody uses the stack; the script pauses the waker meanwhile so it does not stop it mid-run.
# The port to give to the edge VM is printed at the end (WEB_PORT).
set -euo pipefail
cd "$(dirname "$0")/.."
NAME="${1:-}"; shift || true
[[ "$NAME" =~ ^[a-z][a-z0-9]{1,19}$ ]] || { echo "usage: $0 <name: a-z0-9, 2-20 chars> [options]" >&2; exit 2; }
NONROOT_GID=""; NIM_KEY=""; OPERATOR_ACCOUNT="${OPERATOR_ACCOUNT:-}"; PROVIDER="nvidia"; MODEL="nvidia/nemotron-3.5-super-vl-120b-a12b"; TG_TOKEN=""; TG_USER=""; JOBFINDER=""; PUBLIC_HOST="$NAME.${PUBLIC_DOMAIN:-example.com}"  # export PUBLIC_DOMAIN (real domains are not kept in the repo)
while [ $# -gt 0 ]; do
  case "$1" in
    --public-host) PUBLIC_HOST="$2"; shift 2;;
    --nim-key) NIM_KEY="$2"; shift 2;;
    --operator-account) OPERATOR_ACCOUNT=1; shift;;
    --model) PROVIDER="${2%%/*}"; MODEL="$2"; shift 2;;
    --telegram-token) TG_TOKEN="$2"; shift 2;;
    --telegram-user) TG_USER="$2"; shift 2;;
    --jobfinder) JOBFINDER="$2"; shift 2;;
    --lang) LANGV="$2"; shift 2;;       # es|ru|en|auto: the language the person speaks (fixed STT language and voice)
    --nonroot) [[ "${2:-}" =~ ^[0-9]+$ ]] || { echo "--nonroot takes a numeric group id" >&2; exit 2; }; NONROOT_GID="$2"; shift 2;;
    *) echo "unknown option $1" >&2; exit 2;;
  esac
done
# The operator's key goes only into a stack of the operator's own account; anything else starts with no provider key.
if [ "$OPERATOR_ACCOUNT" != 1 ]; then
  [ -z "$NIM_KEY" ] || { echo "refused: --nim-key writes the operator's key, which only a stack of the operator's own account may carry. Add --operator-account (or OPERATOR_ACCOUNT=1) if this stack is the operator's; for a person, leave the key out: they add their own on the keys page (ops/stack_keys.py can load one they give you)." >&2; exit 2; }
  NIM_KEY=""
fi
LAN_IP="${LAN_IP:-$(grep -m1 '^LAN_IP=' .env 2>/dev/null | cut -d= -f2)}"; : "${LAN_IP:?set LAN_IP (the host LAN address) in ~/aibridge/.env}"
DIR="$PWD/stacks/$NAME"; ENVF="$DIR/.env"
COMPOSE=(docker compose -p "stack-$NAME" -f stacks/docker-compose.stack.yml -f stacks/hardening.override.yml --env-file "$ENVF")
[ -e "stacks/$NAME/nonroot" ] && COMPOSE+=(-f stacks/nonroot.override.yml)   # this stack runs as the unprivileged uid (ops/stack_nonroot.sh)
[ -e "stacks/$NAME/credproxy/credproxy.env" ] && COMPOSE+=(-f stacks/credproxy.override.yml)   # the credential proxy (ops/credproxy.py)

if [ ! -f "$ENVF" ]; then
  case "$PUBLIC_HOST" in *.example.com) echo "WARNING: PUBLIC_HOST is the placeholder $PUBLIC_HOST (no PUBLIC_DOMAIN exported, no --public-host). Open WebUI's CORS_ALLOW_ORIGIN and the name for the edge VM will be wrong: stop and re-run with one of them, or fix PUBLIC_HOST in $ENVF and recreate open-webui." >&2;; esac
  mkdir -p "$DIR/persist" "$DIR/workdir" "$DIR/videos" "$DIR/owui-data/uploads" "$DIR/web-outputs"
  chmod 755 "$DIR/web-outputs"
  # Wake-on-demand: nginx of this stack hands visits to the waker bound to the stack's network gateway (port 3099).
  mkdir -p "$DIR/wake"
  . ops/lib/alloc.sh   # subnet and ports shared with guests, never colliding
  n=$(alloc_subnet)
  # umask 077 ONLY for the .env (secrets). It used to stay on for the rest of the script, so everything made after it (gateways/,
  # voice/, what the child scripts create) came out 0700/0600 by accident; a reader without DAC_OVERRIDE (nginx with cap_drop ALL) then
  # got "Permission denied" on a file it was meant to read.
  ( umask 077; cat > "$ENVF" ) <<ENV
STACK_NAME=$NAME
STACK_DIR=$DIR
REPO_DIR=$PWD
LAN_IP=$LAN_IP
PUBLIC_HOST=$PUBLIC_HOST
STACK_SUBNET=172.28.$n.0/24
WEB_PORT=$(alloc_port 3001)
DASH_PORT=$(alloc_port 9130)
HERMES_API_KEY=hk-$(openssl rand -hex 24)
DASH_USER=$NAME
DASH_PASSWORD=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)
DASH_SECRET=$(openssl rand -hex 32)
ADMIN_EMAIL=$NAME@aibridge.local
OPENWEBUI_SECRET_KEY=$(openssl rand -hex 32)
OPENWEBUI_ADMIN_PASSWORD=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)
HERMES_MODEL_PROVIDER=$PROVIDER
HERMES_MODEL_DEFAULT=$MODEL
NVIDIA_API_KEY=$NIM_KEY
TELEGRAM_BOT_TOKEN=$TG_TOKEN
TELEGRAM_ALLOWED_USERS=$TG_USER
ENV
  printf 'set $waker http://172.28.%s.1:3099;\n' "$n" > "$DIR/wake/upstream.conf"
  chmod 644 "$DIR/wake/upstream.conf"   # explicit: nginx (cap_drop ALL, no DAC_OVERRIDE) must be able to read it
  echo "created $ENVF"
  NEW_STACK=1
else
  echo "stack '$NAME' already exists, (re)starting with its saved settings"
fi

NEW_STACK="${NEW_STACK:-0}"
# gateways/ is bind-mounted into Hermes (read-only): create it here so compose does not create it as root.
mkdir -p "$DIR/gateways" "$DIR/voice"
chmod 755 "$DIR/gateways" "$DIR/voice"   # explicit; they hold URLs and model names, no secrets
# voice/gateways.json (the GPU audio hosts of this person) comes from the master: put "voice": [...] for $NAME in ops/gateways.json and run ops/gateways_sync.py
# `deliver <file>` (web-interface skill) is part of every stack, not only job-search ones; refreshed on every run.
install -m 755 ops/deliver "$DIR/workdir/deliver" || echo "warning: could not install ops/deliver into $DIR/workdir" >&2
# --operator-account + --nim-key = the operator'"'"'s own key: mark the stack so the welcome banner (locales/<language>/welcome_starter.md) and the job-search skill
# (first reply on Telegram) tell the person the key is a trial one and how to get their own. Removing the file stops both.
[ "$OPERATOR_ACCOUNT" = 1 ] && [ -n "$NIM_KEY" ] && date +%F > "$DIR/workdir/.starter-key"
[ -n "$JOBFINDER" ] && ./ops/install_jobfinder.sh "$NAME" "$JOBFINDER"
"${COMPOSE[@]}" config -q
# Re-running this on a stack the waker already knows races with it: it saw the stack idle and stopped Open WebUI and Hermes in the
# middle of openwebui_setup.sh/stack_voice.sh ("curl: (22) ... 503"). Pause the waker for the run; the EXIT trap starts it
# again however the script ends (the normal path also restarts it at the end, below, to pick up stacks.json).
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
if [ "$NEW_STACK" = 0 ] && systemctl --user is-active --quiet aibridge-waker; then
  trap 'systemctl --user start aibridge-waker >/dev/null 2>&1 || true' EXIT
  systemctl --user stop aibridge-waker && echo "waker paused for this run (it comes back when the script ends)"
fi
# S7, before the first `up`, so a new stack's container never runs as root: the shared group in the .env, every folder the agent writes
# made here (Docker would make a missing one root's), then the owners and the marker.
if [ -n "$NONROOT_GID" ]; then
  if [ ! -e "$DIR/nonroot" ]; then
    [ -z "$(tail -c1 "$ENVF")" ] || echo >> "$ENVF"   # an edited file may lack its final newline
    grep -q '^STACK_SHARED_GID=' "$ENVF" || printf 'STACK_SHARED_GID=%s\nAGENT_UMASK=007\n' "$NONROOT_GID" >> "$ENVF"
    mkdir -p "$DIR/persist" "$DIR/workdir" "$DIR/videos" "$DIR/web-outputs" "$DIR/telegram-outbox"
    ./ops/stack_nonroot.sh on "$NAME" --no-recreate
    COMPOSE+=(-f stacks/nonroot.override.yml)
  fi
fi
"${COMPOSE[@]}" up -d 2>&1 | tail -5
# Read the .env, do not run it: `. "$ENVF"` executed whatever an API key or token typed on the command line contained (; $(...) backticks).
. ops/lib/envfile.sh; load_env "$ENVF"
WEB_UP=0
echo -n "waiting for the web UI"; for i in $(seq 1 60); do
  [ "$(curl -s -m2 -o /dev/null -w %{http_code} "http://$LAN_IP:$WEB_PORT/health")" = 200 ] && { echo " up after ~$((i*3))s"; WEB_UP=1; break; }; echo -n .; sleep 3; done
# openwebui_setup.sh signs in with curl -fsS and has no wait of its own: going on without the UI only ends in a cryptic curl error.
# Nothing is lost by stopping here: re-running the script re-uses the saved .env.
[ "$WEB_UP" = 1 ] || { echo; echo "ERROR: the web UI at http://$LAN_IP:$WEB_PORT did not answer /health in 180 s: stopping before the Open WebUI preset. Look at: docker compose -p stack-$NAME ps ; docker logs stack-$NAME-open-webui ; then re-run this script." >&2; exit 1; }

# Same preset as the main stack (system prompt for files/PDF/Mermaid, vision, private model, voice).
JOBS=$([ -n "$JOBFINDER" ] && echo 1 || echo 0) WELCOME=1 WELCOME_LANG="${LANGV:-}" OWUI_URL="http://$LAN_IP:$WEB_PORT" ENV_FILE="$ENVF" ADMIN_EMAIL="$ADMIN_EMAIL" TTS_URL="http://voice:8650/v1" STT_URL="http://voice:8650/v1" DOC_EXTRACTOR_URL="http://hermes:9998" ./ops/openwebui_setup.sh

[ -n "${LANGV:-}" ] && ./ops/stack_voice.sh "$NAME" --lang "$LANGV"

cat > "$DIR/credentials.txt" <<CRED
Stack for: $NAME
Web UI (give THIS to the edge VM):  http://$LAN_IP:$WEB_PORT      public name: https://$PUBLIC_HOST
  login:   $ADMIN_EMAIL   password: $OPENWEBUI_ADMIN_PASSWORD
Hermes dashboard (model + keys):    http://$LAN_IP:$DASH_PORT   user: $DASH_USER   password: $DASH_PASSWORD
Starting model: $HERMES_MODEL_DEFAULT (provider $HERMES_MODEL_PROVIDER)
LLM key: $([ -n "$NVIDIA_API_KEY" ] && echo "provided (the operator's own account key, --operator-account: .starter-key marks it)" || echo "NONE: the person adds their own on the keys page (/keys/)")
Telegram: $([ -n "$TELEGRAM_BOT_TOKEN" ] && echo enabled || echo "not enabled (optional)")
CRED
chmod 600 "$DIR/credentials.txt"; cat "$DIR/credentials.txt"

# Wake-on-demand: list it for the waker (from its .env) and reload the waker so it starts watching it.
python3 ops/wake/stacks_add.py "$NAME"
python3 -m json.tool ops/wake/stacks.json > /dev/null || { echo "ops/wake/stacks.json is not valid JSON: NOT restarting the waker (it would drop every stack). Fix it, then: systemctl --user restart aibridge-waker" >&2; exit 1; }
# Over a non-login ssh XDG_RUNTIME_DIR may be unset; a failed restart must not hide the "still to do" list below (set -e)
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
if systemctl --user restart aibridge-waker; then echo "waker reloaded: $NAME sleeps after 10 idle minutes and wakes on use"
else echo "WARNING: could not restart the waker: run  systemctl --user restart aibridge-waker  yourself" >&2; fi
# A stack created after docker-user-fw.service last loaded has no firewall pinhole to its waker, and nothing said so: a new stack's wake
# page timed out (504) for days. Probe the waker from the stack's own nginx. curl exit codes tell the cases apart:
# 0 answered (any HTTP status), 28 timeout = the INPUT DROP for guests = no pinhole, 7 refused = the waker is still binding its port
# (the packet got through: retry), anything else = could not probe. On 28 the script fixes it itself: aibridge may run exactly
# `sudo systemctl restart docker-user-fw.service`; without that rule it warns.
WAKER_URL=$(sed -E 's/.*(http[^;]+);.*/\1/' "$DIR/wake/upstream.conf")
probe_waker() {
  for _ in 1 2 3 4 5; do
    sleep 2; WAKER_RC=0
    docker exec "stack-$NAME-web" curl -s -m 4 -o /dev/null "$WAKER_URL/" >/dev/null 2>&1 || WAKER_RC=$?
    [ "$WAKER_RC" = 7 ] || break
  done
}
probe_waker
if [ "$WAKER_RC" = 28 ] && { sudo -n /usr/bin/systemctl reset-failed docker-user-fw.service >/dev/null 2>&1; \
                             sudo -n /usr/bin/systemctl restart docker-user-fw.service >/dev/null 2>&1; }; then
  echo "the firewall had no pinhole for $NAME's waker: reloaded docker-user-fw.service (sudo rule for aibridge)"
  probe_waker
fi
case "$WAKER_RC" in
  0) ;;
  28) echo "WARNING: $NAME's nginx cannot reach its waker ($WAKER_URL): the firewall has no pinhole for this stack yet, so its wake page times out (504)." >&2
      echo "         Needs root on the Docker host:  sudo systemctl restart docker-user-fw.service" >&2;;
  7) echo "WARNING: the waker is not listening on $WAKER_URL (connection refused after 5 tries): check  systemctl --user status aibridge-waker" >&2;;
  *) echo "WARNING: could not probe the waker of $NAME (exit $WAKER_RC): is stack-$NAME-web running?" >&2;;
esac
if [ "$NEW_STACK" = 1 ]; then
  cat <<NEXT

STILL TO DO BY HAND (needs root or another machine):
  1. only if the check above warned: sudo systemctl restart docker-user-fw.service   (opens this stack's gateway:3099 to its own nginx only; the script already does it when it can)
  2. edge VM: proxy https://$PUBLIC_HOST -> http://$LAN_IP:$WEB_PORT  (+ DNS and certificate)
NEXT
fi
