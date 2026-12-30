"""Deterministic synthetic data generator for FraudGuard.

All identifiers and values are synthetic. No real customer, merchant, or
payment-card data is produced or required.
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

DEFAULT_SEED = 39
DEFAULT_CUSTOMERS = 20
DEFAULT_MERCHANTS = 15
DEFAULT_TRANSACTIONS = 50

MERCHANT_CATEGORIES = [
    "electronics",
    "groceries",
    "travel",
    "dining",
    "gambling",
    "digital_goods",
    "utilities",
    "clothing",
]
PAYMENT_CHANNELS = ["online", "pos", "atm", "wallet"]
COUNTRIES = ["US", "GB", "DE", "FR", "BD", "SG", "CA"]
CURRENCIES = ["USD", "EUR", "GBP", "BDT", "SGD", "CAD"]


def _utc_now() -> datetime:
    return datetime(2026, 1, 1, 8, 0, 0, tzinfo=UTC)


def generate_customers(n: int = DEFAULT_CUSTOMERS) -> list[dict[str, Any]]:
    """Generate `n` deterministic synthetic customer profiles."""
    return [
        {
            "customer_id": f"customer_demo_{i + 1:04d}",
            "home_country": COUNTRIES[i % len(COUNTRIES)],
            "risk_tier": ["low", "low", "medium", "high"][i % 4],
            "synthetic": True,
        }
        for i in range(n)
    ]


def generate_merchants(n: int = DEFAULT_MERCHANTS) -> list[dict[str, Any]]:
    """Generate `n` deterministic synthetic merchant profiles."""
    return [
        {
            "merchant_id": f"merchant_demo_{i + 1:04d}",
            "merchant_category": MERCHANT_CATEGORIES[i % len(MERCHANT_CATEGORIES)],
            "country": COUNTRIES[(i * 3) % len(COUNTRIES)],
            "synthetic": True,
        }
        for i in range(n)
    ]


def generate_transactions(
    n: int = DEFAULT_TRANSACTIONS,
    customers: list[dict[str, Any]] | None = None,
    merchants: list[dict[str, Any]] | None = None,
    seed: int = DEFAULT_SEED,
) -> list[dict[str, Any]]:
    """Generate `n` deterministic synthetic transactions with FR-01 fields."""
    rng = random.Random(seed)
    customers = customers or generate_customers()
    merchants = merchants or generate_merchants()
    base_time = _utc_now()

    transactions: list[dict[str, Any]] = []
    for i in range(n):
        customer = customers[i % len(customers)]
        merchant = merchants[rng.randrange(len(merchants))]
        amount = round(rng.uniform(5.0, 5000.0), 2)
        ts = base_time + timedelta(minutes=rng.randint(0, 60 * 24 * 30))
        transactions.append(
            {
                "transaction_id": f"txn_demo_{i + 1:06d}",
                "customer_id": customer["customer_id"],
                "amount": amount,
                "currency": rng.choice(CURRENCIES),
                "transaction_timestamp": ts.isoformat().replace("+00:00", "Z"),
                "merchant_id": merchant["merchant_id"],
                "merchant_category": merchant["merchant_category"],
                "payment_channel": rng.choice(PAYMENT_CHANNELS),
                "country": rng.choice(COUNTRIES),
                "device_id": f"device_demo_{rng.randint(1, 60):04d}",
                "synthetic": True,
            }
        )
    return transactions


def write_synthetic_dataset(
    out_dir: Path,
    *,
    customers: int = DEFAULT_CUSTOMERS,
    merchants: int = DEFAULT_MERCHANTS,
    transactions: int = DEFAULT_TRANSACTIONS,
    seed: int = DEFAULT_SEED,
) -> dict[str, Path]:
    """Write synthetic customers, merchants, and transactions to `out_dir`.

    Returns a mapping of dataset name to written file path.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    customer_rows = generate_customers(customers)
    merchant_rows = generate_merchants(merchants)
    transaction_rows = generate_transactions(
        transactions, customer_rows, merchant_rows, seed
    )

    paths = {
        "customers": out_dir / "customers.json",
        "merchants": out_dir / "merchants.json",
        "transactions": out_dir / "transactions.json",
    }
    paths["customers"].write_text(json.dumps(customer_rows, indent=2), encoding="utf-8")
    paths["merchants"].write_text(json.dumps(merchant_rows, indent=2), encoding="utf-8")
    paths["transactions"].write_text(
        json.dumps(transaction_rows, indent=2), encoding="utf-8"
    )
    return paths


def main() -> None:
    """CLI entry point for generating the synthetic dataset files."""
    parser = argparse.ArgumentParser(description="Generate deterministic synthetic data.")
    parser.add_argument("--out", type=Path, default=Path("data/synthetic"))
    parser.add_argument("--customers", type=int, default=DEFAULT_CUSTOMERS)
    parser.add_argument("--merchants", type=int, default=DEFAULT_MERCHANTS)
    parser.add_argument("--transactions", type=int, default=DEFAULT_TRANSACTIONS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args()

    paths = write_synthetic_dataset(
        args.out,
        customers=args.customers,
        merchants=args.merchants,
        transactions=args.transactions,
        seed=args.seed,
    )
    for name, path in paths.items():
        print(f"wrote {name}: {path}")


if __name__ == "__main__":
    main()
