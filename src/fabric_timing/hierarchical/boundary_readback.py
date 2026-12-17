"""Reopen a generated parent as a hard macro before publishing the release.

This check measures the collapsed interface on the same grid as the expanded
parent. External wire delays, derates and a second margin would invalidate
the comparison. Each output's SDC is checked against its scalar early bound.
"""

import json
import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from fabric_timing.configuration.macro_view import Macro
from fabric_timing.configuration.settings import Corner, Fabric, Project
from fabric_timing.domain.interface import Model, Pin
from fabric_timing.export.liberty import _group
from fabric_timing.measurement.context import Context
from fabric_timing.measurement.structural import Structural


def _shell(model: Model, path: Path) -> str:
    """Connect all scalar and vector ports directly to a single parent cell.

    Parameters
    ----------
    model : Model
        Pin names and bus order used in the exported library.
    path : Path
        Destination for the scratch Verilog.

    Returns
    -------
    str
        Top module of the readback fixture.
    """
    top = f"{model.name}_readback"
    buses = _group(model.pins)
    declarations = []
    ports = []
    for pin, spec in model.pins.items():
        name = pin.partition("[")[0]
        if name in buses:
            indices = buses[name]
            if pin != f"{name}[{indices[0]}]":
                continue
            declarations.append(f"{spec.direction} [{indices[0]}:{indices[-1]}] {name}")
        else:
            declarations.append(f"{spec.direction} {name}")
        ports.append(f".{name}({name})")
    path.write_text(
        f"module {top} (\n  " + ",\n  ".join(declarations) + "\n);\n"
        f"{model.name} dut (\n  " + ",\n  ".join(ports) + "\n);\nendmodule\n"
    )
    return top


def _rows(pin: Pin) -> Iterator[tuple[str, Sequence[float]]]:
    """Index existing table rows without copying or naming each sample.

    Parameters
    ----------
    pin : Pin
        Expanded reference or remeasured macro pin.

    Yields
    ------
    tuple
        Unique label within this pin and a row of times in ns.
    """
    if pin.pulse is not None:
        for edge, row in zip(("high", "low"), pin.pulse, strict=True):
            yield f"pulse/{edge}", row
    for mode, edges in (pin.tree or {}).items():
        for edge, row in edges.items():
            yield f"tree/{mode}/{edge}", row
    for source, arc in pin.arcs.items():
        for edge, tables in arc.tables.items():
            for metric, rows in tables.items():
                for i, row in enumerate(rows):
                    yield f"{metric}/{source}/{edge}/{i}", row
        for edge, delay in arc.minimum.items():
            yield f"minimum/{source}/{edge}", (delay,)


@dataclass
class _Comparison:
    """Collect count and worst absolute timing difference for one metric."""

    count: int = 0
    maximum_ns: float = 0.0

    def check(self, name: str, expected: Sequence[float], actual: Sequence[float]) -> None:
        """Check each column and identify the first mismatch by its index.

        Parameters
        ----------
        name : str
            Pin, arc, edge and row.
        expected, actual : sequence of float
            Expanded and reloaded rows in ns.
        """
        if len(expected) != len(actual):
            raise ValueError(f"Parent readback changed timing coverage at {name}")
        for column, (before, after) in enumerate(zip(expected, actual, strict=True)):
            delta = abs(before - after)
            if not math.isfinite(delta) or delta > 1e-5:
                raise ValueError(
                    f"Parent readback mismatch at {name}/{column}: {before} vs {after} ns"
                )
            if delta > self.maximum_ns:
                self.maximum_ns = delta
        self.count += len(expected)


def compare(expected: Model, actual: Model, report: Path) -> None:
    """Check all measured tables, including both clock edges and reset checks.

    Parameters
    ----------
    expected, actual : Model
        Expanded parent and collapsed parent measured in a fresh wrapper.
    report : Path
        JSON summary by measurement type.
    """
    if expected.pins.keys() != actual.pins.keys():
        raise ValueError("Parent readback changed pin inventory")
    metrics: dict[str, _Comparison] = {}
    load_count = 0
    maximum_load_delta = 0.0
    for name, pin in expected.pins.items():
        observed = actual.pins[name]
        if (pin.direction, pin.role) != (observed.direction, observed.role):
            raise ValueError(f"Parent readback changed pin role at {name}")
        if pin.direction == "input":
            before, after = pin.capacitance, observed.capacitance
            if (
                before is None
                or after is None
                or not math.isclose(before, after, rel_tol=1e-6, abs_tol=1e-7)
            ):
                raise ValueError(f"Parent input load mismatch at {name}: {before} vs {after} pF")
            load_count += 1
            maximum_load_delta = max(maximum_load_delta, abs(before - after))
        if {src: arc.sense for src, arc in pin.arcs.items()} != {
            src: arc.sense for src, arc in observed.arcs.items()
        }:
            raise ValueError(f"Parent readback changed arc sources or sense at {name}")
        reference = dict(_rows(pin))
        values = dict(_rows(observed))
        if reference.keys() != values.keys():
            raise ValueError(f"Parent readback changed timing coverage at {name}")
        for key, value in reference.items():
            metric = key.partition("/")[0]
            if metric not in metrics:
                metrics[metric] = _Comparison()
            metrics[metric].check(f"{name}/{key}", value, values[key])
    summary = {key: vars(result) for key, result in sorted(metrics.items())}
    summary["capacitance"] = {"count": load_count, "maximum_pf": maximum_load_delta}
    report.write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")


def verify_parent(
    project: Project, corner: Corner, model: Model, release: Path, work: Path, jobs: int
) -> None:
    """Measure the exported pair in isolation, without recursive publication.

    Parameters
    ----------
    project : Project
        Source pin declarations, sweep and analysis settings.
    corner : Corner
        Active parent view.
    model : Model
        Expanded timing after applying the requested guard band.
    release : Path
        Staging root with the new Liberty and companion SDC.
    work : Path
        Dedicated scratch directory for the linked shell.
    jobs : int
        Maximum concurrent OpenSTA workers.
    """
    work.mkdir(parents=True)
    source = project.fabric
    netlist = work / "shell.v"
    shell = Fabric(
        _shell(model, netlist),
        source.clocks,
        netlist=netlist,
        static=source.static,
        forwarded=source.forwarded,
        resets=source.resets,
        mixed_resets=source.mixed_resets,
        feedthroughs=source.feedthroughs,
    )
    prefix = release / corner.name / f"{model.name}_interface"
    child = Macro(prefix.with_suffix(".lib"), prefix.with_suffix(".sdc"))
    view = Corner(corner.name, (child.liberty,), macros={"dut": child})
    probe = replace(project, fabric=shell, corners=(view,), mode=None)
    context = Context(probe, view, work, work / "reports", jobs)
    observed = Structural().measure(context, readback=True)
    compare(model, observed, release / "reports" / corner.name / "hierarchy.json")
