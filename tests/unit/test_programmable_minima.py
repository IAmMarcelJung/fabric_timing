"""Check register grouping and NLDM bounds using two small independent libraries."""

import gzip
from pathlib import Path
from typing import ClassVar

import pytest

from fabric_timing.programmable.liberty_tables import read_pins
from fabric_timing.programmable.minimum_search import MinimumSearch, RegisterCell, RegisterClocks


class Circuit:
    """Share one data net between two capture clocks and mux their outputs."""

    registers: ClassVar[RegisterClocks] = {
        "left": (0.7, 0.8, 0.3, 0.4),
        "right": (0.9, 1.1, 0.3, 0.4),
    }
    register: ClassVar[RegisterCell] = RegisterCell(
        "FF.2", data="DI", output="OUT", clock="CP", ignored_cells=frozenset({"config"})
    )

    def __init__(self) -> None:
        """Leave the second FF output unconnected and tie the mux select."""
        self.ffs = {
            "left": {"DI": "data", "CP": "c1", "OUT": "q1"},
            "right": {"DI": "data", "CP": "c2", "OUT": "q2"},
        }
        self.cells = {
            "left": ("FF.2", self.ffs["left"]),
            "right": ("FF.2", self.ffs["right"]),
            "drive": ("BUF", {"IN[3]": "i", "Y": "data"}),
            "select": ("MUX", {"A": "q1", "B": "q2", "S": "1'b0", "Y": "o"}),
            "static": ("config", {"IN": "i"}),
        }
        self.programmable = {"i": "input", "o": "output"}


class Library:
    """Provide affine tables so every expected result follows by hand.

    Notes
    -----
    The transposed delay surface is 0.10 ns for rise or 0.12 ns for fall,
    plus 0.20 times input slew and 0.50 times receiver load. The local hold
    table overrides the clock and data indices declared in its template.
    """

    header: ClassVar[str] = """
        time_unit : "1 ns";
        capacitive_load_unit ( 1.0, "pF" );
        lu_table_template (delay_2d) {
            variable_1 : total_output_net_capacitance;
            variable_2 : input_net_transition;
            index_1 ("0,1");
            index_2 ("0,1");
        }
    """
    cap: ClassVar[str] = """
        direction : "input";
        capacitance : 0.05;
        rise_capacitance : 0.04;
        rise_capacitance_range (0.02, 0.08);
        fall_capacitance_range ("0.04, 0.10");
    """
    delay: ClassVar[str] = """
        cell_rise (delay_2d) { values ("0.1,0.3", "0.6,0.8"); }
        cell_fall (delay_2d) { values ("0.12,0.32", "0.62,0.82"); }
    """
    register: ClassVar[str] = """
        lu_table_template ("hold_template") {
            variable_1 : related_pin_transition;
            variable_2 : constrained_pin_transition;
            index_1 ("0,10");
            index_2 ("0,10");
        }
        cell ("FF.2") {
            pin (CP) { direction : input; capacitance : 0.1; }
            pin (DI) {
                CAP
                timing () {
                    related_pin : "CP";
                    timing_type : hold_rising;
                    rise_constraint (hold_template) {
                        index_1 ("0, 1"); index_2 ("0, 0.5, 1");
                        values ("0.05, 0.1, 0.15", "0.25, 0.3, 0.35");
                    }
                    fall_constraint (hold_template) {
                        index_1 ("0, 1"); index_2 ("0, 0.5, 1");
                        values ("0.08, 0.13, 0.18", "0.28, 0.33, 0.38");
                    }
                }
            }
            pin (OUT) {
                direction : output;
                timing () {
                    related_pin : "CP";
                    timing_type : rising_edge;
                    DELAY
                }
            }
            pin (QN) { direction : output; }
        }
    """
    gates: ClassVar[str] = """
        cell (BUF) {
            pin ("IN[3]") { CAP }
            pin (Y) {
                direction : output; function : "IN[3]";
                timing () {
                    related_pin : "IN[3]";
                    timing_sense : positive_unate;
                    DELAY
                }
            }
        }
        cell (MUX) {
            pin (A) { CAP }
            pin (B) { CAP }
            pin (S) { CAP }
            pin (Y) {
                direction : output; function : "(A*!S)+(B*S)";
                timing () {
                    related_pin : "A B";
                    timing_sense : positive_unate;
                    DELAY
                }
                timing () {
                    related_pin : S;
                    timing_sense : non_unate;
                    DELAY
                }
            }
        }
    """

    @classmethod
    def write(cls, folder: Path, *, combined: bool = False) -> tuple[Path, ...]:
        """Write independent files or place both cell sets in one file.

        Parameters
        ----------
        folder : Path
            Test's temporary working directory.
        combined : bool, optional
            Use one library for the scalar Path constructor.

        Returns
        -------
        tuple of Path
            Library files for minimum-path evaluation.
        """
        parts = [cls.register + cls.gates] if combined else [cls.register, cls.gates]
        files = []
        for i, body in enumerate(parts):
            path = folder / f"cells_{i}.lib"
            cell_text = body.replace("CAP", cls.cap).replace("DELAY", cls.delay)
            path.write_text(f"library(test) {{ {cls.header} {cell_text} }}")
            files.append(path)
        return tuple(files)


