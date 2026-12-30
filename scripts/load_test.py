"""Concurrent transaction load test against a running FraudGuard API.

Usage:
    uv run python scripts/load_test.py --count 50 --concurrency 5
    uv run python scripts/load_test.py --base-url http://localhost:8000 --count 200

Issues short-lived JWTs in-process (no server secrets beyond local `JWT_SECRET`),
submits synthetic transactions, and prints status counts plus latency percentiles.
"""

from __future__ import annotations

import argparse
import asyncio
import random
import statistics
import time
import uuid
from dataclasses import dataclass, field

import httpx

from app.core.config import get_settings
from app.core.enums import Role
from app.core.security import create_access_token


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="FraudGuard API load test")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--count", type=int, default=50)
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--category", default="electronics")
    return parser.parse_args(argv)


def _transaction(index: int) -> dict[str, object]:
    suffix = uuid.uuid4().hex[:10]
    return {
        "transaction_id": f"txn_load_{suffix}_{index}",
        "customer_id": f"customer_load_{random.randint(1, 200)}",
        "amount": round(random.uniform(5, 5000), 2),
        "currency": "USD",
        "transaction_timestamp": "2026-12-24T08:00:00Z",
        "merchant_id": f"merchant_load_{random.randint(1, 50)}",
        "merchant_category": "electronics",
        "payment_channel": random.choice(["online", "pos", "mobile"]),
        "country": random.choice(["US", "GB", "CA"]),
        "device_id": f"device_load_{random.randint(1, 500)}",
    }


@dataclass
class Results:
    statuses: dict[int, int] = field(default_factory=dict)
    latencies_ms: list[float] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def add(self, status: int, latency_ms: float) -> None:
        self.statuses[status] = self.statuses.get(status, 0) + 1
        self.latencies_ms.append(latency_ms)


async def _submit(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    payload: dict[str, object],
    results: Results,
) -> None:
    started = time.perf_counter()
    try:
        response = await client.post(url, json=payload, headers=headers)
        results.add(response.status_code, (time.perf_counter() - started) * 1000.0)
        if response.status_code >= 400:
            results.errors.append(f"{response.status_code}: {response.text[:200]}")
    except Exception as exc:
        results.add(0, (time.perf_counter() - started) * 1000.0)
        results.errors.append(f"{type(exc).__name__}: {exc}")


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


async def _run(args: argparse.Namespace) -> Results:
    settings = get_settings()
    token = create_access_token("load_test_client", Role.API_CLIENT, settings=settings)
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    results = Results()
    semaphore = asyncio.Semaphore(max(1, args.concurrency))
    limits = httpx.Limits(max_connections=max(1, args.concurrency), max_keepalive_connections=10)
    async with httpx.AsyncClient(timeout=args.timeout, limits=limits) as client:
        url = f"{args.base_url.rstrip('/')}/api/v1/transactions"

        async def worker(index: int) -> None:
            async with semaphore:
                await _submit(client, url, headers, _transaction(index), results)

        await asyncio.gather(*(worker(index) for index in range(args.count)))
    return results


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    started = time.perf_counter()
    results = asyncio.run(_run(args))
    duration = time.perf_counter() - started
    succeeded = results.statuses.get(201, 0) + results.statuses.get(200, 0)
    print(f"submitted {args.count} transactions in {duration:.2f}s ({args.count / duration:.1f}/s)")
    print(f"status counts: {dict(sorted(results.statuses.items()))}")
    if results.latencies_ms:
        print(
            "latency ms: "
            f"avg={statistics.mean(results.latencies_ms):.1f} "
            f"p50={_percentile(results.latencies_ms, 0.50):.1f} "
            f"p95={_percentile(results.latencies_ms, 0.95):.1f} "
            f"p99={_percentile(results.latencies_ms, 0.99):.1f}"
        )
    print(f"accepted={succeeded} failed={args.count - succeeded}")
    if results.errors:
        print("sample errors:")
        for error in results.errors[:5]:
            print(f"  - {error}")
    return 0 if succeeded == args.count else 1


if __name__ == "__main__":
    raise SystemExit(main())
