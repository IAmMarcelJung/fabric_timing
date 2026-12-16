"""Emit Liberty insertion delays from measured non-inverting clock paths.

The shared clock_tree_delay template has a single input transition axis.
The four rows describe early and late latency for each edge in nanoseconds.
"""

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TypeAlias


@dataclass(frozen=True)
class _Edge:
    """Collect clock data for one local transition.

    Attributes
    ----------
    source : str
        Source pulse polarity, high for a rising source edge.
    limit : float or None
        Local pulse check in ns when enabled.
    slew, early, late : float
        Local late slew and paired early and late insertion delays in ns.
    """

    source: str
    limit: float | None
    slew: float
    early: float
    late: float

    @classmethod
    def parse(cls, pin: str, fields: list[str]) -> "_Edge":
        """Decode one transition and validate its source polarity.

        Parameters
        ----------
        pin : str
            Clock sink name for diagnostics.
        fields : list of str
            Limit, slew and the early and late source-edge and delay pairs.

        Returns
        -------
        _Edge
            Measurements with a single unambiguous source edge.
        """
        limit, slew, early_source, early, late_source, late = fields
        if early_source != late_source or early_source not in {"^", "v"}:
            raise ValueError(f"Ambiguous source edge at {pin}")
        width = None if limit == "-" else float(limit)
        values = tuple(map(float, (slew, early, late)))
        if (width is not None and not math.isfinite(width)) or not all(map(math.isfinite, values)):
            raise ValueError(f"Nonfinite clock measurement at {pin}")
        return cls("high" if early_source == "^" else "low", width, *values)


_Sinks: TypeAlias = dict[str, tuple[_Edge, _Edge]]


def _insertions(sinks: _Sinks) -> Iterator[tuple[str, str, float, str]]:
    """Choose limiting clock endpoints for each polarity and bound.

    Parameters
    ----------
    sinks : dict
        Rising and falling data per non-inverting clock path.

    Yields
    ------
    tuple
        Bound, edge, delay in ns and sink name.
    """
    for pin, (rise, _) in sinks.items():
        if rise.source != "high":
            raise ValueError(f"Clock-tree tables require non-inverting paths, found {pin}")
    for index, edge in enumerate(("rise", "fall")):
        early = min((pair[index].early, pin) for pin, pair in sinks.items())
        late = max((pair[index].late, pin) for pin, pair in sinks.items())
        yield "min", edge, *early
        yield "max", edge, *late


def tree_groups(
    clock: str,
    tree: Mapping[str, Mapping[str, Sequence[float]]],
    axis: tuple[float, ...],
) -> str:
    """Render Liberty timing groups for one input clock.

    Parameters
    ----------
    clock : str
        Clock pin name used in diagnostics.
    tree : mapping
        Latencies in ns keyed first by min or max, then by rise or fall.
    axis : tuple of float
        Input slew samples in the order used by the shared template.

    Returns
    -------
    str
        Two timing groups ready to insert into a Liberty clock pin.

    Raises
    ------
    ValueError
        If a bound or polarity is absent, values are nonfinite or unordered,
        or the sample counts differ from the template.
    """
    modes = ("min", "max")
    edges = ("rise", "fall")
    if not axis or set(tree) != set(modes) or any(set(tree[m]) != set(edges) for m in modes):
        raise ValueError(f"{clock} requires both tree bounds for rise and fall")
    for mode in modes:
        for edge in edges:
            row = tree[mode][edge]
            if len(row) != len(axis) or not all(map(math.isfinite, row)):
                raise ValueError(f"Invalid {mode} {edge} clock latency at {clock}")
    for edge in edges:
        if any(lo > hi for lo, hi in zip(tree["min"][edge], tree["max"][edge], strict=True)):
            raise ValueError(f"Reversed {edge} clock latency bounds at {clock}")

    groups = []
    for mode in modes:
        groups.extend(
            [
                "            timing () {",
                f"                timing_type : {mode}_clock_tree_path;",
                "                timing_sense : positive_unate;",
            ]
        )
        for edge in edges:
            values = ", ".join(f"{delay:.9f}" for delay in tree[mode][edge])
            groups.append(
                f'                cell_{edge} (clock_tree_delay) {{ values ("{values}"); }}'
            )
        groups.append("            }")
    return "\n".join(groups)
