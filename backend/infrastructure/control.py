"""Спільні налаштування і метрики процесів, зберігаються в Redis."""
import json
import os

from redis.asyncio import Redis

DEFAULTS = {"running": False, "write_rate": 100, "read_rate": 0,
            "queue_limit": int(os.getenv("QUEUE_MAX_BATCHES", "2000")),
            "log_level": os.getenv("LOG_LEVEL", "INFO")}


class Control:
    def __init__(self) -> None:
        self._redis = Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"),
                                     decode_responses=True,
                                     socket_connect_timeout=0.5, socket_timeout=0.5)

    async def read(self) -> dict:
        """Тільки збережені значення: якщо Redis перезапустився, процеси лишають свої."""
        return {k: json.loads(v) for k, v in (await self._redis.hgetall("control")).items()}

    async def update(self, changes: dict) -> None:
        await self._redis.hset("control", mapping={k: json.dumps(v) for k, v in changes.items()})

    async def put_stats(self, name: str, stats: dict) -> None:
        await self._redis.set(f"stats:{name}", json.dumps(stats), ex=5)

    async def get_stats(self, name: str) -> dict | None:
        value = await self._redis.get(f"stats:{name}")
        return json.loads(value) if value else None

    async def close(self) -> None:
        await self._redis.aclose()
