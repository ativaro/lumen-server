#!/bin/sh
# Stand-in for `docker` in the repository scenarios of objects.rs: database, dump and the application's
# `update-probe server-objects`, with the external storage in ROOT/storage.
R='@ROOT@'

# The request is [target,key,size,sha256,header]. Sets FILE and GOOD; fails where the storage has no such object.
fetch() {
    set -- $(printf %s "$1" | tr -d '[]"' | tr ',' ' ')
    # The application stops answering after this many objects and stays gone until the file is removed.
    left=$(cat "$R/cut" 2>/dev/null)
    [ "$left" != 0 ] || exit 1
    [ -z "$left" ] || echo $((left - 1)) > "$R/cut"
    echo "$1" >> "$R/tried"
    ! grep -qx -- "$1/$2" "$R/broken" 2>/dev/null || exit 1
    ! grep -qw -- "$1" "$R/away" 2>/dev/null || exit 1
    [ ! -e "$R/hook" ] || sh "$R/hook" "$1" "$2"
    FILE="$R/storage/$1/$2"
    [ -f "$FILE" ] || return 1
    GOOD=bad
    if [ "$5" != null ]; then
        [ "$(head -c 48 "$FILE" | od -An -v -tx1 | tr -d ' \n')" != "$5" ] || GOOD=ok
    elif [ "$(sha256sum < "$FILE" | cut -c1-64)" = "$4" ] && [ "$(stat -c %s "$FILE")" = "$3" ]; then
        GOOD=ok
    fi
    echo "$1/$2" >> "$R/asked"
}

case "$*" in
*"update-probe server-backup"*) cat > /dev/null; cat "$R/access" ;;
*"server-objects "*)
    for last; do :; done
    fetch "$last" && [ "$GOOD" = ok ] || exit 1
    cat "$FILE"
    ;;
*server-objects)
    while IFS= read -r line; do
        if fetch "$line"; then
            stat -c %s "$FILE"
            cat "$FILE"
            echo "$GOOD"
        else
            echo missing
        fi
    done
    ;;
*"db pg_dump -U"*)
    # Breaks the dump of the run itself; the first copy of the keys and the database comes before any reading.
    [ ! -e "$R/break-dump" ] || [ ! -e "$R/tried" ] || exit 1
    cat "$R/catalogue"
    ;;
*"db pg_restore "*)
    case "$*" in
    *--file=-*) cat ;;
    *) [ ! -e "$R/break-load" ] || exit 1; cat > /dev/null ;;
    esac
    ;;
*" psql "*)
    case "$*" in
    *"FROM storage_objects o JOIN"*) cat "$R/live" ;;
    *"UPDATE storage_targets"*) printf '%s ' "$*" | tr -s ' \n' '  ' >> "$R/sql" ;;
    *pg_database_size*) echo 1000 ;;
    *"NOT EXISTS(SELECT FROM users)"*) echo t ;;
    *jsonb_build_object*) cat "$R/contract" 2>/dev/null || echo '{}' ;;
    esac
    ;;
*" -Pk "*)
    [ ! -e "$R/no-df" ] || exit 1
    free=$(cat "$R/free" 2>/dev/null || echo 1000000000000)
    echo head
    seen=
    for arg; do
        [ -z "$seen" ] || echo "fs $((free / 512)) 1 $((free / 1024)) 1% $arg"
        [ "$arg" != -Pk ] || seen=1
    done
    ;;
*"config --format json"*) cat "$R/services" 2>/dev/null || echo '{"services":{}}' ;;
*LUMEN_APNS_KEY_FILE*) cat "$R/apns" 2>/dev/null || true ;;
*"update-probe protocol"*) echo 1 ;;
*"update-probe active"*) echo 0 ;;
*"{{index"*) exit 1 ;;
esac
