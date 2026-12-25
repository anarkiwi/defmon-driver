"""Coverage of screen-driven and disk-menu Defmon methods.

The harness drives screen-content polling via crafted SCREEN_GET response
bytes (see ``_fakebinmon.make_screen_bytes``). Long polling timeouts are
bypassed by scripting the very first screen response to satisfy the
predicate.
"""

from __future__ import annotations

import pytest

from defmon_driver.defmon import Defmon, DefmonError
from defmon_driver.keyhandler import PACK_SAVED

from ._fakebinmon import (
    _make_blank_screen_bytes,
    make_disk_defmon,
    make_recording_defmon,
    make_screen_bytes,
)

# ---- screen() and the three wait_for_screen_* helpers ----------------------


def test_screen_returns_parsed_snapshot() -> None:
    d, bm = make_recording_defmon()
    bm.screens = [make_screen_bytes(["HELLO WORLD"])]
    snap = d.screen()
    assert snap.contains("HELLO")


def test_wait_for_screen_text_returns_on_first_match() -> None:
    d, bm = make_recording_defmon()
    bm.screens = [make_screen_bytes(["DEFMON V123"])]
    snap = d.wait_for_screen_text("DEFMON", timeout=0.2, poll=0.01)
    assert snap.contains("DEFMON")


def test_wait_for_screen_text_absent_mode() -> None:
    d, bm = make_recording_defmon()
    # First screen has the needle; second clears it.
    bm.screens = [
        make_screen_bytes(["BOOT DEFMON"]),
        make_screen_bytes(["READY"]),
    ]
    snap = d.wait_for_screen_text("DEFMON", absent=True, timeout=0.5, poll=0.01)
    assert not snap.contains("DEFMON")


def test_wait_for_screen_text_raises_on_timeout() -> None:
    d, bm = make_recording_defmon()
    bm.screens = [make_screen_bytes(["BOOT"])]  # never matches needle
    with pytest.raises(DefmonError, match="timeout waiting"):
        d.wait_for_screen_text("DEFMON", timeout=0.05, poll=0.01)


def test_wait_for_screen_change_returns_when_screen_differs() -> None:
    d, bm = make_recording_defmon()
    baseline = make_screen_bytes(["ORIGINAL"])
    changed = make_screen_bytes(["DIFFERENT"])
    bm.screens = [baseline, changed]
    snap_before = d.screen()
    bm.screens = [changed]
    bm.screen_index = 0
    snap_after = d.wait_for_screen_change(snap_before, timeout=0.2, poll=0.01)
    assert snap_after.screen != snap_before.screen


def test_frozen_screen_times_out():
    d, bm = make_recording_defmon()
    bm.screens = [make_screen_bytes(["FROZEN"])]
    with pytest.raises(DefmonError, match="screen change"):
        d.wait_for_screen_change(d.screen(), timeout=0)


def test_wait_for_screen_stable_returns_when_two_consecutive_match() -> None:
    d, bm = make_recording_defmon()
    # Two identical snapshots in a row → stable.
    bm.screens = [
        make_screen_bytes(["FIRST"]),
        make_screen_bytes(["SAME"]),
        make_screen_bytes(["SAME"]),
        make_screen_bytes(["SAME"]),
    ]
    snap = d.wait_for_screen_stable(stable_for=0.02, timeout=0.5, poll=0.01)
    assert snap.contains("SAME")


def test_wait_for_screen_stable_raises_when_never_settles() -> None:
    d, bm = make_recording_defmon()

    # Each call returns a unique screen — never stable.
    seq = iter(range(1000))

    def churn(*_a, **_kw):
        return make_screen_bytes([f"ROW{next(seq)}"])

    bm.screen_get = churn  # type: ignore[assignment]
    with pytest.raises(DefmonError, match="unchanged screen"):
        d.wait_for_screen_stable(timeout=0)


# ---- wait_for_defmon_loaded -----------------------------------------------


def test_wait_for_defmon_loaded_returns_on_defmon_text() -> None:
    d, bm = make_recording_defmon()
    bm.screens = [make_screen_bytes(["DEFMON V123 LOADED"])]
    snap = d.wait_for_defmon_loaded(timeout=0.5)
    assert snap.contains("DEFMON")


