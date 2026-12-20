# ssh_mux_start HOST / ssh_mux_stop: one ssh connection to the Docker host, shared by every later ssh and scp of this script and of what
# it runs (deploy_ops.sh, redeploy_router.sh, deploy_sched.py's host reads). A deploy opened ~120 separate connections (each with its own
# key exchange); now they ride on one master. Sourced by ops/pipeline.sh.
#
# How: a private folder (mode 700) under XDG_RUNTIME_DIR holds the master's socket and two wrappers, bin/ssh and bin/scp, put first on PATH.
# The wrappers add -o ControlPath=<folder>/%C -o ControlMaster=no, so a session never becomes a master itself: with the master gone (the
# host slept, it was killed) ssh connects on its own as before. %C (ssh's hash of local host, destination host, port and user) names the
# socket: only an ssh to the Docker host finds it. A fixed name sent every ssh through the wrappers to the Docker host whatever its
# destination (a mux client hands its command to the host the master is connected to): `git fetch origin` over ssh, another machine. A caller that names its own ControlPath (or -S) is passed through as is:
# deploy_sched.py gives each long recreate session its own connection (ControlPath=none), so the master never carries more than a few
# sessions at once (sshd's MaxSessions, 10 by default). No XDG_RUNTIME_DIR (never /tmp: the socket is a login to the host) or SSH_MUX=0:
# nothing changes. The master is started with the lane lock's descriptor closed (it outlives nothing it should not hold), exits after
# 2 idle minutes by itself (ControlPersist: a login left behind would keep the host from sleeping), and ssh_mux_stop (the caller's EXIT trap) ends it and removes the folder.
# A master whose host stops answering (a link cut, the host suspended under it) ends itself after ~60 s (ServerAliveInterval 15 x 4): the
# sessions riding on it then fail and the next ssh connects on its own, instead of every later ssh waiting forever on a dead master.
ssh_mux_start() {
  [ "${SSH_MUX:-1}" = 0 ] && return 0
  [ -n "${SSH_MUX_DIR:-}" ] && [ -d "$SSH_MUX_DIR" ] && return 0     # a parent started it: its wrappers are already on PATH
  local host=$1 base="${XDG_RUNTIME_DIR:-}" real_ssh real_scp dir
  [ -n "$host" ] && [ -n "$base" ] && [ -d "$base" ] && [ -w "$base" ] || return 0
  real_ssh=$(command -v ssh) && real_scp=$(command -v scp) || return 0
  dir=$(mktemp -d "$base/bridgeai-ssh.XXXXXX") || return 0
  chmod 700 "$dir" && mkdir "$dir/bin" || { rm -rf "$dir"; return 0; }
  local w
  for w in ssh scp; do
    local real=$real_ssh; [ $w = scp ] && real=$real_scp
    cat > "$dir/bin/$w" <<EOF
#!/bin/sh
# ops/lib/ssh_mux.sh: through the shared connection unless the caller names its own ControlPath
for a in "\$@"; do case "\$a" in -S|-S*|ControlPath=*|-oControlPath=*) exec '$real' "\$@" ;; esac; done
exec '$real' -o 'ControlPath=$dir/%C' -o ControlMaster=no "\$@"
EOF
    chmod 700 "$dir/bin/$w"
  done
  if ! "$real_ssh" -o ControlMaster=yes -o "ControlPath=$dir/%C" -o ControlPersist=120 -o BatchMode=yes -o ConnectTimeout=10 \
       -o ServerAliveInterval=15 -o ServerAliveCountMax=4 \
       -fN "$host" </dev/null >/dev/null 2>&1 197>&-; then
    rm -rf "$dir"; return 0          # no master: every ssh connects on its own, as before
  fi
  SSH_MUX_DIR=$dir; SSH_MUX_HOST=$host; SSH_MUX_REAL=$real_ssh
  export SSH_MUX_DIR PATH="$dir/bin:$PATH"
}
ssh_mux_stop() {
  [ -n "${SSH_MUX_DIR:-}" ] && [ -n "${SSH_MUX_REAL:-}" ] || return 0
  "$SSH_MUX_REAL" -o "ControlPath=$SSH_MUX_DIR/%C" -O exit "$SSH_MUX_HOST" >/dev/null 2>&1
  rm -rf "$SSH_MUX_DIR"; SSH_MUX_DIR=""
}
