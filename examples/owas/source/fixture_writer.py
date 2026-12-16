"""Build reduced OpenSTA netlists and their corresponding parasitic networks."""

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from examples.owas.b907341 import B907341, Cmos5l
from examples.owas.source.layout_inputs import require
from examples.owas.source.recovered_design import OwasBuild, Route
from examples.owas.source.tile_parasitics import Fragment, Spef, Tree, total_pf

if TYPE_CHECKING:
    from examples.owas.source.source_paths import OwasSource


class Extraction:
    """Share a single electrical reconstruction across both analysis fixtures.

    Attributes
    ----------
    trees : dict[str, Tree]
        Selected electrical networks in deterministic order.
    header : str
        Metadata shared by both emitted SPEFs.
    """

    trees: dict[str, Tree]
    header: str

    def __init__(self, source: "OwasSource", design: OwasBuild, nets: set[str]) -> None:
        """Stitch the selected trees and calculate loads on all interface pins.

        Parameters
        ----------
        source : OwasSource
            Locations of the top and original tile SPEFs.
        design : OwasBuild
            Connectivity to verify. Receives the complete input_caps map.
        nets : set[str]
            Union of fixed and programmable fixture nets.
        """
        self.trees = {n: Tree(n) for n in sorted(nets)}
        top = Spef(source.top_spef, B907341.top)
        self.header = top.header
        external = set(design.pins)
        wired = top.fragments(external)
        require(len(top.bodies) == len(external), "Unexpected routed inter-tile wires at top level")
        caps: defaultdict[str, float] = defaultdict(float)
        for name, frag in wired.items():
            expected = {name, *(f"{inst}:{pin}" for inst, pin in design.owners[name])}
            require(
                frag.contacts == expected, f"{name}: top-level SPEF contacts differ from netlist"
            )
            caps[name] += total_pf(frag.caps)
            if name in self.trees:
                self.trees[name].append(frag)
        # Read each tile type once, even when placed at many locations.
        wanted: defaultdict[str, set[str]] = defaultdict(set)
        for owner, (typ, ports) in design.top.items():
            aliases = design.tiles[typ]["aliases"]
            for pin, net in ports.items():
                if design.canonical(net) in nets or net in external:
                    wanted[typ].add(aliases.get(pin, pin))
        for net in nets:
            if "__" in net:
                owner, local = net.split("__", 1)
                wanted[design.top[owner][0]].add(local)

        checks = source.tile_spefs / "SHA256SUMS"
        hashes: dict[str, str] = {}
        if checks.exists():
            hashes = {n: sha for sha, n in map(str.split, checks.read_text().splitlines())}
            require(
                {f"{t}.nom.spef" for t in design.tiles} <= hashes.keys(),
                f"{checks}: missing tile checksums",
            )
        templates: dict[str, dict[str, Fragment]] = {}
        for typ, template in design.tiles.items():
            filename = f"{typ}.nom.spef"
            tile = Spef(source.tile_spefs / filename, typ, hashes.get(filename))
            omitted = tile.bind(typ, template, design.meta)
            templates[typ] = tile.fragments(wanted[typ] - omitted)

        for owner, (typ, ports) in design.top.items():
            for local, frag in templates[typ].items():
                net = design.flat(owner, local)
                if net in external:
                    caps[net] += total_pf(frag.caps)
                if net in self.trees:
                    self.trees[net].append(frag, ports, owner, external)
        design.input_caps = {p: v + design.receiver_cap[p] for p, v in caps.items()}
        require(min(design.input_caps.values()) > 0, "Empty top-level pin capacitance")


