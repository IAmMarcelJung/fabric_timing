"""Compare asynchronous release timing on mapped flops and reloaded macro views."""

from dataclasses import replace
from pathlib import Path
from typing import TypeAlias

import pytest

from fabric_timing import Characterizer, Corner, Fabric, Grid, Macro, Project
from fabric_timing.measurement.opensta import Sta
from tests.support.model_report import record
from tests.support.workspace import Workspace

Check: TypeAlias = tuple[str, str, str, str]


def _project(folder: Path, *, mixed: bool = False) -> Project:
    """Use one active-low reset on two clocks and an active-high reset on one.

    Parameters
    ----------
    folder : Path
        Scratch directory for the mapped reference.
    mixed : bool, optional
        Drive a data pin from the same port as an asynchronous control.

    Returns
    -------
    Project
        Small two-clock characterization with independent clock and data axes.
    """
    netlist = folder / "bank.v"
    netlist.write_text(f"""module bank(input a, b, d, rn, r, output x, y, z, tap);
wire n, rb;
sg13cmos5l_buf_1 buffer(.A(a),.X(n));
sg13cmos5l_buf_1 forward(.A(n),.X(tap));
sg13cmos5l_inv_1 invert(.A(r),.Y(rb));
sg13cmos5l_dfrbpq_1 f0(.D({"rn" if mixed else "d"}),.CLK(n),.RESET_B(rn),.Q(x));
sg13cmos5l_dfrbpq_1 f1(.D(d),.CLK(b),.RESET_B(rn),.Q(y));
sg13cmos5l_dfrbpq_1 f2(.D(d),.CLK(n),.RESET_B(rb),.Q(z));
endmodule
""")
    fabric = Fabric(
        "bank", ("a", "b"), netlist, forwarded={"tap": "a"}, resets={"rn": "rise", "r": "fall"}
    )
    return Project(
        fabric,
        (Corner("typ", (Workspace.typical_lib,)),),
        Workspace.sta,
        grid=Grid((0, 0.1), (0, 0.25), (0, 0.02)),
        pulse=False,
        period_ns=11,
    )


def _measure(sta: Sta, link: str, clock: float, data: float) -> dict[Check, float]:
    """Query actual OpenSTA check names and slack for both reset edges.

    Parameters
    ----------
    sta : Sta
        Runner for an independent timing session.
    link : str
        Inputs for the mapped design or a wrapper around a generated Liberty.
    clock, data : float
        Input transitions in ns.

    Returns
    -------
    dict
        Slack by reset, related clock, deasserting edge and timing check.
    """
    result = sta.run(
        link
        + f"set cs {clock}\nset ds {data}\n"
        + r"""
create_clock -name v -period 11
foreach clk {a b} {
    create_clock -name $clk -period 11 [get_ports $clk]
    set_input_transition $cs [get_ports $clk]
    set_propagated_clock [get_clocks $clk]
}
set_input_delay 0 -clock v [get_ports {d r rn}]
set_input_transition $ds [get_ports {d r rn}]
foreach clk {a b} {
    foreach pin {rn r} {
        foreach edge {rise fall} {
            foreach mode {min max} {
                foreach path [find_timing_paths -${edge}_from [get_ports $pin] \
                                  -to [get_clocks $clk] -path_delay $mode] {
                    puts "CHECK $pin $clk $edge [$path check_role] [get_property $path slack]"
                }
            }
        }
    }
}
"""
    )
    checks = {}
    for line in result.splitlines():
        if line.startswith("CHECK "):
            _, pin, clk, edge, kind, value = line.split()
            checks[pin, clk, edge, kind] = float(value)
    return checks


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.exists(), reason="OpenSTA unavailable")
class TestResetChecks:
    """Verify release-edge coverage and reject incompatible control declarations."""

    def test_release_checks_survive_hierarchy(self, tmp_path: Path) -> None:
        """Compare every check on the netlist, exported cell and a second export."""
        project = _project(tmp_path)
        child = Characterizer(project).generate(tmp_path / "child")
        lib = child / "typ/bank_interface.lib"
        macro = Macro(lib, lib.with_suffix(".sdc"))
        wrapper = tmp_path / "parent.v"
        wrapper.write_text("""module parent(input a,b,d,rn,r, output x,y,z,tap);
bank dut(.a(a),.b(b),.d(d),.rn(rn),.r(r),.x(x),.y(y),.z(z),.tap(tap));
endmodule
""")
        parent = replace(
            project,
            fabric=replace(project.fabric, top="parent", netlist=wrapper),
            corners=(replace(project.corners[0], macros={"dut": macro}),),
        )
        outer = Characterizer(parent).generate(tmp_path / "outer")
        parent_lib = outer / "typ/parent_interface.lib"
        shell = tmp_path / "shell.v"
        shell.write_text(
            wrapper.read_text()
            .replace("module parent", "module shell")
            .replace("bank dut", "parent dut")
        )
        expected = {
            (pin, root, edge, kind)
            for pin, root, edge in (("rn", "a", "rise"), ("rn", "b", "rise"), ("r", "a", "fall"))
            for kind in ("recovery", "removal")
        }
        sta = Sta(Workspace.sta, tmp_path / "compare")
        flat = sta.link((Workspace.typical_lib,), tmp_path / "bank.v", "bank", None)
        for root, view, netlist, top in (
            (child, lib, wrapper, "parent"),
            (outer, parent_lib, shell, "shell"),
        ):
            pins = record(root, "typ")["pins"]
            assert set(pins["d"]["arcs"]["a"]["tables"]["rise"]) == {"setup", "hold"}
            for pin, clock, edge, _ in expected:
                tables = pins[pin]["arcs"][clock]["tables"]
                assert set(tables) == {edge}
                assert set(tables[edge]) == {"recovery", "removal"}
            link = sta.link((view,), netlist, top, None)
            for clock_slew in project.grid.clock:
                for data_slew in project.grid.data:
                    reference = _measure(sta, flat, clock_slew, data_slew)
                    assert set(reference) == expected
                    observed = _measure(sta, link, clock_slew, data_slew)
                    assert observed == pytest.approx(reference, abs=1e-5)

    @pytest.mark.parametrize(
        "resets,mixed,reason",
        [
            ({"rn": "rise", "r": "rise"}, False, "deasserts on fall"),
            ({"rn": "rise"}, False, "Declare r as an asynchronous reset"),
            ({"rn": "rise", "r": "fall"}, True, "Reset rn has hold"),
        ],
    )
    def test_reject_ambiguous_checks(
        self, tmp_path: Path, resets: dict[str, str], mixed: bool, reason: str
    ) -> None:
        """Reject wrong polarity, undeclared controls and mixed reset/data use."""
        project = _project(tmp_path, mixed=mixed)
        invalid = replace(project, fabric=replace(project.fabric, resets=resets))
        with pytest.raises(RuntimeError, match=reason):
            Characterizer(invalid).generate(tmp_path / "invalid")
