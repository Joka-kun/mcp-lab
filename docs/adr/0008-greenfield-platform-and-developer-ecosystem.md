# ADR 0008 — Greenfield MCP Lab Product and Mandatory Developer Ecosystem

- **Status:** Accepted
- **Date:** 2026-12-04

## Context

The previous repository work concentrated on a Docker-first migration scaffold, source admission and compatibility with a historical Home Lab runtime. That scaffold provides useful evidence for project-local configuration, secret isolation, non-root containers, official tunnel-client wiring, checksum-pinned artifacts and CI. It does not contain a canonical MCP server and is not a complete product.

The new product requirement is explicit: MCP Lab is a unified self-hosted AI infrastructure and developer platform. Its Developer Ecosystem must include Beads, OpenSpec, Codebase Memory and Superpowers as mandatory first-class components. The old 38 registrar inventory and 41/42-tool catalogue are not migration or compatibility obligations.

## Decision

1. Build a small modular monolith with one canonical MCP Core and in-process capability packs.
2. Use official MCP Python SDK v2.3.0 as the greenfield protocol candidate. STDIO is primary; Streamable HTTP stays disabled until authentication is qualified.
3. Keep infrastructure and developer workflows equally first-class.
4. The Developer profile installs, configures, diagnoses, updates, backs up, restores and verifies:
   - Beads 1.3.4 stable.
   - OpenSpec 2.3.0.
   - Codebase Memory 0.12.1.
   - Superpowers 7.0.2, pinned to commit `22f0b463e7a5e579904dd6211a520321035526f7`.
5. Preserve native ownership: Beads owns tasks; OpenSpec owns specs/changes; Codebase Memory owns the derived code graph; Superpowers owns agent methodology; Git owns source history; GitHub owns collaboration/CI.
6. Build only thin integration, policy and evidence adapters. No competing task database, specification engine, code graph, agent methodology, generic gateway or agent orchestration framework.
7. Keep Core non-root and without unrestricted shell or raw Docker socket access. Read-only capabilities are default; mutations are separately authorized and confirmed.
8. Treat the prior migration branch and its 38/41/42 historical contracts as reference only. Reuse mechanisms only when raw source and tests demonstrate value. Retain historical evidence until dependencies and rollback references are checked before deletion.

## Alternatives

| Alternative | Decision | Reason |
|---|---|---|
| Migrate all legacy registrars | Rejected | Preserves historical complexity and owner-specific assumptions |
| Rewrite the four Developer Ecosystem projects | Rejected | Duplicates mature upstream functionality and creates parallel state |
| One microservice per capability | Rejected for v1 | Extra deployment/network/lifecycle overhead without demonstrated need |
| Generic MCP gateway in front of several servers | Rejected | Duplicates routing and authorization; MCP Lab is the canonical server |
| Modular MCP Core with thin native CLI adapters | **Selected** | Smallest architecture meeting unified access, security and lifecycle |

## Consequences

- One installation and security model across both domains.
- Upstream functionality remains independently upgradeable.
- No competing task/specification/code-index state.
- Developer profile images are larger than the minimal Core image.
- Codebase Memory freshness needs an explicit revision receipt.
- Beads embedded mode is single-writer; server mode is added only when measured concurrency requires it.
- Agent plugin installation is harness-specific.

## Independent evidence required

Clean-room install, reproducible multi-architecture builds, MCP protocol/STDIO tests, real workflows for all four upstream components, security tests, exact commit/CI evidence, Codebase Memory index receipt, component update/backup/restore/rollback tests, repeatable performance baselines and independent architecture/security review where practical.

## References

- [Product vision](../product-vision.md)
- [Architecture](../architecture.md)
- [Developer Ecosystem](../developer-ecosystem.md)
- [OpenSpec change](../../openspec/changes/greenfield-mcp-lab-platform/)
- [Active roadmap](../../ROADMAP.md)
