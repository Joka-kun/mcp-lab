# Repository developer profile

Keep configuration and a small first-run Beads snapshot in Git. Install pinned binaries through the existing checksum-verifying installer. Keep the writable Dolt store and component binaries out of Git. Initialize the designated engineering checkout with the native idempotent Beads import and qualify the agent-side skills separately. CI repeats the repository bootstrap in a disposable checkout.

The Docker build installs native tools in a separate cacheable layer. Runtime artifact lookup checks the bundled components before an existing mutable installation and verifies binaries for execution. The image copies only binaries and receipts. Build-time downloads and databases are excluded. The image retains the existing lightweight status and supports explicit full integrity checks through the component list.


## BMad Loop integration decision

Keep MCP Lab as the execution coordinator. BMad Loop's [documented interface at f5808684](https://github.com/bmad-code-org/bmad-loop/blob/f58086849aae4c3326da922b9282b71a4b1ba4de/docs/FEATURES.md) launches coding CLI sessions, manages sprint and deferred-work state, runs reviews and commits code. For the qualification fixture, MCP Lab already coordinates the Beads task, the OpenSpec change, isolated verification, exact-tree review and recovery. Running both coordinators would introduce a second scheduler and a second task ledger. Keep specialist review and bounded attempts as workflow practices. Evaluate individual BMad practices in a future pilot if a free model is available for both sides of the comparison. The current decision is based on interface comparison and the MCP Lab fixture, with no BMad runtime installed.
