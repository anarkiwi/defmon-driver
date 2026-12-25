"""A tap delivers its chord once, whatever its memory predicate reports."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from defmon_driver.defmon import Defmon, DefmonError
from defmon_driver.keyhandler import Expect


@dataclass
class FakeKMOutcome:
    release_reason: int = 1
    cia1_reads_total: int = 0
    cia1_reads_sampling: int = 0


@dataclass
class FakeBinMon:
    """Serve one byte per tap made so far and count the taps."""

    addr: int = 0x715D
    sequence: list[int] = field(default_factory=list)
    taps: int = 0

    def keymatrix_tap(self, rc, mode=None, frames=None):  # noqa: ARG002
        self.taps += 1

    def keymatrix_get(self):
        return FakeKMOutcome()

    def mem_get(self, start: int, end: int) -> bytes:
        assert start == end == self.addr
        return bytes([self.sequence[min(self.taps, len(self.sequence)) - 1]])


def _tap(sequence: list[int], want) -> tuple[FakeBinMon, object]:
    bm = FakeBinMon(sequence=sequence)
    expect = Expect(addr=0x715D, want=want, timeout=0.05, poll_interval=0.01)
    return bm, lambda: Defmon(bm).tap(
        "CTRL", "LSHIFT", "LEFTARROW", expect=expect, wait_release=False
    )  # type: ignore[arg-type]


def test_tap_returns_when_the_byte_matches() -> None:
    bm, tap = _tap([0x01], 0x01)
    assert tap().release_reason == 1
    assert bm.taps == 1


def test_tap_accepts_a_predicate() -> None:
    bm, tap = _tap([0xD5], lambda value: value != 0xD4)
    tap()
    assert bm.taps == 1


def test_unmet_expectation_raises_without_a_second_tap() -> None:
    bm, tap = _tap([0x00, 0x01], 0x01)
    with pytest.raises(DefmonError, match="final 0x00"):
        tap()
    assert bm.taps == 1


def test_tap_needs_a_key() -> None:
    with pytest.raises(ValueError, match="at least one key"):
        Defmon(FakeBinMon()).tap()  # type: ignore[arg-type]
