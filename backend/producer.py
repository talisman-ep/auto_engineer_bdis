"""Генератор -> черги RabbitMQ. Гальмує, коли черги не приймають дані (backpressure)."""
import argparse
import asyncio
import logging
import os
import signal
import time
from collections import defaultdict

from motor.motor_asyncio import AsyncIOMotorClient

from backend.generator import CarGenerator
from backend.infrastructure.mongo_adapter import MongoCarAdapter, _to_doc
from backend.infrastructure.rabbit_queue import MAX_BATCHES, QueueFull, RabbitQueue, shard_queue
from backend.infrastructure.shard_router import SHARD_NAMES, ShardRouter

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
        logger.warning("Довідники зараз не збережено: %s", exc)
    finally:
        repo.close()


async def run(target: int, count: int) -> None:
    dsn = os.getenv("MONGO_DSN", "mongodb://localhost:27017")
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)

    client = AsyncIOMotorClient(dsn, serverSelectionTimeoutMS=5000)
    router = await ShardRouter.load(client)
    client.close()
    queue = RabbitQueue()
    await queue.connect()
    for shard in SHARD_NAMES:
        await queue.declare(shard_queue(shard))
    generator = CarGenerator()
    await save_references(generator, dsn)

    pending: dict[str, list[dict]] = {}
    rate, generated, sent, fill = float(target), 0, 0, 0.0
    last_report = time.monotonic()
    while not stop.is_set():
        tick = time.monotonic()
        if not pending:
            if count and generated >= count:
                break
            size = max(1, int(rate) // 10)
            if count:
                size = min(size, count - generated)
            groups = defaultdict(list)
            for _ in range(size):
                doc = make_doc(generator.generate())
                groups[router.shard_for(doc)].append(doc)
            pending, generated = dict(groups), generated + size
        size = sum(map(len, pending.values()))
        rejected = False
        # Те, що не прийнято, лишається в pending і відправляється знову
        for shard in list(pending):
            try:
                await queue.publish(shard_queue(shard), pending[shard])
                sent += len(pending.pop(shard))
            except QueueFull:
                rejected = True
                logger.error("ЧЕРГА %s ПЕРЕПОВНЕНА: потрібна увага адміністратора", shard)
            except Exception as exc:
                rejected = True
                logger.warning("RabbitMQ недоступний: %s", exc)
        try:
            counts = [await queue.depth(shard_queue(s)) for s in SHARD_NAMES]
            fill = max(counts) / MAX_BATCHES
        except Exception:
            rejected = True
        rate = next_rate(rate, target, fill, rejected)
        if tick - last_report >= 2:
            logger.info("відправлено=%d ціль=%d/с зараз=%d/с заповненість=%.0f%%",
                        sent, target, rate, fill * 100)
            last_report = tick
        pause = 1.0 if rejected else max(0, size / rate - (time.monotonic() - tick))
        await asyncio.sleep(pause)

    left = sum(map(len, pending.values()))
    logger.info("Зупинка: відправлено %d, не відправлено %d", sent, left)
    await queue.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rate", type=int, default=100)
    parser.add_argument("--count", type=int, default=0, help="0 = без обмеження")
    args = parser.parse_args()
    if not 10 <= args.rate <= 5000 or args.count < 0:
        parser.error("rate 10..5000, count >= 0")
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    logging.getLogger("aio_pika").setLevel(logging.WARNING)
    asyncio.run(run(args.rate, args.count))


if __name__ == "__main__":
    main()
