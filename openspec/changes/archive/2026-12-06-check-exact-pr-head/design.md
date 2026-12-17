# Design

Read the saved delivery and resolve its pull request through the existing GitHub transport. Refuse to treat checks as current if the pull request revision differs or changes during inspection. Match explicit required check names, distinguish missing from pending and never translate missing evidence into a pass. The command performs no remote or local workflow mutation.
