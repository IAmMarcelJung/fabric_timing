"""Represent one timing view shared by measurement providers and file writers.

Tables retain Liberty axis order so provider and writer code can be checked
against the same data. All delays and slews use ns, all loads use pF.
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import ClassVar, TypeAlias

from fabric_timing.configuration.inputs import identifier
from fabric_timing.configuration.settings import Grid


class Polarity:
    """Define the canonical row order for paired Liberty edge measurements."""

    names: ClassVar[tuple[str, str]] = ("rise", "fall")


Matrix: TypeAlias = list[list[float]]
ClockTree: TypeAlias = dict[str, dict[str, list[float]]]
PulseWidths: TypeAlias = tuple[list[float], list[float]]


def crossing(rows: Matrix, loads: tuple[float, ...], target: float) -> float:
    """Find the largest continuously safe load across all output slew curves.

    Parameters
    ----------
    rows : list of list of float
        Output slews in ns with one row per source slew, polarity and arc.
    loads : tuple of float
        Increasing load samples in pF, starting at zero.
    target : float
        Maximum allowed slew in ns.

    Returns
    -------
    float
        First interpolated crossing in pF, bounded by the sampled load range.
        Zero means at least one row already fails at the origin.
    """
    limit = loads[-1]
    for row in rows:
        if row[0] > target:
            return 0.0
        # A later dip in a nonmonotone curve cannot reopen the safe interval.
        for index, upper in enumerate(row[1:]):
            if upper > target:
                lower = row[index]
                span = loads[index + 1] - loads[index]
                limit = min(limit, loads[index] + span * (target - lower) / (upper - lower))
                break
    # Round down to the nine decimals used by the Liberty writer.
    return math.floor(limit * 1e9) / 1e9


@dataclass
class Arc:
    """Group a pin's measured polarities relative to one input.

    Attributes
    ----------
    clock : str
        Related clock or combinational data pin name.
    tables : dict
        Tables keyed by measurement type within each edge. Asynchronous
        resets have checks only on the deasserting transition.
    minimum : dict of str to float
        Scalar early output delays for the minimum-delay SDC, in ns.
    sense : str or None
        Liberty timing sense for a data feedthrough, otherwise None.
    """

    clock: str
    tables: dict[str, dict[str, Matrix]] = field(default_factory=dict)
    minimum: dict[str, float] = field(default_factory=dict)
    sense: str | None = None


@dataclass
class Pin:
    """Store interface characteristics for a single scalar pin or bus bit.

    Attributes
    ----------
    direction : str
        Input or output.
    role : str
        One of data, feedthrough, reset, mixed_reset, static, clock or forwarded.
    capacitance : float or None
        Input capacitance in pF.
    arcs : dict of str to Arc
        Timing measurements keyed by related input pin.
    pulse : tuple of lists or None
        Minimum high and low pulse widths versus clock slew, in ns.
    limit : float or None
        Maximum output load in pF, derived during validation.
    tree : dict or None
        Clock insertion delays in ns by path and edge.
    """

    direction: str
    role: str = "data"
    capacitance: float | None = None
    arcs: dict[str, Arc] = field(default_factory=dict)
    pulse: PulseWidths | None = None
    limit: float | None = None
    tree: ClockTree | None = None

    @property
    def metrics(self) -> tuple[str, str]:
        """Identify the measured quantities on each active transition.

        Returns
        -------
        tuple of str
            Input check types or the output delay and transition names.
        """
        if self.direction == "output":
            return "late", "slew"
        if self.role == "reset":
            return "recovery", "removal"
        return "setup", "hold"


@dataclass
class Model:
    """Collect all measured interface pins for a single corner.

    Parameters
    ----------
    name : str
        Macro name.
    pins : dict of str to Pin
        Complete inventory including static pins and clock sources.
    grid : Grid
        Axis samples shared by the timing tables.
    area : float or None, optional
        Macro area for Liberty.
    details : dict, optional
        JSON-compatible provider metadata retained in the release manifest.
    """

    name: str
    pins: dict[str, Pin]
    grid: Grid
    area: float | None = None
    details: dict[str, object] = field(default_factory=dict)

    def edge(
        self,
        pin: str,
        clock: str,
        edge: str,
        *,
        first: Matrix,
        second: Matrix,
        early: float | None = None,
        sense: str | None = None,
        asynchronous: bool = False,
    ) -> None:
        """Record one polarity of an input check or output delay.

        Parameters
        ----------
        pin : str
            Data, asynchronous reset or forwarded clock pin.
        clock : str
            Related clock or data input.
        edge : str
            Rise or fall at the interface pin.
        first, second : list of list of float
            Setup and hold or recovery and removal use input slew by clock slew.
            Output delay and transition tables use source slew by load.
        early : float or None, optional
            Minimum output delay in ns, required for outputs only.
        sense : str or None, optional
            Timing sense for combinational data paths only.
        asynchronous : bool, optional
            Record recovery and removal on a mixed reset. Pure reset pins
            always record this pair.

        Raises
        ------
        ValueError
            If the polarity is already present or an output lacks a minimum.
        """
        target = self.pins[pin]
        arc = target.arcs.setdefault(clock, Arc(clock, sense=sense))
        if arc.sense != sense:
            raise ValueError(f"Inconsistent timing sense from {clock} to {pin}")
        if asynchronous and target.role not in ("reset", "mixed_reset"):
            raise ValueError(f"Unexpected asynchronous checks at {pin}")
        pair = ("recovery", "removal") if asynchronous else target.metrics
        tables = arc.tables.setdefault(edge, {})
        if pair[0] in tables or pair[1] in tables:
            raise ValueError(f"Duplicate arc {clock} to {pin}, {edge}")
        if target.direction == "output":
            if early is None:
                raise ValueError(f"Missing minimum delay on {pin}, {edge}")
            arc.minimum[edge] = float(early)
        tables[pair[0]], tables[pair[1]] = first, second

    def validate(self, clocks: Collection[str], limit_ns: float) -> None:
        """Check model consistency and compute each output's load limit in place.

        Parameters
        ----------
        clocks : collection of str
            Expected input clock names from the fabric configuration.
        limit_ns : float
            Maximum allowed transition time in ns.

        Raises
        ------
        ValueError
            If pin roles, timing coverage or numerical bounds are invalid.
        """
        sources = {name for name, pin in self.pins.items() if pin.role == "clock"}
        if not self.pins or sources != set(clocks):
            raise ValueError("Inconsistent clock inventory")
        feeds = {
            arc.clock
            for pin in self.pins.values()
            for arc in pin.arcs.values()
            if arc.sense is not None
        }
        for name, pin in self.pins.items():
            self._validate_pin(name, pin, sources, feeds)
            if pin.role in ("static", "clock"):
                continue
            slews: Matrix = []
            for arc in pin.arcs.values():
                slews.extend(self._validate_arc(name, arc, pin))
            if pin.direction == "output":
                pin.limit = crossing(slews, self.grid.loads, limit_ns)
                if pin.limit <= 0:
                    raise ValueError(f"{name} exceeds {limit_ns} ns at zero load")

    def _validate_pin(self, name: str, pin: Pin, sources: set[str], feeds: set[str]) -> None:
        """Check pin properties and allowed clock and data connectivity.

        Parameters
        ----------
        name : str
            Scalar name or indexed bit.
        pin : Pin
            Electrical properties and timing relationships.
        sources : set of str
            All legal related clocks.
        feeds : set of str
            Inputs driving at least one combinational output.
        """
        identifier(name, bus=True)
        output = pin.direction == "output"
        if pin.direction not in ("input", "output") or pin.role not in (
            "static",
            "forwarded",
            "clock",
            "data",
            "feedthrough",
            "reset",
            "mixed_reset",
        ):
            raise ValueError(f"Unknown direction or role on {name}")
        cap = pin.capacitance
        if not output and (cap is None or cap < 0 or not math.isfinite(cap)):
            raise ValueError(f"Invalid input capacitance on {name}")
        if pin.pulse is not None:
            if (
                pin.role != "clock"
                or len(pin.pulse) != 2
                or any(
                    len(row) != len(self.grid.clock)
                    or any(width < 0 or not math.isfinite(width) for width in row)
                    for row in pin.pulse
                )
            ):
                raise ValueError(f"Invalid pulse constraints on {name}")
        if pin.role in ("static", "clock"):
            if pin.arcs or (pin.role == "clock" and output):
                raise ValueError(f"Invalid role for {name}")
            return
        if pin.role == "feedthrough":
            if output or pin.arcs or name not in feeds:
                raise ValueError(f"Invalid feedthrough input {name}")
            return
        invalid_forwarding = pin.role == "forwarded" and (not output or len(pin.arcs) != 1)
        if not pin.arcs or invalid_forwarding:
            raise ValueError(f"Missing or invalid timing arcs for {name}")
        for source, arc in pin.arcs.items():
            if source != arc.clock or (arc.sense is None and source not in sources):
                raise ValueError(f"Missing or invalid timing arcs for {name}")
            if arc.sense is not None:
                driver = self.pins.get(source)
                if (
                    not output
                    or pin.role != "data"
                    or driver is None
                    or driver.direction != "input"
                    or driver.role not in ("data", "feedthrough")
                    or arc.sense not in ("positive_unate", "negative_unate", "non_unate")
                ):
                    raise ValueError(f"Invalid combinational arc from {source} to {name}")
        if pin.role in ("reset", "mixed_reset"):
            # One physical pin must release reset on the same transition
            # for all related clocks, even if the internal paths invert.
            edges = {
                edge
                for arc in pin.arcs.values()
                for edge, tables in arc.tables.items()
                if "recovery" in tables
            }
            if output or len(edges) != 1 or not edges.issubset(Polarity.names):
                raise ValueError(f"Expected one reset deassertion edge at {name}")
            if pin.role == "mixed_reset" and not any(
                "setup" in tables for arc in pin.arcs.values() for tables in arc.tables.values()
            ):
                raise ValueError(f"Missing synchronous checks on mixed reset {name}")

    def _validate_arc(self, name: str, arc: Arc, pin: Pin) -> Matrix:
        """Verify active polarities and collect output slew rows for load limiting.

        Parameters
        ----------
        name : str
            Interface pin being checked.
        arc : Arc
            Measurements relative to one source input.
        pin : Pin
            Pin role, direction and expected measurement types.

        Returns
        -------
        list of list of float
            Output transition rows for both polarities, empty for an input.
        """
        output = pin.direction == "output"
        if pin.role in ("reset", "mixed_reset"):
            if not arc.tables or not arc.tables.keys() <= set(Polarity.names) or arc.minimum:
                raise ValueError(f"Invalid reset check at {name}")
        elif set(arc.tables) != set(Polarity.names):
            raise ValueError(f"Missing polarity at {name}")
        rows, columns = self.grid.data, self.grid.clock
        if output:
            rows = self.grid.data if arc.sense else self.grid.clock
            columns = self.grid.loads
        expected = set(pin.metrics)
        slews: Matrix = []
        for edge, tables in arc.tables.items():
            if pin.role == "mixed_reset":
                # Some hard blocks expose setup and hold for only one edge.
                if tables.keys() not in (
                    {"setup", "hold"},
                    {"recovery", "removal"},
                    {"setup", "hold", "recovery", "removal"},
                ):
                    raise ValueError(f"Incomplete mixed reset tables at {name}")
            elif tables.keys() != expected:
                raise ValueError(f"Incomplete tables at {name}")
            for matrix in tables.values():
                if len(matrix) != len(rows) or any(
                    len(row) != len(columns) or not all(map(math.isfinite, row)) for row in matrix
                ):
                    raise ValueError(f"Invalid timing table at {name}")
            if output:
                early = arc.minimum.get(edge)
                if (
                    early is None
                    or not math.isfinite(early)
                    or early < 0
                    or early > min(map(min, tables["late"])) + 1e-6
                    or min(map(min, tables["slew"])) < 0
                ):
                    raise ValueError(f"Invalid min/max or slew at {name}")
                slews.extend(tables["slew"])
        return slews
