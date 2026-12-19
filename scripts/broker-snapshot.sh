#!/bin/sh
set -eu
umask 077
action=${1:?action} bundle=${2:?bundle} stamp=${3:?stamp}
    root="$(dirname "${MCP_LAB_STATE_DIR:?}")"
    data="$root/broker"
    db="$data/broker.sqlite3"
    case "$root" in /*) ;; *) echo "unexpected Broker state root" >&2; exit 1;; esac
    case "$stamp" in ''|*[!0-9TZ]*) exit 1;; esac
    [ "$bundle" = "$root/upgrade-backup-$stamp-broker" ] || exit 1
    [ -L "$data" ] && { echo "unexpected Broker state root" >&2; exit 1; }
    [ -d "$data" ] || { echo "unexpected Broker state root" >&2; exit 1; }
    if [ "$action" = backup ]; then
        { [ -f "$db" ] && [ ! -L "$db" ]; } || { echo "unsafe Broker state file: broker.sqlite3" >&2; exit 1; }
        for path in "$db-wal" "$db-shm" "$db-journal"; do
            if [ -e "$path" ] || [ -L "$path" ]; then
                { [ -f "$path" ] && [ ! -L "$path" ]; } || { echo "unsafe Broker state file: $path" >&2; exit 1; }
            fi
        done
        { [ ! -e "$bundle" ] && [ ! -L "$bundle" ]; } || { echo "Broker backup already exists" >&2; exit 1; }
        stage="$root/.broker-backup-stage.$$"
        mkdir -m 700 "$stage"
        # SQLite's backup API includes committed WAL pages. The caller has
        # stopped Broker before this operation.
        ( cd "$stage" && sqlite3 -readonly "$db" ".backup broker.sqlite3" )
        [ "$(sqlite3 -readonly "$stage/broker.sqlite3" 'PRAGMA quick_check;')" = ok ] || {
            echo "Broker backup integrity check failed" >&2; exit 1;
        }
        chmod 600 "$stage/broker.sqlite3"
        ( cd "$stage" && sha256sum broker.sqlite3 | awk '{print $1}' > sha256 )
        chmod 600 "$stage/sha256"
        mv "$stage" "$bundle"
    elif [ "$action" = restore ]; then
        { [ ! -L "$bundle" ] && [ -d "$bundle" ]; } || { echo "missing Broker backup" >&2; exit 1; }
        receipt="$bundle/sha256"
        snapshot="$bundle/broker.sqlite3"
        { [ -f "$receipt" ] && [ -f "$snapshot" ]; } || { echo "missing Broker backup" >&2; exit 1; }
        got="$( cd "$bundle" && sha256sum broker.sqlite3 | awk '{print $1}' )"
        want="$(cat "$receipt")"
        [ "$got" = "$want" ] || { echo "Broker backup checksum mismatch" >&2; exit 1; }
        failed="$root/broker-candidate-failed-$stamp"
        for path in "$db" "$db-wal" "$db-shm" "$db-journal"; do
            if [ -e "$path" ] || [ -L "$path" ]; then
                { [ -f "$path" ] && [ ! -L "$path" ]; } || { echo "unsafe Broker state file: $path" >&2; exit 1; }
            fi
        done
        mkdir -m 700 "$failed"
        for path in "$db" "$db-wal" "$db-shm" "$db-journal"; do
            { [ -e "$path" ] || [ -L "$path" ]; } && mv "$path" "$failed/"
        done
        cp -p "$snapshot" "$db"
        chmod 600 "$db"
    else
        echo "invalid Broker snapshot operation" >&2; exit 1
    fi
