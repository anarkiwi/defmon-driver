"""Checks for shared keyboard and screen operations."""

from unittest.mock import Mock, call

import pytest
from vice_driver.binmon import BinMon

from defmon_driver.calibrate_sidtab import render_row
from defmon_driver.defmon import Defmon


def test_header_ignores_graphics_and_reverse_video() -> None:
    row = bytes([0, 1, 0x9A, 27, 28, 29, 30, 31, 0xA0, 0xB1])
    assert render_row(row * 4, 0) == "@AZ..... 1" * 4


def test_modifier_release_on_failed_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monitor = Mock(spec=BinMon)
    monitor.keymatrix_set.side_effect = [None, None, None, OSError, None]
    monkeypatch.setattr("defmon_driver.defmon.time.sleep", lambda _: None)
    with pytest.raises(OSError):
        Defmon(monitor).held_modifier_sequence(("CTRL",), ("A", "B"))
    assert monitor.keymatrix_set.call_args_list == [
        call([(7, 2, 1)]),
        call([(1, 2, 1)]),
        call([(1, 2, 0)]),
        call([(3, 4, 1)]),
        call([(7, 2, 0)]),
    ]
