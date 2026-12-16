# Design: Rebase an unpublished Beads candidate

Base revision: `f1126de0b07b10fe52c36075ce5b4381ec16cfcc513f543010ac5a5693bfc83c`.

The owner supplies the exact old base, observed workspace HEAD, checkpoint revision and candidate digest. Under the established run lock, check the native owner and the original test profile and specification binding. Replay the saved input on its base (enforcing the old verified receipt when it exists). Require a forward history and unchanged source entries at every affected path. Reject already-present content instead of creating empty verification. Replay exactly the same bytes on the new base in disposable Git storage and derive the proposed tree without executing candidate code.

Requeue the existing run in one state transaction. Preserve historical attempts, their bases, the original approval as historical evidence, and the exact source digest. A bound pending verification survives temporary admission refusals and must reproduce the proposed tree. If HEAD moves again, refuse rather than present that result as current. Existing profile/resource admission and exact-tree review remain mandatory.

No new store, external write, mutable workspace state, silent conflict resolution or new retry allotment. A user must authorize any later publication or production rollout separately.
