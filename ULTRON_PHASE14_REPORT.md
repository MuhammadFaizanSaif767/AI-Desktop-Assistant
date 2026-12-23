# ULTRON Phase 14 — Agent Execution Reliability

## Outcome

Implemented deterministic, dependency-ordered execution for the two reported multi-step workflows without replacing either Ollama model or redesigning the UI:

- Browser search-and-summary requests no longer fall through the fast parser to a browser-only launch. The workflow launches the existing Playwright browser, searches, requires usable extracted text, then summarizes only that text with the routed local model.
- Word leave-application requests now use the native DOCX generator and writer rather than opening Microsoft Word. If no filename is specified, ULTRON uses `Leave_Application.docx` in the requested/default location; unknown personal facts remain explicit placeholders.
- Every legacy agent tool result is normalized to operation, success, actual output, verification status, and error fields. Results marked unverified cannot produce a completed workflow.
- Dependency failures now cascade through all downstream workflow steps, which are persisted as blocked.
- File creation is reopened and checked for expected leave-application content before completion is reported.

## Original defects found

1. The fast parser's browser-search expression required the request to end after the search query. The exact request continued with “and summarize it,” so it missed that pattern and fell through to the generic `open browser` intent. That path launched a browser and returned without performing a search.
2. The browser tool returned success for a search even when the browser engine reported that no provider returned usable results.
3. Word/DOCX requests depended on the model to select a series of tools. The intake planner also treated an unspecified filename as mandatory, even though a safe generated default was possible. Opening Word could therefore be mistaken for completing document creation.
4. The scheduler was primarily recording model-selected actions, not directing the reported workflows. Failure propagation also left deeper dependent steps pending.
5. Generic final-response handling could mark a workflow completed after a tool reported success without verifying the result.

## Changed files

- `main.py` — compound request routing, structured tool-result normalization, browser result validation, deterministic search/summary and DOCX workflows, explicit selected-model propagation, and completion verification.
- `agent/scheduler.py` — propagate blocked dependency status through downstream workflow steps.
- `tests/test_phase14_acceptance.py` — focused routing, browser, document, cancellation, failure, and completion acceptance tests.
- `tests/test_model_routing.py` and `tests/test_resource_manager.py` — make existing resource tests deterministic by providing safe-memory fixtures; both previously failed under live system memory pressure.
- `ULTRON_version_1.4.0-rc1.txt` — separately versioned portable-build metadata.

## Acceptance evidence

- Real Notepad control: PASS; `tool_open_app` reported its window on screen.
- Browser route correction and result rejection: PASS in unit tests.
- Live external search: FAIL to retrieve results during this run. Bing and Brave returned empty/incomplete pages, DuckDuckGo navigation aborted, and Google returned an anti-bot page. ULTRON reports this failure and does not summarize fabricated information.
- Search-results-to-summary workflow: PASS with mocked search output and mocked local-model response; selected model is passed through.
- DOCX create/save/reopen: PASS with fixture document content in a temporary acceptance directory. The DOCX reopened and contained the expected subject and leave content.
- Live local-model document generation and live search summarization: NOT TESTED. System free RAM was measured as low as 829 MB during the reproduction period, below the model manager's 900 MB switching/start threshold; a 7B generation was deliberately not started.

See [ULTRON_AGENT_EXECUTION_REPORT.md](./ULTRON_AGENT_EXECUTION_REPORT.md), [ULTRON_BROWSER_ACCEPTANCE_REPORT.md](./ULTRON_BROWSER_ACCEPTANCE_REPORT.md), [ULTRON_DOCUMENT_ACCEPTANCE_REPORT.md](./ULTRON_DOCUMENT_ACCEPTANCE_REPORT.md), and [ULTRON_PHASE14_TEST_REPORT.md](./ULTRON_PHASE14_TEST_REPORT.md).

## Release status

Source validation passed with 88 automated tests. The separate `release\ULTRON-1.4.0-rc1` portable package built successfully: 1,077.3 MB and 5,300 files before adding the phase reports; the packaged window appeared in 17.388 seconds. The embedded product version is `1.4.0-rc1`. The existing `release\ULTRON-1.3.0-dual-model` was not modified.

## Remaining limitations

- External search availability is subject to provider anti-bot and network failures.
- Full browser search/summary with a live local model was not demonstrated in this run.
- Live model-generated DOCX quality was not demonstrated in this run.
- Clean-machine and microphone-to-spoken-response acceptance were not part of this phase's verified tests.
