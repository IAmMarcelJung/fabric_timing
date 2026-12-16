"""Read the nominal OpenRCX SPEFs and stitch electrical contacts across tiles."""

import hashlib
import math
import re
from collections import defaultdict
from collections.abc import Collection, Container, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import TypeAlias

from examples.owas.source.layout_inputs import Tile, require
from examples.owas.source.physical_data import payload
from examples.owas.source.tile_binding import PinGraph
from fabric_timing.programmable.liberty_tables import CellPins

# Preserve the original decimal resistance text when emitting records.
Resistor: TypeAlias = tuple[str, str, str]


def _mapped_name(names: Mapping[str, str], match: re.Match[str]) -> str:
    """Look up one numeric SPEF identifier during regular-expression substitution.

    Parameters
    ----------
    names : Mapping[str, str]
        Name map after binding recovered cell names.
    match : re.Match[str]
        Reference containing the numeric identifier in the first capture group.

    Returns
    -------
    str
        Corresponding local cell or electrical net name.
    """
    return names[match[1]]


def total_pf(caps: Mapping[str, float]) -> float:
    """Sum wire capacitances in extraction order.

    Parameters
    ----------
    caps : Mapping[str, float]
        Grounded parasitic load at each node, in pF.

    Returns
    -------
    float
        Total wire load in pF, excluding cell input loads.
    """
    # Preserve the extraction record order independently of Python's sum() implementation.
    total = 0.0
    for value in caps.values():
        total += value
    return total


@dataclass
class Fragment:
    """One local portion of an electrical net.

    Attributes
    ----------
    caps : dict[str, float]
        Grounded capacitance by node in pF.
    resistors : list[Resistor]
        Endpoints and decimal resistance in ohms.
    contacts : set[str]
        Instance pins and ports available to join adjacent fragments.
    """

    caps: dict[str, float]
    resistors: list[Resistor]
    contacts: set[str]

    @classmethod
    def parse(cls, body: str, names: Mapping[str, str]) -> "Fragment":
        """Resolve local capacitor ownership and validate the net total.

        Parameters
        ----------
        body : str
            SPEF block following the D_NET keyword.
        names : Mapping[str, str]
            Numeric name map after any layout binding.

        Returns
        -------
        Fragment
            Local RC records with coupling grounded on the owning net.
        """
        net_id, total = body.split("\n", 1)[0].split()
        expanded = re.sub(r"\*(\d+)", partial(_mapped_name, names), body)
        _, contents = expanded.split("*CONN\n")
        pins, contents = contents.split("*CAP\n")
        caps, contents = contents.split("*RES\n")
        resistors, _ = contents.split("*END", 1)
        contacts = {s.split()[1] for s in pins.splitlines() if s.strip()}
        owned = set(contacts)
        segments: list[Resistor] = []
        for line in resistors.splitlines():
            if line.strip():
                _, a, b, resistance = line.split()
                require(
                    math.isfinite(float(resistance)) and float(resistance) >= 0,
                    f"{net_id}: invalid resistance",
                )
                owned.update((a, b))
                segments.append((a, b, resistance))
        grounded: defaultdict[str, float] = defaultdict(float)
        for line in caps.splitlines():
            if not line.strip():
                continue
            fields = line.split()
            value = float(fields[-1])
            require(
                math.isfinite(value) and value >= 0 and len(fields) in (3, 4),
                f"{net_id}: invalid capacitance",
            )
            if not value:
                continue
            # OpenRCX lists coupling once on each net. Each net sees one
            # grounded contribution at its own node, with a multiplier of one.
            nodes = [n for n in fields[1:-1] if n in owned]
            require(len(nodes) == 1, f"{net_id}: ambiguous capacitor {line}")
            grounded[nodes[0]] += value
        require(
            abs(total_pf(grounded) - float(total)) < 1e-5,
            f"{net_id}: inconsistent total capacitance",
        )
        return cls(grounded, segments, contacts)


