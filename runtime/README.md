# Canonical runtime

This placeholder preserves the Docker build context until reviewed source admission. The inactive stager writes `.migration/candidate-*`, not this directory. requirements.in records the 29 reviewed application pins; scripts/compile_runtime_lock.sh produces the universal hash lock with a checksum-pinned build-only uv binary. The generated lock is not yet committed or admitted to the runtime. See [migration and source admission](../docs/migration.md).
