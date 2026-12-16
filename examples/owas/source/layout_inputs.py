"""Read the interface, tile wiring and receiver loads of the routed b907341 layout.

This adapter accepts the specific netlist and Liberty dialects supplied with
the example. Its checks catch accidental changes of revision, PVT or units
before tying a register index or capacitance to a physical net.
"""

import hashlib
import json
import math
import re
from collections.abc import Iterator
from pathlib import Path
from typing import TypeAlias, TypedDict

from examples.owas.b907341 import B907341

Connections: TypeAlias = dict[str, str]
Instances: TypeAlias = dict[str, tuple[str, Connections]]
Ports: TypeAlias = dict[str, tuple[str, int]]
CellPins: TypeAlias = dict[str, dict[str, tuple[str, float]]]


class Tile(TypedDict):
    """GDS connectivity for one tile type, including passive port feedthroughs.

    Attributes
    ----------
    cells : Instances
        Local instance to its cell type and pin-to-net mapping.
    ports : dict[str, str]
        Expanded local port names and directions.
    aliases : Connections
        Electrically equivalent ports joined by a continuous conductor.
    """

    cells: Instances
    ports: dict[str, str]
    aliases: Connections


def require(condition: object, reason: str) -> None:
    """Reject invalid physical inputs even when Python assertions are disabled.

    Parameters
    ----------
    condition : object
        Invariant, matched expression or nonempty collection to check.
    reason : str
        Diagnostic including the offending cell, pin or file when applicable.

    Raises
    ------
    ValueError
        If the condition is false.
    """
    if not condition:
        raise ValueError(reason)


def fingerprint(value: object) -> str:
    """Hash a parsed topology independently of JSON whitespace and key order.

    Parameters
    ----------
    value : object
        JSON-compatible graph or endpoint selection.

    Returns
    -------
    str
        Hexadecimal SHA-256 digest.
    """
    payload = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def bits(port: str, width: int) -> list[str]:
    """Expand a vector in Verilog connection order, preserving scalar names.

    Parameters
    ----------
    port : str
        Base name without the range.
    width : int
        Number of bits in the port.

    Returns
    -------
    list[str]
        Names from the most significant bit down to bit zero.
    """
    return [port] if width == 1 else [f"{port}[{i}]" for i in reversed(range(width))]


def _expand(expr: str) -> list[str]:
    """Resolve the limited expression syntax used on routed tile ports.

    Parameters
    ----------
    expr : str
        Scalar name, escaped bit name, descending slice or concatenation.

    Returns
    -------
    list[str]
        Connected nets in textual bit order.
    """
    expr = re.sub(r"\s+|\\", "", expr)
    if expr.startswith("{") and expr.endswith("}"):
        return [v for field in expr[1:-1].split(",") for v in _expand(field)]
    if m := re.fullmatch(r"(\w+)\[(\d+):(\d+)\]", expr):
        require(int(m[2]) >= int(m[3]), f"Unsupported ascending part-select {expr}")
        return [f"{m[1]}[{j}]" for j in range(int(m[2]), int(m[3]) - 1, -1)]
    require(re.fullmatch(r"\w+(?:\[\d+\])?", expr), f"Unsupported connection {expr}")
    return [expr]


def layout(netlist: Path, lef: Path) -> tuple[Ports, Instances, float]:
    """Cross-check the routed macro against its abstract physical interface.

    Parameters
    ----------
    netlist : Path
        Routed Verilog netlist containing the 166 tile instances.
    lef : Path
        Macro LEF supplying signal directions and dimensions in microns.

    Returns
    -------
    ports : Ports
        Top-level direction and vector width by port group.
    top : Instances
        Tile types and pin connections by placed instance.
    area : float
        Rectangular macro area in square microns.
    """
    text = netlist.read_text()
    require(re.search(r"\bmodule\s+eFPGA\s*\(", text), f"{netlist}: expected module eFPGA")
    require(not re.search(r"^\s*assign\b", text, re.MULTILINE), "Unexpected top-level assign")
    ports: Ports = {
        pin: (direction, int(msb or 0) + 1)
        for direction, msb, pin in re.findall(
            r"^\s*(input|output)\s+(?:\[(\d+):0\]\s*)?(\w+)\s*;", text, re.MULTILINE
        )
    }
    top: Instances = {}
    for typ, name, body in re.findall(
        r"^\s*(\w+)\s+(Tile_X\d+Y\d+_\w+)\s*\((.*?)\);", text, re.MULTILINE | re.DOTALL
    ):
        require(name not in top, f"Repeated tile {name}")
        conns: Connections = {}
        for port, expr in re.findall(r"\.(\w+)\s*\(([^()]*)\)", body):
            nets = _expand(expr)
            fields = bits(port, len(nets))
            require(conns.keys().isdisjoint(fields), f"{name}: repeated pin {port}")
            conns.update(zip(fields, nets, strict=True))
        top[name] = typ, conns
    require(
        len(top) == B907341.tiles and len(ports) == B907341.port_groups,
        "Expected 166 tiles and 978 port groups",
    )
    abstract = lef.read_text()
    pins = {
        p: d.lower()
        for p, d in re.findall(r"\bPIN\s+(\S+)\s+DIRECTION\s+(\w+)", abstract)
        if p not in B907341.supply_pins
    }
    signal = {bit: d for p, (d, w) in ports.items() for bit in bits(p, w)}
    require(
        pins == signal and len(pins) == B907341.signal_pins,
        f"{lef}: port directions differ from netlist",
    )
    size = re.search(r"\bSIZE\s+([\d.]+)\s+BY\s+([\d.]+)\s*;", abstract)
    if size is None or not re.search(r"\bMACRO\s+eFPGA\b", abstract):
        raise ValueError(f"{lef}: missing eFPGA or SIZE")
    return ports, top, float(size[1]) * float(size[2])


