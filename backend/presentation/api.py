import asyncio
import logging
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from elasticsearch import ApiError, TransportError
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pymongo.errors import PyMongoError

from backend.application.dtos import CarFilterDTO, SearchResponseDTO
from backend.application.ports import GraphUnavailableError
from backend.main import bootstrap, setup_logging
from backend.model_profiles import BRANDS
from backend.monitor import Monitor
from backend.presentation.admin_api import router as admin_router

logger = logging.getLogger('auto_engineers.api')


async def create_indexes(container) -> None:
    """Індекси для сортування каталогу; без них вебсторінка теж працює, лише повільніше."""
    try:
        await container.mongo_adapter.ensure_indexes()
    except Exception as exc:
        logger.warning('Індекси зараз не створено: %s', type(exc).__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    container = bootstrap()
    app.state.container = container
    app.state.recent_searches = deque(maxlen=20)
    app.state.monitor = Monitor()
    monitoring = asyncio.create_task(app.state.monitor.run())
    indexing = asyncio.create_task(create_indexes(container))
    try:
        yield
    finally:
        monitoring.cancel()
        indexing.cancel()
        await container.neo4j_adapter.close()
        await app.state.monitor.close()
        container.mongo_adapter.close()
        try:
            await container.es_adapter.close()
        finally:
            await container.redis_adapter.close()


app = FastAPI(title='Auto Engineers', lifespan=lifespan)
app.include_router(admin_router)


@app.get('/', include_in_schema=False)
async def index():
    return FileResponse(Path(__file__).with_name('index.html'))


def car_filters(
    body_type: str | None = None,
    fuel_type: str | None = None,
    release_year: int | None = Query(None, ge=1995, le=2026),
    brand: str | None = Query(None, max_length=40),
    year_from: int | None = Query(None, ge=1995, le=2026),
    year_to: int | None = Query(None, ge=1995, le=2026),
    hp_from: int | None = Query(None, ge=0, le=3000),
    hp_to: int | None = Query(None, ge=0, le=3000),
    sort: Literal['year', 'power', 'acceleration'] | None = None,
    descending: bool = False,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
) -> CarFilterDTO:
    return CarFilterDTO(
        body_type=body_type, fuel_type=fuel_type, release_year=release_year,
        limit=limit, offset=offset, brand=brand, year_from=year_from, year_to=year_to,
        hp_from=hp_from, hp_to=hp_to, sort=sort, descending=descending,
    )


async def mongo_read(operation, message: str):
    try:
        return await operation
    except PyMongoError as exc:
        logger.exception(message)
        raise HTTPException(503, 'MongoDB недоступна') from exc


@app.get('/api/brands')
async def brands():
    return sorted(brand[0] for brand in BRANDS)


@app.get('/api/cars')
async def list_cars(request: Request, filters: CarFilterDTO = Depends(car_filters)):
    cars = await mongo_read(request.app.state.container.car_controller.list_cars(filters),
                            'MongoDB catalog read failed')
    logger.info('Catalog: %s, returned=%d', filters, len(cars))
    return cars


@app.get('/api/cars/count')
async def count_cars(request: Request, filters: CarFilterDTO = Depends(car_filters)):
    return {'total': await request.app.state.container.car_controller.count_cars(filters)}


@app.get('/api/cars/models')
async def list_models(request: Request, filters: CarFilterDTO = Depends(car_filters)):
    models = await mongo_read(request.app.state.container.car_controller.group_cars(filters),
                              'MongoDB model grouping failed')
    logger.info('Catalog grouped: %s, models=%d', filters, len(models))
    return models


@app.get('/api/cars/{model_id}')
async def get_car(request: Request, model_id: UUID):
    car = await mongo_read(request.app.state.container.car_controller.get_car_details(model_id),
                           'MongoDB car read failed')
    if car is None:
        raise HTTPException(404, 'Автомобіль не знайдено')
    logger.info('Car found: %s', model_id)
    return car


@app.get('/api/engineers/{engineer_id}')
async def engineer_works(request: Request, engineer_id: UUID,
                         limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
    portfolio = await mongo_read(
        request.app.state.container.car_controller.get_engineer_works(engineer_id, limit, offset),
        'MongoDB engineer read failed')
    if portfolio is None:
        raise HTTPException(404, 'Інженера не знайдено')
    return portfolio


@app.get('/api/recs/{model_id}')
async def recommendations(request: Request, model_id: UUID, limit: int = Query(5, ge=1, le=20)):
    try:
        return await mongo_read(
            request.app.state.container.car_controller.get_recommendations(model_id, limit),
            'MongoDB recommendation read failed')
    except GraphUnavailableError as exc:
        logger.warning('Neo4j недоступний: %s', exc)
        raise HTTPException(503, 'Neo4j недоступний: рекомендації тимчасово не показуються') from exc


@app.get('/api/analytics/fuel-stats')
async def get_fuel_stats(request: Request):
    try:
        items = await request.app.state.container.car_controller.get_fuel_stats()
    except PyMongoError as exc:
        logger.exception('MongoDB aggregation failed')
        raise HTTPException(503, 'MongoDB недоступна') from exc

    logger.info('Cross-shard aggregation returned %d rows', len(items))
    return {
        'query': 'fuel_stats_by_type',
        'engine': 'mongodb_aggregation_pipeline',
        'collection': 'auto_engineers.car_models',
        'items': [asdict(item) for item in items],
    }


@app.get('/api/search', response_model=SearchResponseDTO)
async def search_reviews(request: Request, q: str = Query(..., min_length=1, max_length=200),
                         limit: int = Query(20, ge=1, le=100)):
    if not q.strip():
        raise HTTPException(422, 'Введіть пошуковий запит')
    started = time.monotonic()

    def remember(status: str, count: int = 0, source: str = '-') -> None:
        request.app.state.recent_searches.appendleft({
            'time': f'{datetime.now():%H:%M:%S}', 'query': q, 'status': status,
            'count': count, 'source': source,
            'ms': round((time.monotonic() - started) * 1000, 1)})

    try:
        result = await request.app.state.container.search_controller.search_reviews(q, limit=limit)
    except (ApiError, TransportError) as exc:
        remember('Помилка')
        logger.exception('Elasticsearch search failed')
        raise HTTPException(503, 'Elasticsearch або пошуковий індекс недоступний') from exc
    logger.info('Review search: %r, source=%s, cache=%s, returned=%d',
                q, result.source, result.cache_status, len(result.items))
    remember('Знайдено' if result.items else 'Пусто', len(result.items), result.source)
    return result