"""Read the interface, tile wiring and receiver loads of the routed b907341 layout.

This adapter accepts the specific netlist and Liberty dialects supplied with
the example. Its checks catch accidental changes of revision, PVT or units
before tying a register index or capacitance to a physical net.
"""

import hashlib
import json
import re
from pathlib import Path
from typing import TypeAlias, TypedDict

from examples.owas.b907341 import B907341
from examples.owas.source.physical_data import payload
from fabric_timing.programmable.liberty_tables import CellPins, read_pins

Connections: TypeAlias = dict[str, str]
Instances: TypeAlias = dict[str, tuple[str, Connections]]
Ports: TypeAlias = dict[str, tuple[str, int]]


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
    text = payload(netlist).decode().replace("\r\n", "\n")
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
    abstract = payload(lef).decode().replace("\r\n", "\n")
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
    return read_pins(libraries, used, upper=False)
