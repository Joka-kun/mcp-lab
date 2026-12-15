#!/usr/bin/env bash
# Local CI/CD driver: run the full qualification and deployment cycle on local
# infrastructure with no GitHub account required. It composes the existing MCP
# Lab tools — scripts/ci/run-checks.sh (the single source of check procedures),
# Compose image build, scripts/compose-update.sh (snapshot + update + rollback)
# and `mcp-lab backup` — instead of introducing a separate CI/CD platform.
#
# Independent review, version management and release-artifact publication are
# performed through the MCP developer workflow (dev_review, version bump,
# dev_publish_local / dev_publish_export); see docs/ci-cd.md.
#
# Usage:
#   scripts/ci/local-cicd.sh checks            run the shared check procedures
#   scripts/ci/local-cicd.sh checks-fast       shared checks minus image build and secret scan
#   scripts/ci/local-cicd.sh build             build the deployable image for HEAD
#   scripts/ci/local-cicd.sh qualify           checks + persist a SHA-bound receipt
#   scripts/ci/local-cicd.sh backup            create a state backup
#   scripts/ci/local-cicd.sh deploy            confirmed Compose update for HEAD
#   scripts/ci/local-cicd.sh all               checks + build + qualify (no deploy)
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"
sha="$(git rev-parse HEAD)"

cmd="all"
if [ $# -gt 0 ]; then cmd="$1"; shift; fi

case "$cmd" in
  checks)
    bash scripts/ci/run-checks.sh "$@"
    ;;
  checks-fast)
    # Iteration-oriented run: the identical procedures, with the image build and
    # the host secret scanner skipped. GitHub CI still executes the full set and
    # remains the release gate. Override the skip set with MCP_LAB_CI_SKIP.
    MCP_LAB_CI_SKIP="${MCP_LAB_CI_SKIP:-docker-build gitleaks}" bash scripts/ci/run-checks.sh "$@"
    ;;
  build)
    MCP_LAB_GIT_SHA="$sha" docker compose build
    ;;
  qualify)
    receipt="${MCP_LAB_CI_RECEIPT:-$root/.state/ci-receipt-$sha.json}"
    MCP_LAB_CI_RECEIPT="$receipt" bash scripts/ci/run-checks.sh "$@"
    echo "qualification receipt: $receipt"
    ;;
  backup)
    mcp-lab backup create "$@"
    ;;
  deploy)
    scripts/compose-update.sh --confirm --expected-head "$sha" "$@"
    ;;
  all)
    bash scripts/ci/run-checks.sh
    MCP_LAB_GIT_SHA="$sha" docker compose build
    receipt="$root/.state/ci-receipt-$sha.json"
    MCP_LAB_CI_RECEIPT="$receipt" bash scripts/ci/run-checks.sh
    echo "local CI/CD cycle complete for $sha; receipt: $receipt"
    ;;
  *)
    echo "Unknown command: $cmd" >&2
    echo "Usage: scripts/ci/local-cicd.sh {checks|checks-fast|build|qualify|backup|deploy|all}" >&2
    exit 2
    ;;
esac