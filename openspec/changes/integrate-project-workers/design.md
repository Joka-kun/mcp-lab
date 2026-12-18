## Context

Base 4c29d295b. The live observer has no write authority. The operator can read v12 receipts.

## Goals / Non-Goals

Combine two to eight approved runs into a new candidate. Preserve source evidence and the checkout. Publication, closing tasks and automatic approval stay separate.

## Decisions

Scope selection by registered workspace, project binding and current HEAD. Use consistent SQLite reads and private patch files. Replay each patch independently and compare its tree with its review. Merge full-index diffs in a private Git index, deduplicate identical trees and verify the combined diff by replay. Recheck HEAD. Return provenance and a digest. Refuse ambiguous or incomplete batches.

## Risks / Trade-offs

Conflicts require a new candidate. A clean merge can change behavior, so new tests and independent review remain mandatory.

## Automation

Run an unprivileged integration loop in Compose with read-only state, project access and a separate private proposal volume. Wait for compatible receipts, isolate failures, revoke stale proposals, and replace the current proposal atomically. No Docker socket or network access.
