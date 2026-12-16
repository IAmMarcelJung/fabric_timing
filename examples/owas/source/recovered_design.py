"""Assemble the physical graph and validate every saved endpoint and sampled path.

The sorted register indices in selection.json refer to one exact GDS recovery.
The revision fingerprints protect against applying those indices to a different
placement or to the same layout after instance renumbering.
"""

from __future__ import annotations

import gzip
import json
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, NotRequired, TypedDict

from examples.owas.b907341 import B907341, Cmos5l
from examples.owas.source.layout_inputs import (
    CellPins,
    Connections,
    Instances,
    Ports,
    Tile,
    bits,
    cell_pins,
    fingerprint,
    layout,
    require,
)

if TYPE_CHECKING:
    from examples.owas.source.source_paths import OwasSource


class Selection(TypedDict):
    """Saved reachability data indexed by the sorted register names.

    Attributes
    ----------
    candidates : dict[str, list[int]]
        First reachable registers for each functional port.
    selected : list[str]
        Boundary fixture nets, including the clock tree.
    clock_nets : list[str]
        Nets reachable from UserCLK before any sequential element.
    """

    candidates: dict[str, list[int]]
    selected: list[str]
    clock_nets: list[str]


class Step(TypedDict):
    """One named input-to-output gate arc and its incident flat nets.

    Notes
    -----
    Both nets are recorded so the importer can check the route against
    the recovered graph without trusting the gate order alone.
    """

    instance: str
    cell: str
    input: str
    output: str
    in_net: str
    out_net: str


class Route(TypedDict):
    """Path through the programmable fabric in data propagation order.

    Attributes
    ----------
    pin : str
        External port name.
    ff : str
        Physical register at the other end.
    capture : bool
        True for an input terminating at D, false for an output launched at Q.
    steps : list[Step]
        Combinational gates between the two endpoints.
    source : list[str]
        Route selection methods that produced this chain.
    id : str
        Stable identifier for the sampled route.
    out_wire_pf : float, optional
        Recomputed output wire load, present only for launch paths.
    """

    pin: str
    ff: str
    capture: bool
    steps: list[Step]
    source: list[str]
    id: str
    out_wire_pf: NotRequired[float]


