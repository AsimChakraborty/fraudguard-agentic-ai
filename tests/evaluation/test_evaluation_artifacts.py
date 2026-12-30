from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[2]

REQUIRED_METRIC_COLUMNS = {
    "model",
    "precision",
    "recall",
    "f1",
    "pr_auc",
    "roc_auc",
    "true_negatives",
    "false_positives",
    "false_negatives",
    "true_positives",
    "fp_per_1000_alerts",
    "recall_at_capacity",
    "precision_at_capacity",
    "mean_latency_ms",
}


def test_existing_model_evaluation_results_are_present_and_well_formed():
    path = PROJECT_ROOT / "model" / "evaluation_results.csv"
    assert path.is_file()
    frame = pd.read_csv(path)
    assert len(frame) >= 1
    assert REQUIRED_METRIC_COLUMNS.issubset(frame.columns)
    row = frame.iloc[0]
    assert row["model"] == "LightGBM"
    for column in ("precision", "recall", "f1", "pr_auc", "roc_auc"):
        assert 0.0 <= float(row[column]) <= 1.0
