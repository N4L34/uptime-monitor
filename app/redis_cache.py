import json
from datetime import datetime, timezone

from redis.sentinel import Sentinel
from redis import Redis

from .config import settings

REDIS_SOCKET_TIMEOUT_SEC = 0.5

def _sentinel_hosts():
    parts = [p.strip() for p in settings.redis_sentinel_hosts.split(",") if p.strip()]
    out = []
    for p in parts:
        host, port = p.split(":")
        out.append((host.strip(), int(port)))
    return out

def get_redis_master() -> Redis:
    sentinel = Sentinel(
        _sentinel_hosts(),
        socket_timeout=REDIS_SOCKET_TIMEOUT_SEC,
        password=settings.redis_password,
        db=settings.redis_db,
    )
    return sentinel.master_for(settings.redis_master_name, socket_timeout=REDIS_SOCKET_TIMEOUT_SEC)

def key_last(target_id: int) -> str:
    return f"target:last:{target_id}"

def key_failcount(target_id: int) -> str:
    return f"target:failcount:{target_id}"

def cache_set_last(redis_client: Redis, target_id: int, payload: dict):
    redis_client.set(
        key_last(target_id),
        json.dumps(payload, ensure_ascii=False),
        ex=settings.ttl_last_status_sec,
    )

def cache_get_last(redis_client: Redis, target_id: int) -> dict | None:
    raw = redis_client.get(key_last(target_id))
    if not raw:
        return None
    return json.loads(raw)

def failcount_inc(redis_client: Redis, target_id: int) -> int:
    failcount_key = key_failcount(target_id)
    failure_count = redis_client.incr(failcount_key)
    redis_client.expire(failcount_key, settings.ttl_failcount_sec)
    return int(failure_count)

def failcount_reset(redis_client: Redis, target_id: int):
    redis_client.delete(key_failcount(target_id))

def now_iso():
    return datetime.now(timezone.utc).isoformat()
