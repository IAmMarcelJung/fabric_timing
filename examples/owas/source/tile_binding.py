"""Associate OpenRCX numeric IDs with the placed cells recovered from the GDS."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import partial
from typing import TypeAlias

from examples.owas.b907341 import Cmos5l
from examples.owas.source.layout_inputs import Tile, require
from fabric_timing.programmable.liberty_tables import CellPins

# Initial labels encode physical identity. Later rounds replace each label
# with the integer key for its pin-labelled neighborhood.
Label: TypeAlias = tuple[str, str | tuple[str, ...]] | int
Signature: TypeAlias = tuple[Label, tuple[tuple[str, Label], ...]]


@dataclass
class PinGraph:
    """Bipartite graph linking nets to cells through named pins.

    Attributes
    ----------
    name : str
        Tile type shared by the layout and extraction.
    cells, ports : dict[str, str]
        Instance types and external port directions.
    omitted : set[str]
        Unloaded output stubs absent from the extraction.
    nets : dict[str, list[str]]
        Fixed port anchors for each net.
    links : dict[str, list[tuple[str, str]]]
        Neighboring nodes indexed by pin name at each endpoint.
    """

    name: str
    cells: dict[str, str] = field(default_factory=dict)
    ports: dict[str, str] = field(default_factory=dict)
    omitted: set[str] = field(default_factory=set)
    nets: dict[str, list[str]] = field(default_factory=dict)
    links: dict[str, list[tuple[str, str]]] = field(default_factory=partial(defaultdict, list))

    def connect(self, net: str, inst: str, pin: str) -> None:
        """Add one electrical terminal in both traversal directions.

        Parameters
        ----------
        net, inst, pin : str
            Net, placed cell and local pin identifying the connection.
        """
        self.links[net].append((pin, inst))
        self.links[inst].append((pin, net))

    @classmethod
    def from_layout(cls, name: str, template: Tile) -> "PinGraph":
        """Construct the reference graph from a recovered tile.

        Parameters
        ----------
        name : str
            Tile type.
        template : Tile
            Local cell wiring and passive port aliases.

        Returns
        -------
        PinGraph
            Connectivity with unextracted, unloaded stubs recorded separately.
        """
        graph = cls(name)
        for port, direction in template["ports"].items():
            graph.ports[port] = direction[0].upper()
            net = template["aliases"].get(port, port)
            graph.nets.setdefault(net, []).append(port)
        for inst, (cell, pins) in template["cells"].items():
            graph.cells[inst] = cell
            for pin, net in pins.items():
                graph.nets.setdefault(net, [])
                graph.connect(net, inst, pin)
        # OpenRCX omits the 22 unconnected inverter output stubs. The inverters
        # and their input loads must remain present on the other side.
        for net, anchors in list(graph.nets.items()):
            if not anchors and len(graph.links[net]) == 1:
                pin, inst = graph.links[net][0]
                require(
                    (graph.cells[inst], pin) == (Cmos5l.dummy_inverter, "Y"),
                    f"{name}: unexpected single pin on {net}",
                )
                del graph.nets[net], graph.links[net]
                graph.links[inst].remove((pin, net))
                graph.omitted.add(net)
        return graph

    @classmethod
    def from_spef(cls, name: str, bodies: dict[str, str], meta: CellPins) -> "PinGraph":
        """Recover the same graph using SPEF identifiers.

        Parameters
        ----------
        name : str
            Tile type.
        bodies : dict[str, str]
            SPEF net blocks keyed by numeric identifier.
        meta : CellPins
            Liberty cell and pin information used to verify direction.

        Returns
        -------
        PinGraph
            All extracted electrical connections in the SPEF namespace.
        """
        graph = cls(name)
        for net, body in bodies.items():
            graph.nets[net] = []
            for line in body.split("*CONN\n", 1)[1].split("*CAP\n", 1)[0].splitlines():
                match line.split():
                    case ["*P", port, direction]:
                        require(port not in graph.ports, f"{name}: repeated port {port}")
                        graph.ports[port] = direction
                        graph.nets[net].append(port)
                    case ["*I", node, direction, "*D", cell]:
                        inst, pin = node.removeprefix("*").split(":")
                        require(
                            inst.isdecimal() and graph.cells.setdefault(inst, cell) == cell,
                            f"{name}: invalid instance {node}",
                        )
                        require(
                            cell in meta
                            and pin in meta[cell]
                            and meta[cell][pin][0][0].upper() == direction,
                            f"{name}: unexpected terminal {node} on {cell}",
                        )
                        graph.connect(net, inst, pin)
                    case []:
                        continue
                    case _:
                        raise ValueError(f"{name}: unsupported SPEF connection {line}")
        require(graph.nets.keys().isdisjoint(graph.cells), f"{name}: ambiguous SPEF IDs")
        return graph

    def labels(self) -> dict[str, Label]:
        """Classify graph vertices without relying on recovered instance names.

        Returns
        -------
        dict[str, Label]
            Each cell's type or the sorted port anchors on a net.
        """
        labels: dict[str, Label] = {inst: ("cell", typ) for inst, typ in self.cells.items()}
        labels.update({n: ("net", tuple(sorted(ports))) for n, ports in self.nets.items()})
        return labels

    def refine(self, labels: dict[str, Label], classes: dict[Signature, int]) -> dict[str, Label]:
        """Distinguish vertices by another hop through the pin graph.

        Parameters
        ----------
        labels : dict[str, Label]
            Previous classification for each vertex.
        classes : dict[Signature, int]
            Shared registry for both graphs during this round. Identical
            neighborhoods must receive identical labels in both graphs.

        Returns
        -------
        dict[str, Label]
            Updated labels for the next round.
        """
        updated: dict[str, Label] = {}
        for node, label in labels.items():
            neighborhood = tuple(sorted((pin, labels[n]) for pin, n in self.links[node]))
            updated[node] = classes.setdefault((label, neighborhood), len(classes))
        return updated

    def match(self, spef: "PinGraph") -> dict[str, str]:
        """Find and verify a pin-preserving bijection between the two layouts.

        Parameters
        ----------
        spef : PinGraph
            Connectivity parsed from the nominal extraction.

        Returns
        -------
        dict[str, str]
            Mapping from SPEF identifiers to recovered net and instance names.

        Raises
        ------
        ValueError
            For inconsistent connectivity or indistinguishable active logic.
        """
        require(self.ports == spef.ports, f"{self.name}: SPEF ports disagree with layout")
        left, right = self.labels(), spef.labels()
        distinct = 0
        while True:
            classes: dict[Signature, int] = {}
            left = self.refine(left, classes)
            right = spef.refine(right, classes)
            require(
                Counter(left.values()) == Counter(right.values()),
                f"{self.name}: SPEF connectivity disagrees with layout",
            )
            if len(classes) in (distinct, len(left)):
                break
            distinct = len(classes)
        groups: defaultdict[Label, list[str]] = defaultdict(list)
        for node, color in left.items():
            groups[color].append(node)
        for nodes in groups.values():
            if len(nodes) > 1:
                # The only indistinguishable vertices in the original layout
                # are identical passive loads on one net.
                require(
                    all(
                        self.cells.get(n) in Cmos5l.passive_loads
                        and self.links[n] == self.links[nodes[0]]
                        for n in nodes
                    ),
                    f"{self.name}: ambiguous active nodes {nodes[:4]}",
                )
        mapping = {node: groups[color].pop() for node, color in right.items()}
        for net, anchors in spef.nets.items():
            target = mapping[net]
            endpoints = sorted((p, mapping[i]) for p, i in spef.links[net])
            require(
                sorted(self.nets[target]) == sorted(anchors)
                and sorted(self.links[target]) == endpoints,
                f"{self.name}: failed bijection at net {net}",
            )
        return mapping
