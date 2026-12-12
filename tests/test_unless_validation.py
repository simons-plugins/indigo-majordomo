"""`unless` and the list comparisons: what the validator accepts and the exact path and message of each refusal."""

import pytest

import spec_validation
from spec_validation import MAX_LIST_VALUES, validate_spec

DEV = {"id": 10, "name": "Lamp"}
VAR = {"id": 20, "name": "mode"}


def good(**more):
    data = {"id": "r", "name": "R", "when": [{"time": "20:30"}], "then": [{"log": "x"}]}
    data.update(more)
    return data


def dev(**cmp):
    return {"device": DEV, "state": "s", **cmp}


def var(**cmp):
    return {"variable": VAR, **cmp}


def problems(**more):
    return [(p.path, p.message) for p in validate_spec(good(**more))]


def only(found, path):
    assert [p for p, _ in found] == [path], found
    return found[0][1]


def test_the_limit_is_a_named_constant_of_20():
    assert MAX_LIST_VALUES == 20


# -- unless --------------------------------------------------------------------------------------------------------


def test_unless_with_items_is_valid_with_or_without_if():
    assert problems(unless=[var(equals="true")]) == []
    assert problems(**{"if": [dev(equals=1)], "unless": [var(equals="a"), {"sun": "up"}, {"any": [var(equals="b")]}]}) == []


def test_unless_takes_groups_and_the_new_comparisons():
    assert problems(unless=[{"all": [dev(one_of=["a", "b"]), var(not_equals="x")]}, {"not": dev(not_one_of=[1, 2])}]) == []


def test_an_empty_unless_is_refused():
    assert only(problems(unless=[]), "unless") == '"unless" must not be empty'


@pytest.mark.parametrize("value, word", [({"a": 1}, "an object"), ("x", "a string"), (None, "null")])
def test_an_unless_that_is_not_a_list_is_refused(value, word):
    assert word in only(problems(unless=value), "unless")


def test_an_unknown_key_inside_unless_is_refused_with_its_path():
    assert only(problems(unless=[var(equals="a", equalz="a")]), "unless[0].equalz") == (
        "unknown key 'equalz'; allowed keys here: above, at_least, at_most, below, equals, not_equals, not_one_of, one_of, "
        "variable")
    assert only(problems(unless=[var(equals="a"), {"sun": "up", "extra": 1}]), "unless[1].extra") == (
        "unknown key 'extra'; allowed keys here: sun")


def test_an_unknown_top_level_key_is_still_refused_and_unless_is_listed_as_allowed():
    message = only(problems(unles=[var(equals="a")]), "unles")
    assert "unless" in message


def test_a_bad_item_in_unless_is_reported_at_its_own_path():
    assert "must be a positive whole number" in only(problems(unless=[{"variable": {"id": 0, "name": "x"}, "equals": "a"}]),
                                                    "unless[0].variable.id")


def test_unless_items_are_not_allowed_a_for():
    assert "unknown key 'for'" in only(problems(unless=[var(equals="a", **{"for": "5m"})]), "unless[0].for")


def test_the_nesting_limit_applies_inside_unless():
    item = var(equals="a")
    for _ in range(spec_validation.MAX_IF_DEPTH):
        item = {"not": item}
    assert problems(unless=[item]) == []
    deeper = {"not": item}
    found = problems(unless=[deeper])
    assert len(found) == 1 and found[0][0].startswith("unless[0].not") and "nested too deeply" in found[0][1]


def test_the_nesting_limit_still_applies_in_if():
    item = var(equals="a")
    for _ in range(spec_validation.MAX_IF_DEPTH + 1):
        item = {"not": item}
    assert "nested too deeply" in problems(**{"if": [item]})[0][1]


# -- the three comparisons -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("item", [dev(one_of=["a", 1, True, 2.5]), dev(not_one_of=["a"]), dev(not_equals=3), dev(not_equals="x"),
                                  dev(not_equals=False), var(one_of=["a", "b"]), var(not_one_of=["a"]), var(not_equals="a")])
def test_the_new_comparisons_are_valid_in_if_and_in_unless(item):
    assert problems(**{"if": [item]}) == []
    assert problems(unless=[item]) == []


def test_twenty_values_are_allowed_and_twenty_one_are_not():
    assert problems(**{"if": [dev(one_of=[f"v{i}" for i in range(MAX_LIST_VALUES)])]}) == []
    message = only(problems(**{"if": [dev(not_one_of=[f"v{i}" for i in range(MAX_LIST_VALUES + 1)])]}), "if[0].not_one_of")
    assert "21 values" in message and "at most 20" in message


@pytest.mark.parametrize("key", ["one_of", "not_one_of"])
def test_an_empty_list_is_refused(key):
    assert only(problems(**{"if": [dev(**{key: []})]}), f"if[0].{key}") == (
        f"{key} must not be empty; give 1 to 20 values")


