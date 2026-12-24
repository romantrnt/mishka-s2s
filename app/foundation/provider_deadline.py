"""Bounded async work whose cancellation may not be cooperative.

No provider result grants authority once its caller or absolute deadline retires.
The unfinished task still counts against a fixed limit until it really exits.
"""
from __future__ import annotations

import asyncio


class DeadlineCalls:
    def __init__(self, limit: int = 32):
        self.limit = limit
        self.jobs: set[asyncio.Future] = set()
        self.retired: set[asyncio.Future] = set()

    def snapshot(self):
        return {"active_jobs": sum(not job.done() for job in self.jobs),
                "retired_jobs": sum(not job.done() for job in self.retired),
                "queued_jobs": 0, "job_limit": self.limit}

    async def invoke(self, fn, /, *args, deadline: float, **kwargs):
        loop = asyncio.get_running_loop()
        remaining = deadline - loop.time()
        if remaining <= 0 or self.snapshot()["active_jobs"] >= self.limit:
            raise TimeoutError("provider deadline or owner limit")
        job = asyncio.ensure_future(fn(*args, **kwargs))
        self.jobs.add(job)

        def forget(done):
            self.jobs.discard(done)
            self.retired.discard(done)
            if not done.cancelled():
                done.exception()

        job.add_done_callback(forget)
        try:
            done, _ = await asyncio.wait({job}, timeout=max(0., deadline - loop.time()))
            if job not in done or loop.time() >= deadline:
                raise TimeoutError("provider deadline")
            return job.result()
        finally:
            # Do not await cooperative cancellation as part of the deadline.
            # Observe and count this retired task until actual termination.
            if not job.done():
                self.retired.add(job)
                job.cancel()
