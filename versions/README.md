# Version inventory

- stack.lock.json records only MCP Lab runtime and required build/security tooling; unrelated Home Lab developer tools do not belong in this product inventory.
- compatibility.json records tested constraints and unresolved gates.
- actions.lock.json records immutable GitHub Action commit pins and release tags.

Update manifests only after checking authoritative upstream release metadata. A latest release is not automatically production-qualified.

Run python scripts/validate_manifests.py after every manifest change. Do not add a checksum unless the exact artifact and platform have been verified.
