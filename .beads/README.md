# MCP Lab engineering backlog

This repository ships the Beads configuration and a five-task bootstrap snapshot.
The live task state resides in the local Dolt store. Initialize the designated
engineering checkout using `bash scripts/init-beads.sh` after installing the
pinned Beads component. Use `bd ready` there to see ready tasks.

The bootstrap snapshot is imported on first initialization. Repeating setup
preserves the current task store. Use one designated writable store for the
engineering team and qualify a shared Dolt remote before coordinating writes
across machines. SQLite owns workflow attempts and execution history.
