"""Decode routed Verilog and SPEF views consistently from local files."""

import gzip
from pathlib import Path


def load(path: Path) -> str:
    """Read a plain or compressed design view.

    Parameters
    ----------
    path : Path
        Text file to read. Gzip streams are recognized by their magic
        bytes even when a supplied view lacks the ``.gz`` suffix.

    Returns
    -------
    str
        Complete file contents as decoded text.
    """
    with path.open("rb") as stream:
        if stream.peek(2).startswith(b"\x1f\x8b") or path.suffix == ".gz":
            with gzip.open(stream, "rt") as fp:
                return fp.read()
    return path.read_text()
