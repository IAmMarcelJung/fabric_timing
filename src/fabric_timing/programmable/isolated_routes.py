"""Fresh-link OpenSTA timing for each isolated programmable path and polarity."""

import re
from typing import ClassVar, TypeAlias

from fabric_timing.configuration.settings import Corner
from fabric_timing.domain.interface import Polarity
from fabric_timing.measurement.opensta import Sta, unannotated
from fabric_timing.programmable.endpoint_graph import Route
from fabric_timing.programmable.minimum_search import RegisterClocks
from fabric_timing.programmable.route_circuit import RouteCircuit

# Indexed by isolated route number, then by external edge. Both numbers are in ns.
RouteSamples: TypeAlias = list[dict[str, tuple[float, float]]]


def _fields(text: str, needle: str) -> list[str]:
    """Find report fields without compiling one regex per route identifier.

    Parameters
    ----------
    text : str
        One expanded OpenSTA path.
    needle : str
        Exact name and marker of the requested path element.

    Returns
    -------
    list[str]
        Columns on the same line preceding the marker.
    """
    offset = text.find(needle)
    if offset < 0:
        raise ValueError(f"Missing path element {needle}")
    return text[text.rfind("\n", 0, offset) + 1 : offset].split()


def _slack_field(text: str) -> str | None:
    """Find the field before the first whitespace-separated slack label.

    Parameters
    ----------
    text : str
        One expanded OpenSTA path.

    Returns
    -------
    str or None
        The whitespace-separated field ending before the label, if any.
    """
    offset = text.find("slack (")
    while offset >= 0:
        if offset > 0 and text[offset - 1].isspace():
            stripped = text[:offset].rstrip()
            if stripped:
                return stripped.rsplit(None, 1)[-1]
        offset = text.find("slack (", offset + 1)
    return None


