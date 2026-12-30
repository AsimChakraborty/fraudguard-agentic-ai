import json
import logging
from pathlib import Path

from app.core.config import Settings, get_settings
from app.core.logging import JsonFormatter, configure_logging, correlation_id, get_logger
from scripts.seed_synthetic import (
    generate_customers,
    generate_merchants,
    generate_transactions,
    write_synthetic_dataset,
)

FR01_FIELDS = {
    "transaction_id",
    "customer_id",
    "amount",
    "currency",
    "transaction_timestamp",
    "merchant_id",
    "merchant_category",
    "payment_channel",
    "country",
    "device_id",
}


def test_settings_defaults_and_model_artifact_path():
    settings = Settings(_env_file=None)
    assert settings.app_env in {"development", "test"}
    assert settings.model_artifact_path.endswith(".joblib")
    assert settings.model_artifact_full_path.name == "LightGBM_gridsearch_model.joblib"
    assert settings.groq_model


def test_model_artifact_exists(project_root: Path):
    settings = Settings(_env_file=None)
    assert (project_root / settings.model_artifact_path).is_file()


def test_get_settings_is_cached():
    assert get_settings() is get_settings()


def test_json_formatter_emits_structured_log_with_correlation_id():
    token = correlation_id.set("corr-123")
    try:
        record = logging.LogRecord(
            name="fraudguard.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="hello",
            args=(),
            exc_info=None,
        )
        payload = json.loads(JsonFormatter().format(record))
    finally:
        correlation_id.reset(token)

    assert payload["message"] == "hello"
    assert payload["level"] == "INFO"
    assert payload["correlation_id"] == "corr-123"
    assert "timestamp" in payload


def test_configure_logging_sets_level():
    configure_logging("DEBUG", log_to_file=False)
    logger = get_logger("fraudguard.test")
    assert logging.getLogger().level == logging.DEBUG
    assert logger.name == "fraudguard.test"


def test_configure_logging_writes_rotating_json_and_error_logs(tmp_path: Path):
    configure_logging("INFO", log_dir=tmp_path, log_filename="api.log")
    logger = get_logger("fraudguard.logtest")
    logger.info("request handled", extra={"route": "/health"})
    logger.error("boom happened", extra={"code": "E_TEST"})

    app_log = tmp_path / "api.log"
    err_log = tmp_path / "error.log"
    assert app_log.is_file()
    assert err_log.is_file()

    app_lines = [json.loads(line) for line in app_log.read_text(encoding="utf-8").splitlines()]
    err_lines = [json.loads(line) for line in err_log.read_text(encoding="utf-8").splitlines()]

    assert any(
        entry["message"] == "request handled" and entry["route"] == "/health"
        for entry in app_lines
    )
    assert any(entry["message"] == "boom happened" for entry in app_lines)
    assert len(err_lines) == 1
    assert err_lines[0]["level"] == "ERROR"
    assert err_lines[0]["message"] == "boom happened"

    # Release file handles on Windows before tmp_path cleanup
    configure_logging("INFO", log_to_file=False)


def test_logs_dir_has_gitkeep_and_is_gitignored(project_root: Path):
    assert (project_root / "logs" / ".gitkeep").is_file()
    gitignore = (project_root / ".gitignore").read_text(encoding="utf-8")
    assert "logs/*" in gitignore
    assert "!logs/.gitkeep" in gitignore


def test_synthetic_customers_and_merchants_are_deterministic():
    assert generate_customers(5) == generate_customers(5)
    assert generate_merchants(5) == generate_merchants(5)
    assert all(c["synthetic"] is True for c in generate_customers(5))
    assert all(m["synthetic"] is True for m in generate_merchants(5))


def test_synthetic_transactions_have_all_fr01_fields_and_are_deterministic():
    first = generate_transactions(10, seed=7)
    second = generate_transactions(10, seed=7)
    assert first == second
    assert len(first) == 10
    for txn in first:
        assert FR01_FIELDS.issubset(txn.keys())
        assert txn["amount"] > 0
        assert txn["transaction_id"].startswith("txn_demo_")
        assert txn["transaction_timestamp"].endswith("Z")


def test_write_synthetic_dataset(tmp_path: Path):
    paths = write_synthetic_dataset(tmp_path, customers=3, merchants=2, transactions=4)
    assert set(paths) == {"customers", "merchants", "transactions"}
    for path in paths.values():
        assert path.is_file()
    transactions = json.loads(paths["transactions"].read_text(encoding="utf-8"))
    assert len(transactions) == 4
