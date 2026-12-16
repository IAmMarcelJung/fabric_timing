"""Generate a read-only OpenSTA check for clock arrival at internal sinks.

The parent supplies each macro pin's clock waveform, arrival and slew. The
release supplies the measured insertion envelope as a function of slew.
Keep unlike clocks, edges and process corners separate.
"""

from typing import ClassVar

from fabric_timing.configuration.settings import Corner, Project
from fabric_timing.domain.interface import Model, Polarity
from fabric_timing.export.sdc import TclScope


class ClockReport:
    """Combine measured insertion tables with a linked, propagated parent clock."""

    # The pin path iterator is shared by OpenSTA 2.7 and 3.1. It exposes
    # seconds. Subtract the ideal edge time, including non-50% fall offsets.
    script: ClassVar[str] = r"""    if {[llength $names] != 1} {
        error "Use one active STA corner per clock report"
    }
    if {[info exists ::FABRIC_MAX_SPREAD_NS] &&
        (![string is double -strict $::FABRIC_MAX_SPREAD_NS] ||
        !($::FABRIC_MAX_SPREAD_NS >= 0 && $::FABRIC_MAX_SPREAD_NS < Inf))} {
        error "FABRIC_MAX_SPREAD_NS must be a nonnegative finite number"
    }
    ::sta::find_timing_cmd 0
    set windows {}
    set records {}
    foreach {port table} $tables {
        set pin [get_pins -quiet $path/$port]
        if {[llength $pin] != 1} {error "Expected one clock input $inst/$port"}
        set clocks [get_property $pin clocks]
        if {[llength $clocks] != 1} {error "Expected one clock at $inst/$port"}
        set clock [lindex $clocks 0]
        if {![get_property $clock is_propagated]} {error "Propagate [get_name $clock] first"}
        set name [get_name $clock]
        set vertex [lindex [$pin vertices] 0]
        foreach {edge symbol} {rise ^ fall v} {
            foreach mode {min max} {
                set paths [$vertex path_iterator $edge $mode]
                try {
                    if {![$paths has_next]} {error "No $mode $edge path to $inst/$port"}
                    set endpoint [$paths next]
                    if {[$paths has_next] || [[$endpoint start_path] edge] ne $symbol} {
                        error "Ambiguous or inverted $edge clock path to $inst/$port"
                    }
                    set external [expr {([$endpoint arrival] - [$clock time $edge]) * 1e9}]
                } finally {
                    $paths finish
                }
                set slew [expr {[$vertex slew $edge $mode] * 1e9}]
                if {$slew < 0 || $slew > [lindex $axis end] + 1e-6} {
                    error "Clock slew $slew ns outside the measured grid at $inst/$port"
                }
                if {$slew > $limit + 1e-6} {
                    puts stderr "Clock transition exceeds $limit ns at $inst/$port ($mode $edge)"
                }
                # Find the adjacent slew samples. Bound floating point noise at the last knot.
                set hi 1
                while {$hi < [llength $axis]-1 && [lindex $axis $hi] < $slew} {incr hi}
                set lo [expr {$hi-1}]
                set x [lindex $axis $lo]
                set weight [expr {min(1.0, ($slew-$x) / ([lindex $axis $hi]-$x))}]
                set values [dict get $table $mode $edge]
                set internal [expr {(1-$weight)*[lindex $values $lo] + $weight*[lindex $values $hi]}]
                set total [expr {$external+$internal}]
                dict lappend windows [list $name $edge $mode] $total
                lappend records [list CLOCK_PIN $single $inst $name $port $edge $mode \
                    $slew $external $internal $total]
            }
        }
    }
    puts "# CLOCK_PIN view instance clock pin edge bound slew_ns external_ns internal_ns total_ns"
    foreach record $records {puts $record}
    puts "# CLOCK_SPREAD view instance clock edge earliest_ns latest_ns spread_ns"
    set failed 0
    dict for {key arrivals} $windows {
        lassign $key name edge mode
        if {$mode ne "min"} {continue}
        set first [tcl::mathfunc::min {*}$arrivals]
        set last [tcl::mathfunc::max {*}[dict get $windows [list $name $edge max]]]
        set span [expr {$last-$first}]
        puts [list CLOCK_SPREAD $single $inst $name $edge $first $last $span]
        if {[info exists ::FABRIC_MAX_SPREAD_NS] && $span > $::FABRIC_MAX_SPREAD_NS} {
            set failed 1
        }
    }
    if {$failed} {error "Clock spread exceeds $::FABRIC_MAX_SPREAD_NS ns for $inst"}
"""

    @classmethod
    def render(cls, project: Project, model: Model, corner: Corner) -> str:
        """Write a standalone Tcl diagnostic that changes no timing constraints.

        Parameters
        ----------
        project : Project
            Source of clock inputs, transition limit and corner aliases.
        model : Model
            Validated clock insertion tables from this corner.
        corner : Corner
            Only this library view may be active when sourcing the script.

        Returns
        -------
        str
            Tcl script using the same instance and view selection as the SDC.
        """
        axis = " ".join(f"{value:.9f}" for value in model.grid.clock)
        lines = [
            TclScope.instance.replace("@CELL@", model.name),
            f"    set axis {{{axis}}}",
            f"    set limit {project.max_transition_ns}",
            "    set tables {",
        ]
        for name in project.fabric.clocks:
            tree = model.pins[name].tree
            if tree is None:
                raise ValueError(f"No clock insertion data at {name}")
            lines.append(f"        {name} {{")
            for mode in ("min", "max"):
                lines.append(f"            {mode} {{")
                for edge in Polarity.names:
                    values = " ".join(f"{value:.9f}" for value in tree[mode][edge])
                    lines.append(f"                {edge} {{{values}}}")
                lines.append("            }")
            lines.append("        }")
        lines.extend(["    }", cls.script])
        return TclScope.wrap(project, "\n".join(lines), corner.name)
