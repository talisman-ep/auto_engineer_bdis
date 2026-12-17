"""Єдине налаштування логів для всіх процесів: консоль + logs/<сервіс>.log."""
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")
FORMAT = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
NOISY = ("aio_pika", "aiormq", "elastic_transport", "pymongo", "asyncio", "neo4j")


def set_level(level: str) -> None:
    if level in LEVELS and logging.getLogger().level != getattr(logging, level):
        logging.getLogger().setLevel(level)


def setup(service: str) -> None:
    handlers = [logging.StreamHandler()]
    try:
        log_dir = Path(os.getenv("LOG_DIR", "logs"))
        log_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(RotatingFileHandler(log_dir / f"{service}.log", maxBytes=5_000_000,
                                            backupCount=2, encoding="utf-8"))
    except OSError as exc:
        print(f"Файл логів недоступний, пишу тільки в консоль: {exc}")
    logging.basicConfig(format=FORMAT, handlers=handlers, force=True)
    set_level(os.getenv("LOG_LEVEL", "INFO"))
    for name in NOISY:
        logging.getLogger(name).setLevel(logging.ERROR if name in ("elastic_transport", "neo4j") else logging.WARNING)
