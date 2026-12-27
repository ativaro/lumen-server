#!/bin/sh
set -eu
# The packaged Caddyfile reads its address and TLS mode from these variables. A mounted gateway
# configuration (Kubernetes) carries its own address and needs none of them.
address="${LUMEN_WEB_ADDRESS:-${LUMEN_ORIGIN:-}}"
own_address="${LUMEN_WEB_ADDRESS:-}"
if [ -z "$address" ]; then
    if grep -q 'LUMEN_WEB_ADDRESS' /etc/caddy/Caddyfile; then
        echo 'lumen-web: Set LUMEN_ORIGIN or LUMEN_WEB_ADDRESS.' >&2
        exit 1
    fi
    exec caddy "$@"
fi
export LUMEN_WEB_ADDRESS="$address"
case "${LUMEN_ORIGIN:-$LUMEN_WEB_ADDRESS}" in
    https://*) export LUMEN_PROXY_SCHEME=https ;;
    *) export LUMEN_PROXY_SCHEME=http ;;
esac
if [ -n "${LUMEN_CODE_PREVIEW_ORIGIN:-}" ]; then
    preview_host="${LUMEN_CODE_PREVIEW_ORIGIN#https://}"
    preview_host="${preview_host%/}"
    # Unless the gateway has an address of its own, it serves the random windows below the preview address as well.
    [ -n "$own_address" ] || export LUMEN_WEB_ADDRESS="$address, https://*.$preview_host"
    preview_host="${preview_host%%:*}"
    export LUMEN_PREVIEW_HOST="*.$preview_host"
fi
if [ "${LUMEN_WEB_TLS+x}" != x ]; then
    case "$LUMEN_PROXY_SCHEME" in
        http) export LUMEN_WEB_TLS= ;;
        *) export LUMEN_WEB_TLS="tls ${LUMEN_TLS:-internal}" ;;
    esac
fi
# Only Caddy's own authority has a root that devices need; the Caddyfile offers it for download.
if [ "$LUMEN_WEB_TLS" = 'tls internal' ]; then
    export LUMEN_CA_FOLDER=/data/caddy/pki/authorities/local
fi
exec caddy "$@"
