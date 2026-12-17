"""Керування генератором, моніторинг, логи та дії з чергами."""
import asyncio
import logging
import os
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from backend.infrastructure.log_reader import read_logs
from backend.infrastructure.rabbit_queue import set_demo_limit
from backend.infrastructure.control import DEFAULTS
from backend.monitor import QUEUES

router = APIRouter(prefix="/api")
logger = logging.getLogger("admin")


def log_dir() -> Path:
    return Path(os.getenv("LOG_DIR", "logs"))


class Settings(BaseModel):
    running: bool | None = None
    write_rate: int | None = Field(None, ge=10, le=5000)
    read_rate: int | None = Field(None, ge=0, le=500)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] | None = None


class Limit(BaseModel):
    limit: int | None = Field(None, ge=1, le=100000)


@router.post("/control")
async def update_control(request: Request, settings: Settings):
    changes = settings.model_dump(exclude_none=True)
    if changes:
        try:
            await request.app.state.monitor.control.update(changes)
        except Exception as exc:
            raise HTTPException(503, "Redis недоступний: налаштування не змінено") from exc
        logger.info("Налаштування змінено: %s", changes)
    return changes


@router.get("/monitor")
async def monitor(request: Request):
    return request.app.state.monitor.snapshot


@router.get("/searches")
async def searches(request: Request):
    return list(request.app.state.recent_searches)


@router.get("/logs")
async def logs(level: str = "INFO", q: str = Query("", max_length=100),
               limit: int = Query(100, ge=1, le=500)):
    return await asyncio.to_thread(read_logs, log_dir(), level, q, limit)


async def _queue_action(request: Request, action):
    try:
        return await action(await request.app.state.monitor.get_queue())
    except Exception as exc:
        logger.exception("Дія з чергою не виконана")
        raise HTTPException(503, f"RabbitMQ: {type(exc).__name__}") from exc


@router.post("/queues/{name}/purge")
async def purge(request: Request, name: str):
    if name not in QUEUES:
        raise HTTPException(404, "Невідома черга")
    removed = await _queue_action(request, lambda q: q.purge(name))
    logger.warning("Адміністратор очистив чергу %s: видалено %d пакетів", name, removed)
    return {"removed": removed}


@router.post("/queues/{name}/dump")
async def dump(request: Request, name: str):
    if name not in QUEUES:
        raise HTTPException(404, "Невідома черга")
    saved = await _queue_action(request, lambda q: q.dump(name, log_dir() / "dumps"))
    logger.warning("Чергу %s вивантажено на диск: %d пакетів", name, saved)
    return {"saved": saved}


@router.post("/queues/restore")
async def restore(request: Request):
    restored, left = await _queue_action(request, lambda q: q.restore(log_dir() / "dumps"))
    logger.info("З диска повернуто %d пакетів, лишилось %d", restored, left)
    return {"restored": restored, "left": left}


@router.post("/queue-limit")
async def queue_limit(request: Request, body: Limit):
    value = body.limit or DEFAULTS["queue_limit"]
    try:
        await set_demo_limit(body.limit)
        await request.app.state.monitor.control.update({"queue_limit": value})
    except Exception as exc:
        raise HTTPException(503, f"Не вдалося змінити ліміт: {type(exc).__name__}") from exc
    logger.warning("Ліміт черг тепер %d пакетів", value)
    return {"limit": value}
