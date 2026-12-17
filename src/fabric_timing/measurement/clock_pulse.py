"""Measure clock insertion delays and pulse widths at a fabric input.

Each sweep propagates a reference clock to registers and hard macro inputs.
Pulse checks use the local distortion at each pin. Only clock insertion
includes the additional latency behind a child's clock input.
"""

import csv
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TypeAlias

from fabric_timing.configuration.inputs import file, identifier
from fabric_timing.measurement.child_clocks import ChildClocks
from fabric_timing.measurement.clock_checks import ClockChecks
from fabric_timing.measurement.clock_probe import _ClockProbe
from fabric_timing.measurement.clock_tree import _Edge, _insertions, _Sinks
from fabric_timing.measurement.opensta import Sta, unannotated

_Pulse: TypeAlias = tuple[list[float], list[float]]
_Tree: TypeAlias = dict[str, dict[str, list[float]]]
_Row: TypeAlias = dict[str, str | float | int]


@dataclass(frozen=True)
class _Witness:
    """Record the sink that limits one source pulse.

    Attributes
    ----------
    source, local : str
        Pulse polarities at the clock input and sink.
    pin : str
        Limiting sink. Its numeric fields retain insertions, slews, local limit,
        signed distortion and both computed and native requirements in ns.
        Native requirements can be absent at pins that also forward a clock.
    """

    source: str
    pin: str
    local: str
    rise_early_ns: float
    fall_early_ns: float
    rise_late_ns: float
    fall_late_ns: float
    rise_slew_late_ns: float
    fall_slew_late_ns: float
    local_limit_ns: float
    distortion_ns: float
    required_ns: float
    native_ns: float | None


def _sinks(report: str) -> _Sinks:
    """Match the reported count to unique, fully propagated clock pins.

    Parameters
    ----------
    report : str
        Completed OpenSTA sweep log at a single input transition.

    Returns
    -------
    dict
        Clock pin names mapped to their rising and falling edge records.
    """
    count = re.search(r"^COUNT (\d+)$", report, re.MULTILINE)
    if not count or "PULSE_DONE" not in report.splitlines():
        raise ValueError("Incomplete pulse measurement")
    sinks = {}
    for row in report.splitlines():
        if not row.startswith("FF\t"):
            continue
        _, pin, *data = row.split("\t")
        rise = _Edge.parse(pin, data[:6])
        fall = _Edge.parse(pin, data[6:])
        if pin in sinks or rise.source == fall.source:
            raise ValueError(f"Duplicate clock pin or ambiguous polarity at {pin}")
        sinks[pin] = rise, fall
    if not sinks or len(sinks) != int(count[1]):
        raise ValueError(f"Expected {count[1]} clock pins, found {len(sinks)}")
    return sinks


def _analyze(report: str, sinks: _Sinks | None = None) -> tuple[int, dict[str, _Witness]]:
    """Compute pulse requirements and compare with native OpenSTA checks.

    Parameters
    ----------
    report : str
        Log containing sink data and native width checks.
    sinks : dict, optional
        Parsed sink data from a simultaneous insertion sweep.

    Returns
    -------
    int
        Number of distinct sink pins.
    dict
        Limiting sink for each source pulse polarity.
    """
    sinks = _sinks(report) if sinks is None else sinks
    native = {
        (name, level): (float(limit), float(width), float(slack))
        for name, level, limit, width, slack in _ClockProbe.check.findall(report)
    }
    # OpenSTA skips width reports on pins that also forward a clock.
    # Their evaluated Liberty width arcs remain mandatory and contribute to
    # the parent using only the actual network distortion to the child input.
    through = set(re.findall(r"^FORWARDING (\S+)$", report, re.MULTILINE))
    worst: dict[str, _Witness] = {}
    for pin, (rise, fall) in sinks.items():
        # With one clock tree, native opposite-edge CRPR removes the smaller
        # of the two early/late spreads. This leaves the larger paired skew.
        for level, opening, closing in (("high", rise, fall), ("low", fall, rise)):
            if opening.limit is None:
                raise ValueError(f"Missing {level} pulse check at {pin}")
            delta = max(opening.early - closing.early, opening.late - closing.late)
            required = opening.limit + delta
            check = native.get((pin, level))
            expected = (opening.limit, 10.0 - delta, 10.0 - required)
            if check is None:
                other = "low" if level == "high" else "high"
                if pin not in through or (pin, other) in native:
                    raise ValueError(f"Missing native {level} check at {pin}")
            elif not all(abs(a - b) <= 0.00001 for a, b in zip(check, expected)):
                raise ValueError(f"Native {level} check disagrees at {pin}: {check}")
            previous = worst.get(opening.source)
            if previous is None or (required, pin) > (previous.required_ns, previous.pin):
                worst[opening.source] = _Witness(
                    opening.source,
                    pin,
                    level,
                    rise.early,
                    fall.early,
                    rise.late,
                    fall.late,
                    rise.slew,
                    fall.slew,
                    opening.limit,
                    delta,
                    required,
                    10.0 - check[2] if check is not None else None,
                )
    return len(sinks), worst


def _csv(path: Path, rows: list[_Row]) -> None:
    """Write a measurement report with a header in record order.

    Parameters
    ----------
    path : Path
        Target CSV file.
    rows : list of dict
        Nonempty records sharing the same fields.
    """
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


