"""Putting the dashboard where Indigo's web server will serve it (pure Python, no `indigo`; the plugin gives the paths).

Two files go into `<Indigo install folder>/Web Assets/static/pages/`: the page `majordomo.html`, copied from the plugin
bundle, and `majordomo-dashboard.json`, the data the page polls, which the plugin writes. Every method here raises on
failure and the caller (a `_guard` step of the loop) turns that into a problem that is retried and clears itself.
Nothing here is called from an Indigo callback, and nothing runs a thread.
"""

import json
import os
from typing import Optional

PAGE_FILE = "majordomo.html"
DATA_FILE = "majordomo-dashboard.json"
HEARTBEAT = 30.0  # seconds: the data file is rewritten at least this often, so a quiet house is not a stopped plugin
ADDRESS = "http(s)://<your Indigo server>/static/pages/" + PAGE_FILE


def _remove(path: str) -> None:
    """Best effort: a failed write must not leave its temporary file in the folder the web server serves."""
    try:
        os.remove(path)
    except OSError:
        pass


class DashboardFiles:
    def __init__(self, install_folder: str, bundle_folder: Optional[str], logger):
        self._log = logger
        self.directory = os.path.join(install_folder, "Web Assets", "static", "pages")
        self.page_path = os.path.join(self.directory, PAGE_FILE)
        self.data_path = os.path.join(self.directory, DATA_FILE)
        self._bundle = bundle_folder
        self._last_text: Optional[str] = None  # the data as last written, without its time
        self._last_mono: Optional[float] = None
        self._not_managed_said = False

    # -- the page --------------------------------------------------------------------------------------------------

    def _source(self) -> str:
        if not self._bundle:
            raise OSError("the plugin does not know where its bundle is, so the dashboard page cannot be copied")
        return os.path.join(self._bundle, "Contents", "Resources", "pages", PAGE_FILE)

    def sync_page(self, manage: bool) -> None:
        """Copy the bundled page into Web Assets when it is missing or differs. With `manage` off nothing is copied or
        touched; an existing copy is left alone and that is logged once."""
        if not manage:
            if not self._not_managed_said:
                self._not_managed_said = True
                present = "the copy already in Web Assets is left alone" if os.path.isfile(self.page_path) \
                    else "no page is installed"
                self._log.info(f"the dashboard page is not managed by the plugin ({present}); tick 'Install and "
                               f"update the dashboard page' in the plugin's settings to have it installed")
            return
        self._not_managed_said = False
        source = self._source()
        with open(source, "rb") as handle:
            wanted = handle.read()
        if not wanted:
            raise OSError(f"the bundled dashboard page {source} is empty; reinstalling the plugin restores it")
        try:
            with open(self.page_path, "rb") as handle:
                current = handle.read()
        except FileNotFoundError:
            current = None
        if current == wanted:
            return
        os.makedirs(self.directory, exist_ok=True)
        temp = self.page_path + ".tmp"
        try:
            with open(temp, "wb") as handle:
                handle.write(wanted)
            os.replace(temp, self.page_path)
        except OSError:
            _remove(temp)
            raise
        self._log.info(f"installed the dashboard page at {ADDRESS}")

    # -- the data --------------------------------------------------------------------------------------------------

    def write_data(self, document: dict, mono: float, force: bool = False, stable: Optional[dict] = None) -> bool:
        """Write the data file atomically when its content changed, or when HEARTBEAT seconds passed since the last
        write, or when `force`. Returns True when it wrote. Raises OSError on failure, leaving what was last written
        as it was (and no temporary file behind), so the next call tries again.

        What counts as a change is `stable` when given (see `dashboard.skeleton`: a change that only moves the count or
        latest time of a row that already exists waits for the heartbeat), else the document without `written_at`."""
        text = json.dumps(stable if stable is not None else {k: v for k, v in document.items() if k != "written_at"},
                          sort_keys=True, allow_nan=False)
        due = self._last_mono is None or not 0 <= mono - self._last_mono < HEARTBEAT
        if text == self._last_text and not due and not force:
            return False
        os.makedirs(self.directory, exist_ok=True)
        temp = self.data_path + ".tmp"
        try:
            with open(temp, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(document, indent=1, sort_keys=True, allow_nan=False))
            os.replace(temp, self.data_path)
        except OSError:
            _remove(temp)
            raise
        self._last_text, self._last_mono = text, mono
        return True
