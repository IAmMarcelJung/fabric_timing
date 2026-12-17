"""Verify the assembled corner set in a fresh OpenSTA process before publication."""

from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar, TypeAlias

from fabric_timing.configuration.settings import Corner, Project
from fabric_timing.domain.interface import Model
from fabric_timing.measurement.opensta import Sta

# Corner, source input, destination pin and output polarity uniquely identify a minimum.
ArcKey: TypeAlias = tuple[str, str, str, str]


# Query the actual linked arcs so an ignored or misapplied SDC fails readback.
class _ReadbackProbe:
    """Read annotated arc delays for every active scene after applying the SDC."""

    script: ClassVar[str] = r"""
foreach src $sources {
    set cp [get_pins dut/$src]
    foreach e [get_timing_edges -from $cp] {
        if {[$e role] ni {"Reg Clk to Q" combinational}} {continue}
        set pin [lindex [split [get_full_name [$e to_pin]] /] end]
        foreach a [$e timing_arcs] {
            foreach scene [::sta::scenes] {
                if {![$e delay_annotated $a $scene min] || [$e delay_annotated $a $scene max]} {
                    error "Unexpected annotated delay flags on $pin"
                }
                set value [expr {[$e arc_delay $a $scene min]*1e9}]
                puts "MIN [get_name $scene] $src $pin [$a to_edge_name] $value"
            }
        }
    }
}
"""

    @classmethod
    def measure(cls, sta: Sta, setup: list[str]) -> dict[ArcKey, float]:
        """Run the linked wrapper and parse one minimum per observed arc.

        Parameters
        ----------
        sta : Sta
            OpenSTA runner isolated from the measurement processes.
        setup : list of str
            Commands to link the wrapper and source the generated constraints.

        Returns
        -------
        dict
            Minimum delay in ns by corner, related input, output and polarity.
        """
        raw = sta.run("\n".join([*setup, cls.script]))
        observed: dict[ArcKey, float] = {}
        for line in raw.splitlines():
            if line.startswith("MIN "):
                _, corner, source, pin, edge, delay = line.split()
                key = corner, source, pin, edge
                # Both starting edges of a non-unate arc must be annotated.
                if key in observed and observed[key] != float(delay):
                    raise ValueError(f"Inconsistent assigned delays on {key}")
                observed[key] = float(delay)
        return observed


def expected_minima(model: Model, corner: Corner) -> dict[ArcKey, float]:
    """Keep only the early bounds for the final multi-corner check.

    Parameters
    ----------
    model : Model
        Measured pin tables, still in memory before publication.
    corner : Corner
        View associated with these assignments.

    Returns
    -------
    dict
        Expected input-to-output and clock-to-output minima in ns.
    """
    return {
        (corner.name, source, pin, edge): minimum
        for pin, spec in model.pins.items()
        for source, arc in spec.arcs.items()
        for edge, minimum in arc.minimum.items()
    }


def check(
    project: Project,
    corners: Sequence[Corner],
    root: Path,
    work: Path,
    expected: dict[ArcKey, float],
) -> None:
    """Link the generated libraries and verify all minimum-delay assignments.

    Parameters
    ----------
    project : Project
        Expected clock names, macro name and OpenSTA executable.
    corners : sequence of Corner
        Views included in this release.
    root : Path
        Staged Liberty, Tcl and measurement files.
    work : Path
        Scratch directory for a fresh wrapper and OpenSTA process.
    expected : dict
        Minimum delays retained from the independent corner measurements.

    Raises
    ------
    ValueError
        If linked and recorded minima differ in coverage or by over 1e-5 ns.
    RuntimeError
        If OpenSTA fails or finds a maximum-delay override.
    """
    fabric = project.fabric
    test = work / "readback"
    test.mkdir()
    top = "wrapper_for_readback"
    design = test / "link.v"
    design.write_text(f"module {top}(); {fabric.top} dut (); endmodule\n")
    lines = ["define_corners " + " ".join(corner.name for corner in corners)]
    sources = set(fabric.clocks)
    sources.update(key[1] for key in expected)
    for corner in corners:
        path = root / corner.name / f"{fabric.top}_interface.lib"
        lines.append(f"read_liberty -corner {corner.name} {{{path}}}")
    lines.extend(
        [
            f"read_verilog {{{design}}}",
            f'if {{![link_design -no_black_boxes {top}]}} {{error "Link failed"}}',
            "set FABRIC_INSTANCE dut",
            f"source {{{root}/apply_corners.tcl}}",
            "set sources {" + " ".join(sorted(sources)) + "}",
        ]
    )
    observed = _ReadbackProbe.measure(Sta(project.sta, test), lines)
    if observed.keys() != expected.keys():
        raise ValueError(f"Unmatched minimum arcs: {list(observed.keys() ^ expected.keys())[:3]}")
    error = max((abs(observed[k] - v) for k, v in expected.items()), default=0.0)
    if error > 1e-5:
        raise ValueError(f"Minimum SDC mismatch {error} ns")
    (root / "reports" / "readback.txt").write_text(
        f"OpenSTA linked {len(corners)} views. Verified {len(expected)} minimum assignments.\n"
        f"Maximum readback error {error:.9f} ns. No max-delay overrides.\n"
    )
