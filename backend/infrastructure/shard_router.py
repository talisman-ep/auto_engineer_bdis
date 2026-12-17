"""Визначає, на який шард потрапить документ, щоб покласти його в потрібну чергу."""
from bson import MaxKey, MinKey

SHARD_NAMES = ("shard1", "shard2", "shard3")
REPLICA_SETS = {f"shard{i}": f"rsShard{i}" for i in range(1, 4)}
# Три копії кожного шарда: shard1, shard1b, shard1c
SHARD_MEMBERS = {shard: (shard, f"{shard}b", f"{shard}c") for shard in SHARD_NAMES}


def shard_dsn(shard: str) -> str:
    """Підключення до всього набору реплік: працює і тоді, коли одна копія лежить."""
    hosts = ",".join(f"{host}:27017" for host in SHARD_MEMBERS[shard])
    return f"mongodb://{hosts}/?replicaSet={REPLICA_SETS[shard]}&readPreference=primaryPreferred"


def replica_summary(status: dict) -> dict:
    """Скільки копій живі та яка з них головна (з відповіді replSetGetStatus)."""
    members = status.get("members", [])
    alive = [m for m in members if m.get("health") == 1 and m.get("stateStr") in ("PRIMARY", "SECONDARY")]
    primary = next((m["name"].split(":")[0] for m in alive if m["stateStr"] == "PRIMARY"), None)
    return {"up": len(alive), "total": len(members), "primary": primary}


def _rank(value):
    if isinstance(value, MinKey):
        return (0, "")
    if isinstance(value, MaxKey):
        return (2, "")
    return (1, value)


def _key(doc: dict):
    return (_rank(doc["fuel_type"]), _rank(doc["model_id"]))


class ShardRouter:
    def __init__(self, chunks: list[dict]) -> None:
        if not chunks:
            raise RuntimeError("Немає даних про чанки: кластер не ініціалізований")
        self._chunks = [(_key(c["min"]), _key(c["max"]), c["shard"]) for c in chunks]

    def shard_for(self, doc: dict) -> str:
        key = _key(doc)
        for low, high, shard in self._chunks:
            if low <= key < high:
                return shard
        raise LookupError(f"Не знайдено чанк для {doc['_id']}")

    @classmethod
    async def load(cls, client, namespace: str = "auto_engineers.car_models") -> "ShardRouter":
        meta = await client.config.collections.find_one({"_id": namespace})
        if meta is None:
            raise RuntimeError(f"Колекція {namespace} не шардована")
        chunks = await client.config.chunks.find({"uuid": meta["uuid"]}).to_list(None)
        return cls(chunks)
