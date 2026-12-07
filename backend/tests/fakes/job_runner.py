"""RecordingJobRunner: records enqueued jobs and never runs them (spec 2.4.1 tests)."""

import uuid

from app.providers.jobs import JobFunc


class RecordingJobRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[JobFunc, tuple[uuid.UUID, ...]]] = []

    def enqueue(self, job: JobFunc, *ids: uuid.UUID) -> None:
        self.calls.append((job, tuple(ids)))
