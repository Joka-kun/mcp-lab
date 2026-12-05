# Design

Reuse the workspace registry for filesystem identity. Add one project binding table with unique optional workspace and GitHub identities. Apply its schema migration in a transaction. Local and GitHub bindings may become hybrid when both identities are supplied and the chosen Git remote matches; separate existing identities require an explicit resolution.

Validate local roots using bounded Git commands. Hybrid inspection checks the selected remote locally, without contacting GitHub. GitHub reads are explicit, bounded and served by the same authenticated transport as draft PR delivery. Pass a project ID into the existing local workflow only when it has a local root. Never store credentials or copies of remote tasks.
