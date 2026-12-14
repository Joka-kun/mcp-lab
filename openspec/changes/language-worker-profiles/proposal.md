# Opt-in language test profiles

## Why

The base Python environment cannot independently verify Node and Rust patches. A mixed repository needs one final gate covering all three suites.

## What Changes

Add an opt-in Compose overlay for isolated Node, Rust, and mixed-language test profiles. Preserve the existing operator profiles, defaults, and Broker image allowlist entries. Pin each added profile to an exact SHA-256 worker-image ID in the deployment’s untracked `.env`. Keep the base Compose configuration unchanged. No deployment or default change is in scope.
