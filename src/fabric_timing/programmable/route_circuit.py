"""Describe the physical connectivity shared by clock and route measurements."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TypeAlias

from fabric_timing.configuration.inputs import identifier
from fabric_timing.programmable.endpoint_graph import Route
from fabric_timing.programmable.minimum_search import RegisterCell

Cells: TypeAlias = dict[str, tuple[str, dict[str, str]]]
CellPins: TypeAlias = dict[str, dict[str, tuple[str, float]]]


def require(condition: object, reason: str) -> None:
    """Check a design invariant independently of Python optimization flags.

    Parameters
    ----------
    condition : object
        Required condition.
    reason : str
        Error message including the offending pin or net.
    """
    if not condition:
        raise ValueError(reason)


@dataclass
class RouteCircuit:
    """Represent a linked network and the sampled registered interface.

    Parameters
    ----------
    top : str
        Module name of the original design.
    pins, data : dict
        Directions of all ports and of the subset carrying functional data.
    cells, meta : dict
        Flat instance connectivity and pin directions with receiver loads in pF.
    ffs : dict
        Register pin connections by flat instance.
    register : RegisterCell
        Cell and pin conventions supplied for this technology.
    register_clocks, forwarded : dict
        Input clock root for each register and each forwarded output.
    selected : set
        Nets to keep in the actual clock and direct-pin fixture.
    direct : dict
        Pins sharing a net with a single first register, mapped to that register.
    candidates : dict
        Reachable first registers per functional port.
    routes : list
        Selected chains for all data pins outside the direct set.
    receiver_cap, input_caps : mapping
        Intrinsic receiver loads by net and complete port loads in pF.
    ties : dict, optional
        Constant values on additional inputs of an isolated register.
    area : float or None, optional
        Physical area in square micrometers.
    local : bool, optional
        Restrict the early search to each pin's allowed register set.
    """

    top: str
    pins: dict[str, str]
    data: dict[str, str]
    cells: Cells
    meta: CellPins
    ffs: dict[str, dict[str, str]]
    register: RegisterCell
    register_clocks: dict[str, str]
    forwarded: dict[str, str]
    selected: set[str]
    direct: dict[str, str]
    candidates: dict[str, list[str]]
    routes: list[Route]
    receiver_cap: Mapping[str, float]
    input_caps: Mapping[str, float]
    ties: dict[str, int] = field(default_factory=dict)
    area: float | None = None
    local: bool = False
    programmable: dict[str, str] = field(init=False)
    domains: dict[str, tuple[str, ...]] = field(init=False)

    def __post_init__(self) -> None:
        """Check endpoints and assign arcs by actual register clock root."""
        reg = self.register
        if self.register_clocks.keys() != self.ffs.keys() or not self.ffs:
            raise ValueError("Missing or extraneous register clock roots")
        for pin, value in self.ties.items():
            identifier(pin)
            if value not in (0, 1) or pin in (reg.data, reg.output, reg.clock):
                raise ValueError(f"Invalid register tie on {pin}")
            if self.meta[reg.name].get(pin, ("", 0.0))[0] != "input":
                raise ValueError(f"Unknown register input {pin}")
        self.programmable = {p: d for p, d in self.data.items() if p not in self.direct}
        require(self.data.keys() == self.candidates.keys(), "Incomplete endpoint selection")
        self.domains = {p: (c,) for p, c in self.forwarded.items()}
        for port, registers in self.candidates.items():
            if not registers or any(ff not in self.ffs for ff in registers):
                raise ValueError(f"Invalid endpoints for {port}")
            self.domains[port] = tuple(sorted({self.register_clocks[ff] for ff in registers}))
        for pin, ff in self.direct.items():
            endpoint = reg.data if self.data[pin] == "input" else reg.output
            require(
                self.candidates[pin] == [ff] and self.ffs[ff][endpoint] == pin,
                f"{pin}: no longer directly connected to {ff}",
            )

    @property
    def nets(self) -> set[str]:
        """Collect every physical net needed for either timing fixture.

        Returns
        -------
        set of str
            Clock and direct data wires plus all nets traversed by the samples.
        """
        return (
            self.selected
            | set(self.programmable)
            | {
                net
                for route in self.routes
                for step in route["steps"]
                for net in (step["in_net"], step["out_net"])
            }
        )

    def check_routes(self) -> None:
        """Reject miswired, duplicate, cyclic or missing pin-to-clock samples."""
        identities = set()
        covered = set()
        reg = self.register
        for route in self.routes:
            pin, ff, capture = route["pin"], route["ff"], route["capture"]
            require(
                pin in self.programmable and ff in self.candidates[pin],
                f"{pin}: invalid programmable register {ff}",
            )
            require(capture == (self.data[pin] == "input"), f"{pin}: direction changed")
            steps = route["steps"]
            identity = (pin, ff, tuple((s["instance"], s["input"], s["output"]) for s in steps))
            require(identity not in identities, f"{pin}: duplicate route")
            identities.add(identity)
            covered.add((pin, self.register_clocks[ff]))
            net = pin if capture else self.ffs[ff][reg.output]
            seen = {net}
            for step in steps:
                inst, src, dst = step["instance"], step["input"], step["output"]
                require(inst in self.cells, f"{pin}: missing gate {inst}")
                cell, ports = self.cells[inst]
                require(
                    cell == step["cell"]
                    and cell != reg.name
                    and cell not in reg.ignored_cells
                    and ports.get(src) == net == step["in_net"]
                    and ports.get(dst) == step["out_net"]
                    and self.meta[cell][src][0] == "input"
                    and self.meta[cell][dst][0] == "output",
                    f"{pin}: wrong arc at {inst}",
                )
                net = ports[dst]
                require(net not in seen, f"{pin}: route contains a loop")
                seen.add(net)
            require(
                net == (self.ffs[ff][reg.data] if capture else pin), f"{pin}: incorrect endpoint"
            )
            route.pop("out_wire_pf", None)
        expected = {(pin, root) for pin in self.programmable for root in self.domains[pin]}
        if expected != covered:
            raise ValueError(f"Incomplete route coverage for {sorted(expected - covered)[:5]}")
