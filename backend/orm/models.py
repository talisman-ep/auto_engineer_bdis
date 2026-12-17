"""ORM-моделі: класи Python відповідають таблицям реляційної бази."""
from datetime import datetime

from sqlalchemy import Column, DateTime, ForeignKey, String, Table, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


car_engineers = Table(
    "car_engineers", Base.metadata,
    Column("car_id", ForeignKey("cars.id"), primary_key=True),
    Column("engineer_id", ForeignKey("engineers.id"), primary_key=True, index=True))

car_technologies = Table(
    "car_technologies", Base.metadata,
    Column("car_id", ForeignKey("cars.id"), primary_key=True),
    Column("technology_id", ForeignKey("technologies.id"), primary_key=True, index=True))


class Manufacturer(Base):
    __tablename__ = "manufacturers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    brand_name: Mapped[str] = mapped_column(Text)
    country: Mapped[str] = mapped_column(Text)
    founded_year: Mapped[int]
    segment: Mapped[str] = mapped_column(Text)


class Engineer(Base):
    __tablename__ = "engineers"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    full_name: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text)
    nationality: Mapped[str] = mapped_column(Text)
    career_start_year: Mapped[int]
    bio: Mapped[str] = mapped_column(Text)


class Technology(Base):
    __tablename__ = "technologies"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tech_name: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)


class Car(Base):
    __tablename__ = "cars"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    manufacturer_id: Mapped[str] = mapped_column(ForeignKey("manufacturers.id"), index=True)
    model_name: Mapped[str] = mapped_column(Text)
    body_type: Mapped[str] = mapped_column(Text)
    fuel_type: Mapped[str] = mapped_column(Text)
    release_year: Mapped[int]
    horsepower: Mapped[int]
    acceleration_0_100: Mapped[float]
    drivetrain: Mapped[str] = mapped_column(Text)
    video_review_url: Mapped[str] = mapped_column(Text)

    manufacturer: Mapped[Manufacturer] = relationship()
    engineers: Mapped[list[Engineer]] = relationship(secondary=car_engineers)
    technologies: Mapped[list[Technology]] = relationship(secondary=car_technologies)
    review: Mapped["Review | None"] = relationship(back_populates="car")


class Review(Base):
    __tablename__ = "reviews"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    car_id: Mapped[str] = mapped_column(ForeignKey("cars.id"), unique=True)
    title: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    rating: Mapped[float]

    car: Mapped[Car] = relationship(back_populates="review")
