# ADR 0002: Stable gateway and replaceable backends

- Status: Superseded by ADRs 0008 and 0010 (2026-12-04)

This ADR records the earlier gateway-first hypothesis. It is retained for decision history only.

The later greenfield product review reaffirmed that the official tunnel-client can connect directly to one canonical MCP Lab Core. A custom gateway would duplicate protocol and transport code without a demonstrated requirement for multi-server federation or multi-tenant governance.

Do not implement this ADR as the product architecture. Revisit gateway/federation infrastructure only if a concrete acceptance test proves a requirement that the canonical Core and native adapters cannot meet.
