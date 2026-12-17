"""Документ авто з черги чи MongoDB -> рядок для графа."""

FIELDS = ("model_name", "body_type", "fuel_type", "release_year", "manufacturer_id")


def graph_row(doc: dict) -> dict:
    return {"model_id": doc["_id"], **{name: doc[name] for name in FIELDS},
            "engineer_ids": doc.get("engineer_ids", []),
            "technology_ids": doc.get("technology_ids", [])}


async def save_names(db, graph) -> None:
    """Перенести назви інженерів, технологій і брендів з довідників MongoDB."""
    for collection, label, field in (("engineers", "Engineer", "full_name"),
                                     ("technologies", "Technology", "tech_name"),
                                     ("manufacturers", "Manufacturer", "brand_name")):
        names = [{"id": d["_id"], "name": d[field]} async for d in db[collection].find()]
        if names:
            await graph.set_names(label, names)
