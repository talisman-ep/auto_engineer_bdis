"""Одноразове перенесення вже записаних у MongoDB авто в Neo4j.

Запуск: docker compose run --rm writer python -m backend.graph_sync
Повторний запуск безпечний (MERGE).
"""
import asyncio
import os
import time

from motor.motor_asyncio import AsyncIOMotorClient

from backend.graph_rows import graph_row, save_names
from backend.infrastructure.neo4j_adapter import Neo4jGraphAdapter

BATCH = 1000


async def run() -> None:
    client = AsyncIOMotorClient(os.getenv("MONGO_DSN", "mongodb://localhost:27017"))
    db = client.auto_engineers
    graph = Neo4jGraphAdapter(os.getenv("NEO4J_URI", "bolt://localhost:7687"), "neo4j",
                              os.getenv("NEO4J_PASSWORD", "autoengineers"))
    started, done, rows = time.monotonic(), 0, []
    try:
        await graph.ensure_schema()
        await save_names(db, graph)
        async for doc in db.car_models.find({}, {"review": 0}, batch_size=BATCH):
            rows.append(graph_row(doc))
            if len(rows) == BATCH:
                await graph.upsert_batch(rows)
                done, rows = done + BATCH, []
                if done % 10000 == 0:
                    print(f"перенесено {done}, {time.monotonic() - started:.0f} с", flush=True)
        await graph.upsert_batch(rows)
        done += len(rows)
        print(f"Готово: {done} авто за {time.monotonic() - started:.0f} с; "
              f"у графі {await graph.count_cars()}", flush=True)
    finally:
        await graph.close()
        client.close()


if __name__ == "__main__":
    asyncio.run(run())
