"""Assemble the physical graph and validate every saved endpoint and sampled path.

The sorted register indices in selection.json refer to one exact GDS recovery.
The revision fingerprints protect against applying those indices to a different
placement or to the same layout after instance renumbering.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

from examples.owas.b907341 import B907341, Cmos5l
from examples.owas.source.layout_inputs import (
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
from examples.owas.source.parasitic_inputs import Parasitics
from examples.owas.source.physical_data import payload, tile_file
from fabric_timing.programmable.endpoint_graph import EndpointGraph, Route, Selection
from fabric_timing.programmable.liberty_tables import CellPins
from fabric_timing.programmable.minimum_search import RegisterCell
from fabric_timing.programmable.route_circuit import RouteCircuit

if TYPE_CHECKING:
    from examples.owas.source.source_paths import OwasSource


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
    parasitics : Parasitics
        Wire inputs resolved against the placed tile types for this corner.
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
    parasitics: Parasitics

    def __init__(
        self,
        source: OwasSource,
        libraries: tuple[Path, ...],
        *,
        top_override: Path | None = None,
        tile_overrides: Mapping[str, Path] | None = None,
    ) -> None:
        """Link the selected cell corner to this recovered topology.

        Parameters
        ----------
        source : OwasSource
            Layout, endpoint and route inputs for b907341.
        libraries : tuple[Path, ...]
            PDK libraries supplying gate directions and pin loads.
        top_override, tile_overrides : Path and mapping of str to Path, optional
            Top and per-type extractions chosen for the current corner.
        """
        self.ports, self.top, self.area = layout(source.top_netlist, source.top_lef)
        require(
            fingerprint([self.ports, self.top]) == B907341.wiring_sha256,
            "Unexpected b907341 tile wiring",
        )
        self.tiles = {
            typ: json.loads(payload(tile_file(source.tiles, f"{typ}.json")))
            for typ in sorted({t for t, _ in self.top.values()})
        }
        require(
            fingerprint(self.tiles) == B907341.tiles_sha256,
            "Unrecognized b907341 tile connectivity",
        )
        # Reject unknown or incomplete RC selections before expanding the graph.
        self.parasitics = Parasitics.select(source, self.tiles.keys(), top_override, tile_overrides)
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
        selection = json.loads(payload(source.selection)) if source.selection is not None else None
        self._select(selection)
        self.routes = json.loads(payload(source.routes))
        self.input_caps = {}
        self._check_routes()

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

    def _select(self, spec: Selection | None) -> None:
        """Separate fixed register interfaces from programmable paths.

        Parameters
        ----------
        spec : Selection or None
            Optional previously saved reachability. If absent, derive it
            from the recovered wiring with the package graph traversal.
        """
        if spec is None:
            graph = EndpointGraph(self.cells, self.meta, self.ffs, closed_cells=(Cmos5l.latch,))
            spec = graph.discover(
                self.data, (B907341.clock,), forwarded=self.clocks, controls=("RESET_B",)
            ).selection()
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

    def circuit(self) -> RouteCircuit:
        """Map this layout's clock and cell conventions into the timing API.

        Returns
        -------
        RouteCircuit
            Shared graph, selected routes and physical port loads.
        """
        return RouteCircuit(
            top=B907341.top,
            pins=self.pins,
            data=self.data,
            cells=self.cells,
            meta=self.meta,
            ffs=self.ffs,
            register=RegisterCell(Cmos5l.register, ignored_cells=Cmos5l.excluded_from_search),
            register_clocks=dict.fromkeys(self.registers, B907341.clock),
            forwarded=dict.fromkeys(self.clocks, B907341.clock),
            selected=self.selected,
            direct=self.direct,
            candidates=self.candidates,
            routes=self.routes,
            receiver_cap=self.receiver_cap,
            input_caps=self.input_caps,
            ties={"RESET_B": 1},
            area=self.area,
        )

    def _check_routes(self) -> None:
        """Check the saved paths against the recovered graph before extraction."""
        self.circuit().check_routes()
