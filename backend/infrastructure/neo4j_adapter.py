"""Граф зв'язків: інженер -> авто -> технології та виробник."""
import logging
from uuid import UUID

from neo4j import AsyncGraphDatabase
from neo4j.exceptions import DriverError, Neo4jError

from backend.application.ports import GraphUnavailableError
from backend.domain.entities import CarModel

logger = logging.getLogger("neo4j_adapter")

CONSTRAINTS = tuple(
    f"CREATE CONSTRAINT {label.lower()}_id IF NOT EXISTS FOR (n:{label}) REQUIRE n.id IS UNIQUE"
    for label in ("Car", "Engineer", "Technology", "Manufacturer"))

# MERGE замість CREATE: повторна доставка пакета з черги не дублює вузли і зв'язки
UPSERT_CARS = """
UNWIND $rows AS row
MERGE (c:Car {id: row.model_id})
SET c.model_name = row.model_name, c.body_type = row.body_type,
    c.fuel_type = row.fuel_type, c.release_year = row.release_year
MERGE (m:Manufacturer {id: row.manufacturer_id})
MERGE (c)-[:MADE_BY]->(m)
FOREACH (eid IN row.engineer_ids |
    MERGE (e:Engineer {id: eid}) MERGE (e)-[:DESIGNED]->(c))
FOREACH (tid IN row.technology_ids |
    MERGE (t:Technology {id: tid}) MERGE (c)-[:USES]->(t))
"""

ENGINEER_COUNT = "MATCH (:Engineer {id: $id})-[:DESIGNED]->(c:Car) RETURN count(c) AS total"
ENGINEER_CARS = """
MATCH (:Engineer {id: $id})-[:DESIGNED]->(c:Car)
RETURN c.id AS id ORDER BY c.release_year DESC, c.id SKIP $offset LIMIT $limit
"""

# Кандидати: авто тих самих інженерів. Вище ті, де більше спільних інженерів і технологій.
# З однакових модифікацій однієї моделі лишається найкраща.
SIMILAR_CARS = """
MATCH (c:Car {id: $id})<-[:DESIGNED]-(e:Engineer)-[:DESIGNED]->(o:Car)
WHERE o.model_name <> c.model_name
WITH c, o, count(DISTINCT e) AS engineers
OPTIONAL MATCH (c)-[:USES]->(t:Technology)<-[:USES]-(o)
WITH c, o, engineers, count(t) AS technologies
WITH o, engineers, technologies,
     engineers * 3 + technologies * 2
     + CASE WHEN o.body_type = c.body_type THEN 2 ELSE 0 END
     + CASE WHEN o.fuel_type = c.fuel_type THEN 1 ELSE 0 END AS score
ORDER BY score DESC, o.release_year DESC, o.id
WITH o.model_name AS name,
     head(collect({id: o.id, engineers: engineers, technologies: technologies,
                   score: score})) AS best
RETURN best.id AS id, best.engineers AS engineers,
       best.technologies AS technologies, best.score AS score
ORDER BY score DESC, id LIMIT $limit
"""


class Neo4jGraphAdapter:
    """Driven Adapter for Neo4j graph relations and recommendations."""

    def __init__(self, uri: str, user: str, password: str) -> None:
        self.uri = uri
        self.user = user
        self.password = password
        self._driver = None

    async def _run(self, query: str, write: bool = False, **params) -> list[dict]:
        if self._driver is None:
            self._driver = AsyncGraphDatabase.driver(
                self.uri, auth=(self.user, self.password), connection_timeout=2,
                connection_acquisition_timeout=3, max_transaction_retry_time=3)

        async def work(tx):
            result = await tx.run(query, **params)
            return [record.data() async for record in result]

        try:
            async with self._driver.session() as session:
                execute = session.execute_write if write else session.execute_read
                return await execute(work)
        except (Neo4jError, DriverError, OSError) as exc:
            raise GraphUnavailableError(type(exc).__name__) from exc

    async def ensure_schema(self) -> None:
        for statement in CONSTRAINTS:
            await self._run(statement, write=True)

    async def upsert_batch(self, rows: list[dict]) -> None:
        if rows:
            await self._run(UPSERT_CARS, write=True, rows=rows)

    async def set_names(self, label: str, names: list[dict]) -> None:
        """Підписи вузлів довідників (щоб граф читався в Neo4j Browser)."""
        if label not in {"Engineer", "Technology", "Manufacturer"}:
            raise ValueError(label)
        await self._run(f"UNWIND $rows AS row MERGE (n:{label} {{id: row.id}}) SET n.name = row.name",
                        write=True, rows=names)

    async def upsert_relations(
        self,
        car: CarModel,
        manufacturer_id: UUID,
        engineer_ids: list[UUID],
        tech_ids: list[UUID],
    ) -> None:
        await self.upsert_batch([{
            "model_id": str(car.model_id), "model_name": car.model_name,
            "body_type": car.body_type, "fuel_type": car.fuel_type,
            "release_year": car.release_year, "manufacturer_id": str(manufacturer_id),
            "engineer_ids": [str(i) for i in engineer_ids],
            "technology_ids": [str(i) for i in tech_ids]}])

    async def get_engineer_model_ids(
        self, engineer_id: UUID, limit: int = 20, offset: int = 0
    ) -> tuple[int, list[UUID]]:
        total = await self._run(ENGINEER_COUNT, id=str(engineer_id))
        rows = await self._run(ENGINEER_CARS, id=str(engineer_id), limit=limit, offset=offset)
        return total[0]["total"], [UUID(row["id"]) for row in rows]

    async def get_similar_model_ids(self, model_id: UUID, limit: int = 5) -> list[dict]:
        rows = await self._run(SIMILAR_CARS, id=str(model_id), limit=limit)
        return [{"model_id": UUID(row["id"]), "shared_engineers": row["engineers"],
                 "shared_technologies": row["technologies"], "score": row["score"]}
                for row in rows]

    async def count_cars(self) -> int:
        return (await self._run("MATCH (c:Car) RETURN count(c) AS total"))[0]["total"]

    async def close(self) -> None:
        if self._driver is not None:
            await self._driver.close()
            self._driver = None
