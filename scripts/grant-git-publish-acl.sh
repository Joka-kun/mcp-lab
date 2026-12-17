#!/usr/bin/env bash
# Grant the non-root MCP Lab broker write access only to Git object/ref/reflog
# metadata. Project worktree files and the operator's Git index remain untouched.
set -euo pipefail

root="${1:-${MCP_LAB_PROJECTS_ROOT:-}}"
broker_uid="${MCP_LAB_BROKER_UID:-65532}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: run once with sudo; this changes ACLs only on Git metadata." >&2
  exit 1
fi
if [[ -z "$root" || ! -d "$root" ]]; then
  echo "Usage: sudo bash scripts/grant-git-publish-acl.sh /path/to/project-catalog" >&2
  exit 2
fi
if ! [[ "$broker_uid" =~ ^[0-9]+$ ]]; then
  echo "ERROR: MCP_LAB_BROKER_UID must be numeric." >&2
  exit 2
fi
command -v setfacl >/dev/null || {
  echo "ERROR: setfacl is required (install the acl package)." >&2
  exit 3
}
command -v git >/dev/null || {
  echo "ERROR: git is required." >&2
  exit 3
}

root="$(realpath -e "$root")"

# A named-user read-only ACL overrides broader owning-group permissions on
# project files. The Broker may read/traverse worktrees, but can write only
# to the Git metadata directories granted below.
setfacl -R -m "u:${broker_uid}:rX" "$root"
find "$root" -type d -exec setfacl -m "d:u:${broker_uid}:rX" {} +

updated=0
declare -A seen=()

while IFS= read -r -d '' marker; do
  if [[ -d "$marker" ]]; then
    common="$(realpath -e "$marker")"
  else
    repo="${marker%/.git}"
    if ! common="$(git -c "safe.directory=$repo" -C "$repo" rev-parse --git-common-dir 2>/dev/null)"; then
      echo "WARNING: skipping unreadable Git worktree pointer: $marker" >&2
      continue
    fi
    if [[ "$common" != /* ]]; then
      common="$repo/$common"
    fi
    common="$(realpath -e "$common")" || {
      echo "WARNING: skipping unresolvable Git common dir: $marker" >&2
      continue
    }
  fi

  case "$common/" in
    "$root/"*) ;;
    *)
      echo "ERROR: Git common directory escapes the selected catalog: $common" >&2
      exit 4
      ;;
  esac
  [[ -n "${seen[$common]:-}" ]] && continue
  seen["$common"]=1

  # Read/traverse the common Git directory and allow creating Git lock files
  # (HEAD.lock) there; content writes stay on objects/refs/reflogs below.
  setfacl -m "u:${broker_uid}:rwX" "$common"
  for component in objects refs; do
    path="$common/$component"
    [[ -d "$path" ]] || {
      echo "ERROR: expected Git metadata directory is missing: $path" >&2
      exit 4
    }
    setfacl -R -m "u:${broker_uid}:rwX" "$path"
    find "$path" -type d -exec setfacl -m "d:u:${broker_uid}:rwX" {} +
  done

  logs="$common/logs"
  if [[ ! -d "$logs" ]]; then
    mkdir -p "$logs"
    chown --reference="$common" "$logs"
    chmod --reference="$common" "$logs"
  fi
  setfacl -R -m "u:${broker_uid}:rwX" "$logs"
  find "$logs" -type d -exec setfacl -m "d:u:${broker_uid}:rwX" {} +

  printf 'Git metadata ACL prepared for UID %s: %s\n' "$broker_uid" "$common"
  updated=$((updated + 1))
done < <(
  find "$root" -mindepth 1 \
    \( -type d -name .git -prune -print0 \) -o \
    \( -type f -name .git -print0 \)
)

if [[ "$updated" -eq 0 ]]; then
  echo "ERROR: no Git repositories found below $root" >&2
  exit 5
fi

echo "Prepared $updated Git metadata director(y/ies). Worktree files and user indexes were not granted write access."
