# Proposal: Rebase an unpublished Beads candidate

## Why

With one workflow run per Bead, a changed Git HEAD can strand an unpublished candidate on its original revision. Retrying its saved inputs on that old revision does not recover the task.

## What changes

Add an explicit, full-access operation for the current lease holder to requeue the exact saved candidate on the observed descendant HEAD, without replacing the Bead or run. Do not copy any approval to the new revision. Unavailable proof, changed candidate paths, publication, cancellation and exhausted attempts are refusals.

## Impact

The operation reuses existing Git isolation, state transactions, worker admission and review. It does not merge, publish, close a task or deploy. A replacement patch or reopening cancelled work is outside this change.
