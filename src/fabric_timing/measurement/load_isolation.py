"""Identify output loads that can change timing inside the measured boundary.

Clock insertion and input constraints have no output-load axis. A shared
driver on a measured path violates that assumption. Build the driver index
in OpenSTA so only a failing witness ever crosses the process boundary.
"""

from typing import ClassVar


class LoadIsolation:
    """Trace final output drivers, including net aliases across hierarchy."""

    # An input with a prescribed slew is independent of the output load.
    # Skip output-only nets as well so typical isolated designs can avoid
    # expanding the points of every capture path.
    drivers: ClassVar[str] = r"""
proc shared_output_drivers {ports} {
    set shared {}
    foreach port $ports {
        set it [[sta::find_pin $port] connected_pin_iterator]
        set drivers {}
        set internal 0
        while {[$it has_next]} {
            set pin [$it next]
            if {[$pin is_top_level_port]} {continue}
            if {[$pin is_driver]} {
                lappend drivers [get_full_name $pin]
            } else {
                set internal 1
            }
        }
        $it finish
        if {$internal} {
            foreach driver $drivers {dict set shared $driver $port}
        }
    }
    return $shared
}
"""
