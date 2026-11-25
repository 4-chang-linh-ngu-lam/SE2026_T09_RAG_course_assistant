#!/bin/sh
set -eu

: "${OCR_SSH_HOST:?set OCR_SSH_HOST to GPU server hostname or IP}"
: "${OCR_SSH_USER:?set OCR_SSH_USER to SSH user on GPU server}"

SSH_PORT="${OCR_SSH_PORT:-22}"
REMOTE_VL_PORT="${OCR_REMOTE_VL_PORT:-8111}"
REMOTE_LAYOUT_PORT="${OCR_REMOTE_LAYOUT_PORT:-8112}"
FORWARD_LAYOUT="${OCR_TUNNEL_FORWARD_LAYOUT:-1}"
KEY_SRC="${OCR_SSH_KEY_FILE:-/etc/ocr-tunnel/id_key}"
KNOWN_HOSTS_SRC="${OCR_SSH_KNOWN_HOSTS_FILE:-/etc/ocr-tunnel/known_hosts}"

if [ ! -f "$KEY_SRC" ]; then
  echo "[ocr-tunnel] Missing SSH private key at $KEY_SRC" >&2
  exit 1
fi
if [ ! -f "$KNOWN_HOSTS_SRC" ] || [ ! -s "$KNOWN_HOSTS_SRC" ]; then
  echo "[ocr-tunnel] Missing or empty verified known_hosts at $KNOWN_HOSTS_SRC" >&2
  exit 1
fi

umask 077
mkdir -p /tmp/ssh
cp "$KEY_SRC" /tmp/ssh/id_key
cp "$KNOWN_HOSTS_SRC" /tmp/ssh/known_hosts
chmod 600 /tmp/ssh/id_key /tmp/ssh/known_hosts

set -- ssh -NT -F /dev/null \
  -p "$SSH_PORT" \
  -i /tmp/ssh/id_key \
  -o BatchMode=yes \
  -o IdentitiesOnly=yes \
  -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile=/tmp/ssh/known_hosts \
  -o ExitOnForwardFailure=yes \
  -o ServerAliveInterval=15 \
  -o ServerAliveCountMax=3 \
  -o ConnectTimeout=15 \
  -L "127.0.0.1:8111:127.0.0.1:${REMOTE_VL_PORT}"

if [ "$FORWARD_LAYOUT" = "1" ]; then
  set -- "$@" -L "127.0.0.1:8112:127.0.0.1:${REMOTE_LAYOUT_PORT}"
fi

if [ -n "${OCR_SSH_PROXY_COMMAND:-}" ]; then
  set -- "$@" -o "ProxyCommand=${OCR_SSH_PROXY_COMMAND}"
fi

exec "$@" "${OCR_SSH_USER}@${OCR_SSH_HOST}"
