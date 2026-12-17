"""Щосекунди: забрати налаштування з Redis і віддати туди свої метрики."""
import asyncio

from backend import logging_setup


async def pause(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), seconds)
    except TimeoutError:
        pass


async def sync(control, name: str, settings: dict, stats, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            settings.update(await control.read())
            await control.put_stats(name, stats())
        except Exception:
            pass  # Redis недоступний: працюємо з останніми налаштуваннями
        logging_setup.set_level(settings["log_level"])
        await pause(stop, 1)
