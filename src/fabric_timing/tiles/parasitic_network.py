"""Represent reusable RC fragments and serialize merged distributed networks.

Copies of a tile retain disjoint internal wire nodes. Only terminals already
bound by the parent can become shared contacts on the flattened net.
"""

from collections import defaultdict
from collections.abc import Hashable
from dataclasses import dataclass, field
from typing import TextIO, TypeAlias

Resistor: TypeAlias = tuple[str, str, float]
Terminal: TypeAlias = tuple[str, str]


@dataclass
class Fragment:
    """Store one distributed net in the source module's namespace.

    Attributes
    ----------
    name : str
        Net name after SPEF name-map expansion.
    connections : dict
        Terminal name to record type and direction code.
    capacitances : dict
        Grounded capacitance per local node in pF.
    resistors : list
        Endpoint pairs with their resistance in ohms.
    """

    name: str
    connections: dict[str, Terminal]
    capacitances: dict[str, float]
    resistors: list[Resistor]


def header(design: str) -> str:
    """Render a flat SPEF header with pin loads supplied by Liberty.

    Parameters
    ----------
    design : str
        Top module name in the accompanying flattened Verilog.

    Returns
    -------
    str
        Header declaring local names, no pin capacitance, and units of ns,
        pF and ohms for the timing network.
    """
    return f"""*SPEF "ieee 1481-1999"
*DESIGN "{design}"
*DATE "assembled"
*VENDOR "fabric-timing"
*PROGRAM "fabric-timing"
*VERSION "1"
*DESIGN_FLOW "NAME_SCOPE LOCAL" "PIN_CAP NONE"
*DIVIDER /
*DELIMITER :
*BUS_DELIMITER []
*T_UNIT 1 NS
*C_UNIT 1 PF
*R_UNIT 1 OHM
*L_UNIT 1 HENRY

"""


def _empty_capacitances() -> defaultdict[str, float]:
    """Allocate separate node accumulators for a new network.

    Returns
    -------
    defaultdict
        Capacitance in pF by flat node, initially zero.
    """
    return defaultdict(float)


@dataclass
class Network:
    """Accumulate the physical pieces of a flat net in a common namespace.

    Attributes
    ----------
    name : str
        Final net name used by the flattened Verilog.
    terminals : dict
        Top ports and leaf cell pins mapped to record types and directions.
    caps : dict
        Local and abutting capacitances summed by node in pF.
    resistors : list
        Endpoints and resistances in ohms, including ideal attachments.
    """

    name: str
    terminals: dict[str, Terminal] = field(default_factory=dict)
    caps: dict[str, float] = field(default_factory=_empty_capacitances)
    resistors: list[Resistor] = field(default_factory=list)
    _nodes: dict[Hashable, str] = field(default_factory=dict)

    def junction(self, key: Hashable) -> str:
        """Reuse or allocate a local junction in the flat network.

        Parameters
        ----------
        key : Hashable
            Identity of a shared contact or a particular internal wire node.

        Returns
        -------
        str
            Net-qualified node name, stable across calls with the same key.
        """
        if key not in self._nodes:
            self._nodes[key] = f"{self.name}:{len(self._nodes) + 1}"
        return self._nodes[key]

    def terminal(self, node: str, kind: str, direction: str) -> str:
        """Register a unique port or leaf pin.

        Parameters
        ----------
        node : str
            Terminal name in the flat design.
        kind : str
            SPEF record type, ``*P`` for a port or ``*I`` for a cell pin.
        direction : str
            Terminal direction code, one of ``I``, ``O`` or ``B``.

        Returns
        -------
        str
            Registered node name for subsequent electrical connections.

        Raises
        ------
        ValueError
            The terminal already belongs to this network.
        """
        if node in self.terminals:
            raise ValueError(f"{self.name}: duplicate terminal {node}")
        self.terminals[node] = (kind, direction)
        return node

    def append(self, fragment: Fragment, mapping: dict[str, str]) -> None:
        """Copy an extracted network into this instance's flat namespace.

        Parameters
        ----------
        fragment : Fragment
            Reusable local RC network.
        mapping : dict
            Local terminal names mapped to resolved contacts. Extended in
            place with fresh names for this copy's internal nodes.
        """
        for node, capacitance in fragment.capacitances.items():
            self.caps[self._remap(node, mapping)] += capacitance
        for a, b, resistance in fragment.resistors:
            left = self._remap(a, mapping)
            right = self._remap(b, mapping)
            self.resistors.append((left, right, resistance))

    def _remap(self, node: str, mapping: dict[str, str]) -> str:
        """Reuse contacts and allocate each unseen internal node once.

        Parameters
        ----------
        node : str
            Terminal or internal node in the original fragment.
        mapping : dict
            Contact and node names for this fragment copy only. A new
            internal node is recorded when first encountered.

        Returns
        -------
        str
            Corresponding node in this copy of the flat network.
        """
        if node not in mapping:
            mapping[node] = self.junction((len(self._nodes),))
        return mapping[node]

    def write(self, stream: TextIO) -> None:
        """Emit a distributed net after checking that every node is reachable.

        Parameters
        ----------
        stream : TextIO
            Open text destination for a complete distributed net record,
            including terminal, capacitance and resistance sections.

        Raises
        ------
        ValueError
            The network is missing all terminals or has an isolated component.
        """
        if not self.terminals:
            raise ValueError(f"{self.name}: no terminal after flattening")
        graph: defaultdict[str, list[str]] = defaultdict(list)
        for a, b, _ in self.resistors:
            graph[a].append(b)
            graph[b].append(a)
        todo = [next(iter(self.terminals))]
        reached: set[str] = set()
        while todo:
            node = todo.pop()
            if node not in reached:
                reached.add(node)
                todo.extend(graph[node])
        if set(self.terminals) | set(graph) | set(self.caps) != reached:
            raise ValueError(f"{self.name}: disconnected SPEF network")
        lines = [f"*D_NET {self.name} {sum(self.caps.values()):.12g}", "*CONN"]
        lines.extend(f"{kind} {node} {d}" for node, (kind, d) in self.terminals.items())
        lines.append("*CAP")
        lines.extend(f"{i} {n} {v:.12g}" for i, (n, v) in enumerate(self.caps.items(), 1))
        lines.append("*RES")
        lines.extend(f"{i} {a} {b} {r:.12g}" for i, (a, b, r) in enumerate(self.resistors, 1))
        lines.append("*END")
        stream.write("\n".join(lines) + "\n\n")
