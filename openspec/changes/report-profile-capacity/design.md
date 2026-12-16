Base: `a9edbda82a8d8e21fd1f648b71cb4f972384865375fae1bb4032ed0f3e919ba2`.

Validate the registered workspace and operator profile configuration without
reading repository files. Sample host resources and Broker health once per
call. Compare each profile in isolation, using the existing dispatch budget
parser for remaining Worker and PID slots. The CPU report is a quota, not an
idle measurement; account for reserved CPU only on the host side. Never
subtract reservations from the Broker's remaining budgets again.

Report aggregate resource ceilings, not promises: the coordinator's private
staging ledger and per-container admission checks are not a part of health.
Never reuse an earlier sample, assume a missing dimension is unlimited, or
substitute the standard Worker count for a profile estimate.
