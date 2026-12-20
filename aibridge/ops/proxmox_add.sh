#!/bin/bash
# Add or update one Proxmox VE host for `gateway proxmox` in a stack's Hermes .env. Run it on the operator's
# own computer:  AIBRIDGE_HOST=aibridge@<docker-host> ops/proxmox_add.sh [stack]   (stack: user50, the default, or a stack name)
#
# It asks for the name (the Zabbix group suffix: hv1 for bridgeai/hv1), the URL, the token id and, hidden, the token
# secret; reads the certificate fingerprint the host presents and asks you to compare it with the node's own
#   openssl x509 -noout -fingerprint -sha256 -in /etc/pve/local/pveproxy-ssl.pem   (or pve-ssl.pem when that is missing)
# The secret travels on stdin only: never in argv, a file or the transcript. The .env keeps its other lines and mode 600.
# An empty secret keeps the token already stored for that entry (to name or re-pin a host without retyping it).
# An URL equal to the stack's unsuffixed PROXMOX_URL updates that entry and names it (PROXMOX_NAME); any other is added
# to PROXMOX_HOSTS with PROXMOX_<NAME>_URL|_TOKEN|_FINGERPRINT. When the stack is awake, its live copy is written too
# (start_hermes.sh flushes the live .env over the persisted one at the next stop).
set -euo pipefail
HOST=${AIBRIDGE_HOST:?set AIBRIDGE_HOST=user@host}
STACK=${1:-user50}
if [ "$STACK" = user50 ]; then PERSIST=aibridge/hermes-config; CT=aibridge-hermes-agent
else PERSIST=aibridge/stacks/$STACK/persist; CT=stack-$STACK-hermes; fi

read -rp "name (= Zabbix group without 'bridgeai/', e.g. hv1): " N
[[ "$N" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "invalid name" >&2; exit 1; }
read -rp "URL (https://IP:8006): " U
[[ "$U" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?/?$ ]] || { echo "invalid URL" >&2; exit 1; }
U=${U%/}
read -rp "token id (e.g. hermes@pve!hermes): " TID
[[ "$TID" =~ ^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+![A-Za-z0-9._-]+$ ]] || { echo "invalid token id" >&2; exit 1; }
read -rsp "token secret (not shown; empty = keep the one already stored for that URL): " TS; echo
HP=${U#https://}; [[ "$HP" == *:* ]] || HP=$HP:8006
F=$(openssl s_client -connect "$HP" </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256 | cut -d= -f2)
[ -n "$F" ] || { echo "could not read the certificate of $HP" >&2; exit 1; }
echo "fingerprint presented by $HP:"; echo "  $F"
read -rp "is it the same as the one the node shows? (y/n) " OK
# "y", or the yes word of an installed language (locales/<language>/ops.proxmox_add.data.json)
yes_words() { python3 -I -c 'import importlib.util as u, sys
s = u.spec_from_file_location("aibridge_lang", sys.argv[1]); L = u.module_from_spec(s); s.loader.exec_module(L)
print("\n".join(L.words("ops.proxmox_add", "yes")))' "$(dirname "$0")/../aibridge_lang.py" 2>/dev/null; }
[ "$OK" = y ] || { [ -n "$OK" ] && yes_words | grep -qxF -- "$OK"; } || { echo "cancelled: nothing saved" >&2; exit 1; }

PY=$(base64 -w0 <<'EOF'
import os, re, sys
n, u, tok, fp = [x.strip() for x in sys.stdin.read().split("\n")[:4]]
p = os.environ["P"]
lines = open(p).read().splitlines() if os.path.exists(p) else []
get = lambda k: next((l.split("=", 1)[1] for l in lines if l.startswith(k + "=")), "")
if get("PROXMOX_URL").rstrip("/") == u:
    pre, extra = "PROXMOX_", {"PROXMOX_NAME": n}
else:
    pre = "PROXMOX_" + re.sub(r"[^A-Z0-9]", "_", n.upper()) + "_"
    names = [x.strip() for x in get("PROXMOX_HOSTS").split(",") if x.strip()]
    extra = {"PROXMOX_HOSTS": ",".join(names + ([n] if n not in names else []))}
if tok.endswith("="):                                    # empty secret: keep the stored one (same token id only)
    old = get(pre + "TOKEN")
    if not old or old.rsplit("=", 1)[0] != tok[:-1]:
        sys.exit(f"there is no token {tok[:-1]} stored for {n}: nothing changed")
    tok = old
new = dict(extra, **{pre + "URL": u, pre + "TOKEN": tok, pre + "FINGERPRINT": fp})
out = [l for l in lines if l.split("=", 1)[0] not in new] + [f"{k}={v}" for k, v in new.items()]
with open(p + ".n", "w") as f:
    f.write("\n".join(out) + "\n")
os.chmod(p + ".n", 0o600)
os.replace(p + ".n", p)
print(f"saved in {p}: {n} ({pre}*)")
EOF
)
printf '%s\n%s\n%s\n%s\n' "$N" "$U" "$TID=$TS" "$F" | ssh "$HOST" "V=\$(cat)
printf '%s\n' \"\$V\" | docker run --rm -i -e P=/p/.env -w / --entrypoint python3 -v ~/$PERSIST:/p aibridge-hermes-agent:latest -I -B -c \"import base64;exec(base64.b64decode('$PY'))\"
if [ \"\$(docker inspect -f '{{.State.Running}}' $CT 2>/dev/null)\" = true ]; then
  printf '%s\n' \"\$V\" | docker exec -i -w / -e P=/root/.hermes/.env $CT python3 -I -B -c \"import base64;exec(base64.b64decode('$PY'))\"
fi"
echo "done. Try it in the chat (for example \"check proxmox\"), or in the stack: gateway proxmox --host $N"
