"""Перенесення даних з MongoDB у реляційну базу (інша СУБД або інший сервер) через ORM.

    python -m backend.migrate --to sqlite:////app/logs/export.db --limit 5000
    python -m backend.migrate --to postgresql+psycopg://postgres:autoengineers@postgres:5432/auto_engineers

Міграцію можна переривати й запускати повторно: уже перенесені авто пропускаються.
"""
import argparse
import os
import time

from pymongo import MongoClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from backend.orm.models import Base, Car, Engineer, Manufacturer, Review, Technology

REFERENCES = (("manufacturers", Manufacturer), ("engineers", Engineer), ("technologies", Technology))
ID_FIELDS = {Manufacturer: "manufacturer_id", Engineer: "engineer_id", Technology: "tech_id"}
CAR_FIELDS = ("manufacturer_id", "model_name", "body_type", "fuel_type", "release_year",
              "horsepower", "acceleration_0_100", "drivetrain", "video_review_url")
REVIEW_FIELDS = ("title", "content", "published_at", "rating")


def copy_references(session: Session, source) -> dict:
    """Довідники малі, тому переносяться повністю; merge оновлює вже наявні."""
    cache = {}
    for collection, model in REFERENCES:
        for doc in source[collection].find():
            values = {column.name: doc[column.name]
                      for column in model.__table__.columns if column.name != "id"}
            item = session.merge(model(id=doc[ID_FIELDS[model]], **values))
            cache[item.id] = item
    session.commit()
    return cache


def to_car(doc: dict, references: dict) -> Car:
    car = Car(id=doc["_id"], **{name: doc[name] for name in CAR_FIELDS})
    car.engineers = [references[i] for i in dict.fromkeys(doc.get("engineer_ids", []))]
    car.technologies = [references[i] for i in dict.fromkeys(doc.get("technology_ids", []))]
    review = doc.get("review")
    if review:
        car.review = Review(id=review["review_id"], **{name: review[name] for name in REVIEW_FIELDS})
    return car


def copy_batch(session: Session, docs: list[dict], references: dict) -> int:
    """Одна транзакція на пакет: або переноситься весь, або нічого."""
    existing = set(session.scalars(select(Car.id).where(Car.id.in_([d["_id"] for d in docs]))))
    fresh = [to_car(d, references) for d in docs if d["_id"] not in existing]
    session.add_all(fresh)
    session.commit()
    return len(fresh)


def read_batches(cars, batch_size: int, limit: int | None):
    """Читання порціями за _id: пам'ять не росте разом із кількістю даних."""
    last, read = "", 0
    while limit is None or read < limit:
        size = batch_size if limit is None else min(batch_size, limit - read)
        docs = list(cars.find({"_id": {"$gt": last}}).sort("_id", 1).limit(size))
        if not docs:
            return
        yield docs
        last, read = docs[-1]["_id"], read + len(docs)


def migrate(source, url: str, batch_size: int = 1000, limit: int | None = None) -> None:
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    start = time.monotonic()
    read = added = 0
    # expire_on_commit=False: довідники не перечитуються після кожного пакета
    with Session(engine, expire_on_commit=False) as session:
        references = copy_references(session, source)
        for docs in read_batches(source.car_models, batch_size, limit):
            added += copy_batch(session, docs, references)
            read += len(docs)
            session.expunge_all()
            for item in references.values():
                session.add(item)
            if read % (batch_size * 10) == 0:
                print(f"прочитано {read}, додано {added}", flush=True)
        total = session.scalar(select(func.count()).select_from(Car))
        print(f"Готово за {time.monotonic() - start:.1f} с: прочитано {read}, додано {added}, "
              f"пропущено як уже перенесені {read - added}")
        print(f"У цільовій базі авто: {total}; у MongoDB зараз: {source.car_models.count_documents({})}")
        # Той самий зв'язок, який у MongoDB потребував би кількох запитів
        query = (select(Engineer.full_name, func.count(Car.id).label("cars"))
                 .join(Car.engineers).group_by(Engineer.id, Engineer.full_name)
                 .order_by(func.count(Car.id).desc(), Engineer.full_name).limit(3))
        for name, count in session.execute(query):
            print(f"  {name}: {count} авто")
    engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Міграція каталогу в реляційну базу")
    parser.add_argument("--to", required=True, help="адреса цільової бази (SQLAlchemy URL)")
    parser.add_argument("--limit", type=int, help="перенести лише перші N авто")
    parser.add_argument("--batch-size", type=int, default=1000)
    args = parser.parse_args()
    with MongoClient(os.getenv("MONGO_DSN", "mongodb://localhost:27017"),
                     serverSelectionTimeoutMS=10000) as client:
        migrate(client.auto_engineers, args.to, args.batch_size, args.limit)


if __name__ == "__main__":
    main()
