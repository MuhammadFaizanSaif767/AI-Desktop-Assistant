import unittest
from unittest.mock import Mock, patch

from browser.engine import PlaywrightBrowser
from runtime.setup_checks import check_ollama


class SearchProviderTests(unittest.TestCase):
    def test_search_fallback_skips_anti_bot_page(self):
        browser = PlaywrightBrowser.__new__(PlaywrightBrowser)
        browser.page = Mock()

        responses = [Mock(status=200), Mock(status=200)]
        browser.page.goto.side_effect = responses
        browser.page.title.side_effect = ["Bot check", "Bing results"]
        browser.page.locator.return_value.inner_text.side_effect = [
            "Unusual traffic detected. Verify you are human.",
            "Search results for offline desktop AI. Official project documentation. "
            "Additional context: local assistant projects, Windows automation tools and private AI deployments.",
        ]

        result = browser.search("offline desktop AI")

        self.assertIn("Search provider=DuckDuckGo", result)
        self.assertIn("offline desktop AI", result)

    def test_search_reports_when_no_provider_returns_results(self):
        browser = PlaywrightBrowser.__new__(PlaywrightBrowser)
        browser.page = Mock()
        browser.page.goto.return_value = Mock(status=200)
        browser.page.title.return_value = "Unexpected error"
        browser.page.locator.return_value.inner_text.return_value = "Unexpected error. Please try again."

        result = browser.search("test query")

        self.assertIn("No search provider returned usable results", result)


class FirstRunCheckTests(unittest.TestCase):
    def test_ollama_missing_model_has_recovery_instruction(self):
        response = Mock()
        response.raise_for_status = Mock()
        response.json.return_value = {
            "models": [{"name": "qwen2.5:3b"}]
        }
        with patch("runtime.setup_checks.requests.get", return_value=response):
            ok, message = check_ollama("qwen2.5:7b-instruct-q4_K_M")

        self.assertFalse(ok)
        self.assertIn("ollama pull", message)

    def test_ollama_available_model_passes(self):
        response = Mock()
        response.raise_for_status = Mock()
        response.json.return_value = {
            "models": [{"name": "qwen2.5:7b-instruct-q4_K_M"}]
        }
        with patch("runtime.setup_checks.requests.get", return_value=response):
            ok, message = check_ollama("qwen2.5:7b-instruct-q4_K_M")

        self.assertTrue(ok)
        self.assertIn("available", message)


if __name__ == "__main__":
    unittest.main()
