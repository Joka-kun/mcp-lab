# ADR 0005: Import the deployed runtime before refactoring

- **Status:** Superseded by [ADR 0008 — Greenfield platform architecture](0008-greenfield-platform-architecture.md).
- **Historical decision date:** 2026-12-04.

## Context

The earlier migration plan assumed that the existing Home Lab MCP runtime had to be imported before any architectural redesign. It treated the 38 registrar modules and 41/42-tool catalogue as compatibility requirements.

## Historical decision

The project originally chose to recover the exact deployed runtime, preserve its tool contracts and qualify a candidate before refactoring.

That decision governed the legacy migration branch only.

## Why it is superseded

The product direction has changed. MCP Lab is now being reassessed as a new self-hosted AI Developer and Infrastructure Platform. The owner has explicitly chosen not to make old project registration, legacy runtime import or preservation of the historical tool catalogue a prerequisite.

The old source-admission evidence remains useful historical material. It is not a release gate for the Greenfield product.

## Consequences

- Do not continue the 55/56 source-parity recovery as a prerequisite for MCP Lab.
- Do not import the 38 legacy registrars automatically.
- Do not require the 41/42 legacy tool catalogue.
- Do not automatically register old projects or copy owner-specific state.
- Reuse an old capability only after it passes the new product requirement, security review and upstream-adoption comparison.
- Preserve the original migration branch and evidence until the new implementation is independently verified.
