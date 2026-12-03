"""Exclusive ChromeDriver access to a dedicated headless DevTools endpoint."""

from selenium.webdriver.chrome.service import Service
from selenium.common.exceptions import WebDriverException

from web_search_neo.bridge_auth import token_path
from web_search_neo.chromedriver_cache import debugger_version
from web_search_neo.sessions.file_lock import try_lease


def lease(address: str):
    try:
        version = debugger_version(address)
    except (OSError, ValueError) as exc:
        raise WebDriverException(f"Cannot read the Chrome DevTools endpoint at {address}: {exc}") from exc
    if "HeadlessChrome/" not in str(version.get("User-Agent", "")):
        raise ValueError("attach requires a dedicated headless Chrome. Use the companion for visible Chrome.")
    port = int(address.rsplit(":", 1)[1])
    try:
        return try_lease(token_path().with_name(f"managed-chrome-{port}"))
    except OSError as exc:
        raise RuntimeError(f"Could not reserve Chrome on port {port} for this agent: {exc}") from exc


class AttachedService(Service):
    tab_lease = None

    def stop(self):
        try:
            super().stop()
        finally:
            if self.tab_lease is not None:
                self.tab_lease.close()
                self.tab_lease = None
