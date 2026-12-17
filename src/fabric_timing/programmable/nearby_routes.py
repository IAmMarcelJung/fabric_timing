"""Select bounded samples of short combinational register paths by gate count."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, NotRequired, TypedDict

from fabric_timing.programmable.signal_topology import Edge, SignalTopology

if TYPE_CHECKING:
    from fabric_timing.programmable.endpoint_graph import Endpoints


class Step(TypedDict):
    """Describe one instance arc and its incident nets in signal-flow order."""

    instance: str
    cell: str
    input: str
    output: str
    in_net: str
    out_net: str


class Route(TypedDict):
    """Record a pin-to-register or register-to-pin chain.

    Attributes
    ----------
    pin, ff : str
        External port and register instance.
    capture : bool
        True for a capture from the port into a register.
    steps : list of Step
        Ordered gate arcs, empty for an electrical connection to the FF.
    source : list of str
        Methods by which the path was selected.
    id : str
        Stable identifier of the route.
    out_wire_pf : float, optional
        Wire capacitance at the output, if extracted by a later stage.
    """

    pin: str
    ff: str
    capture: bool
    steps: list[Step]
    source: list[str]
    id: str
    out_wire_pf: NotRequired[float]


class NearbySearch:
    """Reuse the eligible register indexes across all sampled ports."""

    def __init__(
        self,
        graph: SignalTopology,
        found: Endpoints,
        count: int,
        eligible: Iterable[str] | None,
        excluded_nets: Iterable[str],
        groups: Mapping[str, str] | None,
    ) -> None:
        """Index the allowed endpoints in each search direction.

        Parameters
        ----------
        graph : SignalTopology
            Flattened combinational connectivity.
        found : Endpoints
            First-register candidates and their clock domains.
        count : int
            Target number of distinct registers per data port.
        eligible : iterable of str or None
            Allowed registers, or None to accept all.
        excluded_nets : iterable of str
            Nets to avoid on input paths.
        groups : mapping or None
            Optional placement groups for resolving equal depths.
        """
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError("Expected a positive integer route count")
        self.graph = graph
        self.found = found
        self.count = count
        self.groups = groups or {}
        self.blocked = set(excluded_nets)
        self.allowed = set(graph.registers if eligible is None else eligible)
        if unknown := self.allowed - graph.ffs.keys():
            raise ValueError(f"Unknown eligible registers: {sorted(unknown)}")
        self.capture: dict[str, list[str]] = defaultdict(list)
        self.launch: dict[str, list[str]] = defaultdict(list)
        for ff in sorted(self.allowed):
            pins = graph.ffs[ff]
            self.capture[pins[graph.data_pin]].append(ff)
            self.launch[pins[graph.output_pin]].append(ff)

    def _choose(
        self,
        hits: list[str],
        chosen: list[str],
        missing: set[str],
        limit: int,
    ) -> None:
        """Resolve ties within a layer and reserve space for unseen clocks.

        Parameters
        ----------
        hits : list of str
            Registers reached at this depth.
        chosen : list of str
            Ordered result, updated in place.
        missing : set of str
            Remaining domains, updated when a register is accepted.
        limit : int
            Desired number of registers, including the domain minimum.
        """
        hits.sort()
        clocks = self.found.register_clocks
        seen = {self.groups.get(ff, ff) for ff in chosen}
        while hits and len(chosen) < limit:
            if len(missing) == limit - len(chosen):
                hits = [ff for ff in hits if clocks[ff] in missing]
                if not hits:
                    break
            ff = next((f for f in hits if self.groups.get(f, f) not in seen), hits[0])
            hits.remove(ff)
            chosen.append(ff)
            seen.add(self.groups.get(ff, ff))
            missing.discard(clocks[ff])

    def routes(self, pin: str) -> list[Route]:
        """Run breadth-first search from one data port.

        Parameters
        ----------
        pin : str
            Port name in the discovery result.

        Returns
        -------
        list of Route
            Short routes reaching distinct registers. Return all available
            endpoints if fewer than requested remain after exclusions.
        """
        capture = self.found.data[pin] == "input"
        graph = self.graph.forward if capture else self.graph.backward
        targets = self.capture if capture else self.launch
        candidates = self.found.candidates[pin]
        clocks = self.found.register_clocks
        missing = {clocks[ff] for ff in candidates}
        allowed = self.allowed.intersection(candidates)
        unreachable = missing - {clocks[ff] for ff in allowed}
        if unreachable:
            raise ValueError(f"{pin}: no eligible register in clock domains {sorted(unreachable)}")
        limit = max(len(missing), min(self.count, len(allowed)))
        chosen: list[str] = []
        # Mark exclusions and the origin as visited up front. Every arc in a
        # wide routing layer then needs just one membership check, even in a loop.
        previous: dict[str, Edge | None] = dict.fromkeys(self.blocked) if capture else {}
        layer = [] if pin in previous else [pin]
        previous[pin] = None
        terminals = targets.keys()
        while layer:
            # Usually few nets in a layer terminate at a register. Intersect
            # only for the hits, which _choose sorts before breaking ties.
            # Keep the original traversal order for equal-length paths.
            hits = [ff for net in terminals & layer for ff in targets[net] if ff in allowed]
            if hits:
                self._choose(hits, chosen, missing, limit)
            if len(chosen) == limit:
                break
            following = []
            for net in layer:
                for edge in graph.get(net, ()):
                    other = edge.after if capture else edge.before
                    if other in previous:
                        continue
                    previous[other] = edge
                    following.append(other)
            layer = following
        if missing:
            raise ValueError(f"{pin}: exclusions block clock domains {sorted(missing)}")
        return [self._route(pin, ff, capture, previous) for ff in chosen]

    def _route(
        self, pin: str, ff: str, capture: bool, previous: Mapping[str, Edge | None]
    ) -> Route:
        """Walk toward the port and emit steps in physical signal-flow order.

        Parameters
        ----------
        pin : str
            Boundary net.
        ff : str
            Register instance selected for this path.
        capture : bool
            Whether traversal started from an input port.
        previous : mapping
            First edge used to reach each net. The origin and blocked nets
            have no predecessor.

        Returns
        -------
        Route
            Arc-level chain and a deterministic topology identifier.
        """
        graph = self.graph
        net = graph.ffs[ff][graph.data_pin if capture else graph.output_pin]
        steps: list[Step] = []
        while net != pin:
            edge = previous[net]
            assert edge is not None, "A selected path cannot cross a blocked net"
            steps.append(
                Step(
                    instance=edge.instance,
                    cell=graph.cells[edge.instance][0],
                    input=edge.src,
                    output=edge.dst,
                    in_net=edge.before,
                    out_net=edge.after,
                )
            )
            net = edge.before if capture else edge.after
        if capture:
            steps.reverse()
        payload = json.dumps([pin, ff, steps], sort_keys=True).encode()
        return Route(
            pin=pin,
            ff=ff,
            capture=capture,
            steps=steps,
            source=["nearby"],
            id=hashlib.sha256(payload).hexdigest()[:16],
        )
