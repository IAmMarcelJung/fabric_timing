"""Find standalone validation inputs and OpenSTA without an installed Python package."""

import json
import os
import shutil
from pathlib import Path
from typing import ClassVar, TypedDict


class _Source(TypedDict):
    """Physical port inventory used to build the temporary wrappers."""

    top_netlist: str


class _Fabric(TypedDict):
    """Input design paths in the OWAS provider's project file."""

    source: _Source


class _Corner(TypedDict):
    """Cell libraries and nominal names associated with one process view."""

    libraries: list[str]
    aliases: list[str]


class _Configuration(TypedDict):
    """Project information needed by the independent checks."""

    fabric: _Fabric
    corners: dict[str, _Corner]


class OwasPaths:
    """Locate physical ports and the standard cells for each validation corner."""

    validation: ClassVar[Path] = Path(__file__).resolve().parent
    example: ClassVar[Path] = validation.parent
    output: ClassVar[Path] = Path("out")

    def __init__(self) -> None:
        """Read the local example file once, resolving paths relative to it."""
        cfg: _Configuration = json.loads((self.example / "owas_project.json").read_text())
        self.netlist = (self.example / cfg["fabric"]["source"]["top_netlist"]).resolve()
        # The linked fixture uses the macro's abstract model, so it only needs
        # standard cells. The custom latch library is for characterization.
        self.standard = {
            name: (self.example / view["libraries"][0]).resolve()
            for name, view in cfg["corners"].items()
        }
        self.alias = {name: view["aliases"][-1] for name, view in cfg["corners"].items()}


def resolve_sta(requested: str | None) -> Path:
    """Locate an executable before entering an isolated job directory.

    Parameters
    ----------
    requested : str or None
        Executable path or command supplied with --sta. Otherwise prefer the
        STA environment variable, then the command named sta on PATH.

    Returns
    -------
    Path
        Absolute path to the executable.

    Raises
    ------
    FileNotFoundError
        If the selected executable cannot be run.
    """
    command = requested or os.environ.get("STA") or "sta"
    found = shutil.which(os.path.expanduser(command))
    if not found:
        raise FileNotFoundError(
            f"OpenSTA executable {command!r} unavailable. Set STA or use --sta."
        )
    return Path(found).absolute()
