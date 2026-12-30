"""Versioned risk-routing thresholds loaded from `policies/thresholds/<version>.yaml`."""

from __future__ import annotations

import math
from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.config import PROJECT_ROOT


class ThresholdConfigError(ValueError):
    """Raised when threshold configuration is missing or invalid."""


class RiskBand(StrEnum):
    """Routing band for a model risk score."""

    NORMAL = "normal"
    MONITORING = "monitoring"
    INVESTIGATION = "investigation"


class ThresholdConfig(BaseModel):
    """Bounded, ordered risk thresholds for a single version."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str
    status: str
    description: str = ""
    low_max: float = Field(ge=0.0, le=1.0)
    investigation_min: float = Field(ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_order(self) -> ThresholdConfig:
        if self.low_max > self.investigation_min:
            raise ValueError("low_max must be less than or equal to investigation_min")
        return self


def load_thresholds(version: str, root: Path = PROJECT_ROOT) -> ThresholdConfig:
    """Load and validate `policies/thresholds/<version>.yaml`."""
    path = root / "policies" / "thresholds" / f"{version}.yaml"
    if not path.is_file():
        raise ThresholdConfigError(f"threshold config not found: {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ThresholdConfigError(f"invalid YAML in {path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise ThresholdConfigError(f"threshold config must be a mapping: {path}")
    try:
        return ThresholdConfig.model_validate(raw)
    except Exception as exc:
        raise ThresholdConfigError(f"invalid threshold config {path}: {exc}") from exc


def route_score(config: ThresholdConfig, score: float) -> RiskBand:
    """Map a risk score in [0, 1] to a routing band.

    Below `low_max`: normal processing; below `investigation_min`: monitoring /
    manual sampling; at or above `investigation_min`: investigation queue.
    """
    if not math.isfinite(score) or not 0.0 <= score <= 1.0:
        raise ValueError(f"risk score must be finite and in [0, 1], got {score!r}")
    if score < config.low_max:
        return RiskBand.NORMAL
    if score < config.investigation_min:
        return RiskBand.MONITORING
    return RiskBand.INVESTIGATION
