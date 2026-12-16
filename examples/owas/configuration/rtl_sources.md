# Configuration RTL sources

The [simulation fixture](protocol_rtl.zip) contains eleven unmodified
files from two DI-OWAS checkouts. The [manifest](rtl.sha256) lists the
original paths and SHA-256 digests in compilation order. The archive
preserves the original bytes, including line endings.

* The AXI manager under `RTL/` and the macro stub under `MACROS/` come
  from [OWAS_eFPGA_Subsystem at 67c129d](https://github.com/DI-OWAS/OWAS_eFPGA_Subsystem/tree/67c129d416354013ec9044c104809a8f19db6805).
* The nine files under `OWAS_Fabric/` are from its pinned submodule
  [OWAS_Fabric at b907341](https://github.com/DI-OWAS/OWAS_Fabric/tree/b9073412b5c5bb8b23ca9901cac02bfd2e6250c1).
  They implement the top-level wrapper, configuration logic, latch models
  and a single tile's configuration memory.

The archived files retain their original headers. No separate license
file was present in either pinned source tree. This example makes no
additional license grant for those sources.
