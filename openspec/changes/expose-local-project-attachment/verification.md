# Verification

Initial baselines are local source `9c8e9756`, live image build `d4671166`, and the existing PR head `3163c12`. The branch combines them without replacing the live source with GitHub main.

- Native OpenSpec 2.3.0 strict validation passed against the registered candidate workspace.
- Catalog/profile tests check nested and named discovery, idempotency, exact tool permissions, and rejection of hidden roots, symlinks, out-of-catalog paths and linked metadata.
- On the mini-PC, the existing CLI attachment service recorded ten projects. The mounted catalog was read-only during this operation. The pre-registration SQLite and run-history backup passed verification. The self-workspace ID was preserved.
- A disposable container verified read-only Git fetch for `LLM_Discovery` using a protected per-run configuration with exact worktree and Git directory paths.
