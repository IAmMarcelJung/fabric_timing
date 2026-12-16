"""Resolve the RC source of every wire group before stitching any networks.

A missing setting permits an ideal wire estimate. A configured file must be
usable, even if a different level of the design has a valid extraction.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from examples.owas.b907341 import B907341
from examples.owas.source.layout_inputs import require
from examples.owas.source.physical_data import content_digest, tile_file
from examples.owas.source.tile_parasitics import Spef

if TYPE_CHECKING:
    from examples.owas.source.source_paths import OwasSource


@dataclass(frozen=True)
class WireInput:
    """Identify one selected extraction or an explicitly ideal wire group.

    Attributes
    ----------
    path : Path or None
        Resolved file, absent for an ideal group.
    origin : str
        Selection from the common source, a corner override or neither.
    sha256 : str or None
        SHA-256 digest of the original SPEF bytes, after optional decompression.
    """

    path: Path | None
    origin: Literal["default", "override", "ideal"]
    sha256: str | None

    @classmethod
    def select(cls, default: Path | None, override: Path | None) -> WireInput:
        """Prefer a corner file and fail on any missing named input.

        Parameters
        ----------
        default, override : Path or None
            Common extraction and the optional per-corner replacement.

        Returns
        -------
        WireInput
            Selected file and provenance, or a zero-RC estimate.
        """
        path = override or default
        if path is None:
            return cls(None, "ideal", None)
        if not path.is_file():
            raise FileNotFoundError(f"Missing OWAS SPEF: {path}")
        return cls(path, "override" if override else "default", content_digest(path))

    def read(self, name: str) -> Spef | None:
        """Validate the design, units and exact file used by the report.

        Parameters
        ----------
        name : str
            Expected top or tile type in the SPEF header.

        Returns
        -------
        Spef or None
            Parsed physical extraction, absent for ideal wires.
        """
        return Spef(self.path, name, self.sha256) if self.path is not None else None

    def record(self) -> dict[str, str | None]:
        """Identify a wire group without persisting machine-specific paths.

        Returns
        -------
        dict
            Origin, actual filename and digest for this hierarchy level.
        """
        return {
            "origin": self.origin,
            "file": self.path.name if self.path else None,
            "sha256": self.sha256,
        }


@dataclass(frozen=True)
class Parasitics:
    """Resolve the top and the complete set of tile extractions for one corner.

    Attributes
    ----------
    top : WireInput
        Routing between the macro terminals and their tile contacts.
    tiles : dict of str to WireInput
        Internal wiring, including passive clock crossings, by tile type.
    """

    top: WireInput
    tiles: dict[str, WireInput]

    @classmethod
    def select(
        cls,
        source: OwasSource,
        tile_types: Collection[str],
        top_override: Path | None,
        tile_overrides: Mapping[str, Path] | None,
    ) -> Parasitics:
        """Select all files, allowing partial overrides only over a complete base.

        Parameters
        ----------
        source : OwasSource
            Shared input paths for this fabric.
        tile_types : collection of str
            Distinct tile types actually placed in the routed netlist.
        top_override : Path or None
            Optional top extraction for the current corner.
        tile_overrides : mapping of str to Path or None
            Optional replacements keyed by the tile type, independent of filename.

        Returns
        -------
        Parasitics
            Validated selections, with either all tiles extracted or all ideal.
        """
        overrides = tile_overrides or {}
        unknown = overrides.keys() - set(tile_types)
        require(not unknown, f"Unknown OWAS tile SPEF overrides: {sorted(unknown)}")
        directory = source.tile_spefs
        if overrides and directory is None:
            missing = set(tile_types) - overrides.keys()
            require(not missing, f"Missing tile SPEF overrides without defaults: {sorted(missing)}")
        top = WireInput.select(source.top_spef, top_override)
        tiles: dict[str, WireInput] = {}
        for typ in sorted(tile_types):
            default = tile_file(directory, f"{typ}.nom.spef") if directory else None
            tiles[typ] = WireInput.select(default, overrides.get(typ))
        # Verify only nominal files actually used. A replacement can legitimately
        # have a different hash, even if its basename matches the nominal one.
        if directory and (directory / "SHA256SUMS").exists():
            checks = directory / "SHA256SUMS"
            hashes = {n: sha for sha, n in map(str.split, checks.read_text().splitlines())}
            for wire in tiles.values():
                if wire.origin == "default" and wire.path:
                    require(
                        hashes.get(wire.path.name.removesuffix(".gz")) == wire.sha256,
                        f"{wire.path}: missing checksum or checksum mismatch in {checks}",
                    )
        return cls(top, tiles)

    def record(self) -> dict[str, object]:
        """Describe any mix of nominal, overridden and ideal interconnect.

        Returns
        -------
        dict
            Per-level provenance and flags for simplified or mixed estimates.
        """
        sources = {wire.origin for wire in [self.top, *self.tiles.values()]}
        coverage = "all_supplied"
        if "ideal" in sources:
            coverage = "ideal" if sources == {"ideal"} else "partial"
        return {
            "coverage": coverage,
            "top": self.top.record(),
            "tiles": {typ: wire.record() for typ, wire in self.tiles.items()},
            "ideal_wires": "ideal" in sources,
            "mixed_sources": len(sources) > 1,
        }

    def fingerprints(self) -> dict[str, str | None]:
        """Fingerprint the selected inputs, including explicitly omitted files.

        Returns
        -------
        dict of str to str or None
            Stable b907341 input keys so like-for-like checks survive renaming.
            The per-level provenance also records each actual override filename.
        """
        return {
            f"{B907341.top}.spef": self.top.sha256,
            **{f"{typ}.nom.spef": wire.sha256 for typ, wire in self.tiles.items()},
        }
