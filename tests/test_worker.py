import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call, patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


class WorkerIntervalTest(unittest.IsolatedAsyncioTestCase):
    async def test_checks_only_due_targets(self):
        with patch.dict(os.environ, {"DATABASE_URL": "sqlite://"}):
            from app import worker
            from app.db import Base
            from app.models import Check, Target

        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        now = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
        result = {"ok": True, "status_code": 200, "latency_ms": 10, "error": None}

        with Session(engine) as db:
            new = Target(name="new", url="https://new.example")
            due = Target(name="due", url="https://due.example", interval_sec=30)
            waiting = Target(name="waiting", url="https://waiting.example", interval_sec=300)
            disabled = Target(name="disabled", url="https://disabled.example", enabled=False)
            db.add_all([new, due, waiting, disabled])
            db.flush()
            db.add_all([
                Check(target_id=due.id, ts=now - timedelta(seconds=30), ok=False),
                Check(target_id=waiting.id, ts=now - timedelta(seconds=600), ok=True),
                Check(target_id=waiting.id, ts=now - timedelta(seconds=30), ok=True),
            ])
            db.commit()

            with (
                patch.object(worker, "utcnow", return_value=now),
                patch.object(worker, "probe", return_value=result) as probe,
                patch.object(worker, "CHECK_START_DELAY_SEC", 0),
                patch.object(worker, "UPTIME_TARGETS_ENABLED") as enabled_metric,
                patch.object(worker, "UPTIME_WORKER_TARGETS_PER_CYCLE") as cycle_metric,
            ):
                await worker.run_once(db, Mock())

                self.assertCountEqual(probe.await_args_list, [
                    call("https://new.example", 3000),
                    call("https://due.example", 3000),
                ])
                enabled_metric.set.assert_called_once_with(3)
                cycle_metric.set.assert_called_once_with(2)
                checked = db.scalars(select(Check.target_id).where(Check.ts == now)).all()
                self.assertCountEqual(checked, [new.id, due.id])

                probe.reset_mock()
                await worker.run_once(db, Mock())

                probe.assert_not_awaited()
                cycle_metric.set.assert_called_with(0)
