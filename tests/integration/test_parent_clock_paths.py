"""Cross-check a nested release with native clock and path reports in a chip fixture."""

import csv
import re
from dataclasses import replace
from pathlib import Path
from typing import ClassVar

import pytest

from fabric_timing import Characterizer, Fabric, Grid, Macro, Project
from fabric_timing.measurement.opensta import Sta
from tests.support.workspace import Workspace


class _Harness:
    """Drive the parent from an external FF and capture the buffered child output."""

    wrapper: ClassVar[str] = """module link_test(
    input north, south, x, ref_clk, d1, output y, q1, monitor);
wire d0, q0;
sg13cmos5l_dfrbpq_1 launch (.CLK(ref_clk), .D(x), .Q(d0), .RESET_B(1'b1));
row_system dut (.north(north), .south(south), .d0(d0), .d1(d1),
                .q0(q0), .q1(q1), .monitor(monitor));
sg13cmos5l_dfrbpq_1 capture (.CLK(ref_clk), .D(q0), .Q(y), .RESET_B(1'b1));
endmodule
"""

    # Force propagation to the observer beyond the child forwarding arc.
    # A cold latency query may stop at the first macro clock pin.
    queries: ClassVar[str] = """
create_clock -name N -period 20 [get_ports north]
create_clock -name S -period 20 [get_ports south]
create_clock -name R -period 20 [get_ports ref_clk]
set_input_transition 0.25 [all_inputs]
set_input_delay 0 -clock R [get_ports d1]
set_output_delay 0 -clock R [get_ports {q1 monitor}]
set_load 0.01 [all_outputs]
set_propagated_clock [all_clocks]
::sta::find_timing_cmd 0
report_clock_latency -clocks {N S} -include_internal_latency -digits 9
foreach {name pin} [list input $target output capture/D forwarded monitor] {
    foreach mode {min_rise min_fall max_rise max_fall} {
        set path [lindex [find_timing_paths -to $pin -path_delay $mode] 0]
        puts "SLACK $name $mode [get_property $path slack]"
    }
}
"""

    @classmethod
    def measure(
        cls, root: Path, *, expanded: bool, companion: bool = True
    ) -> tuple[list[float], dict[str, float]]:
        """Report propagated latencies and slack independently of the library writer.

        Parameters
        ----------
        root : Path
            Scratch directory with the two generated releases.
        expanded : bool
            Link the parent logic and child pair, or the collapsed parent cell.
        companion : bool, optional
            Disable only for the Liberty-only negative control.

        Returns
        -------
        tuple
            Native clock extrema and setup or hold slack by endpoint and edge.
        """
        netlist = root / "link_test.v"
        netlist.write_text(cls.wrapper)
        commands = [f"read_liberty {{{Workspace.typical_lib}}}"]
        if expanded:
            library = root / "child/typ/row_array_interface.lib"
            commands.append(f"read_verilog {{{Workspace.examples}/hierarchical/parent.v}}")
            instance = "dut/tile"
            endpoint = "dut/tile/din[0]"
        else:
            library = root / "parent/typ/row_system_interface.lib"
            instance = "dut"
            endpoint = "dut/d0"
        sta = Sta(Workspace.sta, root)
        commands.append(sta.link((library,), netlist, "link_test", None))
        if companion:
            commands.extend(
                (f"set FABRIC_INSTANCE {instance}", f"source {{{library.with_suffix('.sdc')}}}")
            )
        commands.extend((f"set target {{{endpoint}}}", cls.queries))
        report = sta.run("\n".join(commands))
        if expanded:
            assert "network latency dut/observer/CLK" in report
            assert "network latency dut/tile/clk_north" in report
        else:
            assert "internal clock latency" in report
        times = re.findall(r"^\s*(\S+)\s+(\S+) latency$", report, re.MULTILINE)
        latency = [float(value) for pair in times for value in pair]
        slack = {
            f"{name}/{mode}": float(value)
            for name, mode, value in re.findall(r"^SLACK (\S+) (\S+) (\S+)$", report, re.MULTILINE)
        }
        assert len(latency) == 8 and len(slack) == 12
        return latency, slack


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
def test_two_clock_pins_on_one_child(tmp_path: Path) -> None:
    """Preserve both domains, local forwarding and external timing through publication."""
    rows = Project.load(Workspace.examples / "rows/rows_project.json")
    typ = next(corner for corner in rows.corners if corner.name == "typ")
    grid = Grid(clock=(0, 0.25), data=(0, 0.1), loads=(0, 0.01))
    child = replace(rows, corners=(typ,), grid=grid)
    release = Characterizer(child, jobs=1).generate(tmp_path / "child")
    lib = release / "typ/row_array_interface.lib"
    corner = replace(typ, macros={"tile": Macro(lib, lib.with_suffix(".sdc"))})
    netlist = Workspace.examples / "hierarchical/parent.v"
    fabric = Fabric("row_system", ("north", "south"), netlist=netlist)
    project = replace(child, fabric=fabric, corners=(corner,))
    parent = Characterizer(project, jobs=1).generate(tmp_path / "parent")
    reports = parent / "reports/typ"
    # The north clock is forwarded to the external observer flip-flop too.
    for clock, count in (("north", 2), ("south", 1)):
        with (reports / f"tree_{clock}.csv").open() as stream:
            rows_by_pin = list(csv.DictReader(stream))
        assert {int(r["pins"]) for r in rows_by_pin} == {count}
        with (reports / f"child_clocks_{clock}.csv").open() as stream:
            assert {r["pin"] for r in csv.DictReader(stream)} == {f"tile/clk_{clock}"}

    native_clock, native = _Harness.measure(tmp_path, expanded=True)
    paired_clock, paired = _Harness.measure(tmp_path, expanded=False)
    _, bare = _Harness.measure(tmp_path, expanded=False, companion=False)
    assert paired_clock == pytest.approx(native_clock, abs=1e-6)
    for endpoint, slack in native.items():
        if endpoint.startswith("input/") or "/max_" in endpoint:
            assert paired[endpoint] == pytest.approx(slack, abs=1e-5)
        else:
            # One minimum across loads and slews is intentionally conservative.
            assert paired[endpoint] < slack < bare[endpoint]
