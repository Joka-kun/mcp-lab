## Design

Base `85c3d1a1`. The mini-PC Compose override binds the three exact project-local paths that require writes. Configuration and source remain readable through the catalog bind. Each writable bind refuses to create a missing source. Use a scoped ACL for UID 65532 and retain concurrency gates with the host task owner. Validate the candidate with a disposable embedded Dolt database first.
