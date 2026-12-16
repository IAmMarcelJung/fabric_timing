"""Copy distributed or intentionally ideal wires into sampled timing fixtures."""

from collections.abc import Mapping
from io import StringIO

from fabric_timing.tiles.parasitic_network import Fragment, Network, Resistor


class RouteWire:
    """Preserve the electrical contacts of a wire through terminal renaming.

    Parameters
    ----------
    net : str
        Logical net in the flattened source design.
    fragment : Fragment or None
        Matching normalized physical network. None leaves the wire ideal.
    """

    def __init__(self, net: str, fragment: Fragment | None) -> None:
        """Retain the source capacitances and resistor topology.

        Parameters
        ----------
        net : str
            Name in the source Verilog.
        fragment : Fragment or None
            Local extracted net, if supplied.
        """
        self.net = net
        self.fragment = fragment
        self.caps = fragment.capacitances if fragment else {}
        self.resistors: list[Resistor] = fragment.resistors if fragment else []

    def emit(
        self,
        lines: list[str],
        terminals: Mapping[str, str],
        name: str | None = None,
        rename: dict[str, str] | None = None,
    ) -> None:
        """Write a copy in the fixture namespace using the shared SPEF writer.

        Parameters
        ----------
        lines : list
            Destination SPEF records.
        terminals : mapping
            Port and cell contacts with their directions.
        name, rename : optional
            New wire name and mapping for a sampled path copy.
        """
        mapping = dict(rename) if rename is not None else {t: t for t in terminals}
        network = Network(name or self.net)
        for terminal, direction in terminals.items():
            node = mapping[terminal]
            network.terminal(node, "*I" if ":" in node else "*P", direction[0].upper())
        if self.fragment:
            if self.fragment.connections.keys() != terminals.keys():
                raise ValueError(f"{self.net}: SPEF contacts disagree with the mapped netlist")
            network.append(self.fragment, mapping)
        else:
            # Explicit zero-ohm contacts keep original pin loads and let STA
            # distinguish omitted wiring from a disconnected extracted branch.
            source, *loads = network.terminals
            network.resistors.extend((source, load, 0.0) for load in loads)
            self.resistors = network.resistors
        stream = StringIO()
        network.write(stream)
        lines.append(stream.getvalue().rstrip())
