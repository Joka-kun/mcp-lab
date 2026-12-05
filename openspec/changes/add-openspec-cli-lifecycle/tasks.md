## 1. Native OpenSpec adapter

- [x] Add fixed list/show/strict-validate/archive operations using the pinned binary.
- [x] Require registered workspace ID and explicit confirmation before archive.
- [x] Reuse the shared `mcp_lab._process` runner with fixed argv, an environment allowlist, deadlines, output caps and process-group cleanup.
- [x] Add unit tests for command construction, path/name validation, confirmation, timeout and output limits.
- [x] Add strict OpenSpec validation and a scratch-copy archive smoke test to CI.
- [ ] Execute the complete unit suite, strict validation and scratch archive smoke on this exact branch head.
- [ ] Record passing hosted CI/secret-scan evidence and update OpenSpec qualification status.
