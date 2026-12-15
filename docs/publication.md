# Release and privacy checks

## Prepare a release

1. Update the package version in `pyproject.toml`, `uv.lock` and
   `src/mcp_lab/__init__.py`. Add a dated section to `CHANGELOG.md`.
2. Run the local CI and secret scan. Review public metadata and the diff.
3. Publish through a reviewed pull request. Confirm CI and secret scanning
   succeed on both the PR head and the merged default-branch revision.
4. Push a version tag matching the package version. The release workflow builds
   the wheel, verifies tests and publishes the matching changelog section with
   the wheel checksum.
5. For production, request a private update preview and obtain separate owner
   confirmation for its exact revision. Verify Core, Broker and the tool catalog
   after reconnecting. Retain the rollback image and private backup receipt.

## Public metadata

Run `python scripts/check_public_metadata.py` from the checkout. This check
flags common machine-specific paths, private IPv4 addresses and personal email
addresses in public documentation and configuration. It is a heuristic and
requires human review. Test fixtures can contain synthetic network addresses.
Run Gitleaks separately for credential detection across Git history.

Never commit operator environment files, private sockets, runtime state, backup
bundles or deployment logs. Public upstream URLs and license attribution remain
part of component provenance. A clean scan does not establish that historical
commits, forks or previously downloaded copies contain no personal information.
