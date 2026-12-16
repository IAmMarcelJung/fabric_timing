"""Stitch routed and ideal portions of the b907341 interconnect.

A missing SPEF level is a set of zero-ohm contacts without wire capacitance.
Representing those contacts explicitly preserves both the receiver loads and
the distinct connection points of an extracted neighboring level.
"""

from collections import defaultdict
from typing import ClassVar

from examples.owas.b907341 import B907341
from examples.owas.source.layout_inputs import Tile, require
from examples.owas.source.recovered_design import OwasBuild
from examples.owas.source.tile_binding import PinGraph
from examples.owas.source.tile_parasitics import Fragment, Tree, total_pf


def ideal_wire(contacts: list[str]) -> Fragment:
    """Short all terminals of an ideal wire at a common node.

    Parameters
    ----------
    contacts : list of str
        Terminal names in the local namespace.

    Returns
    -------
    Fragment
        Zero-ohm star carrying no wire load. Cell pin loads remain in Liberty.
    """
    require(contacts, "An ideal wire needs at least one contact")
    return Fragment({}, [(contacts[0], pin, "0") for pin in contacts[1:]], set(contacts))


def ideal_tile(typ: str, template: Tile, wanted: set[str]) -> dict[str, Fragment]:
    """Recover each terminal, including passive crossings, from tile layout.

    Parameters
    ----------
    typ : str
        Type of placed tile.
    template : Tile
        Recovered local cell connections and port aliases.
    wanted : set of str
        Local nets needed for fixture timing or macro pin capacitance.

    Returns
    -------
    dict of str to Fragment
        Ideal electrical connections indexed by the same names as the extraction.
    """
    graph = PinGraph.from_layout(typ, template)
    result: dict[str, Fragment] = {}
    for net in sorted(wanted - graph.omitted):
        terminals = [f"{inst}:{pin}" for pin, inst in graph.links[net]]
        result[net] = ideal_wire([*graph.nets[net], *terminals])
    return result


class Extraction:
    """Share a single electrical reconstruction across both analysis fixtures.

    Attributes
    ----------
    trees : dict[str, Tree]
        Selected electrical networks in deterministic order.
    header : str
        Metadata shared by both emitted SPEFs.
    tile_rc : bool
        Whether tile-level parasitics were supplied.
    """

    trees: dict[str, Tree]
    header: str
    tile_rc: bool

    # Without a top SPEF there is no header to reuse. The tile reader checks
    # these same units and pin-cap convention before accepting any fragments.
    ideal_header: ClassVar[str] = f'''*SPEF "ieee 1481-1999"
*DESIGN "{B907341.top}"
*DATE "unspecified"
*VENDOR "fabric_timing"
*PROGRAM "OWAS"
*VERSION "b907341"
*DESIGN_FLOW "NAME_SCOPE LOCAL" "PIN_CAP NONE"
*DIVIDER /
*DELIMITER :
*BUS_DELIMITER []
*T_UNIT 1 NS
*C_UNIT 1 PF
*R_UNIT 1 OHM
*L_UNIT 1 HENRY
'''

    def __init__(self, design: OwasBuild, nets: set[str]) -> None:
        """Stitch the selected trees and calculate loads on all interface pins.

        Parameters
        ----------
        design : OwasBuild
            Connectivity to verify. Receives the complete input_caps map.
        nets : set[str]
            Union of fixed and programmable fixture nets.
        """
        self.trees = {n: Tree(n) for n in sorted(nets)}
        self.tile_rc = all(w.path is not None for w in design.parasitics.tiles.values())
        external = set(design.pins)
        caps = self._top(design, external)
        templates = self._tiles(design, external, nets)
        for owner, (typ, ports) in design.top.items():
            for local, frag in templates[typ].items():
                net = design.flat(owner, local)
                if net in external:
                    caps[net] += total_pf(frag.caps)
                if net in self.trees:
                    self.trees[net].append(frag, ports, owner, external)
        design.input_caps = {p: v + design.receiver_cap[p] for p, v in caps.items()}
        # An output with no internal receivers has zero load for ideal wires.
        for pin, value in design.input_caps.items():
            if design.pins[pin] == "input" or self.tile_rc:
                require(value > 0, f"{pin}: empty pin capacitance")

    def _top(self, design: OwasBuild, external: set[str]) -> dict[str, float]:
        """Preserve every tile contact at top level, including all clock taps.

        Parameters
        ----------
        design : OwasBuild
            Physical owners of each macro port.
        external : set of str
            Entire macro interface, including static configuration pins.

        Returns
        -------
        dict of str to float
            Wire capacitance in pF from the top routing alone.
        """
        top = design.parasitics.top.read(B907341.top)
        self.header = top.header if top else self.ideal_header
        wired = top.fragments(external) if top else {}
        if top:
            require(len(top.bodies) == len(external), "Unexpected inter-tile wires at top level")
        caps = {}
        for name in wired if top else sorted(external):
            contacts = [name, *(f"{inst}:{pin}" for inst, pin in design.owners[name])]
            frag = wired[name] if top else ideal_wire(contacts)
            require(
                frag.contacts == set(contacts),
                f"{name}: top-level SPEF contacts differ from netlist",
            )
            caps[name] = total_pf(frag.caps)
            if name in self.trees:
                self.trees[name].append(frag)
        return caps

    @staticmethod
    def _tiles(
        design: OwasBuild, external: set[str], nets: set[str]
    ) -> dict[str, dict[str, Fragment]]:
        """Read each tile type once, even when placed at many locations.

        Parameters
        ----------
        design : OwasBuild
            Placed design with the selected extraction per tile type.
        external : set of str
            All ports that need physical capacitance.
        nets : set of str
            Nets timed in either fixture.

        Returns
        -------
        dict of str to dict
            Local networks per tile type and net.
        """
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

        templates: dict[str, dict[str, Fragment]] = {}
        for typ, template in design.tiles.items():
            tile = design.parasitics.tiles[typ].read(typ)
            if tile is None:
                templates[typ] = ideal_tile(typ, template, wanted[typ])
            else:
                omitted = tile.bind(typ, template, design.meta)
                templates[typ] = tile.fragments(wanted[typ] - omitted)
        return templates
