# ADR 0002: Stable gateway and replaceable backends

- Status: Superseded by ADR 0004 (2026-12-04)

This ADR records the earlier gateway-first hypothesis. It is retained for decision history only.

The clean-sheet review found that the official tunnel-client can bind directly to a canonical MCP server and the existing runtime already provides the required server behavior. A custom gateway would duplicate protocol and transport code without a demonstrated requirement for a stable facade across incompatible backends or simultaneous multi-server aggregation.

Do not implement this ADR as the default production architecture. Revisit only if a concrete acceptance test proves that a facade is required.
