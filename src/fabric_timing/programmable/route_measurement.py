"""Measure isolated data chains with clocks propagated through the actual network."""

import csv
from concurrent.futures import ThreadPoolExecutor

from fabric_timing.domain.interface import Model, Pin
from fabric_timing.export.artifacts import compressed_report
from fabric_timing.measurement.context import Context
from fabric_timing.programmable.fixed_boundary import Boundary
from fabric_timing.programmable.isolated_routes import RouteSweep
from fabric_timing.programmable.minimum_search import Bounds, MinimumSearch, RegisterClocks
from fabric_timing.programmable.route_circuit import RouteCircuit
from fabric_timing.programmable.table_reduction import TableReduction


class RouteMeasurement:
    """Characterize prepared fixtures without relying on a particular architecture.

    Parameters
    ----------
    circuit : RouteCircuit
        Physical pin map, sampled register paths and measured clock roots.
    """

    def __init__(self, circuit: RouteCircuit) -> None:
        """Bind one physical model to the two measurement fixtures.

        Parameters
        ----------
        circuit : RouteCircuit
            Graph used to emit the boundary and route fixtures.
        """
        self.design = circuit

    def _groups(self, root: str) -> dict[tuple[str, ...], list[str]]:
        """Group pins that may share a minimum search for one clock.

        Parameters
        ----------
        root : str
            Physical clock input driving the candidate registers.

        Returns
        -------
        dict
            Register seeds mapped to the pins that use exactly that set.
        """
        design = self.design
        targets = [pin for pin in design.programmable if root in design.domains[pin]]
        if not targets:
            return {}
        clocks = design.register_clocks
        if not design.local:
            # With unrestricted placement the graph itself resolves reachability.
            return {tuple(ff for ff, clock in clocks.items() if clock == root): targets}

        groups: dict[tuple[str, ...], list[str]] = {}
        for pin in targets:
            # Combining different sets could let a remote register on the same
            # clock determine this pin's hold requirement or early arrival.
            allowed = tuple(sorted(ff for ff in design.candidates[pin] if clocks[ff] == root))
            if not allowed:
                raise ValueError(f"No local register for {pin} on {root}")
            groups.setdefault(allowed, []).append(pin)
        return groups

    def _bounds(
        self, context: Context, registers: list[RegisterClocks]
    ) -> tuple[dict[str, list[Bounds]], int]:
        """Trace minimum paths for each reachable root and placement scope.

        Parameters
        ----------
        context : Context
            Cell libraries and clock list for this corner.
        registers : list
            Measured arrival and slew pairs by clock transition.

        Returns
        -------
        tuple
            Per-source bounds and number of edges in the shared graph.
        """
        design = self.design
        search = MinimumSearch(design, context.corner.libraries, design.register)
        results = {}
        for root in context.project.fabric.clocks:
            groups = self._groups(root)
            if not groups:
                continue
            # Restrict only the seeds. All physical receiver loads and all
            # data arcs, including shortcuts omitted from samples, still apply.
            rows: list[Bounds] = [{} for _ in registers]
            for group, targets in groups.items():
                for row, sample in zip(rows, registers, strict=True):
                    row.update(search.evaluate({ff: sample[ff] for ff in group}, pins=targets))
            results[root] = rows
        return results, search.arc_count

    def measure(self, context: Context) -> Model:
        """Measure clock insertion and direct and programmable data paths.

        Parameters
        ----------
        context : Context
            Project, corner and the directory containing the prepared fixtures.

        Returns
        -------
        Model
            Registered timing interface on the project's grid.
        """
        design = self.design
        project, corner = context.project, context.corner
        grid = project.grid
        sources = set(design.register_clocks.values()) | set(design.forwarded.values())
        if set(project.fabric.clocks) != sources:
            raise ValueError("Measured clock roots differ from the project")
        roles = {
            **dict.fromkeys(design.data, "data"),
            **dict.fromkeys(design.forwarded, "forwarded"),
            **dict.fromkeys(sources, "clock"),
        }
        pins = {
            p: Pin(d, roles.get(p, "static"), design.input_caps[p] if d == "input" else None)
            for p, d in design.pins.items()
        }
        model = Model(project.fabric.top, pins, grid, design.area)
        context.pulses(
            model, context.work / "boundary.v", context.work / "boundary.spef", "boundary"
        )
        boundary = Boundary(design, context.sta, corner, project.period_ns)
        points = list(grid.points())
        print(f"{corner.name}  sampling {len(points)} fixed and clock points", flush=True)
        with ThreadPoolExecutor(context.jobs) as pool:
            jobs = {
                (i, j): pool.submit(boundary.measure, clk, data, load, check_clocks=i == j == 0)
                for i, j, clk, data, load in points
            }
            samples = {k: f.result() for k, f in jobs.items()}
            registers = [samples[i, 0].registers for i in range(len(grid.clock))]
            if any(pt.registers != registers[i] for (i, _), pt in samples.items()):
                raise ValueError("Unexpected dependence of register clocks on external load")
            paths = {}
            bounds: dict[str, list[Bounds]] = {}
            arcs = 0
            if design.routes:
                routes = RouteSweep(design, context.sta, corner, project.period_ns)
                print(
                    f"{corner.name}  sweeping {len(design.routes)} routes and bounding minima",
                    flush=True,
                )
                tasks = {
                    (i, j): pool.submit(routes.measure, registers[i], slew, load)
                    for i, j, _, slew, load in points
                }
                # The search uses the complete graph, including unsampled mux inputs.
                bounds, arcs = self._bounds(context, registers)
                for (i, j), task in tasks.items():
                    for mode, measurements in task.result().items():
                        paths[i, j, mode] = measurements
        self._reports(context, registers, bounds)
        TableReduction(design, samples, paths, bounds, corner.margin_ns).populate(model)
        model.details.update(
            registers=len(design.ffs),
            boundary_pins=len(design.direct),
            programmable_pins=len(design.programmable),
            sampled_paths=len(design.routes),
            sampled_grid_points=len(points),
            minimum_search_arcs=arcs,
            mode="registered plus isolated selected routes",
        )
        return model

    def _reports(
        self, context: Context, registers: list[RegisterClocks], bounds: dict[str, list[Bounds]]
    ) -> None:
        """Report limiting witnesses by clock without combining distinct domains.

        Parameters
        ----------
        context : Context
            Destination and clock slew grid.
        registers : list
            Arrival and slew data for each sweep point.
        bounds : dict
            Hold and minimum launch witnesses for every source clock.
        """
        grid = context.project.grid
        roots = context.project.fabric.clocks
        multiple = len(roots) > 1
        # The single-clock format retains its source name in the first header.
        header = ["clock", "slew_ns"] if multiple else [f"{roots[0]}_slew_ns"]
        with compressed_report(context.reports / "register_latencies.csv.gz") as fp:
            w = csv.writer(fp)
            w.writerow(
                [*header, "register", "early_ns", "late_ns", "early_slew_ns", "late_slew_ns"]
            )
            for clk, records in zip(grid.clock, registers, strict=True):
                for name, row in sorted(records.items()):
                    prefix = [self.design.register_clocks[name]] if multiple else []
                    w.writerow([*prefix, clk, name, *row])
        with compressed_report(context.reports / "minimum_paths.csv.gz") as fp:
            w = csv.writer(fp)
            w.writerow([*header, "pin", "edge", "direction", "bound_ns", "register"])
            for root, table in bounds.items():
                prefix = [root] if multiple else []
                for clk, rows in zip(grid.clock, table, strict=True):
                    for (p, e), (value, ff) in sorted(rows.items()):
                        w.writerow([*prefix, clk, p, e, self.design.programmable[p], value, ff])
