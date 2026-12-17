"""Раз на секунду збирає стан усіх вузлів для веб-сторінки."""
import asyncio
import contextlib
import logging
import os
import time

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import ReadPreference

from backend import logging_setup
from backend.infrastructure.control import DEFAULTS, Control
from backend.infrastructure.es_adapter import ElasticsearchReviewAdapter
from backend.infrastructure.neo4j_adapter import Neo4jGraphAdapter
from backend.infrastructure.rabbit_queue import GRAPH_QUEUE, SEARCH_QUEUE, RabbitQueue, shard_queue
from backend.infrastructure.shard_router import SHARD_NAMES, replica_summary, shard_dsn

logger = logging.getLogger("monitor")
QUEUES = [*(shard_queue(s) for s in SHARD_NAMES), SEARCH_QUEUE, GRAPH_QUEUE]


def written_per_second(before: dict, after: dict, seconds: float) -> int:
    """Лише по шардах, доступних в обох замірах, щоб відключення не давало від'ємних чисел."""
    delta = sum(after[s] - before[s] for s in after
                if after[s] is not None and before.get(s) is not None)
    return max(0, round(delta / seconds)) if seconds > 0 else 0


class Monitor:
    def __init__(self) -> None:
        self.control = Control()
        self.settings = dict(DEFAULTS)
        self.queue: RabbitQueue | None = None
        self.snapshot: dict = {}
        self._es = ElasticsearchReviewAdapter(os.getenv("ES_URL", "http://localhost:9200"))
        self._graph = Neo4jGraphAdapter(os.getenv("NEO4J_URI", "bolt://localhost:7687"), "neo4j",
                                        os.getenv("NEO4J_PASSWORD", "autoengineers"))
        self._shards = {
            s: AsyncIOMotorClient(shard_dsn(s), serverSelectionTimeoutMS=800, timeoutMS=1500)
            for s in SHARD_NAMES}
        self._up: dict[str, bool] = {}
        self._last: tuple[float, dict] = (time.monotonic(), {})
        self._full: set = set()
        self._replicas: dict[str, dict] = {}

    async def get_queue(self) -> RabbitQueue:
        if self.queue is None:
            queue = RabbitQueue()
            await asyncio.wait_for(queue.connect(), 3)
            for name in QUEUES:
                await queue.declare(name)
            self.queue = queue
        return self.queue

    def _mark(self, node: str, up: bool) -> None:
        if self._up.get(node, True) != up:
            if up:
                logger.info("%s знову доступний", node)
            else:
                logger.warning("%s недоступний", node)
        self._up[node] = up

    def _track(self, shard: str, state: dict) -> None:
        """Пише в лог зміну головної копії та кількості живих копій."""
        before = self._replicas.get(shard)
        if before is not None and before != state:
            level = logging.INFO if state["up"] == state["total"] else logging.WARNING
            logger.log(level, "%s: живих копій %d з %d, головна %s",
                       shard, state["up"], state["total"], state["primary"] or "відсутня")
        self._replicas[shard] = state

    async def _probe(self, node: str, operation):
        start = time.monotonic()
        try:
            value = await asyncio.wait_for(operation(), 2)
        except Exception:
            self._mark(node, False)
            return None
        self._mark(node, True)
        logger.debug("%s: відповідь за %.1f мс", node, (time.monotonic() - start) * 1000)
        return value

    async def _collect(self) -> dict:
        async def shard(name):
            cars = self._shards[name].auto_engineers.car_models
            return await self._probe(name, cars.estimated_document_count)

        async def replicas(name):
            try:
                status = await asyncio.wait_for(self._shards[name].admin.command(
                    "replSetGetStatus", read_preference=ReadPreference.PRIMARY_PREFERRED), 2)
            except Exception:
                return None
            state = replica_summary(status)
            self._track(name, state)
            return state

        async def es_count():
            return (await self._es._connection().count(index=self._es.index_name))["count"]

        async def depth(name):
            async def read():
                return await (await self.get_queue()).depth(name)
            return await self._probe(f"черга {name}", read)

        async def stats(name):
            try:
                return await self.control.get_stats(name)
            except Exception:
                return None

        async def redis_settings():
            stored = await self.control.read()
            self.settings.update(stored)
            return True

        redis_ok = await self._probe("redis", redis_settings) is not None
        counts = dict(zip(SHARD_NAMES, await asyncio.gather(*map(shard, SHARD_NAMES))))
        copies = dict(zip(SHARD_NAMES, await asyncio.gather(*map(replicas, SHARD_NAMES))))
        depths = dict(zip(QUEUES, [await depth(name) for name in QUEUES]))
        if self.queue is not None and any(n is None for n in depths.values()):
            # З'єднання могло зламатися під навантаженням: наступного разу підключимось заново
            broken, self.queue = self.queue, None
            with contextlib.suppress(Exception):
                await asyncio.wait_for(broken.close(), 3)
        es, neo4j_cars, producer, reader, writer = await asyncio.gather(
            self._probe("elasticsearch", es_count),
            self._probe("neo4j", self._graph.count_cars),
            stats("producer"), stats("reader"), stats("writer"))

        now = time.monotonic()
        speed = written_per_second(self._last[1], counts, now - self._last[0])
        self._last = (now, counts)

        limit = self.settings["queue_limit"]
        full = {name for name, n in depths.items() if n is not None and n >= limit * 0.9}
        for name in full - self._full:
            logger.error("Черга %s майже повна (%d з %d): потрібна дія адміністратора",
                         name, depths[name], limit)
        self._full = full
        return {"settings": self.settings, "redis": redis_ok, "shards": counts, "replicas": copies,
                "queues": depths, "elasticsearch": es, "neo4j": neo4j_cars, "written_per_second": speed,
                "full_queues": sorted(full), "producer": producer, "reader": reader,
                "writer": writer}

    async def run(self) -> None:
        while True:
            start = time.monotonic()
            try:
                self.snapshot = await self._collect()
            except Exception:
                logger.exception("Не вдалося зібрати стан системи")
            logging_setup.set_level(self.settings["log_level"])
            await asyncio.sleep(max(0.1, 1 - (time.monotonic() - start)))

    async def close(self) -> None:
        if self.queue is not None:
            await self.queue.close()
        for client in self._shards.values():
            client.close()
        await self._es.close()
        await self._graph.close()
        await self.control.close()