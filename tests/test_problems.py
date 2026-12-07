"""Problems: persistent problems with hysteresis, on a monotonic clock."""

import logging
from datetime import datetime, timedelta

from problems import Problems

T0 = datetime(2026, 12, 7, 12, 0, 0)


class Mono:
    def __init__(self):
        self.value = 0.0

    def __call__(self):
        return self.value


def make(caplog):
    caplog.set_level(logging.INFO)
    mono = Mono()
    return Problems(logging.getLogger("p"), mono=mono), mono


def test_a_clock_set_back_does_not_clear_a_problem_early(caplog):
    p, mono = make(caplog)
    p.failed("k", "k broke", T0)
    p.ok("k", T0 + timedelta(seconds=1))
    mono.value = 60  # a minute later, but the wall clock has gone back three minutes
    p.expire(T0 - timedelta(minutes=3))
    assert p.is_current("k") and not any("cleared" in r.getMessage() for r in caplog.records)
    mono.value = 601
    p.expire(T0 - timedelta(minutes=3))
    assert not p.is_current("k") and any("cleared" in r.getMessage() for r in caplog.records)


def test_a_clock_jumping_forward_does_not_clear_a_problem_early(caplog):
    p, mono = make(caplog)
    p.failed("k", "k broke", T0)
    p.ok("k", T0)
    mono.value = 2
    p.expire(T0 + timedelta(hours=1))  # an hour of wall time, two real seconds
    assert p.is_current("k")


def test_a_reminder_is_not_postponed_by_a_clock_set_back(caplog):
    p, mono = make(caplog)
    p.failed("k", "k broke", T0)
    mono.value = 5
    p.failed("k", "k broke", T0 - timedelta(hours=1))  # set back an hour
    mono.value = 601
    p.failed("k", "k broke", T0 - timedelta(hours=1) + timedelta(minutes=11))
    assert any("still failing" in r.getMessage() for r in caplog.records)


def test_a_reminder_is_not_sent_early_when_the_clock_jumps_forward(caplog):
    p, mono = make(caplog)
    p.failed("k", "k broke", T0)
    mono.value = 5
    p.failed("k", "k broke", T0 + timedelta(hours=2))
    assert not any("still failing" in r.getMessage() for r in caplog.records)


def test_expire_clears_nothing_that_never_started_its_clear_clock(caplog):
    p, mono = make(caplog)
    p.failed("k", "k broke", T0)
    mono.value = 10_000
    p.expire(T0)
    assert p.is_current("k")


def test_a_failure_that_comes_back_restarts_the_clear_clock_and_logs_no_new_traceback(caplog):
    p, mono = make(caplog)
    p.failed("k", "k broke", T0)
    p.ok("k", T0)
    mono.value = 500
    p.failed("k", "k broke", T0)
    mono.value = 700
    p.expire(T0)  # 200 s since it came back, not 600 since the first ok
    assert p.is_current("k")
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) == 1


def test_since_carries_a_utc_offset(caplog):
    p, _ = make(caplog)
    p.failed("k", "k broke", T0)
    assert datetime.fromisoformat(p.current()[0]["since"]).tzinfo is not None
