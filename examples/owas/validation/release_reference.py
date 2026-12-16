"""Interpolate measured OWAS tables independently of the model export code."""

from bisect import bisect_right
from collections.abc import Sequence
from typing import ClassVar, TypeAlias, TypedDict

Point: TypeAlias = tuple[float, float, float]
Values: TypeAlias = dict[tuple[str, str, str], float]


class Sweep:
    """Corner and stimulus order for the two release readback experiments."""

    corners: ClassVar[tuple[str, ...]] = ("fast", "slow", "typ")
    # The second point intentionally exceeds the 0.8 ns UserCLK transition limit.
    points: ClassVar[tuple[Point, ...]] = ((0.25, 0.25, 0.020), (0.886, 0.36, 0.035))
    tolerance: ClassVar[float] = 0.00003  # ns, for single-precision path arithmetic
    edges: ClassVar[tuple[str, ...]] = ("rise", "fall")


class _Arc(TypedDict):
    """Timing tables by polarity and metric, plus one scalar minimum per edge."""

    tables: dict[str, dict[str, list[list[float]]]]
    minimum: dict[str, float]


class _Pin(TypedDict):
    """Single port bit and optional electrical limits in the measurement record."""

    role: str
    direction: str
    arcs: dict[str, _Arc]
    pulse: list[list[float]] | None
    limit: float | None


class Measurement(TypedDict):
    """Subset of each compressed measurement record needed for comparison."""

    grid: dict[str, list[float]]
    pins: dict[str, _Pin]


def interpolate(axis: Sequence[float], x: float, values: Sequence[float]) -> float:
    """Evaluate one table dimension by linear interpolation.

    Parameters
    ----------
    axis : sequence of float
        Increasing grid coordinates.
    x : float
        Requested coordinate.
    values : sequence of float
        Samples in grid order.

    Returns
    -------
    float
        Interpolated value, extending the nearest segment outside the grid.
    """
    i = max(0, min(len(axis) - 2, bisect_right(axis, x) - 1))
    fraction = (x - axis[i]) / (axis[i + 1] - axis[i])
    return values[i] + fraction * (values[i + 1] - values[i])


def expected(model: Measurement, point: Point) -> Values:
    """Calculate expected values independently of the Liberty writer.

    Parameters
    ----------
    model : dict
        One corner's saved measurements.
    point : tuple of float
        Clock slew, data slew in ns and output load in pF.

    Returns
    -------
    dict
        Timing values in ns keyed by pin, transition and quantity.
    """
    clk, data, cap = point
    grid, pins = model["grid"], model["pins"]
    result: Values = {}
    for name, pin in pins.items():
        if pin["role"] not in ("data", "forwarded"):
            continue
        arc = pin["arcs"]["UserCLK"]
        if pin["direction"] == "input":
            x, y = ("data", data), ("clock", clk)
        else:
            x, y = ("clock", clk), ("loads", cap)
            for edge in Sweep.edges:
                result[name, edge, "early"] = arc["minimum"][edge]
        for edge in Sweep.edges:
            for field, table in arc["tables"][edge].items():
                col = [interpolate(grid[y[0]], y[1], row) for row in table]
                result[name, edge, field] = interpolate(grid[x[0]], x[1], col)
    pulse = pins["UserCLK"]["pulse"]
    if pulse is None:
        raise ValueError("Missing UserCLK pulse measurements")
    for edge, values in zip(Sweep.edges, pulse, strict=True):
        result["UserCLK", edge, "pulse"] = interpolate(grid["clock"], clk, values)
    return result
