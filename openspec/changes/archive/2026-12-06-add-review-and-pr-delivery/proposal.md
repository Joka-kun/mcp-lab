# Independent review and optional PR delivery

## What changes

- Add a separately selected local reviewer for a tested candidate.
- Add explicitly confirmed GitHub draft PR delivery.
- Persist review and delivery evidence in the existing workflow run.

## Capabilities

### New capabilities

- `review-and-pr-delivery`: bind independent review and optional draft PR delivery to the verified Git tree.

### Modified capabilities

None.

## Impact

Local workflows retain their existing completion point. GitHub delivery requires an authenticated `gh` installation and is loaded only for a publish request.
