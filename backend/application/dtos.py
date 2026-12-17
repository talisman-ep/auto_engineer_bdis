from dataclasses import dataclass, field
from uuid import UUID

from backend.domain.entities import (
    CarModel,
    Engineer,
    Manufacturer,
    Review,
    Technology,
)


@dataclass
class IngestCarBundleDTO:
    manufacturer: Manufacturer
    car_model: CarModel
    engineers: list[Engineer]
    technologies: list[Technology]
    review: Review


@dataclass
class CarFilterDTO:
    body_type: str | None = None
    fuel_type: str | None = None
    release_year: int | None = None
    limit: int = 20
    offset: int = 0
    brand: str | None = None
    year_from: int | None = None
    year_to: int | None = None
    hp_from: int | None = None
    hp_to: int | None = None
    sort: str | None = None  # year | power | acceleration
    descending: bool = False


@dataclass
class CarCardDTO:
    model_id: UUID
    brand_name: str
    model_name: str
    body_type: str
    fuel_type: str
    release_year: int
    horsepower: int
    acceleration_0_100: float
    drivetrain: str
    video_review_url: str
    engineers: list[str] = field(default_factory=list)
    technologies: list[str] = field(default_factory=list)


@dataclass
class ReviewSearchResultDTO:
    review_id: UUID
    model_id: UUID
    title: str
    snippet: str
    rating: float
    score: float = 0.0


@dataclass
class CacheStatsDTO:
    hits: int = 0
    misses: int = 0
    bypasses: int = 0
    write_errors: int = 0


@dataclass
class SearchResponseDTO:
    raw_query: str
    normalized_query: str
    source: str  # "cache" або "elasticsearch"
    items: list[ReviewSearchResultDTO] = field(default_factory=list)
    cache_status: str = "disabled"
    cache_stats: CacheStatsDTO = field(default_factory=CacheStatsDTO)


@dataclass
class EngineerPortfolioDTO:
    engineer: Engineer
    models: list[CarModel] = field(default_factory=list)
    total: int = 0
    graph_available: bool = True


@dataclass
class GeneratorRateDTO:
    target_rps: int


@dataclass
class CrossShardFuelStatsDTO:
    fuel_type: str
    cars_count: int
    avg_horsepower: float
    avg_acceleration: float
    min_year: int
    max_year: int