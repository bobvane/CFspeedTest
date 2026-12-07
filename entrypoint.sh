#!/bin/sh
set -eu

DATA_DIR="${CFIP_DATA_DIR:-/data}"
mkdir -p "$DATA_DIR"

# 可选：通过 PUID/PGID 以宿主机用户身份运行，方便群晖等 NAS 管理数据目录权限。
if [ "$(id -u)" = "0" ] && { [ -n "${PUID:-}" ] || [ -n "${PGID:-}" ]; }; then
  PUID="${PUID:-1000}"
  PGID="${PGID:-1000}"

  group_name=$(awk -F: -v gid="$PGID" '$3 == gid { print $1; exit }' /etc/group || true)
  if [ -z "${group_name:-}" ]; then
    addgroup -g "$PGID" cfip
    group_name="cfip"
  fi

  user_name=$(awk -F: -v uid="$PUID" '$3 == uid { print $1; exit }' /etc/passwd || true)
  if [ -z "${user_name:-}" ]; then
    adduser -D -H -u "$PUID" -G "$group_name" cfipuser
    user_name="cfipuser"
  fi

  chown -R "$PUID:$PGID" "$DATA_DIR"
  exec su-exec "$user_name:$group_name" python -m app.main
fi

exec python -m app.main
