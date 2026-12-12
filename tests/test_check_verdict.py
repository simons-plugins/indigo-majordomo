"""The plain sentence that says what the checks of a run did (check_verdict.py), and the reading the engine keeps for
each device-state and variable check. The questions are adversarial: when could this give no reason, or name a value
that was never read?"""

import json
from datetime import datetime

import pytest

import check_verdict
import engine_conditions
from check_verdict import reading_text, unrecorded_verdict, verdict_for, verdict_sentence
from dashboard import MAX_CONDITION_NODES, flatten_conditions
from engine_world import CannotRead

DISH = {"id": 1717661374, "name": "Dishwasher Connect"}
SUBJECT = "Dishwasher Connect (1717661374) state operationState"


def leaf(op="equals", target="Ready", observed="Run", verdict="false", state="operationState"):
    node = {"kind": "device", "detail": f"device {SUBJECT} {op} {target!r}", "subject": SUBJECT, "op": op,
            "target": target, "verdict": verdict}
    if observed is not ...:
        node["observed"] = observed
    return node


def group(kind, children, verdict):
    return {"kind": kind, "verdict": verdict, "children": children}


def root(*children, verdict):
    return group("all", list(children), verdict)


NOT_BUSY = lambda observed, verdict: group("not", [group("any", [
    leaf(target=t, observed=observed, verdict="true" if t == observed else "false")
    for t in ("Run", "DelayedStart", "Pause", "Finished")], "true" if observed in ("Run", "DelayedStart", "Pause", "Finished") else "false")], verdict)


def test_a_check_that_stopped_the_rule_names_the_value_that_was_read():
    tree = root(NOT_BUSY("Run", "false"), verdict="false")
    assert verdict_sentence(tree) == f"Stopped at: {SUBJECT} was 'Run', which it must not be"


def test_a_passing_not_any_says_what_was_read_and_what_it_was_not():
    tree = root(NOT_BUSY("Ready", "true"), verdict="true")
    assert verdict_sentence(tree) == (f"Passed: {SUBJECT} was 'Ready', not 'Run', 'DelayedStart', 'Pause' or "
                                      "'Finished'")


def test_a_plain_equals_that_failed_says_what_it_needed_and_a_numeric_check_says_its_comparison():
    assert verdict_sentence(root(leaf(), verdict="false")) == f"Stopped at: {SUBJECT} was 'Run', and it must be 'Ready'"
    assert verdict_sentence(root(leaf("above", 20, 25, "true"), verdict="true")) == f"Passed: {SUBJECT} was 25, above 20"
    assert verdict_sentence(root(leaf("below", 20, 25, "false"), verdict="false")) == \
        f"Stopped at: {SUBJECT} was 25, not below 20"


def test_a_reading_that_was_never_taken_is_never_named():
    unread = leaf(observed=..., verdict="unknown")
    unread["reason"] = "cannot read: no such device"
    sentence = verdict_sentence(root(unread, verdict="unknown"))
    assert sentence == f"Could not decide: {SUBJECT}: cannot read: no such device" and " was " not in sentence


def test_a_false_check_with_no_reading_does_not_claim_a_value():
    old = leaf(observed=...)  # a trace from before the reading was kept
    old.pop("subject")
    sentence = verdict_sentence(root(old, verdict="false"))
    assert sentence.startswith("Stopped at: ") and " was " not in sentence and old["detail"] in sentence


def test_a_none_reading_is_a_reading_and_an_unrepresentable_one_is_shown_as_such():
    assert reading_text(leaf(observed=None)) == "None"
    assert reading_text(leaf(observed={"repr": "<thing>", "type": "Thing"})) == "<thing>"
    assert reading_text(leaf(observed=...)) is None
    assert len(reading_text(leaf(observed="x" * 1000))) <= check_verdict.MAX_READING
    assert reading_text({"kind": "sun", "detail": "sun is up", "observed": "x"}) is None  # only device/variable readings


def test_an_any_that_failed_lists_every_alternative_and_a_not_all_passes_on_its_false_child():
    two = group("any", [leaf(target="A", observed="C"), leaf(target="B", observed="C")], "false")
    assert verdict_sentence(root(two, verdict="false")) == f"Stopped at: {SUBJECT} was 'C', not 'A' or 'B'"
    sun = {"kind": "sun", "detail": "sun is up", "verdict": "false"}
    assert verdict_sentence(root(sun, verdict="false")) == "Stopped at: sun is up (false)"
    nested = root(group("not", [group("all", [sun, leaf(observed="Run", verdict="true", target="Run")], "false")],
                        "true"), verdict="true")
    assert verdict_sentence(nested).startswith("Passed: sun is up (false)")


def test_no_conditions_and_no_tree_are_stated_not_left_blank():
    assert verdict_sentence({"kind": "all", "verdict": "true", "detail": "no conditions", "children": []}) == \
        "Passed: it had no conditions"
    assert verdict_for("conditions_false", None) == "Stopped at: the check that stopped it was not recorded"
    assert verdict_for("ran", None) == ""
    assert verdict_for("missed", None) == ""


def test_a_tree_of_an_odd_shape_falls_back_to_a_short_honest_form_and_never_raises():
    odd = {"kind": "all", "verdict": "true", "children": [{"kind": "any", "verdict": "false", "children": ["x"]}]}
    assert verdict_for("ran", odd) == "Passed: all checks"  # the parts disagree with the whole: no guess
    no_false_leaf = {"kind": "all", "verdict": "false", "children": [
        {"kind": "device", "detail": "device X state y equals 1", "verdict": "true"}, 5]}
    assert verdict_for("conditions_false", no_false_leaf) == "Stopped at: the check that stopped it was not recorded"
    only_groups = {"kind": "all", "verdict": "false", "children": [{"kind": "any", "verdict": "false", "children": []}]}
    assert verdict_for("conditions_false", only_groups) == "Stopped at: the check that stopped it was not recorded"
    assert verdict_for("ran", {"verdict": object()}) == ""