def test_boot_does_not_accept_stable_basic_screen():
    d, bm = make_recording_defmon()
    bm.run_until_pc_raises = True
    with pytest.raises(RuntimeError, match="run_until_pc"):
        d.wait_for_defmon_loaded(timeout=1)
    assert bm.run_until_pc_calls == [(0x092C, 1)]


# ---- type_text ------------------------------------------------------------


def test_type_text_taps_each_chord() -> None:
    d, bm = make_recording_defmon()
    d.type_text("AB", per_char_settle=0)
    # text_to_chords yields the matrix chord per letter; both A and B are
    # bare key taps with no modifier on the upper/graphics charset.
    assert ("A",) in bm.taps
    assert ("B",) in bm.taps


# ---- disk menu helpers ----------------------------------------------------


def test_disk_read_directory_taps_space_and_returns_snapshot() -> None:
    d, bm = make_disk_defmon()
    bm.screens = [make_screen_bytes(["> DIR"])]
    snap = d.disk_read_directory()
    assert ("SPACE",) in bm.taps
    assert snap.contains("DIR")


def test_drive_selection_verifies_device_byte():
    d, bm = make_disk_defmon({0xBA: 8})
    bm.screens = [make_screen_bytes(["> DIR"])]
    units = iter([11, 8, 9])

    def switch(monitor, pc):
        if pc == 0x7618:
            monitor.mem_map[0xBA] = next(units)

    bm.run_until_pc_hook = switch
    d.disk_prev_drive()
    assert d.disk_current_drive() == 11
    assert d.disk_select_drive(9) == 9
    assert bm.taps == [("COMMA",), ("PERIOD",), ("PERIOD",)]


def test_drive_selection_rejects_stuck_device():
    d, bm = make_disk_defmon({0xBA: 8})
    bm.screens = [make_screen_bytes(["> DIR"])]
    with pytest.raises(DefmonError, match="could not select"):
        d.disk_select_drive(9)


def test_load_checks_status_and_post_load_init_without_text():
    d, bm = make_disk_defmon()
    d.disk_load_by_index()
    pcs = [pc for pc, _ in bm.run_until_pc_calls]
    assert pcs[2:7] == [0x80AA, 0x80AD, 0x80AA, 0x80AD, 0x0826]
    assert pcs[-1] == 0x092C


def test_load_rejects_stale_editor_header():
    d, bm = make_disk_defmon({0x7167: 4})
    bm.screens = [make_screen_bytes(["VOC0"])]
    with pytest.raises(DefmonError, match="mode"):
        d.disk_load_by_index()


def test_load_rejects_drive_error():
    d, bm = make_disk_defmon()
    digits = iter(b"62")

    def status(monitor, pc):
        if pc == 0x80AA:
            monitor.register_state[0] = next(digits)

    bm.run_until_pc_hook = status
    with pytest.raises(DefmonError, match="62"):
        d.disk_load_by_index()


def test_named_load_selects_exact_entry():
    d, bm = make_disk_defmon()
    bm.mem_map.update(enumerate(b'.ABC"', 0x416))
    bm.mem_map.update(enumerate(b'.AB"', 0x416 + 40))

    def advance(monitor, pc):
        if pc == 0x7618 and monitor.taps:
            monitor.mem_map[2] = 40

    bm.run_until_pc_hook = advance
    d.disk_load_by_name("AB")
    assert bm.taps == [("CRSRUD",)]
    assert bm.matrix_writes[-2] == [(5, 2, 1)]


def test_missing_name_does_not_load_selection():
    d, bm = make_disk_defmon()
    with pytest.raises(DefmonError, match="missing"):
        d.disk_load_by_name("NOPE")
    assert not bm.matrix_writes


def test_disk_legacy_read_and_write() -> None:
    d, bm = make_disk_defmon()
    bm.screens = [make_screen_bytes(["IDLE"])] * 10
    d.disk_legacy_read()
    d.disk_legacy_write()
    assert ("R",) in bm.taps
    assert ("W",) in bm.taps


