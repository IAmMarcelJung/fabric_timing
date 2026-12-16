"""Discover registered boundaries and first-register routes in flat netlists."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TypedDict

from fabric_timing.programmable.nearby_routes import NearbySearch
from fabric_timing.programmable.nearby_routes import Route as Route
from fabric_timing.programmable.nearby_routes import Step as Step
from fabric_timing.programmable.signal_topology import SignalTopology


class Selection(TypedDict):
    """Serialize endpoint sets as indices into the sorted register names."""

    candidates: dict[str, list[int]]
    selected: list[str]
    clock_nets: list[str]


@dataclass
class Endpoints:
    """Describe the structurally reachable first registers of a design.

    Attributes
    ----------
    candidates : dict[str, list[str]]
        All first registers reached per pin in stable name order.
    direct : dict[str, str]
        Pins with exactly one endpoint. There can be intervening logic.
    programmable : dict[str, str]
        Directions of pins with multiple possible endpoints.
    selected : set[str]
        Nets on single-endpoint paths and all clock nets.
    clock_nets : set[str]
        Union of the combinational fanout of every declared clock.
    register_clocks, forwarded_clocks : dict[str, str]
        Unique root of each register and forwarded clock output.
    feedthroughs : set[str]
        Data outputs reachable from data inputs without crossing a register.
    data : dict[str, str]
        Direction of every registered data pin.
    """

    candidates: dict[str, list[str]]
    direct: dict[str, str]
    programmable: dict[str, str]
    selected: set[str]
    clock_nets: set[str]
    register_clocks: dict[str, str]
    forwarded_clocks: dict[str, str]
    feedthroughs: set[str]
    data: dict[str, str]

    def selection(self) -> Selection:
        """Encode the boundary using sorted net names and register positions.

        Returns
        -------
        Selection
            Compact connectivity record, independent of input mapping order.
            Register positions require the same design and instance names.
        """
        index = {name: i for i, name in enumerate(sorted(self.register_clocks))}
        return Selection(
            candidates={p: [index[r] for r in regs] for p, regs in self.candidates.items()},
            selected=sorted(self.selected),
            clock_nets=sorted(self.clock_nets),
        )


def _domain(net: str, masks: Mapping[str, int], roots: list[str]) -> str:
    """Resolve the single bit reaching a clock terminal.

    Parameters
    ----------
    net : str
        Terminal's electrical net.
    masks : mapping
        Clock reachability at every net in the clock cone.
    roots : list of str
        Root names in bit-index order.

    Returns
    -------
    str
        Unique reachable root.
    """
    bits = masks.get(net, 0)
    if bits.bit_count() != 1:
        reached = [name for i, name in enumerate(roots) if bits & (1 << i)]
        raise ValueError(f"{net}: expected one clock root, found {reached}")
    return roots[bits.bit_length() - 1]


class EndpointGraph(SignalTopology):
    """Find first-register endpoints and sample independent physical chains.

    Notes
    -----
    This is structural reachability. Arc overrides can remove impossible
    pin pairs, but no common programming state or path delay is inferred.
    """

    def _boundary(
        self, starts: list[str], masks: Mapping[str, int], capture: bool
    ) -> tuple[dict[str, list[str]], set[str]]:
        """Trace only the nets shared by a pin and its unique endpoint.

        Parameters
        ----------
        starts : list of str
            Pins of the same direction in mask bit order.
        masks : mapping
            Reachable source bits on each net.
        capture : bool
            Whether pins feed the D terminals of destination registers.

        Returns
        -------
        tuple of dict and set
            Register lists and nets needed for the single-endpoint fixture.
        """
        terminal = self.data_pin if capture else self.output_pin
        choices: dict[str, list[str]] = {pin: [] for pin in starts}
        for ff in self.registers:
            mask = masks.get(self.ffs[ff][terminal], 0)
            while mask:
                bit = mask & -mask
                choices[starts[bit.bit_length() - 1]].append(ff)
                mask -= bit
        # Following the opposite direction intersects the pin's fanout
        # with its register's fanin. Off-path receivers remain loads.
        graph = self.backward if capture else self.forward
        selected: set[str] = set()
        for i, pin in enumerate(starts):
            if not choices[pin]:
                raise ValueError(f"{pin}: no first register reachable at {terminal}")
            if len(choices[pin]) != 1:
                continue
            todo = [self.ffs[choices[pin][0]][terminal]]
            visited: set[str] = set()
            while todo:
                net = todo.pop()
                if net in visited or not masks.get(net, 0) & (1 << i):
                    continue
                visited.add(net)
                todo.extend(edge.before if capture else edge.after for edge in graph.get(net, ()))
            selected.update(visited)
        return choices, selected

    def discover(
        self,
        data: Mapping[str, str],
        roots: Iterable[str],
        *,
        forwarded: Iterable[str] = (),
        controls: Iterable[str] = (),
    ) -> Endpoints:
        """Resolve clock domains, fixed paths and programmable endpoints.

        Parameters
        ----------
        data : mapping
            Data net names with direction "input" or "output".
        roots : iterable of str
            Independent input clock nets.
        forwarded : iterable of str, optional
            Clock outputs that must have exactly one source.
        controls : iterable of str, optional
            Additional register input names that must be unreachable from
            data inputs, e.g. asynchronous resets. Clock taps are checked too.

        Returns
        -------
        Endpoints
            Complete first-register connectivity for the requested ports.

        Raises
        ------
        ValueError
            For ambiguous or missing clocks, data reaching a control,
            inconsistent pin declarations or a pin without a register.
        """
        clocks = sorted(roots)
        outputs = set(forwarded)
        if not clocks or len(set(clocks)) != len(clocks):
            raise ValueError("Expected distinct clock roots")
        if data.keys() & (set(clocks) | outputs) or outputs.intersection(clocks):
            raise ValueError("Clock and data ports must have distinct names")
        invalid = [p for p, d in data.items() if d not in ("input", "output")]
        if invalid:
            raise ValueError(f"Unknown pin directions: {invalid}")
        clocks_at = self.reach(clocks, True)
        register_clocks = {
            ff: _domain(self.ffs[ff][self.clock_pin], clocks_at, clocks) for ff in self.registers
        }
        forwarded_clocks = {p: _domain(p, clocks_at, clocks) for p in sorted(outputs)}
        selected = set(clocks_at)
        candidates: dict[str, list[str]] = {}
        feedthroughs: set[str] = set()
        for direction in ("input", "output"):
            starts = sorted(p for p, d in data.items() if d == direction)
            capture = direction == "input"
            masks = self.reach(starts, capture)
            if capture:
                feedthroughs = {p for p, d in data.items() if d == "output" and p in masks}
                for pin in sorted({self.clock_pin, *controls}):
                    for ff in self.registers:
                        if pin not in self.ffs[ff]:
                            raise ValueError(f"Missing register control {ff}.{pin}")
                        if self.ffs[ff][pin] in masks:
                            raise ValueError(f"Data input reaches register control {ff}.{pin}")
            choices, nets = self._boundary(starts, masks, capture)
            candidates.update(choices)
            selected.update(nets)
            del masks
        direct = {p: regs[0] for p, regs in candidates.items() if len(regs) == 1}
        return Endpoints(
            candidates=candidates,
            direct=direct,
            programmable={p: d for p, d in data.items() if p not in direct},
            selected=selected,
            clock_nets=set(clocks_at),
            register_clocks=register_clocks,
            forwarded_clocks=forwarded_clocks,
            feedthroughs=feedthroughs,
            data=dict(data),
        )

    def nearby(
        self,
        found: Endpoints,
        count: int = 2,
        *,
        eligible: Iterable[str] | None = None,
        excluded_nets: Iterable[str] = (),
        groups: Mapping[str, str] | None = None,
        include_direct: bool = False,
    ) -> list[Route]:
        """Sample short chains to distinct registers in every reachable domain.

        Parameters
        ----------
        found : Endpoints
            Discovery result for this graph.
        count : int, optional
            Desired number of registers per pin. Take fewer when fewer
            are eligible, or more to represent every reachable clock.
        eligible : iterable of str or None, optional
            Restrict sampling to these register instance names.
        excluded_nets : iterable of str, optional
            Block control shortcuts on capture paths without changing
            reachability, launch paths or clock ownership.
        groups : mapping or None, optional
            Register to placement group. Among equal depths prefer a
            previously unused group, then lexical register order.
        include_direct : bool, optional
            Include single-endpoint pins and bare wire connections.

        Returns
        -------
        list of Route
            Physical steps in data order, independent of delay and slew.

        Raises
        ------
        ValueError
            For invalid sampling settings or a missing clock domain.
        """
        pins = found.data if include_direct else found.programmable
        search = NearbySearch(self, found, count, eligible, excluded_nets, groups)
        return [r for p in sorted(pins) for r in search.routes(p)]
