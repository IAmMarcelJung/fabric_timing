"""Resolve validation inputs relative to the OWAS example checkout."""

from pathlib import Path
from typing import ClassVar


class OwasPaths:
    """Locations shared by the standalone OWAS release and subsystem checks."""

    validation: ClassVar[Path] = Path(__file__).resolve().parent
    example: ClassVar[Path] = validation.parent
    project: ClassVar[Path] = validation.parents[3]
    root: ClassVar[Path] = project.parents[1]
    output: ClassVar[Path] = project / "output"
    prior: ClassVar[Path] = project.parent / "project16"
    previous: ClassVar[Path] = prior / "OWAS_eFPGA_b907341_cmos5l_r2"
    archive: ClassVar[Path] = prior / "work"
    scratch: ClassVar[Path] = project / ".work/parent"
    report: ClassVar[Path] = output / "parent"
    constraints: ClassVar[Path] = (
        archive / "review_dev/librelane/efpga_subsystem_top/efpga_subsystem_top.sdc"
    )
    standard: ClassVar[Path] = root / "IHP-Open-PDK/ihp-sg13cmos5l/libs.ref/sg13cmos5l_stdcell/lib"
