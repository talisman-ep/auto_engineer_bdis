"""Тіньове навантаження читанням: пошук оглядів і каталог із заданою швидкістю."""
import asyncio
import logging
import os
import random
import signal
import time
from collections import deque

from backend import logging_setup
from backend.application.dtos import CarFilterDTO
from backend.application.services import ReviewSearchService
from backend.generator import KEYWORDS, TECH_GROUPS
from backend.infrastructure.control import DEFAULTS, Control
from backend.infrastructure.es_adapter import ElasticsearchReviewAdapter
from backend.infrastructure.mongo_adapter import MongoCarAdapter
from backend.infrastructure.redis_adapter import RedisCacheAdapter
from backend.model_profiles import BODY_TYPES, BRANDS, FUEL_TYPES
from backend.sync import pause, sync

logger = logging.getLogger("reader")

WORDS = sorted({*KEYWORDS, *(b[0] for b in BRANDS), *BODY_TYPES, *FUEL_TYPES,
                *(name for group in TECH_GROUPS.values() for name in group)})
REPEAT_SHARE = 0.15  # за умовою повторів не більше 20%
MAX_IN_FLIGHT = 100


class QueryPicker:
    def __init__(self, rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()
        self._history: deque = deque(maxlen=500)
        self._seen: set = set()
        self.total = 0
        self.repeats = 0

    def _new(self) -> tuple:
        if self._rng.random() < 0.5:
            words = self._rng.sample(WORDS, self._rng.randint(1, 3))
            return "search", " ".join(sorted(words))
        return ("catalog", self._rng.choice([None, *BODY_TYPES]),
                self._rng.choice([None, *FUEL_TYPES]),
                self._rng.choice([None, *range(1995, 2027)]), self._rng.randrange(0, 200, 20))

    def next(self) -> tuple:
        self.total += 1
        if self._history and self._rng.random() < REPEAT_SHARE:
            self.repeats += 1
            return self._rng.choice(self._history)
        if len(self._seen) > 50_000:
            self._seen.clear()
        query = self._new()
        for _ in range(20):
            if query not in self._seen:
                break
            query = self._new()
        self._seen.add(query)
        self._history.append(query)
        return query


def percentile(values, share: float) -> float:
    ordered = sorted(values)
    return ordered[int((len(ordered) - 1) * share)] if ordered else 0.0


async def run() -> None:
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)

    mongo = MongoCarAdapter(os.getenv("MONGO_DSN", "mongodb://localhost:27017"))
    es = ElasticsearchReviewAdapter(os.getenv("ES_URL", "http://localhost:9200"))
    cache = RedisCacheAdapter(os.getenv("REDIS_URL", "redis://localhost:6379/0"))
    search = ReviewSearchService(review_repo=es, cache=cache)
    picker = QueryPicker()
    control = Control()
    settings = dict(DEFAULTS)
    latencies: deque = deque(maxlen=500)
    counters = {"done": 0, "found": 0, "empty": 0, "errors": 0, "skipped": 0, "cache_hits": 0}
    in_flight: set = set()

    async def one(query: tuple) -> None:
        start = time.monotonic()
        try:
            if query[0] == "search":
                result = await asyncio.wait_for(search.search(query[1]), 5)
                items = result.items
                counters["cache_hits"] += result.cache_status == "hit"
            else:
                _, body, fuel, year, offset = query
                items = await asyncio.wait_for(
                    mongo.filter_cars(CarFilterDTO(body, fuel, year, 20, offset)), 5)
            counters["found" if items else "empty"] += 1
            ms = (time.monotonic() - start) * 1000
            latencies.append(ms)
            logger.debug("%s -> %d результатів за %.1f мс", query, len(items), ms)
        except Exception as exc:
            counters["errors"] += 1
            logger.debug("%s -> помилка %s", query, type(exc).__name__)
        counters["done"] += 1

    def stats() -> dict:
        return {**counters, "in_flight": len(in_flight), "at": time.monotonic(),
                "p50_ms": round(percentile(latencies, 0.5), 1),
                "p95_ms": round(percentile(latencies, 0.95), 1),
                "repeat_percent": round(100 * picker.repeats / picker.total, 1) if picker.total else 0}

    syncing = asyncio.create_task(sync(control, "reader", settings, stats, stop))
    budget, last, reported, errors_before = 0.0, time.monotonic(), time.monotonic(), 0
    while not stop.is_set():
        now = time.monotonic()
        budget = min(budget + (now - last) * settings["read_rate"], 100)
        last = now
        while budget >= 1:
            budget -= 1
            if len(in_flight) >= MAX_IN_FLIGHT:
                counters["skipped"] += 1
                continue
            task = asyncio.create_task(one(picker.next()))
            in_flight.add(task)
            task.add_done_callback(in_flight.discard)
        if now - reported >= 5 and settings["read_rate"]:
            s = stats()
            logger.info("читання: виконано=%d p95=%.0f мс повторів=%.0f%%",
                        s["done"], s["p95_ms"], s["repeat_percent"])
            if s["errors"] > errors_before:
                logger.warning("читання: %d помилок за останні 5 с", s["errors"] - errors_before)
            errors_before, reported = s["errors"], now
        await pause(stop, 0.05)

    if in_flight:
        await asyncio.wait(in_flight, timeout=5)
    await syncing
    await control.close()
    mongo.close()
    await es.close()
    await cache.close()


def main() -> None:
    logging_setup.setup("reader")
    asyncio.run(run())


if __name__ == "__main__":
    main()
