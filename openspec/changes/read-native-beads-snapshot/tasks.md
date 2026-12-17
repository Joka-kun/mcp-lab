## 1. Native task discovery

- [x] 1.1 Test actual pinned Beads in an isolated offline store.
- [x] 1.2 Implement native ready and search with scope checks and no JSON fallback.
- [x] 1.3 Compare dependency, pagination and refusal cases and verify unchanged source.

## Evidence

On the disposable Linux amd64 qualification host, the archive matched the
manifest. A real dependency pair matched the Python projections for ready,
search, description, brief and offset requests. Store contents were unchanged.
Unregistered IDs, symlinks, untrusted executables and writes were refused.
Rust tests passed (114, seven ignored harnesses), Clippy and formatting passed.
The focused suite ran 31 checks including native OpenSpec, Beads restore,
Broker transport, observer, permission and stdio tests. No production store
or user checkout was used as the test fixture.
