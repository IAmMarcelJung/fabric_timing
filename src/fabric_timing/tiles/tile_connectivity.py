"""Resolve Verilog connectivity and allocate one namespace for the flat design.

A local identifier is qualified by its tile instance. The empty owner denotes
the parent. Logical aliasing is independent of resistive contact stitching.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, TypeAlias

from fabric_timing.tiles.rc_stitching import Stitcher
from fabric_timing.tiles.spef_parser import read_spef
from fabric_timing.tiles.tile_metadata import TileMetadata
from fabric_timing.tiles.verilog_parser import Module, escaped, read_module

if TYPE_CHECKING:
    from fabric_timing.tiles.tile_assembly import Assembly

BitKey: TypeAlias = tuple[str, str]


def _unique(name: str, used: set[str]) -> str:
    """Reserve a flat identifier, numbering collisions in traversal order.

    Parameters
    ----------
    name : str
        Proposed net or instance name before replacing punctuation.
    used : set of str
        Names already reserved in the top module. The result is added in place.

    Returns
    -------
    str
        Sanitized name with a numeric suffix if the base was already taken.
    """
    base = re.sub(r"[^a-zA-Z0-9_$]", "_", name)
    if base[0].isdigit():
        base = "_" + base
    candidate = base
    index = 0
    while candidate in used:
        index += 1
        candidate = f"{base}__{index}"
    used.add(candidate)
    return candidate


class TileConnectivity:
    """Track net aliases, distinct tile contacts and final leaf names.

    Parameters
    ----------
    src : Assembly
        One corner's parent and child views.

    Notes
    -----
    A passive tile can connect two ports logically while retaining resistance
    between them. Record the parent's ideal wires before merging child aliases
    so both endpoints of that resistance remain distinguishable.
    """

    def __init__(self, src: Assembly) -> None:
        """Read each unique tile once and bind each instance separately.

        Parameters
        ----------
        src : Assembly
            Parent and tile files selected for this extraction corner.
        """
        self.top = read_module(src.netlist, src.top)
        self.external = self.top.port_bits()
        self.modules = {"": self.top}
        self.fragments = {src.top: read_spef(src.spef, src.top)}
        self.links: dict[BitKey, BitKey] = {}
        self.bonds: dict[BitKey, str] = {}
        self.pin_directions: dict[str, dict[str, str]] = {}
        for a, b in self.top.aliases:
            self._join(("", a), ("", b))
        self.parent_ids = {
            bit: self._root(("", bit))[1] for n in self.top.widths for bit in self.top.bits(n)
        }
        self.local_ids = {self.top.name: self.parent_ids}
        self.extern_ids = {self.parent_ids[n] for n in self.external}
        self._bind_tiles(src)
        self.nets: dict[BitKey, str] = {}
        self.used = set(self.external) | set(self.top.ports)
        self.cells: dict[BitKey, str] = {}
        self._reserve_names()

    def _bind_tiles(self, src: Assembly) -> None:
        """Connect tile ports by declared bit order, then union internal aliases.

        Empty connections stay open. Any populated connection must provide
        exactly one bit for each bit declared on the tile port.

        Parameters
        ----------
        src : Assembly
            Tile views keyed by the module names instantiated in the parent.

        Raises
        ------
        ValueError
            A tile contains a nested tile, a port binding is invalid or no
            configured tile matches an instance in the parent.
        """
        modules: dict[str, Module] = {}
        for owner, inst in self.top.instances.items():
            kind = inst.kind
            if kind not in src.tiles:
                continue  # Library cells remain in the parent.
            if kind not in modules:
                tile = src.tiles[kind]
                module = read_module(tile.netlist, kind)
                if kind == src.top or any(i.kind in src.tiles for i in module.instances.values()):
                    raise ValueError(f"{kind}: nested tiles require flattened tile views")
                modules[kind] = module
                self.local_ids[kind] = self._local_ids(module)
                self.fragments[kind] = read_spef(tile.spef, kind)
                self.pin_directions[kind] = module.port_bits()
            module = self.modules[owner] = modules[kind]
            for port, bits in inst.connections.items():
                if port not in module.ports:
                    raise ValueError(f"{owner}: unknown {kind} port {port}")
                if not bits:
                    continue
                names = module.bits(port)
                if len(names) != len(bits):
                    raise ValueError(f"{owner}.{port}: expected {len(names)} bits, got {len(bits)}")
                for pin, net in zip(names, bits):
                    self.bonds[owner, pin] = net
                    self._join((owner, pin), ("", net))
        if src.tiles and len(self.modules) == 1:
            raise ValueError(f"No configured tile instances in {src.top}")
        for owner, module in self.modules.items():
            if owner:
                for a, b in module.aliases:
                    self._join((owner, a), (owner, b))

    @staticmethod
    def _local_ids(module: Module) -> dict[str, str]:
        """Group wire aliases before tile ports merge into parent nets.

        Parameters
        ----------
        module : Module
            One tile type shared by all its instances.

        Returns
        -------
        dict
            Local wire bit to local representative. This mapping determines
            if a tile supplied a distributed net, independently of any
            extraction on a neighboring instance sharing the flat net.
        """
        aliases: defaultdict[str, list[str]] = defaultdict(list)
        for left, right in module.aliases:
            aliases[left].append(right)
            aliases[right].append(left)
        names = {bit: bit for name in module.widths for bit in module.bits(name)}
        seen: set[str] = set()
        for start in aliases:
            if start in seen:
                continue
            pending = [start]
            while pending:
                bit = pending.pop()
                if bit in seen:
                    continue
                seen.add(bit)
                if bit in names:
                    names[bit] = start
                pending.extend(aliases[bit])
        return names

    def _reserve_names(self) -> None:
        """Preserve external pin names and keep leaf labels distinct from wires.

        Raises
        ------
        ValueError
            Two external bits share a net or a top port resolves to a constant.
        """
        for bit in self.external:
            key = self._root(("", bit))
            if key in self.nets or self._constant(key):
                raise ValueError(f"Shorted or constant external port {bit}")
            self.nets[key] = bit
        for owner, module in self.modules.items():
            for inst in module.instances:
                if not owner and inst in self.modules:
                    continue
                label = f"{owner}__{inst}" if owner else inst
                self.cells[owner, inst] = _unique(label, self.used)

    @staticmethod
    def _constant(key: BitKey) -> bool:
        """Recognize the two scalar logic literals emitted by the reader.

        Parameters
        ----------
        key : tuple of str
            Instance owner and local bit name or literal.

        Returns
        -------
        bool
            True for a single-bit zero or one in any instance.
        """
        return key[1] in ("1'b0", "1'b1")

    def _root(self, key: BitKey) -> BitKey:
        """Find a net representative and shorten its alias chain in place.

        Parameters
        ----------
        key : tuple of str
            Instance owner and local bit whose aliases should be followed.

        Returns
        -------
        tuple of str
            Owner and bit representing the entire set of connected names.
        """
        while key in self.links:
            target = self.links[key]
            self.links[key] = self.links.get(target, target)
            key = target
        return key

    def _join(self, a: BitKey, b: BitKey) -> None:
        """Merge two sets of bit names, keeping a constant as representative.

        Parameters
        ----------
        a : tuple of str
            Owner and bit on one side of an assignment or port binding.
        b : tuple of str
            Owner and bit on the other side. Its representative takes
            precedence when neither side is constant.

        Raises
        ------
        ValueError
            The proposed connection would short logic zero to logic one.
        """
        a, b = self._root(a), self._root(b)
        if a == b:
            return
        if self._constant(a):
            a, b = b, a
            if self._constant(a) and a[1] != b[1]:
                raise ValueError("Shorted logic constants")
        self.links[a] = b

    def net(self, owner: str, bit: str) -> str:
        """Return the flat net name or literal shared by this bit's aliases.

        Parameters
        ----------
        owner : str
            Tile instance name or the empty string for a parent bit.
        bit : str
            Local scalar bit, including any index.

        Returns
        -------
        str
            The same identifier is used in the Verilog and SPEF.
        """
        key = self._root((owner, bit))
        if self._constant(key):
            return key[1]
        if key not in self.nets:
            prefix, name = key
            self.nets[key] = _unique(f"{prefix}__{name}" if prefix else name, self.used)
        return self.nets[key]

    def write_netlist(self, path: Path) -> None:
        """Write scalar internal wires and named leaf connections.

        Parameters
        ----------
        path : Path
            Destination Verilog file. The top module retains its original
            port names, ranges and order.
        """
        # Allocate names before declarations so the wires include unused bits.
        for owner, module in self.modules.items():
            for base in module.widths:
                for bit in module.bits(base):
                    self.net(owner, bit)
        with path.open("w") as stream:
            for line in self.top.declarations():
                print(line, file=stream)
            for net in self.nets.values():
                if net not in self.external:
                    print(f"  wire {net};", file=stream)
            for (owner, inst), label in self.cells.items():
                cell = self.modules[owner].instances[inst]
                pins = []
                for pin, bits in cell.connections.items():
                    names = [self.net(owner, bit) for bit in bits]
                    expr = ", ".join(names)
                    if len(names) > 1:
                        expr = "{" + expr + "}"
                    if names:
                        pins.append(f".{escaped(pin)}({expr})")
                print(f"  {escaped(cell.kind)} {label} (" + ", ".join(pins) + ");", file=stream)
            print("endmodule", file=stream)

    def metadata(self) -> TileMetadata:
        """Recover tile ownership from the identifiers allocated by write_netlist.

        Returns
        -------
        TileMetadata
            Original tile contacts and local names mapped to the flat view.
        """
        if len(self.modules) == 1:
            return TileMetadata()
        # Reuse the tuple keys for internal wires. Aliases, including bonded
        # ports, are stored separately and must resolve to the same flat name.
        local = {key: flat for key, flat in self.nets.items() if key[0]}
        for key in self.links:
            if key[0] and not self._constant(key):
                root = self._root(key)
                local[key] = root[1] if self._constant(root) else self.nets[root]
        contacts: defaultdict[str, set[str]] = defaultdict(set)
        for key in self.bonds:
            net = local[key]
            if net in self.external:
                contacts[net].add(key[0])
        return TileMetadata(
            cell_owners={name: owner for (owner, _), name in self.cells.items() if owner},
            tile_types={owner: module.name for owner, module in self.modules.items() if owner},
            local_nets=local,
            port_owners={pin: tuple(sorted(owners)) for pin, owners in contacts.items()},
        )

    def ideal_terminals(self) -> frozenset[str]:
        """Identify flattened pins on wires wholly inside omitted RC views.

        Returns
        -------
        frozenset of str
            OpenSTA names eligible for intentional ideal-wire treatment.
            A wire touching any supplied view still needs clock annotation,
            even when the file accidentally omits its entire net record.
        """
        if all(self.fragments.values()) or not any(self.fragments.values()):
            return frozenset()
        # Check all connected hierarchy levels before accepting ideal wires.
        # Flattening can rename instances or join passive port aliases.
        extracted = {
            self.net(owner, bit)
            for owner, module in self.modules.items()
            if self.fragments[module.name]
            for base in module.widths
            for bit in module.bits(base)
        }
        terminals = set(self.external) - extracted
        for (owner, inst), label in self.cells.items():
            module = self.modules[owner]
            if self.fragments[module.name]:
                continue
            for pin, bits in module.instances[inst].connections.items():
                if bits and all(self.net(owner, b) not in extracted for b in bits):
                    terminals.add(f"{label}/{pin}")
        return frozenset(terminals)

    def write_spef(self, path: Path) -> None:
        """Stitch the component parasitics using the allocated leaf labels.

        Parameters
        ----------
        path : Path
            Destination for the flat SPEF matching the emitted Verilog.
        """
        Stitcher(self).write(path)
