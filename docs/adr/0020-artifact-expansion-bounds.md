# ADR 0020: Bound release archive expansion

- **Status:** Accepted
- **Date:** 2026-12-05
- **Related:** ADR 0013 — standalone product ownership.

## Context

The installer limits compressed downloads, selected executable size and archive entry count. It scans tar members without extracting them, but it does not cap the aggregate declared payload size. A compressed release can contain very large unrelated members that the tar reader must skip while searching for the allowlisted executable.

## Decision

- Keep the existing compressed archive cap at 128 MiB, selected executable cap at 512 MiB and entry count cap at 10,000.
- Add a 1 GiB aggregate cap for the declared sizes of every tar member.
- Count all members before path filtering, including unrelated data and documentation.
- Reject non-integer or negative member sizes.
- Abort immediately when the aggregate declared size exceeds the cap.
- Preserve the existing no-extraction approach: copy only one allowlisted regular executable into the staging directory.
- Let the existing installer cleanup remove the stage and leave the target unpublished on rejection.

## Consequences

- A small compressed archive cannot declare unbounded payload sizes across unrelated members.
- The installer has an explicit resource bound for tar scanning without adding a dependency.
- Official release archives remain accepted only when their aggregate declared payload size is within the cap.
