"""Locate the repository examples and optional physical design inputs."""

from pathlib import Path
from typing import ClassVar


class Workspace:
    """Resolve fixtures from the test suite location, independent of the process cwd."""

    timing: ClassVar[Path] = Path(__file__).resolve().parents[2]
    root: ClassVar[Path] = timing.parents[2]
    examples: ClassVar[Path] = timing / "examples"
    sta: ClassVar[Path] = root / "sta"
    typical_lib: ClassVar[Path] = root / (
        "IHP-Open-PDK/ihp-sg13cmos5l/libs.ref/sg13cmos5l_stdcell/lib/"
        "sg13cmos5l_stdcell_typ_1p20V_25C.lib"
    )
    routed_tiles: ClassVar[Path] = root / "projects/project14/FABulous-OWAS/OWAS_fabric_m4/Tile"
