"""Combine parent clock paths with the insertion tables of nested hard macros.

OpenSTA's register list omits clocks with capture arcs only. Reading each
declared child table also keeps the boundary and internal contributions
separate in the audit, including when both extrema land on different pins.
"""

import math
import re
from bisect import bisect_right
from dataclasses import dataclass, replace
from typing import TypeAlias

from fabric_timing.configuration.macro_view import Macro
from fabric_timing.measurement.clock_tree import _Edge, _Sinks
from fabric_timing.programmable.liberty_tables import Axis, attribute, cells, groups, numbers


@dataclass(frozen=True)
class _Latency:
    """Hold a scalar or a one-dimensional child insertion delay in ns.

    Attributes
    ----------
    axis, values : tuple of float
        Input transition and delay knots. Scalar tables use an empty axis.
    """

    axis: Axis
    values: Axis

    @classmethod
    def read(cls, arc: str, table: str, templates: dict[str, str]) -> "_Latency":
        """Read a scalar or input-transition table with optional local indices.

        Parameters
        ----------
        arc, table : str
            Liberty timing group body and requested cell_rise or cell_fall.
        templates : dict of str to str
            Lookup templates from the containing library only.

        Returns
        -------
        _Latency
            Checked delay samples in template order.
        """
        matches = list(groups(arc, table))
        if len(matches) != 1:
            raise ValueError(f"Expected one {table} per clock-tree bound")
        name, body = matches[0]
        values = numbers(body, "values")
        if name == "scalar" and len(values) == 1:
            return cls((), values)
        template = templates.get(name, "")
        if attribute(template, "variable_1", "") != "input_net_transition" or attribute(
            template, "variable_2", ""
        ):
            raise ValueError(f"Expected a scalar or input transition clock table, found {name}")
        axis = numbers(body + template, "index_1")
        if len(values) != len(axis) or axis[0] < 0 or sorted(set(axis)) != list(axis):
            raise ValueError(f"Invalid child clock indices in {table} ({name})")
        return cls(axis, values)

    def evaluate(self, slew: float) -> tuple[float, bool]:
        """Match OpenSTA's linear lookup at the local pin transition.

        Parameters
        ----------
        slew : float
            Pin transition in ns for the specific polarity and timing mode.

        Returns
        -------
        tuple
            Internal latency in ns and whether linear extrapolation was needed.
        """
        if len(self.values) == 1:
            return self.values[0], False
        axis = self.axis
        i = max(0, min(len(axis) - 2, bisect_right(axis, slew) - 1))
        fraction = (slew - axis[i]) / (axis[i + 1] - axis[i])
        value = self.values[i] + fraction * (self.values[i + 1] - self.values[i])
        # Liberty values reach us as doubles, while OpenSTA uses float slews.
        outside = slew < axis[0] - 1e-7 or slew > axis[-1] + 1e-7
        return value, outside


_Tables: TypeAlias = dict[tuple[str, str], _Latency]
ClockRow: TypeAlias = dict[str, str | float | int]


def _tables(pin: str, body: str, templates: dict[str, str]) -> _Tables:
    """Require paired, non-inverting bounds when a child declares insertion.

    Parameters
    ----------
    pin, body : str
        Liberty pin name and group body.
    templates : dict of str to str
        Template definitions from the same file.

    Returns
    -------
    dict
        Child tables keyed by mode and edge, empty for an unmodeled pin.
    """
    result: _Tables = {}
    if "clock_tree_path" not in body:
        return result
    for _, arc in groups(body, "timing"):
        kind = attribute(arc, "timing_type", "")
        if kind not in {"min_clock_tree_path", "max_clock_tree_path"}:
            continue
        if attribute(arc, "timing_sense", "") != "positive_unate" or attribute(arc, "when", ""):
            raise ValueError(f"Expected unconditional positive-unate child clock at {pin}")
        mode = kind.split("_", 1)[0]
        for edge in ("rise", "fall"):
            if (mode, edge) in result:
                raise ValueError(f"Ambiguous {mode} child clock latency at {pin}")
            result[mode, edge] = _Latency.read(arc, "cell_" + edge, templates)
    if result and len(result) != 4:
        raise ValueError(f"Incomplete child clock latency at {pin}")
    return result


