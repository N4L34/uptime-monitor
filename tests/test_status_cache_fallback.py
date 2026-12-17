import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

TEST_DIRECTORY = tempfile.TemporaryDirectory()
DB_FILE = Path(TEST_DIRECTORY.name) / "status.sqlite3"
with patch.dict(os.environ, {"DATABASE_URL": f"sqlite:///{DB_FILE}"}):
    from app import main
    from app.db import Base, SessionLocal, engine
    from app.main import app

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.models import Check, Target
from app.schemas import LastStatus


def tearDownModule():
    engine.dispose()
    TEST_DIRECTORY.cleanup()

class StatusFallbackTest(unittest.TestCase):
    def setUp(self):
        redis = patch("app.main.get_redis_master")
        redis.start()
        self.addCleanup(redis.stop)
        Base.metadata.drop_all(bind=engine)
        Base.metadata.create_all(bind=engine)
        db = SessionLocal()
        try:
            target = Target(
                name='google',
                url='https://google.com/',
                interval_sec=30,
                timeout_ms=3000,
                enabled=True,
            )
            db.add(target)
            db.flush()
            self.target_id = target.id
            db.add(Check(
                target_id=target.id,
                ts=datetime(2026, 5, 19, 11, 0, tzinfo=timezone.utc),
                ok=True,
                status_code=200,
                latency_ms=123,
                error=None,
            ))
            db.commit()
        finally:
            db.close()
        self.client = TestClient(app, raise_server_exceptions=False)

    def test_status_one_falls_back_to_db_when_cache_errors(self):
        with patch('app.main.cache_get_last', side_effect=RuntimeError('redis down')):
            response = self.client.get('/status/1')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['target_id'], 1)
        self.assertEqual(response.json()['status_code'], 200)
        self.assertTrue(response.json()['ok'])

    def test_status_list_falls_back_to_db_when_cache_errors(self):
        with patch('app.main.cache_get_last', side_effect=RuntimeError('redis down')):
            response = self.client.get('/status')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 1)
        self.assertEqual(response.json()[0]['target_id'], 1)
        self.assertEqual(response.json()[0]['status_code'], 200)

    def test_status_one_selects_latest_check_for_requested_target(self):
        with SessionLocal() as db:
            another_target = Target(name="other", url="https://example.org")
            db.add(another_target)
            db.flush()
            db.add_all([
                Check(target_id=self.target_id, ts=datetime(2026, 5, 19, 12, 0), ok=False, status_code=503),
                Check(target_id=another_target.id, ts=datetime(2026, 5, 19, 13, 0), ok=True, status_code=204),
                Check(target_id=self.target_id, ts=datetime(2026, 5, 19, 10, 0), ok=True, status_code=201),
            ])
            db.commit()

        with patch("app.main.cache_get_last", return_value=None):
            response = self.client.get(f"/status/{self.target_id}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status_code"], 503)
        self.assertEqual(response.json()["ts"], "2026-05-19T12:00:00")

    def test_status_list_excludes_disabled_and_unchecked_targets(self):
        with SessionLocal() as db:
            disabled = Target(name="disabled", url="https://example.org", enabled=False)
            unchecked = Target(name="unchecked", url="https://example.net")
            db.add_all([disabled, unchecked])
            db.flush()
            db.add(Check(target_id=disabled.id, ok=True, status_code=204))
            unchecked_id = unchecked.id
            db.commit()

        with patch("app.main.cache_get_last", return_value=None) as cache:
            response = self.client.get("/status")

        self.assertEqual(response.status_code, 200)
        self.assertEqual([status["target_id"] for status in response.json()], [self.target_id])
        self.assertCountEqual([entry.args[1] for entry in cache.call_args_list], [self.target_id, unchecked_id])


CHECKED_AT = datetime(2026, 5, 19, 11, 0, tzinfo=timezone.utc)


def cached_status(target_id: int) -> dict:
    return {
        "target_id": target_id,
        "ts": CHECKED_AT.isoformat(),
        "ok": False,
        "status_code": 503,
        "latency_ms": 84,
        "error": None,
    }


def checked_row() -> SimpleNamespace:
    return SimpleNamespace(
        ts=CHECKED_AT, ok=False, status_code=None, latency_ms=3000, error="timeout"
    )


