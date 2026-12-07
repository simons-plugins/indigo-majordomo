"""The engine's only access to the outside world (pure Python, no `indigo`).

The adapter that talks to Indigo implements `World`; tests implement it with
fakes. Every read either returns a value or raises `CannotRead`: a missing
device, a missing state and a lookup that itself failed are all "cannot read",
and the reason text says which, so the trace can say why a condition is unknown.
"""

from datetime import date, datetime
from typing import Any, Protocol, Tuple


class CannotRead(Exception):
    """A value could not be read. `reason` is the plain-English cause."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def reason_of(exc: BaseException) -> str:
    """Plain text for why a read or step failed: the reason of a `CannotRead`, else the type and message."""
    if isinstance(exc, CannotRead):
        return exc.reason
    return f"{type(exc).__name__}: {exc}"


class World(Protocol):
    def read_device_state(self, device_id: int, state: str) -> Any:
        """Return the state's current value, or raise `CannotRead`."""

    def read_variable(self, variable_id: int) -> str:
        """Return the variable's text value, or raise `CannotRead`."""

    def sun_times(self, day: date) -> Tuple[datetime, datetime]:
        """Return (sunrise, sunset) for `day`, or raise `CannotRead`."""

    def execute(self, step: dict) -> str:
        """Run one `then` step. Return a short result text; raise on failure."""
