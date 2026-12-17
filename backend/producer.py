"""Генератор -> черги RabbitMQ. Гальмує, коли черги не приймають дані (backpressure).

Працює постійно; пуск, зупинка і швидкість задаються з веб-сторінки.
"""
import asyncio
import logging
import os
import signal
import time
from collections import defaultdict

from motor.motor_asyncio import AsyncIOMotorClient

from backend import logging_setup
from backend.generator import CarGenerator
from backend.infrastructure.control import DEFAULTS, Control
from backend.infrastructure.mongo_adapter import MongoCarAdapter, _to_doc
from backend.infrastructure.rabbit_queue import QueueFull, RabbitQueue, shard_queue
from backend.infrastructure.shard_router import SHARD_NAMES, ShardRouter
from backend.sync import pause, sync

logger = logging.getLogger("producer")


def make_doc(bundle) -> dict:
    doc = _to_doc(bundle.car_model, "model_id")
    doc["engineer_ids"] = [str(e.engineer_id) for e in bundle.engineers]
    doc["technology_ids"] = [str(t.tech_id) for t in bundle.technologies]
    doc["review"] = _to_doc(bundle.review, "review_id")
    doc["review"].pop("_id")
    return doc


def next_rate(current: float, target: int, fill: float, rejected: bool) -> float:
    """fill - заповненість найповнішої черги, 0..1."""
    if rejected:
        return max(10, current / 2)
    if fill > 0.7:
        return max(10, current * 0.8)
    return min(target, current * 1.1 + 1)


async def save_references(generator: CarGenerator, dsn: str) -> None:
    repo = MongoCarAdapter(dsn)
    try:
        for item in generator.brands:
            await repo.upsert_manufacturer(item)
        for item in generator.engineers:
            await repo.upsert_engineer(item)
        for item in generator.technologies:
            await repo.upsert_technology(item)
    except Exception as exc:
        logger.warning("Довідники зараз не збережено: %s", type(exc).__name__)
    finally:
        repo.close()


async def produce(queue, router, generator, settings: dict, stats: dict, stop) -> None:
    pending: dict[str, list[dict]] = {}
    rate, last_report, was_running = 0.0, time.monotonic(), False
    while not stop.is_set():
        tick = time.monotonic()
        running, target = settings["running"], settings["write_rate"]
        if running != was_running:
            logger.info("Генератор %s (ціль %d/с)", "запущено" if running else "зупинено", target)
            rate, was_running = float(target), running
        if not running and not pending:
            stats.update(current_rate=0, rejected=False)
            await pause(stop, 0.2)
            continue
        if not pending:
            size = max(1, int(rate) // 10)
            groups = defaultdict(list)
            for _ in range(size):
                doc = make_doc(generator.generate())
                groups[router.shard_for(doc)].append(doc)
            pending = dict(groups)
            stats["generated"] += size
        size = sum(map(len, pending.values()))
        rejected = False
        # Те, що не прийнято, лишається в pending і відправляється знову
        for shard in list(pending):
            try:
                await queue.publish(shard_queue(shard), pending[shard])
                stats["sent"] += len(pending.pop(shard))
            except QueueFull:
                rejected = True
                if tick - last_report >= 2:
                    logger.error("ЧЕРГА %s ПЕРЕПОВНЕНА: потрібна дія адміністратора",
                                 shard_queue(shard))
            except Exception as exc:
                rejected = True
                if tick - last_report >= 2:
                    logger.warning("RabbitMQ недоступний: %s", type(exc).__name__)
        fill = 0.0
        try:
            counts = [await queue.depth(shard_queue(s)) for s in SHARD_NAMES]
            fill = max(counts) / settings["queue_limit"]
        except Exception:
            rejected = True
        rate = next_rate(rate, target, fill, rejected)
        stats.update(current_rate=round(rate), rejected=rejected,
                     pending=sum(map(len, pending.values())))
        if tick - last_report >= 2:
            logger.info("відправлено=%d ціль=%d/с зараз=%d/с заповненість=%.0f%%",
                        stats["sent"], target, rate, fill * 100)
            last_report = tick
        await pause(stop, 1.0 if rejected else max(0, size / rate - (time.monotonic() - tick)))
    logger.info("Зупинка: відправлено %d, не відправлено %d",
                stats["sent"], sum(map(len, pending.values())))


async def run() -> None:
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)

    dsn = os.getenv("MONGO_DSN", "mongodb://localhost:27017")
    client = AsyncIOMotorClient(dsn, serverSelectionTimeoutMS=5000)
    router = await ShardRouter.load(client)
    client.close()
    queue = RabbitQueue()
    await queue.connect()
    for shard in SHARD_NAMES:
        await queue.declare(shard_queue(shard))
    generator = CarGenerator()
    references = asyncio.create_task(save_references(generator, dsn))

    control = Control()
    settings = dict(DEFAULTS)
    stats = {"generated": 0, "sent": 0, "current_rate": 0, "rejected": False, "pending": 0}
    syncing = asyncio.create_task(sync(control, "producer", settings, lambda: stats, stop))
    try:
        await produce(queue, router, generator, settings, stats, stop)
    finally:
        stop.set()
        references.cancel()
        await syncing
        await control.close()
        await queue.close()


def main() -> None:
    logging_setup.setup("producer")
    asyncio.run(run())


if __name__ == "__main__":
    main()
