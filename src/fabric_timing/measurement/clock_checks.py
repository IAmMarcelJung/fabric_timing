"""Verify clock origins before reducing measurements to rising-edge Liberty arcs."""

from collections.abc import Mapping
from typing import ClassVar

from fabric_timing.measurement.load_isolation import LoadIsolation


class ClockChecks:
    """Check clock phase independently of optional pulse and insertion reports.

    The register query checks the active edge of the sequential cell. The
    path query also checks the physical clock pin, which must have the same
    polarity as its source for a rising arrival to represent insertion.
    """

    # A clock with only capture arcs is absent from all_registers. Discover
    # it through the child cell instead. Distinguish a pure clock buffer from
    # a child that also has sinks behind the forwarding input.
    _children: ClassVar[str] = r"""
::sta::find_timing_cmd 0
foreach instance $macro_instances {
    set pattern [regsub -all {[][\\*?]} $instance {\\&}]
    set cell [get_cells -quiet $pattern]
    if {[llength $cell] != 1} {error "Expected a child at $instance"}
    set lib [sta::find_liberty_cell [get_property $cell ref_name]]
    set endpoints {}
    set forwards {}
    set widths {}
    set falling {}
    foreach group [$lib timing_arc_sets] {
        set role [$group role]
        if {$role in {"min clock tree path" "max clock tree path"}} {
            dict set endpoints [[$group to] name] 1
        } elseif {[$group from] ne "NULL"} {
            set key [[$group from] name]
            if {$role eq "combinational"} {
                dict set forwards $key 1
            } elseif {$role eq "width"} {
                # Pulse limits may also occur on asynchronous reset inputs.
                dict set widths $key 1
            } elseif {$role in {"Reg Clk to Q" setup hold recovery removal}} {
                dict set endpoints $key 1
                foreach arc [$group timing_arcs] {
                    if {[$arc from_edge_name] eq "fall"} {dict set falling $key 1}
                }
            }
        }
    }
    foreach pin [get_pins -of_objects $cell] {
        if {[get_property $pin direction] ne "input"} {continue}
        set key [$pin port_name]
        set endpoint [dict exists $endpoints $key]
        if {!$endpoint && ![get_property $pin is_clock]} {continue}
        set name [get_full_name $pin]
        dict set child_clock_pins $name 1
        if {[$pin net] eq "NULL" || [sta::pin_sim_logic_value $pin] in {0 1}} {continue}
        if {[dict exists $falling $key]} {
            error "Falling-edge child clock requires falling-edge timing arcs, found $name"
        }
        set through [dict exists $forwards $key]
        set sink [expr {$endpoint || [dict exists $widths $key] || !$through}]
        dict set macro_clocks $name [list $pin $through $sink]
    }
}
"""

    @classmethod
    def macro_pins(cls, macros: tuple[str, ...]) -> str:
        """Find connected child clock pins and their roles after propagation.

        Parameters
        ----------
        macros : tuple of str
            Validated literal child instance paths.

        Returns
        -------
        str
            Tcl defining a dictionary of pins, forwarding flags and sink flags.
        """
        code = "\nset macro_clocks {}\nset child_clock_pins {}\n"
        if macros:
            code += f"set macro_instances {{{' '.join(macros)}}}\n" + cls._children
        return code

    _script: ClassVar[str] = r"""
set clock_output_drivers [shared_output_drivers [dict keys $forwarded_roots]]
proc check_clock_edges {pin role root sink} {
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
            if {$sink && [dict size $::clock_output_drivers]} {
                foreach point [$path pins] {
                    set driver [get_full_name $point]
                    if {[dict exists $::clock_output_drivers $driver]} {
                        set port [dict get $::clock_output_drivers $driver]
                        error "Forwarded clock $port shares driver $driver with sink $name. Add a dedicated output buffer to isolate the external load."
                    }
                }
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
dict for {name info} $macro_clocks {
    set pin [lindex $info 0]
    if {[llength [get_property $pin clocks]] != 1} {
        error "Expected one active source for child clock $name"
    }
    check_clock_edges $pin "child clock" "" [lindex $info 2]
}
foreach pin [all_registers -clock [all_clocks] -edge_triggered -clock_pins] {
    if {[dict exists $child_clock_pins [get_full_name $pin]]} {continue}
    set root ""
    if {$check_roots} {
        set name [get_full_name $pin]
        set root [dict get $register_roots $name]
        dict unset register_roots $name
    }
    check_clock_edges $pin "register clock" $root 1
}
if {[dict size $register_roots]} {
    error "Missing register clock at [lindex [dict keys $register_roots] 0]"
}
dict for {port root} $forwarded_roots {
    check_clock_edges [sta::find_pin $port] "forwarded clock" $root 0
}
"""

    @classmethod
    def commands(
        cls,
        forwarded: Mapping[str, str],
        registers: Mapping[str, str] | None = None,
        *,
        macros: tuple[str, ...] = (),
    ) -> str:
        """Check sources and transitions once on a propagated sweep point.

        Parameters
        ----------
        forwarded : mapping
            Expected source port for each forwarded clock output.
        registers : mapping, optional
            Expected sources by full register clock pin in the sampled fixture.
            The structural provider discovers each source from the paths.
        macros : tuple of str, optional
            Child instances whose connected clock inputs must also be checked.

        Returns
        -------
        str
            Tcl to run after OpenSTA has propagated the design clocks.
        """
        outputs = " ".join(f"{pin} {root}" for pin, root in forwarded.items())
        sinks = " ".join(f"{pin} {root}" for pin, root in (registers or {}).items())
        return (
            f"\nset register_roots {{{sinks}}}\nset forwarded_roots {{{outputs}}}\n"
            + cls.macro_pins(macros)
            + LoadIsolation.drivers
            + cls._script
        )
