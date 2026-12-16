"""Read distributed SPEF fragments and normalize their values to pF and ohms."""

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from fabric_timing.tiles.parasitic_network import Fragment, Resistor, Terminal
from fabric_timing.tiles.view_io import load


@dataclass(frozen=True)
class _NameMap:
    """Resolve names with the delimiter and numeric aliases of one SPEF file.

    Parameters
    ----------
    delimiter : str
        Separator between a base name and its terminal or node suffix.
    names : dict
        Local numeric references mapped to their expanded base names.
    bus : str
        Pair of characters surrounding numeric bus indices.
    """

    delimiter: str
    names: dict[str, str]
    bus: str

    def resolve(self, token: str) -> str:
        """Expand a SPEF name using the current file's map and delimiter.

        Parameters
        ----------
        token : str
            Literal name or mapped numeric reference with an optional suffix.

        Returns
        -------
        str
            Unescaped name with a colon separating the base from its pin or
            internal node suffix, when present.
        """
        name, sep, pin = token.partition(self.delimiter)
        try:
            base = self.names[name] if name.startswith("*") else name
            if pin.startswith("*"):
                pin = self.names[pin]
        except KeyError as exc:
            raise ValueError(f"Unknown SPEF name-map reference in {token}") from exc
        expanded = (base + (":" + pin if sep else "")).replace("\\", "")
        if self.bus == "[]":
            return expanded
        left, right = map(re.escape, self.bus)
        return re.sub(left + r"(\d+)" + right, r"[\1]", expanded)


def _unit(header: dict[str, str], kind: str, factors: dict[str, float]) -> float:
    """Convert the SPEF scale and engineering unit to a single multiplier.

    Parameters
    ----------
    header : dict
        SPEF header fields keyed by their leading asterisk and keyword.
    kind : str
        Quantity code, such as ``C`` for capacitance or ``R`` for resistance.
    factors : dict
        Uppercase unit names mapped to the desired base-unit multipliers.

    Returns
    -------
    float
        Factor for converting one raw SPEF value to pF or ohms.

    Raises
    ------
    ValueError
        The unit is missing, unsupported or has a nonpositive scale.
    """
    record = header.get("*" + kind + "_UNIT", "").upper().split()
    if len(record) != 2 or record[1] not in factors or not float(record[0]) > 0:
        raise ValueError(f"Unknown {kind} unit {record!r}")
    return float(record[0]) * factors[record[1]]


def read_spef(path: Path | None, design: str) -> list[Fragment]:
    """Parse the distributed nets of a single extracted design.

    Parameters
    ----------
    path : Path or None
        Plain or compressed file. None denotes a view without extraction.
    design : str
        Expected module name in the design header.

    Returns
    -------
    list of Fragment
        Nets in file order. With no file the list is empty.

    Raises
    ------
    ValueError
        The design, units, pin capacitance policy or distributed network
        records disagree with the supported OpenRCX representation.
    """
    if path is None:
        return []
    text = re.sub(r"(?m)(?:^|[ \t]+)//[^\n]*", "", load(path))
    preamble, *nets = re.split(r"^\s*\*D_NET\s+", text, flags=re.MULTILINE)
    header = dict(re.findall(r"^\s*(\*[A-Z_]+)[ \t]+([^\n]+)", preamble, re.MULTILINE))
    if header.get("*DESIGN", "").strip(' "') != design:
        raise ValueError(f"{path}: wrong SPEF design for {design}")
    if any(value != "NONE" for value in re.findall(r'\bPIN_CAP\s+([^"\s]+)', preamble)):
        raise ValueError(f"{path}: pin capacitance must be supplied by Liberty only")
    if not nets or "*R_NET" in preamble:
        raise ValueError(f"{path}: expected distributed *D_NET records")
    cscale = _unit(header, "C", {"PF": 1.0, "FF": 1e-3, "NF": 1e3})
    rscale = _unit(header, "R", {"OHM": 1.0, "KOHM": 1e3, "MOHM": 1e-3})
    delimiter = header.get("*DELIMITER", ":").strip()
    bus = "".join(header.get("*BUS_DELIMITER", "[]").split())
    if not delimiter or len(bus) != 2:
        raise ValueError(f"{path}: unsupported SPEF delimiters")
    names = dict(re.findall(r"^\s*(\*\d+)\s+(\S+)", preamble, re.MULTILINE))

    aliases = _NameMap(delimiter, names, bus)
    seen: set[str] = set()
    result = []
    for block in nets:
        lines = block.splitlines()
        name, total = lines[0].split()
        name = aliases.resolve(name)
        if name in seen:
            raise ValueError(f"{path}: repeated *D_NET {name}")
        seen.add(name)
        fragment = _fragment(path, name, lines[1:], aliases, cscale, rscale)
        measured = sum(fragment.capacitances.values())
        if not math.isclose(measured, float(total) * cscale, rel_tol=1e-4, abs_tol=1e-7):
            raise ValueError(f"{path}: capacitance mismatch on {name}")
        if not fragment.connections or any(
            not math.isfinite(r) or r < 0 for _, _, r in fragment.resistors
        ):
            raise ValueError(f"{path}: invalid RC network on {name}")
        result.append(fragment)
    return result


