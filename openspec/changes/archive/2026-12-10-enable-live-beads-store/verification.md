# Verification

2026-12-10. Application tests used `da9b6a23`. The deployed source `b78ef292` adds only the verified deployment host mapping and associated documentation.

- The exact narrow mapped binds passed a native cross-UID task claim in a disposable container. The host task owner read the same claim after Dolt replaced the manifest. Lock-only mounts and ACL-based cross-owner writes failed on disposable fixtures.
- The live Beads archive was created while both gates were held. Its restored copy returned the same four ready IDs as the original store. Archive: `$MCP_LAB_DATA_ROOT/.mcp-lab-beads-backup.e4tZMyrE/beads.tar`.
- Core passed the normal update procedure; image `sha256:b6336928454f0061468bfd122294491f8945b98bb476193595df33bba078a515`, retained `mcp-lab:rollback`, and verified state backup `/var/lib/mcp-lab/.state/upgrade-backup-20261210T142118205514139Z`. The systemd mapping and broker are active.
- Live mounts preserve a read-only project catalog and read-only Beads metadata. Only embedded Dolt and the two gate files are writable within the designated project.
- The authenticated MCP connection returned four ready Beads tasks and found the existing Scout symbol in Home_Music. The operator independently verified hosted ChatGPT on 2026-12-10. The `dev_tasks` call for workspace `16b8e4a9-a0cf-408b-ab0c-1d23ee083762` returned `mcplab-accept`, `mcplab-recovery`, `mcplab-skills`, and `mcplab-delivery`, with no error. The native Beads fixture passed dependency lifecycle, ownership contention and sweeps, backup/restore, and local Dolt remote sync.
- Full application suite ran 626 tests with two skips and no failures. Compose and systemd passed their validators. Pin-verified Gitleaks reported no leaks.
- On the deployment host, paired samples of the old and new dirty-tree preflight measured median 184.17 and 22.60 ms over seven samples per order. The change skips the native Binary SHA-256 read for operations that reject the tree before indexing. Clean-tree indexing still verifies the binary. Six ignored setuptools metadata files totaling 2514 bytes were removed.
