"""Characterize the b907341 eFPGA through the external provider interface.

Measure the extracted fixed boundary first. Use its register-specific clocks
to time sampled programmable routes and to search the full mux graph for
restrictive hold requirements and early output arrivals.
"""

from __future__ import annotations

import csv
import gzip
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from examples.owas.b907341 import B907341
from examples.owas.measurement.fixed_boundary import Boundary, RegisterClocks
from examples.owas.measurement.isolated_routes import RouteSweep
from examples.owas.measurement.minimum_search import Bounds, MinimumSearch
from examples.owas.measurement.table_reduction import TableReduction
from examples.owas.source import OwasBuild, OwasSource
from fabric_timing.domain.interface import Model, Pin
from fabric_timing.export.artifacts import digest
from fabric_timing.measurement.context import Context


class Provider:
    """Adapt the fixed OWAS topology to the generic timing model.

    Notes
    -----
    Input slew and output load share a sweep index because they exercise
    distinct paths. Register clocks must be independent of that index.
    Each isolated route then reuses the measured clock at its own register.
    """

    def measure(self, context: Context) -> Model:
        """Generate the model and evidence for a single cell corner.

        Parameters
        ----------
        context : Context
            Runner, input configuration, sweep grid and per-corner directories.

        Returns
        -------
        Model
            Interface pins, edge tables, timing limits and input provenance.

        Raises
        ------
        ValueError
            For inconsistent topology, unsupported overrides or incomplete
            physical timing observations.
        """
        project = context.project
        corner = context.corner
        grid = project.grid
        source = OwasSource.from_dict(project.fabric.source, Path.cwd())
        if project.fabric.top != B907341.top or tuple(project.fabric.clocks) != (B907341.clock,):
            raise ValueError("This example uses the single-UserCLK eFPGA at b907341")
        if corner.spef:
            source = replace(source, top_spef=corner.spef)
        if project.fabric.static or project.fabric.forwarded or project.fabric.area is not None:
            raise ValueError("The recovered layout determines area, clock and configuration pins")
        print(f"{corner.name}  assembling tile SPEFs", flush=True)
        design = source.build(corner.libraries, context.work)
        roles = {
            **dict.fromkeys(design.inactive, "static"),
            **dict.fromkeys(design.clocks, "forwarded"),
            B907341.clock: "clock",
        }
        pins = {
            p: Pin(d, roles.get(p, "data"), design.input_caps[p] if d == "input" else None)
            for p, d in design.pins.items()
        }
        model = Model(project.fabric.top, pins, grid, design.area)
        context.pulses(
            model, context.work / "boundary.v", context.work / "boundary.spef", "boundary"
        )
        boundary = Boundary(design, context.sta, corner, project.period_ns)
        routes = RouteSweep(design, context.sta, corner, project.period_ns)
        points = list(grid.points())
        print(f"{corner.name}  sampling {len(points)} fixed and clock points", flush=True)
        with ThreadPoolExecutor(context.jobs) as pool:
            jobs = {
                (i, j): pool.submit(boundary.measure, clk, data, load)
                for i, j, clk, data, load in points
            }
            samples = {k: f.result() for k, f in jobs.items()}
            registers = [samples[i, 0].registers for i in range(len(grid.clock))]
            if any(pt.registers != registers[i] for (i, _), pt in samples.items()):
                raise ValueError("Unexpected dependence of register clocks on external load")
            print(
                f"{corner.name}  sweeping {len(design.routes)} selected routes and bounding minima",
                flush=True,
            )
            tasks = {
                (i, j, mm): pool.submit(routes.measure, registers[i], mm, slew, load)
                for i, j, clk, slew, load in points
                for mm in ("min", "max")
            }
            # While OpenSTA times the samples, bound early behavior across
            # all mux inputs, including choices absent from those samples.
            search = MinimumSearch(design, corner.libraries[0])
            bounds = [search.evaluate(r) for r in registers]
            arcs = search.arc_count
            del search
            paths = {k: f.result() for k, f in tasks.items()}
        self._reports(context, registers, bounds, design)
        TableReduction(design, samples, paths, bounds, corner.margin_ns).populate(model)
        inputs = [
            source.top_netlist,
            source.top_lef,
            source.top_spef,
            source.selection,
            source.routes,
        ]
        for tile in sorted(design.tiles):
            inputs.extend([source.tiles / f"{tile}.json", source.tile_spefs / f"{tile}.nom.spef"])
        model.details["inputs_sha256"] = {path.name: digest(path) for path in inputs}
        model.details.update(
            registers=len(registers[0]),
            boundary_pins=len(design.direct),
            programmable_pins=len(design.programmable),
            sampled_paths=len(design.routes),
            sampled_grid_points=len(points),
            minimum_search_arcs=arcs,
            mode="registered plus isolated selected routes",
            tiles=len(design.top),
            tile_types=len(design.tiles),
        )
        return model

    @staticmethod
    def _reports(
        context: Context, registers: list[RegisterClocks], bounds: list[Bounds], design: OwasBuild
    ) -> None:
        """Write register timing and limiting paths in deterministic order.

        Parameters
        ----------
        context : Context
            Destination and clock slew grid.
        registers : list[RegisterClocks]
            Register arrival and slew records per clock transition.
        bounds : list[Bounds]
            Full-graph minimum search results in the same order.
        design : OwasBuild
            Source of programmable pin directions.
        """
        grid = context.project.grid
        with gzip.open(context.reports / "register_latencies.csv.gz", "wt", newline="") as fp:
            w = csv.writer(fp)
            w.writerow(
                [
                    "UserCLK_slew_ns",
                    "register",
                    "early_ns",
                    "late_ns",
                    "early_slew_ns",
                    "late_slew_ns",
                ]
            )
            for clk, records in zip(grid.clock, registers):
                for name, row in sorted(records.items()):
                    w.writerow([clk, name, *row])
        with gzip.open(context.reports / "minimum_paths.csv.gz", "wt", newline="") as fp:
            w = csv.writer(fp)
            w.writerow(["UserCLK_slew_ns", "pin", "edge", "direction", "bound_ns", "register"])
            for clk, rows in zip(grid.clock, bounds):
                for (p, e), (value, ff) in sorted(rows.items()):
                    w.writerow([clk, p, e, design.programmable[p], value, ff])
