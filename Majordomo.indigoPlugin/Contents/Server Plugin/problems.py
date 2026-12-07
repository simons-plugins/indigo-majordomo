"""Persistent problems, reported without flooding the log (pure Python, no `indigo`).

A guard that fails every pass of a loop must not write a traceback every pass. The first occurrence is logged
(with the traceback when there is an exception); while it persists, one line every 10 minutes says since when
and how many times; when it clears, one line says so. The current problems are listed for `status.json`.

`ok` has hysteresis: a problem stays current until it has stayed clear for 10 minutes, and a failure that comes
back inside that time continues the old record (the count goes on, no new traceback, no "cleared" line), so a
problem that alternates between failing and working is reported once, not once per flap. `resolved` clears at
once, for problems that are a state of something (a file that now loads) rather than a flapping guard.
"""

import threading
from datetime import timedelta

REMINDER = timedelta(minutes=10)
HYSTERESIS = timedelta(minutes=10)


def _elapsed(now, then) -> float:
    return (now - then).total_seconds()


class Problems:
    def __init__(self, logger):
        self._log = logger
        self._lock = threading.Lock()  # callbacks report from Indigo's threads
        self._current: dict = {}

    def failed(self, key: str, message: str, now, exc: BaseException = None) -> None:
        """Record one more occurrence of problem `key`."""
        with self._lock:
            rec = self._current.get(key)
            if rec is None:
                self._current[key] = {"message": message, "since": now, "count": 1, "logged": now,
                                      "clear_since": None}
                self._log.error(message, exc_info=exc if exc is not None else None)
                return
            rec["count"] += 1
            rec["message"] = message
            rec["clear_since"] = None  # it came back: the old record goes on
            age = _elapsed(now, rec["logged"])
            if age < 0:  # the clock was set back: start counting again from here
                rec["logged"] = now
            elif age >= REMINDER.total_seconds():
                rec["logged"] = now
                self._log.error(f"{message} (still failing: since {rec['since'].isoformat(timespec='seconds')}, "
                                f"{rec['count']} times)")

    def ok(self, key: str, now) -> None:
        """Problem `key` did not happen this time. It clears once it has stayed clear for 10 minutes."""
        with self._lock:
            rec = self._current.get(key)
            if rec is None:
                return
            if rec["clear_since"] is None:
                rec["clear_since"] = now
                return
            if 0 <= _elapsed(now, rec["clear_since"]) < HYSTERESIS.total_seconds():
                return
            del self._current[key]
        self._say_cleared(rec)

    def resolved(self, key: str, now) -> None:
        """Problem `key` is over: clear it at once."""
        with self._lock:
            rec = self._current.pop(key, None)
        if rec is not None:
            self._say_cleared(rec)

    def is_current(self, key: str) -> bool:
        return key in self._current

    def _say_cleared(self, rec: dict) -> None:
        self._log.info(f"cleared: {rec['message']} (was failing since "
                       f"{rec['since'].isoformat(timespec='seconds')}, {rec['count']} times)")

    def current(self) -> list:
        with self._lock:
            return [{"key": key, "message": rec["message"], "since": rec["since"].isoformat(timespec="seconds"),
                     "count": rec["count"]} for key, rec in sorted(self._current.items())]
