# Tasks

- [ ] Resolve claims from registered project/workspace matches; keep zero-match claims standalone, require uniqueness for inference, and reject mismatched explicit project IDs before ownership mutation.
- [ ] Make reclaim preserve existing run bindings and profile resource memory while refreshing only ownership state.
- [ ] Add read-only `dev_context` with `project_id` and safe bounded handoff fields; omit attempt tokens, files/paths, and raw logs.
- [ ] Route native-model and external Sky patch submissions through the same MCP Lab verification/review pipeline.
- [ ] Parse and validate optional positive-integer `memory_bytes` from operator-owned profiles and pass it to `start_run`; add no model-facing limit input.
- [ ] Set mini-PC `python-unit` memory to 1536 MiB; retain Broker caps.
- [ ] Produce a bounded, useful failure summary rather than only truncating the first 512 characters; do not expose raw new logs.
- [ ] Keep standalone runs functional and use the existing project registry only.
- [ ] Add tests for unique/zero/ambiguous/mismatched project resolution and ownership non-mutation on rejection; reclaim binding/memory preservation; context safety and read-only access; identical patch flow; profile validation/forwarding and absent model limit; bounded failure summaries without log leakage; standalone behavior and unchanged registry/Broker limits.
- [ ] Run targeted tests and the acceptance suite.

Base `2435c04411e5c23b2a42dfcd2eca00af91b55e6337e58cc8c86ea356e54a8e4a`. Beads `mcplab-284c047e3171ef75`. Verify with python-unit and independent review.
