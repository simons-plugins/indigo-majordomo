"""Persistent problems, reported without flooding the log (pure Python, no `indigo`).

A guard that fails every pass of a loop must not write a traceback every pass. The first occurrence is logged
(with the traceback when there is an exception); while it persists, one line every 10 minutes says since when
and how many times; when it clears, one line says so. The current problems are listed for `status.json`.

`ok` has hysteresis: it starts a clear clock, a problem stays current until it has stayed clear for 10 minutes,
and a failure that comes back inside that time continues the old record (the count goes on, no new traceback, no
"cleared" line), so a problem that alternates between failing and working is reported once, not once per flap.
`expire`, called once per loop pass, drops the records whose clear clock has run out and says so, so a problem
whose events stop does not stay listed for ever. `resolved` clears at once, for problems that are a state of
something (a file that now loads) rather than a flapping guard.

Intervals are measured on a monotonic clock (`mono`), so setting the wall clock back or forward neither clears a
problem early nor postpones a reminder. Wall time is kept only for the `since` shown to people.
"""

import threading
import time
from datetime import timedelta

REMINDER = timedelta(minutes=10)
HYSTERESIS = timedelta(minutes=10)


def _iso(moment) -> str:
    """Wall time with its UTC offset (a naive time is local time)."""
    return moment.astimezone().isoformat(timespec="seconds")


class Problems:
    def __init__(self, logger, mono=time.monotonic):
        self._log = logger
        self._mono = mono
        self._lock = threading.Lock()  # callbacks report from Indigo's threads
        self._current: dict = {}
        self.changes = 0  # counts problems that appeared or went (not repeats), so a reader can tell when to look

    def failed(self, key: str, message: str, now, exc: BaseException = None) -> None:
        """Record one more occurrence of problem `key`. `now` is wall time, kept for `since` only."""
        mono = self._mono()
        with self._lock:
            rec = self._current.get(key)
            if rec is None:
                self._current[key] = {"message": message, "since": now, "count": 1, "logged": mono,
                                      "clear_at": None}
                self.changes += 1
                self._log.error(message, exc_info=exc if exc is not None else None)
                return
            rec["count"] += 1
            rec["message"] = message
            rec["clear_at"] = None  # it came back: the old record goes on
            if mono - rec["logged"] >= REMINDER.total_seconds():
                rec["logged"] = mono
                self._log.error(f"{message} (still failing: since {_iso(rec['since'])}, {rec['count']} times)")

    def ok(self, key: str, now) -> None:
        """Problem `key` did not happen this time: start its clear clock (`expire` drops it 10 minutes on)."""
        with self._lock:
            rec = self._current.get(key)
            if rec is not None and rec["clear_at"] is None:
                rec["clear_at"] = self._mono()

    def expire(self, now) -> None:
        """Drop the problems that have stayed clear for 10 minutes. Call once per loop pass."""
        mono = self._mono()
        with self._lock:
            gone = [key for key, rec in self._current.items()
                    if rec["clear_at"] is not None and mono - rec["clear_at"] >= HYSTERESIS.total_seconds()]
            recs = [self._current.pop(key) for key in gone]
            self.changes += len(recs)
        for rec in recs:
            self._say_cleared(rec)

    def resolved(self, key: str, now) -> None:
        """Problem `key` is over: clear it at once."""
        with self._lock:
            rec = self._current.pop(key, None)
            self.changes += rec is not None
        if rec is not None:
            self._say_cleared(rec)

    def is_current(self, key: str) -> bool:
        return key in self._current

    def _say_cleared(self, rec: dict) -> None:
        self._log.info(f"cleared: {rec['message']} (was failing since {_iso(rec['since'])}, {rec['count']} times)")

    def current(self) -> list:
        with self._lock:
            return [{"key": key, "message": rec["message"], "since": _iso(rec["since"]),
                     "count": rec["count"]} for key, rec in sorted(self._current.items())]
