#!/bin/bash
# Installs Lumen Server on a fresh Ubuntu 26.04 LTS (Server or Desktop) or Debian 13 with one command and no account:
#   wget -nv -O- https://raw.githubusercontent.com/ativaro/lumen-server/main/install.sh | bash
# With an own domain (open the HTTPS port, DNS pointing at this server):
#   wget -nv -O- https://raw.githubusercontent.com/ativaro/lumen-server/main/install.sh | bash -s -- --origin https://lumen.example.org --email me@example.org
# wget, because Ubuntu Desktop comes without curl. No sudo in the command, because Debian often comes without it: the
# script asks for the administrator rights itself.
# This script is only the glue: it fetches the checked package, installs curl and Docker from the system if they are
# missing, and runs ./lumen from the package. What it checks and sets up is done by deploy/container/lumen (install,
# check) and the update service.
#
# The whole script is one function that is called on the last line, so that bash has read all of it before anything
# runs. Nothing it starts may read what is left of a pipe: stdin of everything is /dev/null.
set -euo pipefail
umask 077

# The one place of the address: a folder holding SHA256SUMS and the package it names (assets of the latest release).
package_url=https://github.com/ativaro/lumen-server/releases/latest/download
directory=/srv/lumen
work= # the folder of the download, removed on exit (a trap outlives the function)
handover= # a folder of the person in which the administrator part leaves the link for her browser

# Language of every message: German if LC_ALL, LC_MESSAGES or LANG (the first of them that is not empty) begins with "de",
# otherwise English. The same rule is in deploy/container/lumen and deploy/container/updates.
lang=en
for locale in "${LC_ALL:-}" "${LC_MESSAGES:-}" "${LANG:-}"; do
    if [[ -n $locale ]]; then
        [[ $locale != de* ]] || lang=de
        break
    fi
done

