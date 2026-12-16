"""Validate identifiers and resolve input paths before building Tcl commands."""

import os
import re
import shutil
from pathlib import Path


def identifier(value: str, *, bus: bool = False) -> str:
    """Check a name before embedding it in generated timing files.

    Parameters
    ----------
    value : str
        Simple Verilog identifier.
    bus : bool, optional
        Allow a trailing unsigned bit index such as data[3].

    Returns
    -------
    str
        Original name, unchanged.

    Raises
    ------
    ValueError
        If the name requires escaping or has unsupported syntax.
    """
    pattern = r"[a-zA-Z_][\w$]*" + (r"(?:\[\d+\])?" if bus else "")
    if not re.fullmatch(pattern, value, re.ASCII):
        raise ValueError(f"Unsupported identifier {value!r}")
    return value


def file(path: str | Path) -> Path:
    """Resolve a file that can be quoted with braces in a Tcl script.

    Parameters
    ----------
    path : str or Path
        Input file to check.

    Returns
    -------
    Path
        Absolute path with symbolic links resolved.

    Raises
    ------
    OSError
        If the path cannot be resolved.
    ValueError
        If the path is unsafe to quote or points to a non-file.
    """
    resolved = Path(path).resolve(strict=True)
    if not resolved.is_file() or any(char in str(resolved) for char in "{}\\\n\r"):
        raise ValueError(f"Expected a regular Tcl-safe input file, got {resolved}")
    return resolved


def resolve_sta(override: Path | None = None, configured: Path | None = None) -> Path:
    """Locate OpenSTA using a caller override, STA, the project setting or PATH.

    Parameters
    ----------
    override : Path or None, optional
        Explicit executable path supplied by the CLI or Python API.
    configured : Path or None, optional
        Executable path relative to the project file after resolution.

    Returns
    -------
    Path
        Path to the chosen executable.

    Raises
    ------
    ValueError
        If no OpenSTA executable was supplied or discovered.
    """
    selected = override or os.environ.get("STA") or configured or shutil.which("sta")
    if not selected:
        raise ValueError(
            "OpenSTA is required. Put sta on PATH, set STA or supply --sta /path/to/sta"
        )
    path = Path(selected).expanduser()
    if not path.is_absolute() and path.parent == Path(".") and not path.is_file():
        path = Path(shutil.which(str(path)) or path)
    return path


def optional_path(root: Path, value: str | None) -> Path | None:
    """Resolve an optional file entry relative to the project file.

    Parameters
    ----------
    root : Path
        Directory containing the project file.
    value : str or None
        Relative or absolute input path as supplied in JSON.

    Returns
    -------
    Path or None
        Joined path, preserving an absent input.
    """
    return root / value if value is not None else None
