"""Time isolated programmable paths in both modes on a fresh grid-point fixture."""

import re
from collections.abc import Iterator
from typing import ClassVar, TypeAlias

from fabric_timing.configuration.settings import Corner
from fabric_timing.domain.interface import Polarity
from fabric_timing.measurement.opensta import Sta, unannotated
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


def _sections(text: str, marker: str) -> Iterator[str]:
    """Yield one marked report at a time, skipping the preamble.

    Parameters
    ----------
    text : str
        OpenSTA output or one group of its reported paths.
    marker : str
        Literal start of each group or path.

    Yields
    ------
    str
        Text following each marker up to the next marker or end of output.
    """
    # Large sweeps report thousands of paths. Avoid a second full copy of
    # the output and a list of all the individual paths at the same time.
    offset = text.find(marker)
    while offset >= 0:
        start = offset + len(marker)
        offset = text.find(marker, start)
        yield text[start:offset] if offset >= 0 else text[start:]


class RouteSweep:
    """Measure isolated data paths using their physical register clocks.

    Notes
    -----
    Each grid point gets a fresh OpenSTA process. The min and max checks
    share the linked circuit, with separate early and late clock constraints.
    """

    time_tolerance_ns: ClassVar[float] = 1e-5
    load_tolerance_pf: ClassVar[float] = 1e-6

    def __init__(self, build: RouteCircuit, sta: Sta, corner: Corner, period: float) -> None:
        """Prepare the common clock definitions and annotation checks.

        Parameters
        ----------
        build : RouteCircuit
            Design with routes in the order used to emit the isolated fixture.
        sta : Sta
            OpenSTA runner in the fixture directory.
        corner : Corner
            Cell library selection.
        period : float
            Clock period in ns.
        """
        self.sta = sta
        self.period = period
        self.reg = build.register
        self.paths = build.routes
        root = sta.work / "isolated"
        link = sta.link(corner.libraries, root / "chains.v", "chains", root / "chains.spef")
        self.outputs = {
            f"ff{k}/{self.reg.output}" for k, r in enumerate(self.paths) if not r["capture"]
        }
        self.allowed_driver = re.compile(rf"clk\d+|tap\d+/\S+|ff\d+/{re.escape(self.reg.output)}")

        # Copies of one register have identical clocks even when some launch
        # and others capture. Registers on the same row can still differ.
        self.clock_names: dict[str, str] = {}
        ports: dict[str, list[str]] = {}
        for index, route in enumerate(self.paths):
            name = self.clock_names.setdefault(route["ff"], f"c{index}")
            ports.setdefault(name, []).append(f"clk{index}")
        self.link_commands = [link, f"create_clock -name ref -period {period}"]
        for name, pins in ports.items():
            port_list = " ".join(pins)
            self.link_commands.append(
                f"create_clock -name {name} -period {period} [get_ports {{{port_list}}}]"
            )
        self.has_inputs = any(r["capture"] for r in self.paths)
        self.queries = self._queries()

    def _queries(self) -> list[str]:
        """Request one path per endpoint for each mode and external edge.

        Returns
        -------
        list of str
            Tagged Tcl reports shared by all grid points.
        """
        lines = []
        for mode in ("min", "max"):
            for edge in Polarity.names:
                queries = []
                if self.has_inputs:
                    queries.append(
                        f"-{edge}_from [get_ports din*] -to [get_pins ff*/{self.reg.data}]"
                        f" -path_delay {mode}"
                    )
                if self.outputs:
                    queries.append(f"-to [get_ports dout*] -path_delay {mode}_{edge}")
                for query in queries:
                    lines.append(f'puts "EDGE {mode} {edge}"')
                    lines.append(
                        f"report_checks {query} -group_path_count {len(self.paths)}"
                        " -endpoint_path_count 1 -fields {cap slew} -digits 9 -no_line_splits"
                    )
        return lines

    def commands(self, regs: RegisterClocks, slew: float, load: float) -> str:
        """Constrain both clock extremes before requesting any path reports.

        Parameters
        ----------
        regs : RegisterClocks
            Physical register timings for the current input clock transition.
        slew : float
            External input slew in ns.
        load : float
            External output load in pF.

        Returns
        -------
        str
            Tcl for a single grid point with no intervening constraint changes.
        """
        lines = self.link_commands.copy()
        for ff, name in self.clock_names.items():
            early, late, early_slew, late_slew = regs[ff]
            lines.extend(
                [
                    f"set ck [get_clocks {name}]",
                    f"set_clock_transition -min {early_slew} $ck",
                    f"set_clock_transition -max {late_slew} $ck",
                    f"set_clock_latency -min {early} $ck",
                    f"set_clock_latency -max {late} $ck",
                ]
            )
        if self.has_inputs:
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
        lines.extend(self.queries)
        return "\n".join(lines)

    def _check_clock(self, block: str, index: int, mode: str, regs: RegisterClocks) -> None:
        """Verify the reported clock against the physical register measurement.

        Parameters
        ----------
        block : str
            One expanded path from OpenSTA.
        index : int
            Isolated route number.
        mode : str
            Min for hold and early outputs, max for setup and late outputs.
        regs : RegisterClocks
            Register arrival and slew pairs for the current clock transition.
        """
        route = self.paths[index]
        name = self.clock_names[route["ff"]]
        early, late, early_slew, late_slew = regs[route["ff"]]
        # Capture uses the opposite clock extreme from launch. Setup also
        # advances the capture edge by one period.
        use_late = mode == "min" if route["capture"] else mode == "max"
        expected_slew = late_slew if use_late else early_slew
        expected_latency = late if use_late else early
        reference = self.period if route["capture"] and mode == "max" else 0
        clock_slew = float(_fields(block, f" clock {name} (rise edge)")[0])
        arrival = float(_fields(block, f" ff{index}/{self.reg.clock} ")[-2])
        if (
            abs(clock_slew - expected_slew) > self.time_tolerance_ns
            or abs(arrival - reference - expected_latency) > self.time_tolerance_ns
        ):
            raise ValueError(f"Incorrect latency for path {index}")

    def _transition(self, block: str, index: int, edge: str, slew: float, load: float) -> float:
        """Check the selected path, polarity and applied input slew or output load.

        Parameters
        ----------
        block : str
            One expanded path from OpenSTA.
        index : int
            Isolated route number.
        edge : str
            Expected edge at the external port.
        slew, load : float
            External input slew in ns and output load in pF.

        Returns
        -------
        float
            Measured transition at the external port in ns.
        """
        route = self.paths[index]
        capture = route["capture"]
        marker = f" din{index} (in)" if capture else f" dout{index} (out)"
        fields = _fields(block, marker)
        transition = float(fields[-4])
        expected_edge = "^" if edge == "rise" else "v"
        gates = block.count(f" g{index}_")
        if fields[-1] != expected_edge or gates != len(route["steps"]):
            raise ValueError(f"Wrong gate chain or edge at path {index}")
        if capture:
            if abs(transition - slew) > self.time_tolerance_ns:
                raise ValueError(f"Wrong capture slew {index}")
        elif "out_wire_pf" in route:
            # The register drives the output directly on a zero-gate path.
            driver = f" ff{index}/{self.reg.output} "
            if route["steps"]:
                driver = f" g{index}_{len(route['steps']) - 1}/"
            cap = float(_fields(block, driver)[0])
            if abs(cap - route["out_wire_pf"] - load) > self.load_tolerance_pf:
                raise ValueError(f"Incorrect driver load at {index}")
        return transition

    def measure(self, regs: RegisterClocks, slew: float, load: float) -> dict[str, RouteSamples]:
        """Measure and validate both polarities in both timing modes.

        Parameters
        ----------
        regs : RegisterClocks
            Register timings at the current clock slew.
        slew, load : float
            Input slew in ns and additional output load in pF.

        Returns
        -------
        dict of str to RouteSamples
            Timing value and transition in ns by mode, route and external edge.
        """
        text = self.sta.run(self.commands(regs, slew, load))
        skipped = unannotated(text)
        if not skipped.isdisjoint(self.outputs) or not all(
            map(self.allowed_driver.fullmatch, skipped)
        ):
            raise ValueError("Unannotated route driver")
        results: dict[str, RouteSamples] = {
            mode: [{} for _ in self.paths] for mode in ("min", "max")
        }
        for section in _sections(text, "\nEDGE "):
            mode, edge = section[: section.index("\n")].split()
            if mode not in results or edge not in Polarity.names:
                raise ValueError(f"Unexpected route report: {mode} {edge}")
            for block in _sections(section, "\nStartpoint: "):
                start = re.match(r"(din|ff)(\d+) ", block)
                if not start:
                    raise ValueError(f"Unexpected path {block[:100]}")
                index = int(start[2])
                sample = results[mode][index]
                if edge in sample or f"\nPath Type: {mode}\n" not in block:
                    raise ValueError(f"Duplicate or mislabeled {mode} {edge} path at {index}")
                transition = self._transition(block, index, edge, slew, load)
                self._check_clock(block, index, mode, regs)
                slack_text = _slack_field(block)
                if slack_text is None:
                    raise ValueError(f"Missing slack for path {index}")
                slack = float(slack_text)
                # Input hold uses negative slack. An early output directly
                # reports arrival as slack against its zero-delay reference.
                if mode == "max":
                    value = self.period - slack
                else:
                    value = -slack if self.paths[index]["capture"] else slack
                sample[edge] = (value, transition)
        for mode, samples in results.items():
            if any(len(pair) != 2 for pair in samples):
                raise ValueError(f"Missing {mode} route samples")
        return results
