## 1. Linux host access

- [x] 1.1 Qualify two Linux accounts and the pinned SSH path using private test sockets.
- [x] 1.2 Replace per-command configuration with user-account access, bounded execution, directory, cancellation and terminal I/O.
- [x] 1.3 Bind sudo approval to exact requests and test legacy and modern MCP, decline, missing support and profile ceilings.
- [x] 1.4 Document the product decisions, architecture, enablement, rollback and handoff.
- [x] 1.5 Verify portable configuration, Unicode device selection, multiple SSH forwards and explicit Compose project selection.

## 2. Verification and rollout

- [x] 2.1 Verify the selected accounts with harmless file, directory, disk and shortcut probes.
- [ ] 2.2 Pass strict OpenSpec, python-unit and independent review, then inspect the publication preview.
- [ ] 2.3 Publish after confirmation, verify the three surfaces, and record rollout evidence.
- [ ] 2.4 Collect the owner's separate ChatGPT acceptance after Codex checks.

Base `60edd118cc63d79eeabe5ef600d1dab1f10f44d854583a50cdcbd4f810dff598`. See Beads `mcplab-c417d8462d8cd9d3` and `mcplab-a08d797f3381a3ca`. The prototype used run `691eb7524c4144ca8dfcedc401b70264` and passed python-unit. It was superseded before publication. Review found a failure starting sixteen independent clients. The revised candidate passed six isolated sixteen-client runs. See docs/performance.md. The complete verification and review still run in the broker.
