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
    assert re.findall(r"(?<!var )\bdata = ([a-z]+)", html) == ["normalise"]  # only what was loaded
    assert html.count("PENDING_TEXT") == 2  # defined once, shown once
    assert 'var PENDING_TEXT = "Sent to Indigo. Waiting for the plugin to confirm."' in html
    assert "settlePending()" in html and "SWITCH_WAIT_MS = 60000" in html
    assert "The rule has not changed a minute after the switch was sent." in html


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


def test_the_confirm_step_is_redrawn_when_the_rule_changes_and_rechecked_at_the_press(html):
    assert "function confirmSig" in html and "rule.lead, rule.current_version, rule.status, rule.device_id" in html
    assert "refreshConfirm();" in html.split("function draw")[1].split("function render")[0]  # on every data change
    assert "This rule changed since you opened this. Read it again before switching it on." in html
    yes = html[html.index('yes.addEventListener("click"'):html.index('sheet.addEventListener("keydown"')]
    assert yes.index("canSwitch(current") < yes.index("confirmSig(current) !== confirm.sig") < yes.index("sendSwitch(")
    assert "Nothing was sent." in yes
    assert 'var SWITCHABLE = { on: ["off"], waiting: ["on"], off: ["on"] }' in html  # never turnOn for a rule that is on
    assert "rule.device_id > 0" in html and "if (!canSwitch(rule, to)) return;" in html


def test_a_failure_to_draw_is_its_own_notice_and_the_poll_always_continues(html):
    assert "That is a fault in the page, not in Majordomo" in html and "drawError" in html
    load = html[html.index("function load()"):html.index('document.addEventListener("visibilitychange"')]
    assert ".then(done, done)" in load and "function done()" in load and "schedule(POLL_MS)" in load
    assert "isObj" in html and "function normalise" in html and "could not be shown" in html
    assert not re.search(r"querySelector\(['\"]\[data-key=[^)]*\+", html)  # ids are compared, never put in a selector
    assert "function byKey" in html


def test_the_switch_request_has_a_timeout_says_what_it_knows_and_checks_the_reply(html):
    assert "SWITCH_TIMEOUT_MS = 15000" in html and "controller.abort()" in html
    assert 'var SENDING_TEXT = "Sending to Indigo…"' in html and html.count("SENDING_TEXT") == 2
    assert "Indigo's reply was not understood, so this page cannot tell whether the switch was sent." in html
    assert 'settle("unclear")' in html and "function recognise" in html and "parsed.error" in html
    assert "Could not confirm the switch was sent" in html and "only the reply lost" in html
    assert "Indigo accepted the request" not in html  # the page claims no more than it knows
    send = html[html.index("function sendSwitch"):html.index("function settlePending")]
    assert send.index('settle("sent")') > send.index("recognise(reply)")  # "sent" only after a recognised reply


def test_a_rule_that_is_unchanged_or_has_no_comparison_says_so_on_the_page(html):
    assert '"unchanged"' in html and "What changed cannot be shown" in html
    assert "diff_note" in html and "diff_capped" in html


def test_the_tabs_control_a_tabpanel_and_the_address_remembers_the_view(html):
    assert 'aria-controls", "tabpanel"' in html and 'setAttribute("role", "tabpanel")' in html
    assert 'aria-labelledby", "tab-" + route.tab' in html and "ArrowLeft" in html and "ArrowRight" in html
    assert r"(?:\/(runs|history))?" in html and "hashchange" in html and "popstate" in html
    assert 'location.hash = next' in html and 'return id ? "#rule/"' in html


def test_the_page_keeps_focus_scroll_and_skips_an_unchanged_render_and_notices_are_a_live_region(html):
    assert 'id="notices" aria-live="polite"' in html
    assert "if (!force && now === signature) return;" in html and "stripTime" in html
    assert "document.activeElement" in html and "window.scrollTo(0, scroll)" in html and "preventScroll: true" in html
    assert "if (key === noticeKey) return;" in html  # a notice is only rebuilt when its words change


def test_an_empty_run_list_is_not_called_never_ran_when_the_totals_say_it_did(html):
    assert html.count("noRunsText(rule)") == 3  # the definition and the two empty states
    assert "function noRunsText" in html
    text = html[html.index("function noRunsText"):html.index("function recentSection")]
    assert "rule.runs_total > 0" in text and "It has not run since Majordomo began tracking it." in text
    assert "No runs are kept for this rule now (it has fired " in text and "the last run was " in text
    assert "rule.runs_note" in html  # the retention note is kept


def test_a_refresh_that_shows_the_new_status_answers_a_press_even_while_it_is_in_flight(html):
    settle = html[html.index("function settlePending"):html.index("function pendingLine")]
    assert 'p.phase === "sending"' in settle and "rule.status !== p.from" in settle
    send = html[html.index("function sendSwitch"):html.index("function settlePending")]
    assert 'pending[rule.id] !== p || p.phase === "other"' in send  # an answered press ignores the late reply
    # the 15 second deadline is only cleared by settle(), which runs after the reply body has been read
    assert send.count("clearTimeout(timer)") == 1 and "function settle" in send.split("clearTimeout(timer)")[0]
