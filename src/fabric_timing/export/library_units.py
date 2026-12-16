"""Read the PDK units and threshold conventions needed by the Liberty writer."""

import re
from dataclasses import dataclass
from pathlib import Path

from fabric_timing.domain.interface import Polarity
from fabric_timing.tiles.view_io import load


@dataclass(frozen=True)
class _LibraryAttributes:
    """Read global numeric attributes from a comment-free Liberty header.

    Parameters
    ----------
    text : str
        Reference library source after stripping block comments.
    """

    text: str

    def value(self, key: str, default: float | None = None) -> float:
        """Read a numeric global attribute after stripping block comments.

        Parameters
        ----------
        key : str
            Liberty attribute name.
        default : float or None, optional
            Fallback for optional attributes. None marks a required value.

        Returns
        -------
        float
            Parsed library value or its fallback.
        """
        m = re.search(rf'\b{key}\s*:\s*"?([0-9.eE+-]+)', self.text)
        if m:
            return float(m[1])
        if default is None:
            raise ValueError("The first PDK library must declare nom_voltage and nom_temperature")
        return default


def library_metadata(path: Path) -> dict[str, float]:
    """Read the PVT and slew conventions of the first technology library.

    Parameters
    ----------
    path : Path
        Reference Liberty file for this view.

    Returns
    -------
    dict of str to float
        Numeric operating conditions, thresholds and slew derating.

    Raises
    ------
    ValueError
        If units differ from ns and pF or voltage or temperature is missing.
    """
    text = re.sub(r"/\*.*?\*/", "", load(path), flags=re.S)
    if not re.search(r'\btime_unit\s*:\s*"?1ns"?\s*;', text) or not re.search(
        r"capacitive_load_unit\s*\(\s*1\s*,\s*pf\s*\)", text, re.I
    ):
        raise ValueError(f"{path} requires ns and pF units")

    reference = _LibraryAttributes(text)
    metadata = {
        "nom_voltage": reference.value("nom_voltage"),
        "nom_temperature": reference.value("nom_temperature"),
        "nom_process": reference.value("nom_process", 1.0),
        "slew_derate_from_library": reference.value("slew_derate_from_library", 1.0),
    }
    for edge in Polarity.names:
        for name, default in [
            ("input", 50),
            ("output", 50),
            ("slew_lower", 20),
            ("slew_upper", 80),
        ]:
            attribute = f"{name}_threshold_pct_{edge}"
            metadata[attribute] = reference.value(attribute, default)
    return metadata