class Spef:
    """Indexed nominal OpenRCX extraction.

    Attributes
    ----------
    header : str
        SPEF metadata, including units and pin-capacitance convention.
    names, bodies : dict[str, str]
        Numeric identifiers mapped to design names and raw net blocks.
    """

    header: str
    names: dict[str, str]
    bodies: dict[str, str]

    def __init__(self, path: Path, name: str, checksum: str | None = None) -> None:
        """Validate the extraction and index its records before expansion.

        Parameters
        ----------
        path : Path
            Top-level or tile SPEF.
        name : str
            Expected design in the header.
        checksum : str, optional
            Expected SHA-256 digest of the original byte stream.
        """
        data = payload(path)
        if checksum:
            require(hashlib.sha256(data).hexdigest() == checksum, f"{path}: checksum mismatch")
        text = data.decode().replace("\r\n", "\n")
        self.header, contents = text.split("*NAME_MAP", 1)
        for entry in (f'*DESIGN "{name}"', "*C_UNIT 1 PF", "*R_UNIT 1 OHM", "*T_UNIT 1 NS"):
            require(entry in self.header.splitlines(), f"{path}: expected {entry}")
        require('"PIN_CAP NONE"' in self.header, f"{path}: pin capacitance must be excluded")
        name_map, *bodies = contents.split("*D_NET ")
        self.names = dict(re.findall(r"^\*(\d+) (\S+)$", name_map, re.MULTILINE))
        self.bodies = {}
        for body in bodies:
            key = body.split(" ", 1)[0].removeprefix("*")
            require(key in self.names and key not in self.bodies, f"{path}: invalid net ID {key}")
            self.bodies[key] = body

    def bind(self, name: str, template: Tile, meta: CellPins) -> set[str]:
        """Translate tile identifiers into the recovered layout namespace.

        Parameters
        ----------
        name : str
            Tile type.
        template : Tile
            Recovered wiring for this tile type.
        meta : CellPins
            Pin directions for validation.

        Returns
        -------
        set[str]
            Unloaded inverter stubs omitted by OpenRCX.
        """
        layout = PinGraph.from_layout(name, template)
        source = PinGraph.from_spef(name, self.bodies, meta)
        mapping = layout.match(source)
        require(mapping.keys() <= self.names.keys(), f"{name}: incomplete SPEF name map")
        self.names.update(mapping)
        return layout.omitted

    def fragments(self, wanted: set[str]) -> dict[str, Fragment]:
        """Parse only the electrical nets required for the fixtures or port loads.

        Parameters
        ----------
        wanted : set[str]
            Resolved local net names.

        Returns
        -------
        dict[str, Fragment]
            Exactly one local network per requested net.
        """
        records: dict[str, Fragment] = {}
        for key, body in self.bodies.items():
            name = self.names[key]
            if name in wanted:
                require(name not in records, f"Repeated SPEF net {name}")
                records[name] = Fragment.parse(body, self.names)
        missing = wanted - records.keys()
        require(not missing, f"Missing SPEF nets {sorted(missing)[:5]}")
        return records


