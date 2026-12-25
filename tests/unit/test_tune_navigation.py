"""Exercise directory selection and explicit recovery."""

from unittest.mock import Mock, call

import pytest

from defmon_driver.defmon import Defmon, DefmonError
from defmon_driver.tune_manifest import TuneEntry
from defmon_driver.tune_navigation import cursor_load_tune, state_reset

TUNE = TuneEntry("test.d64", "Test", 10, 4, 0, "Test", dir_index=3)


def test_reset_attempts_stop_after_exit_failure():
    d = Mock(spec=Defmon)
    d.tap.side_effect = [DefmonError("exit"), None]
    state_reset(d)
    assert d.tap.call_args_list == [
        call("CTRL", "RETURN"),
        call(
            "F7",
        ),
    ]


def test_load_verifies_cursor_before_return():
    d = Mock(spec=Defmon)
    cursor_load_tune(d, TUNE, load_timeout=3)
    assert d.method_calls == [
        call.open_disk_menu(3),
        call.disk_cursor(3, 3),
        call.disk_load_by_index(timeout=3),
    ]


def test_failed_directory_is_not_reopened():
    d = Mock(spec=Defmon)
    d.open_disk_menu.side_effect = DefmonError("missing")
    with pytest.raises(DefmonError, match="missing"):
        cursor_load_tune(d, TUNE)
    d.open_disk_menu.assert_called_once_with(d.LOAD_TIMEOUT_S)
    d.disk_load_by_index.assert_not_called()


def test_stuck_cursor_prevents_load():
    d = Mock(spec=Defmon)
    d.disk_cursor.side_effect = DefmonError("stuck")
    with pytest.raises(DefmonError, match="stuck"):
        cursor_load_tune(d, TUNE)
    d.disk_load_by_index.assert_not_called()
