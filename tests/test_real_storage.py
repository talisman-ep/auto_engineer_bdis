"""Запис і пошук у справжніх MongoDB та Elasticsearch (потрібен запущений docker compose)."""
import os
import unittest
from datetime import datetime, timezone
from uuid import uuid4

import bson
from motor.motor_asyncio import AsyncIOMotorClient

from backend.domain.entities import Review
from backend.generator import CarGenerator
from backend.infrastructure.es_adapter import ElasticsearchReviewAdapter
from backend.infrastructure.shard_router import SHARD_NAMES, ShardRouter, shard_dsn
from backend.producer import make_doc


@unittest.skipUnless(os.getenv("MONGO_DSN"), "MONGO_DSN не задано")
class ShardWriteTests(unittest.IsolatedAsyncioTestCase):
    async def test_document_lands_on_the_shard_chosen_by_key(self):
        mongos = AsyncIOMotorClient(os.environ["MONGO_DSN"])
        shards = {name: AsyncIOMotorClient(shard_dsn(name)) for name in SHARD_NAMES}
        doc = make_doc(CarGenerator().generate())
        cars = mongos.auto_engineers.car_models
        try:
            expected = (await ShardRouter.load(mongos)).shard_for(doc)
            await cars.insert_one(dict(doc))
            found = {name: await client.auto_engineers.car_models.find_one({"_id": doc["_id"]})
                     for name, client in shards.items()}
            stored = bson.decode(bson.encode(doc))  # MongoDB зберігає час з точністю до мілісекунд
            self.assertEqual(found.pop(expected), stored)  # на своєму шарді, без втрат
            self.assertEqual(list(found.values()), [None, None])  # на інших його немає
        finally:
            await cars.delete_one({"_id": doc["_id"]})
            mongos.close()
            for client in shards.values():
                client.close()


@unittest.skipUnless(os.getenv("ES_URL"), "ES_URL не задано")
class SearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.es = ElasticsearchReviewAdapter(os.environ["ES_URL"], f"test_{uuid4().hex}")
        self.marker = f"marker{uuid4().hex}"
        self.review = Review(uuid4(), uuid4(), "Тестовий огляд", f"Унікальна позначка {self.marker} у тексті.",
                             datetime.now(timezone.utc), 7.5)
        await self.es.create(self.review)

    async def asyncTearDown(self):
        await self.es._connection().indices.delete(index=self.es.index_name, ignore_unavailable=True)
        await self.es.close()

    async def test_written_document_is_found_and_highlighted(self):
        items = await self.es.search_full_text(self.marker)
        self.assertEqual([item.review_id for item in items], [self.review.review_id])
        self.assertIn(f"<em>{self.marker}</em>", items[0].snippet)

    async def test_missing_marker_gives_empty_result(self):
        self.assertEqual(await self.es.search_full_text(f"absent{uuid4().hex}"), [])


if __name__ == "__main__":
    unittest.main()
