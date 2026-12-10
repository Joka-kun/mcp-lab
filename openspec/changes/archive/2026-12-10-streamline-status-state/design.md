## Context

Base revision is `b58736afb0fccd1a34828903175e12c1410b4fb932b20ff98b7658db37f184ce`. The deployed Core uses the preceding source commit `d4671166`.

## Decisions

Use the existing state connection and maintenance barrier. In one statement, obtain the workspace count via a scalar subquery and count queued and running workflows via filtered aggregates. Include records without a worker image because status counts all workflow runs. The shared CLI and MCP status serializer keeps its existing failure handling.

## Verification

Run the status, state, CLI and MCP tests, verify populated and empty databases, and compare paired timings on isolated SQLite state with terminal history.
