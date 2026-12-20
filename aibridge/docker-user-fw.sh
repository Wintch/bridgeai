#!/bin/bash
# Firewall for ports published by containers + egress rules for GUEST instances.
# Install on the Docker host (needs root):
#   sudo install -m 755 ~/aibridge/docker-user-fw.sh /usr/local/sbin/docker-user-fw.sh && sudo /usr/local/sbin/docker-user-fw.sh
# Site addresses live in /etc/default/aibridge-fw (root-owned, never in git), for example:
#   LAN_CIDR=<lan-cidr>          the operator's LAN, allowed to reach published ports
#   EDGE_IP=<edge-ip>            the edge VM (reverse proxy), same
#   GUEST_PINHOLES=(                                one person's stack -> ONE LAN host:port per entry
#     "<stack subnet> <lan host ip> <tcp port>"     # why this exception exists
#   )
#   HOST_IP=<this host's LAN ip>                    needed only with HOST_PINHOLES
#   GUEST_DNS=(host)                             name servers every stack may ask, port 53 only. "host" = this machine's own
#                                                ones, read at each run (a home router or a provider's resolver is a private
#                                                address, so without this a stack cannot resolve any name); or IP addresses
#   HOST_PINHOLES=(                                 one person's stack -> ONE port of THIS host per entry: a host process (the GPU
#     "<stack subnet> <tcp port>"                   # gate, INPUT) or a container published here (the local llm, DOCKER-USER)
#   )
#   CREDPROXY_SUBNET=<subnet>    only if the main stack's credential proxy was given another network than the default below
#                                (stacks/credproxy.user50.override.yml; the same value goes in ~/aibridge/.env)
# (A "# ..." inside an entry's quotes is also tolerated: it is stripped before validation.)
# Installed as a boot-time system unit by docker-user-fw.service (next to this file); re-run it (systemctl restart
# docker-user-fw.service) after creating a stack, so its gateway:3099 pinhole below is added.
# `--early` (docker-user-fw-early.service) is the same rules before Docker starts: containers that restart at boot are published
# the moment the daemon is up, before docker-user-fw.service runs. It asks nothing of Docker (that would start it).
#
# Ports published by containers (docker run -p) do NOT go through ufw (INPUT),
# they go straight through DOCKER-USER in FORWARD. Without this, any -p is
# wide open to the whole internet. The container's response leaves with the
# bridge's own IP (not the LAN one) -> ESTABLISHED,RELATED has to be allowed
# first, otherwise return traffic gets dropped.
#
# LAN_CIDR and EDGE_IP (the edge VM that proxies the public vhosts) are the two addresses allowed to reach the
# published ports; both come from /etc/default/aibridge-fw.
#
# GUEST instances (ops/provision_guest.sh) each live in their own docker network carved out of
# GUEST_NET below. A new compose project would otherwise get the next free 172.x/16 (172.22...), which none of the
# rules below allow, so ALL of its outbound traffic would be dropped ("can't reach NVIDIA NIM").
# Guests are allowed to reach the INTERNET but NOT the LAN, other docker networks, or this host: a guest runs
# whatever its user asks Hermes to run (the image even ships nmap/tcpdump), so it must not see the media host, the GPU
# box, the router, aibridge/open-webui or the other guests.
set -e
EARLY=0; [ "${1:-}" != --early ] || EARLY=1
GUEST_NET=172.28.0.0/16
GUEST_PINHOLES=()
HOST_PINHOLES=()
HOST_IP=""
GUEST_DNS=()
CREDPROXY_SUBNET=192.0.2.0/28   # the network of the main stack's credential proxy (stacks/credproxy.user50.override.yml)
CONF=/etc/default/aibridge-fw
CONF=${AIBRIDGE_FW_CONF:-$CONF}                                                          # the override is for the selftest
RESOLV_FILES=${AIBRIDGE_FW_RESOLV:-"/etc/resolv.conf /run/systemd/resolve/resolv.conf"}   # the second: behind systemd-resolved
[ -f "$CONF" ] || { echo "missing $CONF (LAN_CIDR, EDGE_IP, GUEST_PINHOLES): refusing to rewrite the firewall" >&2; exit 1; }
# shellcheck source=/dev/null
. "$CONF"
: "${LAN_CIDR:?LAN_CIDR missing in $CONF}" "${EDGE_IP:?EDGE_IP missing in $CONF}"

