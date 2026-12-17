"""Exercise source-edge validation on mixed direct and inverted clock branches."""

from dataclasses import replace
from pathlib import Path

import pytest

from fabric_timing import Characterizer, Fabric, Grid, Project
from tests.support.model_report import record
from tests.support.workspace import Workspace


def _ladder(
    directory: Path, sampled: bool, *, register: str = "restored", forwarded: str = "restored"
) -> Project:
    """Create a clock ladder with separately selectable output and register taps.

    Parameters
    ----------
    directory : Path
        Scratch directory for the mapped design.
    sampled : bool
        Use the sampled provider if true and structural timing otherwise.
    register, forwarded : str, optional
        Select the net after one inverter (inverted) or two (restored).

    Returns
    -------
    Project
        Single-corner sweep with both optional clock reports disabled.
    """
    netlist = directory / "ladder.v"
    netlist.write_text(f"""module ladder(input clk, a, b, output p, q, clk_out);
    wire inverted, restored;
    sg13cmos5l_inv_1 west (.A(clk), .Y(inverted));
    sg13cmos5l_inv_1 east (.A(inverted), .Y(restored));
    sg13cmos5l_buf_1 forward (.A({forwarded}), .X(clk_out));
    sg13cmos5l_dfrbpq_1 near (.CLK(clk), .D(a), .Q(p), .RESET_B(1'b1));
    sg13cmos5l_dfrbpq_1 far (.CLK({register}), .D(b), .Q(q), .RESET_B(1'b1));
endmodule
""")
    base = Project.load(Workspace.examples / "programmable/programmable_project.json")
    return replace(
        base,
        fabric=Fabric("ladder", ("clk",), netlist, forwarded={"clk_out": "clk"}),
        grid=Grid((0, 0.25), (0, 0.1), (0, 0.02)),
        pulse=False,
        clock_tree=False,
        sampling=base.sampling if sampled else None,
    )


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.exists(), reason="OpenSTA unavailable")
@pytest.mark.parametrize("sampled", [False, True], ids=["structural", "sampled"])
class TestClockPolarity:
    """Check both providers through publication and OpenSTA model readback."""

    def test_external_load_on_internal_clock(self, tmp_path: Path, sampled: bool) -> None:
        """Check the final driver before a standalone child becomes a hard macro."""
        project = _ladder(tmp_path, sampled, register="clk_out")
        with pytest.raises(RuntimeError, match="shares driver .* with sink far/CLK"):
            Characterizer(project).generate(tmp_path / "out")

    @pytest.mark.parametrize("pulse", [False, True])
    def test_one_inverted_register(self, tmp_path: Path, sampled: bool, pulse: bool) -> None:
        """Reject a falling source edge even beside a valid rising-edge register."""
        project = replace(_ladder(tmp_path, sampled, register="inverted"), pulse=pulse)
        with pytest.raises(RuntimeError, match="Falling-edge.*far/CLK"):
            Characterizer(project).generate(tmp_path / "out")

    @pytest.mark.parametrize("tree", [False, True])
    def test_only_the_export_is_inverted(self, tmp_path: Path, sampled: bool, tree: bool) -> None:
        """Compare both ends of a forwarded path independently of register polarity."""
        project = replace(_ladder(tmp_path, sampled, forwarded="inverted"), clock_tree=tree)
        with pytest.raises(RuntimeError, match="Inverted forwarded clock at clk_out from clk"):
            Characterizer(project).generate(tmp_path / "out")

    def test_even_inverters(self, tmp_path: Path, sampled: bool) -> None:
        """Preserve both data and forwarded-clock arcs when the second stage restores phase."""
        project = replace(_ladder(tmp_path, sampled), pulse=True, clock_tree=True)
        root = Characterizer(project).generate(tmp_path / "out")
        pins = record(root, "typ")["pins"]
        for port in ("a", "b", "p", "q", "clk_out"):
            assert list(pins[port]["arcs"]) == ["clk"]
        tree = pins["clk"]["tree"]
        assert tree is not None
        for edge in ("rise", "fall"):
            assert tree["min"][edge][0] == 0
            assert 0 < tree["max"][edge][0] < project.period_ns / 2
            delay = pins["clk_out"]["arcs"]["clk"]["tables"][edge]["late"][0][0]
            assert tree["max"][edge][0] < delay < project.period_ns / 2
