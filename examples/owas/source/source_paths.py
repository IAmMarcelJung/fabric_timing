"""Build the two extracted OpenSTA fixtures for the OWAS b907341 example.

The input files define topology and parasitics. All cell loads and path
measurements use the libraries supplied for the current process corner.
"""

from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path

from examples.owas.source.fixture_writer import FixtureWriter
from examples.owas.source.recovered_design import OwasBuild


@dataclass(frozen=True)
class OwasSource:
    """Routed fabric inputs shared across cell corners.

    Attributes
    ----------
    top_netlist, top_lef, top_spef : Path
        Routed top-level Verilog, macro abstract and extracted interconnect.
    tile_spefs, tiles : Path
        Directories of nominal tile SPEFs and GDS connectivity records.
    selection, routes : Path
        First-register candidates and saved programmable gate sequences.
    """

    top_netlist: Path
    top_lef: Path
    top_spef: Path
    tile_spefs: Path
    tiles: Path
    selection: Path
    routes: Path

    @classmethod
    def from_dict(cls, config: Mapping[str, str | Path] | None, base: Path) -> "OwasSource":
        """Resolve the input file set before starting an expensive build.

        Parameters
        ----------
        config : Mapping[str, str | Path] or None
            Source section of the project. Every field must name an input.
        base : Path
            Starting directory for any relative paths.

        Returns
        -------
        OwasSource
            Resolved absolute paths, checked for existence and file type.
        """
        inputs: dict[str, Path] = {}
        config = config or {}
        for field in fields(cls):
            name = field.name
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

    def build(self, libraries: tuple[Path, ...], work: Path) -> OwasBuild:
        """Verify connectivity and write the boundary and isolated fixtures.

        Parameters
        ----------
        libraries : tuple[Path, ...]
            Liberty files for a single cell corner.
        work : Path
            Destination for Verilog, SPEF, pin loads and path metadata.

        Returns
        -------
        OwasBuild
            Linked design with reconstructed boundary-pin capacitances.
        """
        design = OwasBuild(self, libraries)
        FixtureWriter(self, design).write(work)
        return design
