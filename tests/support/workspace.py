"""Locate self-contained input fixtures and an external OpenSTA executable."""

import os
import shutil
from pathlib import Path
from typing import ClassVar


class Workspace:
    """Resolve all design inputs relative to the checkout, independent of the cwd."""

    timing: ClassVar[Path] = Path(__file__).resolve().parents[2]
    examples: ClassVar[Path] = timing / "examples"
    sta: ClassVar[Path] = Path(
        shutil.which(os.path.expanduser(os.environ.get("STA") or "sta")) or "sta"
    ).resolve()
    typical_lib: ClassVar[Path] = examples / "libraries/sg13cmos5l_stdcell_typ_1p20V_25C.lib"
    routed_tiles: ClassVar[Path] = examples / "routed/tiles"