def test_disk_save_overwrite_taps_lshift_s() -> None:
    d, bm = make_disk_defmon()
    bm.screens = [make_screen_bytes(["IDLE"])] * 5
    d.disk_save_overwrite()
    assert bm.taps[0] == ("LSHIFT", "S")


@pytest.mark.parametrize("filename", [None, "AB"])
def test_disk_pack_song(filename: str | None) -> None:
    d, bm = make_disk_defmon()
    bm.screens = [make_screen_bytes(["PACKED"])] * 5
    bm.mem_map.update({0x797F: 65, 0x7980: 66, 0x798F: 2})
    d.disk_pack_song(filename)
    expected = [("LSHIFT", "P")]
    if filename:
        expected.extend([("Y",), ("E",), ("A",), ("B",)])
    assert bm.taps == expected
    assert ([(0, 1, 1)] in bm.matrix_writes) == bool(filename)


def test_cursor_must_advance():
    d, bm = make_disk_defmon()
    bm.screens = [make_screen_bytes(["> DIR"])]
    with pytest.raises(DefmonError, match="did not reach"):
        d.disk_cursor(3)
    assert bm.taps == [("CRSRUD",)]


@pytest.mark.parametrize("caller,expected", [(0x7618, []), (0x092C, [("F7",), ("LSHIFT", "X")])])
def test_menu_reuses_active_directory(caller, expected):
    d, bm = make_disk_defmon()
    bm.mem_map.update(enumerate((caller + 2).to_bytes(2, "little"), 0x1F1))
    d.ensure_disk_menu()
    assert bm.taps == expected
    assert bm.run_until_pc_calls[-1][0] == 0x7618


def test_menu_rejects_prompt():
    d, bm = make_disk_defmon({0x1F1: 2, 0x1F2: 0x79})
    with pytest.raises(DefmonError, match="caller"):
        d.ensure_disk_menu()
    assert not bm.taps


def test_invalid_directory_pointer_fails_before_move():
    d, bm = make_disk_defmon({2: 1})
    with pytest.raises(DefmonError, match="cursor"):
        d.disk_cursor(1)
    assert not bm.taps


def test_save_requires_blank_name_at_directory_offset():
    d, bm = make_disk_defmon({0x416: 46})
    with pytest.raises(DefmonError, match="no blank directory"):
        d.disk_save_new("NEW", max_dir_rows=1)
    assert not bm.taps


# ---- ensure_stereo / select_sid_chip / set_sid2 short circuits ------------


def test_ensure_stereo_short_circuits_when_state_matches() -> None:
    d, bm = make_recording_defmon(mem_map={Defmon.ADDR_STEREO_FLAG: 0x01})
    d.ensure_stereo(enabled=True)
    assert bm.taps == []  # already on


def test_select_sid_chip_short_circuits_when_state_matches() -> None:
    d, bm = make_recording_defmon(mem_map={Defmon.ADDR_CHIP_SELECT: 0x00})
    d.select_sid_chip(1)
    assert bm.taps == []  # already on SID#1


def test_select_sid_chip_rejects_invalid_chip() -> None:
    d, _ = make_recording_defmon()
    with pytest.raises(DefmonError, match="chip must be 1 or 2"):
        d.select_sid_chip(3)


def test_set_sid2_base_address_requires_stereo_on() -> None:
    d, _ = make_recording_defmon(mem_map={Defmon.ADDR_STEREO_FLAG: 0x00})
    with pytest.raises(DefmonError, match="stereo is OFF"):
        d.set_sid2_base_address(0xD420)


def test_set_sid2_base_address_rejects_invalid_high_byte() -> None:
    d, _ = make_recording_defmon(mem_map={Defmon.ADDR_STEREO_FLAG: 0x01})
    with pytest.raises(DefmonError, match="high byte must be"):
        d.set_sid2_base_address(0xC020)


def test_set_sid2_base_address_rejects_misaligned_low_byte() -> None:
    d, _ = make_recording_defmon(mem_map={Defmon.ADDR_STEREO_FLAG: 0x01})
    with pytest.raises(DefmonError, match="low byte must be a multiple"):
        d.set_sid2_base_address(0xD421)


