# Tasks

- [x] Resolve claims from registered project/workspace matches; keep zero-match claims standalone, require uniqueness for inference, and reject mismatched explicit project IDs before ownership mutation.
- [x] Make reclaim preserve existing run bindings and profile resource memory while refreshing only ownership state.
- [x] Add read-only `dev_context` with `project_id` and safe bounded handoff fields; omit attempt tokens, files/paths, and raw logs.
- [x] Route native-model and external Sky patch submissions through the same MCP Lab verification/review pipeline.
- [x] Parse and validate optional positive-integer `memory_bytes` from operator-owned profiles and pass it to `start_run`; add no model-facing limit input.
- [x] Set deployment host `python-unit` memory to 1536 MiB; retain Broker caps.
- [x] Produce a bounded, useful failure summary rather than only truncating the first 512 characters; do not expose raw new logs.
- [ ] Keep standalone runs functional and use the existing project registry only.
- [ ] Add tests for unique/zero/ambiguous/mismatched project resolution and ownership non-mutation on rejection; reclaim binding/memory preservation; context safety and read-only access; identical patch flow; profile validation/forwarding and absent model limit; bounded failure summaries without log leakage; standalone behavior and unchanged registry/Broker limits.
- [ ] Run targeted tests and the acceptance suite.

Base `2435c04411e5c23b2a42dfcd2eca00af91b55e6337e58cc8c86ea356e54a8e4a`. Beads `mcplab-284c047e3171ef75`. Verify with python-unit and independent review.

The project-selection and handoff slice passed Broker verification and independent review in run `d9639221992a4c8f8fc75307f45e4870` with tree `154071bb6c539085f0ed8c17b940fabc9c874f60aed86a2e4636f995121c9839`. CI and Gitleaks passed on main at `0140cb431bb40586204e0cd3e91eac9b7328864be57fa9f1e567c310103ce7e3`. A fresh production MCP session verified the deployed revision, Broker and the `python-unit` memory setting. [PR #195](https://github.com/Joka-kun/mcp-lab/pull/195)

[PR 196](https://github.com/Joka-kun/mcp-lab/pull/196) added bounded Worker summaries at `60edd118`. Follow-up run `51f17b019ce74aa8beb9f5155ccd80c9` verifies cross-client use at the base recorded in design.md.

- [x] Verify phase-aware handoff for fresh, busy, failed, reviewed, published and completed runs.
- [ ] Measure first and subsequent status calls, retaining full integrity checks.
- [ ] Validate the repaired proposal and requirements, run the Worker suite and inspect the reviewed preview.
- [ ] Qualify exact Docker hard-memory accounting and 64-worker production deployment. Isolated host Broker qualification: 64/64 verified and 64 concurrent containers; production rootless rollout remains pending.
- [ ] Qualify automatic resource-only admission above 64, SQLite connection closure, descriptor headroom and durable retry; isolated host test 96/96 PASS, production rootless and mixed load pending.
