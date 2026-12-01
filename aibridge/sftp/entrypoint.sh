#!/bin/sh
# Starts sshd for one SFTP account. Inputs, all from files so nothing secret sits in the container's environment:
#   /config/username     the account's name, random, written by ops/stack_sftp.py
#   /config/passhash     the account's crypt(3) hash (same tool; mounted read-only)
#   /config/hostkeys/    the host key, created on first start and kept in the person's stack folder (the fingerprint does not change)
set -eu
[ -s /config/passhash ] && [ -s /config/username ] || { echo "no /config/username or /config/passhash: run ops/stack_sftp.py passwd" >&2; exit 1; }
user="$(cat /config/username)"
printf '%s' "$user" | grep -qE '^[a-z][a-z0-9]{3,15}$' || { echo "bad username" >&2; exit 1; }
# Who the account is (S7, from the compose file ops/stack_sftp.py writes; not secret):
#   SFTP_UID / SFTP_GID   default 0:0. A stack whose bot is root keeps uid 0 (the bot made the files as root, and a backup needs to read and
#                         replace them). A stack whose agent runs unprivileged (ops/stack_nonroot.sh) gets the agent's uid and the stack's
#                         shared group: what the person uploads is then the agent's to edit and the group's to share, never root's.
#   SFTP_UMASK            default 022; 007 with the agent's uid (as the agent's own AGENT_UMASK: never others).
# What it can reach is only what the compose file mounts under /srv/view (the chroot), and what it can do is only SFTP.
uid="${SFTP_UID:-0}"; gid="${SFTP_GID:-0}"; um="${SFTP_UMASK:-022}"
printf '%s' "$uid" | grep -qE '^(0|[1-9][0-9]{0,9})$' && printf '%s' "$gid" | grep -qE '^(0|[1-9][0-9]{0,9})$' || { echo "bad SFTP_UID/SFTP_GID" >&2; exit 1; }
case "$um" in 002|007|022|027|077) ;; *) echo "bad SFTP_UMASK (002, 007, 022, 027 or 077)" >&2; exit 1 ;; esac
{ cat /etc/passwd.template; printf '%s:x:%s:%s::/:/usr/sbin/nologin\n' "$user" "$uid" "$gid"; } > /run/passwd
{ cat /etc/shadow.template; printf '%s:%s:19000:0:99999:7:::\n' "$user" "$(cat /config/passhash)"; } > /run/shadow
chown root:shadow /run/shadow && chmod 640 /run/shadow && chmod 644 /run/passwd
mkdir -p /config/hostkeys /run/sshd && chmod 755 /run/sshd
[ -f /config/hostkeys/ssh_host_ed25519_key ] || ssh-keygen -q -t ed25519 -N "" -f /config/hostkeys/ssh_host_ed25519_key
chmod 600 /config/hostkeys/ssh_host_ed25519_key
sed -e "s/__USER__/$user/g" -e "s/__UMASK__/$um/g" /etc/ssh/sshd_config.template > /run/sshd_config
exec /usr/sbin/sshd -D -e -f /run/sshd_config
