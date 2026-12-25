"""Smoke test for defmon_driver.sidtab.SidTab.

Performs five documented edits using the high-level API, dumps the
screen after each to /tmp/smoke-sidtab/, and fails unless the column's
cells on the target row show the value written, or dashes after a clear.
"""

from __future__ import annotations

import logging
import sys
import traceback
from pathlib import Path

from vice_driver.screen import screencode_to_ascii

from ._smoke_support import command_parser, parse_options, smoke_result, smoke_session
from .defmon import Defmon
from .sidtab import SidTab
from .tune_manifest import TUNES
from .tune_navigation import cursor_load_tune

log = logging.getLogger("smoke_sidtab")

DUMP_DIR = Path("/tmp/smoke-sidtab")


def dump_screen(d: Defmon, tag: str) -> None:
    DUMP_DIR.mkdir(parents=True, exist_ok=True)
    snap = d.screen()
    (DUMP_DIR / f"{tag}.txt").write_text(snap.text())
    log.info("dumped screen -> %s.txt", tag)


def cell_text(d: Defmon, cols: list[int], screen_row: int) -> str:
    """A column's cells on one screen row, reverse video (the cursor) ignored."""
    snap = d.screen()
    return "".join(screencode_to_ascii(snap.screen[screen_row * 40 + c]) for c in cols)


def main(argv: list[str] | None = None) -> int:
    p = command_parser(__doc__, named_disk=True)
    p.add_argument(
        "--tune",
        default=".GLOW WORM",
        help="example-tune name in defmon_driver.tune_manifest",
    )
    p.add_argument("--cal", default="sidtab_calibration.json")
    args = parse_options(p, argv)

    tune = next((t for t in TUNES if t.name == args.tune), None)
    if tune is None:
        print(f"tune not found: {args.tune}", file=sys.stderr)
        return 2

    failures: list[str] = []
    try:
        with smoke_session(
            Path(args.d64),
            port=args.port,
            prefix="smoke-sidtab-",
            connect_timeout=15.0,
            connect_attempts=120,
        ) as s:
            d = s.d
            cursor_load_tune(d, tune)

            st = SidTab.from_calibration(d, args.cal)
            st.enter()
            log.info("entered sidTAB; columns=%r", st.columns())
            dump_screen(d, "00-baseline")

            data_row = st.cal["data_row"]

            def check(tag: str, row: int, column: str, value: int | None) -> None:
                """Dump the screen and compare the column's cells with what was written."""
                dump_screen(d, tag)
                cols = st.column(column).cell_cols
                want = "-" * len(cols) if value is None else f"{value:0{len(cols)}X}"
                got = cell_text(d, cols, data_row + row)
                log.info("%s row %d cells: %r (expect %r)", column, row, got, want)
                if got != want:
                    failures.append(f"{column} row {row}: screen shows {got!r}, expected {want!r}")

            st.set(row=4, column="AD", value=0x5C)
            check("01-AD-row4-5C", 4, "AD", 0x5C)

            st.set(row=3, column="JP", value=0x02)
            check("02-JP-row3-02", 3, "JP", 0x02)

            st.clear(row=7, column="SR")
            check("03-SR-row7-clear", 7, "SR", None)

            st.set(row=0, column="ACID", value=0x0200)
            check("04-ACID-row0-0200", 0, "ACID", 0x0200)

            st.set(row=0, column="WG_wave", value=0x10)
            st.set(row=0, column="WG_gate", value=0x01)
            check("05-WG-row0-wave", 0, "WG_wave", 0x10)
            check("05-WG-row0-gate", 0, "WG_gate", 0x01)

            print(f"screen dumps in {DUMP_DIR}/")
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        failures.append(f"top-level: {e}")
    return smoke_result(failures, "every sidTAB write shows on screen.")


if __name__ == "__main__":
    sys.exit(main())
