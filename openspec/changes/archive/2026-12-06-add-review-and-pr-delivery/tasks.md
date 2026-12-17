## Implementation

- [x] Reuse isolated checkouts and add persisted reviewer verdicts.
- [x] Add confirmed, retry-safe GitHub draft PR delivery.
- [x] Verify and document both workflows.
- [x] Reconcile persisted delivery intents after a lost response using only GitHub reads, based on 91f5ef3f.

- [x] Reconcile a real GitHub draft after an injected response loss. Confirm one pull request at the recorded head and delete the approved private test repository. See [qualification results](../../../../ROADMAP.md#qualification).
