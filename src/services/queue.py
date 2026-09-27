# /src/services/queue.py

from arq import create_pool
from arq.connections import RedisSettings

from config import QueueSettings


class QueueClient:
    """A Redis-backed job queue, used for async tasks like notebook execution."""

    def __init__(self, settings: QueueSettings) -> None:
        self._settings = settings
        self._redis_settings = RedisSettings.from_dsn(settings.dsn)
        self._pool = None  # type: ignore[assignment]

    @property
    def dsn(self) -> str:
        return self._settings.dsn

    @classmethod
    def get_redis_settings(cls, settings: QueueSettings) -> RedisSettings:
        """Return the RedisSettings used to connect to the Redis server."""
        return RedisSettings.from_dsn(settings.dsn)

    async def connect(self) -> None:
        """Connect to the Redis server. Calling it again is a no-op."""
        if self._pool is not None:
            return 

        self._pool = await create_pool(self._redis_settings)

    async def close(self) -> None:
        """Close the connection to the Redis server. Calling it again is a no-op."""
        if self._pool is not None:
            await self._pool.aclose()
            self._pool = None

    async def ping(self) -> bool:
        """Check whether the Redis server is alive."""
        if self._pool is not None:
            try:
                pong = await self._pool.ping()
                return pong is True
            except Exception:
                return False

        return False

    async def enqueue_job(self, func_name: str, *args, **kwargs) -> None:
        """Enqueue a job to be executed by the ARQ worker."""
        if self._pool is None:
            raise RuntimeError("Queue.connect() must be awaited before enqueueing jobs")

        await self._pool.enqueue_job(func_name, *args, **kwargs)