@pytest.mark.parametrize("key", ["one_of", "not_one_of"])
@pytest.mark.parametrize("value, word", [("Run", "a string"), (5, "a number"), ({"a": 1}, "an object"), (None, "null"), (True, "a boolean")])
def test_a_value_that_is_not_a_list_is_refused(key, value, word):
    message = only(problems(**{"if": [dev(**{key: value})]}), f"if[0].{key}")
    assert word in message and "list" in message


@pytest.mark.parametrize("key", ["one_of", "not_one_of"])
def test_a_duplicate_is_refused_at_the_later_one_naming_the_earlier(key):
    message = only(problems(**{"if": [dev(**{key: ["a", "b", "a"]})]}), f"if[0].{key}[2]")
    assert message == f'duplicate value "a" (the same as {key}[0]); list each value once'


def test_duplicates_are_by_the_equality_of_equals():
    only(problems(**{"if": [dev(one_of=[1, 1.0])]}), "if[0].one_of[1]")
    assert problems(**{"if": [dev(one_of=[1, True, "1"])]}) == []  # a 1, a true and the text "1" are three values


@pytest.mark.parametrize("key", ["one_of", "not_one_of"])
def test_a_nested_list_or_object_is_refused_at_its_position(key):
    message = only(problems(**{"if": [dev(**{key: ["a", ["b"]]})]}), f"if[0].{key}[1]")
    assert "a list" in message and "string, number or true/false" in message
    assert "an object" in only(problems(**{"if": [dev(**{key: [{"a": 1}]})]}), f"if[0].{key}[0]")


@pytest.mark.parametrize("key", ["one_of", "not_one_of"])
def test_a_wrong_value_type_on_a_variable_is_refused_like_equals(key):
    message = only(problems(**{"if": [var(**{key: ["a", 5]})]}), f"if[0].{key}[1]")
    assert "on a variable must be a string" in message
    assert "on a variable must be a string" in only(problems(**{"if": [var(not_equals=5)]}), "if[0].not_equals")
    assert "on a variable must be a string" in only(problems(**{"if": [var(equals=5)]}), "if[0].equals")


def test_null_and_non_finite_numbers_are_refused_in_a_list_and_in_not_equals():
    assert "string, number or true/false" in only(problems(**{"if": [dev(one_of=[None])]}), "if[0].one_of[0]")
    assert "finite" in only(problems(**{"if": [dev(one_of=[float("inf")])]}), "if[0].one_of[0]")
    assert "finite" in only(problems(**{"if": [dev(not_equals=float("nan"))]}), "if[0].not_equals")
    assert "string, number or true/false" in only(problems(**{"if": [dev(not_equals=None)]}), "if[0].not_equals")
    assert "string, number or true/false" in only(problems(**{"if": [dev(not_equals=["a"])]}), "if[0].not_equals")


def test_exactly_one_comparison_holds_across_the_old_and_new_keys():
    for pair in (("equals", "one_of"), ("not_equals", "equals"), ("one_of", "not_one_of"), ("not_equals", "above")):
        item = dev(**{pair[0]: ["a"] if "of" in pair[0] else 5, pair[1]: ["a"] if "of" in pair[1] else 5})
        message = only(problems(**{"if": [item]}), "if[0]")
        assert "exactly one comparison" in message and "found 2" in message
    assert "exactly one comparison" in only(problems(**{"if": [dev()]}), "if[0]")


def test_the_message_for_no_comparison_lists_the_new_keys():
    message = only(problems(unless=[dev()]), "unless[0]")
    assert "one_of" in message and "not_one_of" in message and "not_equals" in message


@pytest.mark.parametrize("key, value", [("one_of", ["a"]), ("not_one_of", ["a"]), ("not_equals", "a")])
def test_the_new_keys_are_refused_in_when(key, value):
    for item in ({"device": DEV, "state": "s", key: value}, {"variable": VAR, key: value}):
        found = [(p.path, p.message) for p in validate_spec(good(when=[item]))]
        assert any(p == f"when[0].{key}" and "unknown key" in m for p, m in found), found


def test_the_no_comparison_message_lists_every_key_in_order():
    assert only(problems(**{"if": [dev()]}), "if[0]") == (
        "needs exactly one comparison, one of: equals, not_equals, one_of, not_one_of, above, below, at_least, at_most")
    assert only(problems(unless=[var()]), "unless[0]") == (
        "needs exactly one comparison, one of: equals, not_equals, one_of, not_one_of, above, below, at_least, at_most")
    assert only(problems(**{"if": [dev(equals=1, one_of=[1])]}), "if[0]") == (
        "needs exactly one comparison, one of: equals, not_equals, one_of, not_one_of, above, below, at_least, at_most; "
        "found 2 (equals, one_of)")


def test_an_oversized_list_is_one_problem_and_its_entries_are_not_walked():
    """A list over the limit is refused for its size alone: a duplicate or a wrong type inside it adds nothing, and the
    entries are never compared with each other (a long list of colliding numbers would make that slow)."""
    too_many = ["same"] * (MAX_LIST_VALUES + 1) + [None, ["nested"]]
    assert problems(**{"if": [dev(one_of=too_many)]}) == [
        ("if[0].one_of", f"one_of has {len(too_many)} values; at most {MAX_LIST_VALUES} are allowed")]
