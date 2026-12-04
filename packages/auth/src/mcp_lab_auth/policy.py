"""Default-deny, exact-capability authorization primitives."""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Iterable

_PERMISSION = re.compile(r"^[a-z][a-z0-9-]*(?::[a-z][a-z0-9-]*){1,4}$")


class Decision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated subject with explicit, non-wildcard capability grants."""

    subject: str
    grants: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not isinstance(self.subject, str) or not self.subject.strip():
            raise ValueError("principal subject must be non-empty")
        normalized = frozenset(self.grants)
        for grant in normalized:
            if not isinstance(grant, str) or not _PERMISSION.fullmatch(grant):
                raise ValueError("grants must be explicit capabilities; wildcard grants are forbidden")
        object.__setattr__(self, "grants", normalized)


@dataclass(frozen=True, slots=True)
class AuthorizationResult:
    decision: Decision
    subject: str
    permission: str
    reason: str

    @property
    def allowed(self) -> bool:
        return self.decision is Decision.ALLOW


class PermissionPolicy:
    """Exact-match policy. No implicit roles, prefixes or wildcard expansion."""

    @staticmethod
    def authorize(principal: Principal, permission: str) -> AuthorizationResult:
        if not isinstance(principal, Principal):
            return AuthorizationResult(Decision.DENY, "unknown", str(permission), "invalid_principal")
        if not isinstance(permission, str) or not _PERMISSION.fullmatch(permission):
            return AuthorizationResult(Decision.DENY, principal.subject, str(permission), "invalid_permission")
        if permission not in principal.grants:
            return AuthorizationResult(Decision.DENY, principal.subject, permission, "missing_explicit_grant")
        return AuthorizationResult(Decision.ALLOW, principal.subject, permission, "exact_grant")
