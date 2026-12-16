"""Verify clock origins before reducing measurements to rising-edge Liberty arcs."""

from collections.abc import Mapping
from typing import ClassVar


class ClockChecks:
    """Check clock phase independently of optional pulse and insertion reports.

    The register query checks the active edge of the sequential cell. The
    path query also checks the physical clock pin, which must have the same
    polarity as its source for a rising arrival to represent insertion.
    """

    _script: ClassVar[str] = r"""
proc check_clock_edges {pin role root} {
    set name [get_full_name $pin]
    set vertex [lindex [$pin vertices] 0]
    foreach edge {rise fall} {
        foreach mode {min max} {
            set it [$vertex path_iterator $edge $mode]
            if {![$it has_next]} {error "Missing $mode $edge $role path at $name"}
            set path [$it next]
            set start [$path start_path]
            set origin [get_full_name [$start pin]]
            if {$root eq ""} {set root $origin}
            if {[$it has_next] || $origin ne $root} {
                error "Expected a unique $role path from $root to $name"
            }
            if {[$start edge] ne [$path edge]} {
                error "Inverted $role at $name from $root requires opposite-edge timing arcs"
            }
            $it finish
        }
    }
}

set falling [all_registers -fall_clock [all_clocks] -edge_triggered -clock_pins]
if {[llength $falling]} {
    set example [get_full_name [lindex $falling 0]]
    error "Falling-edge registers require falling-edge timing arcs, found $example"
}
set check_roots [dict size $register_roots]
foreach pin [all_registers -clock [all_clocks] -edge_triggered -clock_pins] {
    set root ""
    if {$check_roots} {
        set name [get_full_name $pin]
        set root [dict get $register_roots $name]
        dict unset register_roots $name
    }
    check_clock_edges $pin "register clock" $root
}
if {[dict size $register_roots]} {
    error "Missing register clock at [lindex [dict keys $register_roots] 0]"
}
dict for {port root} $forwarded_roots {
    check_clock_edges [sta::find_pin $port] "forwarded clock" $root
}
"""

    @classmethod
    def commands(
        cls, forwarded: Mapping[str, str], registers: Mapping[str, str] | None = None
    ) -> str:
        """Check sources and transitions once on a propagated sweep point.

        Parameters
        ----------
        forwarded : mapping
            Expected source port for each forwarded clock output.
        registers : mapping, optional
            Expected sources by full register clock pin in the sampled fixture.
            The structural provider discovers each source from the paths.

        Returns
        -------
        str
            Tcl to run after OpenSTA has propagated the design clocks.
        """
        outputs = " ".join(f"{pin} {root}" for pin, root in forwarded.items())
        sinks = " ".join(f"{pin} {root}" for pin, root in (registers or {}).items())
        return (
            f"\nset register_roots {{{sinks}}}\nset forwarded_roots {{{outputs}}}\n" + cls._script
        )
