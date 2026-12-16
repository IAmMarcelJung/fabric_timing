"""Build a directed net graph with explicit cuts at sequential cells."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import NamedTuple, TypeAlias

Connections: TypeAlias = Mapping[str, str]
Cells: TypeAlias = Mapping[str, tuple[str, Connections]]
Directions: TypeAlias = Mapping[str, Mapping[str, str | tuple[str, float]]]
Arcs: TypeAlias = Mapping[str, Iterable[tuple[str, str]]]


class Edge(NamedTuple):
    """One signal-flow edge, indexed by either its source or its destination."""

    instance: str
    src: str
    dst: str
    before: str
    after: str


Adjacency: TypeAlias = dict[str, list[Edge]]


def _directions(meta: Directions) -> dict[str, dict[str, str]]:
    """Allow plain directions and Liberty direction/capacitance pairs.

    Parameters
    ----------
    meta : Directions
        Per-cell definitions keyed by library pin.

    Returns
    -------
    dict[str, dict[str, str]]
        Direction strings for all cell pins.
    """
    return {
        cell: {p: d if isinstance(d, str) else d[0] for p, d in pins.items()}
        for cell, pins in meta.items()
    }


def _arcs(
    pins: Mapping[str, Mapping[str, str]], overrides: Arcs | None
) -> dict[str, list[tuple[str, str]]]:
    """Build deterministic pin pairs once per cell type.

    Parameters
    ----------
    pins : mapping
        Cell pin directions.
    overrides : Arcs or None
        Optional explicit arcs for some or all cell types.

    Returns
    -------
    dict[str, list[tuple[str, str]]]
        Sorted pairs of source and destination pins for each type.
    """
    pairs = {}
    if overrides is not None and (unknown := overrides.keys() - pins.keys()):
        raise ValueError(f"Unknown arc cell types: {sorted(unknown)}")
    for cell, directions in pins.items():
        inputs = {p for p, d in directions.items() if d == "input"}
        outputs = {p for p, d in directions.items() if d == "output"}
        if overrides is not None and cell in overrides:
            arcs = set(overrides[cell])
            for src, dst in arcs:
                if src not in inputs or dst not in outputs:
                    raise ValueError(f"Invalid arc {cell}.{src} -> {dst}")
        else:
            arcs = {(src, dst) for src in inputs for dst in outputs}
        pairs[cell] = sorted(arcs)
    return pairs


class SignalTopology:
    """Hold the directed combinational edges and named register terminals.

    Notes
    -----
    A graph borrows the caller's physical connections. Keep them unchanged
    for the lifetime of the graph. Every connected pin must have a defined
    direction. Supply pins and disconnected ports should be omitted.
    """

    def __init__(
        self,
        cells: Cells,
        meta: Directions,
        ffs: Mapping[str, Connections],
        *,
        closed_cells: Iterable[str] = (),
        register_pins: tuple[str, str, str] = ("D", "Q", "CLK"),
        arcs: Arcs | None = None,
    ) -> None:
        """Index all driven nets, skipping transmission across storage elements.

        Parameters
        ----------
        cells : Cells
            Instance name to cell type and pin-to-net mapping.
        meta : Directions
            Library cell directions or pairs of direction and capacitance.
        ffs : mapping
            Register instance names to their connections, as in cells.
        closed_cells : iterable of str, optional
            Other cell types that cannot propagate a signal, e.g. latches.
        register_pins : tuple of str, optional
            Data, output and clock terminals shared by the registers.
        arcs : Arcs or None, optional
            Cell-specific input/output pairs. A cell without an override
            propagates from every connected input to every connected output.

        Raises
        ------
        ValueError
            For inconsistent connectivity, pin roles or multiple drivers.
        """
        self.cells = cells
        self.ffs = ffs
        self.data_pin, self.output_pin, self.clock_pin = register_pins
        self.forward: Adjacency = defaultdict(list)
        self.backward: Adjacency = defaultdict(list)
        self.registers = sorted(ffs)
        if not self.registers or set(self.registers) - cells.keys():
            raise ValueError("Expected connected register instances in the netlist")
        directions = _directions(meta)
        pairs = _arcs(directions, arcs)
        closed = set(closed_cells)
        driven: set[str] = set()
        # Stable fanout order also makes equal-length paths independent of
        # dictionary insertion order in the imported design.
        for instance in sorted(cells):
            cell, pins = cells[instance]
            roles = directions.get(cell, {})
            for pin, net in pins.items():
                if roles.get(pin) not in ("input", "output") or not net:
                    raise ValueError(f"Invalid connection {instance}.{pin} ({cell})")
                if roles[pin] == "output":
                    if net in driven:
                        raise ValueError(f"Multiple drivers on {net}")
                    driven.add(net)
            if instance in ffs:
                if ffs[instance] != pins:
                    raise ValueError(f"Inconsistent register connections at {instance}")
                for pin, role in zip(register_pins, ("input", "output", "input"), strict=True):
                    if pin not in pins or roles[pin] != role:
                        raise ValueError(f"Expected register {role} {instance}.{pin}")
                continue
            if cell in closed:
                continue
            for src, dst in pairs.get(cell, ()):
                if src in pins and dst in pins:
                    edge = Edge(instance, src, dst, pins[src], pins[dst])
                    self.forward[edge.before].append(edge)
                    self.backward[edge.after].append(edge)

    def _finish_order(self, starts: list[str], forward: bool) -> list[str]:
        """Visit reachable nets in depth-first postorder without recursion.

        Parameters
        ----------
        starts : list of str
            Sources of the reachability query.
        forward : bool
            Whether traversal follows the flow of data.

        Returns
        -------
        list of str
            Reachable nets in increasing order of DFS finish time.
        """
        graph = self.forward if forward else self.backward
        visited: set[str] = set()
        finished: list[str] = []
        stack = [(start, False) for start in starts]
        while stack:
            net, leaving = stack.pop()
            if leaving:
                finished.append(net)
            elif net not in visited:
                visited.add(net)
                stack.append((net, True))
                for edge in graph.get(net, ()):
                    other = edge.after if forward else edge.before
                    if other not in visited:
                        stack.append((other, False))
        return finished

    def reach(self, starts: list[str], forward: bool) -> dict[str, int]:
        """Trace all sources simultaneously, including through routing loops.

        Parameters
        ----------
        starts : list of str
            Distinct initial nets in bit-index order.
        forward : bool
            True to follow signal flow, false to walk upstream.

        Returns
        -------
        dict[str, int]
            One bit per source for each net it can reach.

        Notes
        -----
        Kosaraju's two traversals order the strongly connected components
        from sources to sinks. Within a component every net shares the same
        source mask. Collect incoming masks on the reverse traversal so each
        arc is examined at most twice, even in a dense routing fabric.
        """
        order = self._finish_order(starts, forward)
        remaining = set(order)
        masks = {start: 1 << i for i, start in enumerate(starts)}
        reverse = self.backward if forward else self.forward
        for start in reversed(order):
            if start not in remaining:
                continue
            remaining.remove(start)
            component = [start]
            bits = masks.get(start, 0)
            # Appending to the list extends this traversal. Only unassigned
            # reachable predecessors belong to the current component.
            for net in component:
                for edge in reverse.get(net, ()):
                    other = edge.before if forward else edge.after
                    bits |= masks.get(other, 0)
                    if other in remaining:
                        remaining.remove(other)
                        component.append(other)
            for net in component:
                masks[net] = bits
        return masks