@dataclass
class Tree:
    """Assembled RC tree with separate physical taps on one logical net.

    Attributes
    ----------
    name : str
        Flat electrical net name.
    internal : dict[tuple[str, str], str]
        Physical contact keys and their unique SPEF node names.
    """

    name: str
    caps: dict[str, float] = field(default_factory=partial(defaultdict, float))
    resistors: list[Resistor] = field(default_factory=list)
    internal: dict[tuple[str, str], str] = field(default_factory=dict)

    def _node(self, owner: str, key: str) -> str:
        """Assign a stable internal node name on first contact.

        Parameters
        ----------
        owner, key : str
            Tile and local node, or a shared abutment identifier.

        Returns
        -------
        str
            Net-qualified node name used by all matching fragments.
        """
        return self.internal.setdefault((owner, key), f"{self.name}:{len(self.internal) + 1}")

    def append(
        self,
        fragment: Fragment,
        ports: Mapping[str, str] | None = None,
        owner: str | None = None,
        external: Container[str] = (),
    ) -> None:
        """Join a top-level wire or one tile fragment to this tree.

        Parameters
        ----------
        fragment : Fragment
            Local RC records.
        ports : Mapping[str, str], optional
            Tile pins mapped to original top-level wires.
        owner : str, optional
            Placed tile name. Omit for a top-level wire.
        external : Container[str]
            Ports with explicit top-level routing.
        """
        # Assign names lazily, preserving SPEF order and hence node identifiers.
        node = partial(self._resolve, fragment, ports, owner, external)
        for n, value in fragment.caps.items():
            self.caps[node(n)] += value
        self.resistors.extend((node(a), node(b), r) for a, b, r in fragment.resistors)

    def _resolve(
        self,
        fragment: Fragment,
        ports: Mapping[str, str] | None,
        owner: str | None,
        external: Container[str],
        name: str,
    ) -> str:
        """Map one local node to its distinct or physically shared flat contact.

        Parameters
        ----------
        fragment : Fragment
            Portion of the net owning this node.
        ports : Mapping[str, str] or None
            Original top-level connections for a placed tile.
        owner : str or None
            Placed tile, or None for routing above the tiles.
        external : Container[str]
            Ports with explicit top-level routing.
        name : str
            Local node name.

        Returns
        -------
        str
            Terminal or internal node in this assembled tree.
        """
        if name not in fragment.contacts:
            return self._node(owner or "top", name)
        if owner is None:
            if name == self.name:
                return name
            inst, pin = name.split(":")
            return self._node(inst, pin)
        if ":" in name:
            return owner + "__" + name
        if ports is None:
            raise ValueError(f"{owner}: missing tile port map")
        if ports[name] in external:
            # Match a routed top-level tap to the actual instance port.
            return self._node(owner, name)
        # Adjacent tiles meet directly. The original, unaliased net name
        # identifies this location even on a continuous row conductor.
        return self._node("abut", ports[name])

    def validate(self, terminals: Collection[str]) -> None:
        """Check that the RC network is one tree reaching every required pin.

        Parameters
        ----------
        terminals : Collection[str]
            Complete terminal names from the linked netlist.
        """
        adjacency: defaultdict[str, set[str]] = defaultdict(set)
        for a, b, _ in self.resistors:
            adjacency[a].add(b)
            adjacency[b].add(a)
        require(terminals, f"{self.name}: no electrical terminals")
        seen: set[str] = set()
        todo = [next(iter(terminals))]
        while todo:
            n = todo.pop()
            if n not in seen:
                seen.add(n)
                todo.extend(adjacency[n] - seen)
        required = set(terminals) | set(self.caps) | set(adjacency)
        require(seen == required, f"{self.name}: disconnected nodes {sorted(required - seen)[:4]}")
        require(len(self.resistors) == len(seen) - 1, f"{self.name}: expected a tree")
        require(
            seen <= (set(terminals) | set(self.internal.values())),
            f"{self.name}: unbound terminal in resistor network",
        )

    def emit(
        self,
        lines: list[str],
        terminals: Mapping[str, str],
        name: str | None = None,
        rename: dict[str, str] | None = None,
    ) -> None:
        """Append this net to a SPEF, optionally renaming it for an isolated copy.

        Parameters
        ----------
        lines : list[str]
            Destination SPEF records.
        terminals : Mapping[str, str]
            Original terminal directions.
        name : str, optional
            Net name for the copy.
        rename : dict[str, str], optional
            Terminal mapping, extended in place with internal nodes.
        """
        self.validate(terminals)
        name = name or self.name
        if rename is None:
            rename = {n: n for n in terminals}
        for node in self.internal.values():
            rename[node] = name + node[len(self.name) :]
        require(len(set(rename.values())) == len(rename), f"{name}: coincident terminals")
        lines.extend([f"*D_NET {name} {total_pf(self.caps):.10g}", "*CONN"])
        for terminal, direction in terminals.items():
            t = rename[terminal]
            lines.append(f"{'*P' if t == name else '*I'} {t} {direction[0].upper()}")
        lines.append("*CAP")
        lines.extend(f"{i} {rename[n]} {v:.10g}" for i, (n, v) in enumerate(self.caps.items(), 1))
        lines.append("*RES")
        lines.extend(
            f"{i} {rename[a]} {rename[b]} {r}" for i, (a, b, r) in enumerate(self.resistors, 1)
        )
        lines.extend(["*END", ""])
