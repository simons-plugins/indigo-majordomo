"""The Indigo side of the device policy: what is read from a device, and that every kind of failure is told apart."""

import pytest

from device_policy import DeviceFacts
from indigo_world import IndigoPolicyReader
from reference_validation import LookupFailed, ReferenceNotFound


def reader(indigo):
    return IndigoPolicyReader(indigo)


def test_it_reads_the_documented_fields(indigo):
    dev = indigo.add_device(5, "Back door", "relay")
    dev.pluginId, dev.subType = "com.example.lock", "Lock"
    assert reader(indigo).device_facts(5) == DeviceFacts(5, "Back door", "com.example.lock", "Lock", False, False)


def test_a_plain_device_has_nothing_set(indigo):
    indigo.add_device(5, "Lamp", "dimmer")
    assert reader(indigo).device_facts(5) == DeviceFacts(5, "Lamp", "", "", False, False)


@pytest.mark.parametrize("where", ["props", "shared", "global_props"])
def test_mustconfirm_is_found_wherever_a_property_can_live(indigo, where):
    dev = indigo.add_device(5, "Safe", "relay")
    if where == "global_props":
        dev.global_props = {"com.perceptiveautomation.indigoplugin.webserver": {"MCPMustConfirm": True}}
    else:
        setattr(dev, where, {"MCPMustConfirm": True})
    assert reader(indigo).device_facts(5).must_confirm is True


def test_mustconfirm_saved_as_false_is_not_set(indigo):
    dev = indigo.add_device(5, "Lamp", "relay")
    dev.props = {"MCPMustConfirm": False, "IsLockSubType": "false"}
    facts = reader(indigo).device_facts(5)
    assert facts.must_confirm is False and facts.lock_prop is False


def test_islocksubtype_in_the_plugin_props_marks_a_lock(indigo):
    dev = indigo.add_device(5, "Door", "relay")
    dev.props = {"IsLockSubType": True}
    assert reader(indigo).device_facts(5).lock_prop is True


def test_a_missing_device_is_reference_not_found(indigo):
    with pytest.raises(ReferenceNotFound):
        reader(indigo).device_facts(404)


def test_a_failing_lookup_is_lookup_failed_not_not_found(indigo):
    indigo.add_device(5, "Lamp", "relay")
    indigo.devices.broken.add(5)
    with pytest.raises(LookupFailed) as err:
        reader(indigo).device_facts(5)
    assert "database unavailable" in str(err.value)


@pytest.mark.parametrize("attr", ["pluginProps", "sharedProps", "globalProps"])
def test_a_property_that_cannot_be_read_is_lookup_failed_never_nothing_set(indigo, attr):
    dev = indigo.add_device(5, "Lamp", "relay")
    dev.broken[attr] = RuntimeError("props unavailable")
    with pytest.raises(LookupFailed) as err:
        reader(indigo).device_facts(5)
    assert "props unavailable" in str(err.value)


def test_a_device_without_a_subtype_attribute_has_none(indigo, monkeypatch):
    import conftest
    indigo.add_device(5, "Lamp", "relay")
    monkeypatch.delattr(conftest.Device, "subType")  # the documented example reads it with getattr(dev, "subType", "")
    assert reader(indigo).device_facts(5).sub_type == ""