class OwasBuild:
    """Linked design used by the fixture writer and the per-corner analyses.

    Attributes
    ----------
    cells : Instances
        Fully qualified instance names, cell types and flat net connections.
    registers : list[str]
        Stable index order used by the endpoint file and clock reports.
    direct : dict[str, str]
        Ports with exactly one register directly on the same electrical net.
    programmable : dict[str, str]
        Direction of every port with selectable paths to multiple registers.
    input_caps : dict[str, float]
        Physical port capacitances in pF, filled during extraction.
    """

    ports: Ports
    top: Instances
    area: float
    tiles: dict[str, Tile]
    meta: CellPins
    alias: Connections
    cells: Instances
    ffs: dict[str, Connections]
    receiver_cap: defaultdict[str, float]
    owners: defaultdict[str, list[tuple[str, str]]]
    pins: dict[str, str]
    registers: list[str]
    clocks: list[str]
    data: dict[str, str]
    inactive: dict[str, str]
    candidates: dict[str, list[str]]
    direct: dict[str, str]
    programmable: dict[str, str]
    selected: set[str]
    clock_nets: set[str]
    routes: list[Route]
    input_caps: dict[str, float]

    def __init__(self, source: OwasSource, libraries: tuple[Path, ...]) -> None:
        """Link the selected cell corner to this recovered topology.

        Parameters
        ----------
        source : OwasSource
            Layout, endpoint and route inputs for b907341.
        libraries : tuple[Path, ...]
            PDK libraries supplying gate directions and pin loads.
        """
        self.ports, self.top, self.area = layout(source.top_netlist, source.top_lef)
        require(
            fingerprint([self.ports, self.top]) == B907341.wiring_sha256,
            "Unexpected b907341 tile wiring",
        )
        self.tiles = {
            typ: json.loads((source.tiles / f"{typ}.json").read_text())
            for typ in sorted({t for t, _ in self.top.values()})
        }
        require(
            fingerprint(self.tiles) == B907341.tiles_sha256,
            "Unrecognized b907341 tile connectivity",
        )
        used = {c for t in self.tiles.values() for c, _ in t["cells"].values()}
        self.meta = cell_pins(libraries, used)
        self.alias = {}
        for owner, (typ, ports) in self.top.items():
            template = self.tiles[typ]
            require(template["ports"].keys() == ports.keys(), f"{owner}: tile pin mismatch")
            for a, b in template["aliases"].items():
                require(ports[a] not in self.alias, f"{owner}: repeated clock alias")
                self.alias[ports[a]] = ports[b]
        require(len(self.alias) == B907341.passive_crossings, "Invalid passive clock crossings")
        for tile in self.tiles.values():
            for cell, pins in tile["cells"].values():
                require(self.meta[cell].keys() == pins.keys(), f"Library pin mismatch for {cell}")
        self._flatten()
        self._select(json.loads(source.selection.read_text()))
        with (
            gzip.open(source.routes, "rt")
            if source.routes.suffix == ".gz"
            else source.routes.open()
        ) as fp:
            self.routes = json.load(fp)
        self._check_routes()
        self.input_caps = {}

    def canonical(self, net: str) -> str:
        """Trace a continuous clock conductor through its passive crossings.

        Parameters
        ----------
        net : str
            Unmerged top-level net name.

        Returns
        -------
        str
            Representative electrical net name for timing connectivity.
        """
        visited: set[str] = set()
        while net in self.alias:
            require(net not in visited, f"Clock alias cycle at {net}")
            visited.add(net)
            net = self.alias[net]
        return net

    def flat(self, owner: str, local: str) -> str:
        """Resolve a local net to a unique flat name.

        Parameters
        ----------
        owner : str
            Placed tile instance.
        local : str
            Tile port or internal wire name.

        Returns
        -------
        str
            Shared port net or instance-qualified internal net.
        """
        return self.canonical(self.top[owner][1].get(local, owner + "__" + local))

    def _flatten(self) -> None:
        """Expand tile instances and accumulate nominal receiver loads.

        Notes
        -----
        A logical alias can span many physical contacts. Keep all external
        contact locations for the extraction pass, even on a shared net.
        """
        self.cells, self.ffs = {}, {}
        self.receiver_cap = defaultdict(float)
        self.owners = defaultdict(list)
        self.pins = {n: d for p, (d, w) in self.ports.items() for n in bits(p, w)}
        for owner, (typ, ports) in self.top.items():
            for pin, net in ports.items():
                if net in self.pins:
                    self.owners[net].append((owner, pin))
            prefix = owner + "__"
            nets = {p: self.canonical(n) for p, n in ports.items()}
            for i, (cell, pins) in self.tiles[typ]["cells"].items():
                inst = prefix + i
                # Preserve a common flat name for all receivers on one wire.
                connections = {p: nets.setdefault(n, prefix + n) for p, n in pins.items()}
                self.cells[inst] = cell, connections
                if cell == Cmos5l.register:
                    self.ffs[inst] = connections
                for p, n in connections.items():
                    direction, cap = self.meta[cell][p]
                    if direction == "input":
                        self.receiver_cap[n] += cap
        self.registers = sorted(self.ffs)
        self.clocks = [p for p in self.ports if p.endswith(B907341.forwarded_suffix)]
        self.data = {
            p: d
            for p, d in self.pins.items()
            if p.startswith(B907341.data_prefix) and p not in self.clocks
        }
        self.inactive = {
            p: d for p, d in self.pins.items() if p.startswith(B907341.static_prefixes)
        }
        require(
            len(self.ffs) == B907341.registers and len(self.cells) == B907341.cells,
            "Unexpected b907341 gate count",
        )
        require(
            len(self.clocks) == B907341.forwarded_clocks
            and len(self.inactive) == B907341.static_pins,
            "Wrong clock or static port count",
        )
        for p in self.pins:
            require(
                len(self.owners[p]) == (B907341.clock_contacts if p == B907341.clock else 1),
                f"Bad contact count on {p}",
            )

    def _select(self, spec: Selection) -> None:
        """Separate fixed register interfaces from programmable paths.

        Parameters
        ----------
        spec : Selection
            Saved reachability and the fixed boundary nets for this layout.
        """
        require(
            fingerprint(spec) == B907341.selection_sha256,
            "Stale b907341 register selection or topology",
        )
        self.candidates = {
            pin: [self.registers[i] for i in indexes] for pin, indexes in spec["candidates"].items()
        }
        require(self.candidates.keys() == self.data.keys(), "Missing functional pin in selection")
        self.direct = {p: regs[0] for p, regs in self.candidates.items() if len(regs) == 1}
        self.programmable = {p: d for p, d in self.data.items() if p not in self.direct}
        self.selected = set(spec["selected"])
        self.clock_nets = set(spec["clock_nets"])
        require(
            self.clock_nets <= self.selected and set(self.clocks) <= self.clock_nets,
            "Invalid clock selection",
        )
        require(
            all(ps["CLK"] in self.clock_nets for ps in self.ffs.values()), "Missing register tap"
        )
        for pin, ff in self.direct.items():
            end = self.ffs[ff]["D" if self.data[pin] == "input" else "Q"]
            require(end == pin, f"{pin}: no longer directly connected to {ff}")

    def _check_routes(self) -> None:
        """Verify endpoints and every gate arc before copying any path.

        Raises
        ------
        ValueError
            For broken connectivity, loops, duplicates or missing pin coverage.
        """
        identities = set()
        for route in self.routes:
            pin, ff, capture = route["pin"], route["ff"], route["capture"]
            require(
                pin in self.programmable and ff in self.candidates[pin],
                f"{pin}: invalid programmable register {ff}",
            )
            require(capture == (self.data[pin] == "input"), f"{pin}: direction changed")
            steps = route["steps"]
            identity = (pin, ff, tuple((s["instance"], s["input"], s["output"]) for s in steps))
            require(steps and identity not in identities, f"{pin}: duplicate or empty route")
            identities.add(identity)
            net = pin if capture else self.ffs[ff]["Q"]
            seen = {net}
            for step in steps:
                inst, src, dst = step["instance"], step["input"], step["output"]
                require(inst in self.cells, f"{pin}: missing gate {inst}")
                cell, ports = self.cells[inst]
                require(
                    cell == step["cell"]
                    and cell not in (Cmos5l.register, Cmos5l.latch)
                    and ports.get(src) == net == step["in_net"]
                    and ports.get(dst) == step["out_net"]
                    and self.meta[cell][src][0] == "input"
                    and self.meta[cell][dst][0] == "output",
                    f"{pin}: wrong arc at {inst}",
                )
                net = ports[dst]
                require(net not in seen, f"{pin}: route contains a loop")
                seen.add(net)
            require(net == (self.ffs[ff]["D"] if capture else pin), f"{pin}: incorrect endpoint")
            route.pop("out_wire_pf", None)  # Recompute from the supplied extraction.
        require(
            {r["pin"] for r in self.routes} == self.programmable.keys(), "Incomplete route coverage"
        )
