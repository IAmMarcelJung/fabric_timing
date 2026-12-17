"""Prepare a registered-only route model from mapped flat or tiled Verilog.

The normal structural provider rejects combinational bypass paths. This
provider explicitly selects and reports a different scope: first-register
timing across sampled routes, with independent minimum path searches.
"""

import json
from collections import defaultdict
from pathlib import Path
from typing import ClassVar

from fabric_timing.configuration.fabric_spec import Fabric
from fabric_timing.configuration.route_settings import Sampling
from fabric_timing.configuration.selection_policy import EndpointPolicy
from fabric_timing.domain.interface import Model
from fabric_timing.export.artifacts import compressed_report
from fabric_timing.measurement.context import Context
from fabric_timing.measurement.physical_inputs import PhysicalInputs
from fabric_timing.programmable.endpoint_graph import EndpointGraph
from fabric_timing.programmable.fixture_writer import FixtureWriter
from fabric_timing.programmable.liberty_tables import read_pins
from fabric_timing.programmable.route_circuit import Cells, RouteCircuit
from fabric_timing.programmable.route_measurement import RouteMeasurement
from fabric_timing.programmable.route_selection import RouteSelection, RouteSelector
from fabric_timing.programmable.route_wires import RouteWire
from fabric_timing.tiles.parasitic_network import Fragment, header
from fabric_timing.tiles.spef_parser import read_spef
from fabric_timing.tiles.tile_metadata import TileMetadata
from fabric_timing.tiles.verilog_parser import Module, read_module


def _instances(module: Module) -> Cells:
    """Collect scalar library pin connections from the assembled design.

    Parameters
    ----------
    module : Module
        Flattened mapped network.

    Returns
    -------
    Cells
        Connected nets indexed by instance and cell pin.
    """
    cells: Cells = {}
    for inst, leaf in module.instances.items():
        pins = {}
        for pin, bits in leaf.connections.items():
            if len(bits) > 1:
                raise ValueError(f"{inst}/{pin}: sampling requires scalar leaf pins")
            if bits:
                pins[pin] = bits[0]
        # Physical fillers and decaps may have no signal pins or timing view.
        if pins:
            cells[inst] = leaf.kind, pins
    return cells


def _ports(module: Module, fabric: Fabric) -> tuple[dict[str, str], dict[str, str]]:
    """Identify physical ports before excluding static and clock roles.

    Parameters
    ----------
    module : Module
        Assembled macro.
    fabric : Fabric
        Declared pin roles.

    Returns
    -------
    tuple
        All physical directions and the subset of functional data pins.
    """
    raw = module.port_bits()
    if "B" in raw.values():
        raise ValueError("Bidirectional ports need a directional model")
    pins = {pin: "input" if direction == "I" else "output" for pin, direction in raw.items()}
    for root in fabric.clocks:
        if pins.get(root) != "input":
            raise ValueError(f"Unknown input clock {root}")
    special = set(fabric.static) | set(fabric.clocks) | set(fabric.forwarded)
    if not special <= pins.keys() or any(pins[p] != "output" for p in fabric.forwarded):
        raise ValueError("Static or forwarded pin missing or incorrectly declared")
    return pins, {p: d for p, d in pins.items() if p not in special}