class StatusBehaviorTest(unittest.TestCase):
    def setUp(self):
        self.db = Mock()
        self.get_redis = self.mock_main("get_redis_master")
        self.read_cache = self.mock_main("cache_get_last")
        self.hit = self.mock_main("UPTIME_CACHE_HITS_TOTAL")
        self.miss = self.mock_main("UPTIME_CACHE_MISSES_TOTAL")
        self.fallback = self.mock_main("UPTIME_STATUS_FALLBACK_DB_TOTAL")

    def mock_main(self, name):
        patcher = patch.object(main, name)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def assert_metrics(self, *, hits: int, misses: int):
        self.assertEqual(self.hit.inc.call_count, hits)
        self.assertEqual(self.miss.inc.call_count, misses)
        self.assertEqual(self.fallback.inc.call_count, misses)

    def test_single_cache_hit_returns_cached_fields_without_query(self):
        self.read_cache.return_value = cached_status(7)

        status = main.status_one(7, self.db)

        self.assertEqual(status, LastStatus(**cached_status(7)))
        self.read_cache.assert_called_once_with(self.get_redis.return_value, 7)
        self.db.execute.assert_not_called()
        self.assert_metrics(hits=1, misses=0)

    def test_single_cache_miss_returns_database_fields(self):
        self.read_cache.return_value = None
        self.db.execute.return_value.scalars.return_value.first.return_value = checked_row()

        status = main.status_one(7, self.db)

        self.assertEqual(status, LastStatus(target_id=7, **vars(checked_row())))
        self.db.execute.assert_called_once()
        self.assert_metrics(hits=0, misses=1)

    def test_single_missing_status_raises_404(self):
        self.read_cache.return_value = None
        self.db.execute.return_value.scalars.return_value.first.return_value = None

        with self.assertRaises(HTTPException) as error:
            main.status_one(7, self.db)

        self.assertEqual(error.exception.status_code, 404)
        self.assertEqual(error.exception.detail, "no checks yet")
        self.assert_metrics(hits=0, misses=1)

    def test_single_empty_cache_payload_uses_database(self):
        self.read_cache.return_value = {}
        self.db.execute.return_value.scalars.return_value.first.return_value = checked_row()

        self.assertEqual(main.status_one(7, self.db).error, "timeout")
        self.db.execute.assert_called_once()
        self.assert_metrics(hits=0, misses=1)

    def test_single_cache_exception_logs_warning_and_uses_database(self):
        self.read_cache.side_effect = RuntimeError("redis down")
        self.db.execute.return_value.scalars.return_value.first.return_value = checked_row()

        with self.assertLogs("app.main", level="WARNING") as logs:
            status = main.status_one(7, self.db)

        self.assertEqual(status, LastStatus(target_id=7, **vars(checked_row())))
        self.assertIn("cache lookup failed for target_id=7", logs.output[0])
        self.assert_metrics(hits=0, misses=1)

    def test_list_without_targets_skips_cache_reads(self):
        self.db.execute.return_value.scalars.return_value.all.return_value = []

        self.assertEqual(main.status_all(self.db), [])
        self.read_cache.assert_not_called()
        self.db.execute.assert_called_once()
        self.assert_metrics(hits=0, misses=0)

    def test_list_keeps_results_in_target_order_and_skips_missing_status(self):
        target_ids = Mock()
        target_ids.scalars.return_value.all.return_value = [5, 3, 7]
        missing = Mock()
        missing.scalars.return_value.first.return_value = None
        present = Mock()
        present.scalars.return_value.first.return_value = checked_row()
        self.db.execute.side_effect = [target_ids, missing, present]
        self.read_cache.side_effect = [cached_status(5), None, None]

        statuses = main.status_all(self.db)

        self.assertEqual(statuses, [
            LastStatus(**cached_status(5)),
            LastStatus(target_id=7, **vars(checked_row())),
        ])
        redis = self.get_redis.return_value
        self.assertEqual(self.read_cache.call_args_list, [call(redis, 5), call(redis, 3), call(redis, 7)])
        self.assertEqual(self.db.execute.call_count, 3)
        self.assert_metrics(hits=1, misses=2)

    def test_list_all_cache_hits_share_one_redis_client(self):
        self.db.execute.return_value.scalars.return_value.all.return_value = [5, 7]
        self.read_cache.side_effect = [cached_status(5), cached_status(7)]

        self.assertEqual([status.target_id for status in main.status_all(self.db)], [5, 7])
        self.get_redis.assert_called_once_with()
        redis = self.get_redis.return_value
        self.assertEqual(self.read_cache.call_args_list, [call(redis, 5), call(redis, 7)])
        self.db.execute.assert_called_once()
        self.assert_metrics(hits=2, misses=0)


if __name__ == '__main__':
    unittest.main()
