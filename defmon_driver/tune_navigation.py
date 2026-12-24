"""Helpers for loading example tunes from a defMON-formatted disk image.

defMON's example tunes ship with names that start with ``.`` and often
exceed the 15-character limit the typed-name save/load path imposes, so
the only reliable way to load them is to walk the disk-menu cursor down
to the right directory row and hit RETURN. This module wraps that walk
in :func:`cursor_load_tune`, plus a small :func:`state_reset` quiescer
for callers that want to run a sequence of disparate actions back-to-back.

Inputs:
  - :class:`defmon_driver.defmon.Defmon` — already booted past the splash.
  - :class:`defmon_driver.tune_manifest.TuneEntry` — provides ``dir_index``.

Outputs:
  - The tune is loaded into seqED. The function returns once one of the
    voice-header markers (``VOC0`` / ``VOC1`` / ``VOC2``) appears on
    screen, so the caller does not race the load.
"""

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
