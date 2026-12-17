# The earliest delay of each monotone arc in this fixture is at zero slew and load.
create_clock -name A -period 2 [get_ports north]
create_clock -name B -period 2 [get_ports south]
create_clock -name V -period 2
set_propagated_clock [get_clocks {A B}]
set_input_transition 0 [all_inputs]
set_input_delay -clock V 0 [get_ports {x d0 d1}]
set_output_delay -clock V 0 [all_outputs]
set_load 0 [all_outputs]
foreach pin {q0 q1 z} {
    foreach edge {rise fall} {
        set paths [find_timing_paths -to [get_ports $pin] -path_delay min_$edge]
        if {[llength $paths] != 1} {error "Expected a unique early $edge path to $pin"}
        set points [get_property [lindex $paths 0] points]
        puts "FLOOR $pin $edge [get_property [lindex $points end] arrival]"
    }
}
