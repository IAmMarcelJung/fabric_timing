"""Trace clock ladders through mapped tiles regardless of grid direction."""

from pathlib import Path
from typing import TypeAlias

import pytest

from fabric_timing import Characterizer, Corner, Fabric, Grid, Project, RegisterCell, Sampling
from tests.support.model_report import record
from tests.support.workspace import Workspace

Ladder: TypeAlias = tuple[str, str]


def _fabric(folder: Path, first: Ladder, second: Ladder) -> Fabric:
    """Wire two clock ladders through a two-by-two array of identical tiles.

    Parameters
    ----------
    folder : Path
        Directory for the generated structural netlists.
    first, second : Ladder
        Tile sites in physical clock order, from entry to exit.

    Returns
    -------
    Fabric
        Mapped array with one common data input and four registered outputs.
        The second clock traverses an extra buffer before reaching its tiles.
    """
    tile = folder / "stage.v"
    tile.write_text("""module stage(input UserCLK, input d, output UserCLKo, output q);
wire tap, din, dout;
sg13cmos5l_buf_1 onward (.A(UserCLK), .X(UserCLKo));
sg13cmos5l_buf_1 leaf (.A(UserCLK), .X(tap));
sg13cmos5l_buf_1 capture (.A(d), .X(din));
sg13cmos5l_dfrbpq_1 reg0 (.D(din), .CLK(tap), .RESET_B(1'b1), .Q(dout));
sg13cmos5l_buf_1 launch (.A(dout), .X(q));
endmodule
""")
    top = folder / "ladder.v"
    lines = [
        "module ladder(input alpha, input beta, input d,",
        "    output q00, output q01, output q10, output q11,",
        f"    output exit{first[1]}, output exit{second[1]});",
        "wire delayed, hop_alpha, hop_beta;",
        "sg13cmos5l_buf_1 entry (.A(beta), .X(delayed));",
    ]
    for root, start, (near, far) in (("alpha", "alpha", first), ("beta", "delayed", second)):
        lines.extend(
            [
                f"stage t{near} (.UserCLK({start}), .UserCLKo(hop_{root}), .d(d), .q(q{near}));",
                f"stage t{far} (.UserCLK(hop_{root}), .UserCLKo(exit{far}), .d(d), .q(q{far}));",
            ]
        )
    top.write_text("\n".join([*lines, "endmodule", ""]))
    return Fabric(
        "ladder",
        ("beta", "alpha"),
        netlist=top,
        tiles={"stage": (tile, None)},
        forwarded={f"exit{first[1]}": "alpha", f"exit{second[1]}": "beta"},
    )


def _pin_body(liberty: str, pin: str) -> str:
    """Isolate one output or clock in the exported Liberty file.

    Parameters
    ----------
    liberty : str
        Text of the generated library.
    pin : str
        Scalar port to check.

    Returns
    -------
    str
        Body containing this pin's timing groups.
    """
    return liberty.split(f'pin ("{pin}") {{', 1)[1].split('        pin ("', 1)[0]


@pytest.mark.real
@pytest.mark.skipif(not Workspace.sta.is_file(), reason="OpenSTA unavailable")
@pytest.mark.parametrize(
    ("first", "second"),
    [
        pytest.param(("01", "00"), ("11", "10"), id="S2N"),
        pytest.param(("00", "01"), ("10", "11"), id="N2S"),
        pytest.param(("00", "10"), ("01", "11"), id="W2E"),
        pytest.param(("10", "00"), ("11", "01"), id="E2W"),
    ],
)
def test_reversible_ladders(tmp_path: Path, first: Ladder, second: Ladder) -> None:
    """Follow the wired predecessors when the X or Y order reverses.

    Site names use XY with Y increasing southward. Reversing the chain
    changes which register sees the longer path, preserving clock polarity.
    """
    project = Project(
        _fabric(tmp_path, first, second),
        (Corner("typ", (Workspace.typical_lib,)),),
        Workspace.sta,
        grid=Grid((0.0, 0.1), (0.0, 0.1), (0.0, 0.02)),
        clock_tree=True,
        sampling=Sampling(
            RegisterCell("sg13cmos5l_dfrbpq_1"), paths_per_pin=1, ties={"RESET_B": 1}
        ),
    )
    release = Characterizer(project, jobs=2).generate(tmp_path / "release")
    report = record(release, "typ")
    pins = report["pins"]
    lib = (release / "typ/ladder_interface.lib").read_text()
    # The common input must get one path per domain even with a budget of one.
    assert report["details"]["sampled_paths"] == 6
    assert set(pins["d"]["arcs"]) == {"alpha", "beta"}
    for root, (near, far) in (("alpha", first), ("beta", second)):
        for pin in (f"q{near}", f"q{far}", f"exit{far}"):
            assert list(pins[pin]["arcs"]) == [root]
            assert f'related_pin : "{root}";' in _pin_body(lib, pin)
        forwarded = _pin_body(lib, f"exit{far}")
        assert f'function : "{root}";' in forwarded
        assert "timing_type : combinational;" in forwarded
        assert "timing_sense : positive_unate;" in forwarded
        clock = _pin_body(lib, root)
        assert "min_clock_tree_path" in clock and "max_clock_tree_path" in clock
        assert clock.count("timing_sense : positive_unate;") == 2
        for edge in ("rise", "fall"):
            start = pins[f"q{near}"]["arcs"][root]["tables"][edge]["late"]
            end = pins[f"q{far}"]["arcs"][root]["tables"][edge]["late"]
            assert end[1][1] > start[1][1]
    a, b = pins["alpha"]["tree"], pins["beta"]["tree"]
    assert a and b
    for edge in ("rise", "fall"):
        for mode in ("min", "max"):
            assert b[mode][edge][1] > a[mode][edge][1]
        assert a["max"][edge][1] > a["min"][edge][1]
        assert b["max"][edge][1] > b["min"][edge][1]
        short = pins[f"exit{first[1]}"]["arcs"]["alpha"]["tables"][edge]["late"]
        long = pins[f"exit{second[1]}"]["arcs"]["beta"]["tables"][edge]["late"]
        assert long[1][1] > short[1][1]
