"""JWT authentication helpers and role-based authorization primitives."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

from app.core.config import Settings, get_settings
from app.core.enums import Role


class AuthError(Exception):
    """Raised when a bearer token is missing, malformed, expired, or invalid."""


@dataclass(frozen=True, slots=True)
class Principal:
    """Authenticated caller identity derived from a validated JWT."""

    subject: str
    role: Role


def create_access_token(
    subject: str,
    role: Role,
    *,
    expires_minutes: int | None = None,
    settings: Settings | None = None,
) -> str:
    """Create a signed access token carrying `sub` and `role` claims."""
    if not subject:
        raise ValueError("subject must not be empty")
    resolved = settings or get_settings()
    now = datetime.now(UTC)
    lifetime = (
        expires_minutes if expires_minutes is not None else resolved.access_token_expire_minutes
    )
    claims = {
        "sub": subject,
        "role": Role(role).value,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=lifetime),
    }
    return jwt.encode(claims, resolved.jwt_secret, algorithm=resolved.jwt_algorithm)


def decode_access_token(token: str, *, settings: Settings | None = None) -> Principal:
    """Validate a bearer token and return its principal.

    Raises:
        AuthError: If the token is invalid, expired, or carries an unknown role.
    """
    resolved = settings or get_settings()
    try:
        claims = jwt.decode(
            token,
            resolved.jwt_secret,
            algorithms=[resolved.jwt_algorithm],
            options={"require": ["sub", "role", "exp", "iat"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("token has expired") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError("invalid token") from exc

    subject = claims.get("sub")
    role_value = claims.get("role")
    if not isinstance(subject, str) or not subject:
        raise AuthError("token subject is invalid")
    try:
        role = Role(role_value)
    except ValueError as exc:
        raise AuthError("token role is invalid") from exc
    return Principal(subject=subject, role=role)
