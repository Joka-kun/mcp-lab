# Design

The optional Core override selects a named AppArmor profile, a pinned seccomp policy and Docker system-path handling needed for nested private proc mounts. The Core retains network_mode none, cap_drop ALL, no-new-privileges and a read-only root. The host must explicitly load the named policy before use. Native adapters retain their existing bounded Bubblewrap arguments.

The seccomp policy derives from a pinned Moby profile with namespace flags and mount syscalls added for nested user namespaces. AppArmor denies sensitive proc and sys access. Enabling systempaths changes Docker's built-in masks, so host qualification and a separate production approval are required. No host paths or accounts are built into the override.
