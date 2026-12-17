"""Query the linked ports and measure one structural timing grid point.

A separate virtual clock supplies the external data reference. Propagated
clocks determine the actual launch and capture domains for each active pin.
"""

import re
from dataclasses import dataclass
from typing import ClassVar, TypeAlias

from fabric_timing.configuration.settings import Fabric
from fabric_timing.measurement.clock_checks import ClockChecks
from fabric_timing.measurement.context import Context

GridPoint: TypeAlias = tuple[int, int, float, float, float]
# (port, source clock, edge, analysis mode) -> (timing, transition), in ns.
Sample: TypeAlias = dict[tuple[str, str, str, str], tuple[float, float]]


@dataclass(frozen=True)
class BoundaryProbe:
    """Share one linked-design recipe across independent OpenSTA processes.

    Parameters
    ----------
    context : Context
        Measurement settings for one PVT corner.
    commands : str
        Tcl preamble with design inputs, fixed cases and grouped ports.
    """

    context: Context
    commands: str

    inventory: ClassVar[str] = r"""
foreach port [get_ports *] {
    set name [get_full_name $port]
    set direction [get_property $port direction]
    set cap 0
    if {$direction eq "input"} {
        set net [get_nets -quiet $name]
        if {[llength $net] != 1} {error "Cannot resolve port net $name"}
        set cap [expr {1e12 * [$net capacitance [sta::cmd_scene] max]}]
    }
    puts "PORT $name $direction $cap"
}
"""

    # Constrain data to an independent reference so no search picks up an
    # unrelated internal launch clock. The reference has zero source latency.
    stimulus: ClassVar[str] = r"""
create_clock -name reference -period $period
set n 0
foreach name $sources {
    set root [get_ports $name]
    create_clock -name c$n -period $period $root
    set_input_transition $clock_slew $root
    set_propagated_clock [get_clocks c$n]
    incr n
}
if {[llength $inputs]} {
    set_input_delay 0 -clock reference [get_ports $inputs]
    set_input_transition $data_slew [get_ports $inputs]
}
if {[llength $outputs]} {set_output_delay 0 -clock reference [get_ports $outputs]}
if {[llength $outputs] || [llength $forwarded]} {
    set_load $load [get_ports [concat $outputs $forwarded]]
}
"""

    sweep: ClassVar[str] = r"""
if {!$feedthroughs && [llength $inputs] && [llength $outputs]} {
    set feed [find_timing_paths -from [get_ports $inputs] -to [get_ports $outputs] -path_delay max]
    if {[llength $feed]} {error "Combinational I/O feedthrough requires enabling feedthroughs"}
}
set n 0
foreach clock $sources {
    set root [get_clocks c$n]
    foreach name $inputs {
        set reset [dict exists $resets $name]
        foreach edge {rise fall} {
            foreach mode {min max} {
                set paths [find_timing_paths -$edge\_from [get_ports $name] -to $root -path_delay $mode]
                if {![llength $paths]} {continue}
                # Async and ordinary checks are different OpenSTA path groups.
                # A mixed-use port can return a worst path in each group.
                foreach candidate $paths {
                    set role [$candidate check_role]
                    if {$reset} {
                        set expected [expr {$mode eq "max" ? "recovery" : "removal"}]
                        if {$role ne $expected} {
                            error "Reset $name has $role on $clock, expected $expected"
                        }
                        if {$edge ne [dict get $resets $name]} {
                            error "Reset $name deasserts on $edge for $clock"
                        }
                        if {[[$candidate target_clk_edge] transition] ne "^"} {
                            error "Falling-edge reset check on $name for $clock"
                        }
                    } elseif {$role in {recovery removal}} {
                        error "Declare $name as an asynchronous reset with $edge deassertion"
                    }
                }
                set path [lindex $paths 0]
                set value [expr {($mode eq "max" ? $period : 0) - [get_property $path slack]}]
                puts "TIMING $name $clock $edge $mode $value 0"
            }
        }
    }
    incr n
}
# The port slew at an output with both registered and combinational paths
# includes every source. Use the zero-slew reference on unrelated inputs
# so each load column can measure the clock contribution independently.
if {$feedthroughs && [llength $inputs]} {
    set_input_transition 0 [get_ports $inputs]
}
set n 0
foreach clock $sources {
    set root [get_clocks c$n]
    foreach name $outputs {
        set port [get_ports $name]
        foreach edge {rise fall} {
            foreach mode {min max} {
                set paths [find_timing_paths -from $root -to $port -path_delay $mode\_$edge]
                if {![llength $paths]} {continue}
                set last [lindex [get_property [lindex $paths 0] points] end]
                set delay [get_property $last arrival]
                set slew [get_property $port slew_max_$edge]
                puts "TIMING $name $clock $edge $mode $delay $slew"
            }
        }
    }
    incr n
}
foreach name $forwarded {
    foreach mode {min max} {
        foreach edge {rise fall} {
            puts "FORWARD $name $edge $mode"
            report_path -$mode -format full_clock_expanded -fields {slew input_pin} -digits 9 [get_ports $name] $edge
        }
    }
}
"""

    def setup(self, clock: float, data: float, load: float) -> str:
        """Build one fresh linked timing session with consistent I/O conditions.

        Parameters
        ----------
        clock, data : float
            Input transitions in ns.
        load : float
            External output capacitance in pF.

        Returns
        -------
        str
            Tcl shared by the independent registered and combinational sweeps.
        """
        return (
            self.commands
            + f"set clock_slew {clock}\nset data_slew {data}\nset load {load}\n"
            + self.stimulus
        )

    def measure(self, point: GridPoint) -> Sample:
        """Run one independent measurement for the thread pool.

        Parameters
        ----------
        point : tuple
            Two grid indices, clock and data slew in ns and load in pF.

        Returns
        -------
        dict
            Delay and transition pairs indexed by path and analysis mode.
        """
        i, j, clock, data, load = point
        project = self.context.project
        commands = self.setup(clock, data, load) + self.sweep
        # Topology is shared by the grid. Force clock propagation before
        # tracing the start edge even for a design without active data paths.
        if i == j == 0:
            commands += "report_clock_latency\n" + ClockChecks.commands(
                project.fabric.forwarded, macros=tuple(self.context.corner.macros)
            )
        sample = self.context.sta.run(commands)
        return self._parse(sample, project.fabric, project.period_ns)

    @staticmethod
    def _parse(raw: str, fabric: Fabric, period: float) -> Sample:
        """Convert data and forwarded-clock reports to delays relative to the source.

        Parameters
        ----------
        raw : str
            One completed sweep log.
        fabric : Fabric
            Design specifying the source of each forwarded clock.
        period : float
            Reference period in ns. Its half-period offsets falling clock edges.

        Returns
        -------
        dict
            Timing and transition in ns keyed by pin, clock, edge and min/max mode.
        """
        result: Sample = {}
        # A literal prefix skips the expanded path bodies between markers.
        # No link diagnostics are required before the first timing result.
        if raw.startswith("TIMING "):
            raw = "\n" + raw
        pattern = r"\nTIMING (\S+) (\S+) (\w+) (\w+) (\S+) (\S+)$"
        for pin, clock, edge, mode, value, slew in re.findall(pattern, raw, re.MULTILINE):
            result[pin, clock, edge, mode] = float(value), float(slew)
        for block in raw.split("\nFORWARD ")[1:]:
            lines = block.splitlines()
            pin, edge, mode = lines[0].split()
            # Only output rows can match. Avoid retrying the column pattern
            # at every character of separator lines and hierarchical names.
            match = None
            for line in lines:
                if " (out)" in line:
                    match = re.search(r"(\S+) +\S+ +(\S+) ([\^v]) (\S+) \(out\)", line)
                    if match:
                        break
            if not match or match[4] != pin or match[3] != ("^" if edge == "rise" else "v"):
                raise ValueError(f"Missing positive-unate forwarded clock at {pin}")
            clock = fabric.forwarded[pin]
            if f"{match[3]} {clock} (in)" not in block:
                raise ValueError(f"Forwarded clock {pin} has the wrong source or edge")
            delay = float(match[2]) - (period / 2 if edge == "fall" else 0)
            result[pin, clock, edge, mode] = delay, float(match[1])
        return result
