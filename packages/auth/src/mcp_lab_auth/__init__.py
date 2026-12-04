"""MCP Lab authorization primitives."""
from .policy import AuthorizationResult, Decision, PermissionPolicy, Principal

__all__ = ["AuthorizationResult", "Decision", "PermissionPolicy", "Principal"]
