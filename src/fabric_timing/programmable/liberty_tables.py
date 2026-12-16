"""Read the Liberty subset used to build the programmable timing graph.

All libraries for one measurement share ns and pF. Cell and template names
belong to their own library, so two files may use the same template label for
different axes. The graph requires one definition of each used cell.
"""

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TypeAlias

from fabric_timing.domain.interface import Polarity
from fabric_timing.tiles.view_io import load

Axis: TypeAlias = tuple[float, ...]
CellPins: TypeAlias = dict[str, dict[str, tuple[str, float]]]


def groups(text: str, name: str) -> Iterator[tuple[str, str]]:
    """Read nested groups without treating quoted braces as delimiters.

    Parameters
    ----------
    text : str
        Liberty text or a containing group.
    name : str
        Group keyword such as pin or timing.

    Yields
    ------
    tuple[str, str]
        Group argument and full body inside the matching braces.
    """
    token = re.compile(r'"(?:[^"\\]|\\.)*"|[{}]', re.DOTALL)
    pattern = r"\b" + re.escape(name) + r'\s*\(\s*("[^"]*"|[^()]*)\s*\)\s*\{'
    for match in re.finditer(pattern, text):
        depth = 1
        for brace in token.finditer(text, match.end()):
            if brace[0].startswith('"'):
                continue
            depth += 1 if brace[0] == "{" else -1
            if not depth:
                yield match[1].strip().strip('"'), text[match.end() : brace.start()]
                break
        else:
            raise ValueError(f"Unterminated {name} group")


def attribute(text: str, name: str, default: str | None = None) -> str:
    """Read a simple Liberty attribute, stripping optional quotation marks.

    Parameters
    ----------
    text, name : str
        Containing group and attribute name.
    default : str or None, optional
        Value for a missing optional attribute. None requires the attribute.

    Returns
    -------
    str
        Attribute value without whitespace or surrounding quotes.
    """
    match = re.search(r"\b" + re.escape(name) + r"\s*:\s*([^;]+);", text)
    if match:
        return match[1].strip().strip('"')
    if default is None:
        raise ValueError(f"Missing Liberty attribute {name}")
    return default


def numbers(text: str, name: str) -> Axis:
    """Parse ordered numbers in a Liberty complex attribute.

    Parameters
    ----------
    text, name : str
        Group body and required attribute, such as index_1 or values.

    Returns
    -------
    Axis
        Floating-point numbers in textual order, including scientific notation.
    """
    match = re.search(r"\b" + re.escape(name) + r"\s*\((.*?)\)\s*;", text, re.DOTALL)
    if not match:
        raise ValueError(f"Missing Liberty values {name}")
    tokens = re.split(r'[\s,"\\]+', match[1])
    values = tuple(float(token) for token in tokens if token)
    if not values or not all(map(math.isfinite, values)):
        raise ValueError(f"Invalid Liberty values {name}")
    return values


def capacitances(body: str, edge: str) -> Axis:
    """Collect all declared receiver capacitances for one transition.

    Parameters
    ----------
    body : str
        Input pin group.
    edge : str
        Rising or falling transition, spelled rise or fall.

    Returns
    -------
    Axis
        Nominal, edge-specific and range values available in pF.
    """
    values = []
    for name in ("capacitance", f"{edge}_capacitance"):
        value = attribute(body, name, "")
        if value:
            values.append(float(value))
    limits = f"{edge}_capacitance_range"
    if re.search(rf"\b{limits}\s*\(", body):
        values.extend(numbers(body, limits))
    if not values or any(v < 0 or not math.isfinite(v) for v in values):
        raise ValueError(f"Invalid or missing {edge} receiver capacitance")
    return tuple(values)


@dataclass(frozen=True)
class LibraryCell:
    """Preserve each cell's pins and the templates defined in its own file.

    Attributes
    ----------
    name : str
        Liberty cell type.
    pins : dict of str to str
        Raw pin group bodies, keyed by pin name.
    templates : dict of str to str
        Raw lookup table template bodies keyed by template name.
    """

    name: str
    pins: dict[str, str]
    templates: dict[str, str]


def _check_units(text: str, path: Path) -> None:
    """Require the units used by the search and OpenSTA measurements.

    Parameters
    ----------
    text : str
        Liberty text with comments removed.
    path : Path
        Input file for diagnostics.
    """
    if not re.fullmatch(r"1(?:\.0+)?\s*ns", attribute(text, "time_unit"), re.IGNORECASE):
        raise ValueError(f"{path}: expected ns Liberty time")
    if not re.search(
        r'\bcapacitive_load_unit\s*\(\s*"?1(?:\.0+)?"?\s*,\s*"?pf"?\s*\)', text, re.IGNORECASE
    ):
        raise ValueError(f"{path}: expected pF Liberty loads")


def cells(libraries: tuple[Path, ...], used: set[str]) -> Iterator[LibraryCell]:
    """Select the uniquely defined cells needed at one process corner.

    Parameters
    ----------
    libraries : tuple of Path
        The standard-cell and any additional Liberty files for this view.
    used : set of str
        Cell types contributing to the current graph.

    Yields
    ------
    LibraryCell
        A cell's pin groups with the lookup templates from its library.

    Raises
    ------
    ValueError
        If units, declared conditions or cell definitions conflict.
    """
    seen: set[str] = set()
    conditions: dict[str, float] = {}
    for path in libraries:
        text = re.sub(r"/\*.*?\*/|//[^\n]*", "", load(path), flags=re.DOTALL)
        templates = dict(groups(text, "lu_table_template"))
        checked = False
        for name, body in groups(text, "cell"):
            if name not in used:
                continue
            if not checked:
                _check_units(text, path)
                for key in ("nom_voltage", "nom_temperature"):
                    raw = attribute(text, key, "")
                    if raw and conditions.setdefault(key, float(raw)) != float(raw):
                        raise ValueError(f"{path}: conflicting {key}")
                checked = True
            if name in seen:
                raise ValueError(f"Multiple Liberty definitions of {name}")
            seen.add(name)
            pins = dict(groups(body, "pin"))
            if not pins:
                raise ValueError(f"No scalar pins on {name}")
            yield LibraryCell(name, pins, templates)
    if used - seen:
        raise ValueError(f"Missing Liberty cells {sorted(used - seen)}")


def read_pins(libraries: tuple[Path, ...], used: set[str], *, upper: bool = True) -> CellPins:
    """Read scalar pin directions and receiver loads for a single corner.

    Parameters
    ----------
    libraries : tuple of Path
        Matched Liberty files in ns and pF.
    used : set of str
        Cell types required by the flat circuit.
    upper : bool, optional
        Take the largest declared receiver capacitance. False requests the
        nominal scalar value to reproduce nominal physical pin loading.

    Returns
    -------
    CellPins
        Direction and selected input capacitance in pF by cell and pin.
        Outputs contribute no receiver load. The minimum-path search separately
        uses the lower end of each edge's declared capacitance range.
    """
    result: CellPins = {}
    for cell in cells(libraries, used):
        result[cell.name] = {}
        for pin, body in cell.pins.items():
            direction = attribute(body, "direction")
            if direction not in ("input", "output"):
                raise ValueError(f"Unsupported direction on {cell.name}/{pin}: {direction}")
            cap = 0.0
            if direction == "input":
                if upper:
                    cap = max(max(capacitances(body, edge)) for edge in Polarity.names)
                else:
                    cap = float(attribute(body, "capacitance"))
                    if not math.isfinite(cap) or cap < 0:
                        raise ValueError(f"Invalid capacitance on {cell.name}/{pin}")
            result[cell.name][pin] = direction, cap
    return result
