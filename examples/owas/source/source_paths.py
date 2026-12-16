"""Build the two extracted OpenSTA fixtures for the OWAS b907341 example.

The input files define topology and parasitics. All cell loads and path
measurements use the libraries supplied for the current process corner.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields
from pathlib import Path

from examples.owas.source.physical_data import content_digest, tile_file
from examples.owas.source.recovered_design import OwasBuild
from examples.owas.source.wire_stitching import Extraction
from fabric_timing.export.artifacts import digest
from fabric_timing.programmable.fixture_writer import FixtureWriter


@dataclass(frozen=True)
class OwasSource:
    """Routed fabric inputs shared across cell corners.

    Attributes
    ----------
    top_netlist, top_lef : Path
        Routed top-level Verilog and macro abstract.
    tiles : Path
        Directory of recovered GDS connectivity records.
    top_spef, tile_spefs : Path or None
        Top extraction and directory of nominal tile extractions. Omitting
        either setting requests ideal wires at that level unless overridden.
    routes : Path
        Saved programmable gate sequences.
    selection : Path or None
        Optional saved candidate register indices. Derive them when omitted.
    """

    top_netlist: Path
    top_lef: Path
    tiles: Path
    routes: Path
    selection: Path | None = None
    top_spef: Path | None = None
    tile_spefs: Path | None = None

    @classmethod
    def from_dict(cls, config: Mapping[str, str | Path] | None, base: Path) -> "OwasSource":
        """Resolve the input file set before starting an expensive build.

        Parameters
        ----------
        config : Mapping[str, str | Path] or None
            Source section of the project. Selection and SPEF fields are optional.
        base : Path
            Starting directory for any relative paths.

        Returns
        -------
        OwasSource
            Resolved absolute paths, checked for existence and file type.
        """
        inputs: dict[str, Path] = {}
        config = config or {}
        unknown = config.keys() - {field.name for field in fields(cls)}
        if unknown:
            raise ValueError(f"Unknown OWAS source paths: {sorted(unknown)}")
        for field in fields(cls):
            name = field.name
            if name not in config and field.default is None:
                continue
            if not isinstance(config.get(name), (str, Path)) or not config[name]:
                raise ValueError(f"OWAS source requires a path for {name}")
            path = (base / Path(config[name]).expanduser()).resolve()
            if name in {"tiles", "tile_spefs"}:
                if not path.is_dir():
                    raise NotADirectoryError(f"{name}: {path}")
            elif not path.is_file():
                raise FileNotFoundError(f"{name}: {path}")
            inputs[name] = path
        return cls(**inputs)

    def fingerprints(self, tiles: Iterable[str]) -> dict[str, str]:
        """Identify the physical design and route catalogue used by this run.

        Parameters
        ----------
        tiles : iterable of str
            Placed tile types whose recovered records contributed to the model.

        Returns
        -------
        dict of str to str
            Original input names and SHA-256 values for the release manifest.
            The historical route catalogue was already distributed as gzip,
            so its digest continues to identify that exact file.
        """
        sources = [self.top_netlist, self.top_lef]
        if self.selection is not None:
            sources.append(self.selection)
        sources.extend(tile_file(self.tiles, f"{name}.json") for name in sorted(tiles))
        hashes = {path.name.removesuffix(".gz"): content_digest(path) for path in sources}
        hashes[self.routes.name] = digest(self.routes)
        return hashes

    def build(
        self,
        libraries: tuple[Path, ...],
        work: Path,
        *,
        top_override: Path | None = None,
        tile_overrides: Mapping[str, Path] | None = None,
    ) -> OwasBuild:
        """Verify connectivity and write the boundary and isolated fixtures.

        Parameters
        ----------
        libraries : tuple[Path, ...]
            Liberty files for a single cell corner.
        work : Path
            Destination for Verilog, SPEF, pin loads and path metadata.
        top_override : Path or None, optional
            Replacement extraction for top routing.
        tile_overrides : mapping of str to Path or None, optional
            Replacement extractions by placed tile type.

        Returns
        -------
        OwasBuild
            Linked design with reconstructed boundary-pin capacitances.
        """
        design = OwasBuild(
            self, libraries, top_override=top_override, tile_overrides=tile_overrides
        )
        rc = Extraction(design, design.circuit().nets)
        FixtureWriter(design.circuit(), rc.trees, rc.header, require_wire_caps=rc.tile_rc).write(
            work
        )
        return design
