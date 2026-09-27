# /src/services/queue.py

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings

from config import QueueSettings


class QueueClient:
    """A Redis-backed ARQ job queue."""

    def __init__(self, settings: QueueSettings) -> None:
        self._redis_settings = self.get_redis_settings(settings)
        self._pool: ArqRedis | None = None

    @classmethod
    def get_redis_settings(cls, settings: QueueSettings) -> RedisSettings:
        return RedisSettings.from_dsn(settings.dsn)

    async def connect(self) -> None:
        """Connect to Redis. Calling it again is a no-op."""
        if self._pool is None:
            self._pool = await create_pool(self._redis_settings)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.aclose()
            self._pool = None

    async def ping(self) -> bool:
        if self._pool is None:
            return False
        try:
            return await self._pool.ping() is True
        except Exception:
            return False

    async def enqueue_job(self, func_name: str, *args, **kwargs) -> None:
        if self._pool is None:
            raise RuntimeError("Queue.connect() must be awaited before enqueueing jobs")
        await self._pool.enqueue_job(func_name, *args, **kwargs)
