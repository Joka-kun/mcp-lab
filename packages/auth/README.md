# Authentication and authorization

Implemented foundation: exact-match, default-deny capability policy.

- A principal receives an explicit set of capability strings.
- Every tool declares one required capability.
- Authorization succeeds only on exact equality.
- Wildcards, prefix inheritance and implicit administrator roles are rejected.
- Denials are structured results; callers must fail closed.

Credential verification and principal issuance belong to the future gateway/authentication adapter. This package does not authenticate a network request by itself.
