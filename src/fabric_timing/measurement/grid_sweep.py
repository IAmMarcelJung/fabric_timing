"""Stream bounded batches of OpenSTA results into the final timing tables.

One result contains all active boundary arcs for one slew/load combination.
Holding the whole sweep as per-point dictionaries multiplies the number of
path names, keys and early samples even though the SDC needs one minimum.
"""

from collections import deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import islice
from typing import TypeVar

from fabric_timing.domain.interface import Arc, Matrix, Model
from fabric_timing.measurement.boundary_probe import BoundaryProbe, Sample, SampleKey


@dataclass(frozen=True)
class Sweep:
    """Bound retained samples independently of the size of the sweep.

    Parameters
    ----------
    pool : ThreadPoolExecutor
        Shared worker pool for the current corner.
    jobs : int
        Positive concurrency limit.
    """

    pool: ThreadPoolExecutor
    jobs: int
    Point = TypeVar("Point")
    Result = TypeVar("Result")

    def run(
        self,
        measure: Callable[[Point], Result],
        points: Iterable[Point],
    ) -> Iterator[tuple[Point, Result]]:
        """Submit at most one outstanding grid point per worker in input order.

        Parameters
        ----------
        measure : callable
            OpenSTA measurement for a single point.
        points : iterable
            Independent conditions in deterministic grid order.

        Yields
        ------
        tuple
            Original grid point and the corresponding measurement.
        """
        remaining = iter(points)
        pending = deque((p, self.pool.submit(measure, p)) for p in islice(remaining, self.jobs))
        for next_point in remaining:
            point, future = pending.popleft()
            yield point, future.result()
            pending.append((next_point, self.pool.submit(measure, next_point)))
        while pending:
            point, future = pending.popleft()
            yield point, future.result()


@dataclass(slots=True)
class _Capture:
    """Bind the two input constraint keys to their data-by-clock tables."""

    upper: SampleKey
    lower: SampleKey
    late_check: Matrix
    early_check: Matrix


@dataclass(slots=True)
class _Launch:
    """Bind a launch arc to delay and slew rows and the scalar early envelope."""

    upper: SampleKey
    lower: SampleKey
    late: Matrix
    slew: Matrix
    arc: Arc
    edge: str
    guard: float


@dataclass
class BoundaryTables:
    """Allocate each table once and fill it as samples arrive.

    Parameters
    ----------
    model : Model
        Destination containing the linked pin inventory.
    margin : float
        Data guard band in ns. Forwarded clocks retain the original timing.
    """

    model: Model
    margin: float
    _inputs: list[_Capture] = field(default_factory=list, init=False)
    _outputs: list[_Launch] = field(default_factory=list, init=False)

    def _allocate(self, sample: Sample) -> None:
        """Pair early and late keys without conflating mixed reset checks.

        Parameters
        ----------
        sample : Sample
            First point in the grid, used to identify all active paths.
        """
        grid = self.model.grid
        pairs = {"max": "min", "recovery": "removal"}
        for upper in sorted(sample):
            pin, clock, edge, mode = upper
            if mode not in pairs:
                continue
            lower = pin, clock, edge, pairs[mode]
            if lower not in sample:
                raise ValueError(f"Missing {lower[-1]} measurement for {upper}")
            target = self.model.pins[pin]
            if target.direction == "input":
                first: Matrix = [[] for _ in grid.data]
                second: Matrix = [[] for _ in grid.data]
                self.model.edge(
                    pin, clock, edge, first=first, second=second, asynchronous=mode == "recovery"
                )
                self._inputs.append(_Capture(upper, lower, first, second))
            else:
                guard = 0.0 if target.role == "forwarded" else self.margin
                late: Matrix = [[] for _ in grid.clock]
                slew: Matrix = [[] for _ in grid.clock]
                self.model.edge(
                    pin, clock, edge, first=late, second=slew, early=sample[lower][0] - guard
                )
                self._outputs.append(
                    _Launch(upper, lower, late, slew, target.arcs[clock], edge, guard)
                )
        if 2 * (len(self._inputs) + len(self._outputs)) != len(sample):
            raise ValueError("Unpaired input or output measurement")

    def measure(self, probe: BoundaryProbe, sweep: Sweep) -> None:
        """Reduce samples without storing padded columns or intermediate grids.

        Parameters
        ----------
        probe : BoundaryProbe
            Linked design and timing query for a grid point.
        sweep : Sweep
            Workers bounded by the user-selected parallelism.
        """
        grid = self.model.grid
        expected: set[SampleKey] = set()
        for point, sample in sweep.run(probe.measure, grid.points()):
            i, j, *_ = point
            if i == j == 0:
                self._allocate(sample)
                expected = set(sample)
            elif sample.keys() != expected:
                raise ValueError("Timing coverage changes across the grid")
            if j < len(grid.data):
                for check in self._inputs:
                    check.late_check[j].append(sample[check.upper][0] + self.margin)
                    check.early_check[j].append(sample[check.lower][0] + self.margin)
            if j < len(grid.loads):
                for path in self._outputs:
                    delay, slew = sample[path.upper]
                    path.late[i].append(delay + path.guard)
                    path.slew[i].append(slew)
                    minimum = sample[path.lower][0] - path.guard
                    if minimum < path.arc.minimum[path.edge]:
                        path.arc.minimum[path.edge] = minimum
