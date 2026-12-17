import os

import aio_pika
from aio_pika.exceptions import DeliveryError
from bson import json_util

RABBIT_URL = os.getenv("RABBIT_URL", "amqp://guest:guest@localhost:5672/")
MAX_BATCHES = int(os.getenv("QUEUE_MAX_BATCHES", "2000"))
SEARCH_QUEUE = "search.reviews"


def shard_queue(shard: str) -> str:
    return f"cars.{shard}"


class QueueFull(Exception):
    pass


class RabbitQueue:
    async def connect(self) -> None:
        self._connection = await aio_pika.connect_robust(RABBIT_URL)
        self._channel = await self._connection.channel(publisher_confirms=True)

    async def declare(self, name: str):
        # Черга переживає перезапуск; переповнена черга відмовляє, а не викидає старе
        return await self._channel.declare_queue(
            name, durable=True,
            arguments={"x-max-length": MAX_BATCHES, "x-overflow": "reject-publish"},
        )

    async def depth(self, name: str) -> int:
        # robust=False: щоб часті перевірки не накопичувались у пам'яті клієнта
        queue = await self._channel.declare_queue(name, passive=True, robust=False)
        return queue.declaration_result.message_count

    async def publish(self, name: str, docs: list[dict]) -> None:
        message = aio_pika.Message(
            json_util.dumps(docs).encode(),
            delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        )
        try:
            await self._channel.default_exchange.publish(message, routing_key=name, timeout=5)
        except DeliveryError as exc:
            raise QueueFull(name) from exc

    async def close(self) -> None:
        await self._connection.close()


def decode(message) -> list[dict]:
    return json_util.loads(message.body)
