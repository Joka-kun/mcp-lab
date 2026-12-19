#!/bin/sh
# Offline registry snapshot. Run only after Core, Broker and external writers stop.
set -eu
umask 077
action=${1:?action}
bundle=${2:?bundle}
registry=${MCP_LAB_STATE_DIR:?registry}
case "$registry" in /*/registry) ;; *) echo 'Unexpected registry path' >&2; exit 1;; esac
parent=${registry%/*}
case "$bundle" in "$parent"/upgrade-backup-*) ;; *) echo 'Unexpected backup path' >&2; exit 1;; esac
suffix=${bundle#"$parent"/upgrade-backup-}
case "$suffix" in ''|*[!0-9TZ]*) echo 'Invalid backup name' >&2; exit 1;; esac
[ -d "$registry" ] && [ ! -L "$registry" ] || exit 1
case "$action" in
  create)
    mkdir -m 700 "$bundle"
    tar -C "$registry" -cpf "$bundle/registry.tar" .
    (cd "$bundle" && sha256sum registry.tar > sha256)
    ;;
  verify|restore) ;;
  *) exit 2;;
esac
[ -d "$bundle" ] && [ ! -L "$bundle" ] && [ -f "$bundle/registry.tar" ] && [ ! -L "$bundle/registry.tar" ] && [ -f "$bundle/sha256" ] && [ ! -L "$bundle/sha256" ] || exit 1
(cd "$bundle" && sha256sum -c sha256 >/dev/null)
tar -tf "$bundle/registry.tar" >/dev/null
if [ "$action" = restore ]; then
  # Native Beads stores and migration receipts need independent recovery.
  for name in beads migrated; do
    if [ -e "$registry/$name" ] || [ -L "$registry/$name" ]; then
      echo 'Automatic rollback requires separate Beads recovery' >&2; exit 1
    fi
  done
  stage="$parent/registry-restore-$suffix"
  failed="$parent/registry-candidate-failed-$suffix"
  [ ! -e "$stage" ] && [ ! -L "$stage" ] && [ ! -e "$failed" ] && [ ! -L "$failed" ] || exit 1
  mkdir -m 700 "$stage"
  tar -C "$stage" -xpf "$bundle/registry.tar"
  mv "$registry" "$failed"
  if ! mv "$stage" "$registry"; then mv "$failed" "$registry"; exit 1; fi
fi
