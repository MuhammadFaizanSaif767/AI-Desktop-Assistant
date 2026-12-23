# ULTRON Browser Acceptance Report — Phase 14

## Acceptance request

“Open the browser, search for information about artificial intelligence, and summarize it.”

## Findings and correction

Before the fix, the exact phrase failed the parser's browser-search regex because the request continued after the query. It then matched the generic browser launch intent, explaining why only a browser opened. The corrected route sends this compound request to a fixed search → extraction → summary workflow.

The Playwright engine uses Bing, DuckDuckGo, and Brave fallback. Its result is now accepted only when usable visible text is present. Empty results, anti-bot pages, and navigation failures are errors; no model summary runs without extracted search content. Successful search text is passed to the already-routed local model with explicit source-only summarization instructions.

## Results

| Check | Result | Evidence |
|---|---|---|
| Compound request bypasses app-only launch parser | PASS | Automated parser and run-agent routing tests |
| Search result extraction gates summarization | PASS | Automated workflow test; failed search prevents local-model call |
| Summary uses selected model | PASS | Mocked local response; test asserts selected 3B model was sent |
| Empty/failed search is reported honestly | PASS | Automated partial-failure test |
| Real browser launch and provider attempt | PASS | Playwright browser started and provider requests were issued |
| Real provider results for artificial intelligence | FAIL | Bing/Brave returned empty or incomplete pages; DuckDuckGo returned `net::ERR_ABORTED`; Google returned an HTTP 200 anti-bot challenge |
| Real source-grounded model summary | NOT TESTED | No usable source text was returned; summarizing would be fabrication |

No live summary is claimed. Provider failures were surfaced instead of presented as search success. Search providers may continue to block automated requests; a search cannot be guaranteed when none returns usable content.
