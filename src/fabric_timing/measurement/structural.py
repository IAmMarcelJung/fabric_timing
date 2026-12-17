"""Assemble linked gate-level inputs and reduce structural sweeps to Liberty arcs.

The pin inventory is shared across the sweep. Every modeled transition
must have early and late measurements at every grid point.
"""

import re
from concurrent.futures import ThreadPoolExecutor
from typing import ClassVar

from fabric_timing.configuration.inputs import identifier
from fabric_timing.configuration.settings import Fabric
from fabric_timing.domain.interface import Model, Pin
from fabric_timing.hierarchical.child_views import audit
from fabric_timing.measurement.boundary_probe import BoundaryProbe
from fabric_timing.measurement.context import Context
from fabric_timing.measurement.feedthroughs import FeedthroughProbe
from fabric_timing.measurement.grid_sweep import BoundaryTables, Sweep
from fabric_timing.measurement.opensta import unannotated
from fabric_timing.measurement.physical_inputs import PhysicalInputs


class Structural:
    """Characterize registered data, reset release, clocks and optional feedthroughs.

    The provider links one flat design per PVT. A tiled design first passes
    through the assembly step. Every clock is propagated, while a separate
    virtual reference supplies the launch and capture times for external data.
    """

    supports_tile_spefs: ClassVar[bool] = True

    def measure(self, context: Context, *, readback: bool = False) -> Model:
        """Measure the complete boundary of a structural design for one PVT.

        Parameters
        ----------
        context : Context
            Configuration, cell libraries, working directories and job count.
        readback : bool, optional
            Suppress the RC coverage notice for the directly connected test shell.

        Returns
        -------
        Model
            Per-edge timing tables, pin capacitances and optional clock checks.

        Raises
        ------
        ValueError
            If the linked ports or measured paths disagree with the configuration.
        RuntimeError
            If OpenSTA cannot link or analyze the design.
        """
        project, corner = context.project, context.corner
        fabric = project.fabric
        physical = PhysicalInputs.resolve(fabric, corner)
        coverage = physical.coverage()
        if not readback and coverage["coverage"] != "all_supplied":
            print(
                f"{corner.name}  {coverage['coverage']} interconnect coverage. "
                "Missing SPEFs use ideal wires. See manifest.json for each level.",
                flush=True,
            )
        netlist, spef, ideal = physical.prepare(context.work)
        sta = context.sta
        link = sta.link(corner.libraries, netlist, fabric.top, spef)
        link += "set_cmd_units -time ns -capacitance pF\n"
        link += context.child_constraints
        raw = sta.run(link + BoundaryProbe.inventory + audit(corner))
        pins = self._pins(raw, fabric)
        # Validate roles against the linked design before constraining the requested inputs.
        link += sta.cases(fabric.case_analysis.items())
        model = Model(fabric.top, pins, project.grid, fabric.area)
        skipped = unannotated(raw) if spef else set()
        if skipped:
            print(
                f"{corner.name}  {len(skipped)} unannotated drivers. See manifest.json.", flush=True
            )
        model.details.update(
            mode="structural" if spef is None else "physical",
            unannotated_drivers=sorted(skipped),
            intentional_ideal_drivers=sorted(skipped & ideal),
            parasitics=coverage,
            inputs_sha256=physical.hashes(),
            tile_types=len(fabric.tiles),
            case_analysis=fabric.case_analysis,
        )
        if fabric.resets:
            model.details["resets"] = dict(fabric.resets)
        if fabric.mixed_resets:
            model.details["mixed_resets"] = dict(fabric.mixed_resets)
        context.pulses(model, netlist, spef, fabric.top, ideal_drivers=ideal)
        commands = link + f"set period {project.period_ns}\n"
        commands += f"set feedthroughs {int(fabric.feedthroughs)}\n"
        port_sets = {
            "inputs": [
                n
                for n, p in pins.items()
                if p.direction == "input" and p.role in ("data", "reset", "mixed_reset")
            ],
            "resets": [
                f"{pin} {edge}" for pin, edge in (fabric.resets | fabric.mixed_resets).items()
            ],
            "mixed_resets": [f"{pin} 1" for pin in fabric.mixed_resets],
            "outputs": [n for n, p in pins.items() if p.direction == "output" and p.role == "data"],
            "sources": list(fabric.clocks),
            "forwarded": list(fabric.forwarded),
        }
        for var, names in port_sets.items():
            commands += f"set {var} {{{' '.join(names)}}}\n"

        probe = BoundaryProbe(context, commands)
        with ThreadPoolExecutor(max_workers=context.jobs) as pool:
            sweep = Sweep(pool, context.jobs)
            BoundaryTables(model, corner.margin_ns).measure(probe, sweep)
            if fabric.feedthroughs:
                FeedthroughProbe(probe).apply(model, sweep)
        return model

    @staticmethod
    def _pins(raw: str, fabric: Fabric) -> dict[str, Pin]:
        """Match linked pins and measured input loads to configured roles.

        Parameters
        ----------
        raw : str
            Port inventory printed by OpenSTA.
        fabric : Fabric
            Declared clocks, static inputs and forwarded outputs.

        Returns
        -------
        dict
            Pin descriptions keyed by individual port bit.
        """
        roles = {
            **dict.fromkeys(fabric.clocks, "clock"),
            **dict.fromkeys(fabric.static, "static"),
            **dict.fromkeys(fabric.forwarded, "forwarded"),
            **dict.fromkeys(fabric.resets, "reset"),
            **dict.fromkeys(fabric.mixed_resets, "mixed_reset"),
        }
        pins = {}
        for name, direction, cap in re.findall(r"^PORT (\S+) (\S+) (\S+)$", raw, re.MULTILINE):
            identifier(name, bus=True)
            if direction not in ("input", "output"):
                raise ValueError(f"Pin {name} has unsupported direction {direction}")
            capacitance = float(cap) if direction == "input" else None
            pins[name] = Pin(direction, roles.get(name, "data"), capacitance)
        if not pins or set(roles) - set(pins):
            raise ValueError(f"Missing declared pins: {set(roles) - set(pins)}")
        if any(pins[k].direction != "input" for k in (*fabric.case_analysis, *fabric.clocks)):
            raise ValueError("Clock and case analysis require input pins")
        if any(pins[k].direction != "input" for k in (*fabric.resets, *fabric.mixed_resets)):
            raise ValueError("Asynchronous reset checks require input pins")
        if any(pins[k].direction != "output" for k in fabric.forwarded):
            raise ValueError("Clock forwarding requires an output pin")
        return pins