def test_set_sid2_base_address_no_op_when_already_at_target() -> None:
    d, bm = make_recording_defmon(
        mem_map={
            Defmon.ADDR_STEREO_FLAG: 0x01,
            Defmon.ADDR_SID2_HIGH: 0xD4,
            Defmon.ADDR_SID2_LOW: 0x20,
        }
    )
    d.set_sid2_base_address(0xD420)
    # Both _cycle_until calls early-return on the first mem_get match.
    assert bm.taps == []


# ---- disk_save_new validation ---------------------------------------------


def test_disk_save_new_rejects_overlong_filename() -> None:
    d, bm = make_recording_defmon()
    bm.screens = [_make_blank_screen_bytes()]  # unused but referenced
    with pytest.raises(DefmonError, match="15 chars max"):
        d.disk_save_new("X" * 16)


# ---- hold helper ----------------------------------------------------------


def test_hold_delegates_to_tap_with_fixed_mode() -> None:
    d, bm = make_recording_defmon()
    d.hold("CTRL", "X", frames=24)
    assert bm.taps == [("CTRL", "X")]


# ---- tap retry guard ------------------------------------------------------


def test_tap_rejects_zero_max_retries_via_validator() -> None:
    d, _ = make_recording_defmon()
    with pytest.raises(ValueError, match="max_retries"):
        d.tap("Z", max_retries=0)


def test_stereo_commands_follow_dispatch_state():
    d, bm = make_recording_defmon({Defmon.ADDR_SID2_HIGH: 0xD4})
    updates = iter(
        [
            (Defmon.ADDR_STEREO_FLAG, 1),
            (Defmon.ADDR_CHIP_SELECT, 1),
            (Defmon.ADDR_SID2_HIGH, 0xD5),
            (Defmon.ADDR_SID2_LOW, 0x20),
        ]
    )

    def update(monitor, pc):
        if pc == 0x0E6D:
            addr, value = next(updates)
            monitor.mem_map[addr] = value

    bm.run_until_pc_hook = update
    d.ensure_stereo()
    d.select_sid_chip(2)
    d.set_sid2_base_address(0xD520)
    assert d.current_sid2_base_address() == 0xD520
    assert len(bm.taps) == 4


def test_ignored_stereo_command_is_not_repeated():
    d, bm = make_recording_defmon({Defmon.ADDR_STEREO_FLAG: 1, Defmon.ADDR_SID2_HIGH: 0xD4})
    with pytest.raises(DefmonError, match="repeated"):
        d.set_sid2_base_address(0xD420)
    assert bm.taps == [("CTRL", "CBM", "UPARROW")]


def test_throwaway_names_can_be_typed_at_the_prompt() -> None:
    """The prompt stores letters as typed, but turns other keys into other characters."""
    names = (
        Defmon.DISK_TRACE_SAVE_NAME,
        Defmon.DISK_TRACE_PACK_NAME,
        Defmon.DISK_TRACE_MISSING_NAME,
    )
    assert all(name.isalpha() and name.isupper() for name in names)


def test_missing_file_command_requires_absence(monkeypatch: pytest.MonkeyPatch) -> None:
    d, _ = make_disk_defmon()
    d.disk_load_by_name_missing()
    monkeypatch.setattr(d, "disk_load_by_name", lambda name: None)
    with pytest.raises(DefmonError, match="directory holds"):
        d.disk_load_by_name_missing()


def test_pack_ends_when_the_executable_is_saved(monkeypatch: pytest.MonkeyPatch) -> None:
    d, bm = make_disk_defmon()
    bm.screens = [make_screen_bytes(["PACKED"])] * 5
    bm.mem_map.update({0x797F: 65, 0x798F: 1})
    stops: list[int] = []
    run = bm.run_until_pc
    monkeypatch.setattr(bm, "run_until_pc", lambda pc, **kw: (stops.append(pc), run(pc, **kw))[1])
    d.disk_pack_song("A")
    assert stops[-1] == PACK_SAVED
    assert d.all_documented_disk_actions()[-1][0] == "disk_pack_song_throwaway"
