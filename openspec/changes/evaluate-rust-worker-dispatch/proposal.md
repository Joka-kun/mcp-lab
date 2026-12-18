# Evaluate the Rust worker dispatcher lifecycle

## Why

Before moving worker dispatch to Rust, verify the smallest useful contract in isolation: a stop request closes admission, already reserved work drains, and its outcomes determine the coordinator's exit status. Stale completions must not release a current reservation.

## What changes

Add a standalone, dependency-free library experiment and a deterministic in-memory test harness. It accepts run identities that a caller has already selected and authorized. It does not choose, launch or persist work. The canonical Python worker, Broker, resource policy, SQLite, Beads and deployment remain unchanged.

## Check-receipt extension

Test the coordinator decision between accepting a pre-authorized check and
releasing its reservation. Distinguish a launch refusal, an uncertain response,
a cancellation acknowledgment and a finished check. Exercise real disposable
Python BrokerService responses with only the Docker boundary simulated. Keep the
library dependency-free and do not route production traffic to this experiment.
