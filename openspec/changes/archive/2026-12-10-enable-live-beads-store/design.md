## Design

Base `85c3d1a1`. The deployment host Compose override binds the three exact project-local paths that require writes. Configuration and source remain readable through the catalog bind. Each writable bind refuses to create a missing source. Use a scoped ACL for UID 65532 and retain concurrency gates with the host task owner. Validate the candidate with a disposable embedded Dolt database first.

Cross-owner ACLs fail after Dolt replaces its manifest with an owner-only file. An ID-mapped bind presents host UID/GID 1000 as 65532 to Core and stores native writes under UID/GID 1000. Use a fixed deployment host systemd unit ordered before Docker. The full database directory and the two gate files are writable. The projected Beads metadata is read-only. Source paths and rollback data remain under their existing owners.
