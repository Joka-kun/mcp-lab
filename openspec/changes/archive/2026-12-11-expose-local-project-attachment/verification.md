# Verification

Initial baselines are local source `9c8e9756`, live image build `d4671166`, and the existing PR head `3163c12`. The branch combines them without replacing the live source with GitHub main.

- Native OpenSpec 2.3.0 strict validation passed against the registered candidate workspace.
- Catalog/profile tests check nested and named discovery, idempotency, exact tool permissions, and rejection of hidden roots, symlinks, out-of-catalog paths and linked metadata.
- On the deployment host, the existing CLI attachment service recorded ten projects. The mounted catalog was read-only during this operation. The pre-registration SQLite and run-history backup passed verification. The self-workspace ID was preserved.
- A disposable container verified read-only Git fetch for `LLM_Discovery` using a protected per-run configuration with exact worktree and Git directory paths.

## Live qualification

- Full Docker test suite on `cc7e6a0c`: 624 tests discovered, 622 passed and 2 skipped. The coordinator and 12 isolation checks passed. Pinned Gitleaks found no leaks in the 438-commit runtime source history.
- Local source was transferred by Git bundle. The Core-only update installed image `sha256:31ed44917744f48cc95b218a825121f5d5fea2d9b50cfe745490051b112a6860`. Offline upgrade and rollback acceptance passed. State snapshot `/var/lib/mcp-lab/.state/upgrade-backup-20261210T123608298037435Z` verified and `mcp-lab:rollback` retained. The broker remained active.
- Runtime reports interface v5 and build `cc7e6a0cae9fd3412f7962b66866094ba3c906e9eb8150e0f4b5aaf93aafa237`. The project catalog bind reports read-only. Through MCP stdio over authenticated SSH, the client listed 17 project-management tools, found eleven available roots and confirmed eleven attached projects. Repeat attachment preserved the `VPN/Tachyon` ID `53be5c44-6166-4a33-8d31-99c954e9dcb9` and the `Home_Music/upstream` ID `2ab2f60c-ed88-41af-8cb4-c420ea4c6b7b`.
- The authorized `Home_Music/upstream` ACL grants read and traversal to UID 65532 only. The previous ACL is in `$MCP_LAB_DATA_ROOT/.mcp-lab-home-music-acl.fnBwbMw1/acl.before`. The container could read Git metadata and could not write to the checkout.
- The running Core staged a disposable checkout of registered `LLM_Discovery` at its exact HEAD using its normal checkout implementation.
- Codex stores the enabled `mcp_lab_projects` connection using that same authenticated SSH command. Hosted ChatGPT catalog configuration is pending for a separate authenticated connection.
