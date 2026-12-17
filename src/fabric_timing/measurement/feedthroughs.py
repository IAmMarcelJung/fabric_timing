"""Measure combinational port paths on an independent data slew by load grid.

A path query selects one input and one pair of transitions at a time. This
retains less critical inputs of a shared output and distinguishes positive,
negative and non-unate arcs before reducing to Liberty's output-edge tables.
"""

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import product
from typing import ClassVar, TypeAlias

from fabric_timing.domain.interface import Matrix, Model, Polarity
from fabric_timing.measurement.boundary_probe import BoundaryProbe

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
                        set last [lindex [get_property $path points] end]
                        set delay [get_property $last arrival]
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

    def apply(self, model: Model, pool: ThreadPoolExecutor) -> None:
        """Populate data arcs after the ordinary registered boundary sweep.

        Parameters
        ----------
        model : Model
            Destination with all clock-related checks and delays in place.
        pool : ThreadPoolExecutor
            Worker pool bounded by the requested characterization parallelism.
        """
        points = list(product(model.grid.data, model.grid.loads))
        samples = dict(zip(points, pool.map(self._measure, points), strict=True))
        reference = samples[points[0]]
        if any(sample.keys() != reference.keys() for sample in samples.values()):
            raise ValueError("Feedthrough coverage changes across the grid")
        arcs: dict[tuple[str, str], set[tuple[str, str]]] = {}
        for source, pin, start, end, mode in reference:
            other = "min" if mode == "max" else "max"
            if (source, pin, start, end, other) not in reference:
                raise ValueError(f"Incomplete min/max feedthrough from {source} to {pin}")
            arcs.setdefault((source, pin), set()).add((start, end))
        model.details["feedthroughs"] = len(arcs)
        for (source, pin), pairs in sorted(arcs.items()):
            sense = _sense(pairs, source, pin)
            if not model.pins[source].arcs:
                model.pins[source].role = "feedthrough"
            for edge in Polarity.names:
                starts = [start for start in Polarity.names if (start, edge) in pairs]
                self._record(model, samples, source, pin, starts, edge, sense)

    def _record(
        self,
        model: Model,
        samples: dict[_Point, _Sample],
        source: str,
        pin: str,
        starts: list[str],
        edge: str,
        sense: str,
    ) -> None:
        """Reduce all active starting edges to one output-polarity table.

        Parameters
        ----------
        model : Model
            Destination for the measured arc.
        samples : dict
            Fresh measurements for the complete data slew and load grid.
        source, pin : str
            Input and output port names.
        starts : list of str
            Permitted starting edges, both edges for a non-unate path.
        edge, sense : str
            Output polarity and Liberty timing sense.
        """
        margin = self.boundary.context.corner.margin_ns
        late: Matrix = []
        slew: Matrix = []
        early = math.inf
        for data in model.grid.data:
            late.append([])
            slew.append([])
            for load in model.grid.loads:
                sample = samples[data, load]
                # A non-unate table is indexed by the output edge alone.
                # Preserve the latest delay and earliest assigned minimum
                # even if they arise from opposite starting transitions.
                upper = [sample[source, pin, start, edge, "max"] for start in starts]
                lower = [sample[source, pin, start, edge, "min"][0] for start in starts]
                late[-1].append(max(value for value, _ in upper) + margin)
                slew[-1].append(max(value for _, value in upper))
                early = min(early, min(lower))
        model.edge(pin, source, edge, first=late, second=slew, early=early - margin, sense=sense)
