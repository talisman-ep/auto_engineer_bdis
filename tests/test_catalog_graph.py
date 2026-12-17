import unittest
from uuid import uuid4

from backend.application.dtos import CarFilterDTO
from backend.application.facade import CarFacade
from backend.application.ports import GraphUnavailableError
from backend.application.services import CarGraphService
from backend.generator import CarGenerator
from backend.graph_rows import graph_row
from backend.infrastructure.mongo_adapter import build_model_pipeline, build_query, build_sort
from backend.producer import make_doc


class CatalogQueryTests(unittest.TestCase):
    def test_ranges_and_brand(self) -> None:
        query = build_query(CarFilterDTO(fuel_type="Електро", brand="Tesla",
                                         year_from=2020, hp_from=200, hp_to=500))
        self.assertEqual(query["fuel_type"], "Електро")
        self.assertEqual(query["release_year"], {"$gte": 2020})
        self.assertEqual(query["horsepower"], {"$gte": 200, "$lte": 500})
        generator = CarGenerator()
        self.assertEqual(query["manufacturer_id"],
                         str(generator.brand_by_name["Tesla"].manufacturer_id))

    def test_exact_year_keeps_priority_over_range(self) -> None:
        self.assertEqual(build_query(CarFilterDTO(release_year=2001, year_from=2020)),
                         {"release_year": 2001})

    def test_sort_has_stable_second_key(self) -> None:
        self.assertEqual(build_sort(CarFilterDTO()), [("_id", 1)])
        self.assertEqual(build_sort(CarFilterDTO(sort="power", descending=True)),
                         [("horsepower", -1), ("_id", -1)])

    def test_model_grouping_follows_selected_sort(self) -> None:
        pipeline = build_model_pipeline(CarFilterDTO(sort="power", descending=True, hp_from=300))
        self.assertEqual(pipeline[0], {"$match": {"horsepower": {"$gte": 300}}})
        self.assertEqual(pipeline[1]["$group"]["best"]["$top"]["sortBy"], {"horsepower": -1, "_id": -1})
        self.assertEqual(pipeline[-1], {"$sort": {"horsepower": -1, "model_id": -1}})
        self.assertEqual(build_model_pipeline(CarFilterDTO())[-1],
                         {"$sort": {"model_name": 1, "model_id": 1}})

    def test_graph_row_keeps_relations(self) -> None:
        bundle = CarGenerator().generate()
        row = graph_row(make_doc(bundle))
        self.assertEqual(row["model_id"], str(bundle.car_model.model_id))
        self.assertEqual(len(row["engineer_ids"]), len(bundle.engineers))
        self.assertEqual(len(row["technology_ids"]), len(bundle.technologies))


class BrokenGraph:
    async def get_engineer_model_ids(self, engineer_id, limit=20, offset=0):
        raise GraphUnavailableError("ServiceUnavailable")


class Metadata:
    def __init__(self, engineer) -> None:
        self.engineer = engineer

    async def get_engineer(self, engineer_id):
        return self.engineer


class GraphOutageTests(unittest.IsolatedAsyncioTestCase):
    async def test_engineer_profile_survives_without_neo4j(self) -> None:
        engineer = CarGenerator().engineers[0]
        facade = CarFacade(Metadata(engineer), None, CarGraphService(BrokenGraph()), None)
        portfolio = await facade.get_engineer_portfolio(uuid4())
        self.assertEqual(portfolio.engineer, engineer)
        self.assertFalse(portfolio.graph_available)


if __name__ == "__main__":
    unittest.main()
