"""Checks for shared keyboard and screen operations."""

from unittest.mock import MagicMock

import pytest
from vice_driver.binmon import BinMon

from defmon_driver.calibrate_sidtab import render_row
from defmon_driver.defmon import Defmon


def test_header_ignores_graphics_and_reverse_video() -> None:
    row = bytes([0, 1, 0x9A, 27, 28, 29, 30, 31, 0xA0, 0xB1])
    assert render_row(row * 4, 0) == "@AZ..... 1" * 4


def test_modifier_release_on_failed_key() -> None:
    monitor = MagicMock(spec=BinMon)
    monitor.pressed = lambda *keys: BinMon.pressed(monitor, *keys)
    writes = []

    def write(keys):
        writes.append(list(keys))
        if len(writes) == 4:
            raise OSError

    monitor.keymatrix_set.side_effect = write
    with pytest.raises(OSError):
        Defmon(monitor).held_modifier_sequence(("CTRL",), ("A", "B"))
    assert writes == [[(7, 2, 1)], [(1, 2, 1)], [(1, 2, 0)], [(3, 4, 1)], [(7, 2, 0)]]


def test_smoke_uses_published_address(tmp_path, monkeypatch):
    from defmon_driver import _smoke_support as support

    disk = tmp_path / "empty.d64"
    disk.touch()
    container = MagicMock()
    container.binmon_address.return_value = ("docker.host", 1234)
    monitor = MagicMock()
    monkeypatch.setattr(support, "ViceContainer", MagicMock(return_value=container))
    monkeypatch.setattr(support, "BinMon", monitor)
    monkeypatch.setattr(support, "Defmon", MagicMock())
    with support.smoke_session(disk, port=6502, prefix="test-"):
        monitor.assert_called_once_with("docker.host", 1234)
    container.stop.assert_called_once()