# All messages of this script, each in both languages: key, then the text as a printf format (%s for a value, \n for a line
# break, no apostrophe). A test checks that every key exists in both languages and that no message mixes them.
text() { # key [value ...]
    local fmt="[$lang.$1]"
    case $lang.$1 in
        de.usage) fmt='Lumen Server installieren (Linux x86_64, zum Beispiel Ubuntu 26.04 LTS oder Debian 13):\n  wget -nv -O- <Adresse von install.sh> | bash\n  wget -nv -O- <Adresse von install.sh> | bash -s -- --origin https://lumen.example.org --email ich@example.org\nOptionen: --origin URL (Webadresse, Voreinstellung: https://<IP-Adresse dieses Servers>)\n          --email ADRESSE (nur mit eigener Domain, für das öffentliche Zertifikat)\n          --directory ORDNER (absolut; Paket und Daten, Voreinstellung: /srv/lumen)\n          --package-url ORDNER (https:// oder file://, mit SHA256SUMS und dem Paket darin; für Spiegel und Proben)' ;;
        en.usage) fmt='Install Lumen Server (Linux x86_64, for example Ubuntu 26.04 LTS or Debian 13):\n  wget -nv -O- <address of install.sh> | bash\n  wget -nv -O- <address of install.sh> | bash -s -- --origin https://lumen.example.org --email me@example.org\nOptions:  --origin URL (web address, default: https://<IP address of this server>)\n          --email ADDRESS (only with your own domain, for the public certificate)\n          --directory FOLDER (absolute; package and data, default: /srv/lumen)\n          --package-url FOLDER (https:// or file://, with SHA256SUMS and the package in it; for mirrors and tests)' ;;
        de.fetch_failed) fmt='%s ließ sich nicht laden. Internetverbindung prüfen und denselben Befehl noch einmal ausführen.' ;;
        en.fetch_failed) fmt='%s could not be downloaded. Check the internet connection and run the same command again.' ;;
        de.option_value) fmt='Wert für %s fehlt.' ;;
        en.option_value) fmt='The value for %s is missing.' ;;
        de.option_unknown) fmt='Unbekannte Option: %s (Hilfe: --help)' ;;
        en.option_unknown) fmt='Unknown option: %s (help: --help)' ;;
        de.directory_absolute) fmt='--directory braucht einen absoluten Pfad, der mit / beginnt.' ;;
        en.directory_absolute) fmt='--directory needs an absolute path that starts with /.' ;;
        de.url_scheme) fmt='--package-url braucht eine Adresse mit https:// oder file://.' ;;
        en.url_scheme) fmt='--package-url needs an address that starts with https:// or file://.' ;;
        de.linux_only) fmt='Lumen läuft nur auf Linux. Unter Windows und macOS geht es nicht. Den Befehl auf dem Linux-Server ausführen.' ;;
        en.linux_only) fmt='Lumen runs on Linux only. It does not run on Windows or macOS. Run the command on the Linux server.' ;;
        de.need_root) fmt='Dafür sind Administratorrechte nötig, und hier lässt sich nicht danach fragen. Als Administrator (root) anmelden und denselben Befehl noch einmal ausführen.' ;;
        en.need_root) fmt='Administrator rights are needed, and they cannot be asked for here. Sign in as administrator (root) and run the same command again.' ;;
        de.sudo_password) fmt='Lumen braucht Administratorrechte. Tippe dein Passwort ein und drücke die Eingabetaste.\nBeim Tippen erscheint nichts, das ist richtig so.' ;;
        en.sudo_password) fmt='Lumen needs administrator rights. Type your password and press Enter.\nNothing appears while you type; that is normal.' ;;
        de.root_password) fmt='Lumen braucht Administratorrechte. Tippe das Passwort für „root“ ein, das du beim Installieren von Linux festgelegt hast, und drücke die Eingabetaste.\nBeim Tippen erscheint nichts, das ist richtig so. Vertippt? Dann denselben Befehl noch einmal.' ;;
        en.root_password) fmt='Lumen needs administrator rights. Type the password for "root" that you chose when you installed Linux, and press Enter.\nNothing appears while you type; that is normal. Mistyped it? Run the same command again.' ;;
        de.curl_installing) fmt='Lumen: Das fehlende Programm curl wird installiert …' ;;
        en.curl_installing) fmt='Lumen: Installing the missing program curl …' ;;
        de.tool_missing) fmt='%s fehlt. Auf Ubuntu: sudo apt install %s' ;;
        en.tool_missing) fmt='%s is missing. On Ubuntu: sudo apt install %s' ;;
        de.folder_taken) fmt='Der Ordner %s ist belegt und enthält keine Lumen-Installation. Ihn leeren oder verschieben.' ;;
        en.folder_taken) fmt='The folder %s is in use and holds no Lumen installation. Empty it or move it away.' ;;
        de.downloading) fmt='Lumen: Das geprüfte Installationspaket wird geladen …' ;;
        en.downloading) fmt='Lumen: Downloading the checked installation package …' ;;
        de.sums_invalid) fmt='SHA256SUMS ist ungültig. Es wurde nichts installiert.' ;;
        en.sums_invalid) fmt='SHA256SUMS is invalid. Nothing was installed.' ;;
        de.sum_wrong) fmt='Die Prüfsumme des Pakets stimmt nicht. Es wurde nichts installiert; den Befehl später noch einmal ausführen.' ;;
        en.sum_wrong) fmt='The checksum of the package does not match. Nothing was installed; run the command again later.' ;;
        de.unpack_failed) fmt='Das Paket ließ sich nicht auspacken. Meist ist die Festplatte voll (df -h): mindestens 10 GB frei machen und denselben Befehl noch einmal ausführen.' ;;
        en.unpack_failed) fmt='The package could not be unpacked. Usually the disk is full (df -h): free at least 10 GB and run the same command again.' ;;
        de.no_apt) fmt='Docker und Docker Compose fehlen, und sie lassen sich hier nicht selbst installieren (kein apt-get).%s Beide installieren, dann denselben Befehl noch einmal.' ;;
        en.no_apt) fmt='Docker and Docker Compose are missing, and they cannot be installed here automatically (no apt-get).%s Install both, then run the same command again.' ;;
        de.arch_packages) fmt=' Die Pakete heißen docker und docker-compose.' ;;
        en.arch_packages) fmt=' The packages are docker and docker-compose.' ;;
        de.docker_installing) fmt='Lumen: Docker wird aus den Paketquellen dieses Systems installiert …' ;;
        en.docker_installing) fmt='Lumen: Installing Docker from the package sources of this system …' ;;
        de.docker_failed) fmt='Docker ließ sich nicht installieren (die Meldung steht darüber). Internetverbindung prüfen und denselben Befehl noch einmal ausführen.' ;;
        en.docker_failed) fmt='Docker could not be installed (the message is above). Check the internet connection and run the same command again.' ;;
        de.compose_required) fmt='Docker Compose fehlt. Das alte docker-compose reicht nicht. Lumen braucht docker compose. Auf Debian 12 das Paket docker-compose-plugin aus Dockers eigener Paketquelle für Debian installieren. Danach denselben Befehl noch einmal.' ;;
        en.compose_required) fmt='Docker Compose is missing. The old docker-compose is not enough. Lumen needs docker compose. On Debian 12 install docker-compose-plugin from the official Docker repository for Debian. Then run the same command again.' ;;
        de.origin_differs) fmt='Diese Installation hat schon eine andere Webadresse. Den Befehl ohne --origin ausführen. Eine weitere Adresse trägst du in Lumen ein: Einstellungen → Verwaltung → Serveradressen.' ;;
        en.origin_differs) fmt='This installation already has a different web address. Run the command without --origin. Add another address in Lumen: Settings → Administration → Server addresses.' ;;
        de.no_address) fmt='Die Netzwerkadresse dieses Servers ließ sich nicht erkennen. Sie mit --origin angeben, zum Beispiel --origin https://192.168.1.20' ;;
        en.no_address) fmt='The network address of this server could not be detected. Give it with --origin, for example --origin https://192.168.1.20' ;;
        de.reserve_ip) fmt='Die IP-Adresse %s muss gleich bleiben, sonst findest du Lumen nach einem Neustart nicht mehr. Zu Hause vergibst du sie im Router fest.' ;;
        en.reserve_ip) fmt='The IP address %s must stay the same, or you will not find Lumen after a restart. At home, reserve it in your router.' ;;
        de.setup_running) fmt='Lumen: Die Einrichtung läuft (%s) …' ;;
        en.setup_running) fmt='Lumen: Setup is running (%s) …' ;;
        de.setup_aborted) fmt='Die Einrichtung ist abgebrochen. Die Meldung darüber nennt den Grund; deine Daten bleiben erhalten. Steht dort no space left on device, ist die Festplatte voll: mindestens 10 GB frei machen. Nach der Behebung denselben Befehl noch einmal ausführen.' ;;
        en.setup_aborted) fmt='The setup was aborted. The message above gives the reason; your data is kept. If it says no space left on device, the disk is full: free at least 10 GB. After fixing it, run the same command again.' ;;
        de.updates_starting) fmt='Lumen: Der Update-Dienst wird eingeschaltet …' ;;
        en.updates_starting) fmt='Lumen: Turning on the update service …' ;;
        de.link_unreadable) fmt='Der Einrichtungslink ließ sich nicht lesen. Ihn zeigt: %s link' ;;
        en.link_unreadable) fmt='The setup link could not be read. It is shown by: %s link' ;;
        de.running) fmt='Lumen läuft. Hier einrichten: %s' ;;
        en.running) fmt='Lumen is running. Set it up here: %s' ;;
        de.running_again) fmt='Lumen läuft. Anmelden: %s' ;;
        en.running_again) fmt='Lumen is running. Sign in here: %s' ;;
        de.setup_again) fmt='Noch kein Konto angelegt? Dann hier einrichten: %s' ;;
        en.setup_again) fmt='No account yet? Then set it up here: %s' ;;
        de.link_private) fmt='Der Link ist nur für dich bestimmt.' ;;
        en.link_private) fmt='The link is meant for you only.' ;;
        de.opening) fmt='Lumen öffnet die Adresse jetzt in deinem Browser. Passiert nichts, kopiere sie von oben.' ;;
        en.opening) fmt='Lumen is now opening the address in your browser. If nothing happens, copy it from above.' ;;
        de.opening_warning) fmt='Lumen öffnet die Adresse jetzt in deinem Browser. Warnt er, klicke auf „Erweitert“ und dann auf „Weiter“. Passiert nichts, kopiere die Adresse von oben.' ;;
        en.opening_warning) fmt='Lumen is now opening the address in your browser. If the browser warns, click "Advanced" and then "Proceed". If nothing happens, copy the address from above.' ;;
        de.next_steps) fmt='Lumen läuft. So geht es weiter:' ;;
        en.next_steps) fmt='Lumen is running. Next steps:' ;;
        de.step_open) fmt='1. Öffne diese Adresse im Browser:\n   %s' ;;
        en.step_open) fmt='1. Open this address in your browser:\n   %s' ;;
        de.step_open_new) fmt='   Noch kein Konto angelegt? Dann stattdessen diese:\n   %s' ;;
        en.step_open_new) fmt='   No account yet? Then open this one instead:\n   %s' ;;
        de.step_warning) fmt='2. Der Browser warnt, weil Lumen sein Zertifikat selbst ausstellt. Klicke auf „Erweitert“ und dann auf „Weiter“.\n3. Klicke auf der Seite auf „Dieses Gerät einrichten“. Danach warnt er nicht mehr.' ;;
        en.step_warning) fmt='2. The browser warns because Lumen issues its certificate itself. Click "Advanced" and then "Proceed".\n3. On the page, choose English at the top and click "Set up this device". After that the warning is gone.' ;;
        de.fingerprint) fmt='Fingerabdruck des Zertifikats (SHA-256), zum Vergleichen:\n%s' ;;
        en.fingerprint) fmt='Fingerprint of the certificate (SHA-256), to compare:\n%s' ;;
        de.root_command) fmt='Als Administrator (root) anmelden, dann %s/lumen' ;;
        en.root_command) fmt='Sign in as administrator (root), then run %s/lumen' ;;
        de.manage) fmt='Verwalten: %s status | logs | stop | start' ;;
        en.manage) fmt='Manage: %s status | logs | stop | start' ;;
        de.updates_failed) fmt='Der Update-Dienst ließ sich nicht einschalten (Meldung weiter oben). Später nachholen: %s updates start' ;;
        en.updates_failed) fmt='The update service could not be turned on (message above). Do it later: %s updates start' ;;
    esac
    shift
    printf -- "$fmt" "$@"
}
say() { text "$@"; printf '\n'; }
fail() { printf 'Lumen: ' >&2; text "$@" >&2; printf '\n' >&2; exit 1; }

