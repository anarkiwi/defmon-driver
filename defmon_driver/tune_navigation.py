"""Load a directory entry and verify the drive status and seqED mode."""

from __future__ import annotations

import logging

from .defmon import Defmon, DefmonError
from .defmon import state_reset as state_reset
from .tune_manifest import TuneEntry

log = logging.getLogger(__name__)


def cursor_load_tune(
    d: Defmon, tune: TuneEntry, max_attempts: int = 1, load_timeout: float = 12.0
) -> None:
    """Select the specified directory row, then wait for the loaded editor."""
    for attempt in range(1, max_attempts + 1):
        try:
            d.open_disk_menu(per_attempt_timeout=load_timeout)
            d.disk_cursor(tune.dir_index, load_timeout)
            d.disk_load_by_index(timeout=load_timeout)
            return
        except DefmonError as exc:
            if attempt == max_attempts:
                raise DefmonError(f"{tune.name}: {attempt} attempts failed: {exc}") from exc
            log.warning("%s: %s", tune.name, exc)
    raise ValueError("max_attempts must be positive")
