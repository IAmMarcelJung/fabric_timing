"""Direct end-to-end fixed pin and clock measurements on a stitched OWAS design."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TypeAlias

from examples.owas.b907341 import B907341
from examples.owas.source import OwasBuild
from fabric_timing.configuration.settings import Corner
from fabric_timing.measurement.opensta import Sta, unannotated

# Per register in ns: early and late rise arrival, early and late rise slew.
RegisterTimes: TypeAlias = tuple[float, float, float, float]
RegisterClocks: TypeAlias = dict[str, RegisterTimes]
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
    for m in re.finditer(r"^CLOCK (\S+) (min|max) (rise|fall)\n(.*? \(out\))", text, re.M | re.S):
        p, mm, edge, body = m.groups()
        slew, _, arrival, transition, pin, _ = body.splitlines()[-1].split()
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
    build: OwasBuild
    period: float
    link: str
    queries: str

    def __init__(self, build: OwasBuild, sta: Sta, corner: Corner, period: float) -> None:
        """Prepare the common Tcl queries reused by every sweep point.

        Parameters
        ----------
        build : OwasBuild
            Physical design and verified pin-to-register relationships.
        sta : Sta
            OpenSTA runner in the fixture directory.
        corner : Corner
            Cell library selection.
        period : float
            UserCLK period in ns.
        """
        self.sta = sta
        self.build = build
        self.period = period
        self.link = sta.link(
            corner.libraries, sta.work / "boundary.v", "boundary", sta.work / "boundary.spef"
        )
        outputs = " ".join(k for k in build.direct if build.data[k] == "output")
        direct = "\n".join(f"{p} {ff} {build.data[p]}" for p, ff in build.direct.items())
        self.queries = (
            f"""
        set_propagated_clock [all_clocks]
        set_input_delay -clock {B907341.clock} 0 $data_i
        set_output_delay -clock {B907341.clock} 0 [get_ports {{{outputs}}}]
        report_clock_latency -digits 9
        foreach pin [get_pins */CLK] {{
            puts "FF [get_full_name $pin] [get_property $pin arrival_min_rise] [get_property $pin arrival_max_rise] [get_property $pin slew_min_rise] [get_property $pin slew_max_rise]"
        }}
        """
            + clock_queries(build.clocks)
            + "foreach {name reg dir} {\n"
            + direct
            + r"""
        } {
            if {$dir eq "input"} {
                set target [get_pins $reg/D]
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
                    if {$src ne "$reg/Q"} {error "wrong launch $reg $src"}
                    puts "DATA $name $mm [get_property [lindex [get_property $pe points] end] arrival]"
                    if {$mm in {max_rise max_fall}} {
                        report_checks -to $target -path_delay $mm -group_path_count 1 -digits 9 -fields {slew} -no_line_splits
                    }
                }
            }
        }
        """
        )

    def measure(self, clock: float, data_slew: float, load: float) -> Sample:
        """Run one boundary point and check the measured path inventory.

        Parameters
        ----------
        clock, data_slew : float
            Input clock and input data transitions in ns.
        load : float
            External output capacitance in pF.

        Returns
        -------
        Sample
            Clock and direct interface samples for this grid point.
        """
        report = self.sta.run(
            self.link
            + f"""
        create_clock -name {B907341.clock} -period {self.period} [get_ports {B907341.clock}]
        set_input_transition {clock} [get_ports {B907341.clock}]
        set data_i [get_ports {B907341.data_prefix}* -filter {{direction == input}}]
        set_input_transition {data_slew} $data_i
        set_load {load} [all_outputs]
        """
            + self.queries
        )
        # Only outputs deliberately disconnected in this reduced netlist lack RC.
        unused = unannotated(report)
        allowed = {
            ff + "/Q"
            for ff in self.build.registers
            if self.build.ffs[ff]["Q"] not in self.build.selected
        }
        if unused != allowed:
            raise ValueError(f"Unannotated retained drivers: {sorted(unused - allowed)[:4]}")
        registers: RegisterClocks = {
            name: (float(early), float(late), float(early_slew), float(late_slew))
            for name, early, late, early_slew, late_slew in re.findall(
                r"^FF (\w+)/CLK (\S+) (\S+) (\S+) (\S+)$", report, re.MULTILINE
            )
        }
        clocks = forwarded(report, self.period)
        if set(self.build.registers) != registers.keys() or any(
            not 0 < early <= late < self.period for early, late, *_ in registers.values()
        ):
            raise ValueError("Missing or invalid register clocks")
        if set(self.build.clocks) != clocks.keys() or any(len(v) != 4 for v in clocks.values()):
            raise ValueError("Incomplete forwarded clocks")
        data: DataSamples = {}
        for port, mode, value in re.findall(r"^DATA (\w+) (\w+) (\S+)$", report, re.MULTILINE):
            quantity = float(value)
            # With zero I/O delay, setup slack includes one period. Hold uses zero.
            if self.build.data[port] == "input":
                quantity = (self.period if mode.startswith("max") else 0.0) - quantity
            data.setdefault(port, {})[mode] = quantity
        for line in report.splitlines():
            if line.endswith(" (out)"):
                slew, _, _, edge, pin, _ = line.split()
                if pin in data:
                    data[pin]["slew_" + ("rise" if edge == "^" else "fall")] = float(slew)
        if data.keys() != self.build.direct.keys() or any(
            len(quantity) != (4 if self.build.data[port] == "input" else 6)
            for port, quantity in data.items()
        ):
            raise ValueError("Missing timing, transition or delay")
        return Sample(registers, data, clocks)
