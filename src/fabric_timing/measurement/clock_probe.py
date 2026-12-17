"""Query propagated pin arrivals and Liberty pulse checks in OpenSTA."""

import re
from typing import ClassVar


class _ClockProbe:
    """Pair the clock measurement program with the matching OpenSTA report pattern."""

    # Remove actual source edge arrival, including the 10 ns half-period
    # for the falling edge. OpenSTA's graph API returns seconds.
    setup: ClassVar[str] = r"""
set_cmd_units -time ns
set source [get_ports $port]
if {[llength $source] != 1} {error "Expected one clock port $port"}
create_clock -name probe -period 20 $source
set_input_transition $slew $source
set_propagated_clock [get_clocks probe]
"""

    script: ClassVar[str] = r"""
report_clock_latency -digits 9
set nodes [dict create]

proc insertion {vertex mode edge} {
    set it [$vertex path_iterator $edge $mode]
    if {![$it has_next]} {error "Unreachable $mode $edge clock edge"}
    set path [$it next]
    set start [$path start_path]
    if {[$it has_next] || [get_full_name [$start pin]] ne $::port} {
        error "Expected a unique propagated path from $::port"
    }
    foreach pin [$path pins] {dict set ::nodes [get_full_name $pin] 1}
    set data [list [$start edge] [expr {([$path arrival] - [$start arrival]) * 1e9}]]
    $it finish
    return $data
}

set pins {}
foreach pin [all_registers -clock probe -clock_pins -edge_triggered] {
    # all_registers can return every clock pin of a multi-clock cell when
    # only one pin carries this probe. Add child pins by domain below.
    set name [get_full_name $pin]
    if {![dict exists $child_clock_pins $name]} {dict set pins $name $pin}
}
dict for {name info} $macro_clocks {
    lassign $info pin through endpoint
    if {!$endpoint || ![llength [get_property $pin clocks]]} {continue}
    dict set pins $name $pin
    if {$through} {puts "FORWARDING $name"}
    set vertex [lindex [$pin vertices] 0]
    puts "CHILD $name [expr {[$vertex slew rise min]*1e9}] [expr {[$vertex slew fall min]*1e9}]"
}
if {![dict size $pins]} {error "No edge-triggered registers on $port"}
puts "COUNT [dict size $pins]"
dict for {name pin} $pins {
    set vertex [lindex [$pin vertices] 0]
    set fields [list FF $name]
    # Use the same evaluated clock-pin check as report_check_types. The
    # opening edge identifies the pulse polarity. No Liberty re-interpolation.
    if {$check_width} {
        set widths [dict create]
        foreach edge [get_timing_edges -from $pin -to $pin] {
            if {[$edge role] ne "width"} {continue}
            foreach arc [$edge timing_arcs] {
                set rf [$arc from_edge_name]
                if {[$edge cond] ne "" || [dict exists $widths $rf]} {
                    error "Ambiguous pulse check at $name"
                }
                set pair [$edge arc_delays $arc]
                if {[llength $pair] != 2} {error "Expected one PVT per run"}
                dict set widths $rf [expr {[lindex $pair 1] * 1e9}]
            }
        }
    } else {
        set widths [dict create rise - fall -]
    }
    foreach rf {rise fall} {
        if {![dict exists $widths $rf]} {error "Missing $rf pulse check at $name"}
        lappend fields [dict get $widths $rf] [expr {[$vertex slew $rf max] * 1e9}]
        foreach mode {min max} {
            lappend fields {*}[insertion $vertex $mode $rf]
        }
    }
    puts [join $fields "\t"]
}
# A forwarded output may branch off beyond the last internal sink. Trace
# its drivers for SPEF coverage without treating the port as a register.
foreach name $clock_outputs {
    set vertex [lindex [[sta::find_pin $name] vertices] 0]
    foreach rf {rise fall} {
        foreach mode {min max} {insertion $vertex $mode $rf}
    }
}
foreach node [dict keys $nodes] {puts "NODE $node"}
if {$check_width} {
    set count [expr {[llength [all_registers -clock probe -clock_pins]] + [dict size $macro_clocks]}]
    report_check_types -min_pulse_width -max_count [expr {2 * $count}] -digits 9 -no_line_splits
}
puts PULSE_DONE
"""

    check: ClassVar[re.Pattern[str]] = re.compile(
        r"^(.+?) \((high|low)\)\s+(\S+)\s+(\S+)\s+(\S+)\s+\((?:MET|VIOLATED)\)$", re.MULTILINE
    )
