"""Find hold requirements and early arrivals across all register choices.

Loads use the entire flat circuit even when a query selects one clock group.
The graph permits every mux choice independently and gives no delay credit
for wire RC or external loads. These bounds rely on the connected receiver
floor and the NLDM table domains described in the delay table reader.
"""

import heapq
import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from math import inf, isfinite
from pathlib import Path
from typing import Protocol, TypeAlias

from fabric_timing.configuration.register_cell import RegisterCell as RegisterCell
from fabric_timing.domain.interface import Polarity
from fabric_timing.programmable.delay_tables import RegisterTables, read_nldm

# Polarity expansion keeps rise and fall arcs distinct on each electrical net.
Node: TypeAlias = tuple[str, int]
Seed: TypeAlias = tuple[Node, float, str]
PinEdge: TypeAlias = tuple[str, str]
Bound: TypeAlias = tuple[float, str]
Bounds: TypeAlias = dict[PinEdge, Bound]
Connections: TypeAlias = Mapping[str, str]
RegisterTimes: TypeAlias = tuple[float, float, float, float]
RegisterClocks: TypeAlias = dict[str, RegisterTimes]


@dataclass(slots=True, eq=False)
class Graph(Mapping[Node, list[tuple[Node, float]]]):
    """Expose named neighbors for inspection while storing integer edges.

    The read-only mapping returns a fresh list for an existing node and
    raises KeyError for a missing node. Searches use the indexed edges
    directly, so a net name never needs hashing in the inner loop.

    Attributes
    ----------
    names : list of str
        Net names in lexical order, shared by both traversal directions.
    indices : dict
        Rising and falling vertex numbers for each net.
    edges : defaultdict
        Neighbor numbers and delays in ns, in original arc order.
    """

    names: list[str]
    indices: dict[str, tuple[int, int]]
    edges: defaultdict[int, list[tuple[int, float]]]

    def __len__(self) -> int:
        """Count nodes with outgoing edges.

        Returns
        -------
        int
            Number of keys in this direction.
        """
        return len(self.edges)

    def __iter__(self) -> Iterator[Node]:
        """Visit named nodes in insertion order.

        Yields
        ------
        Node
            Source net and polarity for each adjacency list.
        """
        for vertex in self.edges:
            yield self.names[vertex // 2], vertex % 2

    def __getitem__(self, node: Node) -> list[tuple[Node, float]]:
        """Decode one adjacency list without copying the entire graph.

        Parameters
        ----------
        node : Node
            Source net and transition polarity.

        Returns
        -------
        list
            Named adjacent nodes and propagation delays in ns.
        """
        name, edge = node
        pair = self.indices.get(name)
        if pair is None or edge not in (0, 1) or pair[edge] not in self.edges:
            raise KeyError(node)
        return [((self.names[i // 2], i % 2), delay) for i, delay in self.edges[pair[edge]]]


class SearchGraph(Protocol):
    """Expose the flat connectivity required to bound first-register paths."""

    @property
    def cells(self) -> Mapping[str, tuple[str, Connections]]:
        """Supply the electrical connections of every physical cell.

        Returns
        -------
        mapping
            Instance name to Liberty cell name and pin-to-net mapping.
        """
        ...

    @property
    def ffs(self) -> Mapping[str, Connections]:
        """Identify every possible capture or launch register.

        Returns
        -------
        mapping
            Register instance names to their pin connections in the flat graph.
        """
        ...

    @property
    def programmable(self) -> Mapping[str, str]:
        """Identify the ports targeted by the search.

        Returns
        -------
        mapping
            Flat port net name to direction, either input or output.
        """
        ...


def _signal(net: str) -> bool:
    """Identify connected signals, excluding constant Verilog literals.

    Parameters
    ----------
    net : str
        A flat net name, an empty connection or a scalar literal.

    Returns
    -------
    bool
        Whether a transition can traverse the connection.
    """
    if not net or net in {"0", "1"}:
        return False
    return "'" not in net or not re.fullmatch(r"(?i)(?:1)?'(?:s?[bodh])?[01xz]", net)


class MinimumSearch:
    """Search the rise/fall graph in both directions with paired register clocks.

    Attributes
    ----------
    loads : defaultdict[Node, float]
        Minimum receiver capacitances in pF without wire or external load credit.
    forward, backward : Graph
        Read-only mappings from each net and polarity to its neighbors in
        launch or capture search order. Edge delays are in ns.
    arc_count : int
        Number of directed propagation edges after polarity expansion.
    """

    build: SearchGraph
    register_cell: RegisterCell
    loads: defaultdict[Node, float]
    forward: Graph
    backward: Graph
    holds: RegisterTables
    launches: RegisterTables
    arc_count: int

    def __init__(
        self, build: SearchGraph, library: Path | tuple[Path, ...], register_cell: RegisterCell
    ) -> None:
        """Compute load floors before evaluating the cell arc minima.

        Parameters
        ----------
        build : SearchGraph
            Complete graph including off-path loads and all clock groups.
        library : Path or tuple of Path
            One or more Liberty files for this corner, in ns and pF.
        register_cell : RegisterCell
            Sequential endpoint and cell exclusions for this circuit.
        """
        self.build = build
        self.register_cell = register_cell
        self._validate()
        ignored = register_cell.ignored_cells
        used = {cell for cell, _ in build.cells.values()} - ignored
        caps, arcs, self.holds, self.launches = read_nldm(library, used, register_cell)
        self.loads = defaultdict(float)
        names = set(build.programmable)
        for cell, nets in build.cells.values():
            if cell in ignored:
                continue
            names.update(nets.values())
            for pin, (rise, fall) in caps[cell].items():
                if pin in nets and _signal(nets[pin]):
                    self.loads[nets[pin], 0] += rise
                    self.loads[nets[pin], 1] += fall
        # Equal-cost paths are resolved by (net name, polarity). Numbering
        # rise and fall consecutively in lexical order preserves that tie-break.
        ordered = sorted(names)
        del names
        indices = {net: (2 * i, 2 * i + 1) for i, net in enumerate(ordered)}
        self.forward = Graph(ordered, indices, defaultdict(list))
        self.backward = Graph(ordered, indices, defaultdict(list))
        for cell, nets in build.cells.values():
            if cell in ignored:
                continue
            for (source_pin, source_edge, sink_pin, sink_edge), tables in arcs[cell].items():
                if not _signal(nets.get(source_pin, "")) or not _signal(nets.get(sink_pin, "")):
                    continue
                source = indices[nets[source_pin]][source_edge]
                sink = indices[nets[sink_pin]][sink_edge]
                load = self.loads[nets[sink_pin], sink_edge]
                if len(tables) == 1:
                    delay = tables[0].bound(load)[0]
                else:
                    delay = min(table.bound(load)[0] for table in tables)
                self.forward.edges[source].append((sink, delay))
                self.backward.edges[sink].append((source, delay))
        self.arc_count = sum(map(len, self.forward.edges.values()))

    def _validate(self) -> None:
        """Reject ambiguous pin roles and incomplete register inventories."""
        for pin, role in self.build.programmable.items():
            if role not in ("input", "output"):
                raise ValueError(f"Invalid port direction on {pin}: {role}")
        expected = {
            inst for inst, (cell, _) in self.build.cells.items() if cell == self.register_cell.name
        }
        if not expected or expected != self.build.ffs.keys():
            raise ValueError("Register inventory differs from the flat graph")
        for ff, pins in self.build.ffs.items():
            if pins != self.build.cells[ff][1] or not _signal(
                pins.get(self.register_cell.clock, "")
            ):
                raise ValueError(f"Inconsistent register connections for {ff}")

    def _walk(
        self, graph: Graph, seeds: Iterable[Seed], targets: Collection[str], direction: str
    ) -> Iterator[tuple[PinEdge, Bound]]:
        """Run a multi-source shortest-path search from all selected registers.

        Parameters
        ----------
        graph : Graph
            Forward graph for launch or reversed graph for capture.
        seeds : Iterable[Seed]
            Register endpoint, initial cost in ns and register identity.
        targets : collection of str
            Ports included in this clock group.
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
            graph.indices[pin][edge]: (pin, edge)
            for pin in targets
            if self.build.programmable[pin] == direction
            for edge in (0, 1)
        }
        # Local queries may reach very few nets. Keep distances sparse and
        # carry the limiting register on the queue instead of in a second map.
        distance: dict[int, float] = {}
        queue: list[tuple[float, int, str]] = []
        for (net, polarity), value, ff in seeds:
            node = graph.indices[net][polarity]
            if value < distance.get(node, inf):
                distance[node] = value
                heapq.heappush(queue, (value, node, ff))
        while pending and queue:
            cost, here, ff = heapq.heappop(queue)
            if cost != distance[here]:
                continue
            if here in pending:
                pin, edge = pending.pop(here)
                yield (
                    (pin, Polarity.names[edge]),
                    (-cost if direction == "input" else cost, ff),
                )
            for neighbor, delay in graph.edges.get(here, ()):
                candidate = cost + delay
                if candidate < distance.get(neighbor, inf):
                    distance[neighbor] = candidate
                    heapq.heappush(queue, (candidate, neighbor, ff))
        if pending:
            raise ValueError(f"No first register found for {sorted(pending.values())[:4]}")

    def evaluate(
        self, regs: Mapping[str, RegisterTimes], *, pins: Collection[str] | None = None
    ) -> Bounds:
        """Pair each endpoint with its measured early or late register clock.

        Parameters
        ----------
        regs : mapping
            Register to early arrival, late arrival, early slew and late slew
            in ns at the current clock transition.
        pins : collection of str or None, optional
            Ports for one clock group. Supply only that group's registers in
            regs. Omitting pins requires all registers and searches all ports.

        Returns
        -------
        Bounds
            Largest input hold requirement or earliest output arrival per edge,
            each with the register that attained it.
        """
        if not regs or regs.keys() - self.build.ffs.keys():
            raise ValueError("Expected known register clocks")
        if pins is None:
            if self.build.ffs.keys() != regs.keys():
                raise ValueError("Register clock coverage mismatch")
            pins = self.build.programmable.keys()
        unknown = set(pins) - self.build.programmable.keys()
        if unknown:
            raise ValueError(f"Unknown programmable ports: {sorted(unknown)}")
        # A capture-only query need not extrapolate an unused launch surface.
        directions = {self.build.programmable[pin] for pin in pins}
        capture: list[Seed] = []
        launch: list[Seed] = []
        # Stable insertion order also selects a reproducible witness for ties.
        for ff in sorted(regs):
            early, late, early_slew, late_slew = regs[ff]
            if not all(map(isfinite, regs[ff])) or early > late:
                raise ValueError(f"Invalid register clock for {ff}")
            nets = self.build.ffs[ff]
            for i in (0, 1):
                if "input" in directions and _signal(nets.get(self.register_cell.data, "")):
                    d = (nets[self.register_cell.data], i)
                    hold = max(t.bound(slew=late_slew, hold=True)[0] for t in self.holds[i])
                    # Minimize delay - (late clock + hold), then restore the
                    # sign at the port to obtain the strictest requirement.
                    capture.append((d, -(late + hold), ff))
                if "output" in directions and _signal(nets.get(self.register_cell.output, "")):
                    q = (nets[self.register_cell.output], i)
                    clock_to_q = min(
                        t.bound(self.loads[q], early_slew)[0] for t in self.launches[i]
                    )
                    launch.append((q, early + clock_to_q, ff))
        return dict(self._walk(self.backward, capture, pins, "input")) | dict(
            self._walk(self.forward, launch, pins, "output")
        )
