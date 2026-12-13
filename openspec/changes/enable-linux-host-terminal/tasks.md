## 1. Linux host access

- [x] 1.1 Qualify two Linux accounts and the pinned SSH path using private test sockets.
- [x] 1.2 Replace per-command configuration with user-account access, bounded execution, directory, cancellation and terminal I/O.
- [x] 1.3 Bind sudo approval to exact requests and test legacy and modern MCP, decline, missing support and profile ceilings.
- [x] 1.4 Document the product decisions, architecture, enablement, rollback and handoff.
- [x] 1.5 Verify portable configuration, Unicode device selection, multiple SSH forwards and explicit Compose project selection.

## 2. Verification and rollout

- [x] 2.1 Verify the selected accounts with harmless file, directory, disk and shortcut probes.
- [x] 2.2 Pass strict OpenSpec, python-unit and independent review, then inspect the publication preview.
- [x] 2.3 Publish after confirmation, verify the three surfaces, and record rollout evidence.
- [x] 2.4 Collect the owner's separate ChatGPT acceptance after Codex checks.

Base `60edd118cc63d79eeabe5ef600d1dab1f10f44d854583a50cdcbd4f810dff598`. See Beads `mcplab-c417d8462d8cd9d3` and `mcplab-a08d797f3381a3ca`. The published change used run `691eb7524c4144ca8dfcedc401b70264` and passed python-unit. An earlier candidate encountered a failure starting sixteen independent clients. The revised candidate passed six isolated sixteen-client runs. See docs/performance.md. The completed verification and rollout are recorded below.

[PR 197](https://github.com/Joka-kun/mcp-lab/pull/197) verified tree 4692c74f567edf4e18908c3005194493fc287f2d16b3de8cc88339e0c97130c9, 866 tests with 12 skipped. Owner confirmed host discovery, identity and disk access for both devices in ChatGPT after the official tunnel recovered. See ROADMAP.md for rollout evidence.

## 3. One-step device enrollment and real harness fixes

- [x] 3.1 Add, use and revoke a named SSH device from a full MCP connection, with no persistent changes to the remote host.
- [x] 3.2 Verify user consent with actual Codex elicitation, including decline, OS refusal and restricted profiles.
- [x] 3.3 Test portable startup from outside the checkout and preserve the tunnel connection after deployment.
- [x] 3.4 Verify native Beads dependency retries and GitHub receipt case handling observed in the first rollout.
- [ ] 3.5 Run strict validation, the full Worker suite, review, publication preview and confirmed rollout.

Follow-up base df95eb4ab96aa6852b2ed9dc76367d0cf3532e708a2a3f0970683114cde10122. Beads mcplab-a08d797f3381a3ca.

Run `51f17b019ce74aa8beb9f5155ccd80c9`. 121 targeted tests with native Beads and 16 Compose selection and rollback tests passed in isolation. Real Codex tested both users and the OS password refusal. An isolated deployment-account SSH registry tested adding, running commands and removing an alias. Post-deployment verification remains part of 3.5.

Run `76476507008247db81725096d85fbdad` (Beads `mcplab-d51ede15b678940c`) continues verification after the full suite left 34 Broker threads waiting in accept. Verify listener shutdown, active request completion and all sixteen simultaneous clients under the unchanged 64-task limit.
