"""Тривалий запис на максимальній швидкості: кожні 30 с пише в logs/soak.csv, з якою швидкістю йде запис.

    docker compose run --rm --no-deps backend python -m backend.soak --minutes 30 --rate 5000
"""
import argparse
import asyncio
import csv
import os
import time

import aiohttp

from backend.load_test import control, saved, sample, wait_drain

STEP = 30


async def run() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--minutes", type=float, default=30)
    parser.add_argument("--rate", type=int, default=5000)
    parser.add_argument("--url", default=os.getenv("API_URL", "http://backend:8000"))
    args = parser.parse_args()
    path = os.path.join(os.getenv("LOG_DIR", "logs"), "soak.csv")
    async with aiohttp.ClientSession(args.url, timeout=aiohttp.ClientTimeout(total=60)) as session:
        await control(session, running=False, read_rate=0)
        await wait_drain(session)
        await control(session, running=True, write_rate=args.rate)
        await asyncio.sleep(5)
        prev, prev_time = await sample(session)
        start = prev_time
        with open(path, "w", newline="") as file:
            out = csv.writer(file)
            out.writerow(["minute", "generated_per_s", "written_per_s", "queued_shards",
                          "queued_search", "queued_graph", "breaker_open"])
            failures = 0
            try:
                while time.monotonic() - start < args.minutes * 60:
                    await asyncio.sleep(STEP)
                    try:
                        now, now_time = await sample(session)
                        failures = 0
                    except (asyncio.TimeoutError, aiohttp.ClientError, RuntimeError) as error:
                        failures += 1
                        print(f"# монітор не відповів ({type(error).__name__}), спроба {failures} з 6", flush=True)
                        if failures >= 6:
                            break
                        continue
                    span = now_time - prev_time
                    queues = now["queues"]
                    row = [round((now_time - start) / 60, 1),
                           round((now["producer"]["generated"] - prev["producer"]["generated"]) / span),
                           round((saved(now) - saved(prev)) / span),
                           sum(v or 0 for k, v in queues.items() if k.startswith("cars.")),
                           queues.get("search.reviews") or 0, queues.get("graph.cars") or 0,
                           any(v["breaker"] != "closed" for v in now["writer"].values())]
                    out.writerow(row)
                    file.flush()
                    print(*row, sep=",", flush=True)
                    prev, prev_time = now, now_time
            finally:
                try:
                    async with aiohttp.ClientSession(args.url, timeout=aiohttp.ClientTimeout(total=60)) as last:
                        await control(last, running=False, write_rate=100)
                except Exception as error:
                    print(f"# не вдалося зупинити генератор автоматично ({type(error).__name__}): вимкніть його в інтерфейсі", flush=True)


if __name__ == "__main__":
    asyncio.run(run())
