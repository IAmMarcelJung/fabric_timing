"""Direct end-to-end fixed pin and clock measurements on a reduced structural design."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TypeAlias

from fabric_timing.configuration.settings import Corner
from fabric_timing.measurement.clock_checks import ClockChecks
from fabric_timing.measurement.opensta import Sta, unannotated
from fabric_timing.programmable.minimum_search import RegisterClocks
from fabric_timing.programmable.route_circuit import RouteCircuit

DataSamples: TypeAlias = dict[str, dict[str, float]]
ForwardedClocks: TypeAlias = dict[str, dict[str, list[float]]]


@dataclass
class Sample:
    """One deterministic point on the fixed-boundary sweep grid.

    Attributes
    ----------
    registers : RegisterClocks
        Paired physical arrival times and slew values by register, in ns.
    data : DataSamples
        Setup and hold for inputs, delay and slew for outputs, in ns.
    clocks : ForwardedClocks
        Arrival and slew in ns by forwarded port, mode and polarity.
    """

    registers: RegisterClocks
    data: DataSamples
    clocks: ForwardedClocks


def forwarded(text: str, period: float) -> ForwardedClocks:
    """Extract clock insertion delay relative to each edge's launch time.

    Parameters
    ----------
    text : str
        OpenSTA report with clock markers and full expanded clock paths.
    period : float
        Period in ns. The falling edge starts half a period after the rise.

    Returns
    -------
    ForwardedClocks
        Mode and polarity specific delay and slew pairs, in ns.
    """
    clocks: ForwardedClocks = {}
    # A literal line prefix lets the regex engine skip unrelated path bodies.
    # Also accept a standalone clock report with a marker on its first line.
    if text.startswith("CLOCK "):
        text = "\n" + text
    for m in re.finditer(r"\nCLOCK (\S+) (min|max) (rise|fall)\n(.*? \(out\))", text, re.S):
        p, mm, edge, body = m.groups()
        slew, _, arrival, transition, pin, _ = body.rsplit("\n", 1)[-1].split()
        if p != pin or transition != ("^" if edge == "rise" else "v"):
            raise ValueError(f"Expected a non-inverting clock path to {p}")
        clocks.setdefault(p, {})[mm + "_" + edge] = [
            float(arrival) - (period / 2 if edge == "fall" else 0),
            float(slew),
        ]
    return clocks


def clock_queries(names: Iterable[str]) -> str:
    """Request both polarities and timing modes for each clock output.

    Parameters
    ----------
    names : Iterable[str]
        Forwarded clock port names.

    Returns
    -------
    str
        Tcl that tags each expanded path for the report parser.
    """
    return (
        "foreach name {"
        + " ".join(names)
        + "} "
        + r"""{
        foreach mode {min max} {
            foreach edge {rise fall} {
                puts "CLOCK $name $mode $edge"
                report_path -$mode -format full_clock_expanded -fields {slew input_pin} -digits 9 [get_ports $name] $edge
            }
        }
    }
    """
    )


class Boundary:
    """Measure direct interfaces and the propagated physical clock tree.

    Notes
    -----
    Each measurement uses a fresh linked design. Querying the source and
    endpoint together prevents an unrelated path from replacing the expected
    direct interface in a worst-path report.
    """

    sta: Sta
    build: RouteCircuit
    period: float
    link: str
    queries: str

    def __init__(self, build: RouteCircuit, sta: Sta, corner: Corner, period: float) -> None:
        """Prepare the common Tcl queries reused by every sweep point.

        Parameters
        ----------
        build : RouteCircuit
            Physical design and verified pin-to-register relationships.
        sta : Sta
            OpenSTA runner in the fixture directory.
        corner : Corner
            Cell library selection.
        period : float
            Reference period for the clock roots in ns.
        """
        self.sta = sta
        self.build = build
        self.period = period
        self.link = sta.link(
            corner.libraries, sta.work / "boundary.v", "boundary", sta.work / "boundary.spef"
        )
        self.roots = sorted(set(build.register_clocks.values()) | set(build.forwarded.values()))
        self.inputs = [p for p in build.direct if build.data[p] == "input"]
        reg = build.register
        direct = "\n".join(f"{p} {ff} {build.data[p]}" for p, ff in build.direct.items())
        delays = []
        # Direct wires are constrained against their own register's clock.
        for port, ff in build.direct.items():
            kind = build.data[port]
            root = build.register_clocks[ff]
            delays.append(f"set_{kind}_delay -clock {{{root}}} 0 [get_ports {{{port}}}]")
        self.queries = (
            f"set data_pin {reg.data}\nset output_pin {reg.output}\n"
            + "set_propagated_clock [all_clocks]\n"
            + "\n".join(delays)
            + f"""
        report_clock_latency -digits 9
        foreach pin [get_pins */{reg.clock}] {{
            puts "FF [get_full_name $pin] [get_property $pin arrival_min_rise] [get_property $pin arrival_max_rise] [get_property $pin slew_min_rise] [get_property $pin slew_max_rise]"
        }}
        """
            + clock_queries(build.forwarded)
            + "foreach {name reg dir} {\n"
            + direct
            + r"""
        } {
            if {$dir eq "input"} {
                set target [get_pins $reg/$data_pin]
            } else {
                set target [get_ports $name]
            }
            foreach mm {min_rise min_fall max_rise max_fall} {
                set paths [find_timing_paths -to $target -path_delay $mm -group_path_count 1]
                if {[llength $paths] != 1} {error "missing $name $mm"}
                set pe [lindex $paths 0]
                set src [get_full_name [get_property $pe startpoint]]
                if {$dir eq "input"} {
                    if {$src ne $name} {error "wrong source $name $src"}
                    puts "DATA $name $mm [get_property $pe slack]"
                } else {
                    if {$src ne "$reg/$output_pin"} {error "wrong launch $reg $src"}
                    puts "DATA $name $mm [get_property [lindex [get_property $pe points] end] arrival]"
                    if {$mm in {max_rise max_fall}} {
                        report_checks -to $target -path_delay $mm -group_path_count 1 -digits 9 -fields {slew} -no_line_splits
                    }
                }
            }
        }
        """
        )

    def measure(
        self, clock: float, data_slew: float, load: float, *, check_clocks: bool = True
    ) -> Sample:
        """Run one boundary point and check the measured path inventory.

        Parameters
        ----------
        clock, data_slew : float
            Input clock and input data transitions in ns.
        load : float
            External output capacitance in pF.
        check_clocks : bool, optional
            Trace the source transition at every clock sink. One grid point
            per corner suffices because the netlist and constraints are fixed.

        Returns
        -------
        Sample
            Clock and direct interface samples for this grid point.
        """
        commands = [self.link]
        for root in self.roots:
            commands.extend(
                [
                    f"create_clock -name {{{root}}} -period {self.period} [get_ports {{{root}}}]",
                    f"set_input_transition {clock} [get_ports {{{root}}}]",
                ]
            )
        if self.inputs:
            commands.append(
                f"set_input_transition {data_slew} [get_ports {{{' '.join(self.inputs)}}}]"
            )
        if self.build.forwarded or any(self.build.data[p] == "output" for p in self.build.direct):
            commands.append(f"set_load {load} [all_outputs]")
        commands.append(self.queries)
        if check_clocks:
            register_roots = {
                f"{name}/{self.build.register.clock}": root
                for name, root in self.build.register_clocks.items()
            }
            commands.append(ClockChecks.commands(self.build.forwarded, register_roots))
        report = self.sta.run("\n".join(commands))
        # A load-only clock buffer or a cut register can have an open
        # output. Every output actually wired into the fixture still needs RC.
        for driver in sorted(unannotated(report)):
            inst, _, pin = driver.rpartition("/")
            if inst in self.build.cells:
                cell, pins = self.build.cells[inst]
                role = self.build.meta[cell].get(pin)
                if role and role[0] == "output" and pins.get(pin) not in self.build.selected:
                    continue
            raise ValueError(f"Unannotated retained driver: {driver}")
        # Match literal row prefixes instead of trying a multiline anchor at
        # each character of the expanded path reports. The annotation header
        # normally comes first, but a marker in column one is also valid.
        if report.startswith(("FF ", "DATA ")):
            report = "\n" + report
        reg = self.build.register
        registers: RegisterClocks = {
            name: (float(early), float(late), float(early_slew), float(late_slew))
            for name, early, late, early_slew, late_slew in re.findall(
                rf"\nFF (\S+)/{re.escape(reg.clock)} (\S+) (\S+) (\S+) (\S+)$", report, re.MULTILINE
            )
        }
        clocks = forwarded(report, self.period)
        if set(self.build.ffs) != registers.keys() or any(
            not 0 <= early <= late < self.period for early, late, *_ in registers.values()
        ):
            raise ValueError("Missing or invalid register clocks")
        if set(self.build.forwarded) != clocks.keys() or any(len(v) != 4 for v in clocks.values()):
            raise ValueError("Incomplete forwarded clocks")
        data: DataSamples = {}
        for port, mode, value in re.findall(r"\nDATA (\S+) (\w+) (\S+)$", report, re.MULTILINE):
            quantity = float(value)
            # With zero I/O delay, setup slack includes one period. Hold uses zero.
            if self.build.data[port] == "input":
                quantity = (self.period if mode.startswith("max") else 0.0) - quantity
            data.setdefault(port, {})[mode] = quantity
        # Read only output rows. Splitting every clock and data path into
        # Python strings costs much more than locating these sparse suffixes.
        for marker in re.finditer(r" \(out\)$", report, re.MULTILINE):
            start = report.rfind("\n", 0, marker.start()) + 1
            slew, _, _, edge, pin, _ = report[start : marker.end()].split()
            if pin in data:
                data[pin]["slew_" + ("rise" if edge == "^" else "fall")] = float(slew)
        if data.keys() != self.build.direct.keys() or any(
            len(quantity) != (4 if self.build.data[port] == "input" else 6)
            for port, quantity in data.items()
        ):
            raise ValueError("Missing timing, transition or delay")
        return Sample(registers, data, clocks)
