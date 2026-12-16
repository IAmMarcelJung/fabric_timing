"""First-register bounds for a reconstructed CMOS5L eFPGA at one PVT.

The graph includes every possible mux input, without assuming that choices at
different muxes are jointly configurable. Registers are endpoints and static
configuration latches are closed. Each net has separate rising and falling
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
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TypeAlias

from examples.owas.b907341 import Cmos5l
from fabric_timing.domain.interface import Polarity

Axis: TypeAlias = tuple[float, ...]
PinLoads: TypeAlias = dict[str, dict[str, tuple[float, float]]]
ArcKey: TypeAlias = tuple[str, int, str, int]


def _groups(text: str, name: str) -> Iterator[tuple[str, str]]:
    """Read nested groups in the CMOS5L Liberty syntax.

    Parameters
    ----------
    text : str
        Liberty text or a containing group.
    name : str
        Group keyword such as pin or timing.

    Yields
    ------
    tuple[str, str]
        Group argument and full body inside the matching braces.
    """
    for m in re.finditer(r"\b" + name + r"\s*\(([^()]*)\)\s*\{", text):
        depth = 1
        for b in re.compile(r"[{}]").finditer(text, m.end()):
            depth += 1 if b[0] == "{" else -1
            if not depth:
                yield m[1].strip(' "'), text[m.end() : b.start()]
                break
        else:
            raise ValueError(f"Unterminated {name} group")


def _attr(text: str, name: str) -> str:
    """Read a required simple Liberty attribute.

    Parameters
    ----------
    text, name : str
        Containing group and attribute name.

    Returns
    -------
    str
        Attribute value without whitespace or surrounding quotes.
    """
    m = re.search(r"\b" + name + r"\s*:\s*([^;]+);", text)
    if not m:
        raise ValueError(f"Missing Liberty attribute {name}")
    return m[1].strip(' "')


def _numbers(text: str, name: str) -> Axis:
    """Parse ordered numbers in a Liberty complex attribute.

    Parameters
    ----------
    text, name : str
        Group body and required attribute, such as index_1 or values.

    Returns
    -------
    Axis
        Floating-point numbers in textual order, including scientific notation.
    """
    m = re.search(r"\b" + name + r"\s*\((.*?)\)\s*;", text, re.DOTALL)
    if not m:
        raise ValueError(f"Missing Liberty values {name}")
    return tuple(map(float, re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", m[1])))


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
    def read(cls, text: str, name: str) -> _Table:
        """Check the template and rebuild a rectangular numerical table.

        Parameters
        ----------
        text, name : str
            Timing group and the required table name.

        Returns
        -------
        _Table
            Table with strictly increasing axes and complete rows.
        """
        [(template, body)] = _groups(text, name)
        expected = (
            Cmos5l.constraint_template if name.endswith("_constraint") else Cmos5l.delay_template
        )
        if template != expected:
            raise ValueError(f"Unexpected template {template} for {name}")
        x, y, v = (_numbers(body, key) for key in ("index_1", "index_2", "values"))
        if len(x) * len(y) != len(v) or any(
            len(a) < 2 or sorted(set(a)) != list(a) for a in (x, y)
        ):
            raise ValueError(f"Malformed {name} table")
        return cls(x, y, tuple(v[i : i + len(y)] for i in range(0, len(v), len(y))))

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
RegisterTables: TypeAlias = dict[int, _Table]


def read_nldm(
    lib: Path, used: set[str]
) -> tuple[PinLoads, ArcTables, RegisterTables, RegisterTables]:
    """Extract receiver floors and edge-specific timing tables from CMOS5L.

    Parameters
    ----------
    lib : Path
        Standard-cell Liberty file with time in ns and loads in pF.
    used : set[str]
        Cell types contributing to the programmable data graph.

    Returns
    -------
    caps : PinLoads
        Minimum rise and fall capacitance by cell and receiving pin.
    arcs : ArcTables
        Tables by cell and input/output pin and edge combination.
    holds, launches : RegisterTables
        Register constraints and clock-to-Q tables by data edge.

    Notes
    -----
    Both polarities of non-unate arcs are possible. Check that the expanded
    graph contains a timing dependency for every Boolean function input.
    """
    text = re.sub(r"/\*.*?\*/", "", lib.read_text(), flags=re.DOTALL)
    if _attr(text, "time_unit") != "1ns" or not re.search(
        r"capacitive_load_unit\s*\(1,\s*pf\)", text
    ):
        raise ValueError(f"Expected CMOS5L {lib.name}, ns/pF")
    templates = dict(_groups(text, "lu_table_template"))
    for template, axes in Cmos5l.axes.items():
        if tuple(_attr(templates[template], f"variable_{i}") for i in (1, 2)) != axes:
            raise ValueError(f"Wrong axis order in {template}")
    caps: PinLoads = {}
    arcs: ArcTables = {}
    holds: RegisterTables = {}
    launches: RegisterTables = {}
    for name, body in _groups(text, "cell"):
        if name not in used:
            continue
        pins = dict(_groups(body, "pin"))
        caps[name] = {}
        arcs[name] = defaultdict(list)
        for pin, pin_body in pins.items():
            if _attr(pin_body, "direction") == "input":
                rise, fall = (
                    min(
                        float(_attr(pin_body, "capacitance")),
                        float(_attr(pin_body, edge + "_capacitance")),
                        *_numbers(pin_body, edge + "_capacitance_range"),
                    )
                    for edge in Polarity.names
                )
                caps[name][pin] = (rise, fall)
        for pin, pin_body in pins.items():
            if name != Cmos5l.register and pin in caps[name]:
                continue
            for _, timing_body in _groups(pin_body, "timing"):
                typ = _attr(timing_body, "timing_type")
                related = _attr(timing_body, "related_pin")
                if name == Cmos5l.register:
                    if (pin, related, typ) == ("D", "CLK", "hold_rising"):
                        holds = {
                            j: _Table.read(timing_body, e + "_constraint")
                            for j, e in enumerate(Polarity.names)
                        }
                    if (pin, related, typ) == ("Q", "CLK", "rising_edge"):
                        launches = {
                            j: _Table.read(timing_body, "cell_" + e)
                            for j, e in enumerate(Polarity.names)
                        }
                    continue
                if typ != "combinational" or related not in caps[name]:
                    raise ValueError(f"Unsupported timing {name} {related}->{pin} {typ}")
                for j, edge in enumerate(Polarity.names):
                    table = _Table.read(timing_body, "cell_" + edge)
                    for invert in Cmos5l.inversions[_attr(timing_body, "timing_sense")]:
                        arcs[name][related, j ^ invert, pin, j].append(table)
            if name != Cmos5l.register:
                deps = set(re.findall(r"\w+", _attr(pin_body, "function"))) & caps[name].keys()
                if deps != {a for a, _, b, _ in arcs[name] if b == pin}:
                    raise ValueError(f"Incomplete combinational dependency for {name}/{pin}")
    if used - caps.keys() or not holds or not launches:
        raise ValueError(
            f"Incomplete {lib.name} library, missing {used - caps.keys()} or FF timing"
        )
    return caps, arcs, holds, launches
