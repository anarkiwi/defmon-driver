"""Driver waits run on the monitor's clock and never on the wall clock."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest
from vice_driver.binmon import BinmonError

from defmon_driver.defmon import Defmon, DefmonError, state_reset
from defmon_driver.keyhandler import Expect, capture_keycode_via_checkpoint, press
from defmon_driver.sidtab import SidTab
from defmon_driver.tune_manifest import TuneEntry
from defmon_driver.tune_navigation import cursor_load_tune

from ._fakebinmon import FakeKMOutcome, RecordingBinMon, make_screen_bytes

SEQED = make_screen_bytes(["VOC0"])
BLANK = make_screen_bytes([""])
MENU = make_screen_bytes(["> "])
TUNE = TuneEntry("test.d64", "Test", 10, 4, 0, "Test", dir_index=3)


class MachineClock:
    """Time that passes only while something sleeps on it."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float, /) -> None:
        self.now += seconds


class Monitor(RecordingBinMon):
    """A monitor on a machine clock whose key taps are never released and whose
    drive accepts a flush once the clock reaches ``flush_at``."""

    flush_at = 0.0

    def __init__(self, *screens: bytes) -> None:
        super().__init__(screens=list(screens))
        self.clock = MachineClock()

    def keymatrix_get(self) -> FakeKMOutcome:
        return FakeKMOutcome(release_reason=0)

    def keymatrix_set(self, keys: list[tuple[int, int, int]]) -> None:
        """Accept sticky keys."""

    def flush_drive(self, *_args: Any, **_kwargs: Any) -> None:
        if self.clock.now < self.flush_at:
            raise BinmonError("drive busy")


@pytest.fixture(autouse=True)
def no_wall_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail any use of the wall clock."""

    def wall(*_args: Any) -> float:
        raise AssertionError("wall clock used")

    monkeypatch.setattr(time, "monotonic", wall)
    monkeypatch.setattr(time, "sleep", wall)


def _driver(*screens: bytes) -> tuple[Any, MachineClock]:
    bm = Monitor(*screens)
    return Defmon(bm), bm.clock  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("call", "waited"),
    [
        (lambda d: d.tap("A", wait_timeout=100, settle=7), 107),
        (lambda d: d.hold_then_tap(("CTRL",), "A", settle=7), 8.5),
        (lambda d: d.held_modifier_press(("CTRL",), "A", 1, 2, 4), 7),
        (lambda d: d.held_modifier_sequence(("CTRL",), ("A", "B"), 10, 20), 60.2),
        (lambda d: d.wait_for_screen_change(d.screen(), timeout=100), 100),
        (lambda d: d.wait_for_screen_stable(stable_for=50, timeout=100), 50),
        (lambda d: state_reset(d, settle=100), 103.1),
    ],
)
def test_waits_last_their_full_time_on_the_machine_clock(
    call: Callable[[Any], object], waited: float
) -> None:
    driver, clock = _driver()
    call(driver)
    assert clock.now == pytest.approx(waited, abs=0.25)


@pytest.mark.parametrize(
    "call",
    [
        lambda d: d.wait_for_screen_text("NEVER", timeout=100),
        lambda d: d.open_disk_menu(max_attempts=1, per_attempt_timeout=100),
        lambda d: d.tap("A", expect=Expect(0x1234, 1, timeout=100)),
        lambda d: d.inject("A", mode="seqed", expect=Expect(0x1234, 1, timeout=100)),
    ],
)
def test_timeouts_expire_on_the_machine_clock(call: Callable[[Any], object]) -> None:
    driver, clock = _driver()
    with pytest.raises(DefmonError):
        call(driver)
    assert clock.now >= 100


def test_every_documented_action_avoids_the_wall_clock() -> None:
    driver, clock = _driver()
    for _name, action in driver.all_documented_actions():
        action()
    for _name, action in driver.all_documented_disk_actions():
        driver.bm.screens, driver.bm.screen_index = [MENU, SEQED], 0
        action()
    assert clock.now > 0


def test_load_retries_until_the_tune_shows() -> None:
    menu_never_opens = [SEQED] * 100
    driver, clock = _driver(*menu_never_opens, MENU, BLANK, BLANK, BLANK, SEQED)
    cursor_load_tune(driver, TUNE)
    assert driver.bm.screen_index > len(menu_never_opens)
    assert clock.now > 0


def test_load_times_out_on_the_machine_clock() -> None:
    driver, clock = _driver(MENU, BLANK)
    with pytest.raises(DefmonError, match="attempts failed"):
        cursor_load_tune(driver, TUNE, max_attempts=1, load_timeout=1000)
    assert clock.now >= 1000


def test_save_settles_and_retries_the_flush() -> None:
    driver, clock = _driver(MENU, MENU, SEQED)
    driver.bm.flush_at = 60
    with pytest.raises(BinmonError, match="busy"):
        driver.disk_save_new("A", flush_drive_path="/disk.d64")
    driver.bm.flush_at = clock.now + 3
    driver.disk_save_new("A", flush_drive_path="/disk.d64")
    assert clock.now >= driver.bm.flush_at


def test_boot_and_mode_recovery() -> None:
    driver, clock = _driver()
    driver.wait_for_defmon_loaded(timeout=100)
    assert clock.now == pytest.approx(61, abs=0.5)
    driver.ensure_seqed()
    assert driver.current_mode() == driver.MODE_SEQED


def test_direct_calls_and_sidtab() -> None:
    driver, clock = _driver()
    press(driver.bm, "seqed", 1)
    assert capture_keycode_via_checkpoint(driver.bm, "Z", d=driver, timeout=100) is None
    assert clock.now == pytest.approx(100, abs=0.1)
    SidTab(driver, {"column_map": {}}).enter()
    assert clock.now > 100


def test_clock_follows_the_monitor() -> None:
    driver, _clock = _driver()
    driver.bm = Monitor()
    assert driver.clock is driver.bm.clock
    driver.bm = RecordingBinMon()
    assert driver.clock is time
