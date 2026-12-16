"""Independent FF-to-pin minimum paths through all mux choices of b907341."""

import heapq
from collections import defaultdict
from collections.abc import Iterable, Iterator
from math import inf
from pathlib import Path
from typing import TypeAlias

from examples.owas.b907341 import Cmos5l
from examples.owas.measurement.delay_tables import RegisterTables, read_nldm
from examples.owas.measurement.fixed_boundary import RegisterClocks
from examples.owas.source import OwasBuild
from fabric_timing.domain.interface import Polarity

# Polarity expansion keeps rise and fall arcs distinct on each electrical net.
Node: TypeAlias = tuple[str, int]
Graph: TypeAlias = defaultdict[Node, list[tuple[Node, float]]]
Seed: TypeAlias = tuple[Node, float, str]
PinEdge: TypeAlias = tuple[str, str]
Bound: TypeAlias = tuple[float, str]
Bounds: TypeAlias = dict[PinEdge, Bound]


class MinimumSearch:
    """Search the rise/fall graph in both directions with paired register clocks.

    Attributes
    ----------
    loads : defaultdict[Node, float]
        Minimum receiver capacitances in pF without wire or external load credit.
    forward, backward : Graph
        Propagation edges in launch and capture search order, with delays in ns.
    arc_count : int
        Number of directed propagation edges after polarity expansion.
    """

    build: OwasBuild
    loads: defaultdict[Node, float]
    forward: Graph
    backward: Graph
    holds: RegisterTables
    launches: RegisterTables
    arc_count: int

    def __init__(self, build: OwasBuild, library: Path) -> None:
        """Compute load floors before evaluating the cell arc minima.

        Parameters
        ----------
        build : OwasBuild
            Full recovered graph including programmable branches.
        library : Path
            Standard-cell Liberty file for this corner.
        """
        self.build = build
        used = {cell for cell, _ in build.cells.values()} - Cmos5l.excluded_from_search
        caps, arcs, self.holds, self.launches = read_nldm(library, used)
        self.loads = defaultdict(float)
        for cell, nets in build.cells.values():
            if cell in Cmos5l.excluded_from_search:
                continue
            for pin, (rise, fall) in caps[cell].items():
                self.loads[nets[pin], 0] += rise
                self.loads[nets[pin], 1] += fall
        self.forward = defaultdict(list)
        self.backward = defaultdict(list)
        for cell, nets in build.cells.values():
            if cell in Cmos5l.excluded_from_search:
                continue
            for (source_pin, source_edge, sink_pin, sink_edge), tables in arcs[cell].items():
                source = (nets[source_pin], source_edge)
                sink = (nets[sink_pin], sink_edge)
                delay = min(table.bound(self.loads[sink])[0] for table in tables)
                self.forward[source].append((sink, delay))
                self.backward[sink].append((source, delay))
        self.arc_count = sum(map(len, self.forward.values()))

    def _walk(
        self, graph: Graph, seeds: Iterable[Seed], direction: str
    ) -> Iterator[tuple[PinEdge, Bound]]:
        """Run a multi-source shortest-path search from all first registers.

        Parameters
        ----------
        graph : Graph
            Forward graph for launch or reversed graph for capture.
        seeds : Iterable[Seed]
            Register endpoint, initial cost in ns and register identity.
        direction : str
            Target port direction, input or output.

        Yields
        ------
        tuple[PinEdge, Bound]
            Port and edge with the limiting value in ns and its register.

        Notes
        -----
        Negative capture seeds are inserted together before the first pop.
        Every subsequent propagation edge is nonnegative, so a popped
        minimum remains final even with cyclic mux connectivity.
        """
        pending = {
            (pin, edge)
            for pin, port_direction in self.build.programmable.items()
            if port_direction == direction
            for edge in (0, 1)
        }
        distance: dict[Node, float] = {}
        origin: dict[Node, str] = {}
        queue: list[tuple[float, Node]] = []
        for node, value, ff in seeds:
            if value < distance.get(node, inf):
                distance[node] = value
                origin[node] = ff
                heapq.heappush(queue, (value, node))
        while pending and queue:
            cost, here = heapq.heappop(queue)
            if cost != distance[here]:
                continue
            if here in pending:
                pending.remove(here)
                pin, edge = here
                yield (
                    (pin, Polarity.names[edge]),
                    (-cost if direction == "input" else cost, origin[here]),
                )
            for neighbor, delay in graph.get(here, ()):
                candidate = cost + delay
                if candidate < distance.get(neighbor, inf):
                    distance[neighbor] = candidate
                    origin[neighbor] = origin[here]
                    heapq.heappush(queue, (candidate, neighbor))
        if pending:
            raise ValueError(f"No first register found for {sorted(pending)[:4]}")

    def evaluate(self, regs: RegisterClocks) -> Bounds:
        """Pair each endpoint with its measured early or late register clock.

        Parameters
        ----------
        regs : RegisterClocks
            Physical arrivals and slews at one UserCLK transition.

        Returns
        -------
        Bounds
            Largest input hold requirement or earliest output arrival per edge,
            each with the register that attained it.
        """
        if self.build.ffs.keys() != regs.keys():
            raise ValueError("Register clock coverage mismatch")
        capture: list[Seed] = []
        launch: list[Seed] = []
        for ff in self.build.registers:
            early, late, early_slew, late_slew = regs[ff]
            pins = self.build.ffs[ff]
            for i in (0, 1):
                d, q = (pins["D"], i), (pins["Q"], i)
                hold = self.holds[i].bound(slew=late_slew, hold=True)[0]
                clock_to_q = self.launches[i].bound(self.loads[q], early_slew)[0]
                # Minimize delay - (late clock + hold), then restore the
                # sign at the port to obtain the strictest hold requirement.
                capture.append((d, -(late + hold), ff))
                launch.append((q, early + clock_to_q, ff))
        return dict(self._walk(self.backward, capture, "input")) | dict(
            self._walk(self.forward, launch, "output")
        )
