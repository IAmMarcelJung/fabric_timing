create_clock -name A -period 2 [get_ports ck0]
create_clock -name B -period 2 [get_ports ck1]
set_input_transition 0.25 [get_ports ck0]
set_input_transition 0.06 [get_ports ck1]
set_propagated_clock [all_clocks]
set_clock_uncertainty -setup 0.07 [all_clocks]
set_clock_uncertainty -hold 0.05 [all_clocks]

# The final external stage is common to the gate and macro views.
foreach load {0.005 0.030} {
    set_load $load [get_ports {n s z}]
    foreach via {returning/Y direct/X} {
        foreach mode {min max} {
            foreach edge {rise fall} {
                set paths [find_timing_paths -through [get_pins $via] -path_delay ${mode}_$edge]
                if {[llength $paths] != 1} {error "Expected a unique $mode $edge path via $via"}
                set pe [lindex $paths 0]
                set launch [get_name [get_property $pe startpoint_clock]]
                set capture [get_name [get_property $pe endpoint_clock]]
                set path {}
                foreach point [get_property $pe points] {
                    set pin [get_full_name [get_property $point pin]]
                    lappend path $pin [get_property $point arrival]
                }
                puts "PATH $load $via $mode $edge $launch $capture [get_property $pe slack] $path"
            }
        }
    }
}
