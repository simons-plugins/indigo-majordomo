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


def device_unreadable(device_id: int, name: str, enabled: Any, error: Any) -> "str | None":
    """Why a device's states cannot be acted on (disabled, or in an error state), or None when they can."""
    if not enabled:  # a disabled device's states are stale: not a value to act on
        return f"device {device_id} ({name}) is disabled in Indigo, so its state may be stale"
    if error:
        return f"device {device_id} ({name}) is in an error state ({error}), so its state may be stale"
    return None


class Unreadable:
    """Stands in for a state's value in a device event when the device was disabled or in an error state.

    A trigger treats it as an unknown reading: nothing fires and nothing it remembers changes.
    """

    def __init__(self, reason: str):
        self.reason = reason

    def __repr__(self):
        return f"Unreadable({self.reason!r})"


class World(Protocol):
    def read_device_state(self, device_id: int, state: str) -> Any:
        """Return the state's current value, or raise `CannotRead`."""

    def read_variable(self, variable_id: int) -> str:
        """Return the variable's text value, or raise `CannotRead`."""

    def sun_times(self, day: date) -> Tuple[datetime, datetime]:
        """Return (sunrise, sunset) for `day`, or raise `CannotRead`."""

    def execute(self, step: dict) -> str:
        """Run one `then` step. Return a short result text; raise on failure."""
