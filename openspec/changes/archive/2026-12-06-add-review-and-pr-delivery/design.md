# Design

Reconstruct the verified tree in a fresh detached clone. Run the operator-selected reviewer process with the request and patch and without implementation logs. A reviewer returns an approval or a request for changes. Bind its verdict to the verified Git tree. A new candidate clears the prior verdict.

Publish only with explicit confirmation, a verified tree and an approval for that tree. Use an explicit `owner/repo` and derive the branch and commit from the destination, exact base revision and approved tree. Persist the destination and generated commit before making remote changes. Reuse an existing matching branch or PR during retries and across matching runs. Never replace a mismatched branch. Keep publication credentials in the GitHub adapter's child-process environment and out of local review and verification processes. Release disposable checkouts after each operation.