# --- validate every pinhole BEFORE touching iptables: a typo must not leave DOCKER-USER half built (open) ---
is_ip() {  # a.b.c.d or a.b.c.d/len
  local ip="${1%%/*}" len="" o
  [[ "$1" == */* ]] && len="${1#*/}"
  [[ "$ip" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || return 1
  for o in ${ip//./ }; do [ "$((10#$o))" -le 255 ] || return 1; done
  [ -z "$len" ] || { [[ "$len" =~ ^[0-9]{1,2}$ ]] && [ "$((10#$len))" -le 32 ]; }
}
if ! is_ip "$CREDPROXY_SUBNET" || [[ "$CREDPROXY_SUBNET" != */* ]]; then
  echo "invalid CREDPROXY_SUBNET in $CONF (want a subnet a.b.c.d/len): '$CREDPROXY_SUBNET'; firewall left untouched" >&2; exit 1
fi
PINHOLE_RULES=()
for h in "${GUEST_PINHOLES[@]}"; do
  h="${h%%#*}"
  read -r PH_SRC PH_DST PH_PORT PH_EXTRA <<< "$h"
  [ -n "$PH_SRC$PH_DST$PH_PORT" ] || continue   # empty or comment-only entry
  if [ -n "$PH_EXTRA" ] || ! is_ip "$PH_SRC" || ! is_ip "$PH_DST" || ! [[ "$PH_PORT" =~ ^[0-9]{1,5}$ ]] \
     || [ "$((10#$PH_PORT))" -lt 1 ] || [ "$((10#$PH_PORT))" -gt 65535 ]; then
    echo "invalid GUEST_PINHOLES entry in $CONF (want '<subnet> <ip> <port>'): '$h'; firewall left untouched" >&2; exit 1
  fi
  PINHOLE_RULES+=("-A DOCKER-USER -s $PH_SRC -d $PH_DST -p tcp --dport $((10#$PH_PORT)) -j RETURN")
done
HOST_PIN=()   # "<subnet> <port>" pairs, validated
for h in "${HOST_PINHOLES[@]}"; do
  h="${h%%#*}"
  read -r HP_SRC HP_PORT HP_EXTRA <<< "$h"
  [ -n "$HP_SRC$HP_PORT" ] || continue
  if [ -n "$HP_EXTRA" ] || ! is_ip "$HP_SRC" || ! [[ "$HP_PORT" =~ ^[0-9]{1,5}$ ]] || [ "$((10#$HP_PORT))" -lt 1 ] \
     || [ "$((10#$HP_PORT))" -gt 65535 ] || ! is_ip "$HOST_IP" || [[ "$HOST_IP" == */* ]]; then
    echo "invalid HOST_PINHOLES entry in $CONF (want '<subnet> <port>', and HOST_IP set): '$h'; firewall left untouched" >&2; exit 1
  fi
  HOST_PIN+=("$HP_SRC $((10#$HP_PORT))")
  # a container published on HOST_IP:port is DNATed before FORWARD: match the ORIGINAL destination (the container's address can change)
  PINHOLE_RULES+=("-A DOCKER-USER -s $HP_SRC -p tcp -m conntrack --ctorigdst $HOST_IP --ctorigdstport $((10#$HP_PORT)) -j RETURN")
done

DNS_IPS=()
for d in "${GUEST_DNS[@]}"; do
  d="${d%%#*}"; d="${d//[[:space:]]/}"
  [ -n "$d" ] || continue
  if [ "$d" = host ]; then
    for f in $RESOLV_FILES; do
      [ -r "$f" ] || continue
      for ns in $(awk '$1 == "nameserver" {print $2}' "$f"); do
        # IPv6 and loopback servers are left out: a stack has no IPv6, and Docker asks a loopback one from the host itself
        if [[ "$ns" != *:* && "$ns" != 127.* ]] && is_ip "$ns" && [[ "$ns" != */* ]]; then DNS_IPS+=("$ns"); fi
      done
    done
  elif is_ip "$d" && [[ "$d" != */* ]]; then DNS_IPS+=("$d")
  else echo "invalid GUEST_DNS entry in $CONF (want 'host' or an IP address): '$d'; firewall left untouched" >&2; exit 1
  fi
done
mapfile -t DNS_IPS < <(printf '%s\n' "${DNS_IPS[@]}" | sed '/^$/d' | sort -u)
for ns in "${DNS_IPS[@]}"; do
  for proto in udp tcp; do PINHOLE_RULES+=("-A DOCKER-USER -s $GUEST_NET -d $ns -p $proto --dport 53 -j RETURN"); done
done

# --- build the whole DOCKER-USER chain, then load it in ONE atomic iptables-restore ---
# `:DOCKER-USER - [0:0]` under --noflush empties only that chain, and the new rules replace the old ones in a single
# commit, so there is no moment with an empty (= wide open) chain and a failure leaves the previous rules in place.
RULES=(
  "*filter"
  ":DOCKER-USER - [0:0]"
  "-A DOCKER-USER -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN"
  "-A DOCKER-USER -i lo -j RETURN"
)

# --- guests: explicit pinholes (ONE person's stack -> ONE host:port on the LAN) ---
# GUEST_PINHOLES (from $CONF), format "<guest subnet> <destination ip> <tcp port>". Keep it short and each line commented:
# every entry is an exception to "guests do not see the LAN". Must come BEFORE the guest DROP rules below (first match
# wins). Example: one stack -> its Claude Code machine on port 22 with a restricted key (ops/install_claude_gate.sh).
RULES+=("${PINHOLE_RULES[@]}")

# --- guests: inside their OWN bridge only (a stack's brain -> its own Telegram Bot API, its web -> its brain) ---
# When br_netfilter is loaded (Docker loads it as soon as any network is created with enable_icc=false, e.g. a desktop place's or the
# LAN game server's), frames between two containers of the same bridge also go through FORWARD -> DOCKER-USER, and the guest DROP below
# would cut every stack off from its own containers (the brain loses its Telegram Bot API and keeps restarting).
# --physdev-is-bridged matches only traffic that stays on one bridge: one stack to ANOTHER stack is routed between bridges and is still
# dropped below; Docker's own icc=false rules still apply after this RETURN.
RULES+=("-A DOCKER-USER -s $GUEST_NET -d $GUEST_NET -m physdev --physdev-is-bridged -j RETURN")

# --- guests: internet only ---
for dst in 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 169.254.0.0/16; do
  RULES+=("-A DOCKER-USER -s $GUEST_NET -d $dst -j DROP")
done
RULES+=("-A DOCKER-USER -s $GUEST_NET -j RETURN")

# --- LAN, edge VM, and the operator's own docker networks ---
RULES+=("-A DOCKER-USER -s $LAN_CIDR -j RETURN")
RULES+=("-A DOCKER-USER -s $EDGE_IP -j RETURN")
for n in 17 18 19 20 21; do RULES+=("-A DOCKER-USER -s 172.$n.0.0/16 -j RETURN"); done
# the main stack's credential proxy: its own network (only the agent is on it with it), outside the ranges above. Both ways need this:
# the proxy going out to the services, and the agent's frames to it, which cross DOCKER-USER too when br_netfilter is loaded.
RULES+=("-A DOCKER-USER -s $CREDPROXY_SUBNET -j RETURN")
RULES+=("-A DOCKER-USER -j DROP" "COMMIT")
printf '%s\n' "${RULES[@]}" | iptables-restore --noflush

# Guests must not reach services on the host itself either (ssh, etc.): that path is INPUT, not FORWARD.
# BUT replies to connections the HOST starts toward a guest's published port (health checks, ops scripts run on the Docker host)
# also arrive through INPUT with a guest source address, so ESTABLISHED/RELATED must be accepted first, otherwise the
# host can't talk to its own guests' ports (a stack's web port would answer from the LAN but time out from the Docker
# host). Idempotent: remove then re-add in the right order.
# (--early run again on a machine that already has the DROP must not move it above the wakers' openings)
if [ "$EARLY" = 0 ] || ! iptables -C INPUT -s "$GUEST_NET" -j DROP 2>/dev/null; then
  while iptables -D INPUT -s "$GUEST_NET" -j DROP 2>/dev/null; do :; done
  while iptables -D INPUT -s "$GUEST_NET" -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT 2>/dev/null; do :; done
  iptables -I INPUT 1 -s "$GUEST_NET" -j DROP
  iptables -I INPUT 1 -s "$GUEST_NET" -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
fi
# The wakers listen on the stacks' gateways with no authentication: only the stacks' range (and the host, whose source there is
# a gateway address) may reach them, not a neighbour that routes to 172.28.x.
while iptables -D INPUT ! -s "$GUEST_NET" -d "$GUEST_NET" -p tcp --dport 3099 -j DROP 2>/dev/null; do :; done
iptables -I INPUT 1 ! -s "$GUEST_NET" -d "$GUEST_NET" -p tcp --dport 3099 -j DROP

# Wake-on-demand: each guest's nginx must reach ITS OWN waker, nothing else on the host. The waker binds to
# that stack's network gateway (ops/wake/waker.py, port 3099), so the pinhole is: that stack's subnet -> that gateway:3099.
# Inserted last at position 1 so it sits ABOVE the DROP (a ufw rule never gets a say: INPUT 1 is evaluated before ufw).
# HOST_PINHOLES toward a process of this host (the GPU gate): INPUT, above the guest DROP. Tagged, so a re-run first removes the old ones
# (an entry taken out of $CONF disappears too).
iptables -S INPUT | grep -- '--comment aibridge-hostpin' | sed 's/^-A /-D /' | while read -r rule; do eval "iptables $rule"; done
for ns in "${DNS_IPS[@]}"; do   # a name server that runs on this host itself is an INPUT packet
  for proto in udp tcp; do
    iptables -I INPUT 1 -s "$GUEST_NET" -d "$ns" -p "$proto" --dport 53 -m comment --comment aibridge-hostpin -j ACCEPT
  done
done
for e in "${HOST_PIN[@]}"; do
  read -r HP_SRC HP_PORT <<< "$e"
  iptables -I INPUT 1 -s "$HP_SRC" -d "$HOST_IP" -p tcp --dport "$HP_PORT" -m comment --comment aibridge-hostpin -j ACCEPT
done

[ "$EARLY" = 0 ] || exit 0     # the wakers' openings need the Docker networks: docker-user-fw.service adds them
for net in $(docker network ls --format '{{.Name}}' | grep -E '^stack-.*_default$'); do
  read -r subnet gw < <(docker network inspect -f '{{range .IPAM.Config}}{{.Subnet}} {{.Gateway}}{{end}}' "$net")
  [ -n "$subnet" ] && [ -n "$gw" ] || continue
  while iptables -D INPUT -s "$subnet" -d "$gw" -p tcp --dport 3099 -j ACCEPT 2>/dev/null; do :; done
  iptables -I INPUT 1 -s "$subnet" -d "$gw" -p tcp --dport 3099 -j ACCEPT
done
