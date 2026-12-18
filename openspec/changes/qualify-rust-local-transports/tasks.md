## 1. Local qualification

- [x] 1.1 Exercise authenticated HTTP initialization, discovery, calls and session termination.
- [x] 1.2 Compare scoped calls and refusals with a private stdio child from another directory.
- [x] 1.3 Check configuration, credentials, request and workspace boundaries, and regressions.

## 2. Separate deployment acceptance

- [ ] 2.1 Qualify authorized hosted Tunnel routing and recovery on the selected image before cutover.

## Local evidence

- Rust 1.99.1, release profile: formatting and Clippy passed. Unit tests:
  116 passed, 8 ignored (separate harnesses). The fixture uses a private
  protected tmpfs; no changes to the host's temporary directory are needed.
- Four transport checks passed, including Python SDK discovery and calls,
  authenticated SSE and DELETE, stale and cross-process sessions, admission,
  and conflicting startup modes. The stdio child runs outside the checkout.
- Standard stdio, access and release-gate checks: 9 + 2 + 9 passed.
  All three original profiles retained 89 descriptors; release gate exit 3.
- The separate observer suite passed four checks. The remaining Broker check
  could not create an AF_UNIX socket in this environment (EPERM).
  No live state or official Tunnel was used.
