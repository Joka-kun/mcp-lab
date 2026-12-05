# Local recovery design

Keep one coordinator and the legacy per-run lock for local review and delivery. Serialize run state and journal events in SQLite. Use attempt IDs to fence result acceptance. Keep artifacts on disk. Import legacy records on first access under a transaction. The optional local worker loop picks ready runs and retries interrupted work. An explicitly configured Docker image executes commands in an offline disposable container using only an isolated checkout and staged inputs.
