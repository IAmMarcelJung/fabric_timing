# Called by check_parent.py from an isolated work directory for each release/PVT.
set archive $::env(OWAS_ARCHIVE)
set view $::env(VIEW)
set corner nom_$view
set pair $::env(PAIR)
set parent $archive/subsystem/MACROS/efpga_subsystem_top/views
define_corners $corner
read_liberty -corner $corner $::env(STD_LIB)
foreach sub {act_bank_container psum_requant_container} {
    read_liberty -corner $corner $archive/review_dev/MACROS/$sub/views/lib/$corner/${sub}__${corner}.lib
}
read_liberty -corner $corner $pair.lib
read_verilog $parent/nl/efpga_subsystem_top.nl.v
if {![link_design -no_black_boxes efpga_subsystem_top]} {error "Link failed"}
read_spef $parent/spef/nom/efpga_subsystem_top.nom.spef.gz
report_parasitic_annotation -report_unannotated > annotation.rpt

foreach {key value} {
    CLOCK_PORT clk_i CLOCK_PERIOD 20 CLOCK_UNCERTAINTY_CONSTRAINT 0.1
    CLOCK_TRANSITION_CONSTRAINT 0.25 MAX_FANOUT_CONSTRAINT 16 MAX_TRANSITION_CONSTRAINT 0.8
    TIME_DERATING_CONSTRAINT 0 IO_DELAY_CONSTRAINT 20 SYNTH_DRIVING_CELL sg13cmos5l_buf_4/X
    OUTPUT_CAP_LOAD 6
} {set ::env($key) $value}
unset -nocomplain ::env(MAX_CAPACITANCE_CONSTRAINT) ::env(SYNTH_CLK_DRIVING_CELL)
set ::env(OPENLANE_SDC_IDEAL_CLOCKS) 0
read_sdc ../parent.sdc
set inst fabric_inst.eFPGA_inst
set clk [get_pins $inst/UserCLK]
if {[llength $clk] != 1 || [get_name [get_property $clk clocks]] ne "clk_i"} {
    error "Missing propagated clock on $inst"
}
set file [open pins.tsv w]
puts $file "pin\tdirection\tmin_rise\tmin_fall\tmax_rise\tmax_fall\tload_pf"
set inputs {}
set outputs {}
foreach pin [get_pins $inst/*] {
    set name [lindex [split [get_full_name $pin] /] end]
    set dir [get_property $pin direction]
    set load -
    if {$dir eq "output"} {
        if {![string match *_FAB_USER_CLK $name]} {lappend outputs $pin}
        set net [$pin net]
        if {$net ne "NULL"} {
            set scene [sta::cmd_scene]
            set load [sta::format_capacitance \
                [expr {max([$net capacitance $scene max], [$net capacitance $scene min])}] 9]
        }
    } elseif {[string match Tile_* $name]} {
        lappend inputs $pin
    }
    puts $file [join [list $name $dir [get_property $pin slew_min_rise] \
        [get_property $pin slew_min_fall] [get_property $pin slew_max_rise] \
        [get_property $pin slew_max_fall] $load] "\t"]
}
close $file
if {[llength $inputs] != 345 || [llength $outputs] != 622} {error "Wrong pin inventory"}
report_check_types -max_slew -violators -digits 9 -no_line_splits > slew.rpt
report_check_types -max_capacitance -violators -digits 9 -no_line_splits > cap.rpt
set file [open minima.tsv w]
foreach arc [get_timing_edges -from $clk] {
    set dst [get_property $arc to_pin]
    if {[get_property $dst direction] ne "output"} {continue}
    puts $file [join [list [lindex [split [get_full_name $dst] /] end] \
        [get_property $arc delay_min_rise] [get_property $arc delay_min_fall]] "\t"]
}
close $file
foreach mode {min max} {
    foreach scope {overall inputs outputs debug} {
        set opts [list -path_delay $mode -path_group clk_i -group_path_count 1 -sort_by_slack]
        if {$scope eq "inputs"} {lappend opts -to $inputs}
        if {$scope eq "outputs"} {lappend opts -through $outputs}
        if {$scope eq "debug"} {lappend opts -to [get_pins $inst/Tile_X2Y17_DEBUG_OUT3]}
        set paths [find_timing_paths {*}$opts]
        if {[llength $paths] != 1} {error "No unique $scope $mode worst path"}
        set pe [lindex $paths 0]
        puts [join [list WORST $scope $mode [get_property $pe slack] \
            [get_full_name [get_property $pe startpoint]] \
            [get_full_name [get_property $pe endpoint]]]]
        report_checks {*}$opts -format full_clock_expanded -fields {slew capacitance input_pin} \
            -digits 9 -no_line_splits > ${scope}_${mode}.rpt
    }
}
puts PARENT_DONE
exit
