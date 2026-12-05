"""V2-3: the pending period proposed for a flapping rule (R-9) and the states for a stuck one
(R-10), pure."""

from __future__ import annotations

import pytest

from icecream.contract.models import RuleSettings
from icecream.fixes import ConditionError, parse_for, propose_for, stuck_settings

LE = {60: 7, 120: 9, 300: 10, 600: 10, 900: 10}


def test_for_is_the_first_step_covering_p80_plus_interval() -> None:
    assert propose_for(10, 70.0, LE, 60, 0) == (300, 100)


def test_the_share_is_of_the_alerts_that_ended_within_it() -> None:
    assert propose_for(10, 50.0, LE, 10, 0) == (60, 70)
    assert propose_for(3, 50.0, {60: 2, 120: 3, 300: 3, 600: 3, 900: 3}, 10, 0) == (60, 66)


def test_no_for_above_15_minutes() -> None:
    assert propose_for(10, 840.0, LE, 60, 0) == (900, 100)
    assert propose_for(10, 841.0, LE, 60, 0) is None


def test_never_at_or_below_the_current_for() -> None:
    assert propose_for(10, 10.0, LE, 0, 300) == (600, 100)
    assert propose_for(10, 10.0, LE, 0, 900) is None


def test_stuck_turns_alerting_and_keeplast_into_resolve() -> None:
    both = stuck_settings({"noDataState": "Alerting", "execErrState": "KeepLast"})
    assert both == RuleSettings(no_data_state="OK", exec_err_state="Error")
    # Only where it is Alerting or KeepLast: a setting that already resolves stays as it is.
    one = stuck_settings({"noDataState": "NoData", "execErrState": "Alerting"})
    assert one == RuleSettings(exec_err_state="Error")


def test_stuck_proposes_nothing_when_already_ok() -> None:
    assert stuck_settings({"noDataState": "OK", "execErrState": "Error"}) is None
    assert stuck_settings({"noDataState": "NoData", "execErrState": "OK"}) is None
    assert stuck_settings({}) is None


def test_a_for_longer_than_16_characters_is_no_duration_and_is_not_echoed_whole() -> None:
    """A trust boundary: Python's `int` refuses 4,300 digits with a plain ValueError (a 500), and
    the message must not repeat a body of up to 100 KB."""
    for huge in ("9" * 5000 + "m", "9" * 17, "0" * 17 + "5m"):
        with pytest.raises(ConditionError) as refused:
            parse_for(huge)
        assert str(refused.value) == f"'{huge[:16]}' is not a duration like 30s, 5m or 1h30m."
    assert parse_for("0" * 14 + "5m") == 300  # 16 characters still parse
