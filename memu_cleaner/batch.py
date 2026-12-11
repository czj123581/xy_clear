"""Batch timing and estimates, independent of the GUI and disk operations."""
from __future__ import annotations

from time import monotonic


def duration(seconds):
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d}'


class BatchProgress:
    def __init__(self, operation, records, started_at=None):
        self.operation = operation
        self.records = {record.uuid: record for record in records}
        self.weights = {uuid: max(record.size, 1024 * 1024)
                        if operation in ('optimize', 'analyze') else 1
                        for uuid, record in self.records.items()}
        self.started_at = monotonic() if started_at is None else started_at
        self.finished_at = None
        self.state = 'running'
        self.outcomes = {}
        self.samples = []
        self.current = None
        self.item_started_at = None
        self.current_percent = 0

    @property
    def total(self):
        return len(self.records)

    @property
    def failed(self):
        return sum(status == 'failed' for status in self.outcomes.values())

    @property
    def completed(self):
        return len(self.outcomes) - self.failed

    @property
    def remaining(self):
        """Still unfinished, including failed items that will need another attempt."""
        return self.total - self.completed

    @property
    def pending(self):
        """Items still in this run's queue, including the active item."""
        return self.total - len(self.outcomes)

    @property
    def percent(self):
        part = min(self.current_percent, 99) / 100 if self.current else 0
        return 100 * (len(self.outcomes) + part) / self.total if self.total else 0

    def start_item(self, uuid, at):
        if uuid not in self.records or uuid in self.outcomes:
            return
        self.current = uuid
        self.item_started_at = at
        self.current_percent = 0

    def update_progress(self, percent):
        self.current_percent = max(self.current_percent, min(100, max(0, percent)))

    def finish_item(self, uuid, status, at):
        if uuid != self.current or uuid in self.outcomes:
            return
        elapsed = max(0, at - self.item_started_at)
        self.outcomes[uuid] = status
        if status != 'failed' and elapsed > 0:
            self.samples.append((self.weights[uuid], elapsed))
        self.current = None
        self.item_started_at = None
        self.current_percent = 0

    def elapsed(self, at=None):
        end = self.finished_at if self.finished_at is not None else monotonic() if at is None else at
        return max(0, end - self.started_at)

    def estimate(self, at=None):
        if self.finished_at is not None:
            return 0 if self.remaining == 0 else None
        if not self.samples:
            return None
        now = monotonic() if at is None else at
        rate = sum(seconds for _, seconds in self.samples) / sum(weight for weight, _ in self.samples)
        waiting = sum(weight for uuid, weight in self.weights.items() if uuid not in self.outcomes)
        estimate = rate * waiting
        if self.current:
            active_elapsed = max(0, now - self.item_started_at)
            # An unusually slow instance invalidates the current estimate. Never
            # display zero remaining while it is still being processed.
            if active_elapsed >= rate * self.weights[self.current]:
                return None
            estimate -= active_elapsed
        return max(0, estimate)

    def finish(self, at=None, *, failed=False, cancelled=False):
        self.finished_at = monotonic() if at is None else at
        self.state = 'failed' if failed else 'stopped' if cancelled and self.pending else 'complete'
