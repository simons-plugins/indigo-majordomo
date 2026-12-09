"""Static checks of the dashboard page (`majordomo.html`). There is no browser here: these pin what the page's text
must and must not contain. How it behaves with a live Indigo server is described in the pull request."""

import json
import os
import re

import pytest

import dashboard
from dashboard_sample import build_sample

PAGE = os.path.join(os.path.dirname(__file__), "..", "Majordomo.indigoPlugin", "Contents", "Resources", "pages",
                    "majordomo.html")


@pytest.fixture(scope="module")
def html():
    with open(PAGE, encoding="utf-8") as handle:
        return handle.read()


def test_the_page_makes_two_requests_only_the_data_get_and_the_one_command_post(html):
    assert len(re.findall(r"\bfetch\(", html)) == 2
    assert 'var DATA_URL = "/static/pages/majordomo-dashboard.json"' in html
    assert 'var COMMAND_URL = "/v2/api/command"' in html
    assert len(re.findall(r'method: "POST"', html)) == 1 and "method: \"PUT\"" not in html and "DELETE" not in html
    for other in ("XMLHttpRequest", "sendBeacon", "WebSocket", "EventSource", "<form", "<input", "localStorage",
                  "sessionStorage", "document.cookie"):
        assert other not in html


def test_the_only_commands_it_can_send_are_the_device_on_and_off(html):
    assert set(re.findall(r"indigo\.[a-zA-Z]+\.[a-zA-Z]+", html)) == {"indigo.device.turnOn", "indigo.device.turnOff"}
    assert 'var COMMANDS = { on: "indigo.device.turnOn", off: "indigo.device.turnOff" }' in html
    assert "objectId: rule.device_id" in html


def test_a_switch_on_is_only_sent_from_the_confirm_step(html):
    assert len(re.findall(r"\bsendSwitch\(", html)) == 3  # the definition, the off press, the confirm button
    press = html[html.index("function pressSwitch"):]
    press = press[:press.index("\n  }")]
    assert 'to === "on"' in press and "openConfirm" in press and 'sendSwitch(rule, "off")' in press
    assert 'sendSwitch(current, "on")' in html
    sheet = html[html.index("function renderModal"):html.index("// -- one rule")]
    assert 'role", "dialog"' in sheet and 'aria-modal' in sheet and "Escape" in sheet and "It will:" in sheet
    assert "rule.lead" in sheet and '"Switch on " + rule.name' in sheet


def test_the_page_never_flips_a_status_itself(html):
    assert not re.search(r"\.status\s*=[^=]", html)  # status is only ever read from the data
    assert re.findall(r"(?<!var )\bdata = ([a-z]+)", html) == ["parsed"]  # the data is only ever what was loaded
    assert html.count("PENDING_TEXT") == 2  # defined once, shown once
    assert 'var PENDING_TEXT = "Sent to Indigo. Waiting for the plugin to confirm."' in html
    assert "settlePending()" in html and "SWITCH_WAIT_MS = 60000" in html
    assert "the rule has not changed after a minute" in html


def test_a_problem_rule_gets_no_switch_and_a_failed_request_is_shown_as_failed(html):
    assert "It cannot be switched on until the problem is fixed." in html
    status = html[html.index("function statusBlock"):html.index("function blockOf")]
    assert 'rule.status === "problem"' in status and "switchButton" in status
    assert "The switch was not sent: " in html and "HTTP \" + res.status" in html


def test_the_switch_is_disabled_while_the_plugin_is_not_running(html):
    assert "isStopped()) b.disabled = true" in html and "could not be confirmed" in html


def test_everything_from_the_data_is_inserted_as_text(html):
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(|new Function", html)
    assert not re.search(r"https?://|//cdn|@import|url\(", html)
    assert not re.search(r"\bon[a-z]+\s*=\s*[\"']", html)
    assert not re.search(r"<(link|img|iframe|object|embed)\b", html) and not re.search(r"<script[^>]*\bsrc=", html)


def test_the_page_reads_the_format_the_plugin_writes(html):
    assert f"var SUPPORTED_VERSION = {dashboard.DASHBOARD_VERSION};" in html
    doc = build_sample()
    rule_keys = set(doc["rules"][0]) | {"runs_total"}
    for name in set(re.findall(r"\brule\.([a-z_]+)", html)):
        assert name in rule_keys, f"the page reads rule.{name}, which the data does not carry"
    for name in set(re.findall(r"\bdata\.([a-z_]+)", html)):
        assert name in doc, f"the page reads data.{name}, which the data does not carry"
    run_keys = set(doc["rules"][0]["runs"][0]) if doc["rules"][0]["runs"] else set(doc["recent"][0])
    for name in set(re.findall(r"\b(?:r|row)\.(version|kind|text|trigger|when|first_when|count|conditions|steps|detail)\b",
                               html)):
        assert name in run_keys


def test_the_page_carries_the_tags_apps_read_and_does_not_call_itself_read_only(html):
    assert '<meta name="indigo-page-name" content="Majordomo">' in html
    assert re.search(r'<meta name="indigo-page-icon" content="[a-z.]+">', html)
    assert re.search(r'<meta name="indigo-page-description" content="[^"]{10,}">', html)
    assert "read-only" not in html.lower()
    assert "safe-area-inset-top" in html and "prefers-color-scheme: dark" in html


def test_it_keeps_the_honest_failure_states_of_the_old_page(html):
    for words in ("Majordomo has not updated this page since", "Majordomo is not running; this is how things stood at",
                  "Cannot show current data", "not signed in to the Indigo web server",
                  "the data file is not valid JSON", "the data file is not in the format this page expects",
                  "which this page does not understand; update the page", "Majordomo is still starting",
                  "history_lost", "plugin_problems", "AbortError"):
        assert words in html
    assert "pollTimer" in html and "clearTimeout(pollTimer)" in html and "document.hidden" in html


def test_the_leads_blocks_notes_and_versions_are_all_shown(html):
    for words in ("Author's note", "Written by the rule's author. The plugin does not check it.", "Starts", "Only if", "Does",
                  "Other rules that use these devices", "Needs you", "What changed", "Approve and switch on",
                  "Version not recorded", "Recent runs", "Kept versions, newest first", "rule.others_note",
                  "rule.pending_change", "rule.history", "rule.lead", "rule.author_note", "diff_note"):
        assert words in html


def test_accessibility_basics(html):
    assert html.count("type = \"button\"") >= 1 and 'role", "tab"' in html and "aria-selected" in html
    assert "button:focus-visible" in html and "outline:2px solid var(--accent)" in html
    assert "min-height:48px" in html and "aria-pressed" in html and 'aria-label' in html
    assert "ArrowRight" in html and "aria-hidden" in html
