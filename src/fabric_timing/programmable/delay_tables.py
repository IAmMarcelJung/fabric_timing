"""Read NLDM delays and hold constraints for one process corner.

The graph includes every possible mux input, without assuming that choices at
different muxes are jointly configurable. Only the configured rising-edge register
is a sequential endpoint. Each net has separate rising and falling
vertices. No combinational loop cuts or bitstream-specific pruning are used.

These are bounds in a lumped-receiver NLDM model. Each load is at least the
sum of the connected standard-cell receivers' minimum corner pin capacitances.
Wire capacitance, wire delay and external output load receive no credit. This
assumption is conditional on the delay model (e.g. no RC shielding that reduces
effective load below the receiver floor). Slew is free to vary independently
on each arc from zero to the last table index, except for measured clock slews.
The model does not bound out-of-domain slew, variation or other PVT corners.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TypeAlias

from fabric_timing.configuration.register_cell import RegisterCell
from fabric_timing.domain.interface import Polarity
from fabric_timing.programmable.liberty_tables import (
    Axis,
    LibraryCell,
    attribute,
    capacitances,
    cells,
    groups,
    numbers,
)

PinLoads: TypeAlias = dict[str, dict[str, tuple[float, float]]]
ArcKey: TypeAlias = tuple[str, int, str, int]


def _points(axis: Axis, floor: float, fixed: float | None) -> Axis:
    """Select the coordinates that can determine a table extremum.

    Parameters
    ----------
    axis : Axis
        Strictly increasing characterized coordinates.
    floor : float
        Lowest admissible slew or load.
    fixed : float or None
        Measured clock slew when this axis is fixed.

    Returns
    -------
    Axis
        A single measured coordinate or the lower boundary and all higher knots.
    """
    if fixed is not None:
        if not 0 <= fixed <= axis[-1]:
            raise ValueError(f"Clock slew {fixed} outside [0, {axis[-1]}] ns")
        return (fixed,)
    return (floor, *(value for value in axis if value > floor))


def _span(axis: Axis, point: float) -> tuple[int, float]:
    """Find interpolation coordinates on a table axis.

    Parameters
    ----------
    axis : Axis
        Characterized grid.
    point : float
        Requested slew or capacitance.

    Returns
    -------
    tuple[int, float]
        Lower index and fractional position between adjacent knots.
    """
    # Linear extrapolation down to zero uses the first two characterized points.
    i = max(0, min(len(axis) - 2, bisect_right(axis, point) - 1))
    return i, (point - axis[i]) / (axis[i + 1] - axis[i])


@dataclass(frozen=True, eq=False)
class _Table:
    """Immutable delay or hold constraint table in Liberty axis order.

    Attributes
    ----------
    x, y : Axis
        Data slew and load for a combinational arc, data and clock slew
        for hold, or clock slew and load for a launch.
    rows : tuple[Axis, ...]
        Values in ns indexed first by x, then by y.
    """

    x: Axis
    y: Axis
    rows: tuple[Axis, ...]

    @classmethod
    def read(cls, text: str, name: str, templates: dict[str, str]) -> _Table:
        """Check the template and rebuild a rectangular numerical table.

        Parameters
        ----------
        text, name : str
            Timing group and the required table name.
        templates : dict of str to str
            Lookup templates in this cell's library.

        Returns
        -------
        _Table
            Table with strictly increasing axes and complete rows.
        """
        tables = list(groups(text, name))
        if len(tables) != 1 or tables[0][0] not in templates:
            raise ValueError(f"Expected one {name} with a known lookup template")
        template, body = tables[0]
        definition = templates[template]
        expected = (
            ("constrained_pin_transition", "related_pin_transition")
            if name.endswith("_constraint")
            else ("input_net_transition", "total_output_net_capacitance")
        )
        axes = tuple(attribute(definition, f"variable_{i}") for i in (1, 2))
        if axes not in (expected, expected[::-1]):
            raise ValueError(f"Unsupported axes for {template}: {axes}")
        # A local index overrides the corresponding template index.
        x, y = (numbers(body + definition, key) for key in ("index_1", "index_2"))
        v = numbers(body, "values")
        if len(x) * len(y) != len(v) or any(
            len(a) < 2 or min(a) < 0 or sorted(set(a)) != list(a) for a in (x, y)
        ):
            raise ValueError(f"Malformed {name} table")
        rows = tuple(v[i : i + len(y)] for i in range(0, len(v), len(y)))
        if axes != expected:
            return cls(y, x, tuple(zip(*rows, strict=True)))
        return cls(x, y, rows)

    def value(self, x: float, y: float) -> float:
        """Evaluate the piecewise bilinear timing surface.

        Parameters
        ----------
        x, y : float
            Coordinates in the units of the two axes.

        Returns
        -------
        float
            Interpolated or linearly extrapolated value in ns.
        """
        i, a = _span(self.x, x)
        j, b = _span(self.y, y)
        r, s = self.rows[i], self.rows[i + 1]
        return (1 - a) * ((1 - b) * r[j] + b * r[j + 1]) + a * ((1 - b) * s[j] + b * s[j + 1])

    @lru_cache(maxsize=65536)
    def bound(
        self, load: float = 0.0, slew: float | None = None, hold: bool = False
    ) -> tuple[float, float, float]:
        """Select the extremum required for a conservative first-register search.

        Parameters
        ----------
        load : float
            Receiver load floor in pF, unused for hold.
        slew : float or None
            Measured register clock slew in ns. A free data slew spans
            the table down to zero.
        hold : bool
            Maximize the hold constraint. Otherwise minimize propagation delay.

        Returns
        -------
        tuple[float, float, float]
            Timing value in ns and its x and y coordinates.

        Raises
        ------
        ValueError
            For unsafe extrapolation, nonfinite results or negative arc delays.
        """
        # A bilinear patch attains its extrema at corners. Include zero and
        # the load floor, even when they fall off the characterization grid.
        xs = _points(self.x, 0.0, None if hold else slew)
        ys = _points(self.y, min(load, self.y[-1]), slew if hold else None)
        if not hold and load > self.y[-1]:
            # Never grant extra delay for an overloaded net. Clamping is safe
            # under linear extrapolation only with a nondecreasing final slope.
            if any(self.value(x, self.y[-1]) < self.value(x, self.y[-2]) for x in xs):
                raise ValueError(f"Load {load} pF exceeds a declining lookup table")
        choose = max if hold else min
        result = choose((self.value(x, y), x, y) for x in xs for y in ys)
        if not math.isfinite(result[0]) or (not hold and result[0] < 0):
            raise ValueError(f"Invalid delay bound {result}")
        return result


ArcTables: TypeAlias = dict[str, defaultdict[ArcKey, list[_Table]]]
RegisterTables: TypeAlias = dict[int, list[_Table]]


def _sequential(cell: LibraryCell, register: RegisterCell) -> tuple[RegisterTables, RegisterTables]:
    """Collect all rising-edge hold and launch arcs of the chosen register.

    Parameters
    ----------
    cell : LibraryCell
        Register pin and template definitions.
    register : RegisterCell
        Data, launch and related clock pin names.

    Returns
    -------
    tuple of RegisterTables
        Tables by data edge. Retain all conditional alternatives so a later
        condition cannot overwrite a stricter one.
    """
    holds: RegisterTables = {0: [], 1: []}
    launches: RegisterTables = {0: [], 1: []}
    for pin in (register.data, register.clock, register.output):
        expected = "output" if pin == register.output else "input"
        if pin not in cell.pins or attribute(cell.pins[pin], "direction") != expected:
            raise ValueError(f"Expected {expected} register pin {cell.name}/{pin}")
    for pin, kind, dest in (
        (register.data, "hold_rising", holds),
        (register.output, "rising_edge", launches),
    ):
        for _, timing in groups(cell.pins[pin], "timing"):
            if attribute(timing, "timing_type", "") != kind:
                continue
            if attribute(timing, "related_pin") != register.clock:
                continue
            for index, edge in enumerate(Polarity.names):
                key = f"{edge}_constraint" if pin == register.data else f"cell_{edge}"
                dest[index].append(_Table.read(timing, key, cell.templates))
        if not all(dest.values()):
            raise ValueError(f"Missing {kind} timing on {cell.name}/{pin}")
    return holds, launches


def _combinational(
    cell: LibraryCell, inputs: dict[str, tuple[float, float]]
) -> defaultdict[ArcKey, list[_Table]]:
    """Expand every combinational timing alternative by transition polarity.

    Parameters
    ----------
    cell : LibraryCell
        Cell pin and template definitions for this file.
    inputs : dict
        Receiving pins with edge-specific load floors.

    Returns
    -------
    defaultdict
        Timing alternatives by input pin and edge, then output pin and edge.
    """
    arcs: defaultdict[ArcKey, list[_Table]] = defaultdict(list)
    inversions = {"positive_unate": (0,), "negative_unate": (1,), "non_unate": (0, 1)}
    for pin, body in cell.pins.items():
        if pin in inputs:
            continue
        if attribute(body, "direction") != "output":
            raise ValueError(f"Unsupported pin direction on {cell.name}/{pin}")
        for _, timing in groups(body, "timing"):
            kind = attribute(timing, "timing_type", "combinational")
            related = attribute(timing, "related_pin").split()
            sense = attribute(timing, "timing_sense", "non_unate")
            if kind != "combinational" or not related or not set(related) <= inputs.keys():
                raise ValueError(f"Unsupported timing {cell.name} {related}->{pin} {kind}")
            if sense not in inversions:
                raise ValueError(f"Unsupported timing sense {sense} on {cell.name}/{pin}")
            for j, edge in enumerate(Polarity.names):
                table = _Table.read(timing, "cell_" + edge, cell.templates)
                for source in related:
                    for invert in inversions[sense]:
                        arcs[source, j ^ invert, pin, j].append(table)
        # An absent Boolean input would hide a possible faster path.
        function = attribute(body, "function")
        deps = {
            source
            for source in inputs
            if re.search(r"(?<![\w$])" + re.escape(source) + r"(?![\w$])", function)
        }
        if deps != {a for a, _, b, _ in arcs if b == pin}:
            raise ValueError(f"Incomplete combinational dependency for {cell.name}/{pin}")
    return arcs


def read_nldm(
    lib: Path | tuple[Path, ...], used: set[str], register: RegisterCell
) -> tuple[PinLoads, ArcTables, RegisterTables, RegisterTables]:
    """Extract receiver floors and edge-specific timing tables for one corner.

    Parameters
    ----------
    lib : Path or tuple of Path
        Liberty inputs with time in ns and loads in pF.
    used : set[str]
        Cell types contributing to the programmable data graph.
    register : RegisterCell
        Supported rising-edge register and its endpoint pins.

    Returns
    -------
    caps : PinLoads
        Minimum rise and fall capacitance by cell and receiving pin.
    arcs : ArcTables
        Tables by cell and input/output pin and edge combination.
    holds, launches : RegisterTables
        Register constraints and clock-to-Q tables by data edge.
    """
    caps: PinLoads = {}
    arcs: ArcTables = {}
    holds: RegisterTables = {}
    launches: RegisterTables = {}
    for cell in cells((lib,) if isinstance(lib, Path) else lib, used):
        receivers = {
            pin: (min(capacitances(body, "rise")), min(capacitances(body, "fall")))
            for pin, body in cell.pins.items()
            if attribute(body, "direction") == "input"
        }
        caps[cell.name] = receivers
        if cell.name == register.name:
            holds, launches = _sequential(cell, register)
            arcs[cell.name] = defaultdict(list)
        else:
            arcs[cell.name] = _combinational(cell, receivers)
    if not holds or not launches:
        raise ValueError(f"Missing timing for {register.name}")
    return caps, arcs, holds, launches
