# Optional native container isolation

The default Compose deployment retains Docker's standard system-path masks and
security policy. On Linux hosts that require nested private proc mounts, operators
may explicitly select `deploy/compose.native-isolation.yaml` alongside the normal
Compose files after qualification.

## Security considerations

The override applies only to Core. It keeps the read-only root, no network,
dropped capabilities and no-new-privileges settings. Docker's system-path masks
are disabled for Core. The named AppArmor policy denies sensitive proc and sys
access and network access except Unix and netlink. The seccomp policy permits
namespace and mount operations needed by the bounded native adapters. These
permissions expand the kernel attack surface. Review the policy and host kernel
before enabling it. This profile is not a substitute for host hardening or a
security audit.

## Qualification and installation

On an isolated Linux test host with Docker, AppArmor and passwordless sudo for
the parser, run `scripts/ci/test-native-container-isolation.sh
--confirm-host-profile IMAGE` from the checkout. The script refuses to replace
an existing policy, loads the profile temporarily, runs synthetic Beads, Git and
OpenSpec checks without host mounts or network, then unloads the profile. It
requires explicit confirmation because loading a policy changes the host.

For production, obtain separate operator approval. Install the named policy
from the verified revision in the host AppArmor policy directory and load it
with the host's AppArmor parser. Ensure it loads on boot. Select the override
in the operator's Compose configuration. The seccomp path is resolved from the
base Compose project directory. Verify the resolved configuration before the
revision-bound rollout. Preserve the previous image and state snapshot, and
verify Core readiness, Broker health and native tool calls after rollout.

To roll back, restore the previous Compose configuration and image through the
operator update procedure. Unload the profile only after no containers use it,
and remove the installed policy if it is no longer needed.

The seccomp policy derives from Moby's default profile at
`8c7b0d245fcc96dcb12ded02e1c2a976933cda90`, with additional namespace and
mount rules. Its license is in `deploy/security/LICENSE.moby`.