def _sections(text: str, name: str) -> Iterator[tuple[str, str]]:
    """Split the PDK Liberty files at successive declarations of the same kind.

    Parameters
    ----------
    text : str
        Whole library or a single cell section.
    name : str
        Either "cell" or "pin". Both start a separate line in these files.

    Yields
    ------
    tuple[str, str]
        Declared name and section text up to the next peer declaration.
    """
    starts = list(re.finditer(rf'^\s*{name}\s*\(\s*"?(\w+)"?\s*\)\s*\{{', text, re.MULTILINE))
    for i, match in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
        yield match[1], text[match.end() : end]


def cell_pins(libraries: tuple[Path, ...], used: set[str]) -> CellPins:
    """Read nominal receiver capacitances that the SPEFs exclude.

    Parameters
    ----------
    libraries : tuple[Path, ...]
        Matching standard-cell and latch libraries at one PVT.
    used : set[str]
        Cell types found in the recovered tile graphs.

    Returns
    -------
    CellPins
        Direction and nominal capacitance in pF by cell and pin.

    Raises
    ------
    ValueError
        For inconsistent units, voltages, temperatures or cell definitions.
    """
    result: CellPins = {}
    corner: tuple[float, float] | None = None
    for path in libraries:
        text = path.read_text()
        if not any(cell in used for cell, _ in _sections(text, "cell")):
            continue
        require(
            re.search(
                r'\bcapacitive_load_unit\s*\(\s*1(?:\.0+)?\s*,\s*"?pf"?\s*\)', text, re.IGNORECASE
            ),
            f"{path}: expected pF Liberty loads",
        )
        require(re.search(r'\btime_unit\s*:\s*"1ns"', text), f"{path}: expected ns Liberty time")
        # Catch a common ambiguous glob: the slow standard-cell library also
        # exists for a different supply than the routed tile's latch library.
        voltage = re.search(r"\bnom_voltage\s*:\s*([0-9.eE+-]+)", text)
        temp = re.search(r"\bnom_temperature\s*:\s*([0-9.eE+-]+)", text)
        if voltage is None or temp is None:
            raise ValueError(f"{path}: expected nominal voltage and temperature")
        current = float(voltage[1]), float(temp[1])
        require(corner is None or corner == current, f"{path}: inconsistent voltage or temperature")
        corner = current
        for cell, body in _sections(text, "cell"):
            if cell not in used:
                continue
            require(cell not in result, f"Multiple libraries define {cell} for this corner")
            pins = {}
            for pin, block in _sections(body, "pin"):
                direction = re.search(r'\bdirection\s*:\s*"?(\w+)', block)
                cap = re.search(r"\bcapacitance\s*:\s*([0-9.eE+-]+)", block)
                if direction is None or direction[1] not in ("input", "output"):
                    raise ValueError(f"{cell}.{pin}: direction")
                require(cap or direction[1] == "output", f"{cell}.{pin}: no input capacitance")
                value = float(cap[1]) if cap else 0.0
                require(math.isfinite(value) and value >= 0, f"{cell}.{pin}: bad capacitance")
                pins[pin] = direction[1], value
            result[cell] = pins
    require(used <= result.keys(), f"Missing Liberty cells {sorted(used - result.keys())}")
    return result
