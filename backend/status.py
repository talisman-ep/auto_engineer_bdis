"""Один зріз стану: черги, документи на кожному шарді, документи в пошуку."""
import asyncio
import os

from motor.motor_asyncio import AsyncIOMotorClient

from backend.infrastructure.es_adapter import ElasticsearchReviewAdapter
from backend.infrastructure.rabbit_queue import GRAPH_QUEUE, SEARCH_QUEUE, RabbitQueue, shard_queue
from backend.infrastructure.shard_router import SHARD_NAMES


async def shard_count(shard: str):
    client = AsyncIOMotorClient(f"mongodb://{shard}:27017/?directConnection=true",
                                serverSelectionTimeoutMS=1500, timeoutMS=3000)
    try:
        return await client.auto_engineers.car_models.estimated_document_count()
    except Exception:
        return "НЕДОСТУПНИЙ"
    finally:
        client.close()


async def run() -> None:
    queue = RabbitQueue()
    await queue.connect()
    for name in [*(shard_queue(s) for s in SHARD_NAMES), SEARCH_QUEUE, GRAPH_QUEUE]:
        await queue.declare(name)
        print(f"черга {name}: {await queue.depth(name)} пакетів")
    await queue.close()
    for shard in SHARD_NAMES:
        print(f"{shard}: {await shard_count(shard)} документів")
    es = ElasticsearchReviewAdapter(os.getenv("ES_URL", "http://localhost:9200"))
    try:
        result = await es._connection().count(index=es.index_name)
        print(f"elasticsearch: {result['count']} оглядів")
    except Exception:
        print("elasticsearch: НЕДОСТУПНИЙ")
    await es.close()


if __name__ == "__main__":
    asyncio.run(run())
