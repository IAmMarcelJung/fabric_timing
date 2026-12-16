"""Measure clock insertion delays and pulse widths at a fabric input.

Each sweep propagates a reference clock to register pins. Pairing the local
edges preserves the clock distortion each flip-flop actually sees.
"""

import csv
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import ClassVar, TypeAlias

from fabric_timing.configuration.inputs import file, identifier
from fabric_timing.measurement.clock_tree import _Edge, _insertions, _Sinks
from fabric_timing.measurement.opensta import Sta, unannotated

_Pulse: TypeAlias = tuple[list[float], list[float]]
_Tree: TypeAlias = dict[str, dict[str, list[float]]]
_Row: TypeAlias = dict[str, str | float | int]


class _ClockProbe:
    """Pair the clock measurement program with the matching OpenSTA report pattern."""

    # Remove actual source edge arrival, including the 10 ns half-period
    # for the falling edge. OpenSTA's graph API returns seconds.
    script: ClassVar[str] = r"""
set_cmd_units -time ns
set source [get_ports $port]
if {[llength $source] != 1} {error "Expected one clock port $port"}
create_clock -name probe -period 20 $source
set_input_transition $slew $source
set_propagated_clock [get_clocks probe]
report_clock_latency -digits 9
set nodes [dict create]

proc insertion {vertex mode edge} {
    set it [$vertex path_iterator $edge $mode]
    if {![$it has_next]} {error "Unreachable $mode $edge clock edge"}
    set path [$it next]
    set start [$path start_path]
    if {[$it has_next] || [get_full_name [$start pin]] ne $::port} {
        error "Expected a unique propagated path from $::port"
    }
    foreach pin [$path pins] {dict set ::nodes [get_full_name $pin] 1}
    set data [list [$start edge] [expr {([$path arrival] - [$start arrival]) * 1e9}]]
    $it finish
    return $data
}

set pins [all_registers -clock probe -clock_pins -edge_triggered]
if {![llength $pins]} {error "No edge-triggered registers on $port"}
puts "COUNT [llength $pins]"
foreach pin $pins {
    set name [get_full_name $pin]
    set vertex [lindex [$pin vertices] 0]
    set fields [list FF $name]
    # Use the same evaluated clock-pin check as report_check_types. The
    # opening edge identifies the pulse polarity. No Liberty re-interpolation.
    if {$check_width} {
        set widths [dict create]
        foreach edge [get_timing_edges -from $pin -to $pin] {
            if {[$edge role] ne "width"} {continue}
            foreach arc [$edge timing_arcs] {
                set rf [$arc from_edge_name]
                if {[$edge cond] ne "" || [dict exists $widths $rf]} {
                    error "Ambiguous pulse check at $name"
                }
                set pair [$edge arc_delays $arc]
                if {[llength $pair] != 2} {error "Expected one PVT per run"}
                dict set widths $rf [expr {[lindex $pair 1] * 1e9}]
            }
        }
    } else {
        set widths [dict create rise - fall -]
    }
    foreach rf {rise fall} {
        if {![dict exists $widths $rf]} {error "Missing $rf pulse check at $name"}
        lappend fields [dict get $widths $rf] [expr {[$vertex slew $rf max] * 1e9}]
        foreach mode {min max} {
            lappend fields {*}[insertion $vertex $mode $rf]
        }
    }
    puts [join $fields "\t"]
}
foreach node [dict keys $nodes] {puts "NODE $node"}
if {$check_width} {
    set count [llength [all_registers -clock probe -clock_pins]]
    report_check_types -min_pulse_width -max_count [expr {2 * $count}] -digits 9 -no_line_splits
}
puts PULSE_DONE
"""

    check: ClassVar[re.Pattern[str]] = re.compile(
        r"^(.+?) \((high|low)\)\s+(\S+)\s+(\S+)\s+(\S+)\s+\((?:MET|VIOLATED)\)$", re.MULTILINE
    )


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
    native_ns: float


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
            if check is None or not all(abs(a - b) <= 0.00001 for a, b in zip(check, expected)):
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
                    10.0 - check[2],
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
    """Characterize one clock at one PVT across its connected flip-flops.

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
    """

    sta: Path
    libraries: tuple[Path, ...]
    netlist: Path
    spef: Path | None
    top: str
    clock: str
    work: Path
    cases: tuple[tuple[str, int], ...] = ()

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
        link += sta.cases(self.cases)
        port = identifier(self.clock, bus=True)
        rows: list[_Row] = []
        insertions: list[_Row] = []
        latency: _Tree = {mode: {"rise": [], "fall": []} for mode in ("min", "max")}
        results: dict[str, list[float]] = {"high": [], "low": []}
        for index, slew in enumerate(slews):
            setup = f"set port {{{port}}}\nset slew {float(slew)}\nset check_width {int(pulse)}"
            script = link + "\n" + setup + "\n" + _ClockProbe.script
            report = sta.run(script)
            (self.work / f"pulse_{index}.log").write_text(report)
            if self.spef is not None:
                nodes = set(re.findall(r"^NODE (.+)$", report, re.MULTILINE))
                missing = (unannotated(report) & nodes) - ideal_drivers
                if missing:
                    raise ValueError(f"SPEF missing clock drivers {sorted(missing)[:5]}")
            sinks = _sinks(report)
            if tree:
                for mode, edge, delay, pin in _insertions(sinks):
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
        if pulse:
            _csv(self.work / "witnesses.csv", rows)
        if tree:
            _csv(self.work / "insertions.csv", insertions)
        return (results["high"], results["low"]) if pulse else None, latency if tree else None