def test_gzip_libraries(tmp_path: Path) -> None:
    """Load both pin metadata and delay tables through compressed Liberty files."""
    compressed = []
    for path in Library.write(tmp_path):
        target = path.with_suffix(".lib.gz")
        target.write_bytes(gzip.compress(path.read_bytes()))
        compressed.append(target)
    libraries = tuple(compressed)
    assert read_pins(libraries, {"BUF"})["BUF"]["IN[3]"] == ("input", 0.1)
    search = MinimumSearch(Circuit(), libraries, Circuit.register)
    assert search.evaluate(Circuit.registers)["i", "rise"][0] == pytest.approx(1.21)


def test_nominal_upper_and_floor_caps(tmp_path: Path) -> None:
    """Separate nominal loads from upper fixture loads and lower timing bounds."""
    paths = Library.write(tmp_path)
    assert read_pins(paths, {"BUF"})["BUF"]["IN[3]"] == ("input", 0.10)
    assert read_pins(paths, {"BUF"}, upper=False)["BUF"]["IN[3]"] == ("input", 0.05)
    assert read_pins(paths, {"FF.2"})["FF.2"]["QN"] == ("output", 0.0)
    search = MinimumSearch(Circuit(), paths, Circuit.register)
    assert search.loads["data", 0] == pytest.approx(0.04)
    assert search.loads["data", 1] == pytest.approx(0.08)
    assert ("1'b0", 0) not in search.forward
    assert search.arc_count == 6


def test_independent_clock_groups_share_receiver_loads(tmp_path: Path) -> None:
    """Select clocks independently without dropping off-group physical receivers."""
    search = MinimumSearch(Circuit(), Library.write(tmp_path), Circuit.register)
    full = search.evaluate(Circuit.registers)
    # Rising hold uses 1.10 + (0.15 + 0.20*0.40) - (0.10 + 0.50*0.04).
    assert full["i", "rise"][0] == pytest.approx(1.21)
    assert full["i", "rise"][1] == "right"
    assert full["i", "fall"][0] == pytest.approx(1.20)
    assert full["i", "fall"][1] == "right"
    # Earliest rising launch uses 0.70 + (0.10 + 0.20*0.30 + 0.50*0.02) + 0.10.
    assert full["o", "rise"][0] == pytest.approx(0.97)
    assert full["o", "rise"][1] == "left"
    assert full["o", "fall"][0] == pytest.approx(1.02)
    assert full["o", "fall"][1] == "left"
    one = search.evaluate({"left": Circuit.registers["left"]}, pins={"i"})
    assert set(one) == {("i", "rise"), ("i", "fall")}
    assert one["i", "rise"][0] == pytest.approx(0.91)
    assert one["i", "rise"][1] == "left"
    two = search.evaluate({"right": Circuit.registers["right"]}, pins=["o"])
    assert two["o", "fall"][0] == pytest.approx(1.22)
    assert two["o", "fall"][1] == "right"


def test_tied_witnesses_are_repeatable_across_scopes(tmp_path: Path) -> None:
    """Resolve equal arrivals by net and edge, including a tie on a shared seed."""
    graph = Circuit()
    # Insert the lexically later net first. Both mux inputs have identical
    # delay surfaces and fanout, so their net names break the launch tie.
    graph.ffs["left"]["OUT"] = "z"
    graph.ffs["right"]["OUT"] = "a"
    graph.cells["select"][1].update(A="z", B="a")
    search = MinimumSearch(graph, Library.write(tmp_path), graph.register)
    tied = dict.fromkeys(("right", "left"), graph.registers["left"])
    first = search.evaluate(tied)
    for edge in ("rise", "fall"):
        assert first["o", edge][1] == "right"
        # Both registers capture the same net. The first seed in lexical
        # register order wins, independent of the supplied clock dict order.
        assert first["i", edge][1] == "left"
    assert search.evaluate({"left": tied["left"]}, pins=["o"])["o", "rise"][1] == "left"
    assert search.evaluate({"right": tied["right"]}, pins=["i"])["i", "rise"][1] == "right"
    assert search.evaluate(tied) == first


def test_named_graph_inspection_and_unreachable_ports(tmp_path: Path) -> None:
    """Keep numeric vertex IDs private to timing and diagnostics in net names."""
    graph = Circuit()
    graph.programmable["unused"] = "output"
    search = MinimumSearch(graph, Library.write(tmp_path), graph.register)
    assert len(search.forward) == 6
    assert list(search.forward)[:2] == [("i", 0), ("i", 1)]
    neighbors = search.backward["o", 1]
    assert neighbors == [(("q1", 1), 0.12), (("q2", 1), 0.12)]
    neighbors.clear()
    assert len(search.backward["o", 1]) == 2
    with pytest.raises(KeyError):
        _ = search.forward["unused", 0]
    with pytest.raises(ValueError) as error:
        search.evaluate(graph.registers)
    assert str(error.value) == "No first register found for [('unused', 0), ('unused', 1)]"
    assert search.evaluate(graph.registers, pins={"o"})["o", "rise"][1] == "left"


