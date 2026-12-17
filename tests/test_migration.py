import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from backend.generator import CarGenerator
from backend.infrastructure.mongo_adapter import _to_doc
from backend.producer import make_doc

try:
    from sqlalchemy import create_engine, func, select
    from sqlalchemy.orm import Session

    from backend.migrate import migrate
    from backend.orm.models import Car, Review
except ImportError:  # SQLAlchemy ще не встановлено
    migrate = None


class Cursor(list):
    def sort(self, field, direction):
        return Cursor(sorted(self, key=lambda d: d[field]))

    def limit(self, size):
        return Cursor(self[:size])


class Collection:
    def __init__(self, docs):
        self.docs = docs

    def find(self, query=None):
        last = (query or {}).get("_id", {}).get("$gt", "")
        return Cursor(d for d in self.docs if d["_id"] > last)

    def count_documents(self, query):
        return len(self.docs)


class Source:
    def __init__(self, count):
        generator = CarGenerator()
        self.car_models = Collection([make_doc(generator.generate()) for _ in range(count)])
        self.references = {
            "manufacturers": Collection([_to_doc(i, "manufacturer_id") for i in generator.brands]),
            "engineers": Collection([_to_doc(i, "engineer_id") for i in generator.engineers]),
            "technologies": Collection([_to_doc(i, "tech_id") for i in generator.technologies]),
        }

    def __getitem__(self, name):
        return self.references[name]


@unittest.skipIf(migrate is None, "SQLAlchemy не встановлено")
class MigrationTests(unittest.TestCase):
    def test_repeated_migration_adds_nothing(self) -> None:
        source = Source(25)
        with tempfile.TemporaryDirectory() as folder:
            url = f"sqlite:///{Path(folder) / 'export.db'}"
            migrate(source, url, batch_size=10, limit=15)
            migrate(source, url, batch_size=10)
            migrate(source, url, batch_size=10)
            engine = create_engine(url)
            with Session(engine) as session:
                self.assertEqual(session.scalar(select(func.count()).select_from(Car)), 25)
                self.assertEqual(session.scalar(select(func.count()).select_from(Review)), 25)
                original = source.car_models.docs[0]
                car = session.get(Car, original["_id"])
                self.assertEqual(car.horsepower, original["horsepower"])
                self.assertEqual({e.id for e in car.engineers}, set(original["engineer_ids"]))
                self.assertEqual(car.review.title, original["review"]["title"])
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
