"""Load a directory entry and verify the drive status and seqED mode."""

from __future__ import annotations

from .defmon import Defmon, DefmonError
from .defmon import state_reset as state_reset
from .tune_manifest import TuneEntry


def cursor_load_tune(d: Defmon, tune: TuneEntry, load_timeout: float | None = None) -> None:
    """Select the specified directory row, then wait for the loaded editor."""
    timeout = d.LOAD_TIMEOUT_S if load_timeout is None else load_timeout
    try:
        d.open_disk_menu(timeout)
        d.disk_cursor(tune.dir_index, timeout)
        d.disk_load_by_index(timeout=timeout)
    except DefmonError as exc:
        raise DefmonError(f"{tune.name}: {exc}") from exc
