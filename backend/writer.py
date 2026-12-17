"""Черги -> MongoDB (окремо на кожен шард) -> черга пошуку -> Elasticsearch."""
import asyncio
import logging
import os
import signal
import time
from uuid import UUID

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo.errors import BulkWriteError

from backend import logging_setup
from backend.application.circuit_breaker import CircuitBreaker
from backend.domain.entities import Review
from backend.graph_rows import graph_row, save_names
from backend.infrastructure.control import DEFAULTS, Control
from backend.infrastructure.es_adapter import ElasticsearchReviewAdapter
from backend.infrastructure.neo4j_adapter import Neo4jGraphAdapter
from backend.infrastructure.rabbit_queue import GRAPH_QUEUE, SEARCH_QUEUE, QueueFull, RabbitQueue, decode, shard_queue
from backend.infrastructure.shard_router import SHARD_NAMES
from backend.sync import pause, sync

logger = logging.getLogger("writer")
_warned: dict[str, float] = {}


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


async def forward(queue, name: str, payload: list[dict]) -> None:
    """Передати в пошук або граф. Переповнена допоміжна черга не зупиняє основний запис:
    дані вже в MongoDB, індекс і граф потім перебудовуються з неї."""
    try:
        await queue.publish(name, payload)
    except QueueFull:
        now = time.monotonic()
        if now - _warned.get(name, -10.0) >= 10:
            _warned[name] = now
            logger.error("Черга %s переповнена: пакети пропускаються, після відновлення "
                         "перебудуйте %s", name,
                         "індекс (backend.index_reviews)" if name == SEARCH_QUEUE
                         else "граф (backend.graph_sync)")


async def consume(name: str, queue, handle, breaker: CircuitBreaker, stop: asyncio.Event,
                  stats: dict | None = None) -> None:
    state, total = "closed", 0
    stats = {} if stats is None else stats
    reported = 0.0
    while not stop.is_set():
        if breaker.state != state:
            state = breaker.state
            logger.warning("%s: circuit breaker -> %s", name, state)
        stats[name] = {"breaker": state, "written": total}
        if not breaker.allow():
            await pause(stop, 0.5)
            continue
        message = None
        try:
            message = await queue.get(fail=False, timeout=30)
            if message is None:
                await pause(stop, 0.2)
                continue
            docs, started = decode(message), time.monotonic()
            total += await handle(docs)
            await message.ack()
            logger.debug("%s: пакет %d за %.1f мс", name, len(docs),
                         (time.monotonic() - started) * 1000)
            breaker.success()
            if time.monotonic() - reported >= 2:
                logger.info("%s: записано всього %d", name, total)
                reported = time.monotonic()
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
    search = await queue.consumer(SEARCH_QUEUE)
    relations = await queue.consumer(GRAPH_QUEUE)
    graph = Neo4jGraphAdapter(os.getenv("NEO4J_URI", "bolt://localhost:7687"), "neo4j",
                              os.getenv("NEO4J_PASSWORD", "autoengineers"))
    graph_ready = False

    async def to_mongo(docs):
        written = await insert_idempotent(cars, docs)
        await forward(queue, SEARCH_QUEUE, [d["review"] for d in docs])
        await forward(queue, GRAPH_QUEUE, [graph_row(d) for d in docs])
        return written

    async def to_search(reviews):
        await es.ensure_index()
        return await es.index_many([
            Review(UUID(r["review_id"]), UUID(r["model_id"]), r["title"],
                   r["content"], r["published_at"], r["rating"])
            for r in reviews])

    async def to_graph(rows):
        nonlocal graph_ready
        if not graph_ready:
            await graph.ensure_schema()
            await save_names(client.auto_engineers, graph)
            graph_ready = True
        await graph.upsert_batch(rows)
        return len(rows)

    control, settings, stats = Control(), dict(DEFAULTS), {}
    jobs = [consume(s, await queue.consumer(shard_queue(s)), to_mongo, CircuitBreaker(), stop, stats)
            for s in SHARD_NAMES]
    jobs.append(consume("elasticsearch", search, to_search, CircuitBreaker(), stop, stats))
    jobs.append(consume("neo4j", relations, to_graph, CircuitBreaker(), stop, stats))
    jobs.append(sync(control, "writer", settings, lambda: stats, stop))
    try:
        await asyncio.gather(*jobs)
    finally:
        await queue.close()
        await es.close()
        await graph.close()
        client.close()
        await control.close()


def main() -> None:
    logging_setup.setup("writer")
    asyncio.run(run())


if __name__ == "__main__":
    main()
