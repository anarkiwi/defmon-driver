"""High-level defMON command bindings.

A default tap observes the keyboard scanner decoding the chord and then
seeing released keys. Disk operations additionally verify their own input
loop or the return to the main editor.

The reference for which keys map to which command is the wiki Field
Guide ('defMONing 101'), the seqED keys image, and the dedicated
super-commands and stereo-SID pages. See README of this harness module
for citations.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Callable, Optional

from vice_driver import StateTimeout, wait_for_state
from vice_driver.binmon import (
    RELEASE_MANUAL,
    RELEASE_OBSERVED,
    TAP_MODE_FIXED,
    TAP_MODE_OBSERVED,
    BinMon,
    BinmonError,
)
from vice_driver.clock import Clock, clock_of
from vice_driver.keys import canonical_name, chord_to_keys, lookup, text_to_chords
from vice_driver.screen import ScreenSnapshot, parse_screen_response

from .keycode_table import MOD1_BITS, resolve_chord
from .keyhandler import (
    LOOP_TOP,
    MODE_HANDLER,
    PACK_SAVED,
    REG_A,
    REG_SP,
    SCAN_DECODED,
    SCAN_ENTRY,
    SCAN_MODIFIERS,
    SCAN_RELEASED,
    Expect,
    InjectOutcome,
    keyboard_scan,
    press_via_loop,
    pressed,
    scan_chord,
    verify,
)

log = logging.getLogger(__name__)


def state_reset(d: Defmon, *, settle: float = 0.0) -> None:
    """Leave super-command mode and stop playback independently."""
    for chord in (("CTRL", "RETURN"), ("F7",)):
        try:
            d.tap(*chord)
        except Exception:
            log.debug("Could not reset with %s", chord, exc_info=True)


class DefmonError(RuntimeError):
    pass


class FileMissing(DefmonError):
    """The directory does not hold the file."""


@dataclass
class TapOutcome:
    """Lightweight result returned by tap()."""

    keys: tuple[str, ...]
    release_reason: int
    cia1_reads_total: int
    cia1_reads_sampling: int


class Defmon:
    """Drive a running defMON instance via the binary monitor.

    All methods that affect screen state poll SCREEN_GET on demand —
    there is no asynchronous worker, no internal state cache. The harness
    is deliberately thin so a higher-level test/demo can interleave its
    own observation logic.
    """

    DEFAULT_TAP_FRAMES = 0
    DEFAULT_TAP_MODE = TAP_MODE_FIXED
    DEFAULT_SETTLE_S = 0.0
    LOAD_TIMEOUT_S = 30.0
    SAVE_TIMEOUT_S = 30.0

    def __init__(self, binmon: BinMon):
        self.bm = binmon

    @property
    def clock(self) -> Clock:
        """Expose the monitor clock for callers."""
        return clock_of(self.bm)

    # ---------------------------------------------------------------- core

    def tap(
        self,
        *names: str,
        frames: int | None = None,
        mode: int | None = None,
        settle: float = DEFAULT_SETTLE_S,
        require_observed: bool = False,
        wait_release: bool = True,
        wait_timeout: float = 1.5,
        expect: Expect | None = None,
        max_retries: int = 1,
        pre_quiesce: bool = False,
    ) -> TapOutcome:
        """Deliver a chord, then verify any requested memory predicate.

        Explicit frames, mode, or asynchronous calls use the monitor's tap
        protocol. Default taps use defMON scanner checkpoints. Their manual
        release has no transport-level CIA counters. Legacy settle arguments
        are accepted for compatibility and do not delay command delivery.
        """
        if not names:
            raise ValueError("a tap needs at least one key")
        if max_retries < 1:
            raise ValueError(f"max_retries must be >= 1, got {max_retries}")
        rc = chord_to_keys(*names)
        last_outcome: TapOutcome | None = None
        last_byte: int | None = None
        for _attempt in range(max_retries):
            if pre_quiesce:
                state_reset(self)
            last_outcome = self._tap_once(
                names=names,
                rc=rc,
                frames=frames,
                mode=mode,
                require_observed=require_observed,
                wait_release=wait_release,
                wait_timeout=wait_timeout,
            )
            if expect is None:
                return last_outcome
            ok, last_byte = verify(self.bm, expect)
            if ok:
                return last_outcome
        assert expect is not None and last_byte is not None
        raise DefmonError(
            f"tap({list(names)!r}): byte at 0x{expect.addr:04X} did not reach "
            f"the expected value after {max_retries} attempt"
            f"{'s' if max_retries != 1 else ''} (final 0x{last_byte:02X})"
        )

    def _tap_once(
        self,
        *,
        names: tuple[str, ...],
        rc: list[tuple[int, int]],
        frames: int | None,
        mode: int | None,
        require_observed: bool,
        wait_release: bool,
        wait_timeout: float,
    ) -> TapOutcome:
        if require_observed and mode is None:
            mode = TAP_MODE_OBSERVED
        if wait_release and frames is None and mode is None:
            modifiers = all(canonical_name(key) in MOD1_BITS for key in names)
            try:
                scan_chord(self.bm, rc, modifiers_only=modifiers, timeout=wait_timeout)
            except BinmonError as exc:
                raise DefmonError(f"scan failed for {names}: {exc}") from exc
            return TapOutcome(names, RELEASE_MANUAL, 0, 0)

        self.bm.keymatrix_tap(
            rc,
            mode=self.DEFAULT_TAP_MODE if mode is None else mode,
            frames=self.DEFAULT_TAP_FRAMES if frames is None else frames,
        )
        if wait_release:
            try:
                out = wait_for_state(
                    self.bm,
                    self.bm.keymatrix_get,
                    lambda result: result.release_reason != 0,
                    timeout=wait_timeout,
                    advance=lambda: self._next_scan(wait_timeout),
                )
            except StateTimeout as exc:
                self.bm.keymatrix_release_all()
                raise DefmonError(f"tap did not release: {names}") from exc
        else:
            out = self.bm.keymatrix_get()
        if require_observed and out.release_reason != RELEASE_OBSERVED:
            raise DefmonError(
                f"chord {names} did not observe a CIA1 read "
                f"(reason={out.release_reason}, total={out.cia1_reads_total})"
            )
        return TapOutcome(
            keys=tuple(names),
            release_reason=out.release_reason,
            cia1_reads_total=out.cia1_reads_total,
            cia1_reads_sampling=out.cia1_reads_sampling,
        )

    def hold(self, *names: str, frames: int) -> None:
        """Fixed-duration chord press (no observation early-release)."""
        self.tap(*names, frames=frames, mode=TAP_MODE_FIXED)

    def held_modifier_press(
        self,
        modifiers: tuple[str, ...] | list[str],
        key: str,
        pre_modifier_settle: float = 0,
        hold_seconds: float = 0,
        post_release_settle: float = 0,
    ) -> None:
        """Hold modifiers through a decoded key press and release."""
        self.held_modifier_sequence(modifiers, (key,))

    def held_modifier_sequence(
        self,
        modifiers: tuple[str, ...] | list[str],
        keys: tuple[str, ...] | list[str],
        per_key_hold: float = 0,
        per_key_release_settle: float = 0,
    ) -> None:
        """Wait for the modifier-only scan between successive data keys."""
        if not modifiers or any(canonical_name(m) not in MOD1_BITS for m in modifiers):
            raise ValueError("expected SHIFT, CTRL or CBM modifiers")
        with keyboard_scan(self.bm):
            self.bm.run_until_pc(SCAN_ENTRY, timeout=5)
            with pressed(self.bm, chord_to_keys(*modifiers)):
                self.bm.run_until_pc(SCAN_MODIFIERS, timeout=5)
                for key in keys:
                    with pressed(self.bm, [lookup(key)]):
                        self.bm.run_until_pc(SCAN_DECODED, timeout=5)
                    self.bm.run_until_pc(SCAN_MODIFIERS, timeout=5)
            self.bm.run_until_pc(SCAN_RELEASED, timeout=5)

    def hold_then_tap(
        self,
        modifiers: tuple[str, ...] | list[str],
        key: str,
        frames: int | None = None,
        settle: float = DEFAULT_SETTLE_S,
    ) -> None:
        """Hold modifiers before tapping a key for an optional explicit duration."""
        if frames is None:
            self.held_modifier_press(modifiers, key)
            return
        with keyboard_scan(self.bm):
            self.bm.run_until_pc(SCAN_ENTRY, timeout=5)
            with pressed(self.bm, chord_to_keys(*modifiers)):
                self.bm.run_until_pc(SCAN_MODIFIERS, timeout=5)
                self.hold(key, frames=frames)
            self.bm.run_until_pc(SCAN_RELEASED, timeout=5)

    def type_text(self, text: str, per_char_settle: float = 0) -> None:
        """Deliver each printable character through the keyboard scanner."""
        for chord in text_to_chords(text):
            self.tap(*chord)

    def inject(
        self,
        *names: str,
        mode: str | None = None,
        set_mode: bool = False,
        expect: Expect | None = None,
        wait_timeout: float = 5.0,
    ) -> InjectOutcome:
        """Direct-call dispatch of a single chord, bypassing keymatrix_tap.

        Sets defMON's debounced-key register ($0E44) and modifier flags
        ($0E41 / $0E42) inside a halted block via
        :func:`keyhandler.press_via_loop`, then resumes for exactly one
        editor-loop iteration. No debounce window, no modifier-latch
        carry-over from a prior chord, no player-IRQ race.

        ``names`` follows the same case-insensitive convention as
        :meth:`tap`. CTRL/LSHIFT/RSHIFT/CBM are auto-promoted to
        modifier-flag bits; exactly one non-modifier key per chord.

        ``mode`` selects the modal context defMON dispatches in;
        defaults to whatever ``$7167`` currently reads. ``set_mode=True``
        forces ``$7167 = MODE_VAL[mode]`` before dispatching — useful
        when the caller knows the modal switch needs to happen
        atomically with the press.

        ``expect`` polls a state byte after dispatch; if the predicate
        is not satisfied within its timeout, raises :class:`DefmonError`
        with the last byte read. ``expect=None`` skips
        verification and returns immediately.
        """
        resolved = resolve_chord(names)
        if resolved.keycode is None:
            raise DefmonError(
                f"inject({names!r}): pure-modifier chord has no key to dispatch; "
                f"include exactly one non-modifier key"
            )
        mode = mode or self.current_mode_name()
        if mode not in MODE_HANDLER:
            raise DefmonError(
                f"inject({names!r}): current mode is {mode!r}; "
                f"pass mode= explicitly (one of {sorted(MODE_HANDLER)})"
            )
        press_via_loop(
            self.bm,
            mode,
            keycode=resolved.keycode,
            mod1=resolved.mod1,
            mod2=resolved.mod2,
            set_mode=set_mode,
            wait_timeout=wait_timeout,
        )
        final_byte: int | None = None
        if expect is not None:
            ok, final_byte = verify(self.bm, expect)
            if not ok:
                raise DefmonError(
                    f"inject({names!r}): byte at 0x{expect.addr:04X} did not "
                    f"reach the expected value within {expect.timeout}s "
                    f"(final 0x{final_byte:02X})"
                )
        return InjectOutcome(
            keys=tuple(names),
            keycode=resolved.keycode,
            mod1=resolved.mod1,
            mod2=resolved.mod2,
            verified=True,
            final_byte=final_byte,
        )

    # ---------------------------------------------------------- screen IO

    def screen(self) -> ScreenSnapshot:
        return parse_screen_response(self.bm.screen_get())

    def _next_scan(self, timeout: float) -> None:
        """Advance an externally stepped machine through a fresh scan."""
        self.bm.run_until_pc(SCAN_ENTRY, timeout=timeout)
        self.bm.run_until_pc(0x0E4C, timeout=timeout)

    def _screen_until(
        self, ready: Callable[[ScreenSnapshot], bool], description: str, timeout: float
    ) -> ScreenSnapshot:
        try:
            return wait_for_state(
                self.bm,
                self.screen,
                ready,
                timeout=timeout,
                advance=lambda: self._next_scan(timeout),
            )
        except StateTimeout as exc:
            last = exc.last
            text = last.text()[:200] if isinstance(last, ScreenSnapshot) else ""
            raise DefmonError(f"timeout waiting for {description}, screen: {text!r}") from exc

    def wait_for_screen_text(
        self, needle: str, timeout: float = 10.0, poll: float = 0, absent: bool = False
    ) -> ScreenSnapshot:
        """Return the snapshot in which the requested text predicate holds."""
        return self._screen_until(lambda s: s.contains(needle) != absent, repr(needle), timeout)

    def wait_for_screen_change(
        self, baseline: ScreenSnapshot, timeout: float = 3.0, poll: float = 0
    ) -> ScreenSnapshot:
        """Require the screen to change before the deadline."""
        return self._screen_until(lambda s: s.screen != baseline.screen, "screen change", timeout)

    def wait_for_screen_stable(
        self, stable_for: float = 0, timeout: float = 10.0, poll: float = 0
    ) -> ScreenSnapshot:
        """Compare consecutive keyboard scans. No operation uses this as a completion signal."""
        previous = self.screen()

        def unchanged(snap: ScreenSnapshot) -> bool:
            nonlocal previous
            same = snap.screen == previous.screen
            previous = snap
            return same

        self._next_scan(timeout)
        return self._screen_until(unchanged, "unchanged screen", timeout)

    def wait_for_defmon_loaded(self, timeout: float = 60.0) -> ScreenSnapshot:
        """Require the editor to reach its keyboard dispatch loop."""
        self.bm.run_until_pc(LOOP_TOP, timeout=timeout)
        return self.screen()

    # =========================================================== screens

    def toggle_seqed_seqlist(self) -> TapOutcome:
        """RUNSTOP toggles between seqED (pattern view) and seqLIST (arranger)."""
        return self.tap("RUNSTOP")

    def jump_arranger_position(self) -> TapOutcome:
        """C= + RUNSTOP — jump to a specific arranger position."""
        return self.tap("CBM", "RUNSTOP")

    def enter_sidtab(self) -> TapOutcome:
        """LEFTARROW (top-left of C64 keyboard) — open the sidTAB."""
        return self.tap("LEFTARROW")

    def jump_sidtab_position(self) -> TapOutcome:
        """SHIFT + LEFTARROW — jump to a specific sidTAB position."""
        return self.tap("LSHIFT", "LEFTARROW")

    def jump_sidtab_position_alt(self) -> TapOutcome:
        """C= + LEFTARROW — alternate jump-to-sidTAB."""
        return self.tap("CBM", "LEFTARROW")

    def switch_sid_chip(self) -> TapOutcome:
        """CTRL + LEFTARROW — switch between SID #1 and SID #2 seqLISTs."""
        return self.tap("CTRL", "LEFTARROW")

    def toggle_stereo(self) -> TapOutcome:
        """CTRL + SHIFT + LEFTARROW — enable/disable stereo SID mode."""
        return self.tap("CTRL", "LSHIFT", "LEFTARROW")

    def cycle_sid_high_byte(self) -> TapOutcome:
        """CTRL + SHIFT + UPARROW — cycle high byte ($D4xx → $D5xx → $DExx → $DFxx)."""
        return self.tap("CTRL", "LSHIFT", "UPARROW")

    def adjust_sid_low_byte(self) -> TapOutcome:
        """CTRL + C= + UPARROW — bump low byte by $20 (SID #2 base address)."""
        return self.tap("CTRL", "CBM", "UPARROW")

    # ---- stereo state ----------------------------------------------------
    # Exactly one byte flips per stereo-related chord:
    #
    #   $715D  stereo enable flag        0 = mono, 1 = stereo (toggle_stereo)
    #   $7171  current chip view         0 = SID#1, 1 = SID#2 (switch_sid_chip)
    #   $7165  SID#2 base high byte      cycles $D4 → $D5 → $DE → $DF
    #   $7164  SID#2 base low byte       bumps by $20 per chord
    #
    # All four live in defMON's $7000-$73FF state region.

    ADDR_STEREO_FLAG = 0x715D
    ADDR_CHIP_SELECT = 0x7171
    ADDR_SID2_HIGH = 0x7165
    ADDR_SID2_LOW = 0x7164
    SID2_HIGH_BYTES = (0xD4, 0xD5, 0xDE, 0xDF)  # the 4 wiki-documented slots

    # Mode byte — the main-loop dispatch at $0939 is a CMP $7167 cascade,
    # so this byte authoritatively names the currently-active handler.
    # $7168 shadows the previous mode (used by LEFTARROW return-to-prev).
    ADDR_MODE = 0x7167
    ADDR_PREV_MODE = 0x7168
    MODE_SEQED = 0x01
    MODE_SEQLIST = 0x02
    MODE_SIDTAB = 0x04
    MODE_DISK = 0x20
    MODE_NAME = {
        MODE_SEQED: "seqed",
        MODE_SEQLIST: "seqlist",
        MODE_SIDTAB: "sidtab",
        MODE_DISK: "disk",
    }

    def current_mode(self) -> int:
        """Return the raw $7167 mode byte. Compare against MODE_SEQED /
        MODE_SEQLIST / MODE_SIDTAB / MODE_DISK; values outside that set
        indicate either a transitional state or memory corruption."""
        return self.bm.mem_get(self.ADDR_MODE, self.ADDR_MODE)[0]

    def current_mode_name(self) -> str:
        """Human-readable mode name, or 'unknown:$XX' for unmapped bytes."""
        m = self.current_mode()
        return self.MODE_NAME.get(m, f"unknown:${m:02X}")

    def is_stereo_enabled(self) -> bool:
        """Read the stereo flag at $715D directly. 1 = stereo on."""
        return self.bm.mem_get(self.ADDR_STEREO_FLAG, self.ADDR_STEREO_FLAG)[0] == 1

    def current_sid_chip(self) -> int:
        """Return 1 (SID#1) or 2 (SID#2) based on $7171."""
        v = self.bm.mem_get(self.ADDR_CHIP_SELECT, self.ADDR_CHIP_SELECT)[0]
        return 2 if v == 1 else 1

    def current_sid2_base_address(self) -> int:
        """Read defMON's currently-configured SID#2 base address from
        $7165 (high) / $7164 (low)."""
        lo = self.bm.mem_get(self.ADDR_SID2_LOW, self.ADDR_SID2_LOW)[0]
        hi = self.bm.mem_get(self.ADDR_SID2_HIGH, self.ADDR_SID2_HIGH)[0]
        return (hi << 8) | lo

    def ensure_stereo(self, enabled: bool = True) -> None:
        """Toggle only if needed, then check the stereo flag after dispatch."""
        if self.is_stereo_enabled() != enabled:
            self.toggle_stereo()
            if self.is_stereo_enabled() != enabled:
                raise DefmonError("stereo toggle failed")

    def select_sid_chip(self, chip: int) -> None:
        """Select chip 1 or 2 and verify the active view."""
        if chip not in (1, 2):
            raise DefmonError(f"select_sid_chip(chip): chip must be 1 or 2; got {chip!r}")
        if self.current_sid_chip() != chip:
            self.switch_sid_chip()
            if self.current_sid_chip() != chip:
                raise DefmonError(f"could not switch to chip {chip}")

    def set_sid2_base_address(self, target: int) -> None:
        """Cycle SID#2 base address to `target` (e.g. 0xD420). High byte
        must be one of $D4/$D5/$DE/$DF; low byte must be a multiple of
        $20 in $00-$E0. Stereo must already be enabled (the chords only
        take effect with stereo on); call ensure_stereo(True) first."""
        if not self.is_stereo_enabled():
            raise DefmonError(
                "set_sid2_base_address: stereo is OFF; call ensure_stereo(True) first"
            )
        hi = (target >> 8) & 0xFF
        lo = target & 0xFF
        if hi not in self.SID2_HIGH_BYTES:
            raise DefmonError(
                f"set_sid2_base_address: high byte must be one of "
                f"{[f'0x{b:02X}' for b in self.SID2_HIGH_BYTES]}; got 0x{hi:02X}"
            )
        if lo % 0x20 != 0:
            raise DefmonError(
                f"set_sid2_base_address: low byte must be a multiple of $20; got 0x{lo:02X}"
            )
        self._cycle_until(self.ADDR_SID2_HIGH, hi, self.cycle_sid_high_byte)
        self._cycle_until(self.ADDR_SID2_LOW, lo, self.adjust_sid_low_byte)

    def _cycle_until(self, addr: int, want: int, advance: Callable[[], TapOutcome]) -> None:
        """Stop if the editor repeats a value before reaching the target."""
        seen: set[int] = set()
        while (value := self.bm.mem_get(addr, addr)[0]) != want:
            if value in seen:
                raise DefmonError(f"SID address byte at ${addr:04X} repeated ${value:02X}")
            seen.add(value)
            advance()

    # ============================================================ disk IO

    DIR_SCAN = 0x7618
    DIR_ROWS = 24
    DIR_BASE = 0x0400
    DIR_WIDTH = 40

    def _scan_caller(self, timeout: float) -> int:
        """Recover the calling JSR from the 6502 stack at keyboard entry."""
        with self.bm.halted():
            self.bm.run_until_pc(SCAN_ENTRY, timeout=timeout)
            sp = self.bm.registers_get()[REG_SP]
            stack = self.bm.mem_get(0x100, 0x1FF)
            address = stack[(sp + 1) & 255] | (stack[(sp + 2) & 255] << 8)
            return (address - 2) & 0xFFFF

    def _directory(self, timeout: float) -> int:
        """Return the directory row pointed to by the menu's zero-page cursor."""
        with self.bm.halted():
            self.bm.run_until_pc(self.DIR_SCAN, timeout=timeout)
            pointer = int.from_bytes(self.bm.mem_get(2, 3), "little")
            row, col = divmod(pointer - self.DIR_BASE, self.DIR_WIDTH)
            if col or not 0 <= row < self.DIR_ROWS:
                raise DefmonError(f"invalid directory cursor ${pointer:04X}")
            return row

    def _directory_names(self, timeout: float) -> list[bytes]:
        """Read the PETSCII names consumed by savename_from_dir_entry."""
        self._directory(timeout)
        end = self.DIR_BASE + self.DIR_ROWS * self.DIR_WIDTH - 1
        data = self.bm.mem_get(self.DIR_BASE, end)
        return [data[i : i + 16].partition(b'"')[0] for i in range(22, len(data), self.DIR_WIDTH)]

    def ensure_disk_menu(self, timeout: float = LOAD_TIMEOUT_S) -> ScreenSnapshot:
        """Return the current directory, opening it only from the editor."""
        caller = self._scan_caller(timeout)
        if caller == LOOP_TOP:
            return self.open_disk_menu(per_attempt_timeout=timeout)
        if caller != self.DIR_SCAN:
            raise DefmonError(f"unexpected keyboard caller ${caller:04X}")
        self._directory(timeout)
        return self.screen()

    def open_disk_menu(
        self, max_attempts: int = 1, per_attempt_timeout: float = LOAD_TIMEOUT_S
    ) -> ScreenSnapshot:
        """Open the directory and require its keyboard input loop."""
        self.tap("F7")
        self.tap("LSHIFT", "X", wait_timeout=per_attempt_timeout)
        self._directory(per_attempt_timeout)
        return self.screen()

    def ensure_seqed(self, max_steps: int = 6, settle: float = 0) -> None:
        """Exit the current mode without forcing the mode byte."""
        if self._scan_caller(self.LOAD_TIMEOUT_S) == self.DIR_SCAN:
            self.close_disk_menu()
        self.tap("F7")
        self.tap("CTRL", "RETURN")
        exits = {
            self.MODE_SEQLIST: "RUNSTOP",
            self.MODE_SIDTAB: "LEFTARROW",
            self.MODE_DISK: "LEFTARROW",
        }
        seen: set[int] = set()
        mode = self.current_mode()
        while mode != self.MODE_SEQED:
            if mode in seen or mode not in exits or len(seen) >= max_steps:
                raise DefmonError(f"cannot return to seqED from mode ${mode:02X}")
            seen.add(mode)
            self.tap(exits[mode])
            mode = self.current_mode()

    def close_disk_menu(self) -> ScreenSnapshot:
        """Wait for control to return from the nested directory loop."""
        self.tap("LEFTARROW")
        return self._editor_screen(self.LOAD_TIMEOUT_S)

    def disk_read_directory(self) -> ScreenSnapshot:
        """Refresh the directory and wait for the menu to accept input."""
        self.tap("SPACE", wait_timeout=self.LOAD_TIMEOUT_S)
        self._directory(self.LOAD_TIMEOUT_S)
        return self.screen()

    def _switch_drive(self, key: str, direction: int) -> TapOutcome:
        expected = 8 + (self.bm.mem_get(0xBA, 0xBA)[0] + direction) % 4
        out = self.tap(key, wait_timeout=self.LOAD_TIMEOUT_S)
        self._directory(self.LOAD_TIMEOUT_S)
        if self.disk_current_drive() != expected:
            raise DefmonError(f"could not select drive {expected}")
        return out

    def disk_prev_drive(self) -> TapOutcome:
        """Select the previous device, wrapping within drives 8 through 11."""
        return self._switch_drive("COMMA", -1)

    def disk_next_drive(self) -> TapOutcome:
        """Select the next device, wrapping within drives 8 through 11."""
        return self._switch_drive("PERIOD", 1)

    def disk_current_drive(self) -> int | None:
        """Read defMON's active CBM device from the KERNAL device byte."""
        unit = self.bm.mem_get(0xBA, 0xBA)[0]
        return unit if 8 <= unit <= 11 else None

    def disk_select_drive(self, drive: int, max_steps: int = 4) -> int:
        """Select a device by its offset from the current device."""
        current = self.disk_current_drive()
        if current is None or drive not in range(8, 12):
            raise DefmonError(f"could not select drive {drive} from {current}")
        steps = (drive - current) % 4
        if steps > max_steps:
            raise DefmonError(f"could not select drive {drive} in {max_steps} steps")
        for _ in range(steps):
            self.disk_next_drive()
        return drive

    def disk_cursor(self, target: int, timeout: float = LOAD_TIMEOUT_S) -> ScreenSnapshot:
        """Walk to the specified directory row and verify the cursor after each tap."""
        row = self._directory(timeout)
        if not 0 <= target < self.DIR_ROWS:
            raise DefmonError(f"invalid directory row {target}")
        direction = 1 if target > row else -1
        chord = ("CRSRUD",) if direction == 1 else ("LSHIFT", "CRSRUD")
        for expected in range(row + direction, target + direction, direction):
            self.tap(*chord)
            if self._directory(timeout) != expected:
                raise DefmonError(f"directory cursor did not reach row {expected}")
        return self.screen()

    def _filename(self, filename: str, prefix: str) -> None:
        """Check the prompt's PETSCII buffer and length before submitting."""
        expected = (prefix + filename.upper()).encode("ascii")
        if not filename or len(expected) > 16:
            raise DefmonError("invalid filename length")
        self.bm.run_until_pc(0x7900, timeout=self.SAVE_TIMEOUT_S)
        self.type_text(filename)
        data = self.bm.mem_get(0x797F, 0x798F)
        if data[-1] != len(expected) or data[: len(expected)] != expected:
            raise DefmonError(f"filename prompt did not accept {filename!r}")

    def disk_save_new(
        self,
        filename: str,
        timeout: float = SAVE_TIMEOUT_S,
        max_dir_rows: int = 24,
        flush_drive_path: Optional[str] = None,
        flush_unit: int = 8,
        flush_drive: int = 0,
    ) -> ScreenSnapshot:
        """Save at a blank directory row and flush after the editor regains control."""
        if not filename or len(filename) > 15:
            raise DefmonError("defMON typed filenames are 15 chars max and cannot be empty")
        for row, name in enumerate(self._directory_names(timeout)[:max_dir_rows]):
            if name.startswith(b"\xa0"):
                self.disk_cursor(row, timeout)
                break
        else:
            raise DefmonError("no blank directory row")
        self.tap("S")
        self._filename(filename, ".")
        snap = self._disk_submit("RETURN", timeout, load=False)
        if flush_drive_path is not None:
            self.bm.flush_drive(flush_drive_path, unit=flush_unit, drive=flush_drive)
        return snap

    def _disk_submit(self, key: str, timeout: float, *, load: bool) -> ScreenSnapshot:
        """Read the two drive status digits as defMON sends them to CHROUT."""
        status = bytearray()

        def dispatch() -> None:
            for _ in range(2):
                self.bm.run_until_pc(0x80AA, timeout=timeout)
                status.append(self.bm.registers_get()[REG_A])
                self.bm.run_until_pc(0x80AD, timeout=timeout)
            if load:
                self.bm.run_until_pc(0x0826, timeout=timeout)

        try:
            scan_chord(self.bm, [lookup(key)], timeout=timeout, dispatch=dispatch)
        except BinmonError as exc:
            raise DefmonError(f"disk command failed: {exc}") from exc
        snap = self._editor_screen(timeout, loaded=load)
        if status != b"00":
            raise DefmonError(f"drive status {bytes(status)!r}")
        return snap

    def _editor_screen(self, timeout: float, *, loaded: bool = False) -> ScreenSnapshot:
        """Check the dispatch mode when execution returns to the main loop."""
        with self.bm.halted():
            self.bm.run_until_pc(LOOP_TOP, timeout=timeout)
            mode = self.current_mode()
            if (loaded and mode != self.MODE_SEQED) or mode not in self.MODE_NAME:
                raise DefmonError(f"unexpected editor mode ${mode:02X}")
        return self.screen()

    def disk_save_overwrite(self) -> ScreenSnapshot:
        """Overwrite the selected directory entry and wait for the editor."""
        self.tap("LSHIFT", "S", wait_timeout=self.SAVE_TIMEOUT_S)
        return self._editor_screen(self.SAVE_TIMEOUT_S)

    def disk_pack_song(self, packed_filename: Optional[str] = None) -> ScreenSnapshot:
        """Open the pack prompt. A supplied filename selects executable output, which
        defMON saves and then runs in its own place, so the editor does not return."""
        self.tap("LSHIFT", "P")
        self.bm.run_until_pc(0x77D8, timeout=self.SAVE_TIMEOUT_S)
        if packed_filename is None:
            return self.screen()
        self.tap("Y")
        self.bm.run_until_pc(0x7802, timeout=self.SAVE_TIMEOUT_S)
        self.tap("E")
        self._filename(packed_filename, "")
        timeout = self.SAVE_TIMEOUT_S

        def saved() -> None:
            self.bm.run_until_pc(PACK_SAVED, timeout=timeout)

        scan_chord(self.bm, [lookup("RETURN")], timeout=timeout, dispatch=saved, release=False)
        return self.screen()

    def disk_legacy_write(self) -> ScreenSnapshot:
        """Send the legacy write chord and observe the following keyboard scan."""
        self.tap("W", wait_timeout=self.SAVE_TIMEOUT_S)
        return self.screen()

    def disk_legacy_read(self) -> ScreenSnapshot:
        """Send the legacy read chord and observe the following keyboard scan."""
        self.tap("R", wait_timeout=self.LOAD_TIMEOUT_S)
        return self.screen()

    def disk_load_by_index(
        self, index_key: str = "RETURN", *, timeout: float = LOAD_TIMEOUT_S
    ) -> ScreenSnapshot:
        """Verify DOS status, post-load initialization and the seqED dispatch mode."""
        return self._disk_submit(index_key, timeout, load=True)

    def disk_select(self, filename: str) -> ScreenSnapshot:
        """Move the cursor to the directory entry with the complete PETSCII name."""
        wanted = "." + filename.removeprefix(".").upper()
        for row, name in enumerate(self._directory_names(self.LOAD_TIMEOUT_S)):
            if name == wanted.encode("ascii"):
                return self.disk_cursor(row)
        raise FileMissing(f"file {wanted!r} missing from directory")

    def disk_load_by_name(self, filename: str) -> ScreenSnapshot:
        """Load the directory entry with the complete PETSCII name."""
        self.disk_select(filename)
        return self.disk_load_by_index("L")

    DISK_TRACE_SAVE_NAME = "SAV"
    DISK_TRACE_PACK_NAME = "PACK"
    DISK_TRACE_MISSING_NAME = "NOPE"

    def disk_save_new_throwaway(self) -> ScreenSnapshot:
        """Save the current tune under a throwaway name. Caller is responsible for
        the disk menu being open beforehand."""
        return self.disk_save_new(self.DISK_TRACE_SAVE_NAME)

    def disk_load_by_name_throwaway(self) -> ScreenSnapshot:
        """Load the throwaway tune by name — round-trips the throwaway save. Order
        matters: must run after disk_save_new_throwaway."""
        return self.disk_load_by_name(self.DISK_TRACE_SAVE_NAME)

    def disk_save_overwrite_throwaway(self) -> ScreenSnapshot:
        """Overwrite the throwaway tune."""
        self.disk_select(self.DISK_TRACE_SAVE_NAME)
        return self.disk_save_overwrite()

    def disk_pack_song_throwaway(self) -> ScreenSnapshot:
        """Pack the current tune under a throwaway name (SHIFT+P + name + RETURN)."""
        return self.disk_pack_song(self.DISK_TRACE_PACK_NAME)

    def disk_load_by_name_missing(self) -> ScreenSnapshot:
        """Search the directory for a name it does not hold."""
        try:
            self.disk_load_by_name(self.DISK_TRACE_MISSING_NAME)
        except FileMissing:
            return self.screen()
        raise DefmonError(f"directory holds {self.DISK_TRACE_MISSING_NAME!r}")

    # ========================================================= playback

    def play_from_cursor(self) -> TapOutcome:
        """F1."""
        return self.tap("F1")

    def play_from_start(self) -> TapOutcome:
        """F3."""
        return self.tap("F3")

    def toggle_follow(self) -> TapOutcome:
        """F5."""
        return self.tap("F5")

    def stop_playback(self) -> TapOutcome:
        """F7."""
        return self.tap("F7")

    def mute_track(self, track: int) -> TapOutcome:
        """[ for track 1, ] for 2, = for 3.

        Note: on PETSCII keyboards [ is SHIFT+: and ] is SHIFT+;. defMON
        treats the printed glyph (i.e. SHIFT+colon, SHIFT+semicolon).
        """
        if track == 1:
            return self.tap("LSHIFT", "COLON")  # produces "["
        if track == 2:
            return self.tap("LSHIFT", "SEMICOLON")  # produces "]"
        if track == 3:
            return self.tap("EQUALS")
        raise ValueError(f"track must be 1..3, got {track}")

    # =========================================================== tempo

    def set_multispeed(self, speed: int) -> TapOutcome:
        """F2/F4/F6/F8 → 1x/2x/4x/8x multispeed.

        F2/F4/F6/F8 do not have their own keys on a C64 — they are
        SHIFT + F1 / F3 / F5 / F7."""
        base = {1: "F1", 2: "F3", 4: "F5", 8: "F7"}[speed]
        return self.tap("LSHIFT", base)

    def bump_bpm(self, fkey: str = "F1") -> TapOutcome:
        """C= + Fn — adjust BPM (defMON treats each F-key as a different bump)."""
        return self.tap("CBM", fkey)

    def reset_bpm(self) -> TapOutcome:
        """SHIFT + F1 — reset BPM to default."""
        return self.tap("LSHIFT", "F1")

    # ========================================================= note edit

    def insert_step(self) -> TapOutcome:
        """RETURN — insert a step/note row."""
        return self.tap("RETURN")

    def remove_step(self) -> TapOutcome:
        """SHIFT + RETURN — remove step/note row."""
        return self.tap("LSHIFT", "RETURN")

    def value_decrement(self) -> TapOutcome:
        """< — decrease value (SHIFT + comma)."""
        return self.tap("LSHIFT", "COMMA")

    def value_increment(self) -> TapOutcome:
        """> — increase value (SHIFT + period)."""
        return self.tap("LSHIFT", "PERIOD")

    def delete_value(self) -> TapOutcome:
        """DEL — delete value at cursor (does not advance)."""
        return self.tap("INSTDEL")

    def delete_advance(self) -> TapOutcome:
        """SPACE — delete value at cursor and advance one step."""
        return self.tap("SPACE")

    # --- cursor movement -------------------------------------------------
    # The C64 has only two physical cursor keys — CRSRLR (left/right)
    # and CRSRUD (up/down). Direction is modifier-controlled: bare key =
    # right/down, LSHIFT+key = left/up. Used everywhere the cursor moves
    # in seqED, seqLIST, sidTAB, and the disk-menu directory listing.

    def _cursor_walk(self, chord: tuple[str, ...], count: int) -> None:
        for _ in range(count):
            self.tap(*chord)

    def cursor_right(self, count: int = 1, settle: float = 0.0) -> None:
        self._cursor_walk(("CRSRLR",), count)

    def cursor_left(self, count: int = 1, settle: float = 0.0) -> None:
        self._cursor_walk(("LSHIFT", "CRSRLR"), count)

    def cursor_down(self, count: int = 1, settle: float = 0.0) -> None:
        self._cursor_walk(("CRSRUD",), count)

    def cursor_up(self, count: int = 1, settle: float = 0.0) -> None:
        self._cursor_walk(("LSHIFT", "CRSRUD"), count)

    # --- step-level value editing in seqED ------------------------------
    # Per the wiki interface_overview, a seqED step has three editable
    # sub-fields routed by modifier-while-typing:
    #
    #   Note (rightmost)        — bare keytap on the chromatic row
    #   Sound Program (instr)   — hold LSHIFT + CBM, type 2 hex digits
    #   Speed                   — hold CTRL   + CBM, type 2 hex digits
    #
    # The cursor stays on the same step+voice cell across these edits;
    # the modifier alone decides which sub-field gets the digit.

    def type_note(self, note_key: str) -> TapOutcome:
        """Type a note at the current cursor step+voice. ``note_key`` is
        the C64 matrix key. Change octaves with octave_up() or octave_down()."""
        return self.tap(note_key)

    @staticmethod
    def _hex_digits(byte_value: int) -> tuple[str, str]:
        if not 0 <= byte_value <= 0xFF:
            raise DefmonError(f"byte out of range: {byte_value}")
        return f"{byte_value >> 4:X}", f"{byte_value & 0xF:X}"

    def _type_hex_byte(
        self,
        byte_value: int,
        modifiers: tuple[str, ...],
    ) -> None:
        for digit in self._hex_digits(byte_value):
            self.tap(*modifiers, digit)

    def type_sound_program(self, byte_value: int, per_digit_settle: float = 0.0) -> None:
        """Hold LSHIFT+CBM and tap two hex digits — sets the Sound
        Program (instrument) byte at the current step."""
        self._type_hex_byte(byte_value, ("LSHIFT", "CBM"))

    def type_speed(self, byte_value: int, per_digit_settle: float = 0.0) -> None:
        """Hold CTRL+CBM and tap two hex digits — sets the Speed byte
        at the current step."""
        self._type_hex_byte(byte_value, ("CTRL", "CBM"))

    def type_hex_byte(self, byte_value: int, per_digit_settle: float = 0.0) -> None:
        """Tap two hex digits with no modifier. Used in sidTAB cells
        (waveform/ADSR/etc) and seqLIST voice cells (pattern numbers)
        — both modes accept hex digits directly at the cursor."""
        self._type_hex_byte(byte_value, ())

    def multi_insert(self, digit: str) -> TapOutcome:
        """CTRL + digit — insert value across the current super-zone."""
        return self.tap("CTRL", digit)

    # ============================================== pattern / instrument

    def clone_pattern_new(self) -> TapOutcome:
        """SHIFT + N — clone current pattern into a new arranger slot."""
        return self.tap("LSHIFT", "N")

    def clone_pattern_unused(self) -> TapOutcome:
        """SHIFT + U — clone into the next unused arranger slot."""
        return self.tap("LSHIFT", "U")

    def edit_instrument_columns(self) -> TapOutcome:
        """C= + SHIFT — toggle instrument column edit mode."""
        return self.tap("CBM", "LSHIFT")

    def edit_speed_column(self) -> TapOutcome:
        """CTRL + C= — toggle speed column edit mode."""
        return self.tap("CTRL", "CBM")

    def insert_pattern_break(self) -> TapOutcome:
        """CTRL + C= + SPACE — insert pattern break."""
        return self.tap("CTRL", "CBM", "SPACE")

    # ===================================================== octave / chunk

    def shift_octave_up(self) -> TapOutcome:
        """CTRL + > (i.e. CTRL + SHIFT + PERIOD)."""
        return self.tap("CTRL", "LSHIFT", "PERIOD")

    def shift_octave_down(self) -> TapOutcome:
        """CTRL + < (i.e. CTRL + SHIFT + COMMA)."""
        return self.tap("CTRL", "LSHIFT", "COMMA")

    def chunk_size_decrease(self) -> TapOutcome:
        """C= + / — sidTAB chunk size down (8→4→2→1→0=full)."""
        return self.tap("CBM", "SLASH")

    def chunk_size_increase(self) -> TapOutcome:
        """SHIFT + / — sidTAB chunk size up. ? glyph on screen."""
        return self.tap("LSHIFT", "SLASH")

    # ========================================================== super cmd

    def super_steps(self, n: int) -> None:
        """CTRL + S then digits — set step count for following edit ops."""
        self.tap("CTRL", "S")
        for ch in str(n):
            self.tap(ch)

    def super_repeat(self, n: int) -> None:
        """CTRL + R then digits."""
        self.tap("CTRL", "R")
        for ch in str(n):
            self.tap(ch)

    def super_width(self, n: int) -> None:
        """CTRL + W then digits — interval between affected steps."""
        self.tap("CTRL", "W")
        for ch in str(n):
            self.tap(ch)

    def super_zone_all(self) -> TapOutcome:
        """CTRL + Z, then A — enter ZONE-ALL super-command mode.
        Returns the outcome of the second tap (A)."""
        self.tap("CTRL", "Z")
        return self.tap("A")

    # CTRL + letter cursor jumps from defMONing-102: CTRL+G/H/J/K move
    # the cursor to position $0/$4/$8/$C respectively. The multi-tap
    # CTRL+G+G ("very first step" = -1) is a distinct code path.

    def cursor_pos_0(self) -> TapOutcome:
        """CTRL + G — cursor to position $0 of the current pattern."""
        return self.tap("CTRL", "G")

    def cursor_pos_4(self) -> TapOutcome:
        """CTRL + H — cursor to position $4 of the current pattern."""
        return self.tap("CTRL", "H")

    def cursor_pos_8(self) -> TapOutcome:
        """CTRL + J — cursor to position $8 of the current pattern."""
        return self.tap("CTRL", "J")

    def cursor_pos_c(self) -> TapOutcome:
        """CTRL + K — cursor to position $C of the current pattern."""
        return self.tap("CTRL", "K")

    def cursor_first_step_twice(self) -> TapOutcome:
        """CTRL + G twice — cursor to '-1 position' (very first step).
        Per defMONing-102, double-press of CTRL+G targets the
        before-position-0 slot, exercising a different branch of the
        cursor-jump handler than a single press."""
        self.tap("CTRL", "G")
        return self.tap("CTRL", "G")

    def super_chain_steps_repeat(self) -> TapOutcome:
        """CTRL+S 4 CTRL+R 2 — sets STEPS=4 then chains into REPEAT=2
        without exiting super-mode. Per the defMONing-102 example,
        super-commands can be chained ('Hold CTRL while typing S 2 0
        R C'); this exercises the super→super transition that single
        super_* actions don't reach."""
        self.tap("CTRL", "S")
        self.tap("4")
        self.tap("CTRL", "R")
        return self.tap("2")

    # Zero-arg wrappers for the digit-bearing super-commands. Each pair
    # below exercises two distinct branches of defMON's value-accumulator
    # state machine: a single-digit value (one digit then implicit
    # commit) and a multi-digit value (×10 + next digit). Without these
    # the value-handling code paths are unreached — super_steps/repeat/
    # width are the only documented commands where defMON has to parse a
    # numeric argument from the keyboard. CTRL+RETURN exits the super-
    # mode after either path completes.

    def super_steps_4(self) -> None:
        """CTRL + S, '4' — STEPS=4 (single-digit value path)."""
        self.super_steps(4)

    def super_steps_16(self) -> None:
        """CTRL + S, '1','6' — STEPS=16 (multi-digit accumulator path)."""
        self.super_steps(16)

    def super_repeat_2(self) -> None:
        """CTRL + R, '2' — REPEAT=2 (single-digit value path)."""
        self.super_repeat(2)

    def super_repeat_12(self) -> None:
        """CTRL + R, '1','2' — REPEAT=12 (multi-digit accumulator path)."""
        self.super_repeat(12)

    def super_width_3(self) -> None:
        """CTRL + W, '3' — WIDTH=3 (single-digit value path)."""
        self.super_width(3)

    def super_width_24(self) -> None:
        """CTRL + W, '2','4' — WIDTH=24 (multi-digit accumulator path)."""
        self.super_width(24)

    def super_exit(self) -> TapOutcome:
        """CTRL + RETURN — exit super-command mode (border colour clears)."""
        return self.tap("CTRL", "RETURN")

    # ====================================================== bookkeeping

    def tap_chord(self, *names: str, **kw) -> TapOutcome:
        """Public alias for tapping arbitrary chords (notes, etc.)."""
        return self.tap(*names, **kw)

    def all_documented_actions(self) -> list[tuple[str, "Callable[[], TapOutcome | None]"]]:
        """Index of every documented (zero-arg) command. Used by the smoke
        test to exercise every shortcut without typing the same list twice."""
        return [
            ("toggle_seqed_seqlist", self.toggle_seqed_seqlist),
            ("jump_arranger_position", self.jump_arranger_position),
            ("enter_sidtab", self.enter_sidtab),
            ("jump_sidtab_position", self.jump_sidtab_position),
            ("jump_sidtab_position_alt", self.jump_sidtab_position_alt),
            ("switch_sid_chip", self.switch_sid_chip),
            ("toggle_stereo", self.toggle_stereo),
            ("cycle_sid_high_byte", self.cycle_sid_high_byte),
            ("adjust_sid_low_byte", self.adjust_sid_low_byte),
            ("play_from_cursor", self.play_from_cursor),
            ("play_from_start", self.play_from_start),
            ("toggle_follow", self.toggle_follow),
            ("stop_playback", self.stop_playback),
            ("reset_bpm", self.reset_bpm),
            ("insert_step", self.insert_step),
            ("remove_step", self.remove_step),
            ("value_decrement", self.value_decrement),
            ("value_increment", self.value_increment),
            ("delete_value", self.delete_value),
            ("delete_advance", self.delete_advance),
            ("clone_pattern_new", self.clone_pattern_new),
            ("clone_pattern_unused", self.clone_pattern_unused),
            ("edit_instrument_columns", self.edit_instrument_columns),
            ("edit_speed_column", self.edit_speed_column),
            ("insert_pattern_break", self.insert_pattern_break),
            ("shift_octave_up", self.shift_octave_up),
            ("shift_octave_down", self.shift_octave_down),
            ("chunk_size_decrease", self.chunk_size_decrease),
            ("chunk_size_increase", self.chunk_size_increase),
            ("super_zone_all", self.super_zone_all),
            ("cursor_pos_0", self.cursor_pos_0),
            ("cursor_pos_4", self.cursor_pos_4),
            ("cursor_pos_8", self.cursor_pos_8),
            ("cursor_pos_c", self.cursor_pos_c),
            ("cursor_first_step_twice", self.cursor_first_step_twice),
            ("super_chain_steps_repeat", self.super_chain_steps_repeat),
            ("super_steps_4", self.super_steps_4),
            ("super_steps_16", self.super_steps_16),
            ("super_repeat_2", self.super_repeat_2),
            ("super_repeat_12", self.super_repeat_12),
            ("super_width_3", self.super_width_3),
            ("super_width_24", self.super_width_24),
            ("super_exit", self.super_exit),
        ]

    def all_documented_disk_actions(self) -> list[tuple[str, "Callable[[], object]"]]:
        """Index of disk-menu-mode commands. Caller is responsible for
        opening the disk menu before the first action and for ensuring
        the menu is open again before each subsequent action — most of
        these (save, load, overwrite) return to seqED on
        completion; the caller can use :func:`Defmon.ensure_seqed` +
        :func:`Defmon.open_disk_menu` to re-open the menu between
        actions.

        Order matters for the round-trip pair: save_new_throwaway
        creates the file that load_by_name_throwaway then loads and
        save_overwrite replaces. The executable that pack_song_throwaway
        saves takes defMON's place, so it is last.

        legacy_read/write probe defMON's older-format read/write paths.
        They may error in the absence of a matching file but the
        keyboard handler still fires, which is the point. The error
        path itself is interesting code coverage."""
        return [
            ("disk_read_directory", self.disk_read_directory),
            ("disk_next_drive", self.disk_next_drive),
            ("disk_prev_drive", self.disk_prev_drive),
            ("disk_save_new_throwaway", self.disk_save_new_throwaway),
            ("disk_load_by_name_throwaway", self.disk_load_by_name_throwaway),
            ("disk_save_overwrite", self.disk_save_overwrite_throwaway),
            ("disk_load_by_name_missing", self.disk_load_by_name_missing),
            ("disk_legacy_write", self.disk_legacy_write),
            ("disk_legacy_read", self.disk_legacy_read),
            ("close_disk_menu", self.close_disk_menu),
            ("disk_pack_song_throwaway", self.disk_pack_song_throwaway),
        ]
