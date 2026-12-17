"""Check the forked minimum-search workers against direct calls and worker loss."""

import multiprocessing
import os
import signal
import threading
from collections.abc import Mapping
from concurrent.futures.process import BrokenProcessPool
from typing import cast

import pytest

from fabric_timing.programmable.minimum_search import Bounds, MinimumSearch, RegisterTimes
from fabric_timing.programmable.route_measurement import RouteMeasurement, Scope, _SearchWorker


class _Sum:
    """Return a bound derived from the inputs so that any mix-up shows."""

    def evaluate(self, regs: Mapping[str, RegisterTimes], *, pins: list[str]) -> Bounds:
        """Combine the first register time with each pin name.

        Parameters
        ----------
        regs : mapping
            Register clock times.
        pins : list of str
            Queried pins.

        Returns
        -------
        Bounds
            One bound per pin, naming the smallest register.
        """
        ff = min(regs)
        return {(pin, "rise"): (regs[ff][0] + len(pin), ff) for pin in pins}


class _Dying:
    """Terminate the worker process like an out-of-memory kill."""

    def evaluate(self, regs: Mapping[str, RegisterTimes], *, pins: list[str]) -> Bounds:
        """Kill the calling process.

        Parameters
        ----------
        regs : mapping
            Unused register clock times.
        pins : list of str
            Unused pins.

        Returns
        -------
        Bounds
            Never returns.
        """
        os.kill(os.getpid(), signal.SIGKILL)
        return {}


def _scopes() -> list[Scope]:
    """Describe two placement groups on one root and one group on another.

    Returns
    -------
    list
        Root, register seeds and the pins that use exactly that set.
    """
    return [
        ("north", ("n1",), ["a"]),
        ("north", ("n2",), ["bb"]),
        ("south", ("s1",), ["ccc"]),
    ]


def _registers() -> list[dict[str, RegisterTimes]]:
    """Give two clock transitions with distinct register times.

    Returns
    -------
    list
        Register clock times per transition.
    """
    return [
        {ff: (float(i + k), 0.0, 0.0, 0.0) for i, ff in enumerate(("n1", "n2", "s1"))}
        for k in (0, 10)
    ]


def test_workers_match_direct_calls() -> None:
    """Merge every bound in root, group and transition order, as a serial search would."""
    search = _Sum()
    with _SearchWorker.start(cast(MinimumSearch, search), 2) as pool:
        assert len(multiprocessing.active_children()) >= 2
        result = RouteMeasurement._bounds(pool, _scopes(), _registers())
    expected: dict[str, list[Bounds]] = {}
    for root, group, pins in _scopes():
        rows = expected.setdefault(root, [{} for _ in _registers()])
        for row, sample in zip(rows, _registers(), strict=True):
            row.update(search.evaluate({ff: sample[ff] for ff in group}, pins=pins))
    assert result == expected
    assert list(result) == ["north", "south"]
    assert [list(row) for row in result["north"]] == [[("a", "rise"), ("bb", "rise")]] * 2


def test_lost_worker_fails() -> None:
    """Raise instead of waiting forever when a worker process dies."""
    with _SearchWorker.start(cast(MinimumSearch, _Dying()), 2) as pool:
        with pytest.raises(BrokenProcessPool):
            RouteMeasurement._bounds(pool, _scopes(), _registers())


def test_fork_after_thread_fails() -> None:
    """Refuse to fork workers while another thread runs."""
    release = threading.Event()
    thread = threading.Thread(target=release.wait)
    thread.start()
    try:
        with pytest.raises(RuntimeError, match="before any other thread"):
            _SearchWorker.start(cast(MinimumSearch, _Sum()), 1)
    finally:
        release.set()
        thread.join()
