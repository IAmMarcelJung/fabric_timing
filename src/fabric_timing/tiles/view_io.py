"""Decode routed Verilog and SPEF views consistently from local files."""

import gzip
from pathlib import Path


def load(path: Path) -> str:
    """Read a plain or compressed design view.

    Parameters
    ----------
    path : Path
        Text file to read. A ``.gz`` suffix selects gzip decompression.

    Returns
    -------
    str
        Complete file contents as decoded text.
    """
    if path.suffix == ".gz":
        with gzip.open(path, "rt") as fp:
            return fp.read()
    return path.read_text()
