# OWAS configuration writes

**A header accepted two clocks after the previous frame's final word can
redirect a still-active strobe.** In this zero-delay RTL test the observed
frame 1 latch briefly stored frame 0's data. Its own payload restored the
correct value. All six sequences completed 59 writes and finished with the
two observed bits correct. The table below gives the observed sequence.

The [testbench](config_protocol_tb.sv) drives the actual AXI-Lite manager
with AW and W valid together and BREADY high. It tests CONFIG_DATA at
`0x008` and incrementing DMA-window addresses from `0x10000`. The real wrapper
drives one X0Y1 configuration memory at zero wire delay. The remaining user
fabric is a black box. The test preloads frame 1 with zeros, writes ones to
frame 0 and then writes zeros to frame 1.

Let *n* mark the final frame 0 word. At *n+1* and *n+2*, `LongFrameStrobe`
is high. The controller already accepts a new address (`ConfigFSM.v` lines
56–76, 94–103), and `Frame_Select.v` lines 15–18 decode the live address.
All 576 FrameData bits stayed high through *n+3*.

| Payload gap | Next header gap | Column 0 masks at n+1, n+2, n+3 | Frame 1 bit 0 |
|---:|---:|---|---|
| 2 | 2 | 01, 10, 00 | 0, 1, 1 |
| 2 | 5 | 01, 01, 00 | 0, 0, 0 |
| 5 | 5 | 01, 01, 00 | 0, 0, 0 |

Delaying just the header avoided the intermediate write in both address
modes. This does not establish a minimum safe spacing, the deployed host's
cadence or permanent corruption.

## Physical timing remains open

The functional model includes loads on 576 FrameData and 220 FrameStrobe
inputs. The local CMOS5L latch is transparent while `GATE` is high. Its
Liberty `setup_falling` and `hold_falling` checks reference the falling
decoded enable. A UserCLK check alone cannot catch a redirected strobe.
Physical verification needs the routed data and enable waveforms at each
latch, including skew, glitches, setup, hold and effective pulse width.
The three supplied latch views have no explicit minimum pulse-width check.
This experiment adds no timing arcs or constraints.

## Reproduce

From the `fabric_timing` project directory with Verilator 5, Make and G++ installed,
run either command.

```sh
uv run python examples/owas/configuration/check_protocol.py
uv run pytest -q tests/integration/test_config_protocol.py
```

The runner stages the [bundled RTL](protocol_rtl.zip) and verifies all
[eleven source hashes](rtl.sha256). See the [source notices](rtl_sources.md).
Use `--subsystem PATH` with the first command to supply a matching checkout.
Compilation and simulation run in a temporary directory. The simulation test
skips when the tools are unavailable. A separate test checks the bundled
sources without Verilator.
