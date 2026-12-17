import asyncio
from datetime import datetime, timedelta, timezone

from prometheus_client import start_http_server

import time
from .metrics import (
    UPTIME_CHECKS_TOTAL,
    UPTIME_CHECK_DURATION_SECONDS,
    UPTIME_WORKER_CYCLE_DURATION_SECONDS,
    UPTIME_TARGETS_ENABLED,
    UPTIME_WORKER_TARGETS_PER_CYCLE,
    UPTIME_WORKER_DB_ERRORS_TOTAL,
    UPTIME_WORKER_REDIS_ERRORS_TOTAL,
    UPTIME_CACHE_UPDATES_TOTAL,
    UPTIME_FAILCOUNT_INCREMENTS_TOTAL,
    UPTIME_FAILCOUNT_RESETS_TOTAL,
)

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import SessionLocal
from .models import Target, Check
from .checker import probe
from .redis_cache import (
    get_redis_master, cache_set_last,
    failcount_inc, failcount_reset
)
from .config import settings

MAX_CONCURRENT_CHECKS = 20
CHECK_START_DELAY_SEC = 0.3
METRICS_PORT = 9101

def utcnow():
    return datetime.now(timezone.utc)


def _is_check_due(last_check_at: datetime | None, interval_sec: int, now: datetime) -> bool:
    if last_check_at is None:
        return True
    if last_check_at.tzinfo is None:
        last_check_at = last_check_at.replace(tzinfo=timezone.utc)
    return now - last_check_at >= timedelta(seconds=interval_sec)


async def run_once(db: Session, redis_client):
    latest_check = (
        select(Check.ts)
        .where(Check.target_id == Target.id)
        .order_by(Check.ts.desc())
        .limit(1)
        .scalar_subquery()
    )
    enabled_targets = db.execute(
        select(Target, latest_check).where(Target.enabled.is_(True))
    ).all()
    now = utcnow()
    targets = [
        target
        for target, last_check_at in enabled_targets
        if _is_check_due(last_check_at, target.interval_sec, now)
    ]

    UPTIME_TARGETS_ENABLED.set(len(enabled_targets))
    UPTIME_WORKER_TARGETS_PER_CYCLE.set(len(targets))

    sem = asyncio.Semaphore(MAX_CONCURRENT_CHECKS)

    async def check_target(target: Target):
        async with sem:
            try:
                result = await probe(target.url, target.timeout_ms)
            except Exception:
                UPTIME_CHECKS_TOTAL.labels(result="failure").inc()
                return

        UPTIME_CHECK_DURATION_SECONDS.observe((result["latency_ms"] or 0) / 1000)

        if result["ok"]:
            UPTIME_CHECKS_TOTAL.labels(result="success").inc()
        else:
            UPTIME_CHECKS_TOTAL.labels(result="failure").inc()

        try:
            check_record = Check(
                target_id=target.id,
                ts=utcnow(),
                ok=result["ok"],
                status_code=result["status_code"],
                latency_ms=result["latency_ms"],
                error=result["error"],
            )
            db.add(check_record)
            db.commit()
            db.refresh(check_record)
        except Exception:
            db.rollback()
            UPTIME_WORKER_DB_ERRORS_TOTAL.inc()
            return

        payload = {
            "target_id": target.id,
            "ts": check_record.ts.isoformat(),
            "ok": check_record.ok,
            "status_code": check_record.status_code,
            "latency_ms": check_record.latency_ms,
            "error": check_record.error,
        }

        try:
            cache_set_last(redis_client, target.id, payload)
            UPTIME_CACHE_UPDATES_TOTAL.inc()

            if check_record.ok:
                failcount_reset(redis_client, target.id)
                UPTIME_FAILCOUNT_RESETS_TOTAL.inc()
            else:
                failcount_inc(redis_client, target.id)
                UPTIME_FAILCOUNT_INCREMENTS_TOTAL.inc()
        except Exception:
            UPTIME_WORKER_REDIS_ERRORS_TOTAL.inc()

    async def delayed_check_target(target: Target, delay: float):
        await asyncio.sleep(delay)
        await check_target(target)

    await asyncio.gather(*[
        delayed_check_target(target, i * CHECK_START_DELAY_SEC)
        for i, target in enumerate(targets)
    ])

async def loop():
    redis_client = get_redis_master()
    while True:
        started = time.perf_counter()
        db = SessionLocal()
        try:
            await run_once(db, redis_client)
        finally:
            db.close()

        UPTIME_WORKER_CYCLE_DURATION_SECONDS.observe(
            time.perf_counter() - started
        )

        await asyncio.sleep(settings.worker_tick_sec)

def main():
    start_http_server(METRICS_PORT)
    asyncio.run(loop())

if __name__ == "__main__":
    main()
