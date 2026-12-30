from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.core.config import Settings
from app.core.enums import Role
from app.core.security import AuthError, create_access_token, decode_access_token

SETTINGS = Settings(_env_file=None)


def test_token_roundtrip_carries_subject_and_role():
    token = create_access_token("alice", Role.INVESTIGATOR, settings=SETTINGS)
    principal = decode_access_token(token, settings=SETTINGS)
    assert principal.subject == "alice"
    assert principal.role is Role.INVESTIGATOR


def test_empty_subject_is_rejected():
    with pytest.raises(ValueError):
        create_access_token("", Role.ADMIN, settings=SETTINGS)


def test_expired_token_raises_auth_error():
    token = create_access_token(
        "alice", Role.INVESTIGATOR, expires_minutes=-1, settings=SETTINGS
    )
    with pytest.raises(AuthError, match="expired"):
        decode_access_token(token, settings=SETTINGS)


def test_tampered_token_raises_auth_error():
    token = create_access_token("alice", Role.ADMIN, settings=SETTINGS)
    with pytest.raises(AuthError, match="invalid token"):
        decode_access_token(token + "tampered", settings=SETTINGS)


def test_token_signed_with_wrong_secret_is_rejected():
    other = Settings(_env_file=None, jwt_secret="different-secret-at-least-32-bytes-long")
    token = create_access_token("alice", Role.ADMIN, settings=other)
    with pytest.raises(AuthError):
        decode_access_token(token, settings=SETTINGS)


def test_unknown_role_in_token_is_rejected():
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "sub": "alice",
            "role": "superuser",
            "type": "access",
            "iat": now,
            "exp": now + timedelta(minutes=5),
        },
        SETTINGS.jwt_secret,
        algorithm=SETTINGS.jwt_algorithm,
    )
    with pytest.raises(AuthError, match="role"):
        decode_access_token(token, settings=SETTINGS)


def test_token_missing_required_claims_is_rejected():
    token = jwt.encode(
        {"sub": "alice", "exp": datetime.now(UTC) + timedelta(minutes=5)},
        SETTINGS.jwt_secret,
        algorithm=SETTINGS.jwt_algorithm,
    )
    with pytest.raises(AuthError):
        decode_access_token(token, settings=SETTINGS)
