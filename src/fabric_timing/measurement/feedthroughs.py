"""Measure combinational port paths on an independent data slew by load grid.

A path query selects one input and one pair of transitions at a time. This
retains less critical inputs of a shared output and distinguishes positive,
negative and non-unate arcs before reducing to Liberty's output-edge tables.
"""

import math
from dataclasses import dataclass
from itertools import product
from typing import ClassVar, TypeAlias

from fabric_timing.domain.interface import Arc, Matrix, Model, Polarity
from fabric_timing.measurement.boundary_probe import BoundaryProbe
from fabric_timing.measurement.grid_sweep import Sweep

# Source pin, output pin, input transition, output transition, min/max mode.
_Path: TypeAlias = tuple[str, str, str, str, str]
_Point: TypeAlias = tuple[float, float]
_Sample: TypeAlias = dict[_Path, tuple[float, float]]


def _sense(pairs: set[tuple[str, str]], source: str, pin: str) -> str:
    """Identify a complete set of supported input and output transitions.

    Parameters
    ----------
    pairs : set of tuple
        Input and output edges actually reachable in the selected mode.
    source, pin : str
        Boundary names for diagnostics.

    Returns
    -------
    str
        Liberty timing sense.

    Raises
    ------
    ValueError
        If either edge lacks coverage or the mapping is asymmetric.
    """
    positive = {(edge, edge) for edge in Polarity.names}
    negative = {("rise", "fall"), ("fall", "rise")}
    if pairs == positive:
        return "positive_unate"
    if pairs == negative:
        return "negative_unate"
    if pairs == positive | negative:
        return "non_unate"
    raise ValueError(f"Unsupported feedthrough polarities {source} to {pin}: {sorted(pairs)}")


@dataclass(slots=True)
class _Feed:
    """Connect a measured input/output edge pair to its final table rows."""

    upper: _Path
    lower: _Path
    late: Matrix
    slew: Matrix
    arc: Arc
    edge: str


@dataclass(frozen=True)
class FeedthroughProbe:
    """Characterize enabled data feedthroughs of the expanded design.

    Parameters
    ----------
    boundary : BoundaryProbe
        Shared linking recipe, case analysis and virtual I/O reference.
    """

    boundary: BoundaryProbe

    # Request a single worst path per endpoint with enough group slots to
    # retain all endpoints. Zero external data delay makes arrival the delay
    # of the entire combinational path, including any annotated child arcs.
    _script: ClassVar[str] = r"""
if {[llength $inputs] && [llength $outputs]} {
    set targets [get_ports $outputs]
    foreach source $inputs {
        foreach start {rise fall} {
            foreach end {rise fall} {
                foreach mode {min max} {
                    set paths [find_timing_paths -${start}_from [get_ports $source] \
                        -to $targets -path_delay ${mode}_${end} \
                        -group_path_count [llength $targets] -endpoint_path_count 1]
                    foreach path $paths {
                        set port [get_property $path endpoint]
                        set pin [get_full_name $port]
                        if {![$path is_output_delay] ||
                            [get_full_name [get_property $path startpoint]] ne $source ||
                            [dict exists $resets $source]} {
                            error "Unsupported feedthrough from $source to $pin"
                        }
                        set delay [get_property [$path path] arrival]
                        set slew [get_property $port slew_max_$end]
                        puts "FEED $source $pin $start $end $mode $delay $slew"
                    }
                }
            }
        }
    }
}
"""

    def _measure(self, point: _Point) -> _Sample:
        """Run one data slew and load measurement in a fresh OpenSTA process.

        Parameters
        ----------
        point : tuple of float
            Input transition in ns and output load in pF.

        Returns
        -------
        dict
            Path delays and output port slews in ns.
        """
        # Match the zero-slew reference used on unrelated inputs during
        # the clock sweep. Otherwise the worst slew of a registered path
        # at a mixed output can hide the data slew dependence on readback.
        context = self.boundary.context
        commands = self.boundary.setup(0.0, *point)
        raw = context.sta.run(commands + self._script)
        sample: _Sample = {}
        for line in raw.splitlines():
            if line.startswith("FEED "):
                _, source, pin, start, end, mode, delay, slew = line.split()
                key = source, pin, start, end, mode
                values = float(delay), float(slew)
                if key in sample or not all(map(math.isfinite, values)):
                    raise ValueError(f"Ambiguous or invalid feedthrough timing at {key}")
                sample[key] = values
        return sample

    def _allocate(self, model: Model, reference: _Sample) -> list[_Feed]:
        """Resolve input senses once and allocate delay and slew matrices.

        Parameters
        ----------
        model : Model
            Destination including the previously measured registered arcs.
        reference : dict
            First set of active timing paths.

        Returns
        -------
        list of _Feed
            Fixed source and destination keys for each active polarity.
        """
        arcs: dict[tuple[str, str], set[tuple[str, str]]] = {}
        for source, pin, start, end, mode in reference:
            other = "min" if mode == "max" else "max"
            if (source, pin, start, end, other) not in reference:
                raise ValueError(f"Incomplete min/max feedthrough from {source} to {pin}")
            arcs.setdefault((source, pin), set()).add((start, end))
        model.details["feedthroughs"] = len(arcs)
        feeds = []
        columns = len(model.grid.loads)
        for (source, pin), pairs in sorted(arcs.items()):
            sense = _sense(pairs, source, pin)
            if not model.pins[source].arcs:
                model.pins[source].role = "feedthrough"
            for edge in Polarity.names:
                late = [[-math.inf] * columns for _ in model.grid.data]
                slew = [[-math.inf] * columns for _ in model.grid.data]
                model.edge(pin, source, edge, first=late, second=slew, early=math.inf, sense=sense)
                arc = model.pins[pin].arcs[source]
                # Both starting polarities of a non-unate path contribute
                # to the same output tables and early bound.
                for start in Polarity.names:
                    if (start, edge) in pairs:
                        upper = source, pin, start, edge, "max"
                        lower = source, pin, start, edge, "min"
                        feeds.append(_Feed(upper, lower, late, slew, arc, edge))
        return feeds

    def apply(self, model: Model, sweep: Sweep) -> None:
        """Reduce feedthrough samples directly into the interface model.

        Parameters
        ----------
        model : Model
            Destination with all clock-related checks and delays in place.
        sweep : Sweep
            Bounded queue shared with the registered sweep.
        """
        points = product(model.grid.data, model.grid.loads)
        margin = self.boundary.context.corner.margin_ns
        expected: set[_Path] = set()
        feeds: list[_Feed] = []
        for index, (_, sample) in enumerate(sweep.run(self._measure, points)):
            if index == 0:
                expected = set(sample)
                feeds = self._allocate(model, sample)
            elif sample.keys() != expected:
                raise ValueError("Feedthrough coverage changes across the grid")
            row, col = divmod(index, len(model.grid.loads))
            for path in feeds:
                latest, transition = sample[path.upper]
                early = sample[path.lower][0] - margin
                path.late[row][col] = max(path.late[row][col], latest + margin)
                path.slew[row][col] = max(path.slew[row][col], transition)
                if early < path.arc.minimum[path.edge]:
                    path.arc.minimum[path.edge] = early
