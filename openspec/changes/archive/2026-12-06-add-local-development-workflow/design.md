# Design

Store one request record and one directory per attempt under the existing owner-only state directory. Use atomic records and one per-run lock. Keep the request independent of output and check status.

Use the registered workspace's Git root and capture its committed HEAD. Each verification attempt creates a detached local clone that has its own objects and no configured remote. An operator can either supply a unified Git patch or name a trusted executable that reads the request file and emits a patch. Verification runs the selected executable and arguments without a command shell. Process environment values are explicit. A checkout isolates Git state; it is not an operating-system sandbox.

The candidate is applied to the clone's index. Verify success against the exact index tree and tracked files. A successful result exposes the input patch and the evidence paths. Retain failed attempts for inspection and enforce a fixed attempt limit. Reopening an interrupted run may repeat its last saved candidate.
