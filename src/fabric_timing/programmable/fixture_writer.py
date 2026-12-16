"""Build reduced OpenSTA netlists and their corresponding parasitic networks."""

import json
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

from fabric_timing.programmable.endpoint_graph import Route
from fabric_timing.programmable.route_circuit import RouteCircuit, require


class Wire(Protocol):
    """Expose the terminals and parasitics needed to copy a measured wire."""

    @property
    def caps(self) -> Mapping[str, float]:
        """Get grounded node capacitances.

        Returns
        -------
        Mapping
            Capacitances in pF by electrical node.
        """
        ...

    @property
    def resistors(self) -> Sequence[object]:
        """Get edges of the electrical network.

        Returns
        -------
        Sequence
            Ordered resistor records for the coverage report.
        """
        ...

    def emit(
        self,
        lines: list[str],
        terminals: Mapping[str, str],
        name: str | None = None,
        rename: dict[str, str] | None = None,
    ) -> None:
        """Append a distributed net using the desired terminal and wire names.

        Parameters
        ----------
        lines : list
            SPEF destination.
        terminals : mapping
            Original directions by terminal name.
        name, rename : optional
            Replacement net name and mapping of physical terminals to copies.
        """
        ...


class FixtureWriter:
    """Write the two fixtures from a single set of extracted networks.

    Attributes
    ----------
    design : RouteCircuit
        Flat design with validated register and gate identities.
    terminals : defaultdict
        Original terminal directions by net, including off-path receivers.
    """

    terminals: defaultdict[str, dict[str, str]]

    def __init__(
        self,
        design: RouteCircuit,
        trees: Mapping[str, Wire],
        header: str,
        *,
        require_wire_caps: bool = False,
    ) -> None:
        """Collect every physical connection needed by either fixture.

        Parameters
        ----------
        design : RouteCircuit
            Layout linked against the current cell corner.
        trees : mapping
            Extracted or explicitly ideal networks by flat net name.
        header : str
            SPEF header describing the original top in ns, pF and ohms.
        require_wire_caps : bool, optional
            Require an explicit capacitance record on every sampled wire.
        """
        self.design = design
        self.trees = trees
        self.header = header
        self.require_wire_caps = require_wire_caps
        nets = design.nets
        self.terminals = defaultdict(dict)
        for inst, (cell, pins) in design.cells.items():
            for pin, net in pins.items():
                if net in nets:
                    self.terminals[net][f"{inst}:{pin}"] = design.meta[cell][pin][0]
        for net in nets & design.pins.keys():
            self.terminals[net][net] = design.pins[net]

    def write(self, work: Path) -> None:
        """Write both extracted fixtures and the full macro pin loads.

        Parameters
        ----------
        work : Path
            Destination directory. Isolated chains go in its isolated subdirectory.
        """
        work.mkdir(parents=True, exist_ok=True)
        self._boundary(work)
        isolated = work / "isolated"
        isolated.mkdir(exist_ok=True)
        self._chains(isolated)
        (work / "input_caps.json").write_text(json.dumps(self.design.input_caps))

    def _declarations(self, external: list[str]) -> list[str]:
        """Keep bit selects on cell connections and declare each vector once.

        Parameters
        ----------
        external : list of str
            Scalar ports and individual clock or data bus bits.

        Returns
        -------
        list of str
            Verilog header followed by input and output declarations.
        """
        directions: dict[str, str] = {}
        buses: dict[str, list[int]] = defaultdict(list)
        for pin in external:
            name, _, index = pin.partition("[")
            directions[name] = self.design.pins[pin]
            if index:
                buses[name].append(int(index.rstrip("]")))
        lines = ["module boundary (" + ", ".join(directions) + ");"]
        for name, direction in directions.items():
            bits = buses.get(name)
            width = f"[{max(bits)}:{min(bits)}] " if bits else ""
            lines.append(f"{direction} {width}{name};")
        return lines

    def _boundary(self, work: Path) -> None:
        """Keep the clock tree and fixed data nets in one linked design.

        Parameters
        ----------
        work : Path
            Directory for boundary.v, boundary.spef and per-net RC totals.
        """
        design = self.design
        roots = sorted(set(design.register_clocks.values()) | set(design.forwarded.values()))
        external = [*roots, *design.forwarded, *design.direct]
        lines = self._declarations(external)
        lines.extend(f"wire {net};" for net in sorted(design.selected - set(external)))
        for inst, (cell, pins) in design.cells.items():
            kept = {p: n for p, n in pins.items() if n in design.selected}
            if not kept:
                continue
            args = [f".{pin}({n})" for pin, n in kept.items()]
            if cell == design.register.name:
                args.extend(f".{p}(1'b{v})" for p, v in design.ties.items() if p not in kept)
            lines.append(f"{cell} {inst} (" + ", ".join(args) + ");")
        lines.append("endmodule")
        (work / "boundary.v").write_text("\n".join(lines) + "\n")
        wires = [self.header.replace(f'"{self.design.top}"', '"boundary"')]
        totals: dict[str, dict[str, float]] = {}
        for net in sorted(design.selected):
            tree = self.trees[net]
            tree.emit(wires, self.terminals[net])
            totals[net] = {
                "wire_pf": math.fsum(tree.caps.values()),
                "receivers_pf": design.receiver_cap[net],
                "resistors": len(tree.resistors),
                "terminals": len(self.terminals[net]),
            }
        (work / "boundary.spef").write_text("\n".join(wires) + "\n")
        (work / "rc.json").write_text(json.dumps(totals, indent=2))

    def _chains(self, directory: Path) -> None:
        """Copy each sampled route so it can be timed independently.

        Parameters
        ----------
        directory : Path
            Directory for chains.v, chains.spef and the matching route order.

        Notes
        -----
        Each register copy gets its own clock port. The sweep supplies
        its measured latency and slew from the fixed boundary fixture.
        """
        ports: list[str] = []
        lines: list[str] = []
        wires = [self.header.replace(f'"{self.design.top}"', '"chains"')]
        tap = 0
        reg = self.design.register
        ties = "".join(f".{p}(1'b{v}), " for p, v in self.design.ties.items())
        for i, route in enumerate(self.design.routes):
            steps, capture = route["steps"], route["capture"]
            start = route["pin"] if capture else self.design.ffs[route["ff"]][reg.output]
            nets = [start, *(s["out_net"] for s in steps)]
            port = ("din" if capture else "dout") + str(i)
            ports.extend([f"input clk{i}", ("input " if capture else "output ") + port])
            nodes = [f"w{i}_{j}" for j in range(len(nets))]
            nodes[0 if capture else -1] = port
            if steps:
                lines.append("wire " + ", ".join(n for n in nodes if n != port) + ";")
            end = f".{reg.data}({nodes[-1]})" if capture else f".{reg.output}({nodes[0]})"
            lines.append(f"{reg.name} ff{i} (.{reg.clock}(clk{i}), {ties}{end});")
            for j, s in enumerate(steps):
                lines.append(
                    f"{s['cell']} g{i}_{j} (.{s['input']}({nodes[j]}), .{s['output']}({nodes[j + 1]}));"
                )
            for j, (net, wire) in enumerate(zip(nets, nodes, strict=True)):
                terminals = self.terminals[net]
                names = self._path_taps(route, i, j, port)
                require(names.keys() <= terminals.keys(), f"{net}: missing path tap")
                # Other receivers stay at their original electrical taps. Leave their
                # outputs disconnected to prevent extra logic paths in the sample.
                for node, direction in terminals.items():
                    if node in names:
                        continue
                    require(direction == "input" and ":" in node, f"{net}: extra driver or port")
                    cell, pin = node.split(":")
                    lines.append(f"{self.design.cells[cell][0]} tap{tap} (.{pin}({wire}));")
                    names[node] = f"tap{tap}:{pin}"
                    tap += 1
                tree = self.trees[net]
                if self.require_wire_caps:
                    require(tree.resistors, f"{net}: disconnected programmable net")
                    require(tree.caps, f"{net}: unextracted programmable net")
                if not capture and wire == port:
                    if len(terminals) == 2:
                        route["out_wire_pf"] = math.fsum(tree.caps.values())
                tree.emit(wires, terminals, wire, names)
        (directory / "chains.v").write_text(
            "module chains (\n" + ",\n".join(ports) + ");\n" + "\n".join(lines) + "\nendmodule\n"
        )
        (directory / "chains.spef").write_text("\n".join(wires) + "\n")
        (directory / "paths.json").write_text(json.dumps(self.design.routes, indent=2))

    def _path_taps(self, route: Route, i: int, j: int, port: str) -> dict[str, str]:
        """Rename the two on-path terminals for one copied net.

        Parameters
        ----------
        route : Route
            Path from the port to D or from Q to the port.
        i, j : int
            Route index and net position along that route.
        port : str
            External name in the isolated fixture.

        Returns
        -------
        dict[str, str]
            Original terminal to fixture terminal for the driver and receiver.
        """
        reg = self.design.register
        steps, ff = route["steps"], route["ff"]
        if j:
            s = steps[j - 1]
            names = {s["instance"] + ":" + s["output"]: f"g{i}_{j - 1}:" + s["output"]}
        else:
            names = (
                {route["pin"]: port}
                if route["capture"]
                else {f"{ff}:{reg.output}": f"ff{i}:{reg.output}"}
            )
        if j < len(steps):
            s = steps[j]
            names[s["instance"] + ":" + s["input"]] = f"g{i}_{j}:" + s["input"]
        elif route["capture"]:
            names[f"{ff}:{reg.data}"] = f"ff{i}:{reg.data}"
        else:
            names[route["pin"]] = port
        return names
