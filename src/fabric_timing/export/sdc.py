"""Write post-link constraints for per-edge minimum output delays.

The Liberty tables retain their late delays. Each SDC assigns early delays
only to its mapped OpenSTA corners, including forwarded clocks.
"""

from typing import ClassVar

from fabric_timing.configuration.inputs import identifier
from fabric_timing.configuration.settings import Corner, Project
from fabric_timing.domain.interface import Model


def _header(project: Project, single: str = "") -> str:
    """Open the Tcl scope that groups active corners by generated view.

    Parameters
    ----------
    project : Project
        Corner aliases and Tcl variable names.
    single : str, optional
        Fallback view for a standalone SDC in the default analysis corner.

    Returns
    -------
    str
        Tcl prefix shared by the loader and each per-view SDC.
    """
    source = project.instance_variable
    alias = project.mapping_variable
    lines = ["# Apply after linking and defining analysis corners. Units are ns."]
    if project.fabric.case_analysis:
        # A macro library represents a fixed mode. Keep its assumptions visible
        # without propagating constants into unrelated parent logic.
        label = project.mode or "explicit"
        pins = sorted(project.fabric.case_analysis.items())
        assignments = " ".join(f"{pin}={value}" for pin, value in pins)
        lines.append(f"# Characterized mode {label} with static inputs {assignments}")
    if source != "FABRIC_INSTANCE":
        lines += [
            f"if {{![info exists FABRIC_INSTANCE] && [info exists {source}]}} {{set FABRIC_INSTANCE $"
            + source
            + "}"
        ]
    if alias != "FABRIC_CORNER_MAP":
        lines += [
            f"if {{![info exists FABRIC_CORNER_MAP] && [info exists {alias}]}} {{set FABRIC_CORNER_MAP $"
            + alias
            + "}"
        ]
    aliases = " ".join(
        f"{a.lower()} {c.name}" for c in project.corners for a in (c.name, *c.aliases)
    )
    lines += [
        'if {![info exists FABRIC_INSTANCE]} {error "Set FABRIC_INSTANCE to the instance path"}',
        "apply {{inst mapping root} {",
        f"    set aliases {{{aliases}}}",
        f'    set single "{single}"',
        r"""    set groups {}
    if {[llength [info commands ::sta::scenes]]} {
        set names [lmap scene [::sta::scenes] {get_name $scene}]
    } else {
        set names [lmap view [::sta::corners] {$view name}]
    }
    foreach corner $names {
        set key [string tolower $corner]
        if {[dict exists $mapping $corner]} {
            set view [dict get $mapping $corner]
        } elseif {[dict exists $aliases $key]} {
            set view [dict get $aliases $key]
        } elseif {[llength $names] == 1 && $single ne "" && $key in {default ""}} {
            set view $single
        } else {
            error "Map '$corner' with FABRIC_CORNER_MAP"
        }
        if {$view ni [dict values $aliases]} {error "Unknown view $view"}
        dict lappend groups $view $corner
    }
    if {![dict size $groups]} {error "Define corners before applying the interface SDC"}""",
    ]
    return "\n".join(lines) + "\n"


class TclScope:
    """Bind the script body to the selected macro, corner map and release directory."""

    instance: ClassVar[
        str
    ] = r"""    if {![dict exists $groups $single]} {error "No active corner matches $single"}
    set path [regsub -all {[][\\*?]} $inst {\\&}]
    set cell [get_cells -quiet $path]
    if {[llength $cell] != 1 || [get_property $cell ref_name] ne "@CELL@"} {
        error "Expected one @CELL@ at $inst"
    }
"""

    end: ClassVar[str] = (
        "}} $FABRIC_INSTANCE "
        "[expr {[info exists FABRIC_CORNER_MAP] ? $FABRIC_CORNER_MAP : {}}] "
        "[file dirname [info script]]\n"
    )

    @classmethod
    def wrap(cls, project: Project, body: str, view: str = "") -> str:
        """Enclose one set of Tcl statements in a local scope.

        Parameters
        ----------
        project : Project
            Source of alias and instance variable names.
        body : str
            View loader or per-view assignments.
        view : str, optional
            Selected view when loading an individual SDC.

        Returns
        -------
        str
            Self-contained Tcl script for the linked parent design.
        """
        return _header(project, view) + body + cls.end


def loader(project: Project) -> str:
    """Generate the script that sources each active view once.

    Parameters
    ----------
    project : Project
        View names, aliases and macro name.

    Returns
    -------
    str
        Complete Tcl script with paths relative to its own location.
    """
    body = (
        r"""    set FABRIC_INSTANCE $inst
    set FABRIC_CORNER_MAP $mapping
    foreach view [dict keys $groups] {
        source [file join $root $view """
        + identifier(project.fabric.top)
        + """_interface.sdc]
    }
"""
    )
    return TclScope.wrap(project, body)


def minima(project: Project, model: Model, corner: Corner) -> str:
    """Serialize minimum clock-to-output delays for one measured view.

    Parameters
    ----------
    project : Project
        Naming and corner mapping settings.
    model : Model
        Validated output arcs, including forwarded clocks.
    corner : Corner
        View to which the measured values belong.

    Returns
    -------
    str
        SDC script assigning rising and falling minima in ns.
    """
    entries = []
    for name, pin in model.pins.items():
        if pin.direction == "output":
            for clock, arc in pin.arcs.items():
                entries.append(
                    f"{clock} {name} {arc.minimum['rise']:.9f} {arc.minimum['fall']:.9f}"
                )
    # Compact data rows keep generated Tcl short, independent of the number of bits.
    rows = "\n".join(
        "        " + "    ".join(entries[i : i + 5]) for i in range(0, len(entries), 5)
    )
    body = (
        TclScope.instance.replace("@CELL@", model.name)
        + r"""    foreach {src pin rise_ns fall_ns} {
@DATA@
    } {
        set clk [get_pins -quiet $path/$src]
        set dst [get_pins -quiet $path/$pin]
        if {[llength $clk] != 1 || [llength $dst] != 1} {error "Missing $inst pin $src or $pin"}
        foreach corner [dict get $groups $single] {
            set_assigned_delay -corner $corner -cell -min -rise -from $clk -to $dst $rise_ns
            set_assigned_delay -corner $corner -cell -min -fall -from $clk -to $dst $fall_ns
        }
    }
""".replace("@DATA@", rows)
    )
    return TclScope.wrap(project, body, corner.name)