def test_when_the_walk_rejects_a_tree_but_a_false_leaf_exists_that_leaf_is_named_never_a_group():
    unread = leaf(observed=..., verdict="unknown")
    inconsistent = group("any", [unread, leaf(observed="Run", verdict="false")], "false")
    assert verdict_for("conditions_false", root(inconsistent, verdict="false")) == (
        f"Stopped at: {SUBJECT} was 'Run', and it must be 'Ready'")


@pytest.mark.parametrize("op,target,read,words", [("above", 20, 15, "above 20"), ("below", 20, 25, "below 20"),
                                                  ("at_least", 20, 15, "at least 20"), ("at_most", 20, 25, "at most 20")])
def test_a_comparison_other_than_equals_says_what_it_needed(op, target, read, words):
    sentence = verdict_sentence(root(leaf(op, target, read, "false"), verdict="false"))
    assert sentence == f"Stopped at: {SUBJECT} was {read}, not {words}"


def test_the_engine_keeps_the_comparison_so_the_sentence_can_say_it():
    for op, target, read in (("above", 20, 15), ("below", 20, 25), ("at_least", 20, 15)):
        item = {"device": DISH, "state": "temp", op: target}
        verdict, tree = engine_conditions.evaluate([item], World(read), datetime(2026, 12, 7, 12, 0))
        node = tree["children"][0]
        assert verdict == "false" and node["op"] == op and node["target"] == target and node["observed"] == read
        assert verdict_for("conditions_false", tree) == \
            f"Stopped at: Dishwasher Connect (1717661374) state temp was {read}, not {OPS[op]} {target}"


OPS = {"above": "above", "below": "below", "at_least": "at least"}


def test_a_passing_all_of_eight_checks_says_six_and_counts_the_rest():
    tree = root(*[leaf(target=str(i), observed=str(i), verdict="true") for i in range(8)], verdict="true")
    sentence = verdict_sentence(tree)
    assert sentence.endswith("; and 2 more") and sentence.count("; ") == 6  # six clauses, then "and 2 more"
    assert sentence.startswith("Passed: ")


def test_a_not_of_a_single_equals_check_says_what_it_was_and_what_it_was_not():
    tree = root(group("not", [group("any", [leaf(target="A", observed="C", verdict="false")], "false")], "true"),
                verdict="true")
    assert verdict_sentence(tree) == f"Passed: {SUBJECT} was 'C', not 'A'"


def test_a_record_with_no_stored_sentence_gets_one_fixed_sentence_by_outcome():
    assert unrecorded_verdict("conditions_false") == "Stopped at: the check that stopped it was not recorded"
    assert unrecorded_verdict("conditions_unknown") == "Could not decide: the check was not recorded"
    for outcome in ("ran", "failed", "abandoned"):
        assert unrecorded_verdict(outcome) == "Passed: all checks"
    for outcome in ("missed", "interrupted", "skipped_busy", "trigger_unknown", "engine_error", "tripped", "x"):
        assert unrecorded_verdict(outcome) == ""


def test_the_verdict_is_bounded():
    huge = leaf(observed="y" * 500)
    huge["subject"] = "s" * 500
    assert len(verdict_for("conditions_false", root(huge, verdict="false"))) <= check_verdict.MAX_VERDICT


def test_the_tree_cut_at_twenty_nodes_still_gets_a_verdict_from_the_whole_tree():
    kids = [leaf(target=str(i), observed=str(i), verdict="true") for i in range(MAX_CONDITION_NODES + 5)]
    kids.append(leaf(observed="Run"))
    tree = root(*kids, verdict="false")
    assert verdict_sentence(tree) == f"Stopped at: {SUBJECT} was 'Run', and it must be 'Ready'"
    assert flatten_conditions(tree)[-1]["text"].endswith("more not shown")


# -- the engine keeps the value read ----------------------------------------------------------------------------------


class World:
    def __init__(self, state=None, error=None):
        self.state, self.error = state, error

    def read_device_state(self, device_id, state):
        if self.error:
            raise self.error
        return self.state

    def read_variable(self, variable_id):
        return self.state


def test_the_engine_records_what_a_device_check_read_and_what_it_compared_with():
    item = {"device": DISH, "state": "operationState", "equals": "Ready"}
    verdict, tree = engine_conditions.evaluate([item], World("Run"), datetime(2026, 12, 7, 12, 0))
    node = tree["children"][0]
    assert verdict == "false" and node["observed"] == "Run"
    assert (node["subject"], node["op"], node["target"]) == (SUBJECT, "equals", "Ready")
    json.dumps(tree, allow_nan=False)


def test_a_variable_check_has_its_subject_and_an_unread_value_has_no_observed_key():
    node = engine_conditions.evaluate([{"variable": {"id": 5, "name": "Mode"}, "equals": "home"}], World("away"),
                                      datetime(2026, 12, 7, 12, 0))[1]["children"][0]
    assert node["subject"] == "variable Mode (5)" and node["observed"] == "away"
    unread = engine_conditions.evaluate([{"device": DISH, "state": "s", "equals": 1}],
                                        World(error=CannotRead("gone")), datetime(2026, 12, 7, 12, 0))[1]["children"][0]
    assert "observed" not in unread and unread["verdict"] == "unknown" and "cannot read" in unread["reason"]
    assert reading_text(unread) is None
