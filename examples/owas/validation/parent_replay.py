"""Plan and run the optional archived parent comparison on fixed routing."""

import hashlib
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypeAlias

from examples.owas.validation.owas_paths import OwasPaths, resolve_sta
from examples.owas.validation.parent_reports import ParentSpec

Case: TypeAlias = tuple[str, Path, str]


def sha(path: Path) -> str:
    """Hash a replay input without loading the complete file into memory.

    Parameters
    ----------
    path : Path
        Input file, including large netlists and compressed parasitics.

    Returns
    -------
    str
        Hexadecimal SHA-256 digest of the original file bytes.
    """
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


class ParentReplay:
    """Run each baseline and candidate pair on the same archived subsystem."""

    def __init__(
        self, archive: Path, previous: Path, release: Path, work: Path, sta: str | None = None
    ) -> None:
        """Resolve the selected inputs before launching any subprocesses.

        Parameters
        ----------
        archive : Path
            Parent archive containing subsystem and review_dev.
        previous, release : Path
            Revision 2 baseline and candidate OWAS releases.
        work : Path
            Report directory, including a runs subdirectory for OpenSTA.
        sta : str or None, optional
            OpenSTA executable path or command override.
        """
        self.archive = archive.resolve()
        self.report = work.resolve()
        self.scratch = self.report / "runs"
        self.sta = resolve_sta(sta)
        self.paths = OwasPaths()
        self.constraints = (
            self.archive / "review_dev/librelane/efpga_subsystem_top/efpga_subsystem_top.sdc"
        )
        roots = {"r2": previous.resolve(), "r3": release.resolve()}
        if any(self.report.is_relative_to(path) for path in (self.archive, *roots.values())):
            raise ValueError("Keep the report directory outside the archive and both releases")
        self.cases = [(rev, root, view) for view in ParentSpec.views for rev, root in roots.items()]

    def prepare(self) -> None:
        """Replace only the embedded fabric SDC include in a scratch copy.

        Raises
        ------
        ValueError
            If the archived constraints lack a unique fabric include. Editing a
            second include could silently change the parent timing assumptions.
        """
        self.scratch.mkdir(parents=True, exist_ok=True)
        sdc = self.constraints.read_text()
        old = "source [file join [file dirname [info script]] eFPGA_interface eFPGA_interface.sdc]"
        if sdc.count(old) != 1:
            raise ValueError(f"Unexpected fabric SDC inclusion in {self.constraints}")
        (self.scratch / "parent.sdc").write_text(sdc.replace(old, "source $::env(PAIR).sdc"))

    def run(self, case: Case) -> None:
        """Analyze one release and PVT in an isolated OpenSTA process.

        Parameters
        ----------
        case : Case
            Revision label, release directory and process, voltage and temperature view.
        """
        rev, directory, view = case
        corner = view.split("_")[0]
        pair = directory / corner / "eFPGA_interface"
        work = self.scratch / f"{rev}_{corner}"
        work.mkdir(exist_ok=True)
        env = dict(
            os.environ,
            VIEW=view,
            OWAS_ARCHIVE=str(self.archive),
            PAIR=str(pair),
            STD_LIB=str(self.paths.standard[corner]),
        )
        script = work / "parent_paths.tcl"
        shutil.copyfile(OwasPaths.validation / script.name, script)
        log = work / "sta.log"
        print("Starting", work.name, flush=True)
        with log.open("w") as stream:
            result = subprocess.run(
                [
                    self.sta,
                    "-no_init",
                    "-no_splash",
                    "-exit",
                    script.name,
                ],
                cwd=work,
                env=env,
                stdout=stream,
                stderr=subprocess.STDOUT,
                check=False,
            )
        text = log.read_text()
        if result.returncode or "PARENT_DONE" not in text or "Error:" in text:
            raise RuntimeError(f"OpenSTA failed in {work}: {text[-400:]}")
        print("Complete", work.name, flush=True)

    def sources(self) -> dict[str, str]:
        """Record all inputs used for both revisions of the parent replay.

        Returns
        -------
        dict of str to str
            SHA-256 digests with portable labels independent of input locations.
        """
        parent = self.archive / "subsystem/MACROS/efpga_subsystem_top/views"
        files = {
            "sta": self.sta,
            "sdc": self.constraints,
            "netlist": parent / "nl/efpga_subsystem_top.nl.v",
            "spef": parent / "spef/nom/efpga_subsystem_top.nom.spef.gz",
        }
        for script in (
            "check_parent.py",
            "owas_paths.py",
            "parent_replay.py",
            "parent_reports.py",
            "parent_paths.tcl",
        ):
            files[script] = OwasPaths.validation / script
        for view in ParentSpec.views:
            files[f"standard/{view}"] = self.paths.standard[view.split("_")[0]]
            for sub in ("act_bank_container", "psum_requant_container"):
                files[f"{sub}/{view}"] = (
                    self.archive
                    / f"review_dev/MACROS/{sub}/views/lib/nom_{view}/{sub}__nom_{view}.lib"
                )
        for rev, root, view in self.cases:
            for suffix in ("lib", "sdc"):
                name = f"{view.split('_')[0]}/eFPGA_interface.{suffix}"
                files[f"{rev}/{name}"] = root / name
        return {key: sha(path) for key, path in files.items()}

    def execute(self) -> None:
        """Check all archived inputs and replay up to two cases at a time."""
        self.sources()
        self.prepare()
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(self.run, self.cases))
