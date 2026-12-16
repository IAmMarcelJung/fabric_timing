"""Read a structural subset of routed Verilog without elaborating RTL.

Port order, static bus ranges, assignments and named connections are retained
so tile contacts can be resolved one bit at a time.
"""

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import ClassVar

from fabric_timing.tiles.view_io import load


class _Syntax:
    """Share the structural grammar and the Verilog-to-SPEF direction codes.

    Attributes
    ----------
    identifier : re.Pattern
        Plain names that can be emitted without escaping.
    tokens : re.Pattern
        Lexical units in the supported gate-level subset.
    directions : Mapping
        Port keywords and the corresponding SPEF terminal codes.
    """

    identifier: ClassVar[re.Pattern[str]] = re.compile(r"[A-Za-z_$][\w$]*")
    tokens: ClassVar[re.Pattern[str]] = re.compile(r"\\\S+|[A-Za-z_$][\w$]*|\d+'[bB][01]+|\d+|\S")
    directions: ClassVar[Mapping[str, str]] = MappingProxyType(
        {"input": "I", "output": "O", "inout": "B"}
    )


def identifier(token: str) -> str:
    """Normalize one Verilog identifier for use as a lookup key.

    Parameters
    ----------
    token : str
        Plain identifier or escaped token without its terminating whitespace.

    Returns
    -------
    str
        Name with the leading Verilog escape removed, if present.

    Raises
    ------
    ValueError
        An unescaped token contains characters outside the supported syntax.
    """
    if token.startswith("\\"):
        return token[1:]
    if not _Syntax.identifier.fullmatch(token):
        raise ValueError(f"Expected a Verilog identifier, got {token!r}")
    return token


def escaped(name: str) -> str:
    """Render a normalized name as a Verilog identifier.

    Parameters
    ----------
    name : str
        Internal name without a Verilog escape prefix.

    Returns
    -------
    str
        Plain identifier where possible, otherwise an escaped identifier
        including the whitespace that terminates it.
    """
    return name if _Syntax.identifier.fullmatch(name) else "\\" + name + " "


def _split(tokens: list[str], separator: str = ",") -> Iterator[list[str]]:
    """Split only at separators outside port expressions and concatenations.

    Parameters
    ----------
    tokens : list of str
        Token sequence containing a list of entries or statements.
    separator : str, optional
        Boundary token. A semicolon also requires the final statement to end
        with a semicolon.

    Yields
    ------
    list of str
        Tokens for one entry, excluding its trailing separator.

    Raises
    ------
    ValueError
        An entry is empty, the nesting depth is unbalanced or a required
        semicolon is missing.
    """
    start = depth = 0
    for i, t in enumerate(tokens):
        if t in {"(", "[", "{"}:
            depth += 1
        elif t in {")", "]", "}"}:
            depth -= 1
        elif not depth and t == separator:
            if i == start:
                raise ValueError(f"Empty entry before {separator}")
            yield tokens[start:i]
            start = i + 1
    if depth or start < len(tokens) and separator == ";":
        raise ValueError("Unbalanced brackets or missing semicolon")
    if start < len(tokens):
        yield tokens[start:]


def _range(tokens: list[str]) -> tuple[int, ...]:
    """Expand a static Verilog bit select or part select.

    Parameters
    ----------
    tokens : list of str
        Bracketed index or range, including the surrounding brackets.

    Returns
    -------
    tuple of int
        Indices from the first written endpoint through the last, inclusive.
        A single index produces a one-element tuple.

    Raises
    ------
    ValueError
        The tokens do not describe an integer index or static range.
    """
    if len(tokens) == 3 and tokens[0] == "[" and tokens[2] == "]":
        return (int(tokens[1]),)
    if len(tokens) == 5 and tokens[0::2] == ["[", ":", "]"]:
        first, last = int(tokens[1]), int(tokens[3])
        step = 1 if first <= last else -1
        return tuple(range(first, last + step, step))
    raise ValueError(f"Require a static range, got {tokens!r}")


