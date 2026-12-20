#!/bin/sh
# Starts sshd for one SFTP account. Inputs, all from files so nothing secret sits in the container's environment:
#   /config/username     the account's name, random, written by ops/stack_sftp.py
#   /config/passhash     the account's crypt(3) hash (same tool; mounted read-only)
#   /config/hostkeys/    the host key, created on first start and kept in the person's stack folder (the fingerprint does not change)
set -eu
[ -s /config/passhash ] && [ -s /config/username ] || { echo "no /config/username or /config/passhash: run ops/stack_sftp.py passwd" >&2; exit 1; }
user="$(cat /config/username)"
printf '%s' "$user" | grep -qE '^[a-z][a-z0-9]{3,15}$' || { echo "bad username" >&2; exit 1; }
# Who the account is (from the compose file ops/stack_sftp.py writes; not secret):
#   SFTP_UID / SFTP_GID   default 0:0. A stack whose bot is root keeps uid 0 (the bot made the files as root, and a backup needs to read and
#                         replace them). A stack whose agent runs unprivileged (ops/stack_nonroot.sh) gets the agent's uid and the stack's
#                         shared group: what the person uploads is then the agent's to edit and the group's to share, never root's.
#   SFTP_UMASK            default 022; 007 with the agent's uid (as the agent's own AGENT_UMASK: never others).
# What it can reach is only what the compose file mounts under /srv/view (the chroot), and what it can do is only SFTP.
# /srv/workdir (the whole workdir, read-only, outside the chroot) is only for the check below.
uid="${SFTP_UID:-0}"; gid="${SFTP_GID:-0}"; um="${SFTP_UMASK:-022}"
printf '%s' "$uid" | grep -qE '^(0|[1-9][0-9]{0,9})$' && printf '%s' "$gid" | grep -qE '^(0|[1-9][0-9]{0,9})$' || { echo "bad SFTP_UID/SFTP_GID" >&2; exit 1; }
case "$um" in 002|007|022|027|077) ;; *) echo "bad SFTP_UMASK (002, 007, 022, 027 or 077)" >&2; exit 1 ;; esac
# The folders under /srv/view are mounted by name from the person's workdir, their agent can put a link to any host folder under such a name, and
# docker follows it. So before sshd starts (at every start, docker's own restarts too) each one must be the very folder of that name in the
# workdir, which is mounted whole at /srv/workdir, outside the chroot (only the operator can rename the workdir itself). `stat` without -L
# looks at the name in the workdir and follows no link there; one look gives the kind and the inode. Anything else: nothing is served.
[ -d /srv/workdir ] || { echo "no /srv/workdir: this compose file is older than the image: run ops/stack_sftp.py follow" >&2; exit 1; }
for v in /srv/view/* /srv/view/.[!.]* /srv/view/..?*; do
  [ -e "$v" ] || [ -L "$v" ] || continue
  n="${v##*/}"
  [ "$n" = README.txt ] && [ -f "$v" ] && continue      # the note: the operator's file, ops/stack_sftp.py shows no folder of that name
  [ "$(LC_ALL=C stat -c '%F %d:%i' "/srv/workdir/$n")" = "directory $(stat -L -c '%d:%i' "$v")" ] \
    || { echo "'$n' is not the folder of that name in the workdir (a link, moved or replaced): nothing is served: put the folder back, or run ops/stack_sftp.py up (with the same --deny as before)" >&2; exit 1; }
done
{ cat /etc/passwd.template; printf '%s:x:%s:%s::/:/usr/sbin/nologin\n' "$user" "$uid" "$gid"; } > /run/passwd
{ cat /etc/shadow.template; printf '%s:%s:19000:0:99999:7:::\n' "$user" "$(cat /config/passhash)"; } > /run/shadow
chown root:shadow /run/shadow && chmod 640 /run/shadow && chmod 644 /run/passwd
mkdir -p /config/hostkeys /run/sshd && chmod 755 /run/sshd
[ -f /config/hostkeys/ssh_host_ed25519_key ] || ssh-keygen -q -t ed25519 -N "" -f /config/hostkeys/ssh_host_ed25519_key
chmod 600 /config/hostkeys/ssh_host_ed25519_key
sed -e "s/__USER__/$user/g" -e "s/__UMASK__/$um/g" /etc/ssh/sshd_config.template > /run/sshd_config
exec /usr/sbin/sshd -D -e -f /run/sshd_config
