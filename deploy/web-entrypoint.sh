#!/bin/sh
set -eu
export LUMEN_WEB_ADDRESS="${LUMEN_WEB_ADDRESS:-${LUMEN_ORIGIN:?Set LUMEN_ORIGIN or LUMEN_WEB_ADDRESS}}"
case "${LUMEN_ORIGIN:-$LUMEN_WEB_ADDRESS}" in
    https://*) export LUMEN_PROXY_SCHEME=https ;;
    *) export LUMEN_PROXY_SCHEME=http ;;
esac
if [ -n "${LUMEN_CODE_PREVIEW_ORIGIN:-}" ]; then
    preview_host="${LUMEN_CODE_PREVIEW_ORIGIN#https://}"
    preview_host="${preview_host%%:*}"
    export LUMEN_PREVIEW_HOST="*.$preview_host"
fi
if [ "${LUMEN_WEB_TLS+x}" != x ]; then
    case "$LUMEN_PROXY_SCHEME" in
        http) export LUMEN_WEB_TLS= ;;
        *) export LUMEN_WEB_TLS="tls ${LUMEN_TLS:-internal}" ;;
    esac
fi
exec caddy "$@"
