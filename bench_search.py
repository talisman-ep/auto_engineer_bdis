import asyncio
import os
import random
import time

from backend.generator import KEYWORDS
from backend.infrastructure.es_adapter import ElasticsearchReviewAdapter

TOTAL = 3000
PARALLEL = 50


async def main():
    es = ElasticsearchReviewAdapter(os.getenv("ES_URL", "http://localhost:9200"))
    limit = asyncio.Semaphore(PARALLEL)
    times = []

    async def one():
        async with limit:
            start = time.monotonic()
            await es.search_full_text(random.choice(list(KEYWORDS)).lower(), limit=20)
            times.append((time.monotonic() - start) * 1000)

    start = time.monotonic()
    await asyncio.gather(*(one() for _ in range(TOTAL)))
    seconds = time.monotonic() - start
    times.sort()
    print(f"requests={TOTAL} parallel={PARALLEL} rps={TOTAL / seconds:.0f} "
          f"p50={times[len(times) // 2]:.1f}ms p95={times[int(len(times) * 0.95)]:.1f}ms")
    await es.close()


asyncio.run(main())
