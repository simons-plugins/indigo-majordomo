"""Majordomo M0 test rig (PRD 10, 12).

One action, "Run automation", that logs exactly what Indigo hands it so the
event log shows whether a native trigger's `event_data` names the trigger.
Nothing else is implemented.
"""

try:
    import indigo
except ImportError:  # pragma: no cover - only true outside the Indigo host
    pass


def _plain(value):
    """Convert indigo.Dict / indigo.List (recursively) to plain dict / list."""
    if hasattr(value, "items"):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)) or type(value).__name__ == "List":
        return [_plain(v) for v in value]
    return value


class Plugin(indigo.PluginBase):
    def __init__(self, plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs):
        super().__init__(plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs)

    def startup(self):
        # No super().startup() -- the base class does not define one.
        self.logger.info(f"{self.pluginDisplayName} {self.pluginVersion} started (M0 test rig)")

    def shutdown(self):
        # No super().shutdown() -- the base class does not define one.
        self.logger.info(f"{self.pluginDisplayName} shutting down")

    def run_automation(self, action, dev=None, callerWaitingForResult=None, event_data=None):
        log = self.logger.info
        try:
            log(f"Run automation: action type id = {getattr(action, 'pluginTypeId', None)!r}")
            log(f"Run automation: deviceId = {getattr(action, 'deviceId', None)!r}")
            log(f"Run automation: props = {_plain(action.props)!r}")
            log(f"Run automation: event_data type = {type(event_data).__name__}")
            if event_data is None:
                log("Run automation: event_data NOT SUPPLIED (None)")
                return "ok"
            plain = _plain(event_data)
            log(f"Run automation: event_data contents = {plain!r}")
            if "event-indigo-id" not in plain:
                log("Run automation: event_data SUPPLIED but has NO event-indigo-id")
                return "ok"
            trigger_id = plain["event-indigo-id"]
            log(
                f"Run automation: event_data HAS event-indigo-id = {trigger_id!r}, "
                f"event-type = {plain.get('event-type', '<absent>')!r}, "
                f"source = {plain.get('source', '<absent>')!r}"
            )
            try:
                trigger = indigo.triggers[trigger_id]
            except KeyError:
                log(
                    f"Run automation: no trigger with id {trigger_id!r} "
                    "(KeyError; it may be a schedule or action group)"
                )
            except Exception:
                self.logger.exception(f"Run automation: trigger lookup for id {trigger_id!r} FAILED (not a KeyError)")
            else:
                log(f"Run automation: trigger {trigger_id!r} is named {trigger.name!r}")
        except Exception:
            self.logger.exception("Run automation: unexpected failure while logging")
            return "error"
        return "ok"
