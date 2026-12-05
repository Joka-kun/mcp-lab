# Repository developer profile

Keep configuration and a small first-run Beads snapshot in Git. Install pinned binaries through the existing checksum-verifying installer. Keep the writable Dolt store and component binaries out of Git. Initialize the designated engineering checkout with the native idempotent Beads import and qualify the agent-side skills separately. CI repeats the repository bootstrap in a disposable checkout.

The Docker build installs native tools in a separate cacheable layer. Runtime artifact lookup checks the bundled components before an existing mutable installation and verifies binaries for execution. The image copies only binaries and receipts. Build-time downloads and databases are excluded. The image retains the existing lightweight status and supports explicit full integrity checks through the component list.
