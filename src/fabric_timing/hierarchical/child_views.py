"""Install instance-scoped timing annotations on every fresh parent link."""

from typing import ClassVar

from fabric_timing.configuration.settings import Corner


class _Tcl:
    """Keep local script variables isolated across instances and sweep points."""

    bind: ClassVar[str] = r"""
apply {{FABRIC_INSTANCE expected view script} {
    set path [regsub -all {[][\\*?]} $FABRIC_INSTANCE {\\&}]
    set child [get_cells -quiet $path]
    if {[llength $child] != 1 || [get_property $child ref_name] ne $expected} {
        error "Expected one $expected at $FABRIC_INSTANCE"
    }
    if {$script ne ""} {
        set FABRIC_CORNER_MAP [dict create [get_name [sta::cmd_scene]] $view]
        source $script
    }
}}"""

    # Inspect the linked graph itself. write_sdc does not retain assigned delays.
    verify: ClassVar[str] = r"""
apply {{expected} {
    dict for {kind instances} $expected {
        foreach cell [get_cells -quiet -hierarchical -filter "ref_name == $kind" *] {
            set name [get_full_name $cell]
            if {![dict exists $instances $name]} {
                error "Undeclared $kind instance $name needs its own macro entry"
            }
            set paired [dict get $instances $name]
            foreach pin [get_pins -of_objects $cell] {
                if {[get_property $pin direction] ne "input"} {continue}
                foreach edge [get_timing_edges -from $pin] {
                    if {[$edge role] ni {"Reg Clk to Q" combinational}} {continue}
                    foreach arc [$edge timing_arcs] {
                        set scene [sta::cmd_scene]
                        set early [$edge delay_annotated $arc $scene min]
                        set late [$edge delay_annotated $arc $scene max]
                        if {$late || ($paired && !$early) || (!$paired && $early)} {
                            set dst [get_full_name [$edge to_pin]]
                            set flags [expr {$paired ? "only minimum delays" : "no assigned delays"}]
                            error "Expected $flags from [get_full_name $pin] to $dst"
                        }
                    }
                }
            }
        }
    }
}}"""


def constraints(corner: Corner) -> str:
    """Bind the matching child script to each declared instance.

    Parameters
    ----------
    corner : Corner
        Active parent view. Each OpenSTA process measures one corner.

    Returns
    -------
    str
        Tcl placed after linking and before any data or clock query.
    """
    lines = []
    for path, child in corner.macros.items():
        view = child.view or corner.name
        script = child.sdc or ""
        lines.append(f"{_Tcl.bind} {{{path}}} {{{child.cell}}} {{{view}}} {{{script}}}\n")
    return "".join(lines)


def audit(corner: Corner) -> str:
    """Check instance coverage and assigned delays during pin inventory.

    Parameters
    ----------
    corner : Corner
        Child cell types, paths and declared minimum-delay companions.

    Returns
    -------
    str
        A single Tcl check per linked corner, empty on flat designs.
    """
    if not corner.macros:
        return ""
    kinds: dict[str, list[str]] = {}
    for path, child in corner.macros.items():
        if child.cell is None:
            raise ValueError(f"Unresolved child cell at {path}")
        kinds.setdefault(child.cell, []).append(f"{{{path}}} {int(child.sdc is not None)}")
    expected = " ".join(f"{{{kind}}} {{{' '.join(paths)}}}" for kind, paths in kinds.items())
    return f"{_Tcl.verify} {{{expected}}}\n"
