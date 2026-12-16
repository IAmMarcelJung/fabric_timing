"""Form Liberty tables from measured routes and full-graph minimum bounds.

The two measurements answer different questions. Isolated routes provide
load-sensitive timing. The minimum-path search also visits unsampled mux
choices, so a short early path cannot disappear during route selection.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TypeAlias

from fabric_timing.domain.interface import Model, Polarity
from fabric_timing.programmable.fixed_boundary import Sample
from fabric_timing.programmable.isolated_routes import RouteSamples
from fabric_timing.programmable.minimum_search import Bounds
from fabric_timing.programmable.route_circuit import RouteCircuit

BoundaryGrid: TypeAlias = dict[tuple[int, int], Sample]
RouteGrid: TypeAlias = dict[tuple[int, int, str], RouteSamples]
Point: TypeAlias = tuple[float, ...]


@dataclass
class TableReduction:
    """Combine timings and bounds at one process corner.

    Parameters
    ----------
    design : RouteCircuit
        Pin roles and ordered isolated route copies.
    samples : BoundaryGrid
        Fixed boundary measurements by clock and data or load index.
    paths : RouteGrid
        Isolated route measurements by the same indices and min/max mode.
    bounds : dict
        Independent early-path bounds by clock index.
    margin : float
        Margin in ns for measured functional data paths.
    """

    design: RouteCircuit
    samples: BoundaryGrid
    paths: RouteGrid
    bounds: dict[str, list[Bounds]]
    margin: float
    _copies: dict[tuple[str, str], list[int]] = field(init=False)

    def __post_init__(self) -> None:
        """Index all sampled copies once, retaining the fixture's route order."""
        self._copies = defaultdict(list)
        for index, route in enumerate(self.design.routes):
            self._copies[route["pin"], self.design.register_clocks[route["ff"]]].append(index)

    def _route_values(
        self,
        port: str,
        root: str,
        polarity: str,
        coordinate: tuple[int, int],
        mode: str,
        field_index: int,
    ) -> list[float]:
        """Gather one measurement across a pin's isolated route copies.

        Parameters
        ----------
        port, root, polarity : str
            External pin, physical clock root and transition polarity.
        coordinate : tuple[int, int]
            Clock and data or load indices.
        mode : str
            Min or max measurement mode.
        field_index : int
            Zero for timing and one for external slew.

        Returns
        -------
        list[float]
            One value per sampled route in ns.
        """
        clock_index, point_index = coordinate
        routes = self.paths[clock_index, point_index, mode]
        return [routes[index][polarity][field_index] for index in self._copies[port, root]]

    def _point(
        self, port: str, root: str, polarity: str, clock_index: int, point_index: int
    ) -> Point:
        """Select conservative values at one grid coordinate.

        Parameters
        ----------
        port, root, polarity : str
            External pin, physical clock root and transition polarity.
        clock_index, point_index : int
            Clock and data or load indices.

        Returns
        -------
        Point
            Setup and hold for an input, or late delay, slew and early
            delay for an output. All values are in ns.
        """
        coordinate = clock_index, point_index
        if port in self.design.forwarded:
            clock = self.samples[coordinate].clocks[port]
            return (*clock["max_" + polarity], clock["min_" + polarity][0])
        if port in self.design.direct:
            fixed = self.samples[coordinate].data[port]
            late = fixed["max_" + polarity] + self.margin
            early = fixed["min_" + polarity]
            if self.design.data[port] == "input":
                return late, early + self.margin
            return late, fixed["slew_" + polarity], early - self.margin

        # The graph bound already ranges over all mux choices and receives
        # no additional margin. A larger hold or a faster launch is stricter.
        worst = max(self._route_values(port, root, polarity, coordinate, "max", 0)) + self.margin
        bound = self.bounds[root][clock_index][port, polarity][0]
        minima = self._route_values(port, root, polarity, coordinate, "min", 0)
        if self.design.data[port] == "input":
            return worst, max(bound, max(minima) + self.margin)
        slew = max(self._route_values(port, root, polarity, coordinate, "max", 1))
        return worst, slew, min(bound, min(minima) - self.margin)

    def populate(self, model: Model) -> None:
        """Store complete edge tables in the orientation required by Liberty.

        Parameters
        ----------
        model : Model
            Interface to fill in place. Input constraints use data × clock.
            Outputs use clock × load and one minimum across all grid points.
        """
        grid = model.grid
        for pin, roots in self.design.domains.items():
            capture = model.pins[pin].direction == "input"
            for root in roots:
                for edge in Polarity.names:
                    if capture:
                        rows = [
                            [self._point(pin, root, edge, i, j) for i in range(len(grid.clock))]
                            for j in range(len(grid.data))
                        ]
                    else:
                        rows = [
                            [self._point(pin, root, edge, i, j) for j in range(len(grid.loads))]
                            for i in range(len(grid.clock))
                        ]
                    model.edge(
                        pin,
                        root,
                        edge,
                        first=[[x[0] for x in row] for row in rows],
                        second=[[x[1] for x in row] for row in rows],
                        early=None if capture else min(x[2] for row in rows for x in row),
                    )