@dataclass
class Instance:
    """Describe a named-port cell or tile instantiation.

    Attributes
    ----------
    kind : str
        Referenced module or library cell name.
    connections : dict
        Port to ordered local bits. An empty tuple denotes an open port.
    """

    kind: str
    connections: dict[str, tuple[str, ...]]


@dataclass
class Module:
    """Store structural connectivity for one Verilog module.

    Attributes
    ----------
    name : str
        Module identifier, with Verilog escaping removed.
    ports : dict
        Port names in header order mapped to SPEF direction codes.
    widths : dict
        Declared indices for every port and wire. Scalars use an empty tuple.
    instances : dict
        Instance names mapped to their cell type and pin connections.
    aliases : list of tuple
        Pairs of equivalent scalar bits from continuous assignments.
    """

    name: str
    ports: dict[str, str] = field(default_factory=dict)
    widths: dict[str, tuple[int, ...]] = field(default_factory=dict)
    instances: dict[str, Instance] = field(default_factory=dict)
    aliases: list[tuple[str, str]] = field(default_factory=list)

    def bits(self, name: str) -> tuple[str, ...]:
        """Expand a declared wire or port into individual bit names.

        Parameters
        ----------
        name : str
            Local wire or port name without a bit selection.

        Returns
        -------
        tuple of str
            Indexed names in declaration order, or the bare scalar name alone.
        """
        width = self.widths[name]
        return tuple(f"{name}[{i}]" for i in width) if width else (name,)

    def port_bits(self) -> dict[str, str]:
        """Expand external ports into individual SPEF terminals.

        Returns
        -------
        dict
            Bit names mapped to ``I``, ``O`` or ``B`` for input, output or
            bidirectional terminals, in port and declaration order.
        """
        return {bit: direction for p, direction in self.ports.items() for bit in self.bits(p)}

    def declare(self, statement: list[str]) -> None:
        """Register a comma-separated declaration, inheriting ranges within a group.

        Parameters
        ----------
        statement : list of str
            Tokens of a wire declaration, port declaration or ANSI port list,
            excluding the surrounding header parentheses and final semicolon.

        Raises
        ------
        ValueError
            A port is declared twice or a repeated wire has conflicting ranges.
        """
        direction: str | None = None
        width: tuple[int, ...] = ()
        for part in _split(statement):
            if part[0] in _Syntax.directions or part[0] == "wire":
                direction = _Syntax.directions.get(part.pop(0))
                width = ()
                if part[0] == "wire":
                    part.pop(0)
                if part[0] == "[":
                    width = _range(part[: part.index("]") + 1])
                    part = part[part.index("]") + 1 :]
            if len(part) != 1:
                raise ValueError(f"Unsupported declaration: {' '.join(statement)}")
            name = identifier(part[0])
            if name in self.widths and self.widths[name] != width:
                raise ValueError(f"Conflicting widths for {name}")
            self.widths[name] = width
            if direction:
                if name in self.ports:
                    raise ValueError(f"Duplicate port {name}")
                self.ports[name] = direction

    def expr(self, tokens: list[str]) -> tuple[str, ...]:
        """Resolve a structural connection into scalar names or literal bits.

        Parameters
        ----------
        tokens : list of str
            A wire, selection, binary literal, concatenation or open expression.

        Returns
        -------
        tuple of str
            Bits in expression order, suitable for pairing with a declared port.
        """
        if not tokens:
            return ()
        if tokens[0] == "{" and tokens[-1] == "}":
            return tuple(bit for part in _split(tokens[1:-1]) for bit in self.expr(part))
        m = re.fullmatch(r"(\d+)'[bB]([01]+)", tokens[0])
        if m and len(tokens) == 1:
            return tuple("1'b" + b for b in m[2].zfill(int(m[1]))[-int(m[1]) :])
        if tokens in (["0"], ["1"]):
            return ("1'b" + tokens[0],)
        name = identifier(tokens[0])
        if name not in self.widths:
            raise ValueError(f"{self.name}: undeclared net {name!r}")
        if len(tokens) == 1:
            return self.bits(name)
        indices = _range(tokens[1:])
        if not set(indices).issubset(self.widths[name]):
            raise ValueError(f"Out-of-range selection {tokens}")
        return tuple(f"{name}[{i}]" for i in indices)

    def statement(self, tokens: list[str]) -> None:
        """Record one continuous alias assignment or named instance.

        Parameters
        ----------
        tokens : list of str
            Statement tokens without the final semicolon. Referenced nets
            must already be declared in this module.

        Raises
        ------
        ValueError
            An assignment has mismatched widths, a connection is invalid, or
            an instance or pin name is repeated.
        """
        if tokens[0] == "assign":
            eq = tokens.index("=")
            self.aliases.extend(
                zip(self.expr(tokens[1:eq]), self.expr(tokens[eq + 1 :]), strict=True)
            )
            return
        if len(tokens) < 4 or tokens[2] != "(" or tokens[-1] != ")":
            raise ValueError(f"{self.name}: expected a named-port cell instance: {tokens[:6]}")
        kind, inst = map(identifier, tokens[:2])
        if inst in self.instances:
            raise ValueError(f"Repeated instance {inst}")
        conns = {}
        for part in _split(tokens[3:-1]):
            if len(part) < 4 or part[0] != "." or part[2] != "(" or part[-1] != ")":
                raise ValueError(f"Use named port connections on {inst}")
            pin = identifier(part[1])
            if pin in conns:
                raise ValueError(f"Duplicate pin {inst}.{pin}")
            conns[pin] = self.expr(part[3:-1])
        self.instances[inst] = Instance(kind, conns)

    def declarations(self) -> Iterator[str]:
        """Render the external interface in its original order.

        Yields
        ------
        str
            Verilog header followed by one declaration per port, preserving
            each vector's declared direction.
        """
        yield f"module {escaped(self.name)} (" + ", ".join(map(escaped, self.ports)) + ");"
        reverse = {code: key for key, code in _Syntax.directions.items()}
        for p, direction in self.ports.items():
            width = self.widths[p]
            size = f"[{width[0]}:{width[-1]}] " if width else ""
            yield f"  {reverse[direction]} {size}{escaped(p)};"


