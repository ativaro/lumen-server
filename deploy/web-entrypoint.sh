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
# A gateway with its own listener manages certificates itself. On the packaged HTTPS
# listener the primary site starts independently, even if the API cannot answer yet.
if [ -z "$own_address" ] && [ "$LUMEN_PROXY_SCHEME" = https ]; then
    authority=${address#https://}
    authority=${authority%/}
    case "$authority" in
        *']') ;;
        *:*) export LUMEN_EXTRA_PORT="${authority##*:}" ;;
    esac
    export LUMEN_EXTRA_SITE="import additional"
    export LUMEN_CA_FOLDER=/data/caddy/pki/authorities/local
    # IP clients omit SNI. Only one default is possible behind a forwarded port.
    extra_ip() {
        timeout 2 wget -qO- "http://${LUMEN_API_UPSTREAM:-lumen-proxy-api:8090}/api/internal/server-addresses/ip" 2>/dev/null
    }
    if ip=$(extra_ip); then
        case "$ip" in
            ''|*[!0-9a-fA-F.:]*) ;;
            *) export LUMEN_SNI="default_sni $ip" ;;
        esac
    else
        # After a reboot everything starts at once and the API answers last. The
        # installation's own address does not wait for it; what is missing then
        # comes with one more start of this container (Caddy's admin API is off).
        missing=
        if [ -s /config/lumen-global.caddy ]; then
            # Caddy asks even for the default IP when the client has no SNI. Keep
            # the installer's original IP site alone until the API can answer.
            unset LUMEN_EXTRA_SITE
            missing=names
        fi
        # QUIT, not TERM: Caddy would wait for the open event streams without end.
        (while sleep 3 && kill -0 $$; do
            ip=$(extra_ip) || continue
            [ -z "$missing$ip" ] || kill -QUIT $$
            exit
        done) >/dev/null 2>&1 &
    fi
fi
if [ "$LUMEN_WEB_TLS" = 'tls internal' ]; then
    export LUMEN_CA_FOLDER=/data/caddy/pki/authorities/local
    export LUMEN_INSTALLATION_CA="$LUMEN_CA_FOLDER"
fi
exec caddy "$@"
