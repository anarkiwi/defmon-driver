"""Synchronization follows editor execution on both stepped and live monitors."""

import time
from unittest.mock import Mock

import pytest
from vice_driver.binmon import RELEASE_MANUAL, RELEASE_OBSERVED, BinmonError

from defmon_driver.defmon import DefmonError
from defmon_driver.keyhandler import (
    LOOP_TOP,
    SCAN_DECODED,
    SCAN_ENTRY,
    SCAN_MODIFIERS,
    SCAN_RELEASED,
)

from ._fakebinmon import FakeKMOutcome, make_disk_defmon, make_recording_defmon, make_screen_bytes


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", Mock(side_effect=AssertionError("unexpected sleep")))


def test_tap_scans_once_and_releases():
    d, bm = make_recording_defmon()
    out = d.tap("A")
    assert out.release_reason == RELEASE_MANUAL
    assert [pc for pc, _ in bm.run_until_pc_calls] == [SCAN_ENTRY, SCAN_DECODED, SCAN_RELEASED]
    assert bm.matrix_writes == [[(1, 2, 1)], [(1, 2, 0)]]


def test_scan_failure_releases_all_chord_keys():
    d, bm = make_recording_defmon()

    def fail(_, pc):
        if pc == SCAN_DECODED:
            raise BinmonError("missed decode")

    bm.run_until_pc_hook = fail
    with pytest.raises(DefmonError, match="missed decode"):
        d.tap("CTRL", "A")
    down, up = bm.matrix_writes
    assert len(down) == 2
    assert up == [(r, c, 0) for r, c, _ in down]


def test_modifiers_stay_down_between_decoded_keys():
    d, bm = make_recording_defmon()
    d.held_modifier_sequence(("CTRL",), ("A", "B"))
    assert [pc for pc, _ in bm.run_until_pc_calls] == [
        SCAN_ENTRY,
        SCAN_MODIFIERS,
        SCAN_DECODED,
        SCAN_MODIFIERS,
        SCAN_DECODED,
        SCAN_MODIFIERS,
        SCAN_RELEASED,
    ]
    assert [keys[0][2] for keys in bm.matrix_writes] == [1, 1, 0, 1, 0, 0]
    assert bm.matrix_writes[0][0][:2] == bm.matrix_writes[-1][0][:2]


def test_observed_waits_for_monitor_release():
    d, bm = make_recording_defmon()
    bm.keymatrix_outcomes = [
        FakeKMOutcome(release_reason=0),
        FakeKMOutcome(release_reason=RELEASE_OBSERVED),
    ]
    assert d.tap("A", require_observed=True).release_reason == RELEASE_OBSERVED
    assert bm.run_until_pc_calls[0][0] == SCAN_ENTRY


def test_fixed_hold_timeout_cleans_up():
    d, bm = make_recording_defmon()
    bm.keymatrix_get = lambda: FakeKMOutcome(release_reason=0)
    with pytest.raises(DefmonError, match="did not release"):
        d.tap("A", frames=3, wait_timeout=0)
    assert bm.matrix_writes == [[]]


def test_save_checks_name_then_flushes_after_return():
    d, bm = make_disk_defmon({0x797F: 46, 0x7980: 65, 0x798F: 2})
    bm.screens = [make_screen_bytes(["> "])]

    def flush(*_, **kwargs):
        assert bm.run_until_pc_calls[-1][0] == LOOP_TOP
        raise BinmonError("drive busy")

    bm.flush_drive = Mock(side_effect=flush)
    with pytest.raises(BinmonError, match="drive busy"):
        d.disk_save_new("A", flush_drive_path="disk")
    assert bm.taps == [("S",), ("A",)]
    assert bm.matrix_writes[-2] == [(0, 1, 1)]
    assert [pc for pc, _ in bm.run_until_pc_calls].count(0x80AA) == 2
    bm.flush_drive.assert_called_once_with(
        "disk", unit=8, drive=0, wait=True, timeout=d.SAVE_TIMEOUT_S
    )


def test_flush_waits_for_the_disk_with_the_cpu_halted_then_resumes():
    d, bm = make_recording_defmon()
    bm.auto_resume = True
    bm.flush_drive = Mock(
        side_effect=lambda *_, **__: seen.append((bm.halted_calls, bm.exit_calls))
    )
    seen = []
    d.flush_drive("disk", unit=9, timeout=7)
    bm.flush_drive.assert_called_once_with("disk", unit=9, drive=0, wait=True, timeout=7)
    assert seen == [(1, 0)]
    assert bm.exit_calls == 1


def test_save_rejects_partial_filename_before_submit():
    d, bm = make_disk_defmon()
    bm.screens = [make_screen_bytes(["> "])]
    with pytest.raises(DefmonError, match="filename prompt"):
        d.disk_save_new("A")
    assert [(0, 1, 1)] not in bm.matrix_writes
