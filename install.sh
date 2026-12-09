#!/bin/bash
# Installer for the private container package (docs/private-install.md). It needs an account with read access to a private
# package offer that is not public yet; package_url below does not point to a public download. Everyone else builds from
# this repository: ./lumen install --build (see README.md).
set +x
set +v
set -euo pipefail
umask 077

fail() { printf 'Lumen: %s\n' "$*" >&2; exit 1; }
source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
if [[ ${1:-} == --from-source ]]; then
    shift
    exec "$source_dir/install-source.sh" "$@"
fi
revision=cf2ee4f56ecb2c14d7313654047dd0eb30e850df
package_sha=75601ecc51d3e8562288a937127e9cf732442dc56e99c55858f08267d6074826
package_url=https://git.example.com/ativaro/lumen-server/releases/download/private-installer-20261024/lumen-server-cf2ee4f56ecb.tar.gz
base=${XDG_DATA_HOME:-$HOME/.local/share}/lumen-server
directory=$base/instance
auth_file=
origin=
email=
options=()
while (( $# )); do
    case $1 in
        --auth-file|--directory|--origin|--email|--bind|--name)
            (( $# >= 2 )) && [[ -n $2 ]] || fail "Wert für $1 fehlt."
            case $1 in
                --auth-file) auth_file=$2;;
                --directory) directory=$2;;
                --origin) origin=$2;;
                --email) email=$2;;
                *) options+=("$1" "$2");;
            esac
            shift 2;;
        --help|-h)
            printf '%s\n' 'Lumen Server · private Containerinstallation' \
                './install.sh [--origin https://…] [--directory /pfad] [--bind adresse] [--name name] [--email adresse]' \
                'Privater Download: eigener Forgejo-Benutzer und Lesetoken; Docker/Compose müssen bereits laufen.' \
                'Entwickler: ./install-source.sh oder ./install.sh --from-source'
            exit 0;;
        *) fail "Unbekannte Option: $1";;
    esac
done
[[ $(uname -s) == Linux && $base == /* ]] || fail 'Linux und ein absoluter Datenpfad werden benötigt.'
for tool in curl sha256sum tar docker stat cmp find base64; do
    command -v "$tool" >/dev/null || fail "$tool fehlt. Docker Engine und Compose zuerst installieren."
done
[[ $directory == /* ]] || directory=$PWD/$directory
account=
token=
export -n account token
if [[ -n $auth_file ]]; then
    [[ -f $auth_file && ! -L $auth_file && -O $auth_file ]] || fail 'Ungültige private Anmeldedatei.'
    case $(stat -c %a -- "$auth_file") in 400|600) ;; *) fail 'Anmeldedatei benötigt Modus 600 oder 400.';; esac
    mapfile -t credentials < "$auth_file"
    [[ ${#credentials[@]} == 2 ]] || fail 'Anmeldedatei muss Benutzer und Lesetoken enthalten.'
    account=${credentials[0]}
    token=${credentials[1]}
    unset credentials
else
    { exec 3<> /dev/tty; } 2>/dev/null || fail 'Terminal fehlt. Eine private Anmeldedatei mit --auth-file verwenden.'
    printf 'Forgejo-Benutzer: ' >&3
    IFS= read -r account <&3
    printf 'Forgejo-Lesetoken (unsichtbar): ' >&3
    IFS= read -rs token <&3
    printf '\n' >&3
    exec 3>&-
fi
[[ $account =~ ^[[:alnum:]_.-]+$ && $token =~ ^[[:alnum:]]{16,256}$ ]] || fail 'Benutzer oder Lesetoken hat ein ungültiges Format.'
if [[ -z $origin && -t 0 ]]; then
    read -rp 'Webadresse [https://localhost:18443]: ' origin
    read -rp "Datenordner [$directory]: " answer
    directory=${answer:-$directory}
    [[ $directory == /* ]] || directory=$PWD/$directory
    if [[ -z $email ]]; then read -rp 'E-Mail für öffentliches HTTPS [leer: lokales Zertifikat]: ' email; fi
fi
origin=${origin:-https://localhost:18443}
temporary=$(mktemp -d "${TMPDIR:-/tmp}/lumen-install.XXXXXXXX")
trap 'rm -rf -- "$temporary"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
printf 'user = "%s:%s"\n' "$account" "$token" > "$temporary/curl.conf"
printf '%s\n' 'Lumen: Geprüftes privates Containerpaket wird geladen …'
curl --disable --config "$temporary/curl.conf" --fail --silent --show-error \
    --proto '=https' --connect-timeout 15 --max-time 120 --max-filesize 1048576 \
    --output "$temporary/package.tar.gz" "$package_url"
printf '%s  %s\n' "$package_sha" "$temporary/package.tar.gz" | sha256sum --check --status || fail 'Prüfsumme stimmt nicht. Installation abgebrochen.'
tar -xzf "$temporary/package.tar.gz" -C "$temporary" --no-same-owner
for parent in "$base" "$base/releases"; do
    [[ ! -L $parent ]] || fail 'Die Paketablage darf keine symbolische Verknüpfung sein.'
    mkdir -p -- "$parent"
    [[ -O $parent ]] || fail 'Die Paketablage gehört einem anderen Benutzer.'
done
release=$base/releases/$revision
if [[ -e $release || -L $release ]]; then
    [[ -d $release && ! -L $release && -O $release ]] || fail 'Ungültige vorhandene Paketablage.'
    diff -qr --no-dereference -- "$temporary/lumen-server" "$release" >/dev/null || fail 'Vorhandenes Paket wurde geändert; es wird nicht überschrieben.'
else
    # Copy on the destination filesystem before the atomic directory rename.
    staging=$(mktemp -d "$base/releases/.incoming.XXXXXXXX")
    trap 'rm -rf -- "$temporary" "${staging:-}"' EXIT
    cp -a -- "$temporary/lumen-server/." "$staging/"
    mv -T -- "$staging" "$release"
    staging=
fi
mkdir "$temporary/docker"
export DOCKER_CONFIG=$temporary/docker
# Avoid Docker's implicit host keyring helper; the credentials must stay temporary.
printf '{"auths":{"git.example.com":{"auth":"%s"}}}\n' "$(printf '%s:%s' "$account" "$token" | base64 -w0)" > "$DOCKER_CONFIG/config.json"
unset token account
printf '#!/bin/bash\nif [[ ${1:-} == updates ]]; then\n shift\n exec %q updates "${1:-status}" --directory %q "${@:2}"\nfi\nexec %q "${1:-status}" --directory %q "${@:2}"\n' "$release/lumen" "$directory" "$release/lumen" "$directory" > "$temporary/lumen"
chmod 700 "$temporary/lumen"
if [[ -e $base/lumen || -L $base/lumen ]]; then
    [[ -f $base/lumen && ! -L $base/lumen ]] && cmp -s -- "$temporary/lumen" "$base/lumen" || fail 'Vorhandener Starter verweist auf eine andere Installation; er wird nicht überschrieben.'
fi
"$release/lumen" install --directory "$directory" --origin "$origin" --email "$email" "${options[@]}"
cp -- "$temporary/lumen" "$base/lumen"
printf 'Lumen: Verwaltung über %s (status, start, stop, logs, link, certificate).\n' "$base/lumen"
