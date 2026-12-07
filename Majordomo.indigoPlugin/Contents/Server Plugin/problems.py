"""Persistent problems, reported without flooding the log (pure Python, no `indigo`).

A guard that fails every pass of a loop must not write a traceback every pass. The first occurrence is logged
(with the traceback when there is an exception); while it persists, one line every 10 minutes says since when
and how many times; when it clears, one line says so. The current problems are listed for `status.json`.
"""

import threading
from datetime import timedelta

REMINDER = timedelta(minutes=10)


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
                self._current[key] = {"message": message, "since": now, "count": 1, "logged": now}
                self._log.error(message, exc_info=exc if exc is not None else None)
                return
            rec["count"] += 1
            rec["message"] = message
            if now - rec["logged"] >= REMINDER:
                rec["logged"] = now
                self._log.error(f"{message} (still failing: since {rec['since'].isoformat(timespec='seconds')}, "
                                f"{rec['count']} times)")

    def ok(self, key: str, now) -> None:
        """Problem `key` did not happen this time: if it was current, say it has cleared."""
        with self._lock:
            rec = self._current.pop(key, None)
        if rec is not None:
            self._log.info(f"cleared: {rec['message']} (was failing since "
                           f"{rec['since'].isoformat(timespec='seconds')}, {rec['count']} times)")

    def current(self) -> list:
        with self._lock:
            return [{"key": key, "message": rec["message"], "since": rec["since"].isoformat(timespec="seconds"),
                     "count": rec["count"]} for key, rec in sorted(self._current.items())]
