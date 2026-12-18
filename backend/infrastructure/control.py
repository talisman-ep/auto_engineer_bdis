"""Спільні налаштування і метрики процесів, зберігаються в Redis."""
import asyncio
import json
import os
import time

from redis.asyncio import Redis

DEFAULTS = {"running": False, "write_rate": 100, "read_rate": 0,
            "queue_limit": int(os.getenv("QUEUE_MAX_BATCHES", "2000")),
            "log_level": os.getenv("LOG_LEVEL", "INFO")}

# Після збою Redis кілька секунд не чіпаємо: кожна спроба до зупиненого контейнера
# змушує систему шукати його адресу, і такі пошуки забивали з'єднання з Elasticsearch
PAUSE_AFTER_FAILURE = 5.0


class Control:
    def __init__(self) -> None:
        self._down_until = 0.0
        self._redis = Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0"),
                                     decode_responses=True,
                                     socket_connect_timeout=0.5, socket_timeout=0.5)

    async def _call(self, operation):
        if time.monotonic() < self._down_until:
            raise ConnectionError("Redis недоступний, пауза між спробами")
        try:
            return await asyncio.wait_for(operation(), timeout=1.0)
        except Exception:
            self._down_until = time.monotonic() + PAUSE_AFTER_FAILURE
            raise

    async def read(self) -> dict:
        """Тільки збережені значення: якщо Redis перезапустився, процеси лишають свої."""
        stored = await self._call(lambda: self._redis.hgetall("control"))
        return {k: json.loads(v) for k, v in stored.items()}

    async def update(self, changes: dict) -> None:
        await self._call(lambda: self._redis.hset(
            "control", mapping={k: json.dumps(v) for k, v in changes.items()}))

    async def put_stats(self, name: str, stats: dict) -> None:
        await self._call(lambda: self._redis.set(f"stats:{name}", json.dumps(stats), ex=5))

    async def get_stats(self, name: str) -> dict | None:
        value = await self._call(lambda: self._redis.get(f"stats:{name}"))
        return json.loads(value) if value else None

    async def close(self) -> None:
        await self._redis.aclose()
