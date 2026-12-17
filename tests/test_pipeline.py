import unittest

from bson import MaxKey, MinKey
from pymongo.errors import BulkWriteError

from backend.application.circuit_breaker import CircuitBreaker
from backend.infrastructure.shard_router import ShardRouter
from backend.producer import next_rate
from backend.writer import insert_idempotent


class BreakerTest(unittest.TestCase):
    def test_opens_then_recovers(self):
        now = [0.0]
        breaker = CircuitBreaker(failures=2, base_delay=2, clock=lambda: now[0])
        breaker.failure()
        self.assertEqual(breaker.state, "closed")
        breaker.failure()
        self.assertEqual(breaker.state, "open")
        now[0] = 10
        self.assertEqual(breaker.state, "half_open")
        breaker.success()
        self.assertEqual(breaker.state, "closed")


class RouterTest(unittest.TestCase):
    def test_routes_by_range(self):
        low = {"fuel_type": MinKey(), "model_id": MinKey()}
        mid = {"fuel_type": "Бензин", "model_id": "5"}
        high = {"fuel_type": MaxKey(), "model_id": MaxKey()}
        router = ShardRouter([{"min": low, "max": mid, "shard": "shard1"},
                              {"min": mid, "max": high, "shard": "shard2"}])
        doc = {"_id": "1", "fuel_type": "Бензин"}
        self.assertEqual(router.shard_for({**doc, "model_id": "1"}), "shard1")
        self.assertEqual(router.shard_for({**doc, "model_id": "9"}), "shard2")


class BackpressureTest(unittest.TestCase):
    def test_rate_drops_and_recovers(self):
        self.assertEqual(next_rate(1000, 1000, 0, rejected=True), 500)
        self.assertEqual(next_rate(1000, 1000, 0.9, rejected=False), 800)
        self.assertGreater(next_rate(500, 1000, 0.1, rejected=False), 500)


class IdempotencyTest(unittest.IsolatedAsyncioTestCase):
    async def test_duplicates_are_not_errors(self):
        class Collection:
            async def insert_many(self, docs, ordered):
                raise BulkWriteError({"writeErrors": [{"code": 11000}]})

        self.assertEqual(await insert_idempotent(Collection(), [{}, {}]), 1)


if __name__ == "__main__":
    unittest.main()
