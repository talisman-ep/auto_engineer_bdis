"""Перевірка гарантій запису на живому кластері (окрема тимчасова база, потім видаляється).

    python -m backend.consistency_demo
"""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError

from backend.sharding import SHARDS, paused_balancer, prepare_collection, require_router, shard_counts

DB = "auto_engineers_consistency"
THREADS = 20


def doc(number: int, model_id: str | None = None) -> dict:
    model_id = model_id or f"{number:08x}-0000-0000-0000-000000000000"
    return {"_id": model_id, "model_id": model_id, "fuel_type": "Бензин", "horsepower": 100}


def key(item: dict) -> dict:
    return {"_id": item["_id"], "fuel_type": item["fuel_type"], "model_id": item["model_id"]}


def together(task, count: int = THREADS) -> list:
    """Запускає count потоків, які стартують одночасно."""
    barrier = Barrier(count)

    def run(number):
        barrier.wait()
        return task(number)

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(run, range(count)))


def insert(col, item: dict) -> bool:
    try:
        col.insert_one(dict(item))
        return True
    except DuplicateKeyError:
        return False


def experiments(col) -> None:
    first = doc(1)
    print("1. Повторний запис з тим самим id")
    print(f"   перший: {'записано' if insert(col, first) else 'відхилено'}, "
          f"другий: {'записано' if insert(col, first) else 'відхилено (DuplicateKeyError)'}, "
          f"документів: {col.count_documents({'_id': first['_id']})}")

    same = doc(2)
    results = together(lambda _: insert(col, same))
    print(f"2. {THREADS} одночасних записів з ОДНАКОВИМ id")
    print(f"   записано: {sum(results)}, відхилено: {THREADS - sum(results)}")

    results = together(lambda n: insert(col, doc(1000 + n)))
    print(f"3. {THREADS} одночасних записів з РІЗНИМИ id")
    print(f"   записано: {sum(results)}")

    print("4. Одночасна зміна одного документа (+1 з кожного потоку)")
    item = doc(3)
    insert(col, item)
    barrier = Barrier(THREADS)

    def read_then_write(_):
        value = col.find_one(key(item))["horsepower"]
        barrier.wait()  # усі вже прочитали старе значення
        col.update_one(key(item), {"$set": {"horsepower": value + 1}})

    together(read_then_write)
    naive = col.find_one(key(item))["horsepower"] - 100
    col.update_one(key(item), {"$set": {"horsepower": 100}})
    together(lambda _: col.update_one(key(item), {"$inc": {"horsepower": 1}}))
    atomic = col.find_one(key(item))["horsepower"] - 100
    col.update_one(key(item), {"$set": {"horsepower": 100}})

    def optimistic(_):
        retries = 0
        while True:
            value = col.find_one(key(item))["horsepower"]
            if col.update_one({**key(item), "horsepower": value},
                              {"$set": {"horsepower": value + 1}}).modified_count:
                return retries
            retries += 1

    retries = sum(together(optimistic))
    checked = col.find_one(key(item))["horsepower"] - 100
    print(f"   прочитав і записав: +{naive} з {THREADS} (зміни губляться)")
    print(f"   атомарний $inc: +{atomic} з {THREADS}")
    print(f"   перевірка старого значення з повтором: +{checked} з {THREADS}, повторів: {retries}")

    print("5. Однаковий _id, але ключі шардування ведуть на різні шарди")
    shared = "5a5a5a5a-0000-0000-0000-000000000000"
    a = {**doc(4, "11111111-0000-0000-0000-000000000000"), "_id": shared}
    b = {**doc(5, "bbbbbbbb-0000-0000-0000-000000000000"), "_id": shared}
    print(f"   перший: {'записано' if insert(col, a) else 'відхилено'}, "
          f"другий: {'записано' if insert(col, b) else 'відхилено'}, "
          f"документів з цим _id: {col.count_documents({'_id': shared})}")
    print("   MongoDB перевіряє унікальність _id лише в межах шарда. У застосунку _id = model_id,")
    print("   а model_id входить у ключ шардування, тому повтор завжди потрапляє на той самий шард.")


def main() -> None:
    with MongoClient(os.getenv("MONGO_DSN", "mongodb://localhost:27017"),
                     serverSelectionTimeoutMS=10000) as client:
        require_router(client)
        client.drop_database(DB)
        try:
            with paused_balancer(client):
                prepare_collection(client, DB, "cars", list(SHARDS))
            experiments(client[DB].cars)
            print(f"Розподіл по шардах: {shard_counts(client[DB].cars)}")
        finally:
            client.drop_database(DB)


if __name__ == "__main__":
    main()
