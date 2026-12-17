import asyncio
import base64
import json
import os
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import aio_pika
from aio_pika.exceptions import DeliveryError
from bson import json_util

RABBIT_URL = os.getenv("RABBIT_URL", "amqp://guest:guest@localhost:5672/")
MAX_BATCHES = int(os.getenv("QUEUE_MAX_BATCHES", "2000"))
SEARCH_QUEUE = "search.reviews"
GRAPH_QUEUE = "graph.cars"
RABBIT_API = os.getenv("RABBIT_API", "http://localhost:15672")
LIMIT_POLICY = "demo-limit"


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

    async def consumer(self, name: str):
        """Черга для читання на власному каналі: збій в одного споживача не зачіпає інших."""
        channel = await self._connection.channel()
        return await channel.declare_queue(
            name, durable=True,
            arguments={"x-max-length": MAX_BATCHES, "x-overflow": "reject-publish"},
        )

    async def depth(self, name: str) -> int:
        # Напряму через протокол: declare_queue() у RobustChannel повертає кешований
        # об'єкт із кількістю на момент першого оголошення
        channel = await self._channel.get_underlay_channel()
        return (await channel.queue_declare(name, passive=True)).message_count

    async def publish(self, name: str, docs: list[dict]) -> None:
        await self.publish_raw(name, json_util.dumps(docs).encode())

    async def publish_raw(self, name: str, body: bytes) -> None:
        message = aio_pika.Message(body, delivery_mode=aio_pika.DeliveryMode.PERSISTENT)
        try:
            await self._channel.default_exchange.publish(message, routing_key=name, timeout=5)
        except DeliveryError as exc:
            raise QueueFull(name) from exc

    # --- Дії адміністратора при переповненні ---

    async def purge(self, name: str) -> int:
        queue = await self.declare(name)
        return (await queue.purge()).message_count

    async def dump(self, name: str, folder: Path) -> int:
        """Вивантажити чергу у файл: пакет видаляється лише після запису на диск."""
        queue = await self.declare(name)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{name}__{datetime.now():%Y%m%d-%H%M%S-%f}.jsonl"
        total = (await self.depth(name))
        saved = 0
        with path.open("ab") as file:
            while saved < total:
                message = await queue.get(fail=False, timeout=5)
                if message is None:
                    break
                file.write(message.body + b"\n")
                file.flush()
                os.fsync(file.fileno())
                await message.ack()
                saved += 1
        return saved

    async def restore(self, folder: Path) -> tuple[int, int]:
        """Повернути вивантажене в черги. Повертає (повернуто, лишилось у файлах)."""
        restored = left = 0
        for path in sorted(folder.glob("*.jsonl")):
            name = path.name.split("__")[0]
            await self.declare(name)
            lines = path.read_bytes().splitlines()
            done = 0
            try:
                for line in lines:
                    if line:
                        await self.publish_raw(name, line)
                        restored += 1
                    done += 1
            except QueueFull:
                pass
            finally:
                if done == len(lines):
                    path.rename(path.with_suffix(".restored"))
                else:
                    path.write_bytes(b"\n".join(lines[done:]) + b"\n")
                    left += len(lines) - done
        return restored, left

    async def close(self) -> None:
        await self._connection.close()


def decode(message) -> list[dict]:
    return json_util.loads(message.body)


def _policy_request(method: str, limit: int | None) -> None:
    body = None if limit is None else json.dumps({
        "pattern": r"^(cars|search|graph)\.", "apply-to": "queues",
        "definition": {"max-length": limit}}).encode()
    request = urllib.request.Request(f"{RABBIT_API}/api/policies/%2F/{LIMIT_POLICY}",
                                     data=body, method=method)
    token = base64.b64encode(b"guest:guest").decode()
    request.add_header("Authorization", f"Basic {token}")
    request.add_header("Content-Type", "application/json")
    try:
        urllib.request.urlopen(request, timeout=5).close()
    except urllib.error.HTTPError as exc:
        if not (method == "DELETE" and exc.code == 404):
            raise


async def set_demo_limit(limit: int | None) -> None:
    """Тимчасово зменшити ліміт черг (для демонстрації переповнення) або прибрати його."""
    await asyncio.to_thread(_policy_request, "DELETE" if limit is None else "PUT", limit)
