# Attach arbitrary Git projects

GitHub issue #174.

## What changes

Add explicit local, GitHub and hybrid attachments. Existing workspace IDs remain usable. GitHub inspection is a separate read operation; attaching never changes the source repository.

## Capabilities

### New capabilities

- `project-connections`: register and inspect explicitly attached projects.

### Modified capabilities

None.
