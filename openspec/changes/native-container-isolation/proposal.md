# Proposal

## Why

Native developer tools require user namespaces and a private proc mount. Docker's default restrictions prevent their bounded adapters from running on some hosts.

## What Changes

- Provide an opt-in Linux container isolation profile and Compose override for operators.
- Qualify native Beads, Git and OpenSpec against synthetic data on an explicitly authorized test host.
- Keep the default deployment unchanged.

## Capabilities

### New Capabilities

### Modified Capabilities
- `developer-ecosystem`: Add an explicitly selected and qualified container isolation profile.

## Impact

Operator-owned AppArmor and seccomp configuration, Compose deployment, and CI qualification. Enabling the profile requires separate host authorization.
