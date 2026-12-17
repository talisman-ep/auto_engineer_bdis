"""Тест навантаження через HTTP API: читання (RPS і затримка) та запис (задана і фактична швидкість)."""
import argparse
import asyncio
import os
import random
import time

import aiohttp

from backend.reader import QueryPicker, percentile

READ_RATES = [10, 25, 50, 100, 200, 300, 500, 700, 1000]
WRITE_RATES = [100, 250, 500, 1000, 2000, 3000, 5000]
MAX_IN_FLIGHT = 500


async def control(session, **changes) -> None:
    for attempt in range(30):
        async with session.post("/api/control", json=changes) as response:
            if response.status != 503 or attempt == 29:
                response.raise_for_status()
                return
        await asyncio.sleep(1)  # Redis тимчасово не відповідає: пробуємо ще раз


async def monitor(session) -> dict:
    async with session.get("/api/monitor") as response:
        response.raise_for_status()
        return await response.json()


def backlog(state: dict) -> int:
    return sum(v or 0 for v in state.get("queues", {}).values())


async def wait_drain(session, limit: float = 300) -> None:
    """Наступний крок починається лише з порожніми чергами, щоб кроки не впливали один на одного."""
    end = time.monotonic() + limit
    await asyncio.sleep(3)
    while time.monotonic() < end:
        if backlog(await monitor(session)) == 0:
            return
        await asyncio.sleep(2)
    print("# черги не спорожніли за відведений час, результат наступного кроку може бути гіршим")


def request_for(picker: QueryPicker, ids: list) -> tuple:
    """20% запитів на картку авто, решта порівну: пошук оглядів і фільтр каталогу."""
    if ids and random.random() < 0.2:
        return "card", f"/api/cars/{random.choice(ids)}", {}
    query = picker.next()
    if query[0] == "search":
        return "search", "/api/search", {"q": query[1]}
    _, body, fuel, year, offset = query
    params = {"body_type": body, "fuel_type": fuel, "release_year": year, "offset": offset}
    return "catalog", "/api/cars", {k: v for k, v in params.items() if v is not None}


async def read_step(session, rate: int, seconds: float, ids: list, picker: QueryPicker) -> dict:
    latencies = {"search": [], "catalog": [], "card": []}
    errors, skipped, tasks = 0, 0, set()

    async def one(kind, path, params, planned):
        nonlocal errors
        try:
            async with session.get(path, params=params) as response:
                await response.read()
                if response.status != 200:
                    errors += 1
                    return
        except Exception:
            errors += 1
            return
        # Час рахується від запланованого моменту, щоб черга на боці клієнта не ховала затримку
        latencies[kind].append((time.monotonic() - planned) * 1000)

    start = time.monotonic()
    total = int(rate * seconds)
    for number in range(total):
        planned = start + number / rate
        delay = planned - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        if len(tasks) >= MAX_IN_FLIGHT:
            skipped += 1
            continue
        task = asyncio.create_task(one(*request_for(picker, ids), planned))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    if tasks:
        await asyncio.wait(tasks)
    elapsed = max(time.monotonic() - start, seconds)
    everything = [ms for values in latencies.values() for ms in values]
    return {"target": rate, "actual": len(everything) / elapsed,
            "p50": percentile(everything, 0.5), "p95": percentile(everything, 0.95),
            "search_p95": percentile(latencies["search"], 0.95),
            "catalog_p95": percentile(latencies["catalog"], 0.95),
            "card_p95": percentile(latencies["card"], 0.95),
            "errors": errors, "skipped": skipped}


async def read_test(session, rates: list, seconds: float) -> None:
    await control(session, running=False, read_rate=0)
    await wait_drain(session)
    async with session.get("/api/cars", params={"limit": 100}) as response:
        response.raise_for_status()
        ids = [car["model_id"] for car in await response.json()]
    picker = QueryPicker()
    print("READ,target_rps,actual_rps,p50_ms,p95_ms,search_p95,catalog_p95,card_p95,errors,skipped")
    for rate in rates:
        r = await read_step(session, rate, seconds, ids, picker)
        print(f"READ,{r['target']},{r['actual']:.1f},{r['p50']:.1f},{r['p95']:.1f},"
              f"{r['search_p95']:.1f},{r['catalog_p95']:.1f},{r['card_p95']:.1f},"
              f"{r['errors']},{r['skipped']}", flush=True)
        if r["actual"] < 0.85 * rate or r["p95"] > 2000:
            print("# межу досягнуто, вищі швидкості не перевіряються")
            break
        await asyncio.sleep(3)


async def sample(session) -> tuple:
    """Стан з лічильниками генератора та процесу запису (вони не залежать від відповіді шардів)."""
    for _ in range(30):
        state = await monitor(session)
        if state.get("writer") and state.get("producer"):
            return state, time.monotonic()
        await asyncio.sleep(0.5)
    raise RuntimeError("Немає метрик генератора або процесу запису")


def saved(state: dict) -> int:
    return sum(v["written"] for name, v in state["writer"].items() if name.startswith("shard"))


async def write_test(session, rates: list, seconds: float) -> None:
    await control(session, running=False, read_rate=0)
    await wait_drain(session)
    print("WRITE,target_per_s,generated_per_s,written_per_s,"
          "queued_shards,queued_search,queued_graph,breaker_open_samples")
    try:
        for rate in rates:
            await control(session, running=True, write_rate=rate)
            await asyncio.sleep(5)  # розгін, у замір не входить
            first, started = await sample(session)
            opened = 0
            while time.monotonic() - started < seconds:
                await asyncio.sleep(1)
                last, ended = await sample(session)
                opened += any(v["breaker"] != "closed" for v in last["writer"].values())
            elapsed = ended - started
            queues = last["queues"]
            generated = last["producer"]["generated"] - first["producer"]["generated"]
            print(f"WRITE,{rate},{generated / elapsed:.0f},{(saved(last) - saved(first)) / elapsed:.0f},"
                  f"{sum(v or 0 for k, v in queues.items() if k.startswith('cars.'))},"
                  f"{queues.get('search.reviews') or 0},{queues.get('graph.cars') or 0},{opened}",
                  flush=True)
            await control(session, running=False)
            await wait_drain(session)
    finally:
        await control(session, running=False, write_rate=100)


async def run() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["read", "write"])
    parser.add_argument("--url", default=os.getenv("API_URL", "http://backend:8000"))
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--rates", type=lambda v: [int(x) for x in v.split(",")])
    args = parser.parse_args()
    async with aiohttp.ClientSession(args.url, timeout=aiohttp.ClientTimeout(total=10),
                                     connector=aiohttp.TCPConnector(limit=MAX_IN_FLIGHT)) as session:
        if args.mode == "read":
            await read_test(session, args.rates or READ_RATES, args.seconds)
        else:
            await write_test(session, args.rates or WRITE_RATES, args.seconds)


if __name__ == "__main__":
    asyncio.run(run())