def _fragment(
    path: Path,
    name: str,
    lines: list[str],
    aliases: _NameMap,
    cscale: float,
    rscale: float,
) -> Fragment:
    """Parse a net body and ground each listed coupling on its local node.

    Parameters
    ----------
    path : Path
        Source file used in diagnostics.
    name : str
        Expanded name of the distributed net.
    lines : list of str
        Net records following the ``*D_NET`` header, including ``*END``.
    aliases : _NameMap
        Numeric names and delimiters from the current file.
    cscale, rscale : float
        Multipliers converting raw capacitance to pF and resistance to ohms.

    Returns
    -------
    Fragment
        Local terminals, per-node grounded capacitance and resistor endpoints.

    Raises
    ------
    ValueError
        Records are incomplete or unsupported, or a nonzero capacitance
        lacks a unique local endpoint.

    Notes
    -----
    OpenRCX lists a coupled capacitor on both nets. Resolve its local endpoint
    only after reading the resistors, which identify internal wire nodes.
    """
    connections: dict[str, Terminal] = {}
    values: list[tuple[list[str], float]] = []
    resistors: list[Resistor] = []
    section = None
    for line in lines:
        words = line.split()
        if not words or line.strip().startswith("//"):
            continue
        if words[0] == "*END":
            break
        if words[0] in {"*CONN", "*CAP", "*RES"}:
            section = words[0]
        elif section == "*CONN" and len(words) >= 3 and words[0] in {"*I", "*P"}:
            terminal = aliases.resolve(words[1])
            if terminal in connections or words[2] not in {"I", "O", "B"}:
                raise ValueError(f"{path}: invalid terminal {terminal} in {name}")
            connections[terminal] = (words[0], words[2])
        elif section == "*CAP" and len(words) in {3, 4}:
            values.append(
                ([aliases.resolve(key) for key in words[1:-1]], float(words[-1]) * cscale)
            )
        elif section == "*RES" and len(words) == 4:
            resistors.append(
                (aliases.resolve(words[1]), aliases.resolve(words[2]), float(words[-1]) * rscale)
            )
        else:
            raise ValueError(f"{path}: unsupported record on {name}: {line}")
    else:
        raise ValueError(f"{path}: missing *END on {name}")
    internal = {n for a, b, _ in resistors for n in (a, b)} | connections.keys()
    cap: defaultdict[str, float] = defaultdict(float)
    for nodes, value in values:
        if value == 0:
            continue
        local = [n for n in nodes if n in internal]
        if len(local) != 1 or not math.isfinite(value) or value < 0:
            raise ValueError(f"{path}: bad capacitance on {name}, {nodes}")
        cap[local[0]] += value
    return Fragment(name, connections, dict(cap), resistors)
