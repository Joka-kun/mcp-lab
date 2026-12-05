"""Validate MCP Lab's pinned, agent-side Superpowers integration."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

REQUIRED_SKILLS = (
    "using-superpowers",
    "brainstorming",
    "test-driven-development",
    "systematic-debugging",
    "verification-before-completion",
    "writing-plans",
    "using-git-worktrees",
    "subagent-driven-development",
    "requesting-code-review",
    "finishing-a-development-branch",
)


class SuperpowersValidationError(ValueError):
    """Raised when the marketplace or pinned upstream plugin is inconsistent."""


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SuperpowersValidationError(f"cannot read {label}: {path}") from exc
    if not isinstance(value, dict):
        raise SuperpowersValidationError(f"{label} must be a JSON object")
    return value


def validate_marketplace(repository_root: Path, component: dict[str, Any]) -> dict[str, str]:
    """Require one explicit, non-auto-installed marketplace entry pinned by commit."""
    marketplace = _read_json(
        repository_root / ".agents" / "plugins" / "marketplace.json",
        "Codex plugin marketplace",
    )
    if marketplace.get("name") != "mcp-lab-developer":
        raise SuperpowersValidationError("marketplace name must be mcp-lab-developer")

    plugins = marketplace.get("plugins")
    if not isinstance(plugins, list):
        raise SuperpowersValidationError("marketplace plugins must be an array")
    matches = [item for item in plugins if isinstance(item, dict) and item.get("name") == "superpowers"]
    if len(matches) != 1:
        raise SuperpowersValidationError("marketplace must contain exactly one Superpowers entry")

    entry = matches[0]
    source = entry.get("source")
    if not isinstance(source, dict):
        raise SuperpowersValidationError("Superpowers source must be an object")
    expected_source = {
        "source": "url",
        "url": component.get("repository"),
        "sha": component.get("commit"),
    }
    if source != expected_source:
        raise SuperpowersValidationError("marketplace source must pin the exact upstream repository commit")

    policy = entry.get("policy")
    if not isinstance(policy, dict):
        raise SuperpowersValidationError("Superpowers installation policy is required")
    if policy.get("installation") != "AVAILABLE":
        raise SuperpowersValidationError("Superpowers must remain opt-in (AVAILABLE), never auto-installed")
    if policy.get("authentication") != "ON_INSTALL":
        raise SuperpowersValidationError("Superpowers authentication policy must be ON_INSTALL")
    if entry.get("category") != "Developer Tools":
        raise SuperpowersValidationError("Superpowers marketplace category must be Developer Tools")

    return {
        "marketplace": marketplace["name"],
        "plugin": entry["name"],
        "version": str(component["version"]),
        "commit": str(component["commit"]),
        "installation": str(policy["installation"]),
    }


def validate_checkout(
    upstream_root: Path,
    component: dict[str, Any],
    actual_commit: str,
) -> dict[str, Any]:
    """Verify the checked-out upstream plugin manifest and mandatory skill files."""
    root = upstream_root.resolve()
    expected_commit = component.get("commit")
    if actual_commit != expected_commit:
        raise SuperpowersValidationError("upstream checkout does not match the pinned Git commit")

    manifest = _read_json(root / ".codex-plugin" / "plugin.json", "upstream Codex plugin manifest")
    if manifest.get("name") != "superpowers":
        raise SuperpowersValidationError("upstream Codex plugin name mismatch")
    if manifest.get("version") != component.get("version"):
        raise SuperpowersValidationError("upstream Codex plugin version does not match the component lock")
    if manifest.get("skills") != "./skills/":
        raise SuperpowersValidationError("upstream plugin must expose its native ./skills/ directory")

    skills_entry = root / "skills"
    if skills_entry.is_symlink():
        raise SuperpowersValidationError("upstream skills directory must not be a symlink")
    skills_root = skills_entry.resolve()
    if not skills_root.is_relative_to(root) or not skills_root.is_dir():
        raise SuperpowersValidationError("upstream skills directory is missing or escapes the plugin root")

    for skill_name in REQUIRED_SKILLS:
        skill_directory = skills_root / skill_name
        if skill_directory.is_symlink():
            raise SuperpowersValidationError(f"upstream skill directory must not be a symlink: {skill_name}")
        try:
            resolved_directory = skill_directory.resolve(strict=True)
        except OSError as exc:
            raise SuperpowersValidationError(f"required upstream skill directory is missing: {skill_name}") from exc
        if not resolved_directory.is_relative_to(skills_root) or not resolved_directory.is_dir():
            raise SuperpowersValidationError(f"required upstream skill directory escapes the checkout: {skill_name}")
        skill_file = resolved_directory / "SKILL.md"
        if skill_file.is_symlink() or not skill_file.is_file():
            raise SuperpowersValidationError(f"required upstream skill is missing: {skill_name}")
        content = skill_file.read_text(encoding="utf-8")
        if not content.startswith("---\n"):
            raise SuperpowersValidationError(f"{skill_name}/SKILL.md has no YAML frontmatter")
        end = content.find("\n---", 4)
        if end < 0:
            raise SuperpowersValidationError(f"{skill_name}/SKILL.md has unterminated frontmatter")
        frontmatter = content[4:end]
        match = re.search(r"^name:\s*([a-z0-9-]+)\s*$", frontmatter, re.MULTILINE)
        if not match or match.group(1) != skill_name:
            raise SuperpowersValidationError(f"{skill_name}/SKILL.md frontmatter name mismatch")

    license_file = root / "LICENSE"
    if license_file.is_symlink() or not license_file.is_file():
        raise SuperpowersValidationError("upstream MIT license file is missing")
    if "MIT License" not in license_file.read_text(encoding="utf-8")[:256]:
        raise SuperpowersValidationError("upstream license does not match the reviewed MIT pin")

    return {
        "version": str(manifest["version"]),
        "commit": actual_commit,
        "skills_verified": list(REQUIRED_SKILLS),
        "license": "MIT",
    }
