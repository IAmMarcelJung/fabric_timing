"""Check the minimum-search workers against serial calls, startup failures and caller state."""

import errno
import functools
import gc
import multiprocessing
import os
import signal
import sys
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from typing import Any, cast

import pytest

from fabric_timing import Characterizer, Project
from fabric_timing.cli import main
from fabric_timing.programmable.minimum_search import Bounds, MinimumSearch, RegisterTimes
from fabric_timing.programmable.search_workers import Scope, SearchWorkers
from tests.support.workspace import Workspace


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


class _Counting:
    """Run queries in this process and record how many results were never collected."""

    def __init__(self) -> None:
        """Start with no outstanding queries."""
        self.outstanding = 0
        self.peak = 0

    def submit(self, fn: Callable[..., Bounds], /, *args: object) -> Future[Bounds]:
        """Evaluate at once but count the query until its result is read.

        Parameters
        ----------
        fn : callable
            Query function.
        *args : object
            Query arguments.

        Returns
        -------
        Future
            Finished future that releases its count when read.
        """
        future = _Tracked(self)
        future.set_result(fn(*args))
        self.outstanding += 1
        self.peak = max(self.peak, self.outstanding)
        return future


class _Tracked(Future[Bounds]):
    """Release one outstanding query of its pool when the result is read."""

    def __init__(self, pool: _Counting) -> None:
        """Remember the pool that counts this query.

        Parameters
        ----------
        pool : _Counting
            Pool recording outstanding queries.
        """
        super().__init__()
        self.pool = pool

    def result(self, timeout: float | None = None) -> Bounds:
        """Return the bound and release the count.

        Parameters
        ----------
        timeout : float or None, optional
            Unused, the result is already set.

        Returns
        -------
        Bounds
            Stored bound.
        """
        self.pool.outstanding -= 1
        return super().result(timeout)


class _CallerOnly:
    """Record calls of a gc function made by the test process and forward them."""

    def __init__(self, real: Callable[[], None], name: str, calls: list[str]) -> None:
        """Wrap one gc function.

        Parameters
        ----------
        real : callable
            Original gc function.
        name : str
            Name recorded for each call.
        calls : list of str
            Calls made by the test process.
        """
        self.real = real
        self.name = name
        self.calls = calls
        self.caller = os.getpid()

    def __call__(self) -> None:
        """Record the call if the test process makes it, then run the original."""
        if os.getpid() == self.caller:
            self.calls.append(self.name)
        self.real()


class _SpawnOnce:
    """Fork the first worker normally and fail every further fork."""

    def __init__(self) -> None:
        """Keep the original method and count its calls."""
        # Private CPython method that forks one worker, absent from the type stubs.
        self.real: Callable[[ProcessPoolExecutor], None] = getattr(
            ProcessPoolExecutor, "_spawn_process"
        )
        self.count = 0

    def __get__(self, pool: ProcessPoolExecutor, owner: type | None = None) -> Callable[[], None]:
        """Bind the replacement to a pool.

        Parameters
        ----------
        pool : ProcessPoolExecutor
            Pool starting its workers.
        owner : type or None, optional
            Unused owner class.

        Returns
        -------
        callable
            Spawn method of this pool.
        """
        return functools.partial(self.spawn, pool)

    def spawn(self, pool: ProcessPoolExecutor) -> None:
        """Fork one worker, or fail like an exhausted process table.

        Parameters
        ----------
        pool : ProcessPoolExecutor
            Pool starting its workers.
        """
        self.count += 1
        if self.count > 1:
            raise OSError(errno.EAGAIN, "fork failed")
        self.real(pool)


def _exit_worker() -> None:
    """End a worker process during startup like a crash."""
    os._exit(1)


def _fail_init(collect: bool) -> None:
    """Fail every worker's initializer.

    Parameters
    ----------
    collect : bool
        Unused collection flag.
    """
    raise OSError("worker setup failed")


def _spawn_only() -> list[str]:
    """Report a platform without fork.

    Returns
    -------
    list of str
        Available start methods.
    """
    return ["spawn"]


def _gc_state() -> tuple[int, bool]:
    """Report the collector state of the calling process.

    Returns
    -------
    tuple
        Number of frozen objects and whether automatic collection is on.
    """
    return gc.get_freeze_count(), gc.isenabled()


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


def _project() -> Project:
    """Load the sampled example without requiring OpenSTA.

    Returns
    -------
    Project
        Sampled project whose runner is never started.
    """
    cfg = Workspace.examples / "programmable/programmable_project.json"
    return Project.load(cfg, sta=Path(sys.executable))


def test_workers_match_serial_search() -> None:
    """Merge every bound in root, group and transition order, as the serial search does."""
    search = cast(MinimumSearch, _Sum())
    expected = SearchWorkers.serial(search, _scopes(), _registers())
    with SearchWorkers.start(search, 2) as pool:
        assert len(multiprocessing.active_children()) >= 2
        result = SearchWorkers.parallel(pool, 2, _scopes(), _registers())
    assert result == expected
    assert list(result) == ["north", "south"]
    assert [list(row) for row in result["north"]] == [[("a", "rise"), ("bb", "rise")]] * 2


