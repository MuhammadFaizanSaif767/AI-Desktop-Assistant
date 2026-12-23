import importlib.util
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote_plus

from runtime.performance import timed
from runtime.resource_manager import resource_scheduler


@dataclass
class BrowserStatus:
    available: bool
    package_available: bool
    message: str


class BrowserOperationCancelled(RuntimeError):
    pass


def browser_status() -> BrowserStatus:
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    else:
        base = Path(__file__).resolve().parent.parent
    browser_dir = base / ".browsers"
    if browser_dir.is_dir():
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browser_dir)
    package_available = importlib.util.find_spec("playwright") is not None
    if not package_available:
        return BrowserStatus(
            False,
            False,
            "Playwright is unavailable. Install it inside the ULTRON Python environment with "
            "py -3.12 -m pip install playwright, then run "
            "py -3.12 -m playwright install chromium.",
        )
    try:
        from playwright.sync_api import sync_playwright
        return BrowserStatus(True, True, "Playwright Python package is available.")
    except Exception as error:
        return BrowserStatus(False, True, f"Playwright package is present but unavailable: {error}")


class PlaywrightBrowser:
    SEARCH_PROVIDERS = (
        ("Bing", "https://www.bing.com/search?q="),
        ("DuckDuckGo", "https://duckduckgo.com/html/?q="),
        ("Brave", "https://search.brave.com/search?q="),
    )

    @timed("browser.launch")
    def __init__(self, headless: bool = False, timeout_ms: int = 30000):
        allowed, scheduling_error = resource_scheduler.begin("browser")
        if not allowed:
            raise RuntimeError(scheduling_error)
        self._resource_registered = True
        self.timeout_ms = max(1, int(timeout_ms))
        status = browser_status()
        if not status.available:
            resource_scheduler.end("browser")
            self._resource_registered = False
            raise RuntimeError(status.message)
        from playwright.sync_api import sync_playwright
        self._sync_playwright = sync_playwright()
        try:
            self._playwright = self._sync_playwright.start()
        except Exception:
            resource_scheduler.end("browser")
            self._resource_registered = False
            raise
        try:
            self.browser = self._playwright.chromium.launch(headless=headless)
        except Exception as error:
            self._playwright.stop()
            resource_scheduler.end("browser")
            self._resource_registered = False
            raise RuntimeError(
                f"Could not launch Chromium. Run py -3.12 -m playwright install chromium. "
                f"Original error: {error}"
            )
        self.context = self.browser.new_context()
        self.page = self.context.new_page()
        self.page.set_default_timeout(self.timeout_ms)

    @timed("browser.navigate")
    def navigate(self, url: str, cancelled=lambda: False) -> str:
        if cancelled():
            raise BrowserOperationCancelled("Navigation cancelled before it started.")
        response = self.page.goto(
            url,
            wait_until="domcontentloaded",
            timeout=self.timeout_ms,
        )
        if cancelled():
            raise BrowserOperationCancelled("Navigation cancelled after the current page operation returned.")
        title = self.page.title()
        status = response.status if response else None
        return f"Opened {url}; title={title or '(untitled)'}; HTTP status={status or 'unknown'}"

    @timed("browser.search")
    def search(self, query: str, cancelled=lambda: False, providers=None) -> str:
        providers = providers or self.SEARCH_PROVIDERS
        failures = []
        for name, base_url in providers:
            if cancelled():
                raise BrowserOperationCancelled("Browser search was cancelled between providers.")
            try:
                response = self.page.goto(
                    base_url + quote_plus(query),
                    wait_until="domcontentloaded",
                    timeout=self.timeout_ms,
                )
                if cancelled():
                    raise BrowserOperationCancelled(
                        f"Browser search was cancelled after navigation to {name} returned."
                    )
                title = self.page.title()
                text = self.page.locator("body").inner_text(timeout=self.timeout_ms).strip()
                if cancelled():
                    raise BrowserOperationCancelled(
                        f"Browser search was cancelled while extracting {name} results."
                    )
                lowered = text.lower()
                failure_markers = (
                    "unusual traffic",
                    "captcha",
                    "verify you are human",
                    "unexpected error",
                    "please try again",
                    "denied",
                    "automated requests",
                    "security check",
                )
                if any(marker in lowered for marker in failure_markers):
                    failures.append(f"{name} [anti_bot_challenge]: challenge or temporary security page detected")
                    continue
                status = response.status if response else None
                if status is not None and status >= 400:
                    failures.append(f"{name} [http_failure]: search returned HTTP {status}")
                    continue
                if not text or "no results found" in lowered or "no results" in lowered:
                    failures.append(f"{name} [empty_results]: no visible search results")
                    continue
                if len(text) < 150:
                    failures.append(f"{name} [incomplete_page_content]: only {len(text)} visible characters")
                    continue
                return (
                    f"Search provider={name}; query={query}; title={title or '(untitled)'}; "
                    f"HTTP status={status}; visible text:\n{text[:5000]}"
                )
            except BrowserOperationCancelled:
                raise
            except Exception as error:
                message = str(error).replace("\r", " ").replace("\n", " ").strip()
                category = self._classify_provider_error(error)
                failures.append(f"{name} [{category}]: {message[:300]}")
        return "No search provider returned usable results. " + "; ".join(failures)

    @timed("browser.visible_text")
    def visible_text(self, limit: int = 5000, cancelled=lambda: False) -> str:
        if cancelled():
            raise BrowserOperationCancelled("Content extraction cancelled before it started.")
        text = self.page.locator("body").inner_text(timeout=self.timeout_ms).strip()
        if cancelled():
            raise BrowserOperationCancelled("Content extraction cancelled after the current read returned.")
        return text[:limit] or "(no visible page text)"

    @staticmethod
    def _classify_provider_error(error):
        message = str(error).lower()
        error_name = type(error).__name__.lower()
        if "timeout" in error_name or "timeout" in message or "timed out" in message:
            return "navigation_timeout"
        if any(marker in message for marker in (
            "net::err_", "name_not_resolved", "connection refused", "connection reset",
            "network is unreachable", "failed to navigate", "dns",
        )):
            return "network_failure"
        return "provider_error"

    @timed("browser.new_tab")
    def new_tab(self) -> str:
        self.page = self.context.new_page()
        return "Opened a new browser tab."

    @timed("browser.close_tab")
    def close_tab(self) -> str:
        self.page.close()
        pages = self.context.pages
        if pages:
            self.page = pages[-1]
            return "Closed the active tab."
        self.page = self.context.new_page()
        return "Closed the last tab and opened a replacement tab."

    @timed("browser.scroll")
    def scroll(self, amount: int) -> str:
        delta = max(-10000, min(10000, amount * 300))
        self.page.mouse.wheel(0, delta)
        return f"Scrolled the browser page by {amount}."

    @timed("browser.click_text")
    def click_text(self, text: str) -> str:
        locator = self.page.get_by_text(text=text)
        locator.first.click(timeout=10000)
        self.page.wait_for_load_state("domcontentloaded", timeout=10000)
        return f"Clicked visible text: {text}"

    @timed("browser.fill")
    def fill(self, selector: str, value: str) -> str:
        self.page.locator(selector).fill(value, timeout=10000)
        return f"Filled browser control: {selector}"

    @timed("browser.upload")
    def upload(self, selector: str, file_path: str) -> str:
        self.page.locator(selector).set_input_files(file_path)
        return f"Uploaded {file_path} to {selector}."

    @timed("browser.download")
    def download(self, link_text: str, save_dir: str) -> str:
        from pathlib import Path
        destination = Path(save_dir)
        destination.mkdir(parents=True, exist_ok=True)
        with self.page.expect_download(timeout=30000) as download_info:
            self.page.get_by_text(text=link_text).first.click(timeout=10000)
        download = download_info.value
        target = destination / download.suggested_filename
        download.save_as(str(target))
        if not target.is_file():
            raise RuntimeError("The browser download was not saved.")
        return f"Downloaded and verified: {target}"

    @timed("browser.close")
    def close(self) -> None:
        try:
            self.browser.close()
        finally:
            try:
                self._playwright.stop()
            finally:
                if getattr(self, "_resource_registered", False):
                    resource_scheduler.end("browser")
                    self._resource_registered = False
