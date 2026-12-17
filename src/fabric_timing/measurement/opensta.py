"""Link designs and run isolated OpenSTA measurement scripts.

Each sweep point uses a fresh process so parasitic annotations and constraints
from an earlier point cannot influence its results.
"""

import re
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from fabric_timing.configuration.inputs import identifier


def _diagnostic(text: str, *, allow_warnings: bool) -> str | None:
    """Find the first OpenSTA error, giving errors priority over warnings.

    Parameters
    ----------
    text : str
        OpenSTA output with normalized newlines.
    allow_warnings : bool
        Ignore warning lines when the caller expects them.

    Returns
    -------
    str or None
        A complete diagnostic line without its newline, if present.
    """
    patterns = [r"(?:Error|Fatal|\[ERROR).*"]
    if not allow_warnings:
        patterns.append(r"(?:Warning|\[WARNING).*")
    for pattern in patterns:
        # A literal newline lets the regex engine skip to line boundaries in
        # long path reports. Only the first line has no preceding newline.
        first = re.match(pattern, text)
        if first:
            return first[0]
        later = re.search(rf"\n({pattern})", text)
        if later:
            return later[1]
    return None


@dataclass(frozen=True)
class Sta:
    """Run local timing jobs and retain failed commands for diagnosis.

    Parameters
    ----------
    executable : Path
        OpenSTA binary.
    work : Path
        Working directory for temporary Tcl scripts and failure logs.
    """

    executable: Path
    work: Path

    def run(self, commands: str, *, allow_warnings: bool = False) -> str:
        """Execute Tcl commands in a new OpenSTA process.

        Parameters
        ----------
        commands : str
            Tcl script without a terminating exit command.
        allow_warnings : bool, optional
            Permit warning lines in an otherwise complete run.

        Returns
        -------
        str
            Combined standard output and diagnostics.

        Raises
        ------
        RuntimeError
            If OpenSTA fails, emits a disallowed diagnostic or exits before
            the completion marker. The script and log remain in the work directory.
        """
        self.work.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=self.work, suffix=".tcl", delete=False
        ) as tcl:
            tcl.write(commands + '\nputs "__FABRIC_TIMING_DONE__"\nexit\n')
        script = Path(tcl.name)
        # OpenSTA interpolates the startup script into a Tcl command. Use only
        # its basename so a space in the working directory cannot split it.
        result = subprocess.run(
            [self.executable, "-no_init", "-no_splash", "-exit", script.name],
            cwd=self.work,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        text = result.stdout
        error = _diagnostic(text, allow_warnings=allow_warnings)
        if result.returncode or error or "__FABRIC_TIMING_DONE__" not in text:
            script.with_suffix(".log").write_text(text)
            raise RuntimeError(f"OpenSTA failed at {script}\n{error or text[-500:]}")
        script.unlink()
        return text

    @staticmethod
    def cases(pairs: Iterable[tuple[str, int]]) -> str:
        """Constrain static ports before clock and data measurement.

        Parameters
        ----------
        pairs : iterable of (str, int)
            Input names, including individual bus bits, and Boolean levels.

        Returns
        -------
        str
            Tcl case analysis commands in the supplied order.

        Raises
        ------
        ValueError
            If a name is invalid or a level is outside zero and one.
        """
        commands = []
        for name, value in pairs:
            identifier(name, bus=True)
            if value not in (0, 1):
                raise ValueError("Unsupported static level")
            commands.append(f"set_case_analysis {int(value)} [get_ports {{{name}}}]\n")
        return "".join(commands)

    @staticmethod
    def link(libraries: Iterable[Path], netlist: Path, top: str, spef: Path | None) -> str:
        """Prepare the common design-loading commands for a sweep.

        Parameters
        ----------
        libraries : iterable of Path
            Liberty files for a single process, voltage and temperature.
        netlist : Path
            Verilog design to load after its timing libraries.
        top : str
            Top module to link without unresolved cells.
        spef : Path or None
            Optional parasitic file to load after linking.

        Returns
        -------
        str
            Tcl commands including the annotation report when SPEF is present.
        """
        commands = [f"read_liberty {{{name}}}" for name in libraries]
        commands += [
            f"read_verilog {{{netlist}}}",
            f'if {{![link_design -no_black_boxes {top}]}} {{error "Link failed"}}',
        ]
        if spef:
            commands += [f"read_spef {{{spef}}}", "report_parasitic_annotation -report_unannotated"]
        return "\n".join(commands) + "\n"


def unannotated(text: str) -> set[str]:
    """Extract driver names that have no SPEF annotation.

    Parameters
    ----------
    text : str
        OpenSTA log including a detailed parasitic annotation report.

    Returns
    -------
    set of str
        Fully unannotated driver names, possibly an empty set.

    Raises
    ------
    ValueError
        If the report is missing or any driver has partial annotation.
    """
    m = re.search(
        r"Found (\d+) unannotated drivers\.\n(.*?)Found (\d+) partially unannotated",
        text,
        re.DOTALL,
    )
    if not m or int(m[3]):
        raise ValueError("Missing or incomplete SPEF report")
    return set(m[2].split())
