"""Render a measured timing view as Liberty and its matching minimum-delay SDC.

The Liberty tables share the input library's units and thresholds. Templates
reflect the model grid so rows can be emitted in their measured order.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path

from fabric_timing.configuration.settings import Corner, Project
from fabric_timing.domain.interface import Matrix, Model, Pin, Polarity
from fabric_timing.export.artifacts import digest
from fabric_timing.export.clock_report import ClockReport
from fabric_timing.export.library_units import library_metadata
from fabric_timing.export.sdc import minima
from fabric_timing.measurement.clock_tree import tree_groups


def _csv(row: Iterable[float]) -> str:
    """Format one quoted Liberty row at release precision.

    Parameters
    ----------
    row : iterable of float
        Axis coordinates or measured values.

    Returns
    -------
    str
        Comma-separated numbers with nine decimal places.
    """
    return '"' + ", ".join(f"{v:.9f}" for v in row) + '"'


def _table(name: str, template: str, rows: Matrix) -> str:
    """Render a lookup table using an existing template.

    Parameters
    ----------
    name, template : str
        Liberty timing group and referenced template.
    rows : list of list of float
        Samples in template axis order.

    Returns
    -------
    str
        Indented Liberty group including all rows.
    """
    values = ", \\\n                    ".join(_csv(r) for r in rows)
    return f"                {name} ({template}) {{\n                    values ({values});\n                }}"


def _group(pins: dict[str, Pin]) -> dict[str, list[int]]:
    """Collect bus bits and preserve each bus's declared direction.

    Parameters
    ----------
    pins : dict of str to Pin
        Interface pins in declaration order.

    Returns
    -------
    dict of str to list of int
        Contiguous indices for each bus, excluding scalar pins.

    Raises
    ------
    ValueError
        If a bus conflicts with a scalar, skips bits or mixes directions.
    """
    buses: dict[str, list[int]] = defaultdict(list)
    for pin in pins:
        match = re.fullmatch(r"(\w+)\[(\d+)\]", pin)
        if match:
            buses[match[1]].append(int(match[2]))
    for key, indices in buses.items():
        if key in pins or sorted(indices) != list(range(min(indices), max(indices) + 1)):
            raise ValueError(f"Bus {key} has gaps or conflicts")
        if len({pins[f"{key}[{i}]"].direction for i in indices}) != 1:
            raise ValueError(f"Mixed directions in {key}")
        indices.sort(reverse=indices[0] >= indices[-1])
    return buses


class Writer:
    """Serialize a validated model for a single corner.

    Parameters
    ----------
    project : Project
        Shared macro attributes and SDC settings.
    corner : Corner
        Technology libraries and name of the output view.
    model : Model
        Validated measurements including per-pin load limits.
    """

    def __init__(self, project: Project, corner: Corner, model: Model) -> None:
        """Read reference metadata once for the view and its manifest.

        Parameters
        ----------
        project : Project
            Shared release settings.
        corner : Corner
            View containing the reference library.
        model : Model
            Interface data to serialize.
        """
        self.project, self.corner, self.model = project, corner, model
        self.meta = library_metadata(corner.libraries[0])

    def _templates(self) -> Iterator[str]:
        """Build lookup templates required by the measured pins.

        Yields
        ------
        str
            One Liberty template with explicit grid coordinates.
        """
        grid = self.model.grid
        axes = [
            (
                "interface_check",
                "constrained_pin_transition",
                grid.data,
                "related_pin_transition",
                grid.clock,
            ),
            (
                "interface_delay",
                "input_net_transition",
                grid.clock,
                "total_output_net_capacitance",
                grid.loads,
            ),
        ]
        if any(arc.sense for pin in self.model.pins.values() for arc in pin.arcs.values()):
            axes.append(
                (
                    "interface_feedthrough",
                    "input_net_transition",
                    grid.data,
                    "total_output_net_capacitance",
                    grid.loads,
                )
            )
        for name, x, xs, y, ys in axes:
            yield f"""    lu_table_template ({name}) {{
        variable_1 : {x};
        variable_2 : {y};
        index_1 ({_csv(xs)});
        index_2 ({_csv(ys)});
    }}"""
        if any(p.tree for p in self.model.pins.values()):
            yield f"""    lu_table_template (clock_tree_delay) {{
        variable_1 : input_net_transition;
        index_1 ({_csv(grid.clock)});
    }}"""
        if any(p.pulse for p in self.model.pins.values()):
            yield f"""    lu_table_template (pulse_check) {{
        variable_1 : constrained_pin_transition;
        index_1 ({_csv(grid.clock)});
    }}"""

    def _pin(self, name: str, pin: Pin) -> Iterator[str]:
        """Emit electrical limits, clock properties and timing for one bit.

        Parameters
        ----------
        name : str
            Pin name including any bus index.
        pin : Pin
            Measurements for the selected pin.

        Yields
        ------
        str
            Lines and nested groups of the Liberty pin declaration.
        """
        yield f'        pin ("{name}") {{'
        yield f"            direction : {pin.direction};"
        if self.project.fabric.power:
            vdd, vss = self.project.fabric.power
            yield f"            related_power_pin : {vdd};"
            yield f"            related_ground_pin : {vss};"
        yield f"            max_transition : {self.project.max_transition_ns};"
        if pin.capacitance is not None:
            yield f"            capacitance : {pin.capacitance:.9f};"
        if pin.limit is not None:
            yield f"            max_capacitance : {pin.limit:.9f};"
        if pin.role == "clock":
            yield "            clock : true;"
            if pin.tree:
                yield tree_groups(name, pin.tree, self.model.grid.clock)
            if pin.pulse:
                yield f'            timing () {{\n                related_pin : "{name}";'
                yield "                timing_type : min_pulse_width;"
                for edge, row in zip(Polarity.names, pin.pulse, strict=True):
                    yield _table(edge + "_constraint", "pulse_check", [row])
                yield "            }"
        if pin.role == "forwarded":
            yield f'            function : "{next(iter(pin.arcs))}";'
        yield from self._timing(pin)
        yield "        }"

    @staticmethod
    def _timing(pin: Pin) -> Iterator[str]:
        """Emit input checks or output propagation groups per related input.

        Parameters
        ----------
        pin : Pin
            Pin with validated arc data.

        Yields
        ------
        str
            Timing attributes and tables in deterministic source order.
        """
        for clock, arc in sorted(pin.arcs.items()):
            start = f'            timing () {{\n                related_pin : "{clock}";'
            if pin.direction == "input":
                # The same control can reach a reset check and a synchronous
                # register input. Each check has its own set of active edges.
                for metric in ("setup", "hold", "recovery", "removal"):
                    if not any(metric in tables for tables in arc.tables.values()):
                        continue
                    yield start
                    yield f"                timing_type : {metric}_rising;"
                    for edge in Polarity.names:
                        if metric not in arc.tables.get(edge, {}):
                            continue
                        yield _table(
                            f"{edge}_constraint", "interface_check", arc.tables[edge][metric]
                        )
                    yield "            }"
            else:
                yield start
                kind, sense, template = "rising_edge", "non_unate", "interface_delay"
                if arc.sense is not None:
                    kind, sense, template = "combinational", arc.sense, "interface_feedthrough"
                elif pin.role == "forwarded":
                    kind, sense = "combinational", "positive_unate"
                yield f"                timing_type : {kind};\n                timing_sense : {sense};"
                for edge in Polarity.names:
                    yield _table("cell_" + edge, template, arc.tables[edge]["late"])
                    yield _table(edge + "_transition", template, arc.tables[edge]["slew"])
                yield "            }"

    def _lib(self) -> Iterator[str]:
        """Assemble templates, types and the macro cell in Liberty order.

        Yields
        ------
        str
            Successive lines or groups of the complete library.
        """
        name = self.model.name
        corner = self.corner.name
        yield f"library ({name}_interface_{corner}) {{"
        yield """    delay_model : table_lookup;
    time_unit : "1ns";
    voltage_unit : "1V";
    current_unit : "1uA";
    capacitive_load_unit (1, pF);
    pulling_resistance_unit : "1kohm";"""
        label = "Structural" if self.project.fabric.feedthroughs else "Registered"
        yield f"    /* {label} boundary. Apply the matched minimum-delay SDC after link. */"
        for key, value in self.meta.items():
            yield f"    {key} : {value};"
        yield f"""    operating_conditions ({corner}) {{
        process : {self.meta["nom_process"]};
        voltage : {self.meta["nom_voltage"]};
        temperature : {self.meta["nom_temperature"]};
    }}
    default_operating_conditions : {corner};"""
        yield from self._templates()
        buses = _group(self.model.pins)
        for bus, indices in buses.items():
            reverse = "true" if indices[0] >= indices[-1] else "false"
            yield (
                f"    type ({bus}_type) {{ base_type : array; data_type : bit; "
                f"bit_width : {len(indices)}; bit_from : {indices[0]}; "
                f"bit_to : {indices[-1]}; downto : {reverse}; }}"
            )
        yield f"    cell ({name}) {{"
        if self.model.area is not None:
            yield f"        area : {self.model.area:.6f};"
        yield "        dont_use : true;"
        if self.project.fabric.power:
            for n, role in zip(self.project.fabric.power, ("power", "ground"), strict=True):
                yield f"        pg_pin ({n}) {{ pg_type : primary_{role}; voltage_name : {n}; }}"
        for pin_name, pin_data in self.model.pins.items():
            if "[" not in pin_name:
                yield from self._pin(pin_name, pin_data)
        for bus, indices in buses.items():
            yield f"        bus ({bus}) {{\n            bus_type : {bus}_type;"
            yield f"            direction : {self.model.pins[f'{bus}[{indices[0]}]'].direction};"
            for i in indices:
                pin = f"{bus}[{i}]"
                yield from ("    " + line for line in self._pin(pin, self.model.pins[pin]))
            yield "        }"
        yield "    }\n}"

    def write(self, root: Path) -> dict[str, object]:
        """Write one Liberty file and its companion SDC.

        Parameters
        ----------
        root : Path
            Staging directory shared across corners.

        Returns
        -------
        dict
            Manifest metadata including pin counts and source library hashes.
        """
        folder = root / self.corner.name
        folder.mkdir(exist_ok=True, parents=True)
        prefix = folder / f"{self.model.name}_interface"
        header = ""
        sdc = minima(self.project, self.model, self.corner)
        scope = self.model.details.get("endpoint_coverage")
        if self.project.sampling is not None or isinstance(scope, dict):
            # Keep the scope visible even if the two timing files travel alone.
            note = "Sampled registered paths only. Combinational bypasses are excluded."
            if isinstance(scope, dict) and scope.get("mode") == "local":
                note += " Local placement required. See the coverage.json.gz report."
            header = f"/* {note} */\n"
            sdc = f"# {note}\n{sdc}"
        with prefix.with_suffix(".lib").open("w") as stream:
            stream.write(header)
            for group in self._lib():
                stream.write(group)
                stream.write("\n")
        prefix.with_suffix(".sdc").write_text(sdc)
        if self.project.clock_tree and all(
            self.model.pins[name].tree for name in self.project.fabric.clocks
        ):
            (folder / "report_clock_arrivals.tcl").write_text(
                ClockReport.render(self.project, self.model, self.corner)
            )
        return dict(
            pins=len(self.model.pins),
            arcs=sum(len(p.arcs) for p in self.model.pins.values()),
            pvt=self.meta,
            margin_ns=self.corner.margin_ns,
            details=self.model.details,
            libraries={p.name: digest(p) for p in self.corner.libraries},
        )