@dataclass(frozen=True)
class ChildClocks:
    """Share one parsed view per child cell across all parent clock sweeps.

    Attributes
    ----------
    instances : tuple of str
        Child paths to inspect in the linked netlist.
    tables : dict
        Full child clock pin names mapped to their internal latency tables.
    """

    instances: tuple[str, ...]
    tables: dict[str, _Tables]

    @classmethod
    def read(cls, macros: dict[str, Macro]) -> "ChildClocks":
        """Index insertion tables by exact child instance and clock pin.

        Parameters
        ----------
        macros : dict of str to Macro
            Checked macros for the current process corner.

        Returns
        -------
        ChildClocks
            Read-only view shared by all requests in the corner.
        """
        files = tuple(dict.fromkeys(m.liberty for m in macros.values()))
        names = {m.cell for m in macros.values() if m.cell is not None}
        library = {}
        for cell in cells(files, names):
            for port, body in cell.pins.items():
                tables = _tables(port, body, cell.templates)
                if tables:
                    library[cell.name, port] = tables
        paths = {
            f"{path}/{port}": tables
            for path, macro in macros.items()
            for (name, port), tables in library.items()
            if macro.cell == name
        }
        return cls(tuple(macros), paths)

    def combine(
        self, report: str, sinks: _Sinks, input_slew: float, rows: list[ClockRow]
    ) -> _Sinks:
        """Add internal latency only at the child sink, preserving raw pulse paths.

        Parameters
        ----------
        report : str
            OpenSTA output including local early clock slews.
        sinks : dict
            Physical arrivals at child inputs and ordinary register pins.
        input_slew : float
            Swept source transition in ns.
        rows : list
            Destination for per-pin contributions and coverage diagnostics.

        Returns
        -------
        dict
            Independent sink arrivals for selecting the parent's tree extrema.
        """
        combined = sinks.copy()
        owners = set(self.instances)
        expected = {pin for pin in sinks if pin.rpartition("/")[0] in owners}
        for pin, rise, fall in re.findall(r"^CHILD (\S+) (\S+) (\S+)$", report, re.MULTILINE):
            if pin not in expected:
                raise ValueError(f"Unexpected or duplicate child clock at {pin}")
            expected.remove(pin)
            raw = sinks[pin]
            combined[pin] = (
                self._sum(pin, "rise", raw[0], float(rise), input_slew, rows),
                self._sum(pin, "fall", raw[1], float(fall), input_slew, rows),
            )
        if expected:
            raise ValueError(f"Missing child clock measurements at {sorted(expected)}")
        return combined

    def _sum(
        self,
        pin: str,
        edge: str,
        path: _Edge,
        early_slew: float,
        input_slew: float,
        rows: list[ClockRow],
    ) -> _Edge:
        """Compose one polarity at its separate early and late pin slews.

        Parameters
        ----------
        pin, edge : str
            Qualified child clock pin name and transition.
        path : _Edge
            Physical arrival and late slew measured at the child boundary.
        early_slew, input_slew : float
            Early pin and swept parent transitions in ns.
        rows : list
            Per-point evidence for the nested-clock report.

        Returns
        -------
        _Edge
            Sink with total early and late latency for this polarity.
        """
        tables = self.tables.get(pin)
        totals = []
        for mode, slew, arrival in (
            ("min", early_slew, path.early),
            ("max", path.slew, path.late),
        ):
            if not math.isfinite(slew) or slew < 0:
                raise ValueError(f"Invalid {mode} {edge} child slew at {pin}")
            internal, outside = tables[mode, edge].evaluate(slew) if tables else (0.0, False)
            total = arrival + internal
            rows.append(
                dict(
                    input_slew_ns=input_slew,
                    pin=pin,
                    mode=mode,
                    edge=edge,
                    model="clock_tree_path" if tables else "boundary_only",
                    slew_ns=slew,
                    extrapolated=int(outside),
                    network_ns=arrival,
                    internal_ns=internal,
                    delay_ns=total,
                )
            )
            totals.append(total)
        if totals[0] > totals[1] + 1e-6:
            raise ValueError(f"Reversed {edge} child latency bounds at {pin}")
        return replace(path, early=totals[0], late=totals[1])