class RouteSweep:
    """Measure isolated copies using the corresponding physical register clocks.

    Notes
    -----
    The route copies retain data interconnect and side loads. Their clock
    ports receive measured latency and slew from the boundary fixture.
    """

    time_tolerance_ns: ClassVar[float] = 1e-5
    load_tolerance_pf: ClassVar[float] = 1e-6

    sta: Sta
    period: float
    paths: list[Route]
    link: str
    outputs: set[str]

    def __init__(self, build: RouteCircuit, sta: Sta, corner: Corner, period: float) -> None:
        """Prepare the chain fixture and record which Q pins must be annotated.

        Parameters
        ----------
        build : RouteCircuit
            Design with routes in the order used to emit the isolated fixture.
        sta : Sta
            OpenSTA runner in the fixture directory.
        corner : Corner
            PVT selection with the standard-cell library first.
        period : float
            Clock period in ns.
        """
        self.sta = sta
        self.period = period
        self.reg = build.register
        self.paths = build.routes
        root = sta.work / "isolated"
        self.link = sta.link(corner.libraries, root / "chains.v", "chains", root / "chains.spef")
        self.outputs = {
            f"ff{k}/{self.reg.output}" for k, r in enumerate(self.paths) if not r["capture"]
        }

    def commands(self, regs: RegisterClocks, mm: str, slew: float, load: float) -> str:
        """Create a fresh virtual reference and a measured clock per route.

        Parameters
        ----------
        regs : RegisterClocks
            Physical register timings for the current input clock transition.
        mm : str
            OpenSTA path mode, either min or max.
        slew : float
            External input slew in ns.
        load : float
            External output load in pF.

        Returns
        -------
        str
            Tcl requesting one path for each endpoint and external edge.
        """
        # Setup uses early capture and hold uses late capture. Launch uses its data path mode.
        lines = [self.link, f"create_clock -name ref -period {self.period}"]
        for i, route in enumerate(self.paths):
            late = (mm == "max") != route["capture"]
            clock = regs[route["ff"]]
            lines.extend(
                [
                    f"create_clock -name c{i} -period {self.period} [get_ports clk{i}]",
                    f"set_clock_transition {clock[2 + late]} [get_clocks c{i}]",
                    f"set_clock_latency {clock[late]} [get_clocks c{i}]",
                ]
            )
        capture = any(r["capture"] for r in self.paths)
        if capture:
            lines.extend(
                [
                    "set_input_delay 0 -clock ref [get_ports din*]",
                    f"set_input_transition {slew} [get_ports din*]",
                ]
            )
        if self.outputs:
            lines.extend(
                [
                    "set_output_delay 0 -clock ref [get_ports dout*]",
                    f"set_load {load} [get_ports dout*]",
                ]
            )
        for edge in Polarity.names:
            queries = []
            if capture:
                queries.append(
                    f"-{edge}_from [get_ports din*] -to [get_pins ff*/{self.reg.data}] -path_delay {mm}"
                )
            if self.outputs:
                queries.append(f"-to [get_ports dout*] -path_delay {mm}_{edge}")
            for query in queries:
                lines.append(f'puts "EDGE {edge}"')
                lines.append(
                    f"report_checks {query} -group_path_count {len(self.paths)} -endpoint_path_count 1 -fields {{cap slew}} -digits 9 -no_line_splits"
                )
        return "\n".join(lines)

    def measure(self, regs: RegisterClocks, mm: str, slew: float, load: float) -> RouteSamples:
        """Measure both polarities and verify the physical assumptions in each path.

        Parameters
        ----------
        regs : RegisterClocks
            Register timings at the current clock slew.
        mm : str
            Min for hold and early outputs, max for setup and late outputs.
        slew, load : float
            Input slew in ns and additional output load in pF.

        Returns
        -------
        RouteSamples
            Timing value and external transition per route and edge, in ns.
        """
        text = self.sta.run(self.commands(regs, mm, slew, load))
        skipped = unannotated(text)
        if skipped & self.outputs or any(
            not re.fullmatch(rf"clk\d+|tap\d+/\S+|ff\d+/{re.escape(self.reg.output)}", driver)
            for driver in skipped
        ):
            raise ValueError("Unannotated route driver")
        results: RouteSamples = [{} for _ in self.paths]
        for section in text.split("EDGE ")[1:]:
            edge = section.splitlines()[0]
            for block in section.split("Startpoint: ")[1:]:
                start = re.match(r"(din|ff)(\d+) ", block)
                if not start:
                    raise ValueError(f"Unexpected path {block[:100]}")
                index = int(start[2])
                route = self.paths[index]
                capture = route["capture"]
                port = ("din" if capture else "dout") + str(index)
                fields = _fields(block, f" {port} ({'in' if capture else 'out'})")
                transition = float(fields[-4])
                if (
                    fields[-1] != ("^" if edge == "rise" else "v")
                    or edge in results[index]
                    or block.count(f" g{index}_") != len(route["steps"])
                ):
                    raise ValueError(f"Wrong gate chain or edge at path {index}")
                if capture:
                    if abs(transition - slew) > self.time_tolerance_ns:
                        raise ValueError(f"Wrong capture slew {index}")
                elif "out_wire_pf" in route:
                    last_gate = len(route["steps"]) - 1
                    # Check the final gate sees the physical wire plus the external load.
                    driver = (
                        f" g{index}_{last_gate}/"
                        if last_gate >= 0
                        else f" ff{index}/{self.reg.output} "
                    )
                    cap = float(_fields(block, driver)[0])
                    if abs(cap - route["out_wire_pf"] - load) > self.load_tolerance_pf:
                        raise ValueError(f"Incorrect driver load at {index}")
                clock = regs[route["ff"]]
                late = (mm == "max") != capture
                clock_slew = float(_fields(block, f" clock c{index} (rise edge)")[0])
                arrival = float(_fields(block, f" ff{index}/{self.reg.clock} ")[-2])
                launch = self.period if capture and mm == "max" else 0
                if (
                    abs(clock_slew - clock[2 + late]) > self.time_tolerance_ns
                    or abs(arrival - launch - clock[late]) > self.time_tolerance_ns
                ):
                    raise ValueError(f"Incorrect latency for path {index}")
                slack_text = _slack_field(block)
                if slack_text is None:
                    raise ValueError(f"Missing slack for path {index}")
                slack = float(slack_text)
                # Input hold uses negative slack. An early output directly
                # reports arrival as slack against its zero-delay reference.
                value = (self.period - slack) if mm == "max" else (-slack if capture else slack)
                results[index][edge] = (value, transition)
        if any(len(route) != 2 for route in results):
            raise ValueError("Missing route samples")
        return results