@pytest.mark.parametrize(
    "sense,rise,fall", [("negative_unate", 1.20, 1.21), ("non_unate", 1.21, 1.21)]
)
def test_polarity_expansion(tmp_path: Path, sense: str, rise: float, fall: float) -> None:
    """Retain the strictest reachable endpoint for each external polarity."""
    (lib,) = Library.write(tmp_path, combined=True)
    lib.write_text(lib.read_text().replace("positive_unate", sense, 1))
    search = MinimumSearch(Circuit(), lib, Circuit.register)
    results = search.evaluate(Circuit.registers)
    assert results["i", "rise"][0] == pytest.approx(rise)
    assert results["i", "fall"][0] == pytest.approx(fall)


def test_search_rejects_bad_domains(tmp_path: Path) -> None:
    """Catch missing clocks, unknown targets, bad slews and unreachable ports."""
    graph = Circuit()
    graph.programmable["unused"] = "output"
    search = MinimumSearch(graph, Library.write(tmp_path), graph.register)
    with pytest.raises(ValueError, match="No first register"):
        search.evaluate(graph.registers)
    with pytest.raises(ValueError, match="Unknown programmable"):
        search.evaluate(graph.registers, pins={"typo"})
    with pytest.raises(ValueError, match="clock coverage"):
        search.evaluate({"left": graph.registers["left"]})
    with pytest.raises(ValueError, match="Clock slew"):
        search.evaluate({"left": (0.1, 0.2, 0.3, 3.0)}, pins={"i"})
    with pytest.raises(ValueError, match="Cannot ignore"):
        RegisterCell("ff", ignored_cells=frozenset({"ff"}))


@pytest.mark.parametrize(
    "before,after,reason",
    [
        ("1 ns", "1 ps", "ns Liberty"),
        ("pF", "fF", "pF Liberty"),
        ("hold_rising", "hold_falling", "Missing hold_rising"),
        ("input_net_transition", "unrelated", "Unsupported axes"),
        ("0.1,0.3", "-0.1,0.3", "Invalid delay"),
        ("0.1,0.3", "0.1", "Malformed"),
    ],
)
def test_bad_characterization(tmp_path: Path, before: str, after: str, reason: str) -> None:
    """Fail before publishing a bound from an incompatible characterization."""
    (lib,) = Library.write(tmp_path, combined=True)
    lib.write_text(lib.read_text().replace(before, after))
    with pytest.raises(ValueError, match=reason):
        MinimumSearch(Circuit(), lib, Circuit.register)


def test_duplicate_cells_and_conflicting_conditions(tmp_path: Path) -> None:
    """Reject ambiguous library joins before selecting an arc."""
    register, gates = Library.write(tmp_path)
    with pytest.raises(ValueError, match="Multiple Liberty definitions"):
        read_pins((register, gates, gates), {"BUF"})
    register.write_text("nom_voltage : 1.0;\n" + register.read_text())
    gates.write_text("nom_voltage : 1.1;\n" + gates.read_text())
    with pytest.raises(ValueError, match="nom_voltage"):
        read_pins((register, gates), {"BUF", "FF.2"})


def test_partial_register_connections(tmp_path: Path) -> None:
    """Query capture and launch independently with tied or absent data pins."""
    graph = Circuit()
    graph.ffs["left"].pop("OUT")
    graph.ffs["right"]["DI"] = "1'b1"
    search = MinimumSearch(graph, Library.write(tmp_path), graph.register)
    capture = search.evaluate({"left": (0.7, 0.8, 2.0, 0.4)}, pins={"i"})
    launch = search.evaluate({"right": (0.9, 1.1, 0.3, 2.0)}, pins={"o"})
    assert capture["i", "rise"][1] == "left"
    assert launch["o", "rise"][1] == "right"
    with pytest.raises(ValueError, match="No first register"):
        search.evaluate({"right": graph.registers["right"]}, pins={"i"})


def test_minimum_at_interior_knot(tmp_path: Path) -> None:
    """Search the full NLDM load domain even if delay first decreases."""
    register, gates = Library.write(tmp_path)
    gates.write_text(
        gates.read_text().replace(
            'values ("0.1,0.3", "0.6,0.8");',
            'index_1 ("0,0.5,1"); values ("0.1,0.3","0.05,0.25","0.6,0.8");',
        )
    )
    search = MinimumSearch(Circuit(), (register, gates), Circuit.register)
    full = search.evaluate(Circuit.registers)
    # The 0.05 ns gate delay at 0.5 pF is earlier than the delay at zero.
    assert full["i", "rise"][0] == pytest.approx(1.28)
    assert full["o", "rise"][0] == pytest.approx(0.92)
