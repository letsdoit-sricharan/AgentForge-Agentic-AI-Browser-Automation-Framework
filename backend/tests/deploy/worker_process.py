"""A real job worker process for tests/deploy/test_worker.py (not a test module).

    python -m tests.deploy.worker_process DATABASE_URL LOG_FILE NAME

Runs app.jobs.worker.Worker with the real BookingWorkflow and four fake
steps a, b, c, d. Each step appends its name to LOG_FILE; step "c" then
waits forever, so the test can kill the process in the middle of a job.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from app.jobs.store import JobStore
from app.jobs.worker import Worker
from tests.jobs.test_jobs import Step, make_executor


class LoggedStep(Step):
    def __init__(self, name: str, log_file: Path, hang: bool = False) -> None:
        super().__init__(name, [])
        self._file = log_file
        self._hang = hang

    async def perform(self, context):
        result = await super().perform(context)
        with self._file.open("a", encoding="utf-8") as f:
            f.write(self.name + "\n")
        if self._hang:
            await asyncio.sleep(3600)
        return result


def main() -> None:
    url, log_file, name = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    store = JobStore(url)
    executor = make_executor(lambda: [
        LoggedStep("a", log_file), LoggedStep("b", log_file),
        LoggedStep("c", log_file, hang=True), LoggedStep("d", log_file),
    ])
    asyncio.run(Worker(store, executor, name=name).run(asyncio.Event()))


if __name__ == "__main__":
    main()
