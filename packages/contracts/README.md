# Shared tool contracts

Implemented foundation:

- immutable ToolContract metadata;
- strict tool-name and capability identifiers;
- bounded timeout and output limits;
- object input-schema shape with additional properties disabled;
- deterministic registry ordering, duplicate rejection and startup freeze.

This layer validates contract metadata, not invocation payloads. Transport adapters must use a complete JSON Schema validator before dispatch and must never call a tool before authorization succeeds.
