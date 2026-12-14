## ADDED Requirements

### Requirement: Operator-configured language test profiles

MCP Lab MUST expose the three language profiles only when opted in, retain existing operator profile behavior, and use only operator-configured image IDs and fixed offline test argv.

#### Scenario: Run an opted-in language profile

- **WHEN** an operator opts in to the language overlay and configures all three exact worker-image SHA-256 IDs in `.env`
- **THEN** Compose and MCP Lab SHALL use each configured image ID with the profile's fixed installed Worker argv for an isolated offline test
- **AND** SHALL accept only a profile ID from the model, never model-supplied image or argv
- **AND** SHALL fail verification when the suite is empty or all tests are skipped
- **AND** SHALL preserve existing operator profiles, defaults, and all prior Broker image allowlist entries

#### Scenario: An image pin is missing or a profile collides

- **WHEN** a required pin is absent or not an exact ID, or a language profile would replace an existing profile
- **THEN** the configuration SHALL fail instead of silently falling back or replacing a profile
