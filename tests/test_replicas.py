import unittest
from unittest import mock

from backend import sharding
from backend.infrastructure.shard_router import replica_summary, shard_dsn


class FakeSet:
    def __init__(self) -> None:
        self.config = {"version": 1, "members": [{"_id": 0, "host": "shard1:27017"}]}
        self.reconfigs = 0

    def client(self, host):
        fake = self

        class Admin:
            def command(self, name, value=None):
                if name == "hello":
                    return {"primary": "shard1:27017"}
                if name == "replSetGetConfig":
                    return {"config": {**fake.config, "members": list(fake.config["members"])}}
                if name == "replSetReconfig":
                    fake.config, fake.reconfigs = value, fake.reconfigs + 1
                    return {"ok": 1}
                return {"members": [{"name": m["host"], "stateStr": "SECONDARY"}
                                    for m in fake.config["members"]]}

        client = mock.MagicMock()
        client.__enter__.return_value.admin = Admin()
        return client


class ReplicaTests(unittest.TestCase):
    def test_member_is_added_once(self) -> None:
        fake = FakeSet()
        with mock.patch.object(sharding, "direct", fake.client):
            sharding.add_member("shard1", "shard1b")
            sharding.add_member("shard1", "shard1b")
        self.assertEqual(fake.reconfigs, 1)
        self.assertEqual(fake.config["version"], 2)
        self.assertEqual([m["_id"] for m in fake.config["members"]], [0, 1])

    def test_summary_without_primary(self) -> None:
        status = {"members": [{"name": "shard1:27017", "health": 0, "stateStr": "(not reachable)"},
                              {"name": "shard1b:27017", "health": 1, "stateStr": "SECONDARY"},
                              {"name": "shard1c:27017", "health": 0, "stateStr": "(not reachable)"}]}
        self.assertEqual(replica_summary(status), {"up": 1, "total": 3, "primary": None})

    def test_dsn_lists_all_copies(self) -> None:
        self.assertIn("shard2:27017,shard2b:27017,shard2c:27017", shard_dsn("shard2"))
        self.assertIn("replicaSet=rsShard2", shard_dsn("shard2"))


if __name__ == "__main__":
    unittest.main()
