# Tasks

## 1. Project-local component storage

- [x] 1.1 Resolve new component installs from the explicit project root to `.state/components/`; verify fresh install paths and isolation between two temporary project roots.
- [x] 1.2 Search bundled, canonical, then legacy registry-side installs; verify canonical precedence and that valid legacy files are reused without mutation or redownload.
- [x] 1.3 Keep inventory path checks request-local and no-follow; verify one common-root inspection, early stop for missing paths, and symlink refusal.

## 2. Lightweight status and registry resilience

- [x] 2.1 Defer registry imports from artifact-module import time; verify installer-only modules remain absent on the ordinary inventory/import path.
- [x] 2.2 Verify component inventory can inspect the project payload path while registry state is unavailable and status returns unavailable/unknown workflow counts rather than raising.
- [x] 2.3 Update README and architecture documentation with the canonical path and legacy compatibility behavior; verify documented paths against CLI behavior.

## 3. Qualification

- [x] 3.1 Run focused artifact, status, CLI and MCP tests; verify all relevant existing and new cases pass.
- [x] 3.2 Run strict OpenSpec validation and the complete unit suite in a prepared disposable checkout with host-Docker integration enabled; record any environment-gated skips.
