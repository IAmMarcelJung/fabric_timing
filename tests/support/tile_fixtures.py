"""Build deterministic gate-level and parasitic fixtures for tile and flow tests."""

import re
import subprocess
from pathlib import Path

import pytest

from fabric_timing.tiles import Assembly, Tile
from tests.support.workspace import Workspace


def make_spef(name: str, nets: dict[str, list[str]]) -> str:
    """Make a 3 fF star per net with a 5 ohm branch to each named terminal.

    Parameters
    ----------
    name : str
        Module name.
    nets : dict of str to list of str
        Terminals for each generated net.

    Returns
    -------
    str
        Complete synthetic SPEF text.
    """
    lines = [
        '*SPEF "ieee 1481-1999"',
        f'*DESIGN "{name}"',
        '*DATE "synthetic example"',
        '*VENDOR "fabric-timing"',
        '*PROGRAM "fabric-timing"',
        '*VERSION "1"',
        '*DESIGN_FLOW "NAME_SCOPE LOCAL" "PIN_CAP NONE"',
        "*DIVIDER /",
        "*DELIMITER :",
        "*BUS_DELIMITER []",
        "*T_UNIT 1 NS",
        "*C_UNIT 1 FF",
        "*R_UNIT 1 OHM",
        "*L_UNIT 1 HENRY",
        "*NAME_MAP",
        *(f"*{i} {n}" for i, n in enumerate(nets, 1)),
    ]
    for i, terms in enumerate(nets.values(), 1):
        lines.extend([f"*D_NET *{i} 3", "*CONN"])
        pins = []
        for term in terms:
            node, _direction = term.split()
            pins.append(node)
            lines.append(("*I " if ":" in node else "*P ") + term)
        lines.extend(["*CAP", f"1 *{i}:1 3", "*RES"])
        lines.extend(f"{k} {p} *{i}:1 5" for k, p in enumerate(pins, 1))
        lines.append("*END")
    return "\n".join(lines) + "\n"


def make_chain(tmp_path: Path, count: int) -> Assembly:
    """Build a compact registered array with matching top and row SPEFs.

    Parameters
    ----------
    tmp_path : Path
        Directory receiving the synthetic Verilog and SPEF files.
    count : int
        Number of parallel registered bits sharing one buffered clock.

    Returns
    -------
    Assembly
        Parent module ``fabric`` with ports ``clk``, ``d`` and ``q``.
    """
    tmp_path.mkdir(exist_ok=True, parents=True)
    row = tmp_path / "row.v"
    row.write_text("""module row(C, D, Q);
 input C, D;
 output Q;
 wire ci, di, qi;
 sg13cmos5l_buf_1 cb (.A(C), .X(ci));
 sg13cmos5l_buf_1 db (.A(D), .X(di));
 sg13cmos5l_dfrbpq_1 ff (.CLK(ci), .D(di), .RESET_B(1'b1), .Q(qi));
 sg13cmos5l_buf_1 qb (.A(qi), .X(Q));
endmodule
""")
    local = tmp_path / "row.spef"
    local.write_text(
        make_spef(
            "row",
            {
                "C": ["C I", "cb:A I"],
                "ci": ["cb:X O", "ff:CLK I"],
                "D": ["D I", "db:A I"],
                "di": ["db:X O", "ff:D I"],
                "Q": ["qb:X O", "Q O"],
                "qi": ["ff:Q O", "qb:A I"],
            },
        )
    )
    top = tmp_path / "fabric.v"
    code = [f"module fabric(input clk, input [{count - 1}:0] d, output [{count - 1}:0] q);"]
    nets = {"clk": ["clk I"]}
    for i in range(count):
        code.append(f"row row{i} (.D(d[{i}]), .Q(q[{i}]), .C(clk));")
        nets["clk"].append(f"row{i}:C I")
        nets[f"d[{i}]"] = [f"d[{i}] I", f"row{i}:D I"]
        nets[f"q[{i}]"] = [f"q[{i}] O", f"row{i}:Q O"]
    top.write_text("\n".join([*code, "endmodule", ""]))
    parasitics = tmp_path / "fabric.spef"
    parasitics.write_text(make_spef("fabric", nets))
    return Assembly("fabric", top, parasitics, {"row": Tile(row, local)})


def check_view(tmp_path: Path, model: Assembly, checks: str, *, original: bool = False) -> str:
    """Run Tcl checks after loading the assembled or original physical view.

    Parameters
    ----------
    tmp_path : Path
        Workspace for scripts and intermediate files.
    model : Assembly
        Structural and extracted inputs to link.
    checks : str
        OpenSTA commands to execute after linking.
    original : bool, optional
        Read the original inputs directly when testing the reference.

    Returns
    -------
    str
        Combined OpenSTA log after verifying completion without warnings.
    """
    if not Workspace.sta.exists() or not Workspace.typical_lib.is_file():
        pytest.skip("Workspace OpenSTA and CMOS5L standard cells are required")
    flat, merged = (model.netlist, model.spef) if original else model.build(tmp_path / "view")
    read_rc = f"read_spef {{{merged}}}" if merged else ""
    script = tmp_path / "check.tcl"
    script.write_text(f"""read_liberty {{{Workspace.typical_lib}}}
read_verilog {{{flat}}}
if {{![link_design -no_black_boxes {model.top}]}} {{error "link"}}
{read_rc}
report_parasitic_annotation -report_unannotated
{checks}
puts DONE
exit
""")
    run = subprocess.run(
        [Workspace.sta, "-no_init", "-no_splash", "-exit", script],
        cwd=tmp_path,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    assert run.returncode == 0 and "DONE" in run.stdout, run.stdout
    assert not re.search(r"^(Warning|Error)", run.stdout, re.MULTILINE), run.stdout
    return run.stdout


def clock_tile() -> Tile:
    """Locate a routed clock buffer or skip when the optional archive is absent.

    Returns
    -------
    Tile
        Original gate-level netlist and nominal extraction.
    """
    views = Workspace.routed_tiles / "N_term_IO_W/macro/final_views"
    gates = views / "nl/N_term_IO_W.nl.v"
    rc = views / "spef/nom/N_term_IO_W.nom.spef"
    if not gates.is_file() or not rc.is_file():
        pytest.skip("Optional routed FABulous fixture from Project 14 unavailable")
    return Tile(gates, rc)
