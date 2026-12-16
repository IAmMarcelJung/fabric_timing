"""Revision and cell-library conventions specific to the nine-column OWAS fabric."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final


class B907341:
    """Identify the physical interface and the matching connectivity recovery.

    Notes
    -----
    Register indices in the saved candidate list refer to sorted instance
    names in one particular GDS recovery. Hash the parsed netlists and
    selection data to catch stale pairings, including renumbered instances.
    """

    top: Final = "eFPGA"
    clock: Final = "UserCLK"
    forwarded_suffix: Final = "_FAB_USER_CLK"
    data_prefix: Final = "Tile_"
    static_prefixes: Final = ("FrameData[", "FrameStrobe[")
    supply_pins: Final = frozenset({"VPWR", "VGND"})

    tiles: Final = 166
    port_groups: Final = 978
    signal_pins: Final = 1772
    passive_crossings: Final = 154
    clock_contacts: Final = 18
    forwarded_clocks: Final = 8
    static_pins: Final = 796
    cells: Final = 475099
    registers: Final = 2979

    tiles_sha256: Final = "651a45da2fe3b727fd00981cbbf8930cc825a42aada1babc7ffae738fbb3df1f"
    wiring_sha256: Final = "5ec119b7bd49e663c361bc842787380de646126aacb67e847c7112d94f1cb3e6"
    selection_sha256: Final = "184efe9f90e86139250792e0428b1b84d730dddc6257dcbe1632f6f67edbfd0c"


class Cmos5l:
    """Describe the cell roles and Liberty table axes used by this fabric.

    Notes
    -----
    A timing sense selects which input edges can generate each output
    edge. XOR with zero preserves its polarity and XOR with one inverts it.
    A non-unate arc therefore contributes both possible input edges.
    """

    register: Final = "sg13cmos5l_dfrbpq_1"
    latch: Final = "latch"
    antenna: Final = "sg13cmos5l_antennanp"
    dummy_inverter: Final = "sg13cmos5l_inv_16"
    excluded_from_search: Final = frozenset({latch, antenna})
    passive_loads: Final = frozenset({dummy_inverter, antenna})

    delay_template: Final = "TIMING_DELAY_7x7ds1"
    constraint_template: Final = "CONSTRAINT_4x4"
    axes: Final[Mapping[str, tuple[str, str]]] = MappingProxyType(
        {
            delay_template: ("input_net_transition", "total_output_net_capacitance"),
            constraint_template: ("constrained_pin_transition", "related_pin_transition"),
        }
    )
    inversions: Final[Mapping[str, tuple[int, ...]]] = MappingProxyType(
        {
            "positive_unate": (0,),
            "negative_unate": (1,),
            "non_unate": (0, 1),
        }
    )
