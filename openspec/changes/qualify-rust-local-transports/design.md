## Context

Base c964b25f117d31c5db6a4bfc107c0288ce450e336117ae17a62594f04b5a1f8f.
The Python reference uses stdio. ADR 0010 leaves Tunnel authentication and
delivery with the official host-side client. HTTP is an opt-in experiment.

## Decisions

- Use the existing handler and ordered catalog for both paths. Establish
  read-only access and one canonical registered workspace at startup, never
  from request metadata. Permit only scoped inventory, metadata and task
  reads. Reject mixed live, write and fixture settings before serving.
- Use rmcp Streamable HTTP on an OS-selected IPv4 loopback port. A private
  parent pipe supplies an ephemeral 256-bit bearer secret. Check it on each
  request, including SSE and session deletion, before handing off to rmcp.
  Reject browser origins and non-matching authorities. Bound bodies,
  connections and sessions. Closing the pipe stops the server.
- Run the same scoped handler directly over private stdio as a local child.
  No polling, upstream credentials, TLS termination or network relay.
  Normal profiles and the live observer keep their previous behavior.

## Risks and rollback

Local tests do not prove hosted routing, tenant isolation for a shared
service or live cutover. One ephemeral process represents one authorized
operator and one workspace. Stop it and discard its fixture to roll back.
