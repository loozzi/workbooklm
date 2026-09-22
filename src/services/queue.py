# /src/services/queue.py

from arq import create_pool
from arq.connections import RedisSettings

from config import QueueSettings


class QueueClient:
    """A Redis-backed job queue, used for async tasks like notebook execution.

    The queue is a transport for the ARQ job queue. It does not hold business logic
    itself, and it does not know about the jobs that run on it.
    """

    def __init__(self, settings: QueueSettings) -> None:
        self._settings = settings
        self._redis_settings = RedisSettings.from_dsn(settings.dsn)
        self._pool = None  # type: ignore[assignment]  # set by connect()

    @property
    def dsn(self) -> str:
        return self._settings.dsn

    @classmethod
    def get_redis_settings(cls, settings: QueueSettings) -> RedisSettings:
        """Return the RedisSettings used to connect to the Redis server."""
        return RedisSettings.from_dsn(settings.dsn)

    async def connect(self) -> None:
        """Connect to the Redis server. Calling it again is a no-op."""
        # The ARQ worker connects lazily on first use, so we don't need to do anything here.
        if self._pool is not None:
            return 

        self._pool = await create_pool(self._redis_settings)

    async def close(self) -> None:
        """Close the connection to the Redis server. Calling it again is a no-op."""
        # The ARQ worker closes lazily on shutdown, so we don't need to do anything here.
        if self._pool is not None:
            # aclose(), not close(): the pool is a redis.asyncio client, and close()
            # has been a deprecated alias since redis-py 5.0.1.
            await self._pool.aclose()
            self._pool = None

    async def ping(self) -> bool:
        """Check whether the Redis server is alive.

        Returns True if the server is alive, False otherwise.
        """
        if self._pool is not None:
            try:
                pong = await self._pool.ping()
                return pong is True
            except Exception:
                return False

        return False

    async def enqueue_job(self, func_name: str, *args, **kwargs) -> None:
        """Enqueue a job to be executed by the ARQ worker.

        Args:
            func_name: The name of the function to execute.
            *args: Positional arguments to pass to the function.
            **kwargs: Keyword arguments to pass to the function.
        """
        if self._pool is None:
            raise RuntimeError("Queue.connect() must be awaited before enqueueing jobs")

        await self._pool.enqueue_job(func_name, *args, **kwargs)
