"""Reconcile local SPEF contacts with the flattened structural netlist.

The parent is visited first, so every routed tile contact is known when its
child port is visited. A routed contact must be matched exactly where the
netlist places it. Only wires without parent extraction get ideal junctions.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from fabric_timing.tiles.parasitic_network import Network, header
from fabric_timing.tiles.verilog_parser import Module

if TYPE_CHECKING:
    from fabric_timing.tiles.tile_connectivity import BitKey, TileConnectivity


class Stitcher:
    """Combine the extracted fragments of one design into flat RC networks.

    Parameters
    ----------
    design : TileConnectivity
        Linked modules, port bindings and allocated Verilog names.

    Notes
    -----
    A parent ``*I`` terminal and its corresponding child ``*P`` become one
    internal node. Two different uses of a tile have distinct internal nodes.
    """

    def __init__(self, design: TileConnectivity) -> None:
        """Create a fresh set of networks for a single rendering.

        Parameters
        ----------
        design : TileConnectivity
            Linked design supplying local RC fragments and flat names.
        """
        self.design = design
        self.networks: dict[str, Network] = {}
        self.contacts: dict[BitKey, str] = {}
        self.matched: set[BitKey] = set()
        self.extracted: dict[str, set[str]] = {}

    def write(self, path: Path) -> None:
        """Resolve contacts, validate coverage and emit a flat SPEF.

        Parameters
        ----------
        path : Path
            Destination SPEF in pF and ohms.

        Raises
        ------
        ValueError
            A pin or net does not match the Verilog, an extracted contact
            cannot be paired or a merged RC network is disconnected.
        """
        for owner, module in self.design.modules.items():
            self._append_module(owner, module)
        self._attach_unrouted()
        missing = self.contacts.keys() - self.matched
        if missing:
            raise ValueError(f"Missing tile SPEF contact {min(missing)}")
        with path.open("w") as stream:
            stream.write(header(self.design.top.name))
            for network in self.networks.values():
                network.write(stream)

    def _append_module(self, owner: str, module: Module) -> None:
        """Copy each local fragment, remapping its terminals before its RC.

        Parameters
        ----------
        owner : str
            Instance name for this copy, or an empty string for the parent.
        module : Module
            Local Verilog declarations and connections used to validate
            each extracted net and port.

        Raises
        ------
        ValueError
            A local net is undeclared or an extracted terminal disagrees
            with its Verilog binding.
        """
        ids = self.design.local_ids[module.name]
        routed = self.extracted.setdefault(module.name, set())
        pins = module.port_bits()
        for fragment in self.design.fragments[module.name]:
            if fragment.name not in ids:
                raise ValueError(f"{module.name}: unknown SPEF net {fragment.name}")
            net = self.design.net(owner, fragment.name)
            if net in ("1'b0", "1'b1"):
                continue
            routed.add(ids[fragment.name])
            if net not in self.networks:
                self.networks[net] = Network(net)
            network = self.networks[net]
            names = {}
            for node, (kind, direction) in fragment.connections.items():
                if kind == "*P":
                    if (
                        node not in pins
                        or self.design.net(owner, node) != net
                        or pins[node] != direction
                    ):
                        raise ValueError(
                            f"{module.name}: wrong SPEF port {node} on {fragment.name}"
                        )
                    names[node] = self._port(network, owner, node, direction)
                else:
                    names[node] = self._instance(network, owner, fragment.name, node, direction)
            network.append(fragment, names)

    def _port(self, network: Network, owner: str, node: str, direction: str) -> str:
        """Expose a parent port or bind a child port to its parent junction.

        Parameters
        ----------
        network : Network
            Flat network receiving the port or contact.
        owner : str
            Tile instance name or an empty string for the parent.
        node : str
            Local port bit from the SPEF ``*P`` record.
        direction : str
            SPEF direction code of the validated port.

        Returns
        -------
        str
            Flat terminal name for a top port, or the extracted or ideal
            junction joining the child to its parent.

        Raises
        ------
        ValueError
            The parent has an extracted wire but lacks the expected contact.
        """
        if not owner:
            return network.terminal(network.name, "*P", direction)
        if (owner, node) in self.contacts:
            self.matched.add((owner, node))
            return self.contacts[owner, node]
        bit = self.design.bonds.get((owner, node))
        if bit in self.design.parent_ids and (
            self.design.parent_ids[bit] in self.extracted[self.design.top.name]
        ):
            raise ValueError(f"Parent SPEF misses {owner}:{node} on {bit}")
        return self._ideal(network, owner, node)

    def _instance(
        self, network: Network, owner: str, local_net: str, node: str, direction: str
    ) -> str:
        """Check an instance pin and distinguish tile contacts from leaf terminals.

        Parameters
        ----------
        network : Network
            Flat network receiving this connection.
        owner : str
            Containing tile instance, or an empty string at the parent level.
        local_net : str
            Net name in the containing module's SPEF.
        node : str
            Local instance and pin separated by a colon.
        direction : str
            SPEF direction code for the instance pin.

        Returns
        -------
        str
            A junction to match with the tile's port, or a terminal using
            the flattened leaf instance name.

        Raises
        ------
        ValueError
            The instance is unknown or its pin disagrees with the netlist.
        """
        module = self.design.modules[owner]
        inst, separator, pin = node.rpartition(":")
        cell = module.instances.get(inst)
        if not separator or not cell:
            raise ValueError(f"{module.name}: unknown SPEF cell {node}")
        if not owner and inst in self.design.modules:
            bit = self.design.bonds.get((inst, pin))
            if (
                bit is None
                or self.design.net("", bit) != network.name
                or self.design.pin_directions[cell.kind][pin] != direction
            ):
                raise ValueError(f"Invalid tile contact {node} on {local_net}")
            contact = network.junction((inst, pin))
            self.contacts[inst, pin] = contact
            return contact
        bits = cell.connections.get(pin, ())
        if bits != (local_net,) and not any(
            self.design.net(owner, b) == network.name for b in bits
        ):
            raise ValueError(f"{module.name}: {node} does not connect to {local_net}")
        label = self.design.cells[owner, inst]
        return network.terminal(f"{label}:{pin}", "*I", direction)

    def _ideal_ports(self) -> dict[BitKey, tuple[str, str]]:
        """Attach unextracted tile wires to their available parent contacts.

        Returns
        -------
        dict
            First contact and direction by tile instance and local wire.
            Multiple ports on a passive feedthrough are joined with zero
            ohms only when the tile omitted that entire local net.
        """
        contacts: dict[BitKey, tuple[str, str]] = {}
        for owner, module in self.design.modules.items():
            if not owner:
                continue
            ids = self.design.local_ids[module.name]
            for pin, direction in self.design.pin_directions[module.name].items():
                if ids[pin] in self.extracted[module.name]:
                    continue
                net = self.design.net(owner, pin)
                if net not in self.networks:
                    continue
                network = self.networks[net]
                target = self._port(network, owner, pin, direction)
                key = owner, ids[pin]
                anchor, prior = contacts.setdefault(key, (target, direction))
                if anchor != target:
                    network.resistors.append((anchor, target, 0.0))
                if prior != direction:
                    contacts[key] = anchor, "B"
        return contacts

    def _attach_unrouted(self) -> None:
        """Keep known loads on ideal wires or at the boundary of an unrouted tile.

        A missing terminal in an extracted local net is an error. An absent
        local net can still join the adjacent extracted wire with zero ohms.

        Raises
        ------
        ValueError
            A known load is missing from an extracted net or cannot be
            attached through a tile port.
        """
        for bit, direction in self.design.external.items():
            if bit in self.networks and bit not in self.networks[bit].terminals:
                self.networks[bit].terminal(bit, "*P", direction)
        ports = self._ideal_ports()
        for (owner, inst), label in self.design.cells.items():
            module = self.design.modules[owner]
            for pin, bits in module.instances[inst].connections.items():
                for bit in bits:
                    net = self.design.net(owner, bit)
                    terminal = f"{label}:{pin}"
                    if net not in self.networks or terminal in self.networks[net].terminals:
                        continue
                    local = self.design.local_ids[module.name][bit]
                    if local in self.extracted[module.name] or (
                        owner and (owner, local) not in ports
                    ):
                        raise ValueError(f"{net}: missing SPEF pin {terminal}")
                    network = self.networks[net]
                    if owner:
                        target, direction = ports[owner, local]
                    else:
                        # The directions of bare top cells come from Liberty.
                        target, direction = self._ideal(network, owner, bit), "B"
                    network.terminal(terminal, "*I", direction)
                    network.resistors.append((target, terminal, 0.0))

    def _ideal(self, network: Network, owner: str, pin: str) -> str:
        """Share a parent wire's ideal node while keeping open pins isolated.

        Parameters
        ----------
        network : Network
            Flat network that allocates any new internal junction.
        owner : str
            Tile instance name or an empty string for a parent wire.
        pin : str
            Local port bit or parent wire bit without an extracted contact.

        Returns
        -------
        str
            Top port name for an external wire, a shared junction for an
            internal parent wire, or a distinct node for an open tile pin.
        """
        bit = self.design.bonds.get((owner, pin)) if owner else pin
        parent = self.design.parent_ids.get(bit) if bit is not None else None
        if parent in self.design.extern_ids:
            return network.name
        return network.junction(("ideal", parent) if parent else ("open", owner, pin))
