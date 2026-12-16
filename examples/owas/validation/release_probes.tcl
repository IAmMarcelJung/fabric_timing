# Included in each standalone readback job after design link and port selection.
# Configure the observation point before applying the release SDC.
set FABRIC_INSTANCE {slot[0].fabric}
set inst [regsub -all {[][\\*?]} $FABRIC_INSTANCE {\\&}]
set cp [get_pins $inst/UserCLK]
create_clock -name user -period 20 [get_ports UserCLK]
set_input_transition $data [all_inputs]
set_input_transition $clk [get_ports UserCLK]
set_propagated_clock [all_clocks]
set_load $cap [get_ports Tile_* -filter {direction == output}]

# Recover setup/hold and both launch delays from the constrained wrapper.
# The setup and late reference is 20 ns minus 2 ns external delay.
proc measure_loaded {} {
    global FABRIC_INSTANCE inst cap clocks cp
    set inputs [get_ports Tile_* -filter {direction == input}]
    set config [get_ports {FrameData* FrameStrobe*}]
    set outputs {}
    foreach p [get_ports Tile_* -filter {direction == output}] {
        if {[get_name $p] ni $clocks} {lappend outputs $p}
    }
    if {[llength $config]!=796 || [llength $inputs]!=345 || [llength $outputs]!=622} {
        error "OWAS port count mismatch"
    }
    set_input_delay -max 2 -clock user [concat $inputs $config [get_ports test_d]]
    set_input_delay -min 0.1 -clock user [concat $inputs $config [get_ports test_d]]
    set_output_delay -max 2 -clock user $outputs
    set_output_delay -min 0.1 -clock user $outputs
    set_load -subtract_pin_load $cap [get_nets $clocks]
    foreach mm {min max} {
        if {[llength [find_timing_paths -from $config -path_delay $mm]]} {error "Timed config"}
        foreach rf {rise fall} {
            foreach query [list [list -from $inputs] [list -to $outputs]] {
                set paths [find_timing_paths {*}$query -path_delay ${mm}_$rf \
                    -group_path_count 1500 -endpoint_path_count 1]
                foreach pe $paths {
                    set src [get_full_name [get_property $pe startpoint]]
                    set dst [get_full_name [get_property $pe endpoint]]
                    set slack [get_property $pe slack]
                    if {[lindex $query 0] eq "-from"} {
                        if {$dst ne "$FABRIC_INSTANCE/$src"} {error "Bad capture $dst"}
                        if {$mm eq "max"} {puts "OBS $src $rf setup [expr {18-$slack}]"} \
                        else {puts "OBS $src $rf hold [expr {0.1-$slack}]"}
                    } else {
                        if {$src ne "$FABRIC_INSTANCE/$dst"} {error "Bad launch $src"}
                        if {$mm eq "max"} {puts "OBS $dst $rf late [expr {18-$slack}]"} \
                        else {puts "OBS $dst $rf early [expr {$slack-0.1}]"}
                    }
                }
            }
        }
    }
    foreach p $outputs {
        set n [get_name $p]
        set pin [get_pins $inst/$n]
        foreach rf {rise fall} {puts "OBS $n $rf slew [get_property $pin slew_max_$rf]"}
    }
    set i 0
    foreach n $clocks {
        set sink [get_pins sink$i/CLK]
        foreach mm {min max} {
            if {![llength [find_timing_paths -to [get_pins sink$i/D] -path_delay $mm]]} {
                error "Missing $mm capture at $n"
            }
        }
        foreach rf {rise fall} {
            set offset [expr {$rf eq "fall" ? 10 : 0}]
            puts "OBS $n $rf early [expr {[get_property $sink arrival_min_$rf]-$offset}]"
            puts "OBS $n $rf late [expr {[get_property $sink arrival_max_$rf]-$offset}]"
            puts "OBS $n $rf slew [get_property $sink slew_max_$rf]"
        }
        incr i
    }
    foreach e [get_timing_edges -from $cp -to $cp] {
        if {[$e role] ne "width"} {continue}
        foreach a [$e timing_arcs] {
            puts "OBS UserCLK [$a from_edge_name] pulse [lindex [$e arc_delay_strings $a 0 9] 1]"
        }
    }
}

# Set all loads before querying each net. An aggregate -violators report
# can omit pins with nearly tied 1 fF violations in OpenSTA 3.1.
proc measure_limits {limits} {
    foreach {side delta} {under -0.001 over 0.001} {
        puts "LIMIT $side"
        foreach {pin limit} $limits {
            set load [format %.12f [expr {$limit + $delta}]]
            set_load -subtract_pin_load $load [get_nets $pin]
        }
        foreach {pin limit} $limits {
            report_check_types -max_capacitance -net $pin -digits 9 -no_line_splits
        }
    }
}

# Test annotation flags separately from numerical values in every scene.
proc measure_annotations {} {
    global cp
    report_clock_latency -digits 9
    foreach edge [get_timing_edges -from $cp] {
        if {[$edge role] ni {"Reg Clk to Q" combinational}} {continue}
        set pin [lindex [split [get_full_name [$edge to_pin]] /] end]
        foreach arc [$edge timing_arcs] {
            foreach scene [::sta::scenes] {
                set edge_name [$arc to_edge_name]
                foreach mm {min max} {
                    set assigned [$edge delay_annotated $arc $scene $mm]
                    set value [expr {[$edge arc_delay $arc $scene $mm]*1e9}]
                    puts "ARC [get_name $scene] $pin $edge_name $mm $assigned $value"
                }
            }
        }
    }
}
