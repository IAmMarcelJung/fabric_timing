"""Read the same OWAS physical inputs from plain files or gzip containers."""

import gzip
import hashlib
from pathlib import Path


def tile_file(directory: Path, name: str) -> Path:
    """Find a tile record by its original filename, allowing a gzip suffix.

    Parameters
    ----------
    directory : Path
        Directory of recovered JSON records or nominal tile SPEFs.
    name : str
        Original filename without the optional gzip suffix.

    Returns
    -------
    Path
        Plain file if present, otherwise the available compressed file.
        Leave an absent name unchanged for the caller's missing-file error.
    """
    plain = directory / name
    compressed = directory / f"{name}.gz"
    return compressed if not plain.exists() and compressed.is_file() else plain


def payload(path: Path) -> bytes:
    """Read an input without altering its original line endings.

    Parameters
    ----------
    path : Path
        Plain source file or a file with the .gz extension.

    Returns
    -------
    bytes
        Uncompressed contents, suitable for parsing and checksum validation.
    """
    if path.suffix == ".gz":
        with gzip.open(path, "rb") as stream:
            return stream.read()
    return path.read_bytes()


def content_digest(path: Path) -> str:
    """Identify a physical input independently of gzip metadata.

    Parameters
    ----------
    path : Path
        Original or compressed design input.

    Returns
    -------
    str
        SHA-256 digest of the original file bytes.
    """
    return hashlib.sha256(payload(path)).hexdigest()
