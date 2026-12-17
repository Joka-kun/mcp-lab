# Design

## Context

The MCP process principal identifies a channel, not an individual multiplexed chat.

## Decisions

Use random server-generated session identifiers and process-keyed HMAC capabilities. A ContextVar scopes the verified principal to each developer call, including thread-dispatched calls. No registry or durable secret is needed. A restart invalidates capabilities; native Beads lease recovery applies. Legacy calls remain channel-bound.

## Risks / Trade-offs

Clients must preserve their own private token across calls to the same process. Possession, not chat identity, is authenticated. Token theft enables impersonation subject to attempt fencing and profile checks. Individual token revocation and active-session counts are not provided. Real multiplexed-client qualification and migration are required before rollout.
