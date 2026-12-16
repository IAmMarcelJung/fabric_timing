"""Simulate the OWAS frame write protocol with the pinned subsystem RTL.

The bench varies header spacing and transfer mode. Its trace distinguishes
a transient strobe redirect from the final values retained by both frames.
"""

import argparse
import hashlib
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import ClassVar
from zipfile import ZipFile


class _Bench:
    """Locate the pinned subsystem inputs and local configuration harness."""

    folder: ClassVar[Path] = Path(__file__).resolve().parent
    archive: ClassVar[Path] = folder / "protocol_rtl.zip"
    top: ClassVar[str] = "config_protocol_tb"


def unpack(work: Path) -> Path:
    """Stage only the RTL files listed in the pinned input manifest.

    Parameters
    ----------
    work : Path
        Fresh temporary build directory.

    Returns
    -------
    Path
        Root of the staged subsystem and fabric RTL.
    """
    folder = work / "rtl"
    with ZipFile(_Bench.archive) as source:
        for line in (_Bench.folder / "rtl.sha256").read_text().splitlines():
            _, member = line.split()
            path = folder / member
            if not path.resolve().is_relative_to(folder.resolve()):
                raise ValueError(f"Unexpected RTL path {member}")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(source.read(member))
    return folder


def inputs(subsystem: Path) -> list[Path]:
    """Verify the subsystem RTL against the example's recorded hashes.

    Parameters
    ----------
    subsystem : Path
        Root of the subsystem checkout.

    Returns
    -------
    list of Path
        Verified RTL inputs in compilation order.

    Raises
    ------
    ValueError
        If a file differs from the pinned revision.
    """
    sources = []
    for line in (_Bench.folder / "rtl.sha256").read_text().splitlines():
        expected, file = line.split()
        path = (subsystem / file).resolve()
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f"{file} differs from the pinned 67c129d / b907341 RTL")
        sources.append(path)
    return sources


def run(cmd: list[str], work: Path) -> str:
    """Run a build or simulation step and capture its combined log.

    Parameters
    ----------
    cmd : list of str
        Executable followed by its arguments.
    work : Path
        Working directory for the process.

    Returns
    -------
    str
        Combined standard output and error streams.

    Raises
    ------
    RuntimeError
        If the command fails, including the tail of the log.
    """
    result = subprocess.run(
        cmd,
        check=False,
        cwd=work,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=240,
    )
    if result.returncode:
        raise RuntimeError(f"{cmd[0]} failed\n{result.stdout[-3000:]}")
    return result.stdout


def check(subsystem: Path | None = None, *, temp: Path | None = None) -> str:
    """Compile and run the configuration bench in an isolated directory.

    Parameters
    ----------
    subsystem : Path or None, optional
        Use this matching subsystem checkout instead of the bundled RTL.
    temp : Path or None, optional
        Parent directory for temporary simulation files.

    Returns
    -------
    str
        Observation table for all six transfer and spacing combinations.

    Raises
    ------
    FileNotFoundError
        If an input or a required build tool is missing.
    RuntimeError
        If the build, simulation or observation count check fails.
    """
    for tool in ("verilator", "make", "g++"):
        if not shutil.which(tool):
            raise FileNotFoundError(f"Missing tool {tool}")
    with tempfile.TemporaryDirectory(prefix="owas-config-", dir=temp) as directory:
        work = Path(directory)
        sources = inputs(subsystem if subsystem is not None else unpack(work))
        version = run(["verilator", "--version"], work).strip()
        match = re.match(r"Verilator (\d+)\.", version)
        if not match or int(match[1]) < 5:
            raise FileNotFoundError("Verilator 5 or later is required")
        run(
            [
                "verilator",
                "--binary",
                "--timing",
                "-j",
                "2",
                "--Mdir",
                "obj",
                "--top-module",
                _Bench.top,
                "-Wno-PINMISSING",
                "-Wno-WIDTH",
                "-Wno-TIMESCALEMOD",
                str(_Bench.folder / f"{_Bench.top}.sv"),
                *(str(p) for p in sources),
            ],
            work,
        )
        output = run([str(work / "obj" / f"V{_Bench.top}")], work)
    observations = [line[4:].split() for line in output.splitlines() if line.startswith("OBS ")]
    if f"PASS {_Bench.top}" not in output or len(observations) != 6:
        raise RuntimeError(f"Incomplete configuration test\n{output[-1500:]}")
    # Keep the text report aligned even if a future trace uses wider fields.
    columns = ["DMA", "payload_gap", "header_gap", "long", "masks", "Q1", "writes", "final_Q0Q1"]
    widths = [max(len(v) for v in column) for column in zip(columns, *observations, strict=True)]
    table = [
        "  ".join(v.ljust(w) for v, w in zip(row, widths, strict=True)).rstrip()
        for row in [columns, *observations]
    ]
    return "\n".join(
        [
            "OWAS configuration protocol   subsystem 67c129d   fabric b907341",
            version,
            "20 ns RTL clock, simultaneous AW/W, BREADY high, no wire delays.",
            "n captures the final word of frame 0. Gaps count clocks between accepted words.",
            "Long, mask[1:0] and Q1 are sampled at n+1, n+2, n+3. FrameData stays all ones.",
            "DMA=0 writes CONFIG_DATA. DMA=1 uses incrementing DMA-window addresses.",
            "",
            *table,
            "",
            "PASS  A two-clock header gap redirected an active strobe in both modes.",
            "The five-clock controls avoided the intermediate write. All observed final bits matched.",
            "This is a protocol check. No physical latch delay or minimum safe spacing was derived.",
            "",
        ]
    )


def main() -> None:
    """Run the pinned simulation and print the observation table."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--subsystem",
        type=Path,
        help="Override the bundled RTL with a matching subsystem checkout.",
    )
    args = parser.parse_args()
    print(check(args.subsystem), end="")


if __name__ == "__main__":
    main()
