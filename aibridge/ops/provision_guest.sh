#!/bin/bash
# Create (or print the credentials of) a standalone Hermes instance for one person. Run on the Docker host from ~/aibridge.
#   ./ops/provision_guest.sh <name> [--model provider/model-id] [--telegram-token T --telegram-user ID]
#                                   [--operator-account --nim-key KEY]
# Default = URL + key only: an OpenAI-compatible endpoint with its own API key, plus a dashboard login where
# the user chooses the model and enters their own keys. Telegram is optional. No operator keys are put inside, unless the
# guest belongs to the OPERATOR's own account: only with --operator-account (or OPERATOR_ACCOUNT=1) is --nim-key (the operator's
# NIM key) written as NVIDIA_API_KEY. --nim-key without it is refused: a key belongs to one account and is never lent.
set -euo pipefail
cd "$(dirname "$0")/.."
NAME="${1:-}"; shift || true
[[ "$NAME" =~ ^[a-z][a-z0-9-]{1,19}$ ]] || { echo "usage: $0 <name: a-z 0-9 -, 2-20 chars> [options]" >&2; exit 2; }
NIM_KEY=""; OPERATOR_ACCOUNT="${OPERATOR_ACCOUNT:-}"; PROVIDER="nvidia"; MODEL="nvidia/nemotron-3.5-super-vl-120b-a12b"; TG_TOKEN=""; TG_USER=""
while [ $# -gt 0 ]; do
  case "$1" in
    --nim-key) NIM_KEY="$2"; shift 2;;
    --operator-account) OPERATOR_ACCOUNT=1; shift;;
    --model) PROVIDER="${2%%/*}"; MODEL="$2"; shift 2;;
    --telegram-token) TG_TOKEN="$2"; shift 2;;
    --telegram-user) TG_USER="$2"; shift 2;;
    *) echo "unknown option $1" >&2; exit 2;;
  esac
done
if [ "$OPERATOR_ACCOUNT" != 1 ]; then
  [ -z "$NIM_KEY" ] || { echo "refused: --nim-key writes the operator's key, which only a guest of the operator's own account may carry. Add --operator-account (or OPERATOR_ACCOUNT=1) if it is, or leave the key out: the user adds their own in the dashboard." >&2; exit 2; }
  NIM_KEY=""
fi
LAN_IP="${LAN_IP:-$(grep -m1 '^LAN_IP=' .env 2>/dev/null | cut -d= -f2)}"; : "${LAN_IP:?set LAN_IP (the host LAN address) in ~/aibridge/.env}"
DIR="$PWD/guests/$NAME"
ENVF="$DIR/.env"
COMPOSE=(docker compose -p "guest-$NAME" -f guests/docker-compose.guest.yml --env-file "$ENVF")
[ -e "guests/$NAME/nonroot" ] && COMPOSE+=(-f guests/nonroot.override.yml)   # S7: this guest runs as the unprivileged uid (ops/stack_nonroot.sh)
[ -e "guests/$NAME/credproxy/credproxy.env" ] && COMPOSE+=(-f guests/credproxy.override.yml)   # S11: the credential proxy (ops/credproxy.py)

if [ ! -f "$ENVF" ]; then
  mkdir -p "$DIR/persist" "$DIR/workdir" "$DIR/videos"
  mkdir -p "$DIR/gateways" && chmod 755 "$DIR/gateways"   # mounted read-only at /etc/aibridge: URLs and model names, no secrets
  . ops/lib/alloc.sh   # subnet and ports shared with stacks, never colliding
  # umask 077 ONLY for the .env (secrets); it used to stay on for the rest of the script (same defect as provision_stack.sh: whatever
  # is created later comes out 0600/0700 by accident, and a reader without DAC_OVERRIDE gets "Permission denied").
  ( umask 077; cat > "$ENVF" ) <<ENV
GUEST_NAME=$NAME
GUEST_DIR=$DIR
LAN_IP=$LAN_IP
GUEST_SUBNET=172.28.$(alloc_subnet).0/24
API_PORT=$(alloc_port 8650)
DASH_PORT=$(alloc_port 9120)
HERMES_API_KEY=hk-$(openssl rand -hex 24)
DASH_USER=$NAME
DASH_PASSWORD=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-20)
DASH_SECRET=$(openssl rand -hex 32)
HERMES_MODEL_PROVIDER=$PROVIDER
HERMES_MODEL_DEFAULT=$MODEL
NVIDIA_API_KEY=$NIM_KEY
TELEGRAM_BOT_TOKEN=$TG_TOKEN
TELEGRAM_ALLOWED_USERS=$TG_USER
ENV
  echo "created $ENVF"
else
  echo "guest '$NAME' already exists, (re)starting with its saved settings"
  if ! grep -q '^GUEST_SUBNET=' "$ENVF"; then  # created before guests had their own subnet: move it onto one
    . ops/lib/alloc.sh
    echo "GUEST_SUBNET=172.28.$(alloc_subnet).0/24" >> "$ENVF"
    "${COMPOSE[@]}" down 2>&1 | tail -1   # the network has to be recreated on the new subnet
  fi
fi

[ -d "$DIR/gateways" ] || { mkdir -p "$DIR/gateways" && chmod 755 "$DIR/gateways"; }   # a guest made before the mount existed
"${COMPOSE[@]}" config -q
# The waker puts a brain started outside it back to sleep at once (ops/wake/stacks_add.py --guest), unless its recreate lock is held: hold it
# until the API answers, then let go (the guest goes back to sleep when nobody uses it; a Telegram message wakes it).
mkdir -p ops/wake; exec 9>"ops/wake/guest-$NAME.recreate.lock"
flock -w 300 9 || { echo "another recreate of guest-$NAME is running: try again later" >&2; exit 3; }
"${COMPOSE[@]}" up -d 2>&1 | tail -2
# Read the .env, do not run it (a value with ; $(...) or backticks would execute): see ops/lib/envfile.sh
. ops/lib/envfile.sh; load_env "$ENVF"
echo -n "waiting for the API"; for i in $(seq 1 60); do
  [ "$(curl -s -m2 -o /dev/null -w %{http_code} "http://$LAN_IP:$API_PORT/health")" = 200 ] && { echo " up after ~$((i*3))s"; break; }; echo -n .; sleep 3; done
exec 9>&-   # the checks are over: the waker may judge it now

cat > "$DIR/credentials.txt" <<CRED
Hermes instance for: $NAME
API (OpenAI-compatible):  http://$LAN_IP:$API_PORT/v1     model name: hermes-agent
API key:                  $HERMES_API_KEY
Dashboard (model + keys): http://$LAN_IP:$DASH_PORT      user: $DASH_USER   password: $DASH_PASSWORD
Starting model:           $HERMES_MODEL_DEFAULT   (provider $HERMES_MODEL_PROVIDER)
Own keys:                 $([ -n "$NVIDIA_API_KEY" ] && echo "NVIDIA key provided (the operator's own account, --operator-account)" || echo "none: the user adds their own in the dashboard")
Telegram:                 $([ -n "$TELEGRAM_BOT_TOKEN" ] && echo "enabled" || echo "not enabled (optional)")
CRED
chmod 600 "$DIR/credentials.txt"
cat "$DIR/credentials.txt"
