"""Shared domain enumerations used across schemas, services, and persistence."""

from enum import StrEnum


class Role(StrEnum):
    """Roles defined by the access-control model (spec §4)."""

    API_CLIENT = "api_client"
    INVESTIGATOR = "investigator"
    ADMIN = "admin"
    ML_ENGINEER = "ml_engineer"
    AUDITOR = "auditor"


class CaseStatus(StrEnum):
    """Investigation case lifecycle statuses (spec FR-07)."""

    PENDING_INVESTIGATION = "pending_investigation"
    INVESTIGATING = "investigating"
    PENDING_HUMAN_REVIEW = "pending_human_review"
    CONFIRMED_FRAUD = "confirmed_fraud"
    NOT_FRAUD = "not_fraud"
    INCONCLUSIVE = "inconclusive"
    ERROR = "error"


class PredictionStatus(StrEnum):
    """Processing status recorded alongside a stored prediction."""

    SCORED = "scored"
    FAILED = "failed"
