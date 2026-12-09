"""A check on what an action returns, independent of the plugin's own check (see agent_actions.check_bridge).

Indigo serialises an action's return value as XML. A dict key that is not a valid XML name (an automation id such as
"123", say) makes the caller hang for about five minutes, and a suite that hands the dict straight back would never
see it. Keys here must be plain letters; values None, bool, number, text, list or dict of those.
"""

import math
import re

KEY = re.compile(r"[A-Za-z]+")
XML_BAD = re.compile("[^\t\n\r\x20-퟿-�\U00010000-\U0010ffff]")


def assert_bridge_safe(value, where="reply"):
    if isinstance(value, dict):
        for key, item in value.items():
            assert isinstance(key, str) and KEY.fullmatch(key), f"{where}: key {key!r} is not letters only"
            assert_bridge_safe(item, f"{where}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            assert_bridge_safe(item, f"{where}[{i}]")
    elif isinstance(value, str):
        assert not XML_BAD.search(value), f"{where}: text holds a character XML cannot carry"
    elif isinstance(value, float):
        assert math.isfinite(value), f"{where}: {value!r}"
    else:
        assert value is not None and isinstance(value, (bool, int)), f"{where}: {type(value).__name__} not allowed"
    return value


def assert_envelope(reply, ok, internal=False):
    """Every reply has `ok` and `error`; an error is never empty, and a success never has one.

    A failed reply must not be an "internal error": that is what the action runner turns a bug (or a test's
    "this must not be touched" stub raising) into, and it would pass for an honest refusal. A test that really means
    an internal error says `internal=True`.
    """
    assert_bridge_safe(reply)
    assert reply["ok"] is ok
    assert isinstance(reply["error"], str)
    assert bool(reply["error"]) is (not ok), reply["error"]
    if not ok and not internal:
        assert "internal error" not in reply["error"], reply["error"]
    return reply
