"""Часткове та повне видалення даних з усіх сховищ.

Без --yes лише показує, скільки буде видалено.
  python -m backend.purge --all --yes                  усі авто
  python -m backend.purge --brand BMW --yes            авто одного виробника
  python -m backend.purge --year-to 2000 --yes         випущені до 2000 року включно
  python -m backend.purge --limit 10000 --yes          будь-які 10 000 авто
Довідники (виробники, інженери, технології) лишаються.
"""
import argparse
import asyncio
import os
import time

from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import MongoClient

from backend import sharding
from backend.infrastructure.control import Control
from backend.infrastructure.es_adapter import ElasticsearchReviewAdapter
from backend.infrastructure.mongo_adapter import MongoCarAdapter, brand_id
from backend.infrastructure.neo4j_adapter import Neo4jGraphAdapter
from backend.infrastructure.rabbit_queue import GRAPH_QUEUE, SEARCH_QUEUE, RabbitQueue, shard_queue
from backend.infrastructure.shard_router import SHARD_NAMES

BATCH = 2000
QUEUES = [*(shard_queue(s) for s in SHARD_NAMES), SEARCH_QUEUE, GRAPH_QUEUE]
DELETE_CARS = "UNWIND $ids AS id MATCH (c:Car {id: id}) DETACH DELETE c"
DELETE_SOME = "MATCH (c:Car) WITH c LIMIT 10000 DETACH DELETE c RETURN count(*) AS total"


def build_query(args) -> dict:
    query = {}
    if args.brand:
        query["manufacturer_id"] = brand_id(args.brand)
    if args.year_to:
        query["release_year"] = {"$lte": args.year_to}
    return query


async def open_queue() -> RabbitQueue:
    queue = RabbitQueue()
    await queue.connect()
    for name in QUEUES:
        await queue.declare(name)
    return queue


async def wait_empty(queue) -> None:
    """Інакше пакети з черги повернуть щойно видалені авто."""
    for _ in range(60):
        if not any([await queue.depth(name) for name in QUEUES]):
            return
        await asyncio.sleep(1)
    raise SystemExit("Черги не порожні. Дочекайтеся запису й запустіть ще раз.")


async def delete_all(dsn, es, graph, queue) -> None:
    for name in QUEUES:
        print(f"черга {name}: прибрано пакетів {await queue.purge(name)}", flush=True)
    await es._connection().indices.delete(index=es.index_name, ignore_unavailable=True)
    await es.ensure_index()
    print("Elasticsearch: індекс очищено", flush=True)
    while (await graph._run(DELETE_SOME, write=True))[0]["total"]:
        pass
    print("Neo4j: авто видалено", flush=True)
    # drop звільняє місце одразу; шардування після нього налаштовується заново
    with MongoClient(dsn) as client:
        client[sharding.DB_NAME].car_models.drop()
        sharding.init_cluster(client)
    repo = MongoCarAdapter(dsn)
    await repo.ensure_indexes()
    repo.close()
    print("MongoDB: колекцію очищено, 12 чанків створено заново", flush=True)


async def delete_part(cars, es, graph, query: dict, limit: int) -> None:
    done = 0
    while not limit or done < limit:
        size = min(BATCH, limit - done) if limit else BATCH
        ids = [doc["_id"] async for doc in cars.find(query, {"_id": 1}).limit(size)]
        if not ids:
            break
        # MongoDB останньою: якщо перервати, повторний запуск знайде ці авто знову
        await es._connection().delete_by_query(
            index=es.index_name, query={"terms": {"model_id": ids}},
            conflicts="proceed", refresh=True)
        await graph._run(DELETE_CARS, write=True, ids=ids)
        done += (await cars.delete_many({"_id": {"$in": ids}})).deleted_count
        print(f"видалено {done}", flush=True)


async def run(args) -> None:
    dsn = os.getenv("MONGO_DSN", "mongodb://localhost:27017").split("/?")[0]
    client = AsyncIOMotorClient(dsn)
    cars = client[sharding.DB_NAME].car_models
    query = build_query(args)
    total = await cars.count_documents(query)
    if args.limit:
        total = min(total, args.limit)
    print(f"Під видалення: {total} авто", flush=True)
    if not args.yes:
        print("Нічого не видалено. Щоб видалити, додайте --yes")
        client.close()
        return
    control = Control()
    es = ElasticsearchReviewAdapter(os.getenv("ES_URL", "http://localhost:9200"))
    graph = Neo4jGraphAdapter(os.getenv("NEO4J_URI", "bolt://localhost:7687"), "neo4j",
                              os.getenv("NEO4J_PASSWORD", "autoengineers"))
    queue = await open_queue()
    started = time.monotonic()
    try:
        await control.update({"running": False, "read_rate": 0})
        await asyncio.sleep(3)
        if args.all:
            await delete_all(dsn, es, graph, queue)
        else:
            await wait_empty(queue)
            await delete_part(cars, es, graph, query, args.limit)
        print(f"Готово за {time.monotonic() - started:.0f} с", flush=True)
    finally:
        await queue.close()
        await es.close()
        await graph.close()
        await control.close()
        client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Видалення даних з усіх сховищ")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--brand")
    parser.add_argument("--year-to", type=int)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()
    part = args.brand or args.year_to or args.limit
    if bool(args.all) == bool(part):
        parser.error("вкажіть або --all, або --brand / --year-to / --limit")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
