# Deployment

MCP Lab will use distinct development, qualification and production environments.

- **Development:** local implementation and disposable state.
- **Qualification:** isolated candidates, representative integration contracts and recovery drills.
- **Production:** explicitly promoted versions with backups, health checks and a tested rollback target.

This repository is at the foundation stage. It does not yet contain a production deployment definition or an application service image.

Before enabling deployment automation, define service and trust boundaries, secret injection, immutable base images, health checks, persistent-volume ownership, backups, restore tests and explicit production approval.

CI is validation-only and must not deploy or mutate live services or network infrastructure.