@dataclass(frozen=True)
class PulseAnalyzer:
    """Characterize one clock at one PVT across all active clock sinks.

    Parameters
    ----------
    sta : Path
        OpenSTA executable.
    libraries : tuple of Path
        Liberty files for this corner.
    netlist : Path
        Structural Verilog design.
    spef : Path or None
        Parasitic network, if supplied.
    top, clock : str
        Linked module and input clock port.
    work : Path
        Working directory for this clock and corner.
    cases : tuple of (str, int), optional
        Static input assignments to apply before propagation.
    children : ChildClocks or None, optional
        Child clock sinks and the timing tables of their internal paths.
    child_constraints : str, optional
        Per-instance constraint commands to apply on every fresh link.
    forwarded : tuple of str, optional
        Clock outputs reached from this source, for auditing extracted branches.
    """

    sta: Path
    libraries: tuple[Path, ...]
    netlist: Path
    spef: Path | None
    top: str
    clock: str
    work: Path
    cases: tuple[tuple[str, int], ...] = ()
    children: ChildClocks | None = None
    child_constraints: str = ""
    forwarded: tuple[str, ...] = ()

    def measure(self, slews: tuple[float, ...]) -> tuple[list[float], list[float]]:
        """Measure minimum input pulse widths.

        Parameters
        ----------
        slews : tuple of float
            Paired rise and fall input transitions in ns.

        Returns
        -------
        tuple of lists
            High and low minima in ns, preserving the requested order.
        """
        pulse, _ = self.characterize(slews, pulse=True, tree=False)
        assert pulse is not None
        return pulse

    def characterize(
        self,
        slews: tuple[float, ...],
        *,
        pulse: bool,
        tree: bool,
        ideal_drivers: frozenset[str] = frozenset(),
    ) -> tuple[_Pulse | None, _Tree | None]:
        """Share each propagated clock graph across the requested measurements.

        Parameters
        ----------
        slews : tuple of float
            Input transitions in ns.
        pulse, tree : bool
            Enable pulse checks and internal clock latency tables independently.
        ideal_drivers : frozenset of str, optional
            Flattened terminals confined to deliberately omitted RC views.
            Unannotated clock drivers outside this set still fail the audit.

        Returns
        -------
        tuple or None
            High and low widths in ns when requested.
        dict or None
            Insertion delays in ns keyed by bound and edge when requested.
        """
        if not (pulse or tree):
            return None, None
        if not slews or any(not math.isfinite(x) or x < 0 for x in slews):
            raise ValueError("Expected finite nonnegative clock slews in ns")
        if not self.libraries:
            raise ValueError("Expected a Liberty library for the target PVT")
        sta = Sta(file(self.sta), self.work.resolve())
        link = sta.link(
            tuple(map(file, self.libraries)),
            file(self.netlist),
            identifier(self.top),
            file(self.spef) if self.spef is not None else None,
        )
        link += "\nset_cmd_units -time ns -capacitance pF\n"
        link += sta.cases(self.cases) + "\n" + self.child_constraints
        outputs = " ".join(identifier(pin, bus=True) for pin in self.forwarded) if self.spef else ""
        link += f"\nset clock_outputs {{{outputs}}}\n"
        macros = self.children.instances if self.children else ()
        probe = _ClockProbe.setup + ClockChecks.macro_pins(macros) + _ClockProbe.script
        port = identifier(self.clock, bus=True)
        rows: list[_Row] = []
        insertions: list[_Row] = []
        children: list[_Row] = []
        latency: _Tree = {mode: {"rise": [], "fall": []} for mode in ("min", "max")}
        results: dict[str, list[float]] = {"high": [], "low": []}
        for index, slew in enumerate(slews):
            setup = f"set port {{{port}}}\nset slew {float(slew)}\nset check_width {int(pulse)}"
            script = link + "\n" + setup + "\n" + probe
            report = sta.run(script)
            (self.work / f"pulse_{index}.log").write_text(report)
            if self.spef is not None:
                nodes = set(re.findall(r"^NODE (.+)$", report, re.MULTILINE))
                missing = (unannotated(report) & nodes) - ideal_drivers
                if missing:
                    examples = sorted(missing)[:10]
                    raise ValueError(
                        f"SPEF missing clock drivers on {port} ({len(missing)} total): {examples}"
                    )
            sinks = _sinks(report)
            endpoints = sinks
            if self.children is not None:
                endpoints = self.children.combine(report, sinks, slew, children)
            if tree:
                for mode, edge, delay, pin in _insertions(endpoints):
                    latency[mode][edge].append(delay)
                    insertions.append(
                        dict(
                            input_slew_ns=slew,
                            pins=len(sinks),
                            mode=mode,
                            edge=edge,
                            delay_ns=delay,
                            pin=pin,
                        )
                    )
            if pulse:
                count, worst = _analyze(report, sinks)
                for level, values in results.items():
                    witness = worst[level]
                    values.append(max(0.0, witness.required_ns))
                    rows.append(dict(input_slew_ns=slew, pins=count, **asdict(witness)))
        if children:
            _csv(self.work / "children.csv", children)
            missing_tree = {r["pin"] for r in children if r["model"] == "boundary_only"}
            if tree and missing_tree:
                print(
                    f"{port}  {len(missing_tree)} child clock pin(s) lack internal latency "
                    f"tables. Insertion stops at those pins. See child_clocks_{port}.csv.",
                    flush=True,
                )
        if pulse:
            _csv(self.work / "witnesses.csv", rows)
        if tree:
            _csv(self.work / "insertions.csv", insertions)
        return (results["high"], results["low"]) if pulse else None, latency if tree else None
