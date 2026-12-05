# Local recovery design

Keep one coordinator and the legacy per-run lock for local review and delivery. Serialize run state and journal events in SQLite. Use attempt IDs to fence result acceptance. Keep artifacts on disk. Import legacy records on first access under a transaction. The optional local worker loop picks ready runs and retries interrupted work. An explicitly configured Docker image executes commands in an offline disposable container using only an isolated checkout and staged inputs.

Index workspace request keys and pending Docker runs in SQLite so queue and submission lookups use indexes as completed history grows. The migration changes indexes without rewriting run payloads or artifact paths.

Docker workers keep their writable checkout and Git index in tmpfs. Existing Git objects are read through a Git alternate on the read-only staged checkout, avoiding a second copy of the object database.
