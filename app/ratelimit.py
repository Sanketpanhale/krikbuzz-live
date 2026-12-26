from __future__ import annotations

import asyncio
import time
from collections import defaultdict, deque
from typing import Optional

import redis.asyncio as aioredis


class SlidingWindowRateLimiter:
    """Sliding-window rate limiter supporting in-memory and Redis backends."""

    def __init__(self, max_requests: int = 5, window_seconds: float = 10.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._lock = asyncio.Lock()
        self._redis: Optional[aioredis.Redis] = None

    def attach_redis(self, redis_client: Optional[aioredis.Redis]) -> None:
        self._redis = redis_client

    async def check(self, key: str, consume: bool = True) -> tuple[bool, float, int]:
        """Return (allowed, retry_after_seconds, remaining_quota)."""
        if self._redis is not None:
            try:
                return await self._check_redis(key, consume=consume)
            except Exception:
                # Fall back gracefully to local sliding window if Redis is unreachable
                pass
        return await self._check_memory(key, consume=consume)

    async def _check_memory(self, key: str, consume: bool = True) -> tuple[bool, float, int]:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        async with self._lock:
            dq = self._buckets[key]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self.max_requests:
                retry_after = max(0.1, self.window_seconds - (now - dq[0]))
                return False, round(retry_after, 2), 0
            if consume:
                dq.append(now)
            remaining = max(0, self.max_requests - len(dq))
            return True, 0.0, remaining

    async def _check_redis(self, key: str, consume: bool = True) -> tuple[bool, float, int]:
        assert self._redis is not None
        now = time.time()
        cutoff = now - self.window_seconds
        rkey = f"ratelimit:{key}"
        member = f"{now:.6f}-{time.monotonic_ns()}"
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.zremrangebyscore(rkey, "-inf", cutoff)
            pipe.zcard(rkey)
            pipe.zrange(rkey, 0, 0, withscores=True)
            _, count, oldest = await pipe.execute()

        if int(count) >= self.max_requests:
            oldest_ts = float(oldest[0][1]) if oldest else now
            retry_after = max(0.1, self.window_seconds - (now - oldest_ts))
            return False, round(retry_after, 2), 0

        if not consume:
            remaining = max(0, self.max_requests - int(count))
            return True, 0.0, remaining

        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.zadd(rkey, {member: now})
            pipe.expire(rkey, int(self.window_seconds) + 2)
            pipe.zcard(rkey)
            _, _, new_count = await pipe.execute()
        remaining = max(0, self.max_requests - int(new_count))
        return True, 0.0, remaining
