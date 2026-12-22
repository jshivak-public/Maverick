from concurrent.futures import TimeoutError as FutureTimeoutError
from threading import Event

import schematic_generation


class _CompletedFuture:
    def __init__(self, *, raises=None):
        self.cancel_called = False
        self.raises = raises

    def cancel(self):
        self.cancel_called = True
        return False

    def result(self, timeout=None):
        if self.raises is not None:
            raise self.raises
        return ("done", {"operation_performed": True})


class _StuckFuture(_CompletedFuture):
    def result(self, timeout=None):
        raise FutureTimeoutError()


def test_cancelled_isolated_worker_completion_is_salvageable():
    event = Event()
    future = _CompletedFuture()

    terminated = schematic_generation._cancel_and_wait_for_isolated_realization_worker(
        future,
        event,
        timeout_seconds=0.01,
    )

    assert terminated is True
    assert event.is_set() is True
    assert future.cancel_called is True


def test_completed_worker_exception_is_not_misclassified_as_zombie():
    event = Event()
    future = _CompletedFuture(raises=RuntimeError("finished with classified failure"))

    terminated = schematic_generation._cancel_and_wait_for_isolated_realization_worker(
        future,
        event,
        timeout_seconds=0.01,
    )

    assert terminated is True
    assert event.is_set() is True


def test_still_running_worker_remains_noncooperative_after_bounded_grace():
    event = Event()
    future = _StuckFuture()

    terminated = schematic_generation._cancel_and_wait_for_isolated_realization_worker(
        future,
        event,
        timeout_seconds=0.01,
    )

    assert terminated is False
    assert event.is_set() is True


def test_post_cancel_join_default_and_bounds(monkeypatch):
    monkeypatch.delenv("SCHEMATIC_ELECTRICAL_REALIZATION_POST_CANCEL_JOIN_SECONDS", raising=False)
    assert schematic_generation._realization_post_cancel_join_seconds() == 12.0

    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_POST_CANCEL_JOIN_SECONDS", "99")
    assert schematic_generation._realization_post_cancel_join_seconds() == 20.0

    monkeypatch.setenv("SCHEMATIC_ELECTRICAL_REALIZATION_POST_CANCEL_JOIN_SECONDS", "bad")
    assert schematic_generation._realization_post_cancel_join_seconds() == 12.0
