"""Job primitives: cancellation and shared result types.

Long-running actions are expected to run for minutes or hours. They must be
cancellable between items, tolerant to per-item failures (errors are logged and
the run continues) and report progress to the UI.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from enum import StrEnum


class JobStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"


class Cancellation:
    """A thread-safe cooperative cancellation flag."""

    def __init__(self) -> None:
        self._event = threading.Event()

    @property
    def requested(self) -> bool:
        return self._event.is_set()

    def request(self) -> None:
        self._event.set()

    def check(self) -> None:
        """Raise :class:`CancelledError` if cancellation was requested."""
        if self._event.is_set():
            raise CancelledError


class CancelledError(Exception):
    """Raised when an action is interrupted by a cancellation request."""


@dataclass
class JobResult:
    """Summary of a finished job, suitable for progress/final reporting."""

    status: JobStatus = JobStatus.RUNNING
    total: int = 0
    processed: int = 0
    errors: int = 0
    items: list[str] = field(default_factory=list)