fetch() { # name file
    curl --fail --silent --show-error --location --proto '=https,file' --proto-redir '=https' \
        --connect-timeout 15 --max-time 900 --retry 2 --retry-all-errors --output "$2" "$package_url/$1" ||
        fail fetch_failed "$1"
}

# apt without questions. It waits for an update that the system may be running by itself.
apt_get() { DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 -qq "$@"; }

# Not the administrator yet: the same script once more as root, with sudo or, where there is none (Debian installed with a
# root password), with su. It hands over its own functions, because a script that came through a pipe has no file that
# could be run a second time.
as_root() { # the options of the call
    local code
    # The language goes along: su on Debian sets the one of the system, and ./lumen would then not speak that of this user.
    code="set -euo pipefail; umask 077
export LC_MESSAGES=${locale@Q}
$(declare -p package_url directory work lang handover)
$(declare -f)
main \"\$@\" </dev/null"
    if command -v sudo >/dev/null && sudo -n true 2>/dev/null; then
        sudo bash -c "$code" bash "$@"
        return
    fi
    # A password is typed at the terminal; without one there is nobody to ask.
    (: </dev/tty) 2>/dev/null || fail need_root
    if command -v sudo >/dev/null && [[ " $(id -nG) " =~ \ (sudo|wheel|admin)\  ]]; then
        say sudo_password
        sudo bash -c "$code" bash "$@"
    elif command -v su >/dev/null; then
        say root_password
        su -s /bin/bash -c "via_su=true; $code" -- root bash "$@" </dev/tty
    else
        fail need_root
    fi
}

