"""Read-only, integrity-checked access to the pinned Superpowers skill bundle."""
from __future__ import annotations

import hashlib
import os
import re
import stat
from pathlib import Path, PurePosixPath
from typing import Any

from mcp_lab.components import load_manifest

_MAX_SKILL_BYTES = 64 * 1024
_SKILL_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")


class SuperpowersSkillError(RuntimeError):
    """The pinned Superpowers skill bundle is missing or failed integrity checks."""


def _pins() -> tuple[str, str, list[dict[str, Any]]]:
    manifest = load_manifest()
    component = next((item for item in manifest["components"] if item["id"] == "superpowers"), None)
    if not isinstance(component, dict):
        raise SuperpowersSkillError("Superpowers is missing from the validated component manifest")
    version = component.get("version")
    commit = component.get("commit")
    skills = component.get("skills")
    if (
        not isinstance(version, str)
        or not version
        or not isinstance(commit, str)
        or not re.fullmatch(r"[0-9a-f]{40}", commit)
        or not isinstance(skills, list)
        or not skills
    ):
        raise SuperpowersSkillError("Superpowers skill pins are invalid")
    seen: set[str] = set()
    for item in skills:
        if not isinstance(item, dict):
            raise SuperpowersSkillError("invalid Superpowers skill entry")
        skill_id = item.get("id")
        path = item.get("path")
        blob_sha = item.get("blob_sha")
        if (
            not isinstance(skill_id, str)
            or not _SKILL_ID.fullmatch(skill_id)
            or skill_id in seen
            or path != f"_vendor/superpowers/skills/{skill_id}/SKILL.md"
            or not isinstance(blob_sha, str)
            or not re.fullmatch(r"[0-9a-f]{40}", blob_sha)
        ):
            raise SuperpowersSkillError("invalid or duplicate Superpowers skill pin")
        seen.add(skill_id)
    return version, commit, skills


def _read_pinned_file(path_value: str, expected_blob_sha: str) -> tuple[str, int]:
    relative = PurePosixPath(path_value)
    if (
        relative.is_absolute()
        or not relative.parts
        or any(part in {"", ".", ".."} for part in relative.parts)
        or str(relative) != path_value
        or not re.fullmatch(r"[0-9a-f]{40}", expected_blob_sha)
    ):
        raise SuperpowersSkillError("unsafe Superpowers package path or blob pin")
    package_root = Path(__file__).resolve().parent
    directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        current_fd = os.open(package_root, directory_flags)
    except OSError as exc:
        raise SuperpowersSkillError("Superpowers package root is not a real directory") from exc
    try:
        for part in relative.parts[:-1]:
            try:
                next_fd = os.open(part, directory_flags, dir_fd=current_fd)
            except OSError as exc:
                raise SuperpowersSkillError("pinned Superpowers skill path contains a symlink or missing directory") from exc
            os.close(current_fd)
            current_fd = next_fd
        try:
            fd = os.open(
                relative.parts[-1],
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0),
                dir_fd=current_fd,
            )
        except OSError as exc:
            raise SuperpowersSkillError("pinned Superpowers skill file is a symlink or cannot be opened safely") from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > _MAX_SKILL_BYTES:
                raise SuperpowersSkillError("pinned Superpowers skill must be a bounded single-link regular file")
            chunks = []
            total = 0
            while True:
                chunk = os.read(fd, min(16 * 1024, _MAX_SKILL_BYTES + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > _MAX_SKILL_BYTES:
                    raise SuperpowersSkillError("pinned Superpowers skill exceeds the 64 KiB limit")
            data = b"".join(chunks)
        finally:
            os.close(fd)
    finally:
        os.close(current_fd)
    git_blob_sha = hashlib.sha1(
        b"blob " + str(len(data)).encode("ascii") + b"\0" + data
    ).hexdigest()
    if git_blob_sha != expected_blob_sha:
        raise SuperpowersSkillError("pinned Superpowers skill content does not match its upstream Git blob SHA")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SuperpowersSkillError("pinned Superpowers skill is not UTF-8 text") from exc
    return content, len(data)


def list_skills() -> dict[str, Any]:
    """List only skills explicitly pinned in the validated component manifest."""
    version, commit, skills = _pins()
    result = []
    for item in skills:
        if not isinstance(item, dict):
            raise SuperpowersSkillError("invalid Superpowers skill entry")
        skill_id = item.get("id")
        path = item.get("path")
        blob_sha = item.get("blob_sha")
        if (
            not isinstance(skill_id, str)
            or not _SKILL_ID.fullmatch(skill_id)
            or not isinstance(path, str)
            or not isinstance(blob_sha, str)
            or not re.fullmatch(r"[0-9a-f]{40}", blob_sha)
        ):
            raise SuperpowersSkillError("invalid Superpowers skill pin")
        content, size = _read_pinned_file(path, blob_sha)
        frontmatter = content.split("---", 2)[1] if content.startswith("---\n") and content.count("---") >= 2 else ""
        match = re.search(r"(?m)^description:\s*(.+)$", frontmatter)
        heading = next((line.strip().lstrip("# ").strip() for line in content.splitlines() if line.startswith("# ")), "")
        summary = (match.group(1).strip().strip("\"'") if match else heading)[:160]
        result.append({
            "id": skill_id,
            "version": version,
            "commit": commit,
            "blob_sha": blob_sha,
            "size_bytes": size,
            "summary": summary,
        })
    return {"version": version, "commit": commit, "skills": result}


def read_skill(skill_id: str) -> dict[str, Any]:
    """Return one verified upstream skill document as inert UTF-8 instructions."""
    if not isinstance(skill_id, str) or not _SKILL_ID.fullmatch(skill_id):
        raise SuperpowersSkillError("invalid Superpowers skill ID")
    version, commit, skills = _pins()
    selected = next((item for item in skills if item.get("id") == skill_id), None)
    if not isinstance(selected, dict):
        raise SuperpowersSkillError("Superpowers skill is not in the pinned allowlist")
    path = selected.get("path")
    blob_sha = selected.get("blob_sha")
    if not isinstance(path, str) or not isinstance(blob_sha, str):
        raise SuperpowersSkillError("invalid Superpowers skill pin")
    content, size = _read_pinned_file(path, blob_sha)
    return {
        "id": skill_id,
        "version": version,
        "commit": commit,
        "blob_sha": blob_sha,
        "size_bytes": size,
        "content": content,
        "executable": False,
    }