class ProgrammableProvider:
    """Sample mapped paths between interface pins and first registers.

    Parameters
    ----------
    settings : Sampling
        Explicit register cell and endpoint selection policy.
    """

    supports_tile_spefs: ClassVar[bool] = True

    def __init__(self, settings: Sampling) -> None:
        """Select the data register and sampling settings.

        Parameters
        ----------
        settings : Sampling
            Policy shared by all corners.
        """
        self.settings = settings

    def _circuit(
        self, context: Context, module: Module, rc: dict[str, Fragment], metadata: TileMetadata
    ) -> tuple[RouteCircuit, RouteSelection]:
        """Trace register endpoints and sample paths without reading a route cache.

        Parameters
        ----------
        context : Context
            Corner and port roles.
        module : Module
            Assembled netlist with scalar leaf pins.
        rc : dict
            Extracted nets by name.
        metadata : TileMetadata
            Physical identities retained during tile assembly.

        Returns
        -------
        tuple
            Circuit for the shared sampler and its reachability record.
        """
        fabric = context.project.fabric
        reg = self.settings.register
        pins, data = _ports(module, fabric)
        cells = _instances(module)
        meta = read_pins(context.corner.libraries, {kind for kind, _ in cells.values()})
        ffs = {inst: nets for inst, (kind, nets) in cells.items() if kind == reg.name}
        if not ffs:
            raise ValueError(f"No {reg.name} registers in {fabric.top}")
        graph = EndpointGraph(
            cells,
            meta,
            ffs,
            closed_cells=reg.ignored_cells,
            register_pins=(reg.data, reg.output, reg.clock),
        )
        found = graph.discover(
            data, fabric.clocks, forwarded=fabric.forwarded, controls=self.settings.ties
        )
        if found.forwarded_clocks != fabric.forwarded:
            raise ValueError("Forwarded clock source disagrees with connectivity")
        selection = RouteSelector(self.settings, metadata).select(graph, found)
        receiver: defaultdict[str, float] = defaultdict(float)
        for kind, nets in cells.values():
            for pin, net in nets.items():
                direction, load = meta[kind][pin]
                if direction == "input":
                    receiver[net] += load
        caps = {
            p: receiver[p] + (sum(rc[p].capacitances.values()) if p in rc else 0.0) for p in pins
        }
        circuit = RouteCircuit(
            top=fabric.top,
            pins=pins,
            data=data,
            cells=cells,
            meta=meta,
            ffs=ffs,
            register=reg,
            register_clocks=found.register_clocks,
            forwarded=found.forwarded_clocks,
            selected=found.clock_nets | selection.direct.keys(),
            direct=selection.direct,
            candidates=selection.candidates,
            local=self.settings.coverage.mode == "local",
            routes=selection.routes,
            receiver_cap=receiver,
            input_caps=caps,
            ties=self.settings.ties,
            area=fabric.area,
        )
        circuit.check_routes()
        return circuit, selection

    def measure(self, context: Context) -> Model:
        """Run registered timing and report the scope of each sampled view.

        Parameters
        ----------
        context : Context
            Mapped design, worker resources, output directory and corner.

        Returns
        -------
        Model
            Registered timing with a list of combinational outputs outside coverage.
        """
        fabric = context.project.fabric
        if fabric.case_analysis:
            raise ValueError(
                "Use structural timing for case analysis or supply a configured netlist"
            )
        physical = PhysicalInputs.resolve(fabric, context.corner)
        # Also assemble single-level flat designs to resolve aliases and use
        # the same terminal names for extracted and deliberately ideal wires.
        assembly = physical.assembly
        if self.settings.coverage.mode == "local" or self.settings.endpoints != EndpointPolicy():
            netlist, spef, ideal, metadata = assembly.build_with_metadata(context.work / "mapped")
        else:
            netlist, spef, ideal = assembly.build_with_coverage(context.work / "mapped")
            metadata = TileMetadata()
        module = read_module(netlist, fabric.top)
        fragments = {frag.name: frag for frag in read_spef(spef, fabric.top)}
        circuit, selection = self._circuit(context, module, fragments, metadata)
        found = selection.found
        del metadata
        if circuit.local:
            print(
                f"{context.corner.name}  local placement required. "
                f"Excluded {selection.summary['excluded_pin_clock_pairs']} pin/clock pairs. "
                "Check coverage.json.gz before integration.",
                flush=True,
            )
        missing = circuit.nets - fragments.keys()
        driver_only = self._check_missing(circuit, missing, ideal, spef_supplied=spef is not None)
        print(
            f"{context.corner.name}  sampled registered paths only. "
            f"{len(found.feedthroughs)} possible bypass outputs excluded. "
            f"{len(missing)} selected nets use ideal wires, including "
            f"{len(driver_only)} driver-only nets.",
            flush=True,
        )
        trees = {net: RouteWire(net, fragments.get(net)) for net in circuit.nets}
        FixtureWriter(circuit, trees, header(fabric.top)).write(context.work)
        self._reports(context.reports, selection)
        model = RouteMeasurement(circuit).measure(context)
        model.details.update(
            inputs_sha256=physical.hashes(),
            parasitics=physical.coverage(),
            mode="sampled registered paths only",
            excluded_feedthrough_outputs=sorted(found.feedthroughs),
            selected_ideal_nets=sorted(missing),
            driver_only_ideal_nets=sorted(driver_only),
            paths_per_pin=self.settings.paths_per_pin,
            endpoint_coverage=selection.summary,
            register_cell=self.settings.register.name,
            register_ties=self.settings.ties,
            tile_types=len(fabric.tiles),
        )
        return model

    @staticmethod
    def _check_missing(
        circuit: RouteCircuit,
        missing: set[str],
        ideal: frozenset[str],
        *,
        spef_supplied: bool = True,
    ) -> set[str]:
        """Identify unloaded internal outputs and validate missing SPEF records.

        Parameters
        ----------
        circuit : RouteCircuit
            Flattened physical wiring.
        missing : set
            Required nets with no SPEF records.
        ideal : frozenset
            Terminals entirely in unextracted views.
        spef_supplied : bool, optional
            Require records on wired nets when extraction is available.

        Returns
        -------
        set of str
            Missing internal nets with a single cell output and no receivers.
        """
        if not missing:
            return set()
        # Count all cell pins before applying exemptions. A load outside a
        # sampled path still prevents its driver from being classified as open.
        terminals: defaultdict[str, list[str]] = defaultdict(list)
        for kind, pins in circuit.cells.values():
            for pin, net in pins.items():
                if net in missing:
                    terminals[net].append(circuit.meta[kind][pin][0])
        driver_only = {
            net
            for net, roles in terminals.items()
            if roles == ["output"] and net not in circuit.pins
        }
        required = missing - driver_only
        if spef_supplied and required:
            for inst, (_, pins) in circuit.cells.items():
                for pin, net in pins.items():
                    if net in required and f"{inst}/{pin}" not in ideal:
                        raise ValueError(f"Missing selected SPEF net {net} at {inst}/{pin}")
        return driver_only

    @staticmethod
    def _reports(directory: Path, selection: RouteSelection) -> None:
        """Keep enough evidence to audit the sampled route identities.

        Parameters
        ----------
        directory : Path
            Reports for this corner.
        selection : RouteSelection
            Physical and effective endpoint sets and ordered sampled routes.
        """
        found = selection.found
        with compressed_report(directory / "coverage.json.gz") as out:
            json.dump(selection.report(), out, sort_keys=True)
        with compressed_report(directory / "selection.json.gz") as out:
            json.dump(
                {
                    **found.selection(),
                    "register_clocks": found.register_clocks,
                    "fixed_pins": selection.direct,
                },
                out,
                sort_keys=True,
            )
        with compressed_report(directory / "route_paths.json.gz") as out:
            json.dump(selection.routes, out, sort_keys=True)
