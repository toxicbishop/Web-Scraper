"""Reserve request starts per hostname across API previews and scraper workers."""
import math
import os
import threading
import time
from urllib.parse import urlsplit

import redis

_lock = threading.Lock()
_local_expiry = {}


class RateLimitUnavailable(RuntimeError):
    """Temporary contention or loss of the shared request limiter."""


def local_wait(key, delay):
    with _lock:
        now = time.monotonic()
        remaining = _local_expiry.get(key, 0) - now
        if remaining > 0:
            return remaining
        if len(_local_expiry) > 1024:
            for old in [k for k, expiry in _local_expiry.items() if expiry <= now]:
                del _local_expiry[old]
        _local_expiry[key] = now + delay
        return 0


def wait_for_domain(url, delay, *, client=None):
    if delay <= 0:
        return
    hostname = urlsplit(url).hostname.rstrip(".").encode("idna").decode().lower()
    key = "scraper:rate:" + hostname
    milliseconds = math.ceil(delay * 1000)
    if client is None and os.getenv("CELERY_ALWAYS_EAGER", "").lower() not in ("1", "true", "yes"):
        from pipeline.store import r
        client = r
    # A worker that dies cannot leave a permanent lock. Only the winner starts
    # a request. Waiters retry the atomic operation after the current TTL.
    deadline = time.monotonic() + max(30, delay * 4)
    while True:
        if client is None:
            remaining = local_wait(key, delay)
            if not remaining:
                return
        else:
            try:
                if client.set(key, "1", nx=True, px=milliseconds):
                    return
                remaining = max(1, client.pttl(key)) / 1000
            except redis.RedisError as exc:
                raise RateLimitUnavailable("Domain rate limiter unavailable") from exc
        if time.monotonic() + remaining > deadline:
            raise RateLimitUnavailable("Timed out waiting for the domain rate limit")
        time.sleep(remaining)
