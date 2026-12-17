"""Черги -> MongoDB (окремо на кожен шард) -> черга пошуку -> Elasticsearch."""
import asyncio
import logging
import os
import signal
from pathlib import Path
from uuid import UUID

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import BulkWriteError

from backend.application.circuit_breaker import CircuitBreaker
from backend.domain.entities import Review
from backend.infrastructure.es_adapter import ElasticsearchReviewAdapter
from backend.infrastructure.rabbit_queue import SEARCH_QUEUE, RabbitQueue, decode, shard_queue
from backend.infrastructure.shard_router import SHARD_NAMES

logger = logging.getLogger("writer")


async def insert_idempotent(collection, docs: list[dict]) -> int:
    """Повторна доставка не створює дублікатів: однаковий _id вважається вже записаним."""
    try:
        result = await collection.insert_many(docs, ordered=False)
        return len(result.inserted_ids)
    except BulkWriteError as exc:
        errors = exc.details.get("writeErrors", [])
        if exc.details.get("writeConcernErrors") or any(e["code"] != 11000 for e in errors):
            raise
        return len(docs) - len(errors)


async def pause(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), seconds)
    except TimeoutError:
        pass


async def consume(name: str, queue, handle, breaker: CircuitBreaker, stop: asyncio.Event) -> None:
    state, total = "closed", 0
    while not stop.is_set():
        if breaker.state != state:
            state = breaker.state
            logger.warning("%s: circuit breaker -> %s", name, state)
        if not breaker.allow():
            await pause(stop, 0.5)
            continue
        message = None
        try:
            message = await queue.get(fail=False, timeout=5)
            if message is None:
                await pause(stop, 0.2)
                continue
            total += await handle(decode(message))
            await message.ack()
            breaker.success()
            logger.info("%s: записано всього %d", name, total)
        except Exception as exc:
            breaker.failure()
            logger.warning("%s: помилка, пакет лишається в черзі: %s", name, type(exc).__name__)
            logger.debug("%s", exc)
            if message is not None:
                try:
                    await message.nack(requeue=True)
                except Exception:
                    pass  # з'єднання втрачено: RabbitMQ поверне пакет сам
            await pause(stop, 1)
    logger.info("%s: зупинено коректно", name)


async def run() -> None:
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)

    client = AsyncIOMotorClient(os.getenv("MONGO_DSN", "mongodb://localhost:27017"),
                                serverSelectionTimeoutMS=3000, timeoutMS=5000)
    cars = client.auto_engineers.car_models
    es = ElasticsearchReviewAdapter(os.getenv("ES_URL", "http://localhost:9200"))
    queue = RabbitQueue()
    await queue.connect()
    search = await queue.declare(SEARCH_QUEUE)

    async def to_mongo(docs):
        written = await insert_idempotent(cars, docs)
        await queue.publish(SEARCH_QUEUE, [d["review"] for d in docs])
        return written

    async def to_search(reviews):
        await es.ensure_index()
        return await es.index_many([
            Review(UUID(r["review_id"]), UUID(r["model_id"]), r["title"],
                   r["content"], r["published_at"], r["rating"])
            for r in reviews])

    jobs = [consume(s, await queue.declare(shard_queue(s)), to_mongo, CircuitBreaker(), stop)
            for s in SHARD_NAMES]
    jobs.append(consume("elasticsearch", search, to_search, CircuitBreaker(), stop))
    try:
        await asyncio.gather(*jobs)
    finally:
        await queue.close()
        await es.close()
        client.close()


def main() -> None:
    log_dir = Path(os.getenv("LOG_DIR", "logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        handlers=[logging.StreamHandler(),
                  logging.FileHandler(log_dir / "writer.log", encoding="utf-8")])
    for noisy in ("aio_pika", "aiormq", "elastic_transport", "pymongo"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    asyncio.run(run())


if __name__ == "__main__":
    main()