class FixtureWriter:
    """Write the two fixtures from a single set of extracted networks.

    Attributes
    ----------
    design : OwasBuild
        Flat design with validated register and gate identities.
    rc : Extraction
        Electrical trees shared by both fixtures.
    terminals : defaultdict[str, dict[str, str]]
        Original terminal directions by net, including off-path receivers.
    """

    design: OwasBuild
    rc: Extraction
    terminals: defaultdict[str, dict[str, str]]

    def __init__(self, source: "OwasSource", design: OwasBuild) -> None:
        """Collect every physical connection needed by either fixture.

        Parameters
        ----------
        source : OwasSource
            Files used to recover the interconnect.
        design : OwasBuild
            Layout linked against the current cell corner.
        """
        self.design = design
        nets = design.selected | {
            net
            for route in design.routes
            for step in route["steps"]
            for net in (step["in_net"], step["out_net"])
        }
        self.rc = Extraction(source, design, nets)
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

    def _boundary(self, work: Path) -> None:
        """Keep the clock tree and fixed data nets in one linked design.

        Parameters
        ----------
        work : Path
            Directory for boundary.v, boundary.spef and per-net RC totals.
        """
        design = self.design
        external = [B907341.clock, *design.clocks, *design.direct]
        lines = ["module boundary (" + ", ".join(external) + ");"]
        lines.extend(f"{design.pins[p]} {p};" for p in external)
        lines.extend(f"wire {net};" for net in sorted(design.selected - set(external)))
        for inst, (cell, pins) in design.cells.items():
            kept = {p: n for p, n in pins.items() if n in design.selected}
            if not kept:
                continue
            args = [f".{pin}({n})" for pin, n in kept.items()]
            if cell == Cmos5l.register and "RESET_B" not in kept:
                args.append(".RESET_B(1'b1)")
            lines.append(f"{cell} {inst} (" + ", ".join(args) + ");")
        lines.append("endmodule")
        (work / "boundary.v").write_text("\n".join(lines) + "\n")
        wires = [self.rc.header.replace(f'"{B907341.top}"', '"boundary"')]
        totals: dict[str, dict[str, float]] = {}
        for net in sorted(design.selected):
            tree = self.rc.trees[net]
            tree.emit(wires, self.terminals[net])
            totals[net] = {
                "wire_pf": total_pf(tree.caps),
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
        wires = [self.rc.header.replace(f'"{B907341.top}"', '"chains"')]
        tap = 0
        for i, route in enumerate(self.design.routes):
            steps, capture = route["steps"], route["capture"]
            nets = [steps[0]["in_net"], *(s["out_net"] for s in steps)]
            port = ("din" if capture else "dout") + str(i)
            ports.extend([f"input clk{i}", ("input " if capture else "output ") + port])
            nodes = [f"w{i}_{j}" for j in range(len(nets))]
            nodes[0 if capture else -1] = port
            lines.append("wire " + ", ".join(n for n in nodes if n != port) + ";")
            end = f".D({nodes[-1]})" if capture else f".Q({nodes[0]})"
            lines.append(f"{Cmos5l.register} ff{i} (.CLK(clk{i}), .RESET_B(1'b1), {end});")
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
                tree = self.rc.trees[net]
                require(tree.caps and tree.resistors, f"{net}: unextracted programmable net")
                if not capture and wire == port:
                    require(len(terminals) == 2, f"{net}: extra output load")
                    route["out_wire_pf"] = math.fsum(tree.caps.values())
                tree.emit(wires, terminals, wire, names)
        (directory / "chains.v").write_text(
            "module chains (\n" + ",\n".join(ports) + ");\n" + "\n".join(lines) + "\nendmodule\n"
        )
        (directory / "chains.spef").write_text("\n".join(wires) + "\n")
        (directory / "paths.json").write_text(json.dumps(self.design.routes, indent=2))

    @staticmethod
    def _path_taps(route: Route, i: int, j: int, port: str) -> dict[str, str]:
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
        steps, ff = route["steps"], route["ff"]
        if j:
            s = steps[j - 1]
            names = {s["instance"] + ":" + s["output"]: f"g{i}_{j - 1}:" + s["output"]}
        else:
            names = {route["pin"]: port} if route["capture"] else {ff + ":Q": f"ff{i}:Q"}
        if j < len(steps):
            s = steps[j]
            names[s["instance"] + ":" + s["input"]] = f"g{i}_{j}:" + s["input"]
        elif route["capture"]:
            names[ff + ":D"] = f"ff{i}:D"
        else:
            names[route["pin"]] = port
        return names
