import time
import httpx


MIN_AVAILABLE_STATUS_CODE = 200
UNAVAILABLE_STATUS_THRESHOLD = 500


async def probe(url: str, timeout_ms: int) -> dict:
    timeout = timeout_ms / 1000.0
    start = time.perf_counter()

    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=timeout,
        ) as client:
            resp = await client.get(url)

        latency_ms = int((time.perf_counter() - start) * 1000)
        # Ответы с кодом 5xx считаем сбоем.
        ok = MIN_AVAILABLE_STATUS_CODE <= resp.status_code < UNAVAILABLE_STATUS_THRESHOLD

        return {
            "ok": ok,
            "status_code": resp.status_code,
            "latency_ms": latency_ms,
            "error": None,
        }

    except Exception as e:
        latency_ms = int((time.perf_counter() - start) * 1000)

        return {
            "ok": False,
            "status_code": None,
            "latency_ms": latency_ms,
            "error": f"{type(e).__name__}: {e!s}",
        }