def read_module(path: Path, name: str) -> Module:
    """Extract one structural module from a routed gate netlist.

    Parameters
    ----------
    path : Path
        Plain or gzip-compressed Verilog file.
    name : str
        Name of the module to select.

    Returns
    -------
    Module
        Declarations and connections in local coordinates.

    Raises
    ------
    ValueError
        The requested module is missing or repeated, or its statements
        cannot be represented as static structural connections.
    """
    text = re.sub(r"/\*.*?\*/|//[^\n]*|\(\*.*?\*\)", " ", load(path), flags=re.DOTALL)
    blocks = re.findall(r"\bmodule\s+(\\\S+|[\w$]+)\s*(.*?)\bendmodule\b", text, re.DOTALL)
    bodies = [b for n, b in blocks if identifier(n) == name]
    if len(bodies) != 1:
        raise ValueError(f"{path}: expected exactly one module {name!r}, found {len(bodies)}")
    statements = list(_split(_Syntax.tokens.findall(bodies[0]), ";"))
    header = statements.pop(0)
    if header[0] != "(" or header[-1] != ")":
        raise ValueError(f"{name}: require a non-parameterized structural module")
    result = Module(name)
    if header[1] in _Syntax.directions:
        result.declare(header[1:-1])
        ordered = list(result.ports)
    else:
        ordered = [identifier(t[0]) for t in _split(header[1:-1])]
    # Resolve declarations first, including those following the port header.
    for tokens in statements:
        if tokens[0] in _Syntax.directions or tokens[0] == "wire":
            result.declare(tokens)
    if sorted(ordered) != sorted(result.ports):
        raise ValueError(f"{name}: declarations and header differ")
    result.ports = {p: result.ports[p] for p in ordered}
    for tokens in statements:
        if tokens[0] not in _Syntax.directions and tokens[0] != "wire":
            result.statement(tokens)
    return result
