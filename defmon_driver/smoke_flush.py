"""Flush smoke: the directory is readable straight after every kind of flush.

  python -m defmon_driver.smoke_flush /path/to/defmon.d64

What gets tested:
  - a flush straight after a flush
  - a flush that attaches the image write-protected
  - a flush into a drive whose disk was detached
"""

from __future__ import annotations

import sys
from pathlib import Path

from vice_driver.vice import memspace

from ._smoke_support import section, smoke_main, smoke_result, smoke_session

DISK = "/work/disk.d64"
READ_ONLY = "AttachDevice8d0Readonly"
WRITE_PROTECT, WRITABLE = 0x1E, 0x10  # 1541 DOS: the sensor as it last sampled it
BOOT_FILE = "DEFMON"


def run(d64_path: Path, port: int) -> int:
    """Flush in each state and read the directory after it."""
    failures: list[str] = []
    with smoke_session(d64_path, port=port, prefix="defmon-flush-") as s:
        d, bm = s.d, s.bm

        def check(name: str, writable: bool) -> None:
            section(name)
            snap = d.open_disk_menu()
            sensor = bm.mem_get(WRITE_PROTECT, WRITE_PROTECT, memspace=memspace(8))[0]
            print(snap.text())
            print(f"  drive sensor ${sensor:02X}")
            if not snap.contains(BOOT_FILE):
                failures.append(f"{name}: directory does not list {BOOT_FILE}")
            if (sensor == WRITABLE) != writable:
                failures.append(f"{name}: drive sensor ${sensor:02X}")
            d.close_disk_menu()

        d.flush_drive(DISK)
        d.flush_drive(DISK)
        check("flush after flush", True)
        bm.resource_set_int(READ_ONLY, 1)
        d.flush_drive(DISK)
        check("write-protected flush", False)
        d.flush_drive(DISK)
        check("flush of a write-protected disk", False)
        bm.resource_set_int(READ_ONLY, 0)
        bm.detach_drive()
        d.flush_drive(DISK)
        check("flush into an empty drive", True)
    return smoke_result(failures, "the directory was readable after every flush")


def main(argv: list[str] | None = None) -> int:
    """Run the flush smoke."""
    return smoke_main(run, __doc__, argv)


if __name__ == "__main__":
    sys.exit(main())
