from pathlib import Path

import numpy as np
import pytest

from app.core.thresholds import (
    RiskBand,
    ThresholdConfig,
    ThresholdConfigError,
    load_thresholds,
    route_score,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_loads_v1_threshold_config():
    config = load_thresholds("v1")
    assert isinstance(config, ThresholdConfig)
    assert config.version == "v1"
    assert config.status == "placeholder_unvalidated"
    assert config.low_max == pytest.approx(0.30)
    assert config.investigation_min == pytest.approx(0.70)


def test_missing_threshold_version_raises():
    with pytest.raises(ThresholdConfigError, match="not found"):
        load_thresholds("does_not_exist")


def test_invalid_yaml_mapping_raises(tmp_path: Path):
    thresholds_dir = tmp_path / "policies" / "thresholds"
    thresholds_dir.mkdir(parents=True)
    (thresholds_dir / "bad.yaml").write_text("- not-a-mapping", encoding="utf-8")
    with pytest.raises(ThresholdConfigError, match="mapping"):
        load_thresholds("bad", root=tmp_path)


def test_invalid_threshold_ordering_rejected(tmp_path: Path):
    thresholds_dir = tmp_path / "policies" / "thresholds"
    thresholds_dir.mkdir(parents=True)
    (thresholds_dir / "bad.yaml").write_text(
        "version: bad\nstatus: test\nlow_max: 0.8\ninvestigation_min: 0.2\n",
        encoding="utf-8",
    )
    with pytest.raises(ThresholdConfigError, match="invalid threshold config"):
        load_thresholds("bad", root=tmp_path)


@pytest.mark.parametrize(
    ("score", "expected"),
    [
        (0.0, RiskBand.NORMAL),
        (0.2999, RiskBand.NORMAL),
        (0.30, RiskBand.MONITORING),
        (0.6999, RiskBand.MONITORING),
        (0.70, RiskBand.INVESTIGATION),
        (1.0, RiskBand.INVESTIGATION),
    ],
)
def test_route_score_bands_at_boundaries(score: float, expected: RiskBand):
    config = load_thresholds("v1")
    assert route_score(config, score) is expected


@pytest.mark.parametrize("bad_score", [-0.01, 1.01, float("nan"), float("inf")])
def test_route_score_rejects_out_of_range(bad_score: float):
    config = load_thresholds("v1")
    with pytest.raises(ValueError, match="risk score"):
        route_score(config, bad_score)


def test_numpy_float_scores_route_correctly():
    config = load_thresholds("v1")
    assert route_score(config, np.float64(0.5)) is RiskBand.MONITORING