def test_lost_worker_fails() -> None:
    """Raise instead of waiting forever when a worker process dies."""
    with SearchWorkers.start(cast(MinimumSearch, _Dying()), 2) as pool:
        with pytest.raises(BrokenProcessPool):
            SearchWorkers.parallel(pool, 2, _scopes(), _registers())


def test_fork_after_thread_fails() -> None:
    """Refuse to fork workers directly while another thread runs."""
    release = threading.Event()
    thread = threading.Thread(target=release.wait)
    thread.start()
    try:
        with pytest.raises(RuntimeError, match="other threads are running"):
            SearchWorkers.start(cast(MinimumSearch, _Sum()), 1)
    finally:
        release.set()
        thread.join()


def test_unsafe_fork_searches_serially(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Search in the calling process by default, from a thread, without fork and on macOS."""
    assert SearchWorkers.forkable(4, "typ")
    assert not SearchWorkers.forkable(1, "typ")
    assert capsys.readouterr().out == ""
    with ThreadPoolExecutor(1) as background:
        assert not background.submit(SearchWorkers.forkable, 4, "typ").result()
    assert "typ  searching minima serially: other threads are running" in capsys.readouterr().out
    monkeypatch.setattr(sys, "platform", "darwin")
    assert not SearchWorkers.forkable(4, "typ")
    assert "fork is unsafe on macOS" in capsys.readouterr().out
    monkeypatch.setattr(multiprocessing, "get_all_start_methods", _spawn_only)
    assert not SearchWorkers.forkable(4, "typ")
    assert "fork is unavailable" in capsys.readouterr().out


@pytest.mark.parametrize(("name", "failure"), [("_ready", _exit_worker), ("_freeze", _fail_init)])
def test_failed_startup_leaves_no_worker(
    monkeypatch: pytest.MonkeyPatch, name: str, failure: Callable[..., None]
) -> None:
    """Terminate every started worker if one of them fails during startup."""
    monkeypatch.setattr(SearchWorkers, name, staticmethod(failure))
    before = set(multiprocessing.active_children())
    with pytest.raises(BrokenProcessPool):
        SearchWorkers.start(cast(MinimumSearch, _Sum()), 3)
    assert set(multiprocessing.active_children()) == before
    assert SearchWorkers.search is None


def test_search_jobs_are_validated() -> None:
    """Accept a separate search limit through Python and reject it below one."""
    assert Characterizer(_project(), jobs=2, search_jobs=3).search_jobs == 3
    assert Characterizer(_project()).search_jobs == 1
    with pytest.raises(ValueError, match="search_jobs must be positive"):
        Characterizer(_project(), search_jobs=0)


def test_cli_rejects_search_jobs_below_one(tmp_path: Path) -> None:
    """Report an invalid search limit through the CLI before any measurement."""
    cfg = Workspace.examples / "programmable/programmable_project.json"
    with pytest.raises(SystemExit):
        main([str(cfg), "--sta", sys.executable, "-o", str(tmp_path / "out"), "--search-jobs", "0"])


def test_pending_queries_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep at most two queries per worker outstanding and still merge them all."""
    monkeypatch.setattr(SearchWorkers, "search", _Sum())
    scopes: list[Scope] = [("north", (f"n{i}",), [f"p{i}"]) for i in range(20)]
    registers = [{f"n{i}": (float(i + k), 0.0, 0.0, 0.0) for i in range(20)} for k in (0, 10)]
    pool = _Counting()
    result = SearchWorkers.parallel(cast(Any, pool), 3, scopes, registers)
    assert result == SearchWorkers.serial(cast(MinimumSearch, _Sum()), scopes, registers)
    assert pool.peak == 3 * SearchWorkers.queries_per_worker
    assert pool.outstanding == 0


@pytest.mark.parametrize("collect", [True, False])
def test_caller_gc_state_is_kept(monkeypatch: pytest.MonkeyPatch, collect: bool) -> None:
    """Never freeze or unfreeze in the caller and restore its collection setting."""
    calls: list[str] = []
    for name in ("freeze", "unfreeze"):
        monkeypatch.setattr(gc, name, _CallerOnly(getattr(gc, name), name, calls))
    if not collect:
        gc.disable()
    try:
        with SearchWorkers.start(cast(MinimumSearch, _Sum()), 1) as pool:
            worker_frozen, worker_collect = pool.submit(_gc_state).result()
        assert calls == []
        assert gc.isenabled() == collect
        assert worker_frozen > 0
        assert worker_collect == collect
    finally:
        gc.enable()


def test_failed_fork_leaves_no_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Terminate the forked workers if a later fork fails before the pool's thread starts."""
    monkeypatch.setattr(ProcessPoolExecutor, "_spawn_process", _SpawnOnce())
    before = set(multiprocessing.active_children())
    with pytest.raises(OSError, match="fork failed"):
        SearchWorkers.start(cast(MinimumSearch, _Sum()), 3)
    assert set(multiprocessing.active_children()) == before
    assert SearchWorkers.search is None