main() {
    local origin= saved email= address reserve_ip= line sum name options updates link fingerprint compose admin again=false warns=
    local arguments=("$@")
    while (($#)); do
        case $1 in
            --origin | --email | --package-url | --directory)
                (($# >= 2)) && [[ -n $2 ]] || fail option_value "$1"
                case $1 in --origin) origin=$2 ;; --email) email=$2 ;; --directory) directory=$2 ;; *) package_url=${2%/} ;; esac
                shift 2 ;;
            --help | -h) say usage; return 0 ;;
            *) fail option_unknown "$1" ;;
        esac
    done
    [[ $directory == /* ]] || fail directory_absolute
    [[ $package_url == https://* || $package_url == file://* ]] || fail url_scheme
    [[ $(uname -s) == Linux ]] || fail linux_only
    if [[ $(id -u) != 0 ]]; then
        # Where this person sits in front of a screen, the link opens in her browser at the end. Her own run does that: a
        # browser does not start as administrator in her session. Over SSH a screen is only a forwarded one of the server.
        if [[ -n ${DISPLAY:-}${WAYLAND_DISPLAY:-} && -z ${SSH_CONNECTION:-} ]] && command -v xdg-open >/dev/null &&
            handover=$(mktemp -d "${TMPDIR:-/tmp}/lumen-link.XXXXXXXX"); then
            trap 'rm -rf -- "$handover"' EXIT
        fi
        local status=0
        as_root "${arguments[@]}" || status=$?
        # Read here and not in the background job: the folder goes with this script, which may be first.
        if [[ -n $handover && -s $handover/link ]] && link=$(<"$handover/link"); then
            # The browser covers this window before the warning step above is read: this sentence says it once more.
            if [[ -e $handover/warns ]]; then say opening_warning; else say opening; fi
            xdg-open "$link" >/dev/null 2>&1 &
        fi
        return "$status"
    fi
    # After a plain "su" on Debian the folders of the system programs are missing, and packages cannot be installed.
    command -v ldconfig >/dev/null || PATH=$PATH:/usr/local/sbin:/usr/sbin:/sbin
    if ! command -v curl >/dev/null && command -v apt-get >/dev/null; then
        say curl_installing
        apt_get update && apt_get install -y curl ca-certificates || fail fetch_failed curl
    fi
    for tool in curl tar; do
        command -v "$tool" >/dev/null || fail tool_missing "$tool" "$tool"
    done
    command -v sha256sum >/dev/null || fail tool_missing sha256sum coreutils
    if [[ -e $directory && ! -e $directory/lumen && -n $(ls -A "$directory") ]]; then
        fail folder_taken "$directory"
    fi

    # The setup link only works until the first account exists (afterwards the page asks for the sign-in instead), and nothing here
    # can tell whether that happened. So a repeated call names the sign-in first and keeps the link for an account that is still missing.
    [[ ! -e $directory/lumen ]] || again=true

    work=$(mktemp -d "${TMPDIR:-/tmp}/lumen-install.XXXXXXXX")
    trap 'rm -rf -- "$work"' EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM HUP
    say downloading
    fetch SHA256SUMS "$work/SHA256SUMS"
    line=$(<"$work/SHA256SUMS")
    [[ $line =~ ^([0-9a-f]{64})\ \ (lumen-server-[0-9a-f]{12}\.tar\.gz)$ ]] || fail sums_invalid
    sum=${BASH_REMATCH[1]} name=${BASH_REMATCH[2]}
    fetch "$name" "$work/$name"
    [[ $(sha256sum "$work/$name") == "$sum  $work/$name" ]] || fail sum_wrong
    mkdir -p -- "$directory" &&
        tar -xzf "$work/$name" -C "$directory" --strip-components=1 --no-same-owner || fail unpack_failed

    # In seconds, before anything large is downloaded.
    "$directory/lumen" check

    if ! docker compose version >/dev/null 2>&1; then
        if ! command -v apt-get >/dev/null; then
            if grep -Eq "^ID=[\"']?(arch|cachyos)[\"']?$" /etc/os-release 2>/dev/null; then
                fail no_apt "$(text arch_packages)"
            fi
            command -v docker-compose >/dev/null && fail compose_required
            fail no_apt ""
        fi
        say docker_installing
        apt_get update || fail docker_failed
        # Debian 12 and 13 use the same package name for the standalone command and the plugin.
        compose=docker-compose-v2
        if [[ -z $(apt-cache show "$compose" 2>/dev/null) ]]; then
            compose=docker-compose
            if [[ $(apt-cache show "$compose" 2>/dev/null | sed -n 's/^Version: //p' | head -n 1) =~ ^([0-9]+:)?1\. ]]; then
                fail compose_required
            fi
        fi
        apt_get install -y docker.io "$compose" || fail docker_failed
        docker compose version >/dev/null 2>&1 || fail compose_required
        if command -v systemctl >/dev/null; then systemctl enable --now docker >/dev/null 2>&1 || true; fi
    fi

    # Reject a conflicting address before recommending it to the user.
    if [[ -f $directory/instance/.env ]]; then
        saved=$(sed -n 's/^LUMEN_ORIGIN="\(.*\)"$/\1/p' "$directory/instance/.env")
        if [[ -n $saved ]]; then
            [[ -z $origin || ${origin%/} == "$saved" ]] || fail origin_differs
            origin=$saved
        fi
    fi
    if [[ -z $origin ]]; then
        address=$(ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9][0-9.]*\).*/\1/p' | head -n 1) || fail no_address
        [[ -n $address ]] || fail no_address
        origin=https://$address
    fi
    # A domain can follow a changed address. The internal address of WSL2 is not assigned by the router.
    if [[ $origin =~ ^https://(([0-9]+\.){3}[0-9]+)(:[0-9]+)?/?$ && $origin != https://127.* ]]; then
        case $(uname -r) in
            *[Ww][Ss][Ll]2*|*microsoft-standard*) ;;
            *) reserve_ip=${BASH_REMATCH[1]}; say reserve_ip "$reserve_ip" ;;
        esac
    fi
    options=(--origin "$origin" --no-open)
    [[ -z $email ]] || options+=(--email "$email")
    say setup_running "$origin"
    # LUMEN_INSTALL_SH: the steps in the browser come once, at the end of this script.
    (cd "$directory" && LUMEN_INSTALL_SH=1 ./lumen install "${options[@]}") ||
        fail setup_aborted

    # A failing update service must not hide the working Lumen; it is reported after the link.
    updates=ok
    say updates_starting
    (cd "$directory" && ./lumen updates start) || updates=failed
    if [[ -z ${via_su:-} ]] && command -v sudo >/dev/null; then
        admin="sudo $directory/lumen"
    else
        admin=$(text root_command "$directory")
    fi
    link=$(cd "$directory" && ./lumen link) || fail link_unreadable "$admin"

    printf '\n'
    # Without an own domain Lumen issues the certificate itself, and the browser warns.
    if [[ $origin == https://* ]] && grep -qx 'LUMEN_TLS="internal"' "$directory/instance/.env"; then
        say next_steps
        if [[ $again == true ]]; then
            say step_open "$origin"
            say step_open_new "$link"
        else
            say step_open "$link"
        fi
        say step_warning
        warns=true
        fingerprint=$(cd "$directory" && ./lumen certificate | sed '/^-----/d' | base64 -d | sha256sum | sed 's/ .*//; s/../&:/g; s/:$//' | tr a-f A-F) ||
            fingerprint=
        [[ -z $fingerprint ]] || say fingerprint "$fingerprint"
    elif [[ $again == true ]]; then
        say running_again "$origin"
        say setup_again "$link"
    else
        say running "$link"
    fi
    say link_private
    # For the browser of the person who called (see above). The file belongs to the administrator, so she has to be allowed
    # to read it; only she enters its folder. `set -C`: nothing that is there already is written over.
    [[ -z $handover ]] || (umask 022; set -C; printf '%s\n' "$link" >"$handover/link"; [[ -z $warns ]] || : >"$handover/warns") || true
    [[ -z $reserve_ip ]] || say reserve_ip "$reserve_ip"
    say manage "$admin"
    if [[ $updates == failed ]]; then
        say updates_failed "$admin" >&2
        return 1
    fi
}

main "$@" </dev/null
